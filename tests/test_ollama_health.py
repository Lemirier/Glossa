from __future__ import annotations

import os
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import requests
from fastapi.testclient import TestClient

import main
import ollama_health
from api_auth import api_headers
from model_router import ModelConfig
from ollama_health import OllamaHealthProbe, model_name_is_installed


class FakeResponse:
    def __init__(self, payload=None, *, status_code: int = 200, json_error: Exception | None = None):
        self.payload = payload
        self.status_code = status_code
        self.json_error = json_error

    def json(self):
        if self.json_error is not None:
            raise self.json_error
        return self.payload


class FakeClock:
    def __init__(self):
        self.value = 100.0

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


def model_config(tier: str, model_name: str, *, base_url: str = "http://localhost:11434") -> ModelConfig:
    return ModelConfig(
        tier=tier,
        label=tier,
        provider="ollama",
        model_name=model_name,
        base_url=base_url,
        timeout=10,
        max_tokens=100,
        context_length=1000,
        temperature=0.5,
    )


def model_router(*, include_vision: bool = True, vision_base_url: str = "http://localhost:11434"):
    configs = {
        "medium": model_config("medium", "chat-medium:7b"),
        "large": model_config("large", "chat-large:14b"),
    }
    if include_vision:
        configs["vision"] = model_config("vision", "vision-model:latest", base_url=vision_base_url)
    return SimpleNamespace(
        configs=configs,
        default_mode="medium",
        serious_mode="large",
    )


class OllamaHealthProbeTests(unittest.TestCase):
    def test_remote_key_status_does_not_probe_or_degrade_local_models(self):
        router = model_router(include_vision=False)
        router.configs["takeover_sol"] = replace(
            router.configs["medium"], tier="takeover_sol", provider="openai",
            model_name="sol-test", base_url="https://remote.invalid/v1",
        )
        probe = self.make_probe()
        installed = FakeResponse({"models": [{"name": "chat-medium:7b"}, {"name": "chat-large:14b"}]})
        with patch.object(ollama_health.requests, "get", return_value=installed) as get:
            with patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
                initial = probe.probe(router)
            with patch.dict(os.environ, {"OPENAI_API_KEY": "local-test-placeholder"}):
                configured = probe.probe(router)

        self.assertEqual(initial["status"], "ok")
        self.assertEqual(initial["remote_models"]["takeover_sol"]["error"], "missing_api_key")
        self.assertTrue(configured["remote_models"]["takeover_sol"]["configured"])
        self.assertNotIn("local-test-placeholder", str(configured))
        get.assert_called_once_with("http://localhost:11434/api/tags", timeout=0.25)

    def make_probe(self, clock: FakeClock | None = None) -> OllamaHealthProbe:
        return OllamaHealthProbe(
            cache_ttl_seconds=5.0,
            request_timeout_seconds=0.25,
            monotonic=clock or FakeClock(),
            checked_at=lambda: "2026-08-03T00:00:00.000Z",
        )

    def test_reachable_with_all_models_is_ok_and_probes_each_base_url_once(self):
        router = model_router(vision_base_url="http://127.0.0.1:11435")
        router.configs["fallback"] = model_config(
            "fallback",
            "fallback-model:3b",
            base_url="http://127.0.0.1:11436",
        )
        responses = {
            "http://localhost:11434/api/tags": FakeResponse(
                {"models": [{"name": "chat-medium:7b"}, {"model": "chat-large:14b"}]}
            ),
            "http://127.0.0.1:11435/api/tags": FakeResponse(
                {"models": [{"name": "vision-model"}]}
            ),
            "http://127.0.0.1:11436/api/tags": FakeResponse(
                {"models": [{"name": "fallback-model:3b"}]}
            ),
        }

        def fake_get(url, *, timeout):
            self.assertEqual(timeout, 0.25)
            return responses[url]

        with patch.object(ollama_health.requests, "get", side_effect=fake_get) as get:
            result = self.make_probe().probe(router)

        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["reachable"])
        self.assertEqual(result["missing_required"], [])
        self.assertEqual(result["missing_optional"], [])
        self.assertTrue(result["required_models"]["normal"]["installed"])
        self.assertTrue(result["required_models"]["serious"]["installed"])
        self.assertTrue(result["optional_models"]["vision"]["installed"])
        self.assertEqual(get.call_count, 3)

    def test_unreachable_required_provider_is_degraded_with_safe_error(self):
        secret_exception = "connection failed with token=do-not-leak"
        with patch.object(
            ollama_health.requests,
            "get",
            side_effect=requests.ConnectionError(secret_exception),
        ):
            result = self.make_probe().probe(model_router())

        self.assertEqual(result["status"], "degraded")
        self.assertFalse(result["reachable"])
        self.assertEqual(result["providers"][0]["error"], "connection_failed")
        self.assertEqual(
            set(result["missing_required"]),
            {"chat-medium:7b", "chat-large:14b"},
        )
        self.assertNotIn(secret_exception, str(result))

    def test_missing_required_model_is_degraded(self):
        response = FakeResponse({"models": [{"name": "chat-medium:7b"}, {"name": "vision-model"}]})
        with patch.object(ollama_health.requests, "get", return_value=response):
            result = self.make_probe().probe(model_router())

        self.assertEqual(result["status"], "degraded")
        self.assertTrue(result["reachable"])
        self.assertEqual(result["missing_required"], ["chat-large:14b"])
        self.assertFalse(result["required_models"]["serious"]["installed"])

    def test_missing_only_optional_vision_model_keeps_chat_health_ok(self):
        response = FakeResponse(
            {"models": [{"name": "chat-medium:7b"}, {"name": "chat-large:14b"}]}
        )
        with patch.object(ollama_health.requests, "get", return_value=response):
            result = self.make_probe().probe(model_router())

        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["reachable"])
        self.assertEqual(result["missing_required"], [])
        self.assertEqual(result["missing_optional"], ["vision-model:latest"])
        self.assertFalse(result["optional_models"]["vision"]["installed"])

    def test_cache_hit_expiry_and_force_refresh(self):
        clock = FakeClock()
        probe = self.make_probe(clock)
        response = FakeResponse(
            {
                "models": [
                    {"name": "chat-medium:7b"},
                    {"name": "chat-large:14b"},
                    {"name": "vision-model:latest"},
                ]
            }
        )
        with patch.object(ollama_health.requests, "get", return_value=response) as get:
            fresh = probe.probe(model_router())
            clock.advance(2.0)
            cached = probe.probe(model_router())
            forced = probe.probe(model_router(), force=True)
            clock.advance(5.0)
            expired = probe.probe(model_router())

        self.assertFalse(fresh["cached"])
        self.assertTrue(cached["cached"])
        self.assertEqual(cached["cache_age_seconds"], 2.0)
        self.assertFalse(forced["cached"])
        self.assertFalse(expired["cached"])
        self.assertEqual(get.call_count, 3)

    def test_invalid_json_and_non_list_models_are_safe_degraded_results(self):
        probe = self.make_probe()
        with patch.object(
            ollama_health.requests,
            "get",
            return_value=FakeResponse(json_error=ValueError("secret response body")),
        ):
            invalid_json = probe.probe(model_router(), force=True)
        with patch.object(
            ollama_health.requests,
            "get",
            return_value=FakeResponse({"models": {"name": "not-a-list"}}),
        ):
            invalid_models = probe.probe(model_router(), force=True)

        self.assertEqual(invalid_json["providers"][0]["error"], "invalid_json")
        self.assertEqual(invalid_models["providers"][0]["error"], "invalid_models")
        self.assertNotIn("secret response body", str(invalid_json))
        self.assertEqual(invalid_json["status"], "degraded")
        self.assertEqual(invalid_models["status"], "degraded")

    def test_latest_alias_is_narrow_and_does_not_match_other_tags(self):
        self.assertTrue(model_name_is_installed("example", {"example:latest"}))
        self.assertTrue(model_name_is_installed("example:latest", {"example"}))
        self.assertTrue(model_name_is_installed("example:7b", {"example:7b"}))
        self.assertFalse(model_name_is_installed("example:7b", {"example:latest"}))


class HealthEndpointTests(unittest.TestCase):
    def setUp(self):
        main.ollama_health_probe.clear()
        self.client = TestClient(main.app)
        self.headers = api_headers(main.API_TOKEN)

    def tearDown(self):
        self.client.close()
        main.ollama_health_probe.clear()

    def test_live_is_authenticated_and_never_calls_ollama(self):
        with patch.object(ollama_health.requests, "get") as get:
            unauthorized = self.client.get("/live")
            authorized = self.client.get("/live", headers=self.headers)

        self.assertEqual(unauthorized.status_code, 401)
        self.assertEqual(authorized.status_code, 200)
        self.assertEqual(
            authorized.json(),
            {"status": "ok", "identity": {"name": "Glossa", "state": "awake"}},
        )
        get.assert_not_called()

    def test_health_reports_runtime_fields_and_ollama_readiness(self):
        installed = [
            {"name": cfg.model_name}
            for cfg in main.model_router.configs.values()
        ]
        with patch.object(
            ollama_health.requests,
            "get",
            return_value=FakeResponse({"models": installed}),
        ), patch("ollama_health.runtime_files", return_value=(Path(__file__), Path(__file__))):
            response = self.client.get("/health?force=true", headers=self.headers)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["ollama"]["status"], "ok")
        for field in (
            "models",
            "mode",
            "persona_loaded",
            "history_turns",
            "history_estimated_tokens",
            "history_turn_limit",
            "file_access",
            "glossa_workspace",
            "screen_context",
            "web_tools",
            "long_term_memory",
            "core_memory",
            "vision_mode_forced",
            "identity",
        ):
            self.assertIn(field, body)
        self.assertEqual(body["identity"], {"name": "Glossa", "state": "awake"})


if __name__ == "__main__":
    unittest.main()
