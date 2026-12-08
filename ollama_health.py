from __future__ import annotations

import copy
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import urlsplit, urlunsplit

import requests

from chat_modes import configured_mode_tiers
from openai_credentials import read_openai_api_key
from model_router import ModelConfig, ModelRouter
from llama_runtime import runtime_files


DEFAULT_CACHE_TTL_SECONDS = 5.0
DEFAULT_REQUEST_TIMEOUT_SECONDS = 0.8


def _utc_checked_at() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _safe_base_url(base_url: str) -> str:
    """Remove credentials, query text and fragments before returning config in health data."""

    try:
        parsed = urlsplit(base_url)
        hostname = parsed.hostname or ""
        if ":" in hostname and not hostname.startswith("["):
            hostname = f"[{hostname}]"
        port = f":{parsed.port}" if parsed.port is not None else ""
        return urlunsplit((parsed.scheme, hostname + port, parsed.path.rstrip("/"), "", ""))
    except (TypeError, ValueError):
        return "invalid_base_url"


def _without_latest_alias(model_name: str) -> str:
    normalized = model_name.strip().casefold()
    if normalized.endswith(":latest"):
        return normalized[: -len(":latest")]
    return normalized


def model_name_is_installed(expected: str, installed_names: set[str]) -> bool:
    """Match exact Ollama tags, treating an omitted tag as the `latest` alias only."""

    expected_normalized = expected.strip().casefold()
    expected_alias = _without_latest_alias(expected)
    for installed in installed_names:
        installed_normalized = installed.strip().casefold()
        if installed_normalized == expected_normalized:
            return True
        if _without_latest_alias(installed) == expected_alias and (
            expected_normalized.endswith(":latest")
            or installed_normalized.endswith(":latest")
        ):
            return True
    return False


@dataclass(frozen=True)
class _ModelRequirement:
    role: str
    tier: str
    provider: str
    model_name: str
    base_url: str
    optional: bool


@dataclass
class _CacheEntry:
    created_monotonic: float
    result: dict


class OllamaHealthProbe:
    """Short, cached Ollama `/api/tags` checks for the configured model set."""

    def __init__(
        self,
        *,
        cache_ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
        request_timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
        monotonic: Callable[[], float] = time.monotonic,
        checked_at: Callable[[], str] = _utc_checked_at,
    ):
        self.cache_ttl_seconds = max(0.0, float(cache_ttl_seconds))
        self.request_timeout_seconds = max(0.05, float(request_timeout_seconds))
        self._monotonic = monotonic
        self._checked_at = checked_at
        self._lock = threading.RLock()
        self._cache: dict[tuple, _CacheEntry] = {}

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()

    @staticmethod
    def _requirements(router: ModelRouter) -> list[_ModelRequirement]:
        requirements: list[_ModelRequirement] = []
        modes = configured_mode_tiers(router.default_mode, router.serious_mode, router.configs)
        for role, tier in modes.items():
            cfg = router.configs.get(tier)
            if cfg is not None and cfg.provider != "openai":
                requirements.append(OllamaHealthProbe._requirement(role, cfg, optional=False))

        vision = router.configs.get("vision")
        if vision is not None and vision.provider != "openai":
            requirements.append(OllamaHealthProbe._requirement("vision", vision, optional=True))
        return requirements

    @staticmethod
    def _requirement(role: str, cfg: ModelConfig, *, optional: bool) -> _ModelRequirement:
        return _ModelRequirement(
            role=role,
            tier=cfg.tier,
            provider=cfg.provider.strip().casefold(),
            model_name=cfg.model_name,
            base_url=cfg.base_url.rstrip("/"),
            optional=optional,
        )

    @staticmethod
    def _configured_endpoints(router: ModelRouter) -> list[tuple[str, str]]:
        endpoints: list[tuple[str, str]] = []
        for cfg in router.configs.values():
            if cfg.provider == "openai":
                continue
            endpoint = (cfg.provider.strip().casefold(), cfg.base_url.rstrip("/"))
            if endpoint not in endpoints:
                endpoints.append(endpoint)
        return endpoints

    @staticmethod
    def _fingerprint(
        requirements: list[_ModelRequirement],
        endpoints: list[tuple[str, str]],
    ) -> tuple:
        model_fingerprint = tuple(
            (
                requirement.role,
                requirement.tier,
                requirement.provider,
                requirement.model_name,
                requirement.base_url,
                requirement.optional,
            )
            for requirement in requirements
        )
        return (model_fingerprint, tuple(endpoints))

    def probe(self, router: ModelRouter, *, force: bool = False) -> dict:
        result = self._probe_local(router, force)
        has_key = bool(read_openai_api_key())
        result["remote_models"] = {
            cfg.tier: {
                "model_name": cfg.model_name,
                "provider": cfg.provider,
                "configured": has_key,
                "error": None if has_key else "missing_api_key",
            }
            for cfg in router.configs.values() if cfg.provider == "openai"
        }
        return result

    def _probe_local(self, router: ModelRouter, force: bool) -> dict:
        requirements = self._requirements(router)
        endpoints = self._configured_endpoints(router)
        fingerprint = self._fingerprint(requirements, endpoints)

        # Keep the lock across the deliberately short network checks. This avoids
        # a burst of simultaneous /health requests stampeding the same Ollama.
        with self._lock:
            now = self._monotonic()
            cached = self._cache.get(fingerprint)
            if (
                not force
                and cached is not None
                and now - cached.created_monotonic < self.cache_ttl_seconds
            ):
                result = copy.deepcopy(cached.result)
                result["cached"] = True
                result["cache_age_seconds"] = round(max(0.0, now - cached.created_monotonic), 3)
                return result

            result = self._probe_uncached(requirements, endpoints)
            self._cache[fingerprint] = _CacheEntry(
                created_monotonic=self._monotonic(),
                result=copy.deepcopy(result),
            )
            return result

    def _probe_uncached(
        self,
        requirements: list[_ModelRequirement],
        configured_endpoints: list[tuple[str, str]],
    ) -> dict:
        endpoint_results: dict[tuple[str, str], dict] = {}
        for endpoint_key in configured_endpoints:
            if endpoint_key in endpoint_results:
                continue
            provider, base_url = endpoint_key
            if provider in ("llamacpp", "basalt"):
                names = {req.model_name for req in requirements if req.provider == provider and
                         all(path.is_file() for path in runtime_files(req.model_name))}
                endpoint_results[endpoint_key] = {"provider": provider, "base_url": "local", "reachable": bool(names),
                    "latency_ms": None, "error": None if names else "runtime_or_model_missing", "installed_names": names}
                continue
            if provider != "ollama":
                endpoint_results[endpoint_key] = {
                    "provider": provider or "unknown",
                    "base_url": _safe_base_url(base_url),
                    "reachable": False,
                    "latency_ms": None,
                    "error": "unsupported_provider",
                    "installed_names": set(),
                }
                continue
            endpoint_results[endpoint_key] = self._probe_endpoint(base_url)

        required_models: dict[str, dict] = {}
        optional_models: dict[str, dict] = {}
        missing_required: list[str] = []
        missing_optional: list[str] = []
        required_reachable = True

        for requirement in requirements:
            endpoint = endpoint_results[(requirement.provider, requirement.base_url)]
            installed = bool(endpoint["reachable"]) and model_name_is_installed(
                requirement.model_name,
                endpoint["installed_names"],
            )
            model_status = {
                "tier": requirement.tier,
                "provider": requirement.provider,
                "model_name": requirement.model_name,
                "base_url": endpoint["base_url"],
                "reachable": bool(endpoint["reachable"]),
                "installed": installed,
                "error": endpoint["error"],
            }
            if requirement.optional:
                optional_models[requirement.role] = model_status
                if not installed:
                    missing_optional.append(requirement.model_name)
            else:
                required_models[requirement.role] = model_status
                required_reachable = required_reachable and bool(endpoint["reachable"])
                if not installed:
                    missing_required.append(requirement.model_name)

        # If either configured conversation role cannot be resolved, the service
        # cannot truthfully claim model readiness even if the config is malformed.
        for role in ("normal", "serious"):
            if role not in required_models:
                required_reachable = False
                missing_required.append(f"unconfigured:{role}")

        provider_report: list[dict] = []
        for endpoint in endpoint_results.values():
            provider_report.append(
                {
                    "provider": endpoint["provider"],
                    "base_url": endpoint["base_url"],
                    "reachable": endpoint["reachable"],
                    "latency_ms": endpoint["latency_ms"],
                    "error": endpoint["error"],
                    "installed_model_count": len(endpoint["installed_names"]),
                }
            )

        missing_required = list(dict.fromkeys(missing_required))
        missing_optional = list(dict.fromkeys(missing_optional))
        ready = required_reachable and not missing_required
        return {
            "status": "ok" if ready else "degraded",
            "reachable": required_reachable,
            "checked_at": self._checked_at(),
            "cached": False,
            "cache_age_seconds": 0.0,
            "cache_ttl_seconds": self.cache_ttl_seconds,
            "request_timeout_seconds": self.request_timeout_seconds,
            "providers": provider_report,
            "required_models": required_models,
            "optional_models": optional_models,
            "missing_required": missing_required,
            "missing_optional": missing_optional,
        }

    def _probe_endpoint(self, base_url: str) -> dict:
        started = self._monotonic()
        safe_url = _safe_base_url(base_url)
        try:
            response = requests.get(
                base_url.rstrip("/") + "/api/tags",
                timeout=self.request_timeout_seconds,
            )
        except requests.Timeout:
            return self._endpoint_failure(safe_url, started, "timeout")
        except requests.ConnectionError:
            return self._endpoint_failure(safe_url, started, "connection_failed")
        except requests.RequestException:
            return self._endpoint_failure(safe_url, started, "request_failed")
        except Exception:
            # Health must remain diagnostic even if a custom requests transport
            # raises a non-standard exception. Never expose exception text.
            return self._endpoint_failure(safe_url, started, "request_failed")

        latency_ms = self._latency_ms(started)
        status_code = getattr(response, "status_code", 0)
        if not isinstance(status_code, int) or not 200 <= status_code < 300:
            safe_code = status_code if isinstance(status_code, int) and 100 <= status_code <= 599 else 0
            return {
                "provider": "ollama",
                "base_url": safe_url,
                "reachable": False,
                "latency_ms": latency_ms,
                "error": f"http_{safe_code}" if safe_code else "http_error",
                "installed_names": set(),
            }

        try:
            payload = response.json()
        except (ValueError, TypeError):
            return self._invalid_payload(safe_url, latency_ms, "invalid_json")
        except Exception:
            return self._invalid_payload(safe_url, latency_ms, "invalid_json")

        if not isinstance(payload, dict):
            return self._invalid_payload(safe_url, latency_ms, "invalid_payload")
        models = payload.get("models")
        if not isinstance(models, list):
            return self._invalid_payload(safe_url, latency_ms, "invalid_models")

        installed_names: set[str] = set()
        for model in models:
            if not isinstance(model, dict):
                continue
            name = model.get("name") or model.get("model")
            if isinstance(name, str) and name.strip():
                installed_names.add(name.strip())
        return {
            "provider": "ollama",
            "base_url": safe_url,
            "reachable": True,
            "latency_ms": latency_ms,
            "error": None,
            "installed_names": installed_names,
        }

    def _endpoint_failure(self, safe_url: str, started: float, error: str) -> dict:
        return {
            "provider": "ollama",
            "base_url": safe_url,
            "reachable": False,
            "latency_ms": self._latency_ms(started),
            "error": error,
            "installed_names": set(),
        }

    @staticmethod
    def _invalid_payload(safe_url: str, latency_ms: float, error: str) -> dict:
        return {
            "provider": "ollama",
            "base_url": safe_url,
            "reachable": False,
            "latency_ms": latency_ms,
            "error": error,
            "installed_names": set(),
        }

    def _latency_ms(self, started: float) -> float:
        return round(max(0.0, self._monotonic() - started) * 1000.0, 1)
