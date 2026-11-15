from __future__ import annotations

import base64
import json
import re
import threading
import uuid
from copy import deepcopy
from collections.abc import Iterable, Mapping
from datetime import datetime
from itertools import islice
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

from data_paths import resolve_data_dir
from privacy import REDACTED_VALUE, redact_sensitive_text


TURN_LEDGER_NAME = "turn_ledger.jsonl"

MAX_TURNS = 1000
MAX_JSONL_LINE_CHARS = 128_000
MAX_REQUEST_ID_CHARS = 128
MAX_TIMESTAMP_CHARS = 64
MAX_USER_TEXT_CHARS = 12_000
MAX_ASSISTANT_TEXT_CHARS = 24_000
MAX_MODE_CHARS = 32
MAX_MODEL_CHARS = 256
MAX_METADATA_TEXT_CHARS = 1000
MAX_NAME_CHARS = 240
MAX_WORKSPACE_CONTENT_CHARS = 60_000
MAX_PATH_CHARS = 4096
MAX_URL_CHARS = 4096
MAX_WORKSPACE_PATHS = 16
MAX_EVIDENCE_ITEMS = 24
MAX_EVIDENCE_LOCATIONS = 16
MAX_LATENCY_MS = 24 * 60 * 60 * 1000
MAX_PAGE_SIZE = 100

_CONTROL_PATTERN = re.compile(r"[\x00-\x1f\x7f]+")
_SENSITIVE_QUERY_KEY_PATTERN = re.compile(
    r"(?:auth|bearer|code|cookie|credential|key|password|passwd|secret|session|signature|sig|token)",
    re.I,
)

_WORKSPACE_TEXT_FIELDS = (
    "kind",
    "title",
    "language",
    "target",
    "project_name",
    "save_error",
)
_WORKSPACE_PATH_FIELDS = ("relative_path", "saved_path", "path", "destination")
_WORKSPACE_PATH_LIST_FIELDS = ("saved_paths", "paths")
_WORKSPACE_BOOL_FIELDS = ("saved", "truncated")

_EVIDENCE_TEXT_FIELDS = (
    "kind",
    "source",
    "tool",
    "name",
    "title",
    "label",
    "query",
    "application",
    "window_title",
    "capture_mode",
    "encoding",
    "content_type",
    "mime_type",
    "timestamp",
    "captured_at",
    "fetched_at",
    "status",
    "error",
    "source_id",
)
_EVIDENCE_PATH_FIELDS = ("path", "destination")
_EVIDENCE_PATH_LIST_FIELDS = ("paths",)
_EVIDENCE_URL_FIELDS = ("url",)
_EVIDENCE_URL_LIST_FIELDS = ("urls",)
_EVIDENCE_BOOL_FIELDS = (
    "truncated",
    "sensitive_content_omitted",
    "binary",
    "available",
)
_EVIDENCE_INT_FIELDS = (
    "size_bytes",
    "chars_injected",
    "page_count",
    "result_count",
    "screen_count",
)
_BODY_FIELD_NAMES = frozenset(
    {
        "body",
        "content",
        "context",
        "description",
        "image",
        "image_base64",
        "ocr",
        "ocr_text",
        "raw",
        "raw_text",
        "response_body",
        "results",
        "screen_text",
        "snippet",
        "summary",
        "text",
        "transcript",
    }
)
_LOCATION_FIELDS = frozenset(
    {
        *_WORKSPACE_PATH_FIELDS,
        *_WORKSPACE_PATH_LIST_FIELDS,
        *_EVIDENCE_PATH_FIELDS,
        *_EVIDENCE_PATH_LIST_FIELDS,
        *_EVIDENCE_URL_FIELDS,
        *_EVIDENCE_URL_LIST_FIELDS,
    }
)


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _identifier(value: Any, limit: int) -> tuple[str, bool]:
    text = _CONTROL_PATTERN.sub("", str(value or "")).strip()
    return text[:limit], len(text) > limit


def _bounded_text(value: Any, limit: int, *, one_line: bool = False) -> tuple[str, bool, bool]:
    cleaned, redacted = redact_sensitive_text(str(value or ""))
    if one_line:
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
    else:
        cleaned = cleaned.strip()
    return cleaned[:limit], len(cleaned) > limit, redacted


def _bounded_code(value: Any) -> tuple[str, bool, bool]:
    """Redact code without stripping indentation or terminal newlines."""

    cleaned, redacted = redact_sensitive_text(str(value or ""))
    return (
        cleaned[:MAX_WORKSPACE_CONTENT_CHARS],
        len(cleaned) > MAX_WORKSPACE_CONTENT_CHARS,
        redacted,
    )


def _bounded_int(value: Any, maximum: int) -> int:
    try:
        number = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(0, min(number, maximum))


def _safe_path(value: Any) -> tuple[str, bool, bool]:
    return _bounded_text(value, MAX_PATH_CHARS, one_line=True)


def _safe_url(value: Any) -> tuple[str, bool, bool]:
    raw = _CONTROL_PATTERN.sub("", str(value or "")).strip()
    truncated = False
    redacted = False
    try:
        parts = urlsplit(raw)
        if parts.scheme.casefold() not in {"http", "https"} or not parts.hostname:
            return _bounded_text(raw, MAX_URL_CHARS, one_line=True)

        hostname = parts.hostname
        if ":" in hostname and not hostname.startswith("["):
            hostname = f"[{hostname}]"
        try:
            port = parts.port
        except ValueError:
            port = None
        netloc = hostname + (f":{port}" if port is not None else "")
        if parts.username is not None or parts.password is not None:
            redacted = True

        decoded_path = unquote(parts.path, errors="replace")
        safe_path, path_redacted = redact_sensitive_text(decoded_path)
        safe_path = _CONTROL_PATTERN.sub("", safe_path)
        path_truncated = len(safe_path) > MAX_URL_CHARS
        safe_path = quote(
            safe_path[:MAX_URL_CHARS],
            safe="/:@!$&'()*+,;=-._~",
        )
        truncated = truncated or path_truncated
        redacted = redacted or path_redacted

        safe_query: list[tuple[str, str]] = []
        query_pairs = parse_qsl(parts.query, keep_blank_values=True)
        truncated = len(query_pairs) > 32
        for key, query_value in query_pairs[:32]:
            safe_key, key_truncated, key_redacted = _bounded_text(key, 120, one_line=True)
            if _SENSITIVE_QUERY_KEY_PATTERN.search(safe_key):
                safe_value = REDACTED_VALUE
                value_truncated = False
                value_redacted = True
            else:
                safe_value, value_truncated, value_redacted = _bounded_text(
                    query_value,
                    500,
                    one_line=True,
                )
            redacted = redacted or key_redacted or value_redacted
            safe_query.append((safe_key, safe_value))
            truncated = truncated or key_truncated or value_truncated

        normalized = urlunsplit(
            (
                parts.scheme.casefold(),
                netloc,
                safe_path,
                urlencode(safe_query, doseq=True),
                "",
            )
        )
    except (TypeError, ValueError, UnicodeError):
        return _bounded_text(raw, MAX_URL_CHARS, one_line=True)
    return normalized[:MAX_URL_CHARS], truncated or len(normalized) > MAX_URL_CHARS, redacted


def _safe_string_list(
    value: Any,
    *,
    limit: int,
    sanitizer,
) -> tuple[list[str], bool, bool]:
    if not isinstance(value, Iterable) or isinstance(value, (str, bytes, bytearray)):
        return [], bool(value), False
    items = list(islice(value, limit + 1))
    result: list[str] = []
    truncated = len(items) > limit
    redacted = False
    for item in items[:limit]:
        cleaned, item_truncated, item_redacted = sanitizer(item)
        if cleaned:
            result.append(cleaned)
        truncated = truncated or item_truncated
        redacted = redacted or item_redacted
    return result, truncated, redacted


def _sanitize_workspace(value: Any) -> tuple[dict[str, Any], bool, bool, bool]:
    if not isinstance(value, Mapping):
        return {}, bool(value), False, False

    result: dict[str, Any] = {}
    truncated = False
    redacted = False
    for key in _WORKSPACE_TEXT_FIELDS:
        if key not in value:
            continue
        limit = MAX_NAME_CHARS if key in {"title", "project_name"} else MAX_METADATA_TEXT_CHARS
        cleaned, item_truncated, item_redacted = _bounded_text(value[key], limit, one_line=True)
        if cleaned:
            result[key] = cleaned
        truncated = truncated or item_truncated
        redacted = redacted or item_redacted

    code_content_allowed = result.get("kind", "").casefold() == "code" and "content" in value
    bodies_omitted = any(
        str(raw_key).casefold() in _BODY_FIELD_NAMES
        and not (raw_key == "content" and code_content_allowed)
        for raw_key in value
    )
    if code_content_allowed:
        cleaned, content_truncated, content_redacted = _bounded_code(value["content"])
        result["content"] = cleaned
        result["content_truncated"] = (
            value.get("content_truncated") is True or content_truncated
        )
        truncated = truncated or result["content_truncated"]
        redacted = redacted or content_redacted

    for key in _WORKSPACE_PATH_FIELDS:
        if key not in value:
            continue
        cleaned, item_truncated, item_redacted = _safe_path(value[key])
        if cleaned:
            result[key] = cleaned
        truncated = truncated or item_truncated
        redacted = redacted or item_redacted
    for key in _WORKSPACE_PATH_LIST_FIELDS:
        if key not in value:
            continue
        cleaned, item_truncated, item_redacted = _safe_string_list(
            value[key],
            limit=MAX_WORKSPACE_PATHS,
            sanitizer=_safe_path,
        )
        if cleaned:
            result[key] = cleaned
        truncated = truncated or item_truncated
        redacted = redacted or item_redacted
    for key in _WORKSPACE_BOOL_FIELDS:
        if key in value:
            result[key] = value[key] is True
    return result, truncated, redacted, bodies_omitted


def _sanitize_evidence_item(value: Any) -> tuple[dict[str, Any] | None, bool, bool, bool]:
    if not isinstance(value, Mapping):
        return None, bool(value), False, False
    result: dict[str, Any] = {}
    truncated = False
    redacted = False
    bodies_omitted = any(str(key).casefold() in _BODY_FIELD_NAMES for key in value)

    for key in _EVIDENCE_TEXT_FIELDS:
        if key not in value:
            continue
        limit = MAX_NAME_CHARS if key in {"name", "title", "label", "window_title"} else MAX_METADATA_TEXT_CHARS
        cleaned, item_truncated, item_redacted = _bounded_text(value[key], limit, one_line=True)
        if cleaned:
            result[key] = cleaned
        truncated = truncated or item_truncated
        redacted = redacted or item_redacted
    result.setdefault("kind", "unknown")

    for key in _EVIDENCE_PATH_FIELDS:
        if key not in value:
            continue
        cleaned, item_truncated, item_redacted = _safe_path(value[key])
        if cleaned:
            result[key] = cleaned
        truncated = truncated or item_truncated
        redacted = redacted or item_redacted
    for key in _EVIDENCE_PATH_LIST_FIELDS:
        if key not in value:
            continue
        cleaned, item_truncated, item_redacted = _safe_string_list(
            value[key],
            limit=MAX_EVIDENCE_LOCATIONS,
            sanitizer=_safe_path,
        )
        if cleaned:
            result[key] = cleaned
        truncated = truncated or item_truncated
        redacted = redacted or item_redacted
    for key in _EVIDENCE_URL_FIELDS:
        if key not in value:
            continue
        cleaned, item_truncated, item_redacted = _safe_url(value[key])
        if cleaned:
            result[key] = cleaned
        truncated = truncated or item_truncated
        redacted = redacted or item_redacted
    for key in _EVIDENCE_URL_LIST_FIELDS:
        if key not in value:
            continue
        cleaned, item_truncated, item_redacted = _safe_string_list(
            value[key],
            limit=MAX_EVIDENCE_LOCATIONS,
            sanitizer=_safe_url,
        )
        if cleaned:
            result[key] = cleaned
        truncated = truncated or item_truncated
        redacted = redacted or item_redacted
    for key in _EVIDENCE_BOOL_FIELDS:
        if key in value:
            result[key] = value[key] is True
    for key in _EVIDENCE_INT_FIELDS:
        if key in value:
            result[key] = _bounded_int(value[key], 2**63 - 1)
    return result, truncated, redacted, bodies_omitted


def _sanitize_evidence(value: Any) -> tuple[list[dict[str, Any]], bool, bool, bool]:
    if value is None:
        return [], False, False, False
    if isinstance(value, Mapping):
        items = [value]
    elif isinstance(value, Iterable) and not isinstance(value, (str, bytes, bytearray)):
        items = list(islice(value, MAX_EVIDENCE_ITEMS + 1))
    else:
        return [], bool(value), False, False

    result: list[dict[str, Any]] = []
    truncated = len(items) > MAX_EVIDENCE_ITEMS
    redacted = False
    bodies_omitted = False
    for item in items[:MAX_EVIDENCE_ITEMS]:
        cleaned, item_truncated, item_redacted, item_body_omitted = _sanitize_evidence_item(item)
        if cleaned is not None:
            result.append(cleaned)
        truncated = truncated or item_truncated
        redacted = redacted or item_redacted
        bodies_omitted = bodies_omitted or item_body_omitted
    return result, truncated, redacted, bodies_omitted


def _normalize_turn(value: Any, *, generate_request_id: bool = False) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None

    timestamp, timestamp_truncated = _identifier(value.get("timestamp"), MAX_TIMESTAMP_CHARS)
    if not timestamp:
        timestamp = _now_iso() if generate_request_id else ""
    request_id, request_id_truncated = _identifier(value.get("request_id"), MAX_REQUEST_ID_CHARS)
    if not request_id and generate_request_id:
        request_id = uuid.uuid4().hex
    if not timestamp or not request_id:
        return None

    user_text, user_truncated, user_redacted = _bounded_text(
        value.get("user_text"),
        MAX_USER_TEXT_CHARS,
    )
    assistant_text, assistant_truncated, assistant_redacted = _bounded_text(
        value.get("assistant_text"),
        MAX_ASSISTANT_TEXT_CHARS,
    )
    mode, mode_truncated, mode_redacted = _bounded_text(
        value.get("mode"),
        MAX_MODE_CHARS,
        one_line=True,
    )
    model, model_truncated, model_redacted = _bounded_text(
        value.get("model"),
        MAX_MODEL_CHARS,
        one_line=True,
    )
    workspace, workspace_truncated, workspace_redacted, workspace_body_omitted = _sanitize_workspace(
        value.get("workspace")
    )
    evidence, evidence_truncated, evidence_redacted, evidence_body_omitted = _sanitize_evidence(
        value.get("evidence")
    )

    prior_truncation = value.get("truncated") if isinstance(value.get("truncated"), Mapping) else {}
    prior_privacy = value.get("privacy") if isinstance(value.get("privacy"), Mapping) else {}
    record_truncated = value.get("record_truncated") is True or bool(
        prior_truncation.get("record")
    )
    return {
        "timestamp": timestamp,
        "request_id": request_id,
        "user_text": user_text,
        "assistant_text": assistant_text,
        "mode": mode,
        "model": model,
        "latency_ms": _bounded_int(value.get("latency_ms"), MAX_LATENCY_MS),
        "workspace": workspace,
        "evidence": evidence,
        "truncated": {
            "request_id": bool(prior_truncation.get("request_id")) or request_id_truncated,
            "timestamp": bool(prior_truncation.get("timestamp")) or timestamp_truncated,
            "user_text": bool(prior_truncation.get("user_text")) or user_truncated,
            "assistant_text": bool(prior_truncation.get("assistant_text")) or assistant_truncated,
            "mode": bool(prior_truncation.get("mode")) or mode_truncated,
            "model": bool(prior_truncation.get("model")) or model_truncated,
            "workspace": bool(prior_truncation.get("workspace")) or workspace_truncated,
            "evidence": bool(prior_truncation.get("evidence")) or evidence_truncated,
            "record": record_truncated,
        },
        "privacy": {
            "sensitive_text_redacted": bool(prior_privacy.get("sensitive_text_redacted"))
            or user_redacted
            or assistant_redacted
            or mode_redacted
            or model_redacted
            or workspace_redacted
            or evidence_redacted,
            "evidence_bodies_omitted": bool(prior_privacy.get("evidence_bodies_omitted"))
            or workspace_body_omitted
            or evidence_body_omitted,
        },
        "record_truncated": record_truncated,
        "locations_cleared": value.get("locations_cleared") is True,
    }


def _serialized_record(record: Mapping[str, Any]) -> str:
    return json.dumps(record, ensure_ascii=False, separators=(",", ":"))


def _page_cursor(record: Mapping[str, Any]) -> str:
    """Return an opaque cursor that remains stable when newer rows are appended."""

    payload = json.dumps(
        [str(record.get("timestamp") or ""), str(record.get("request_id") or "")],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _decode_page_cursor(cursor: Any) -> tuple[str, str] | None:
    raw = str(cursor or "").strip()
    if not raw or len(raw) > 512:
        return None
    try:
        padding = "=" * (-len(raw) % 4)
        decoded = base64.urlsafe_b64decode((raw + padding).encode("ascii"))
        value = json.loads(decoded.decode("utf-8"))
    except (UnicodeError, ValueError, TypeError, json.JSONDecodeError):
        return None
    if not isinstance(value, list) or len(value) != 2:
        return None
    timestamp, request_id = (str(part or "") for part in value)
    if not timestamp or not request_id:
        return None
    return timestamp, request_id


def _fit_record_to_line(record: Mapping[str, Any]) -> dict[str, Any]:
    """Return a persistable record whose JSON payload respects the read limit."""

    fitted = deepcopy(dict(record))
    if len(_serialized_record(fitted)) <= MAX_JSONL_LINE_CHARS:
        return fitted

    fitted["record_truncated"] = True
    truncation = fitted.setdefault("truncated", {})
    truncation["record"] = True

    def oversized() -> bool:
        return len(_serialized_record(fitted)) > MAX_JSONL_LINE_CHARS

    evidence = fitted.get("evidence")
    if isinstance(evidence, list):
        for item in evidence:
            if not isinstance(item, dict):
                continue
            for key in ("urls", "paths", "url", "path", "destination"):
                if key in item and oversized():
                    item.pop(key, None)
                    truncation["evidence"] = True
        while evidence and oversized():
            evidence.pop()
            truncation["evidence"] = True

    workspace = fitted.get("workspace")
    if isinstance(workspace, dict):
        for key in ("saved_paths", "paths", "saved_path", "path", "destination", "relative_path"):
            if key in workspace and oversized():
                workspace.pop(key, None)
                truncation["workspace"] = True

    def shrink_text(container: dict[str, Any], key: str, truncation_key: str) -> bool:
        changed = False
        while oversized() and isinstance(container.get(key), str) and container[key]:
            current = container[key]
            excess = len(_serialized_record(fitted)) - MAX_JSONL_LINE_CHARS
            remove = min(len(current), max(1, excess + 64))
            container[key] = current[:-remove]
            truncation[truncation_key] = True
            changed = True
        return changed

    if isinstance(workspace, dict):
        content_changed = shrink_text(workspace, "content", "workspace")
        if content_changed:
            workspace["content_truncated"] = True

    shrink_text(fitted, "assistant_text", "assistant_text")
    shrink_text(fitted, "user_text", "user_text")

    # Metadata is already individually bounded; this fallback only handles
    # escape-heavy adversarial values after the useful prose has been reduced.
    for container, keys, flag in (
        (workspace if isinstance(workspace, dict) else {}, tuple(_WORKSPACE_TEXT_FIELDS), "workspace"),
        (fitted, ("model", "mode"), "record"),
    ):
        for key in keys:
            shrink_text(container, key, flag)

    if oversized():
        # The required identifiers alone are far below the line limit. Keep a
        # valid, explainable row instead of writing a row the reader will drop.
        fitted["workspace"] = {}
        fitted["evidence"] = []
        fitted["assistant_text"] = ""
        fitted["user_text"] = ""
        truncation.update(
            {
                "workspace": True,
                "evidence": True,
                "assistant_text": True,
                "user_text": True,
            }
        )
    return fitted


def _strip_locations(turn: dict[str, Any]) -> bool:
    changed = False
    workspace = turn.get("workspace")
    if isinstance(workspace, dict):
        for key in tuple(workspace):
            if key in _LOCATION_FIELDS:
                workspace.pop(key, None)
                changed = True
    evidence = turn.get("evidence")
    if isinstance(evidence, list):
        for item in evidence:
            if not isinstance(item, dict):
                continue
            for key in tuple(item):
                if key in _LOCATION_FIELDS:
                    item.pop(key, None)
                    changed = True
    if changed:
        turn["locations_cleared"] = True
    return changed


class TurnStore:
    """Thread-safe, body-free JSONL ledger for frontend turn history.

    ``workspace`` and ``evidence`` are strict metadata allowlists. Raw attachment,
    screen, web, and file bodies are never accepted into the persisted schema.
    """

    def __init__(self, data_dir: Path | None = None, *, max_turns: int = MAX_TURNS, memory_only: bool = False):
        self.memory_only = bool(memory_only)
        self._rows: list[dict[str, Any]] = []
        self.data_dir = Path(data_dir) if data_dir is not None else resolve_data_dir()
        self.path = self.data_dir / TURN_LEDGER_NAME
        self.max_turns = max(1, int(max_turns))
        self._lock = threading.Lock()
        if not self.memory_only:
            self.data_dir.mkdir(parents=True, exist_ok=True)

    def append_turn(
        self,
        *,
        request_id: str | None,
        user_text: str,
        assistant_text: str,
        mode: str = "",
        model: str = "",
        latency_ms: int | float = 0,
        workspace: Mapping[str, Any] | None = None,
        evidence: Iterable[Mapping[str, Any]] | Mapping[str, Any] | None = None,
        timestamp: str | None = None,
    ) -> dict[str, Any]:
        record = _normalize_turn(
            {
                "timestamp": timestamp or _now_iso(),
                "request_id": request_id,
                "user_text": user_text,
                "assistant_text": assistant_text,
                "mode": mode,
                "model": model,
                "latency_ms": latency_ms,
                "workspace": {} if workspace is None else workspace,
                "evidence": [] if evidence is None else evidence,
            },
            generate_request_id=True,
        )
        if record is None:  # Defensive: generated timestamp/id make this unreachable.
            raise ValueError("invalid_turn")
        record = _fit_record_to_line(record)
        with self._lock:
            rows = self._read_jsonl()
            rows.append(record)
            self._write_jsonl(rows[-self.max_turns :])
        return record

    def list_turns(
        self,
        *,
        limit: int | None = None,
        newest_first: bool = False,
    ) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._read_jsonl()
        if newest_first:
            rows.reverse()
        if limit is not None:
            rows = rows[: max(0, int(limit))]
        return rows

    def list_turn_page(
        self,
        *,
        limit: int = 30,
        before: str | None = None,
        evidence_only: bool = False,
    ) -> dict[str, Any]:
        """Read one chronological page ending immediately before ``before``.

        The returned opaque cursor identifies the oldest row in this page, so
        appending newer turns cannot shift the next page.  Only the requested
        page is returned to the UI; callers never need to materialize all one
        thousand cards at startup.  ``evidence_only`` gives the Sources tab an
        independent cursor over turns that actually contain source metadata.
        """

        page_size = max(1, min(int(limit), MAX_PAGE_SIZE))
        with self._lock:
            rows = self._read_jsonl()
        if evidence_only:
            rows = [row for row in rows if row.get("evidence")]

        end = len(rows)
        if before is not None:
            target = _decode_page_cursor(before)
            if target is None:
                return {
                    "turns": [],
                    "next_cursor": None,
                    "has_more": False,
                    "remaining": 0,
                    "total": len(rows),
                    "cursor_valid": False,
                }
            end = next(
                (
                    index
                    for index, row in enumerate(rows)
                    if (row.get("timestamp"), row.get("request_id")) == target
                ),
                -1,
            )
            if end < 0:
                return {
                    "turns": [],
                    "next_cursor": None,
                    "has_more": False,
                    "remaining": 0,
                    "total": len(rows),
                    "cursor_valid": False,
                }

        start = max(0, end - page_size)
        page = rows[start:end]
        has_more = start > 0
        next_cursor = _page_cursor(page[0]) if page and has_more else None
        return {
            "turns": page,
            "next_cursor": next_cursor,
            "has_more": has_more,
            "remaining": start,
            "total": len(rows),
            "cursor_valid": True,
        }

    def get_turn(self, request_id: str) -> dict[str, Any] | None:
        target, _ = _identifier(request_id, MAX_REQUEST_ID_CHARS)
        with self._lock:
            rows = self._read_jsonl()
        return next((row for row in reversed(rows) if row["request_id"] == target), None)

    def delete_turn(self, request_id: str) -> int:
        target, _ = _identifier(request_id, MAX_REQUEST_ID_CHARS)
        with self._lock:
            rows = self._read_jsonl()
            remaining = [row for row in rows if row["request_id"] != target]
            removed = len(rows) - len(remaining)
            if removed:
                self._write_jsonl(remaining)
        return removed

    def clear_locations(self, request_id: str | None = None) -> int:
        """Remove persisted path/URL fields while keeping conversational history."""

        target = None
        if request_id is not None:
            target, _ = _identifier(request_id, MAX_REQUEST_ID_CHARS)
        with self._lock:
            rows = self._read_jsonl()
            changed = 0
            for row in rows:
                if target is not None and row["request_id"] != target:
                    continue
                if _strip_locations(row):
                    changed += 1
            if changed:
                self._write_jsonl(rows)
        return changed

    def clear(self) -> None:
        with self._lock:
            self._atomic_write("")

    def status(self) -> dict[str, Any]:
        with self._lock:
            count = len(self._read_jsonl())
        return {
            "turns_on_disk": 0 if self.memory_only else count,
            "turns_in_memory": count if self.memory_only else 0,
            "max_turns": self.max_turns,
            "path": None if self.memory_only else str(self.path),
        }

    def _read_jsonl(self) -> list[dict[str, Any]]:
        if self.memory_only:
            return deepcopy(self._rows)
        if not self.path.exists():
            return []
        rows: list[dict[str, Any]] = []
        try:
            with self.path.open("r", encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    line = line.strip()
                    if not line or len(line) > MAX_JSONL_LINE_CHARS:
                        continue
                    try:
                        raw = json.loads(line)
                    except (json.JSONDecodeError, TypeError, ValueError):
                        continue
                    record = _normalize_turn(raw)
                    if record is not None:
                        rows.append(record)
        except OSError:
            return []
        return rows[-self.max_turns :]

    def _write_jsonl(self, rows: Iterable[Mapping[str, Any]]) -> None:
        normalized = [
            _fit_record_to_line(record)
            for row in rows
            if (record := _normalize_turn(row)) is not None
        ]
        normalized = normalized[-self.max_turns :]
        text = "".join(
            _serialized_record(row) + "\n"
            for row in normalized
        )
        self._atomic_write(text)

    def _atomic_write(self, text: str) -> None:
        if self.memory_only:
            self._rows = [json.loads(line) for line in text.splitlines() if line.strip()]
            return
        self.data_dir.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(self.path)
