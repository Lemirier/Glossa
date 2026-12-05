from __future__ import annotations

import json
import math
import os
import re
import time
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, replace
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Lock, Thread
from typing import Any, Callable, Iterable
from urllib.parse import urlsplit

import requests

from app_logging import get_logger
from chat_modes import MODE_EFFORTS, TAKEOVER_VARIANTS, configured_mode_tiers, normalize_mode
from llama_runtime import QWEN4_MODEL, local_inference, local_json, private_ollama
from cancellation import (
    CancellationToken,
    RequestCancelled,
    cancellation_scope,
    current_cancellation_token,
    raise_if_cancelled,
)
from privacy import redact_sensitive_text
from openai_credentials import read_openai_api_key
from openai_responses import ResponsesError, responses_events, responses_payload, responses_http_error
from usage_tracking import current_live_output, report_metrics, usage_call


BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config" / "models.json"
LOGGER = get_logger(__name__)

DEFAULT_ACTION = "speak"
DEFAULT_INTENSITY = 0.45
DEFAULT_DURATION_MS = 1200
TRUNCATION_NOTICE = "这次回答达到模型输出上限；已生成的部分已保留，但末尾可能不完整。"
CONTEXT_SAFETY_TOKENS = 512
MESSAGE_OVERHEAD_TOKENS = 6
PROVIDER_OPEN_POLL_SECONDS = 0.05
PROVIDER_CONNECT_TIMEOUT_SECONDS = 10.0
# Ollama's ``think`` accepts a boolean or, for models whose template supports it
# (Qwen3.8 among them), a reasoning-effort level.  Qwen3.8 itself knows
# low/medium/xhigh; Ollama silently maps unknown strings to the model default.
THINKING_LEVELS = ("low", "medium", "high", "xhigh")
THINKING_LEVEL_LABELS = {"low": "浅思考", "medium": "思考", "high": "深思考", "xhigh": "深度思考"}

VALID_EMOTIONS = {"idle", "thinking", "happy", "annoyed", "sleepy"}
VALID_ACTIONS = {"speak", "think", "spark", "twitch", "sleep", "look"}
VALID_TOOL_NAMES = {
    "none",
    "screen_context",
    "screenshot",
    "record_screen",
    "file_search",
    "file_read",
    "directory_list",
    "web_search",
    "web_fetch",
    "workspace_list",
    "workspace_read",
    "workspace_write",
    "workspace_mkdir",
    "workspace_move",
    "workspace_delete",
}
# Read-only calls may share one model step. A mutation stays alone.
PARALLEL_READ_TOOLS = frozenset({
    "screen_context",
    "file_search",
    "file_read",
    "directory_list",
    "web_search",
    "web_fetch",
    "workspace_list",
    "workspace_read",
})
MAX_PARALLEL_TOOL_CALLS = 4
VALID_WORKSPACE_KINDS = {"none", "code"}
MAX_WORKSPACE_CHARS = 60000
MAX_WORKSPACE_TITLE_CHARS = 80
MAX_WORKSPACE_LANGUAGE_CHARS = 24
FENCED_CODE_PATTERN = re.compile(
    r"```(?P<language>[A-Za-z0-9_+.#-]*)[^\S\r\n]*(?:\r?\n)(?P<content>.*?)```",
    re.S,
)

MODEL_RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "text": {"type": "string"},
        "emotion": {"type": "string", "enum": sorted(VALID_EMOTIONS)},
        "action": {"type": "string", "enum": sorted(VALID_ACTIONS)},
        "intensity": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "duration_ms": {"type": "integer", "minimum": 500, "maximum": 6000},
        "tool_name": {"type": "string", "enum": sorted(VALID_TOOL_NAMES)},
        "tool_args": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "query": {"type": "string"},
                "url": {"type": "string"},
                "scope": {"type": "string"},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 10},
                "seconds": {"type": "integer", "minimum": 1, "maximum": 10},
                "analyze": {"type": "boolean"},
                "latest_file": {"type": "boolean"},
                "file_pattern": {"type": "string"},
                "force_refresh": {"type": "boolean"},
                "area": {"type": "string", "enum": ["designated"]},
                "destination": {"type": "string"},
                "content": {"type": "string"},
                "overwrite": {"type": "boolean"},
                "recursive": {"type": "boolean"},
                "files": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "content": {"type": "string"},
                        },
                        "required": ["path", "content"],
                        "additionalProperties": False,
                    },
                },
            },
            "additionalProperties": False,
        },
        "workspace": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": sorted(VALID_WORKSPACE_KINDS)},
                "title": {"type": "string"},
                "language": {"type": "string"},
                "content": {"type": "string"},
                "target": {"type": "string", "enum": ["code", "project"]},
                "relative_path": {"type": "string"},
                "project_name": {"type": "string"},
            },
            "required": ["kind", "title", "language", "content"],
            "additionalProperties": False,
        },
    },
    "required": [
        "text",
        "emotion",
        "action",
        "intensity",
        "duration_ms",
        "tool_name",
        "tool_args",
        "workspace",
    ],
    "additionalProperties": False,
}

# Code delivery remains structured so a long source file is never confused
# with chat prose.  It intentionally omits emotion/action/tool bookkeeping.
WORKSPACE_RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "workspace": MODEL_RESPONSE_SCHEMA["properties"]["workspace"],
    },
    "required": ["workspace"],
    "additionalProperties": False,
}


def _ollama_function_tool(
    name: str,
    description: str,
    properties: dict[str, Any] | None = None,
    required: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties or {},
                "required": required or [],
                "additionalProperties": False,
            },
        },
    }


_AREA_PROPERTY = {
    "type": "string",
    "enum": ["designated"],
    "description": "所有项目文件都在用户指定的文件夹内，路径相对此文件夹。",
}
_FILE_PATTERN_PROPERTY = {
    "type": "string",
    "description": "按本层文件名过滤后再排序，例如用户说 Python 文件时传 *.py。忽略大小写。",
}
_LATEST_FILE_PROPERTY = {
    "type": "boolean",
    "description": "读取目录内最近修改的一个文件时设为 true，path 传目录本身。按实际修改时间选择并打开本层文件。",
}
OLLAMA_CHAT_TOOLS = [
    _ollama_function_tool(
        "screen_context",
        "由你自主判断是否调用。当用户要求根据此刻屏幕、窗口、界面或眼前报错回答时读取一次屏幕上下文；普通问答不调用。",
        {"force_refresh": {"type": "boolean"}},
    ),
    _ollama_function_tool("screenshot", "由你自主判断是否调用。当用户要求保存当前屏幕截图时使用。"),
    _ollama_function_tool(
        "record_screen",
        "由你自主判断是否调用。当用户要求录制屏幕时使用。",
        {"seconds": {"type": "integer", "minimum": 1, "maximum": 10}},
    ),
    _ollama_function_tool(
        "file_search",
        "由你自主判断是否调用。在电脑中定位已存在的文件或文件夹；不能用于创建新文件。",
        {
            "query": {"type": "string"},
            "scope": {"type": "string", "description": "搜索的完整目录路径、指定工作区、盘符或 all。用户给出目录时传原路径。"},
        },
        ["query"],
    ),
    _ollama_function_tool(
        "file_read",
        "由你自主判断是否调用。需要查看本机文件内容，或追问上下文中的路径时，传入完整路径只读读取。目录也可以调用，程序会列出该层和下一层文件。没调用就不要声称没有文件权限。敏感凭据路径会被拒绝。",
        {"path": {"type": "string"}, "analyze": {"type": "boolean"}, "latest_file": _LATEST_FILE_PROPERTY, "file_pattern": _FILE_PATTERN_PROPERTY},
        ["path"],
    ),
    _ollama_function_tool(
        "directory_list",
        "由你自主判断是否调用。需要查看目录里有哪些文件时，传入完整路径。结果包含该层和下一层文件名；更深层可再对子目录调用。没调用就不要声称没有文件权限。",
        {"path": {"type": "string"}, "analyze": {"type": "boolean"}, "file_pattern": _FILE_PATTERN_PROPERTY},
        ["path"],
    ),
    _ollama_function_tool(
        "web_search",
        "由你自主判断是否调用。当用户要求联网搜索、查最新信息、在线核实，或问题依赖实时动态信息时使用。",
        {
            "query": {"type": "string"},
            "max_results": {"type": "integer", "minimum": 1, "maximum": 10},
        },
        ["query"],
    ),
    _ollama_function_tool(
        "web_fetch",
        "由你自主判断是否调用。读取指定 HTTP/HTTPS 网页正文（可用于读取用户给出的链接或搜索结果中的链接）。",
        {"url": {"type": "string"}},
        ["url"],
    ),
    _ollama_function_tool(
        "workspace_list",
        "由你自主判断是否调用。列出工作区目录。操作用户指定的文件夹时把 area 设为 designated。",
        {"area": _AREA_PROPERTY, "path": {"type": "string"}, "file_pattern": _FILE_PATTERN_PROPERTY},
    ),
    _ollama_function_tool(
        "workspace_read",
        "由你自主判断是否调用。读取工作区文件。操作用户指定的文件夹时把 area 设为 designated。",
        {
            "area": _AREA_PROPERTY,
            "path": {"type": "string"},
            "analyze": {"type": "boolean"},
            "latest_file": _LATEST_FILE_PROPERTY,
            "file_pattern": _FILE_PATTERN_PROPERTY,
        },
        ["path"],
    ),
    _ollama_function_tool(
        "workspace_write",
        "由你自主判断是否调用。需要在可写工作区新建、交付、续写、补全或修改文件时使用（修改已有文件时可先读取原文件再传入完整新内容写入）。操作用户指定的文件夹时把 area 设为 designated。没有调用成功就不要声称已经写入。",
        {
            "area": _AREA_PROPERTY,
            "path": {"type": "string"},
            "content": {"type": "string"},
            "overwrite": {"type": "boolean"},
            "files": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "content": {"type": "string"},
                    },
                    "required": ["path", "content"],
                    "additionalProperties": False,
                },
            },
        },
    ),
    _ollama_function_tool(
        "workspace_mkdir",
        "由你自主判断是否调用。需要在工作区创建目录时使用。操作用户指定的文件夹时把 area 设为 designated。",
        {"area": _AREA_PROPERTY, "path": {"type": "string"}},
        ["path"],
    ),
    _ollama_function_tool(
        "workspace_move",
        "由你自主判断是否调用。需要在工作区移动或重命名文件/目录时使用。操作用户指定的文件夹时把 area 设为 designated。",
        {
            "area": _AREA_PROPERTY,
            "path": {"type": "string"},
            "destination": {"type": "string"},
            "overwrite": {"type": "boolean"},
        },
        ["path", "destination"],
    ),
    _ollama_function_tool(
        "workspace_delete",
        "由你自主判断是否调用。需要删除工作区内的文件或目录时使用（程序默认移入可恢复回收站）。操作用户指定的文件夹时把 area 设为 designated。",
        {
            "area": _AREA_PROPERTY,
            "path": {"type": "string"},
            "recursive": {"type": "boolean"},
        },
        ["path"],
    ),
]

CONTEXT_TRIM_NOTICE = "\n\n[中间内容已按上下文预算省略]\n\n"


def estimate_text_tokens(text: str) -> int:
    """Estimate Qwen-family tokens conservatively without loading a tokenizer."""
    if not text:
        return 0
    utf8_estimate = math.ceil(len(text.encode("utf-8")) / 3)
    dense_ascii_estimate = math.ceil(len(re.sub(r"\s+", "", text)) / 2)
    return max(1, utf8_estimate, dense_ascii_estimate)


def estimate_message_tokens(message: dict[str, Any]) -> int:
    parts = [str(message.get("content") or "")]
    tool_name = message.get("tool_name")
    if tool_name:
        parts.append(str(tool_name))
    tool_calls = message.get("tool_calls")
    if tool_calls:
        try:
            parts.append(json.dumps(tool_calls, ensure_ascii=False, sort_keys=True, default=str))
        except (TypeError, ValueError):
            parts.append(str(tool_calls))
    return MESSAGE_OVERHEAD_TOKENS + estimate_text_tokens("\n".join(part for part in parts if part))


def estimate_messages_tokens(messages: Iterable[dict[str, str]]) -> int:
    return sum(estimate_message_tokens(message) for message in messages)


def trim_text_to_token_budget(text: str, token_budget: int) -> str:
    if token_budget <= 0:
        return ""
    if estimate_text_tokens(text) <= token_budget:
        return text

    # The user's actual question, a final negation ("不要执行") and requested
    # output format are commonly at the end.  Keeping only a prefix silently
    # reverses intent.  Preserve both ends and drop the middle instead.
    notice_tokens = estimate_text_tokens(CONTEXT_TRIM_NOTICE)
    if token_budget <= notice_tokens + 2:
        low, high = 0, len(text)
        while low < high:
            middle = (low + high + 1) // 2
            if estimate_text_tokens(text[:middle]) <= token_budget:
                low = middle
            else:
                high = middle - 1
        return text[:low].rstrip()

    def candidate(kept_chars: int) -> str:
        head_chars = max(1, int(kept_chars * 0.45))
        tail_chars = max(1, kept_chars - head_chars)
        return (
            text[:head_chars].rstrip()
            + CONTEXT_TRIM_NOTICE
            + text[-tail_chars:].lstrip()
        )

    low, high = 2, max(2, len(text) - 1)
    while low < high:
        middle = (low + high + 1) // 2
        if estimate_text_tokens(candidate(middle)) <= token_budget:
            low = middle
        else:
            high = middle - 1
    return candidate(low).rstrip()


class ModelRouterError(RuntimeError):
    def __init__(
        self,
        message: str,
        attempts: list[dict[str, str]] | None = None,
        code: str = "model_router_error",
    ):
        super().__init__(message)
        self.attempts = attempts or []
        self.code = code


@dataclass(frozen=True)
class ModelToolCall:
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ProviderStreamResult:
    content: str
    done_reason: str = "stop"
    truncated: bool = False
    tool_calls: tuple[dict[str, Any], ...] = ()
    response_items: tuple[dict[str, Any], ...] = ()


ModelEventCallback = Callable[[dict[str, Any]], None]
ProviderContentCallback = Callable[[str], None]


REJECTION_SAMPLE_CHARS = 200


def _rejection_sample(text: str) -> str:
    """Short redacted excerpt of a rejected reply, for tuning the validator.

    A rejection count alone cannot distinguish a validator that is correctly
    discarding filler from one that is throwing away good answers, and each
    rejection costs a full extra generation — so the excerpt is what makes the
    tradeoff measurable.  Model output can echo user content back, so it goes
    through the same redaction as anything else Glossa persists, and is capped
    hard.  Only emitted on the rejection path, which is rare by design.
    """

    collapsed = re.sub(r"\s+", " ", str(text or "")).strip()
    if not collapsed:
        return ""
    safe, _ = redact_sensitive_text(collapsed)
    return safe[:REJECTION_SAMPLE_CHARS]


def _safe_callback(callback: Callable[[Any], None] | None, value: Any, label: str) -> None:
    """A display/progress observer must never be able to fail generation."""

    if callback is None:
        return
    try:
        callback(value)
    except Exception as exc:
        # Full traceback is safe and necessary here: the observer is our own
        # in-process progress sink, not untrusted tool/model/web data, so there
        # is nothing to leak.  Logging only the exception class made these
        # silently dropped stream events impossible to diagnose.
        LOGGER.warning(
            "%s_callback_failed error=%s",
            label,
            exc.__class__.__name__,
            exc_info=True,
        )


class TopLevelTextStreamParser:
    """Incrementally decode only the root JSON object's ``text`` string.

    This is deliberately a small lexical parser rather than a regex.  It tracks
    container depth and JSON string escaping, so strings that merely contain
    ``\"text\"`` (or nested workspace/tool data) can never be mistaken for the
    user-visible field.  ``feed`` returns only newly decoded characters.
    """

    def __init__(self) -> None:
        self.depth = 0
        self.last_root_token = ""
        self.current_key: str | None = None
        self.in_string = False
        self.string_role = ""
        self.string_escape = False
        self.string_raw: list[str] = []
        self.target_raw: list[str] = []
        self.emitted_text = ""
        self.target_complete = False

    @staticmethod
    def _decode_string(raw: str) -> str | None:
        try:
            value = json.loads(f'"{raw}"')
        except (TypeError, ValueError):
            return None
        return value if isinstance(value, str) else None

    def _new_target_delta(self) -> str:
        decoded = self._decode_string("".join(self.target_raw))
        if decoded is None:
            return ""
        # json.loads accepts a lone high surrogate.  Do not expose it while a
        # following chunk may still complete the Unicode pair.
        if decoded and 0xD800 <= ord(decoded[-1]) <= 0xDBFF:
            decoded = decoded[:-1]
        if not decoded.startswith(self.emitted_text):
            return ""
        delta = decoded[len(self.emitted_text) :]
        self.emitted_text = decoded
        return delta

    def feed(self, chunk: str) -> str:
        if self.target_complete or not chunk:
            return ""

        deltas: list[str] = []
        target_changed = False
        for char in chunk:
            if self.in_string:
                if self.string_escape:
                    self.string_raw.append(char)
                    if self.string_role == "target":
                        self.target_raw.append(char)
                        target_changed = True
                    self.string_escape = False
                    continue
                if char == "\\":
                    self.string_raw.append(char)
                    if self.string_role == "target":
                        self.target_raw.append(char)
                        target_changed = True
                    self.string_escape = True
                    continue
                if char == '"':
                    if self.string_role == "key":
                        self.current_key = self._decode_string("".join(self.string_raw))
                    elif self.string_role == "target":
                        delta = self._new_target_delta()
                        if delta:
                            deltas.append(delta)
                        self.target_complete = True
                    self.in_string = False
                    self.string_role = ""
                    self.string_raw = []
                    continue

                self.string_raw.append(char)
                if self.string_role == "target":
                    self.target_raw.append(char)
                    target_changed = True
                continue

            if char == '"':
                self.in_string = True
                self.string_escape = False
                self.string_raw = []
                if self.depth == 1 and self.last_root_token in {"{", ","}:
                    self.string_role = "key"
                elif (
                    self.depth == 1
                    and self.last_root_token == ":"
                    and self.current_key == "text"
                ):
                    self.string_role = "target"
                else:
                    self.string_role = "other"
                continue

            if char in "{[":
                self.depth += 1
                if self.depth == 1:
                    self.last_root_token = "{"
                continue
            if char in "}]":
                self.depth = max(0, self.depth - 1)
                continue
            if self.depth == 1 and char in ":,":
                self.last_root_token = char
                if char == ",":
                    self.current_key = None

        if target_changed and not self.target_complete:
            delta = self._new_target_delta()
            if delta:
                deltas.append(delta)
        return "".join(deltas)


class _TextDeltaEmitter:
    """Coalesce token-sized text pieces into useful UI updates."""

    MIN_CHARS = 12
    MAX_CHARS = 80
    BREAK_CHARS = "\n。！？!?；;"

    def __init__(self, event_callback: ModelEventCallback | None):
        self.event_callback = event_callback
        self.parser = TopLevelTextStreamParser()
        self.pending = ""

    def feed(self, raw_content: str) -> None:
        self.pending += self.parser.feed(raw_content)
        if (
            len(self.pending) >= self.MAX_CHARS
            or (len(self.pending) >= self.MIN_CHARS and any(ch in self.pending for ch in self.BREAK_CHARS))
        ):
            self.flush()

    def flush(self) -> None:
        if not self.pending:
            return
        delta, self.pending = self.pending, ""
        _safe_callback(
            self.event_callback,
            {"type": "text_delta", "delta": delta},
            "model_event",
        )


class _InlineThinkingFilter:
    """Remove legacy ``<think>`` blocks across arbitrary stream boundaries.

    Current Ollama releases expose Qwen reasoning in ``message.thinking``.
    Older templates and replacement models may still put it in content.  The
    filter withholds partial tag prefixes, so even a split or unclosed block is
    never emitted before the complete response can be cleaned.
    """

    START = "<think>"
    END = "</think>"

    def __init__(self) -> None:
        self.pending = ""
        self.in_thinking = False

    @staticmethod
    def _suffix_prefix_length(value: str, marker: str) -> int:
        lowered = value.lower()
        maximum = min(len(lowered), len(marker) - 1)
        for length in range(maximum, 0, -1):
            if lowered.endswith(marker[:length]):
                return length
        return 0

    def feed(self, value: str) -> str:
        self.pending += str(value or "")
        visible: list[str] = []
        while self.pending:
            marker = self.END if self.in_thinking else self.START
            index = self.pending.lower().find(marker)
            if index >= 0:
                if not self.in_thinking:
                    visible.append(self.pending[:index])
                self.pending = self.pending[index + len(marker) :]
                self.in_thinking = not self.in_thinking
                continue

            keep = self._suffix_prefix_length(self.pending, marker)
            if self.in_thinking:
                # Everything except a possible split closing tag is private.
                self.pending = self.pending[-keep:] if keep else ""
            else:
                visible_end = len(self.pending) - keep
                if visible_end:
                    visible.append(self.pending[:visible_end])
                self.pending = self.pending[visible_end:]
            break
        return "".join(visible)

    def finish(self) -> str:
        if self.in_thinking:
            self.pending = ""
            return ""
        tail, self.pending = self.pending, ""
        # A response ending halfway through an opening tag is treated as an
        # interrupted private block, not displayed as raw markup.
        if tail and self.START.startswith(tail.lower()):
            return ""
        return tail


class _PlainTextDeltaEmitter:
    """Stream native Ollama ``message.content`` without JSON escaping."""

    MIN_CHARS = _TextDeltaEmitter.MIN_CHARS
    MAX_CHARS = _TextDeltaEmitter.MAX_CHARS
    BREAK_CHARS = _TextDeltaEmitter.BREAK_CHARS

    def __init__(self, event_callback: ModelEventCallback | None):
        self.event_callback = event_callback
        self.pending = ""
        self.received = ""
        self.source_received = ""
        self.thinking_filter = _InlineThinkingFilter()

    def _append_visible(self, chunk: str) -> None:
        if not chunk:
            return
        self.received += chunk
        self.pending += chunk
        if (
            len(self.pending) >= self.MAX_CHARS
            or (len(self.pending) >= self.MIN_CHARS and any(ch in self.pending for ch in self.BREAK_CHARS))
        ):
            self.flush()

    def feed(self, content: str) -> None:
        chunk = str(content or "")
        if not chunk:
            return
        self.source_received += chunk
        self._append_visible(self.thinking_filter.feed(chunk))

    def feed_complete(self, content: str) -> None:
        complete = str(content or "")
        if not self.source_received:
            self.feed(complete)
        elif complete.startswith(self.source_received):
            self.feed(complete[len(self.source_received) :])
        self._append_visible(self.thinking_filter.finish())

    def flush(self) -> None:
        if not self.pending:
            return
        delta, self.pending = self.pending, ""
        _safe_callback(
            self.event_callback,
            {"type": "text_delta", "delta": delta},
            "model_event",
        )


_PROVIDER_CONTENT_CALLBACK: ContextVar[ProviderContentCallback | None] = ContextVar(
    "glossa_provider_content_callback",
    default=None,
)
_PROVIDER_EVENTS = ContextVar("glossa_provider_events", default=None)


def inference_phase(phase, message):
    _safe_callback(_PROVIDER_EVENTS.get(), {"type": "status", "phase": phase, "message": message}, "model_event")


_PROVIDER_RESPONSE_SCHEMA: ContextVar[dict[str, Any] | None] = ContextVar(
    "glossa_provider_response_schema",
    default=MODEL_RESPONSE_SCHEMA,
)
_PROVIDER_TOOLS: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "glossa_provider_tools",
    default=None,
)
_PROVIDER_PLAIN_TEXT: ContextVar[bool] = ContextVar(
    "glossa_provider_plain_text",
    default=False,
)
# Set for one request when the question needs actual reasoning (arithmetic,
# logic, code tracing).  Tiers that normally answer without thinking then use
# their configured ``auto_thinking`` level instead; thinking tiers are unchanged.
_PROVIDER_REASONING_HINT: ContextVar[bool] = ContextVar(
    "glossa_provider_reasoning_hint",
    default=False,
)


def effective_thinking(cfg: "ModelConfig") -> bool | str:
    if cfg.thinking:
        return cfg.thinking
    if _PROVIDER_REASONING_HINT.get() and cfg.auto_thinking:
        return cfg.auto_thinking
    return False


def _close_provider_response(response: Any) -> None:
    close = getattr(response, "close", None)
    if callable(close):
        try:
            close()
        except Exception as exc:
            LOGGER.warning(
                "provider_response_close_failed error=%s",
                exc.__class__.__name__,
                exc_info=True,
            )


def post_stream_with_cancellation(
    url: str,
    *,
    payload: dict[str, Any],
    timeout: tuple[float, float],
    cancellation_token: CancellationToken | None = None,
    headers: dict[str, str] | None = None,
    allow_redirects: bool = True,
) -> requests.Response:
    """Open a streamed response without pinning the request worker on headers.

    ``requests.post(..., stream=True)`` does not expose a response object until
    the server has sent its headers, so a cancellation callback has nothing to
    close during that interval.  Open the response in a bounded daemon helper
    and poll the token from the request worker.  Cancellation therefore returns
    promptly; the helper remains bounded by Requests' explicit connect/header
    deadlines and closes any late response instead of leaking its socket.

    The response body is still consumed synchronously by
    :func:`collect_ollama_stream`, so long generations retain the configured
    inactivity timeout and normal token streaming behavior.
    """

    token = cancellation_token or current_cancellation_token()
    count_tokens = current_live_output() is not None and headers is None
    request_options = {"headers": headers} if headers else {}
    if not allow_redirects:
        request_options["allow_redirects"] = False

    def open_stream():
        if count_tokens:
            response = requests.post(url, json={**payload, "logprobs": True}, stream=True, timeout=timeout)
            if response.status_code not in (400, 422, 500, 501) or "logprob" not in response.text.lower():
                return response
            _close_provider_response(response)
            if token is not None:
                token.raise_if_cancelled("provider_token_counts_unavailable")
        return requests.post(url, json=payload, stream=True, timeout=timeout, **request_options)

    if token is None:
        return open_stream()

    outcomes: Queue[tuple[str, Any]] = Queue(maxsize=1)
    ownership_lock = Lock()
    abandoned = Event()

    def open_response() -> None:
        try:
            outcome: tuple[str, Any] = (
                "response",
                open_stream(),
            )
        except BaseException as exc:
            outcome = ("error", exc)

        late_response = None
        with ownership_lock:
            if abandoned.is_set():
                if outcome[0] == "response":
                    late_response = outcome[1]
            else:
                outcomes.put_nowait(outcome)
        if late_response is not None:
            _close_provider_response(late_response)

    private_open = private_ollama(url.partition("/api/")[0])
    if private_open:
        completed = Event()
        local_inference.opening = completed
        def open_private_response():
            try:
                open_response()
            finally:
                completed.set()
    opener = Thread(target=open_private_response if private_open else open_response, daemon=True, name="glossa-provider-open")
    opener.start()
    claimed_response = None
    try:
        while True:
            token.raise_if_cancelled("provider_waiting_for_headers")
            try:
                kind, value = outcomes.get(timeout=PROVIDER_OPEN_POLL_SECONDS)
            except Empty:
                continue
            if kind == "error":
                raise value
            claimed_response = value
            token.raise_if_cancelled("provider_headers_received")
            return claimed_response
    except BaseException:
        queued_response = None
        with ownership_lock:
            abandoned.set()
            try:
                kind, value = outcomes.get_nowait()
            except Empty:
                pass
            else:
                if kind == "response":
                    queued_response = value
        if claimed_response is not None:
            _close_provider_response(claimed_response)
        elif queued_response is not None:
            _close_provider_response(queued_response)
        raise


def _merge_stream_calls(collected: list[dict], incoming: list) -> None:
    if any(not isinstance(call, dict) for call in incoming):
        raise ModelRouterError("Invalid streamed tool call", code="provider_invalid_tool_call")
    # Providers can send a cumulative snapshot or a delta. Keep repeated
    # calls within one batch intact for the normal mutation/batch validator.
    if incoming == collected[:len(incoming)]:
        return
    overlap = min(len(collected), len(incoming))
    while overlap and collected[-overlap:] != incoming[:overlap]:
        overlap -= 1
    for call in incoming[overlap:]:
        call_id = call.get("id")
        previous = next((item for item in collected if call_id and item.get("id") == call_id), None)
        if previous is not None:
            if previous != call:
                raise ModelRouterError("Conflicting streamed tool call ID", code="provider_invalid_tool_call")
            continue
        collected.append(call)
        if len(collected) > MAX_PARALLEL_TOOL_CALLS:
            raise ModelRouterError("Too many streamed tool calls", code="provider_invalid_tool_call")


def llama_chat_messages(messages: list[dict]) -> list[dict]:
    """Translate Glossa's tool transcript to llama.cpp's OpenAI wire format."""
    wire = []
    pending: dict[str, list[str]] = {}
    for index, message in enumerate(messages):
        item = dict(message)
        if images := item.pop("images", None):
            parts = []
            for encoded in images:
                mime = next((mime for prefix, mime in (("iVBOR", "png"), ("/9j/", "jpeg"),
                            ("UklGR", "webp"), ("Qk", "bmp")) if encoded.startswith(prefix)), None)
                if mime is None:
                    raise ModelRouterError("不支持的附件图片格式")
                parts.append({"type": "image_url", "image_url": {"url": f"data:image/{mime};base64,{encoded}"}})
            parts.append({"type": "text", "text": item["content"]})
            item["content"] = parts
        if item["role"] != "tool":
            pending.clear()
        if item["role"] == "assistant" and item.get("tool_calls"):
            calls = []
            for pos, call in enumerate(item["tool_calls"]):
                function = dict(call["function"])
                arguments = function.get("arguments", {})
                if not isinstance(arguments, str):
                    function["arguments"] = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))
                call_id = call.get("id") or f"call_glossa_{index}_{pos}"
                pending.setdefault(function["name"], []).append(call_id)
                calls.append({**call, "id": call_id, "type": "function", "function": function})
            item["tool_calls"] = calls
        elif item["role"] == "tool":
            call_id = item.get("tool_call_id")
            name = item.pop("tool_name", None) or item.get("name")
            if call_id and not name:
                name = next((key for key, ids in pending.items() if call_id in ids), None)
            if name:
                item["name"] = name
                ids = pending.get(name, [])
                if not call_id and ids:
                    item["tool_call_id"] = ids.pop(0)
                elif call_id in ids:
                    ids.remove(call_id)
        wire.append(item)
    return wire


def llama_usage_metrics(frame):
    """Normalize per-request OpenAI usage and llama.cpp/Strata decode timings."""
    usage = frame.get("usage") or {}
    timings = frame.get("timings") or {}
    metrics = {}
    for source, key, dest in ((timings, "predicted_n", "eval_count"),
                              (usage, "completion_tokens", "eval_count"),
                              (usage, "prompt_tokens", "prompt_eval_count")):
        value = source.get(key)
        if type(value) is int and value >= 0:
            metrics[dest] = value
    ms = timings.get("predicted_ms")
    if type(ms) in (int, float) and math.isfinite(ms) and ms >= 0:
        metrics["eval_duration"] = round(ms * 1_000_000)
    return metrics


def llama_chat_events(lines):
    """Merge OpenAI SSE tool argument fragments before any tool can execute."""
    calls = {}
    metrics = {}
    finish = None
    for raw in lines:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        if not raw or not raw.startswith("data:"):
            continue
        data = raw[5:].strip()
        if data == "[DONE]":
            if finish:
                yield {"done": True, "done_reason": finish, "message": {"tool_calls": list(calls.values())}, **metrics}
            return
        try:
            frame = json.loads(data)
        except ValueError as exc:
            raise ModelRouterError("Invalid llama.cpp stream event", code="provider_invalid_stream") from exc
        if not isinstance(frame, dict):
            raise ModelRouterError("Invalid llama.cpp stream event", code="provider_invalid_stream")
        if frame.get("error"):
            yield {"error": frame["error"]}
            return
        frame_metrics = llama_usage_metrics(frame)
        metrics.update(frame_metrics)
        if frame_metrics:
            report_metrics(frame_metrics, publish=False)
        timings = frame.get("timings") or {}
        for choice in frame.get("choices", ()):
            finish = choice.get("finish_reason") or finish
            delta = choice.get("delta") or {}
            for fragment in delta.get("tool_calls") or ():
                index = fragment.get("index", 0)
                if type(index) is not int or not 0 <= index < MAX_PARALLEL_TOOL_CALLS:
                    raise ModelRouterError("Invalid tool index", code="provider_invalid_tool_call")
                call = calls.setdefault(index, {"function": {"name": "", "arguments": ""}})
                if fragment.get("id"):
                    call["id"] = fragment["id"]
                for key in ("name", "arguments"):
                    call["function"][key] += (fragment.get("function") or {}).get(key) or ""
            yield {"eval_count": timings.get("predicted_n"), "message": {"content": delta.get("content"),
                               "thinking": bool(delta.get("reasoning_content") or delta.get("tool_calls"))}}


def collect_ollama_stream(
    response: requests.Response,
    content_callback: ProviderContentCallback | None = None,
    cancellation_token: CancellationToken | None = None,
    *, llama_cpp: bool = False, openai_items: list[dict] | None = None,
) -> ProviderStreamResult:
    """Collect one Ollama NDJSON chat stream without discarding length-limited output."""
    token = cancellation_token or current_cancellation_token()
    chunks: list[str] = []
    saw_event = False
    completed = False
    done_reason = ""
    tool_calls: list[dict] = []
    thinking_filter = _InlineThinkingFilter()
    progress = current_live_output()
    awaiting_output = True
    close_lock = Lock()
    response_closed = False

    def close_response() -> None:
        nonlocal response_closed
        with close_lock:
            if response_closed:
                return
            response_closed = True
        close = getattr(response, "close", None)
        if callable(close):
            close()

    remove_cancel_callback: Callable[[], None] = lambda: None
    if token is not None:
        # Closing the response from the cancelling thread interrupts a worker
        # blocked inside requests/urllib3's streaming iterator.  Polling alone
        # would have to wait for the provider to emit another token or timeout.
        remove_cancel_callback = token.add_cancel_callback(close_response)

    try:
        if token is not None:
            token.raise_if_cancelled("provider_stream_start")

        lines = response.iter_lines(decode_unicode=False)
        if openai_items is not None:
            lines = responses_events(lines, openai_items)
        elif llama_cpp:
            lines = llama_chat_events(lines)
        decoded_events = llama_cpp or openai_items is not None
        for raw_line in lines:
            if token is not None:
                token.raise_if_cancelled("provider_stream_read")
            if not raw_line:
                continue
            if isinstance(raw_line, bytes):
                raw_line = raw_line.decode("utf-8")
            try:
                event = raw_line if decoded_events else json.loads(raw_line)
            except (TypeError, ValueError) as exc:
                raise ModelRouterError(
                    "Provider returned an invalid JSON stream",
                    code="provider_invalid_stream",
                ) from exc
            if not isinstance(event, dict):
                raise ModelRouterError(
                    "Provider returned an invalid stream event",
                    code="provider_invalid_stream",
                )

            saw_event = True
            if event.get("error"):
                raise ModelRouterError(
                    f"Provider stream failed: {event['error']}",
                    code="provider_stream_error",
                )
            if not llama_cpp and not event.get("done"):
                report_metrics(event, publish=False)
            message = event.get("message")
            if awaiting_output and isinstance(message, dict) and any(message.get(k) for k in ("thinking", "content", "tool_calls")):
                awaiting_output = False
                inference_phase("generating", "正在生成…")
            if progress is not None:
                count = event.get("eval_count")
                if type(count) is int and count >= 0 and (event.get("done") or count > 0):
                    if not event.get("done"):  # Final metrics are handled by report_metrics below.
                        progress.update(count, cumulative=True)
                elif isinstance(event.get("logprobs"), list) and event["logprobs"]:
                    progress.update(len(event["logprobs"]))
                elif isinstance(message, dict) and any(message.get(k) for k in ("thinking", "content", "tool_calls")):
                    progress.update(1, estimated=True)
            if isinstance(message, dict):
                # Qwen thinking is intentionally never copied into content,
                # callbacks, logs or history. Ollama exposes it separately.
                content = message.get("content")
                if content:
                    if token is not None:
                        token.raise_if_cancelled("provider_stream_token")
                    text_content = content if isinstance(content, str) else str(content)
                    visible_content = thinking_filter.feed(text_content)
                    if visible_content:
                        chunks.append(visible_content)
                        _safe_callback(content_callback, visible_content, "provider_content")
                    if token is not None:
                        token.raise_if_cancelled("provider_stream_token_delivered")
                raw_tool_calls = message.get("tool_calls")
                if isinstance(raw_tool_calls, list) and raw_tool_calls:
                    _merge_stream_calls(tool_calls, raw_tool_calls)

            if event.get("done") is True:
                report_metrics(event)
                completed = True
                done_reason = str(event.get("done_reason") or "").lower()

        if token is not None:
            token.raise_if_cancelled("provider_stream_complete")
        if not saw_event or not completed:
            raise ModelRouterError(
                "Provider stream ended before completion",
                code="provider_stream_incomplete",
            )
        if token is not None:
            token.raise_if_cancelled("provider_stream_result")
        visible_tail = thinking_filter.finish()
        if visible_tail:
            chunks.append(visible_tail)
            _safe_callback(content_callback, visible_tail, "provider_content")
        return ProviderStreamResult(
            content="".join(chunks),
            done_reason=done_reason or "stop",
            truncated=done_reason == "length",
            tool_calls=tuple(tool_calls),
            response_items=tuple(openai_items or ()),
        )
    except RequestCancelled:
        raise
    except Exception as exc:
        # Closing a live response may surface as a transport exception in the
        # generator.  Preserve the user-visible cause instead of treating that
        # expected interruption as a provider failure eligible for fallback.
        if token is not None and token.is_cancelled:
            raise RequestCancelled(token.request_id, "provider_stream_closed") from exc
        raise
    finally:
        remove_cancel_callback()
        close_response()


def coerce_provider_result(value: str | ProviderStreamResult) -> ProviderStreamResult:
    """Keep compatibility with tests/custom providers that still return plain text."""

    if isinstance(value, ProviderStreamResult):
        return value
    return ProviderStreamResult(content=str(value or ""))


def _matches_json_schema_type(value: Any, expected: Any) -> bool:
    if isinstance(expected, list):
        return any(_matches_json_schema_type(value, item) for item in expected)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        # Python integers are arbitrary precision and always represent finite
        # JSON numbers.  Converting a model-supplied huge integer to float just
        # to call isfinite() can itself overflow.
        return isinstance(value, int) or math.isfinite(value)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    return False


def _matches_json_schema(value: Any, schema: Any) -> bool:
    """Validate the small JSON-Schema subset used by Ollama function tools."""

    if isinstance(schema, bool):
        return schema
    if not isinstance(schema, dict):
        return False

    expected_type = schema.get("type")
    if expected_type is not None and not _matches_json_schema_type(value, expected_type):
        return False

    enum = schema.get("enum")
    if enum is not None:
        if not isinstance(enum, list) or value not in enum:
            return False

    if isinstance(value, dict):
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        additional = schema.get("additionalProperties", True)
        if not isinstance(properties, dict) or not isinstance(required, list):
            return False
        if any(not isinstance(name, str) or name not in value for name in required):
            return False
        for name, item in value.items():
            if not isinstance(name, str):
                return False
            item_schema = properties.get(name)
            if item_schema is not None:
                if not _matches_json_schema(item, item_schema):
                    return False
                continue
            if additional is False:
                return False
            if isinstance(additional, dict) and not _matches_json_schema(item, additional):
                return False
            if additional is not True and not isinstance(additional, dict):
                return False

    if isinstance(value, list):
        minimum_items = schema.get("minItems")
        maximum_items = schema.get("maxItems")
        if isinstance(minimum_items, int) and len(value) < minimum_items:
            return False
        if isinstance(maximum_items, int) and len(value) > maximum_items:
            return False
        item_schema = schema.get("items")
        if item_schema is not None and any(
            not _matches_json_schema(item, item_schema) for item in value
        ):
            return False

    if isinstance(value, str):
        minimum_length = schema.get("minLength")
        maximum_length = schema.get("maxLength")
        if isinstance(minimum_length, int) and len(value) < minimum_length:
            return False
        if isinstance(maximum_length, int) and len(value) > maximum_length:
            return False

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        minimum = schema.get("minimum")
        maximum = schema.get("maximum")
        if isinstance(minimum, (int, float)) and value < minimum:
            return False
        if isinstance(maximum, (int, float)) and value > maximum:
            return False

    return True


def _provided_tool_parameter_schemas(
    tools: Iterable[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    schemas: dict[str, dict[str, Any]] = {}
    for raw_tool in tools:
        if not isinstance(raw_tool, dict) or raw_tool.get("type") != "function":
            continue
        function = raw_tool.get("function")
        if not isinstance(function, dict):
            continue
        name = str(function.get("name") or "").strip()
        parameters = function.get("parameters")
        if name in VALID_TOOL_NAMES and name != "none" and isinstance(parameters, dict):
            schemas[name] = parameters
    return schemas


def _parse_one_native_tool_call(
    raw_call: dict[str, Any],
    parameter_schemas: dict[str, dict[str, Any]] | None,
) -> ModelToolCall:
    function = raw_call.get("function")
    if not isinstance(function, dict):
        raise ModelRouterError("Provider returned an invalid tool call", code="provider_invalid_tool_call")
    name = str(function.get("name") or "").strip()
    if name not in VALID_TOOL_NAMES or name == "none":
        raise ModelRouterError("Provider selected an unknown tool", code="provider_invalid_tool_call")
    if parameter_schemas is not None and name not in parameter_schemas:
        raise ModelRouterError(
            "Provider selected a tool that was not offered for this request",
            code="provider_invalid_tool_call",
        )
    arguments = function.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except (TypeError, ValueError) as exc:
            raise ModelRouterError(
                "Provider returned invalid tool arguments",
                code="provider_invalid_tool_call",
            ) from exc
    if not isinstance(arguments, dict):
        raise ModelRouterError("Provider returned invalid tool arguments", code="provider_invalid_tool_call")
    parameter_schema = None if parameter_schemas is None else parameter_schemas.get(name)
    if parameter_schema is not None and not _matches_json_schema(arguments, parameter_schema):
        raise ModelRouterError(
            "Provider returned tool arguments that do not match the offered schema",
            code="provider_invalid_tool_call",
        )
    return ModelToolCall(name=name, arguments=dict(arguments))


def parse_native_tool_call_list(
    value: tuple[dict[str, Any], ...],
    allowed_tools: Iterable[dict[str, Any]] | None = None,
) -> tuple[ModelToolCall, ...]:
    """Parse one step of native calls.

    Zero calls is an ordinary answer. One call may be any offered tool.
    Two to four calls are accepted only when every call is read-only.
    A mutation combined with anything else, more than one mutation, or more
    than four calls is rejected before anything runs.
    """

    if not value:
        return ()
    if len(value) > MAX_PARALLEL_TOOL_CALLS:
        raise ModelRouterError(
            "Provider returned more than 4 tool calls in one step",
            code="provider_invalid_tool_call",
        )
    parameter_schemas = None
    if allowed_tools is not None:
        parameter_schemas = _provided_tool_parameter_schemas(allowed_tools)
    calls = tuple(_parse_one_native_tool_call(raw_call, parameter_schemas) for raw_call in value)
    if len(calls) > 1 and any(call.name not in PARALLEL_READ_TOOLS for call in calls):
        raise ModelRouterError(
            "Provider returned multiple tool calls; only read-only tools can run together",
            code="provider_invalid_tool_call",
        )
    return calls


def parse_native_tool_calls(
    value: tuple[dict[str, Any], ...],
    allowed_tools: Iterable[dict[str, Any]] | None = None,
) -> ModelToolCall | None:
    """Parse exactly one native call.

    ``allowed_tools=None`` preserves the historical public helper behavior for
    callers that only need syntax parsing.  Generation uses
    ``parse_native_tool_call_list`` so a read-only batch can pass through.
    """

    calls = parse_native_tool_call_list(value, allowed_tools)
    if not calls:
        return None
    if len(calls) != 1:
        raise ModelRouterError(
            "Provider returned multiple tool calls; only one is allowed per step",
            code="provider_invalid_tool_call",
        )
    return calls[0]


def classify_model_error(exc: Exception) -> str:
    if isinstance(exc, RequestCancelled):
        return exc.code
    if isinstance(exc, ModelRouterError):
        return exc.code
    if isinstance(exc, requests.Timeout):
        return "provider_timeout"
    if isinstance(exc, requests.ConnectionError):
        return "provider_unreachable"
    if isinstance(exc, requests.HTTPError):
        return "provider_http_error"
    if isinstance(exc, requests.RequestException):
        return "provider_request_error"
    return exc.__class__.__name__


def summarize_attempt_failure(attempts: list[dict[str, str]]) -> str:
    errors = [item.get("error", "") for item in attempts if item.get("status") != "ok"]
    if errors and all(error == "response_quality" for error in errors):
        return "response_quality"
    for code in (
        "provider_unreachable",
        "provider_timeout",
        "provider_http_error",
        "provider_stream_incomplete",
        "provider_invalid_stream",
        "provider_invalid_tool_call",
        "provider_stream_error",
        "provider_request_error",
    ):
        if code in errors:
            return code
    return errors[-1] if errors else "model_router_failed"


@dataclass(frozen=True)
class ModelConfig:
    tier: str
    label: str
    provider: str
    model_name: str
    base_url: str
    timeout: float
    max_tokens: int
    context_length: int
    temperature: float
    repeat_penalty: float = 1.08
    repeat_last_n: int = 64
    thinking: bool | str = False
    top_p: float = 0.9
    top_k: int = 20
    presence_penalty: float | None = None
    # Thinking level to use for this tier when a request is flagged as needing
    # reasoning (see effective_thinking).  False keeps the tier non-thinking.
    auto_thinking: bool | str = False
    chat_instructions: str = ""

    @property
    def chat_url(self) -> str:
        if self.provider != "ollama":
            raise ModelRouterError(f"Unsupported provider: {self.provider}")
        return self.base_url.rstrip("/") + "/api/chat"

    @property
    def thinking_enabled(self) -> bool:
        return bool(self.thinking)

    @property
    def uses_qwen4_runtime(self) -> bool:
        return self.provider in ("llamacpp", "strata") and self.model_name == QWEN4_MODEL

    def llama_template_kwargs(self, effort):
        if self.uses_qwen4_runtime:
            # Glossa's existing three slider positions map to the native template.
            effort = {"medium": "high", "none": "off", False: "off", True: "high"}.get(effort, effort)
            if effort == "off":
                return {"enable_thinking": False, "reasoning_effort": "off"}
        return {"reasoning_effort": effort or "none"}

    @property
    def thinking_label(self) -> str:
        if not self.thinking:
            return "不思考"
        if isinstance(self.thinking, str):
            return THINKING_LEVEL_LABELS.get(self.thinking, f"思考·{self.thinking}")
        return "思考"

    def sampling_options(self) -> dict[str, Any]:
        options: dict[str, Any] = {
            "temperature": self.temperature,
            "top_p": self.top_p,
            "top_k": self.top_k,
            "repeat_penalty": self.repeat_penalty,
            "repeat_last_n": self.repeat_last_n,
        }
        if self.presence_penalty is not None:
            options["presence_penalty"] = self.presence_penalty
        return options


def parse_thinking_setting(value: Any, tier: str) -> bool | str:
    """Validate ``models.<tier>.thinking``: a boolean or a reasoning-effort level."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        level = value.strip().casefold()
        if level in THINKING_LEVELS:
            return level
    raise ValueError(
        f"models.{tier}.thinking must be true/false or one of {', '.join(THINKING_LEVELS)}"
    )


def input_token_budget(cfg: ModelConfig) -> int:
    return max(256, cfg.context_length - cfg.max_tokens - CONTEXT_SAFETY_TOKENS)


_OUTPUT_BUDGET: ContextVar[int | None] = ContextVar("glossa_output_budget", default=None)
_ROLLING_TURN = ContextVar("glossa_rolling_turn", default=None)
_STRATA_REQUESTED = ContextVar("glossa_strata_requested", default=False)


def budgeted_config(cfg: ModelConfig) -> ModelConfig:
    cap = _OUTPUT_BUDGET.get()
    return replace(cfg, max_tokens=min(cfg.max_tokens, cap)) if cap else cfg


def _protected_tail_start(messages: list[dict[str, Any]]) -> int:
    """Index of the current user turn plus the tool exchange that follows it.

    A trailing retry user message stays with the tool calls it comments on.
    History before that index can be dropped. The exchange itself cannot be
    split, or a tool result would be sent without its assistant tool_calls.
    """

    last_user = 0
    for index, message in enumerate(messages):
        if message.get("role") == "user":
            last_user = index
    if last_user > 0 and messages[last_user - 1].get("role") == "tool":
        cursor = last_user - 1
        while cursor > 0 and messages[cursor].get("role") in {"tool", "assistant"}:
            cursor -= 1
        if messages[cursor].get("role") == "user":
            return cursor
        return cursor + 1
    return last_user


def fit_messages_to_context(messages: list[dict[str, Any]], cfg: ModelConfig) -> list[dict[str, Any]]:
    """Keep the current turn and discard the oldest complete turns first."""
    fitted = [dict(message) for message in messages]
    budget = input_token_budget(cfg)

    while len(fitted) > 2 and estimate_messages_tokens(fitted) > budget:
        protected = _protected_tail_start(fitted)
        if protected <= 1:
            break
        end = 2
        role = fitted[1].get("role")
        if role == "assistant" and fitted[1].get("tool_calls"):
            while end < protected and fitted[end].get("role") == "tool":
                end += 1
        elif role == "tool":
            while end < protected and fitted[end].get("role") == "tool":
                end += 1
        elif role == "user" and end < protected and fitted[2].get("role") == "assistant":
            end = 3
            if fitted[2].get("tool_calls"):
                while end < protected and fitted[end].get("role") == "tool":
                    end += 1
        end = min(end, protected)
        if end <= 1:
            break
        del fitted[1:end]

    if fitted and estimate_messages_tokens(fitted) > budget:
        target = len(fitted) - 1
        last_tokens = estimate_text_tokens(str(fitted[target].get("content") or ""))
        protected = _protected_tail_start(fitted)
        if last_tokens <= MESSAGE_OVERHEAD_TOKENS and protected < target:
            target = max(
                range(protected, len(fitted)),
                key=lambda index: estimate_text_tokens(str(fitted[index].get("content") or "")),
            )
        others = fitted[:target] + fitted[target + 1 :]
        fixed_tokens = estimate_messages_tokens(others)
        content_budget = max(1, budget - fixed_tokens - MESSAGE_OVERHEAD_TOKENS)
        fitted[target]["content"] = trim_text_to_token_budget(
            str(fitted[target].get("content") or ""),
            content_budget,
        )

    return fitted


def llama_prompt_tokens(url: str, headers: dict, payload: dict, timeout: tuple) -> int:
    """Measure the same tool definitions, reasoning mode and chat template used for inference."""
    root = url.rsplit("/", 3)[0]
    token = current_cancellation_token()

    def post(endpoint, data):
        raise_if_cancelled("counting_prompt")
        response = post_stream_with_cancellation(
            root + endpoint, payload=data, headers=headers, timeout=timeout, cancellation_token=token,
        )
        unregister = token.add_cancel_callback(response.close) if token is not None else None
        try:
            response.raise_for_status()
            return response.json()
        finally:
            if unregister is not None:
                unregister()
            response.close()

    if payload.get("model") == QWEN4_MODEL:
        endpoint = "/v1/chat/completions" if payload.get("glossa_count_only") else "/v1/chat/completions/input_tokens"
        count = post(endpoint, payload).get("input_tokens")
        if type(count) is not int or count < 0:
            raise ModelRouterError("Invalid Qwen4 prompt token count", code="provider_invalid_stream")
        return count
    rendered = post("/apply-template", payload)
    if not isinstance(rendered.get("prompt"), str):
        raise ModelRouterError("Invalid rendered llama.cpp prompt", code="provider_invalid_stream")
    result = post("/tokenize", {"content": rendered["prompt"], "add_special": True, "parse_special": True})
    if not isinstance(result.get("tokens"), list):
        raise ModelRouterError("Invalid llama.cpp token count", code="provider_invalid_stream")
    return len(result["tokens"])


def fit_llama_prompt(messages: list[dict], budget: int, count: Callable[[list[dict]], int]) -> list[dict]:
    if count(messages) <= budget:
        return messages

    # Each cut begins at a user turn. An assistant tool call and its replies
    # (including a retry after the replies) must travel together.
    prefix = int(bool(messages) and messages[0]["role"] == "system")
    current = _protected_tail_start(messages)
    cuts = [i for i in range(prefix + 1, current + 1) if messages[i]["role"] == "user"]
    low, high = 0, len(cuts)
    best = None
    while low < high:
        mid = (low + high) // 2
        candidate = messages[:prefix] + messages[cuts[mid]:]
        if count(candidate) <= budget:
            best = candidate
            high = mid
        else:
            low = mid + 1
    if best is not None:
        return best
    required = messages[:prefix] + messages[cuts[-1]:] if cuts else messages

    # Keep the user's request, system instructions and tool arguments intact.
    # Short tool replies survive while the longest file excerpts give up space.
    tool_text = {i: m["content"] for i, m in enumerate(required)
                 if m["role"] == "tool" and isinstance(m.get("content"), str) and m["content"]}

    def excerpts(limit):
        fitted = list(required)
        for i, content in tool_text.items():
            if len(content) > limit + len(CONTEXT_TRIM_NOTICE):
                head = limit // 2
                tail_start = len(content) - (limit - head)
                fitted[i] = {**required[i], "content": content[:head] + CONTEXT_TRIM_NOTICE + content[tail_start:]}
        return fitted

    best = excerpts(0)
    if not tool_text or count(best) > budget:
        raise ModelRouterError("Required messages exceed the prompt budget", code="provider_context_overflow")
    low, high = 0, max(map(len, tool_text.values()))
    while high - low > 128:
        mid = (low + high) // 2
        candidate = excerpts(mid)
        if count(candidate) <= budget:
            low, best = mid, candidate
        else:
            high = mid
    return best


def empty_workspace() -> dict[str, str]:
    return {"kind": "none", "title": "", "language": "", "content": ""}


def normalize_workspace(value: Any) -> dict[str, Any]:
    """Validate model-owned workspace data without applying prose cleanup to code."""
    if not isinstance(value, dict):
        return empty_workspace()

    raw_content = value.get("content")
    content = raw_content if isinstance(raw_content, str) else ""
    content = content[:MAX_WORKSPACE_CHARS].rstrip()

    kind = str(value.get("kind") or "none").strip().lower()
    if kind not in VALID_WORKSPACE_KINDS:
        kind = "none"

    language = re.sub(r"[^A-Za-z0-9_+.#-]", "", str(value.get("language") or "").strip())
    language = language[:MAX_WORKSPACE_LANGUAGE_CHARS]

    # Small models occasionally wrap workspace.content in a Markdown fence even
    # though the schema asks for raw code. Strip only a complete outer fence.
    fenced = FENCED_CODE_PATTERN.fullmatch(content.strip())
    if fenced is not None:
        content = fenced.group("content")[:MAX_WORKSPACE_CHARS].rstrip()
        language = language or fenced.group("language")[:MAX_WORKSPACE_LANGUAGE_CHARS]

    if kind != "code" or not content.strip():
        return empty_workspace()

    title = re.sub(r"[\r\n]+", " ", str(value.get("title") or "")).strip()
    title = title[:MAX_WORKSPACE_TITLE_CHARS] or "代码草稿"
    result = {
        "kind": "code",
        "title": title,
        "language": language or "text",
        "content": content,
    }
    target = str(value.get("target") or "").strip().lower()
    if target in {"code", "project"}:
        result["target"] = target
    relative_path = re.sub(r"[\r\n]+", "", str(value.get("relative_path") or "")).strip()
    if relative_path:
        result["relative_path"] = relative_path[:260]
    project_name = re.sub(r"[\r\n]+", " ", str(value.get("project_name") or "")).strip()
    if project_name:
        result["project_name"] = project_name[:80]
    if value.get("truncated") is True:
        result["truncated"] = True
    return result


def split_fenced_workspace(text: str) -> tuple[str, dict[str, str]]:
    """Recover the longest fenced block when a model puts code in narrative text."""
    matches = list(FENCED_CODE_PATTERN.finditer(text or ""))
    if not matches:
        return text, empty_workspace()

    selected = max(matches, key=lambda item: len(item.group("content")))
    prose = FENCED_CODE_PATTERN.sub("", text).strip()
    workspace = normalize_workspace(
        {
            "kind": "code",
            "title": "代码草稿",
            "language": selected.group("language"),
            "content": selected.group("content"),
        }
    )
    return prose, workspace


@dataclass
class ModelOutput:
    text: str
    emotion: str = "idle"
    action: str = DEFAULT_ACTION
    intensity: float = DEFAULT_INTENSITY
    duration_ms: int = DEFAULT_DURATION_MS
    tool_name: str = "none"
    tool_args: dict[str, Any] | None = None
    tool_calls: list[dict[str, Any]] | None = None
    mode: str = "normal"
    model_tier: str = ""
    model_name: str = ""
    provider: str = ""
    fallback_from: str | None = None
    raw_text: str = ""
    latency_ms: int = 0
    attempts: list[dict[str, str]] | None = None
    workspace: dict[str, Any] | None = None
    truncated: bool = False
    truncation_reason: str | None = None
    # In-flight Responses API function continuation only; excluded from to_response().
    response_items: tuple[dict[str, Any], ...] = ()

    def to_response(self) -> dict[str, Any]:
        workspace = normalize_workspace(self.workspace)
        if workspace["kind"] == "code" and self.workspace:
            # Provider parsing strips these fields. Only the local save operation sets them.
            for key in ("saved", "saved_path", "saved_paths", "save_error"):
                if key in self.workspace:
                    workspace[key] = self.workspace[key]
        return {
            "text": self.text,
            "emotion": self.emotion,
            "action": self.action,
            "intensity": self.intensity,
            "duration_ms": self.duration_ms,
            "tool_name": self.tool_name,
            "tool_args": self.tool_args or {},
            "mode": self.mode,
            "used_model": self.model_name,
            "fallback_from": self.fallback_from,
            "model_tier": self.model_tier,
            "model": self.model_name,
            "provider": self.provider,
            "raw_len": len(self.raw_text),
            "model_latency_ms": self.latency_ms,
            "model_attempts": self.attempts or [],
            "workspace": workspace,
            "truncated": self.truncated,
            "truncation_reason": self.truncation_reason,
        }


def parse_json_object(raw_text: str) -> dict[str, Any] | None:
    stripped = raw_text.strip()
    candidates = [stripped]
    if stripped.startswith("```") and stripped.endswith("```"):
        lines = stripped.splitlines()
        candidates.append("\n".join(lines[1:-1]).strip())

    first_brace = stripped.find("{")
    last_brace = stripped.rfind("}")
    if first_brace >= 0 and last_brace > first_brace:
        candidates.append(stripped[first_brace : last_brace + 1])

    for candidate in candidates:
        if not candidate:
            continue
        try:
            payload = json.loads(candidate)
        except (TypeError, ValueError):
            continue
        if isinstance(payload, dict):
            return payload
    return None


def parse_model_content(raw_text: str, normalize_text) -> dict[str, Any]:
    """Parse model-owned semantics; malformed output is text-only and tool-free."""
    payload = parse_json_object(raw_text)
    response_keys = {"text", "emotion", "action", "tool_name", "tool_args", "workspace"}
    legacy_response_keys = {
        "text",
        "emotion",
        "action",
        "intensity",
        "duration_ms",
        "tool_name",
        "tool_args",
    }
    fenced_document = FENCED_CODE_PATTERN.fullmatch(raw_text.strip()) is not None
    if payload is not None and (
        not response_keys.intersection(payload)
        or (fenced_document and not legacy_response_keys.issubset(payload))
    ):
        # A fenced JSON example is code, not a malformed semantic response object.
        payload = None
    if payload is None:
        prose, workspace = split_fenced_workspace(raw_text)
        if workspace["kind"] == "code" and not prose.strip():
            prose = "代码已经放进工作区了。"
        return {
            "text": normalize_text(prose),
            "emotion": "idle",
            "action": DEFAULT_ACTION,
            "intensity": DEFAULT_INTENSITY,
            "duration_ms": DEFAULT_DURATION_MS,
            "tool_name": "none",
            "tool_args": {},
            "workspace": workspace,
        }

    prose, fenced_workspace = split_fenced_workspace(str(payload.get("text") or ""))
    workspace = normalize_workspace(payload.get("workspace"))
    if workspace["kind"] == "none" and fenced_workspace["kind"] == "code":
        workspace = fenced_workspace
    if workspace["kind"] == "code" and not prose.strip():
        prose = "代码已经放进工作区了。"

    text = normalize_text(prose)
    emotion = str(payload.get("emotion") or "idle")
    action = str(payload.get("action") or DEFAULT_ACTION)
    tool_name = str(payload.get("tool_name") or "none")
    tool_args = payload.get("tool_args")

    if emotion not in VALID_EMOTIONS:
        emotion = "idle"
    if action not in VALID_ACTIONS:
        action = DEFAULT_ACTION
    if tool_name not in VALID_TOOL_NAMES:
        tool_name = "none"
    if not isinstance(tool_args, dict):
        tool_args = {}

    try:
        intensity = max(0.0, min(float(payload.get("intensity")), 1.0))
    except (TypeError, ValueError):
        intensity = DEFAULT_INTENSITY
    try:
        duration_ms = max(500, min(int(payload.get("duration_ms")), 6000))
    except (TypeError, ValueError):
        duration_ms = DEFAULT_DURATION_MS

    return {
        "text": text,
        "emotion": emotion,
        "action": action,
        "intensity": intensity,
        "duration_ms": duration_ms,
        "tool_name": tool_name,
        "tool_args": tool_args,
        "workspace": workspace,
    }


def parse_native_model_content(
    provider_result: ProviderStreamResult,
    normalize_text,
    allowed_tools: Iterable[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Convert native Ollama content/tool fields to the stable Glossa envelope."""

    tool_calls: tuple[ModelToolCall, ...] = ()
    if not provider_result.truncated:
        tool_calls = parse_native_tool_call_list(provider_result.tool_calls, allowed_tools)
    first = tool_calls[0] if tool_calls else None
    return {
        "text": normalize_text(provider_result.content),
        "emotion": "idle",
        "action": DEFAULT_ACTION,
        "intensity": DEFAULT_INTENSITY,
        "duration_ms": DEFAULT_DURATION_MS,
        "tool_name": first.name if first else "none",
        "tool_args": first.arguments if first else {},
        "tool_calls": [{"name": call.name, "arguments": call.arguments} for call in tool_calls],
        "workspace": empty_workspace(),
    }


def find_json_key_value(raw_text: str, key: str, start: int = 0) -> int | None:
    """Find a JSON object key outside string values and return its value offset."""

    index = max(0, start)
    while index < len(raw_text):
        if raw_text[index] != '"':
            index += 1
            continue

        token_start = index
        index += 1
        escaped = False
        while index < len(raw_text):
            char = raw_text[index]
            index += 1
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                break
        else:
            return None

        token_literal = raw_text[token_start:index]
        try:
            token = json.loads(token_literal)
        except (TypeError, ValueError):
            continue
        cursor = index
        while cursor < len(raw_text) and raw_text[cursor].isspace():
            cursor += 1
        if token == key and cursor < len(raw_text) and raw_text[cursor] == ":":
            return cursor + 1

    return None


def extract_json_string_field(raw_text: str, key: str, start: int = 0) -> str:
    """Decode a JSON string field even when the surrounding document is cut off."""

    value_start = find_json_key_value(raw_text, key, start)
    if value_start is None:
        return ""

    characters: list[str] = []
    index = value_start
    while index < len(raw_text) and raw_text[index].isspace():
        index += 1
    if index >= len(raw_text) or raw_text[index] != '"':
        return ""
    index += 1
    escapes = {"\"": "\"", "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
    while index < len(raw_text):
        char = raw_text[index]
        index += 1
        if char == '"':
            break
        if char != "\\":
            characters.append(char)
            continue
        if index >= len(raw_text):
            break

        escaped = raw_text[index]
        index += 1
        if escaped != "u":
            characters.append(escapes.get(escaped, escaped))
            continue

        digits = raw_text[index : index + 4]
        if len(digits) < 4 or not re.fullmatch(r"[0-9A-Fa-f]{4}", digits):
            break
        index += 4
        codepoint = int(digits, 16)
        if 0xD800 <= codepoint <= 0xDBFF and raw_text[index : index + 2] == "\\u":
            low_digits = raw_text[index + 2 : index + 6]
            if re.fullmatch(r"[0-9A-Fa-f]{4}", low_digits or ""):
                low = int(low_digits, 16)
                if 0xDC00 <= low <= 0xDFFF:
                    codepoint = 0x10000 + ((codepoint - 0xD800) << 10) + (low - 0xDC00)
                    index += 6
        if not 0xD800 <= codepoint <= 0xDFFF:
            characters.append(chr(codepoint))

    return "".join(characters)


def parse_truncated_model_content(raw_text: str, normalize_text) -> dict[str, Any]:
    """Recover useful prose/code from a schema-shaped JSON document cut mid-string."""

    if parse_json_object(raw_text) is not None:
        parsed = parse_model_content(raw_text, normalize_text)
        if isinstance(parsed.get("workspace"), dict) and parsed["workspace"].get("kind") == "code":
            parsed["workspace"]["truncated"] = True
        return parsed

    text = extract_json_string_field(raw_text, "text")
    workspace: dict[str, Any] = empty_workspace()
    section_start = find_json_key_value(raw_text, "workspace")
    if section_start is not None:
        content = extract_json_string_field(raw_text, "content", section_start)
        if content:
            candidate: dict[str, Any] = {
                "kind": "code",
                "title": extract_json_string_field(raw_text, "title", section_start) or "未完成代码",
                "language": extract_json_string_field(raw_text, "language", section_start) or "text",
                "content": content,
                "truncated": True,
            }
            for field in ("target", "relative_path", "project_name"):
                value = extract_json_string_field(raw_text, field, section_start)
                if value:
                    candidate[field] = value
            workspace = normalize_workspace(candidate)

    # If the provider was not producing the configured JSON schema, retain its
    # partial plain text verbatim.  A cut JSON envelope without a recoverable text
    # field is represented by the explicit truncation notice instead of leaking
    # braces and escape sequences into the chat bubble.
    if not text and not raw_text.lstrip().startswith("{"):
        text = raw_text
    normalized_text = normalize_text(text)
    if workspace.get("kind") == "code" and not normalized_text.strip():
        normalized_text = "代码已保留到工作区。"

    return {
        "text": normalized_text,
        "emotion": "annoyed",
        "action": "twitch",
        "intensity": 0.72,
        "duration_ms": 1600,
        "tool_name": "none",
        "tool_args": {},
        "workspace": workspace,
    }


def _inkling_chat_instructions(provider: str, model_name: str) -> str:
    if provider != "llamacpp" or not re.fullmatch(r"Inkling-2-Mini(?:[-:].+)?", model_name, re.I):
        return ""
    try:
        directory = CONFIG_PATH.parent
        core = (directory / "inkling_core.md").read_text(encoding="utf-8-sig").strip()
        reply = (directory / "inkling_reply.md").read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeError) as exc:
        LOGGER.warning("inkling_profile_unavailable reason=%s", type(exc).__name__)
        return ""
    return "\n\n".join(part for part in (core, reply) if part)


def load_model_settings(path: Path = CONFIG_PATH) -> tuple[dict[str, ModelConfig], str, str, list[str]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    models = data.get("models", {})
    configs: dict[str, ModelConfig] = {}
    for tier, cfg in models.items():
        thinking = parse_thinking_setting(cfg.get("thinking", False), tier)
        auto_thinking = parse_thinking_setting(cfg.get("auto_thinking", False), tier)
        presence_penalty = cfg.get("presence_penalty")
        base_url = str(cfg["base_url"])
        owned_url = os.getenv("GLOSSA_PRIVATE_OLLAMA_URL")
        if (cfg["provider"] == "ollama" and private_ollama(owned_url)
                and urlsplit(base_url).hostname in {"localhost", "127.0.0.1", "::1"}):
            base_url = owned_url
        model_name = str(cfg["model_name"])
        if cfg["provider"] == "openai" and cfg.get("model_env"):
            model_name = os.getenv(cfg["model_env"], "").strip() or model_name
        configs[tier] = ModelConfig(
            tier=tier,
            label=str(cfg.get("label", tier)),
            provider=str(cfg["provider"]),
            model_name=model_name,
            base_url=base_url,
            timeout=float(cfg["timeout"]),
            max_tokens=int(cfg["max_tokens"]),
            context_length=int(cfg["context_length"]),
            temperature=float(cfg.get("temperature", 0.7)),
            repeat_penalty=float(cfg.get("repeat_penalty", 1.08)),
            repeat_last_n=int(cfg.get("repeat_last_n", 64)),
            thinking=thinking,
            top_p=float(cfg.get("top_p", 0.9)),
            top_k=int(cfg.get("top_k", 20)),
            presence_penalty=None if presence_penalty is None else float(presence_penalty),
            auto_thinking=auto_thinking,
            chat_instructions=_inkling_chat_instructions(str(cfg["provider"]), str(cfg["model_name"])),
        )

    default_mode = str(data.get("default_mode") or data.get("default_tier") or "medium")
    if default_mode not in configs:
        default_mode = next(iter(configs), "medium")

    serious_mode = str(data.get("serious_mode", "large"))
    if serious_mode not in configs:
        serious_mode = default_mode

    configured_order = data.get("fallback_order", ["large", "medium"])
    fallback_order = [str(tier) for tier in configured_order if str(tier) in configs]
    if not fallback_order:
        fallback_order = list(configs)

    return configs, default_mode, serious_mode, fallback_order


def load_model_configs(path: Path = CONFIG_PATH) -> dict[str, ModelConfig]:
    configs, _, _, _ = load_model_settings(path)
    return configs


_MODEL_VARIANT: ContextVar[str | None] = ContextVar("glossa_model_variant", default=None)


def current_model_variant() -> str | None:
    return _MODEL_VARIANT.get()


@contextmanager
def use_model_variant(variant: str | None):
    if variant is not None and variant not in TAKEOVER_VARIANTS:
        raise ValueError("Unsupported remote model variant")
    binding = _MODEL_VARIANT.set(variant)
    try:
        yield
    finally:
        _MODEL_VARIANT.reset(binding)


class ModelRouter:
    def __init__(self, config_path: Path = CONFIG_PATH):
        self.config_path = config_path
        self.configs, self.default_mode, self.serious_mode, self.fallback_order = load_model_settings(config_path)

    def reload(self) -> None:
        self.configs, self.default_mode, self.serious_mode, self.fallback_order = load_model_settings(self.config_path)

    def model_summary(self) -> dict[str, str]:
        return {tier: cfg.model_name for tier, cfg in self.configs.items()}

    @property
    def mode_tiers(self) -> dict[str, str]:
        return configured_mode_tiers(self.default_mode, self.serious_mode, self.configs)

    def tier_for_mode(self, mode: str) -> str:
        if mode == "takeover":
            tier = f"takeover_{current_model_variant() or 'sol'}"
            if tier not in self.configs or self.configs[tier].provider != "openai":
                raise ModelRouterError("未配置所选远端模型", code="remote_model_unavailable")
            return tier
        return self.mode_tiers.get(mode, self.default_mode)

    def config_for_mode(self, mode: str) -> ModelConfig:
        return budgeted_config(self.configs[self.tier_for_mode(mode)])

    def mode_summary(self) -> dict[str, dict[str, object]]:
        return {mode: self.mode_info(mode) for mode in self.mode_tiers}

    def mode_info(self, mode: str) -> dict[str, object]:
        cfg = self.config_for_mode(mode)
        result = {
            "mode": mode,
            "model_tier": cfg.tier,
            "model_name": cfg.model_name,
            "label": cfg.label,
            "provider": cfg.provider,
            "thinking": cfg.thinking,
            "thinking_levels": list(MODE_EFFORTS[normalize_mode(mode)]),
            "thinking_label": cfg.thinking_label,
        }
        if mode == "takeover":
            result["model_variant"] = current_model_variant() or "sol"
            result["models"] = {variant: self.configs[f"takeover_{variant}"].model_name
                                for variant in TAKEOVER_VARIANTS if f"takeover_{variant}" in self.configs}
        return result

    def fallback_chain(self, requested_tier: str) -> list[str]:
        if requested_tier in self.configs and self.configs[requested_tier].provider == "openai":
            return [requested_tier]
        if requested_tier == "casual" and requested_tier not in self.fallback_order:
            return [requested_tier]
        if requested_tier not in self.fallback_order:
            requested_tier = self.default_mode
        # Always try the requested tier first, then every remaining configured
        # fallback.  This lets normal mode escalate from medium to large instead
        # of having a one-item "fallback" chain.
        return [requested_tier] + [tier for tier in self.fallback_order
                                   if tier != requested_tier and self.configs[tier].provider != "openai"]

    def generate(
        self,
        messages: list[dict[str, str]],
        normalize_text,
        keep_alive: str = "30m",
        mode: str = "normal",
        output_validator: Callable[[ModelOutput], bool] | None = None,
        quality_retry_instruction: str = "",
        event_callback: ModelEventCallback | None = None,
        request_id: str | None = None,
        response_schema: dict[str, Any] | None = None,
        structured: bool = True,
        tools: list[dict[str, Any]] | None = None,
        reasoning_hint: bool = False,
        reasoning_effort: str | None = None,
    ) -> ModelOutput:
        """Generate one response, optionally exposing it to request cancellation."""

        with cancellation_scope(request_id):
            selected_schema = (response_schema or MODEL_RESPONSE_SCHEMA) if structured else None
            schema_token = _PROVIDER_RESPONSE_SCHEMA.set(selected_schema)
            tools_token = _PROVIDER_TOOLS.set(list(tools) if tools else None)
            plain_token = _PROVIDER_PLAIN_TEXT.set(not structured)
            hint_token = _PROVIDER_REASONING_HINT.set(bool(reasoning_hint))
            events_token = _PROVIDER_EVENTS.set(event_callback)
            try:
                raise_if_cancelled("generation_entry")
                return self._generate(
                    messages,
                    normalize_text,
                    keep_alive=keep_alive,
                    mode=mode,
                    reasoning_effort=reasoning_effort,
                    output_validator=output_validator,
                    quality_retry_instruction=quality_retry_instruction,
                    event_callback=event_callback,
                )
            finally:
                _PROVIDER_EVENTS.reset(events_token)
                _PROVIDER_REASONING_HINT.reset(hint_token)
                _PROVIDER_PLAIN_TEXT.reset(plain_token)
                _PROVIDER_TOOLS.reset(tools_token)
                _PROVIDER_RESPONSE_SCHEMA.reset(schema_token)

    def _generate(
        self,
        messages: list[dict[str, str]],
        normalize_text,
        keep_alive: str = "30m",
        mode: str = "normal",
        reasoning_effort: str | None = None,
        output_validator: Callable[[ModelOutput], bool] | None = None,
        quality_retry_instruction: str = "",
        event_callback: ModelEventCallback | None = None,
    ) -> ModelOutput:
        raise_if_cancelled("generation_start")
        requested_mode = normalize_mode(mode)
        requested_tier = self.tier_for_mode(requested_mode)
        requested_model = self.configs[requested_tier].model_name
        attempts: list[dict[str, str]] = []

        candidates = [budgeted_config(self.configs[tier]) for tier in self.fallback_chain(requested_tier)]
        if _STRATA_REQUESTED.get() and requested_mode == "serious" and candidates[0].uses_qwen4_runtime:
            if any(message.get("images") for message in messages):
                inference_phase("model_load", "图片交给第三档的本地视觉引擎处理…")
            else:
                candidates.insert(0, replace(candidates[0], provider="strata"))
        for tier_index, cfg in enumerate(candidates):
            raise_if_cancelled("fallback_boundary")
            tier = cfg.tier
            if tier == requested_tier and reasoning_effort is not None:
                if reasoning_effort not in MODE_EFFORTS[requested_mode]:
                    raise ValueError("Unsupported reasoning effort for mode")
                cfg = replace(cfg, thinking=reasoning_effort)
            attempt_messages = messages
            max_quality_attempts = 2 if output_validator is not None else 1

            if tier_index:
                raise_if_cancelled("fallback_start")
                previous_cfg = candidates[tier_index - 1]
                _safe_callback(
                    event_callback,
                    {"type": "reset", "reason": "fallback"},
                    "model_event",
                )
                if previous_cfg.provider == "strata" and cfg.provider == "llamacpp":
                    fallback_message = "Strata 未完成本轮，正在用第三档默认引擎重试…"
                elif previous_cfg.model_name == cfg.model_name:
                    # Both modes may share one set of weights and differ only in
                    # reasoning effort; say what actually changes.
                    fallback_message = (
                        f"换个方式重试…（{previous_cfg.thinking_label} → {cfg.thinking_label}）"
                    )
                else:
                    fallback_message = f"切换模型…（{previous_cfg.model_name} → {cfg.model_name}）"
                _safe_callback(
                    event_callback,
                    {
                        "type": "status",
                        "phase": "fallback",
                        "from_model": previous_cfg.model_name,
                        "to_model": cfg.model_name,
                        "message": fallback_message,
                    },
                    "model_event",
                )

            for quality_attempt in range(max_quality_attempts):
                raise_if_cancelled("attempt_start")
                started = time.perf_counter()
                _safe_callback(
                    event_callback,
                    {
                        "type": "status",
                        "phase": "attempt_started",
                        "tier": tier,
                        "model": cfg.model_name,
                        "attempt": quality_attempt + 1,
                        "max_attempts": max_quality_attempts,
                        "message": f"{'Strata · ' if cfg.provider == 'strata' else ''}{cfg.model_name} 正在生成…",
                    },
                    "model_event",
                )
                LOGGER.info(
                    "model_attempt_started mode=%s tier=%s model=%s attempt=%d/%d",
                    requested_mode,
                    tier,
                    cfg.model_name,
                    quality_attempt + 1,
                    max_quality_attempts,
                )
                plain_text = _PROVIDER_PLAIN_TEXT.get()
                delta_emitter = (
                    _PlainTextDeltaEmitter(event_callback)
                    if plain_text
                    else _TextDeltaEmitter(event_callback)
                )
                callback_token = _PROVIDER_CONTENT_CALLBACK.set(delta_emitter.feed)
                try:
                    raise_if_cancelled("provider_call")
                    provider_result = coerce_provider_result(
                        self.call_provider(cfg, attempt_messages, keep_alive)
                    )
                    raise_if_cancelled("provider_result")
                    raw_text = provider_result.content
                    # Custom/test providers may return a complete value without
                    # going through collect_ollama_stream. Feeding it here is
                    # idempotent for the real streaming provider because the
                    # parser has already completed its root text value.
                    if isinstance(delta_emitter, _PlainTextDeltaEmitter):
                        delta_emitter.feed_complete(raw_text)
                    else:
                        delta_emitter.feed(raw_text)
                    delta_emitter.flush()
                    raise_if_cancelled("provider_content_delivered")
                    if plain_text:
                        parsed = parse_native_model_content(
                            provider_result,
                            normalize_text,
                            _PROVIDER_TOOLS.get() or [],
                        )
                    else:
                        parsed = (
                            parse_truncated_model_content(raw_text, normalize_text)
                            if provider_result.truncated
                            else parse_model_content(raw_text, normalize_text)
                        )
                    raise_if_cancelled("response_parsed")
                    output = ModelOutput(
                        text=parsed["text"],
                        emotion=parsed["emotion"],
                        action=parsed["action"],
                        intensity=parsed["intensity"],
                        duration_ms=parsed["duration_ms"],
                        tool_name=parsed["tool_name"],
                        tool_args=parsed["tool_args"],
                        tool_calls=parsed.get("tool_calls") or None,
                        response_items=provider_result.response_items,
                        workspace=parsed["workspace"],
                        mode=requested_mode,
                        model_tier=tier,
                        model_name=cfg.model_name,
                        provider=cfg.provider,
                        fallback_from=requested_model if tier != requested_tier else None,
                        raw_text=raw_text,
                        latency_ms=round((time.perf_counter() - started) * 1000),
                        truncated=provider_result.truncated,
                        truncation_reason="token_limit" if provider_result.truncated else None,
                    )

                    workspace = output.workspace if isinstance(output.workspace, dict) else {}
                    has_usable_truncated_result = bool(output.text.strip()) or bool(
                        workspace.get("kind") == "code"
                        and str(workspace.get("content") or "").strip()
                    )
                    if provider_result.truncated and has_usable_truncated_result:
                        raise_if_cancelled("truncated_result")
                        LOGGER.warning(
                            "model_attempt_truncated tier=%s model=%s raw_chars=%d latency_ms=%d",
                            tier,
                            cfg.model_name,
                            len(raw_text),
                            output.latency_ms,
                        )
                        output.text = f"{output.text.rstrip()}\n\n{TRUNCATION_NOTICE}".strip()
                        output.attempts = attempts + [
                            {
                                "tier": tier,
                                "model": cfg.model_name,
                                "status": "truncated",
                                "error": "token_limit",
                            }
                        ]
                        raise_if_cancelled("generation_return")
                        return output

                    truncated_without_visible_result = (
                        provider_result.truncated and not has_usable_truncated_result
                    )
                    validation_rejected = truncated_without_visible_result or (
                        output_validator is not None and not output_validator(output)
                    )
                    raise_if_cancelled("response_validated")
                    if validation_rejected:
                        workspace_kind = "none"
                        if isinstance(output.workspace, dict):
                            workspace_kind = str(output.workspace.get("kind") or "none")
                        LOGGER.warning(
                            "model_attempt_rejected tier=%s model=%s attempt=%d/%d "
                            "latency_ms=%d text_chars=%d tool=%s workspace=%s sample=%r",
                            tier,
                            cfg.model_name,
                            quality_attempt + 1,
                            max_quality_attempts,
                            output.latency_ms,
                            len(output.text),
                            output.tool_name,
                            workspace_kind,
                            _rejection_sample(output.text),
                        )
                        attempts.append(
                            {
                                "tier": tier,
                                "model": cfg.model_name,
                                "status": "rejected",
                                "error": "response_quality",
                            }
                        )
                        if quality_attempt + 1 < max_quality_attempts:
                            raise_if_cancelled("quality_retry_start")
                            _safe_callback(
                                event_callback,
                                {"type": "reset", "reason": "quality_retry"},
                                "model_event",
                            )
                            _safe_callback(
                                event_callback,
                                {
                                    "type": "status",
                                    "phase": "quality_retry",
                                    "model": cfg.model_name,
                                    "attempt": quality_attempt + 2,
                                    "max_attempts": max_quality_attempts,
                                    "message": (
                                        "完整性检查未通过，"
                                        f"重试 {quality_attempt + 2}/{max_quality_attempts}"
                                    ),
                                },
                                "model_event",
                            )
                            if truncated_without_visible_result:
                                instruction = (
                                    "上一轮把输出预算耗尽在内部推理中，没有留下任何可见答案。"
                                    "请压缩内部推理，并优先给出直接、完整的最终回答。"
                                )
                            else:
                                instruction = quality_retry_instruction or (
                                    "The previous response did not answer the user's request. "
                                    "Answer the original request directly and completely."
                                )
                            # Keep the original request and retry instruction in
                            # one protected current message.  The former shape
                            # appended a rejected assistant turn; context fitting
                            # could then delete both that turn and the original
                            # request, leaving only "answer the original" with no
                            # original request left to answer.
                            # A tool transcript must stay intact: the retry is a
                            # short user message after the tool results, and the
                            # fitter keeps that exchange with the request.
                            if messages and messages[-1].get("role") == "user":
                                original_request = str(messages[-1].get("content") or "")
                                retry_message = (
                                    f"{original_request}\n\n"
                                    "[系统完整性重试要求]\n"
                                    f"{instruction}"
                                )
                                attempt_messages = messages[:-1] + [
                                    {**messages[-1], "role": "user", "content": retry_message}
                                ]
                            else:
                                attempt_messages = list(messages) + [
                                    {
                                        "role": "user",
                                        "content": "[系统完整性重试要求]\n" + instruction,
                                    }
                                ]
                        raise_if_cancelled("quality_retry_boundary")
                        continue

                    raise_if_cancelled("generation_return")
                    output.attempts = attempts + [
                        {"tier": tier, "model": cfg.model_name, "status": "ok"}
                    ]
                    LOGGER.info(
                        "model_attempt_completed tier=%s model=%s latency_ms=%d",
                        tier,
                        cfg.model_name,
                        output.latency_ms,
                    )
                    return output
                except RequestCancelled:
                    LOGGER.info(
                        "model_attempt_cancelled mode=%s tier=%s model=%s attempt=%d/%d",
                        requested_mode,
                        tier,
                        cfg.model_name,
                        quality_attempt + 1,
                        max_quality_attempts,
                    )
                    raise
                except Exception as exc:
                    # A concurrent cancel can race with a provider/parse error.
                    # Cancellation wins and must never enter the fallback chain.
                    raise_if_cancelled("attempt_failure")
                    error_code = classify_model_error(exc)
                    LOGGER.warning(
                        "model_attempt_failed tier=%s model=%s error=%s",
                        tier,
                        cfg.model_name,
                        error_code,
                    )
                    attempts.append(
                        {
                            "tier": tier,
                            "model": cfg.model_name,
                            "status": "failed",
                            "provider": cfg.provider,
                            "error": error_code,
                            "detail": str(exc)[:240],
                        }
                    )
                    if error_code == "provider_context_overflow":
                        raise ModelRouterError("The required input is too long", attempts, code=error_code) from exc
                    break
                finally:
                    cancellation_token = current_cancellation_token()
                    if cancellation_token is None or not cancellation_token.is_cancelled:
                        delta_emitter.flush()
                    else:
                        delta_emitter.pending = ""
                    _PROVIDER_CONTENT_CALLBACK.reset(callback_token)

        raise_if_cancelled("generation_failed")
        raise ModelRouterError(
            "All configured models failed",
            attempts,
            code=summarize_attempt_failure(attempts),
        )

    def call_provider(
        self,
        cfg: ModelConfig,
        messages: list[dict[str, str]],
        keep_alive: str,
    ) -> ProviderStreamResult:
        with usage_call(cfg.model_name, "chat"), self.provider_slot(cfg):
            if cfg.provider == "openai":
                return self._openai_chat(cfg, messages, _PROVIDER_RESPONSE_SCHEMA.get(),
                                         _PROVIDER_TOOLS.get(), _PROVIDER_CONTENT_CALLBACK.get(), _ROLLING_TURN.get())
            if cfg.provider in ("llamacpp", "strata"):
                # Bind to the provider actually serving this attempt. Shared history,
                # retries, fallback models and background summarization stay independent.
                if cfg.chat_instructions and messages and messages[0].get("role") == "system":
                    system = {**messages[0], "content": messages[0]["content"] + "\n\n" + cfg.chat_instructions}
                    messages = [system, *messages[1:]]
                return self._llama_chat(cfg, messages, effective_thinking(cfg), _PROVIDER_RESPONSE_SCHEMA.get(),
                                        _PROVIDER_TOOLS.get(), _PROVIDER_CONTENT_CALLBACK.get(), _ROLLING_TURN.get())
            return self._call_provider(cfg, messages, keep_alive)

    @property
    def uses_llama_cpp(self):
        return any(cfg.provider == "llamacpp" for cfg in self.configs.values())

    def provider_slot(self, cfg):
        if cfg.provider == "openai":
            return nullcontext()
        return local_inference.use(cfg, inference_phase) if self.uses_llama_cpp or private_ollama(cfg.base_url) else nullcontext()

    def _openai_chat(self, cfg, messages, schema=None, tools=None, callback=None, rolling=None):
        key = read_openai_api_key()
        if not key:
            raise ModelRouterError("尚未配置 OPENAI_API_KEY", code="remote_api_key_missing")
        url = cfg.base_url.rstrip("/") + "/responses"
        endpoint = urlsplit(url)
        loopback = endpoint.scheme == "http" and endpoint.hostname in {"127.0.0.1", "::1", "localhost"}
        if endpoint.scheme != "https" and not loopback:
            raise ModelRouterError("远端 API 地址必须使用 HTTPS", code="remote_bad_request")
        budget = input_token_budget(cfg)
        overhead = estimate_text_tokens(json.dumps([tools, schema], ensure_ascii=False))
        def count(view):
            # Stateless encrypted tool continuations travel in the actual input
            # too. Keep them with their calls when fitting the current turn.
            opaque = sum(estimate_text_tokens(item.get("encrypted_content") or "")
                         for message in view for item in message.get("response_items", ()))
            return estimate_messages_tokens(view) + overhead + opaque

        if rolling is None:
            fitted = fit_llama_prompt(messages, budget, count)
        else:
            fitted = rolling.fit(messages, budget, count, self._summary_call(cfg, None))
        try:
            payload = responses_payload(cfg, llama_chat_messages(fitted), schema, tools)
            response = post_stream_with_cancellation(
                url, payload=payload, headers={"Authorization": f"Bearer {key}", "Accept": "text/event-stream"},
                timeout=(PROVIDER_CONNECT_TIMEOUT_SECONDS, cfg.timeout), allow_redirects=False)
            if not 200 <= response.status_code < 300:
                try:
                    raise responses_http_error(response.status_code)
                finally:
                    _close_provider_response(response)
            return collect_ollama_stream(response, callback, openai_items=[])
        except ResponsesError as exc:
            raise ModelRouterError(str(exc), code=exc.code) from exc

    def ollama_retention(self, cfg, requested):
        if private_ollama(cfg.base_url):
            return {"keep_alive": "20m"}
        # In a mixed installation a separately administered server owns its
        # own model lifetime. Never force-unload that server's shared weights.
        return {} if self.uses_llama_cpp else {"keep_alive": requested}

    def _llama_chat(self, cfg, messages, effort, schema=None, tools=None, callback=None, rolling=None):
        if not cfg.uses_qwen4_runtime and any(message.get("images") for message in messages):
            raise ModelRouterError("当前文本模型需要先通过识图模型处理图片")
        try:
            url, key = local_inference.start(cfg)
        except FileNotFoundError as exc:
            raise ModelRouterError("缺少本地权重或运行时", code="llama_files_missing") from exc
        except RequestCancelled:
            raise
        except (OSError, RuntimeError) as exc:
            engine = "Strata" if cfg.provider == "strata" else "llama.cpp"
            raise ModelRouterError(f"{engine} 启动失败", code="llama_start_failed") from exc
        payload = {
            "model": cfg.model_name,
            "stream": True, "stream_options": {"include_usage": True}, "max_tokens": cfg.max_tokens,
            "chat_template_kwargs": cfg.llama_template_kwargs(effort), "min_p": 0.0,
            **cfg.sampling_options(),
        }
        if tools:
            payload["tools"] = tools
        if schema:
            payload["response_format"] = {"type": "json_schema", "json_schema": {"name": "glossa", "schema": schema}}
        if cfg.uses_qwen4_runtime and cfg.provider == "llamacpp" and current_live_output() is not None:
            payload["timings_per_token"] = True
        headers = {"Authorization": "Bearer " + key}
        timeout = (PROVIDER_CONNECT_TIMEOUT_SECONDS, cfg.timeout)
        try:
            last_view, last_count = None, None
            def count(candidate):
                nonlocal last_view, last_count
                counting = {**payload, "messages": llama_chat_messages(candidate)}
                if cfg.provider == "strata":
                    counting["glossa_count_only"] = True
                last_count = llama_prompt_tokens(url, headers, counting, timeout)
                last_view = candidate
                return last_count

            budget = input_token_budget(cfg)
            inference_phase("context_read", "正在读取本对话上下文…")
            if rolling is not None:
                fitted = rolling.fit(messages, budget, count, self._summary_call(cfg, 0))
            else:
                fitted = fit_llama_prompt(messages, budget, count)
            prompt_count = last_count if fitted is last_view else count(fitted)
            payload["messages"] = llama_chat_messages(fitted)
            response = post_stream_with_cancellation(
                url, payload=payload, headers=headers, timeout=timeout,
                cancellation_token=current_cancellation_token(),
            )
            try:
                response.raise_for_status()
            except BaseException:
                response.close()
                raise
            report_metrics({"prompt_eval_count": prompt_count}, publish=False)
            return collect_ollama_stream(response, callback, current_cancellation_token(), llama_cpp=True)
        except RequestCancelled:
            # The HTTP opener may still be waiting on prompt evaluation. This
            # request owns the GPU slot, so a late response cannot outlive it.
            local_inference.stop()
            raise

    def _call_provider(
        self,
        cfg: ModelConfig,
        messages: list[dict[str, str]],
        keep_alive: str,
    ) -> ProviderStreamResult:
        raise_if_cancelled("provider_prepare")
        if cfg.provider != "ollama":
            raise ModelRouterError(f"Unsupported provider: {cfg.provider}")

        inference_phase("context_read", "正在读取本对话上下文…")
        rolling = _ROLLING_TURN.get()
        if rolling is not None:
            tools = _PROVIDER_TOOLS.get() or []
            overhead = estimate_text_tokens(json.dumps(tools, ensure_ascii=False)) if tools else 0
            def count(view):
                return estimate_messages_tokens(view) + overhead
            budget = input_token_budget(cfg)
            try:
                messages = rolling.fit(messages, budget, count, self._summary_call(cfg, keep_alive))
            except ModelRouterError as exc:
                if exc.code != "provider_context_overflow" or any(m["role"] == "tool" for m in messages):
                    raise
                # Ollama's existing fitter also handles a single oversized user message.
                messages = fit_messages_to_context(messages, replace(cfg, max_tokens=cfg.max_tokens + overhead))
        fitted_messages = fit_messages_to_context(messages, cfg)
        raise_if_cancelled("provider_payload")
        payload = {
            "model": cfg.model_name,
            "messages": fitted_messages,
            "stream": True,
            **self.ollama_retention(cfg, keep_alive),
            "think": effective_thinking(cfg),
            "options": {
                **cfg.sampling_options(),
                "num_ctx": cfg.context_length,
                "num_predict": cfg.max_tokens,
            },
        }
        response_schema = _PROVIDER_RESPONSE_SCHEMA.get()
        if response_schema is not None:
            payload["format"] = response_schema
        provider_tools = _PROVIDER_TOOLS.get()
        if provider_tools:
            payload["tools"] = provider_tools
        response = post_stream_with_cancellation(
            cfg.chat_url,
            payload=payload,
            # The second Requests timeout is the finite response-header and
            # subsequent body-inactivity deadline.  Keeping it at the model's
            # configured 60/180 seconds preserves legitimate cold loads and
            # long generations while the polling helper makes user cancellation
            # prompt during that wait.
            timeout=(PROVIDER_CONNECT_TIMEOUT_SECONDS, cfg.timeout),
            cancellation_token=current_cancellation_token(),
        )
        try:
            raise_if_cancelled("provider_connected")
            response.raise_for_status()
            raise_if_cancelled("provider_status_checked")
            return collect_ollama_stream(
                response,
                _PROVIDER_CONTENT_CALLBACK.get(),
                current_cancellation_token(),
            )
        except Exception:
            # collect_ollama_stream closes on every completion path.  This also
            # covers cancellation/HTTP failure before stream collection begins.
            close = getattr(response, "close", None)
            if callable(close):
                close()
            raise

    def _summary_call(self, cfg, keep_alive):
        """Use the already-held inference slot and weights. Never stream notes to the UI."""
        def summarize(rule, data, schema):
            messages = [{"role": "system", "content": rule}, {"role": "user", "content": data}]
            with usage_call(cfg.model_name, "conversation_summary"), self._quiet_summary_events():
                if cfg.provider == "openai":
                    summary_cfg = replace(cfg, max_tokens=min(4096, cfg.max_tokens), thinking="medium")
                    result = self._openai_chat(summary_cfg, messages, schema=schema)
                elif cfg.provider in ("llamacpp", "strata"):
                    summary_cfg = replace(cfg, max_tokens=1280, temperature=0.1)
                    result = self._llama_chat(summary_cfg, messages, "none", schema)
                else:
                    payload = {"model": cfg.model_name, "messages": messages, "think": False,
                               "stream": True, "format": schema, **self.ollama_retention(cfg, keep_alive),
                               "options": {"num_ctx": cfg.context_length, "num_predict": 1280, "temperature": 0.1}}
                    token = current_cancellation_token()
                    response = post_stream_with_cancellation(cfg.chat_url, payload=payload,
                        timeout=(PROVIDER_CONNECT_TIMEOUT_SECONDS, cfg.timeout), cancellation_token=token)
                    try:
                        response.raise_for_status()
                        result = collect_ollama_stream(response, None, token)
                    finally:
                        response.close()
                if result.truncated:
                    raise ValueError("truncated conversation summary")
                return result.content
        return summarize

    @staticmethod
    @contextmanager
    def _quiet_summary_events():
        binding = _PROVIDER_EVENTS.set(None)
        try:
            yield
        finally:
            _PROVIDER_EVENTS.reset(binding)

    def idle_memory_summary(self, prompt, **_kwargs):
        cfg = local_inference.resident
        if cfg is None:
            return ""
        schema = {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]}
        messages = [{"role": "user", "content": prompt + '\n输出 JSON，summary 字段填写摘要正文。'}]
        with local_inference.use(cfg, background=True), usage_call(cfg.model_name, "memory"):
            if cfg.provider in ("llamacpp", "strata"):
                url, key = local_inference.start(cfg)
                payload = {
                    "model": cfg.model_name, "messages": messages, "stream": False,
                    "max_tokens": 2048, "temperature": 0.2, "chat_template_kwargs": cfg.llama_template_kwargs("none"),
                    "response_format": {"type": "json_schema", "json_schema": {"name": "memory", "schema": schema}},
                }
                result = local_json(url, payload, cfg.timeout, headers={"Authorization": "Bearer " + key})
                report_metrics(llama_usage_metrics(result))
                choice = result["choices"][0]
                if choice.get("finish_reason") != "stop":
                    return ""
                raw = choice["message"]["content"]
            else:
                payload = {
                    "model": cfg.model_name, "messages": messages, "stream": False,
                    "think": False, "format": schema, **self.ollama_retention(cfg, "20m"),
                    "options": {"num_ctx": cfg.context_length, "num_predict": 2048, "temperature": 0.2},
                }
                result = local_json(cfg.chat_url, payload, cfg.timeout)
                report_metrics(result)
                if result.get("done_reason") == "length":
                    return ""
                raw = result["message"]["content"]
            summary = json.loads(raw).get("summary")
            return summary.strip() if isinstance(summary, str) else ""

    def plain_chat(
        self,
        prompt: str,
        tier: str | None = None,
        keep_alive: str = "30m",
        max_tokens: int = 1024,
        temperature: float = 0.3,
    ) -> str:
        selected = tier if tier in self.configs else self.default_mode
        cfg = self.configs[selected]
        with usage_call(cfg.model_name, "memory"), self.provider_slot(cfg):
            if cfg.provider == "openai":
                cfg = replace(cfg, max_tokens=max(64, min(max_tokens, cfg.max_tokens)))
                return self._openai_chat(cfg, [{"role": "user", "content": prompt}]).content.strip()
            if cfg.provider == "llamacpp":
                cfg = replace(cfg, max_tokens=max(64, min(max_tokens, cfg.max_tokens)), temperature=temperature)
                return self._llama_chat(cfg, [{"role": "user", "content": prompt}],
                                        cfg.thinking if tier in self.configs else "none").content.strip()
            return self._plain_chat(prompt, tier, keep_alive, max_tokens, temperature)

    def _plain_chat(
        self,
        prompt: str,
        tier: str | None = None,
        keep_alive: str = "30m",
        max_tokens: int = 1024,
        temperature: float = 0.3,
    ) -> str:
        """Single-prompt plain-text call without the structured response schema.

        Used for internal utility work (e.g. long-term memory summarization) where
        emotion/action/tool fields would only get in the way. Defaults to the
        default tier's weights with thinking disabled so the summary fits its
        short output budget. Explicitly selected tiers retain their settings.
        """
        selected_tier = tier if tier in self.configs else self.default_mode
        cfg = self.configs[selected_tier]
        if cfg.provider != "ollama":
            raise ModelRouterError(f"Unsupported provider: {cfg.provider}")

        payload = {
            "model": cfg.model_name,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            **self.ollama_retention(cfg, keep_alive),
            "think": cfg.thinking if tier in self.configs else False,
            "options": {
                "temperature": temperature,
                "num_ctx": cfg.context_length,
                "num_predict": max(64, min(max_tokens, cfg.max_tokens)),
            },
        }

        try:
            response = requests.post(cfg.chat_url, json=payload, timeout=cfg.timeout)
            response.raise_for_status()
            data = response.json()
            report_metrics(data)
        except requests.RequestException as exc:
            raise ModelRouterError(f"plain_chat_failed:{exc.__class__.__name__}") from exc
        except ValueError as exc:
            raise ModelRouterError("plain_chat_invalid_json") from exc

        message = data.get("message", {})
        if not isinstance(message, dict):
            return ""
        content = message.get("content", "")
        text = str(content) if content else ""
        return re.sub(r"<think>.*?</think>", "", text, flags=re.S | re.I).strip()

    def has_vision(self) -> bool:
        """Whether a dedicated vision-capable tier is configured."""
        return "vision" in self.configs

    def vision_config(self) -> ModelConfig:
        if "vision" not in self.configs:
            raise ModelRouterError("vision_model_not_configured")
        return self.configs["vision"]

    def vision_shares_chat_weights(self) -> bool:
        """True when the vision tier points at a model a chat tier already uses."""
        if "vision" not in self.configs:
            return False
        vision = self.configs["vision"]
        return any(
            cfg.model_name.casefold() == vision.model_name.casefold()
            and cfg.base_url.rstrip("/") == vision.base_url.rstrip("/")
            for tier, cfg in self.configs.items()
            if tier != "vision"
        )

    def describe_image(
        self,
        image_b64: str,
        prompt: str,
        keep_alive: str | None = None,
    ) -> str:
        cfg = self.vision_config()
        with usage_call(cfg.model_name, "vision"), self.provider_slot(cfg):
            return self._describe_image(image_b64, prompt, keep_alive)

    def _describe_image(
        self,
        image_b64: str,
        prompt: str,
        keep_alive: str | None = None,
    ) -> str:
        """Send a single base64-encoded image to the vision tier and return a plain-text description.

        This is a separate, unstructured call path (no MODEL_RESPONSE_SCHEMA): the vision model's
        job is only to describe what it sees, not to drive glossa_desktop actions/emotions. The caller
        folds the resulting text into the normal chat context for the text model to act on.
        """
        raise_if_cancelled("vision_prepare")
        cfg = self.vision_config()
        if cfg.provider != "ollama":
            raise ModelRouterError(f"Unsupported provider: {cfg.provider}")
        if keep_alive is None:
            # A dedicated vision model is released quickly to free VRAM.  When the
            # chat model doubles as the vision model, a short keep_alive here would
            # cut the chat model's residency instead, so reuse the chat setting.
            keep_alive = (
                os.getenv("GLOSSA_KEEP_ALIVE", "30m")
                if self.vision_shares_chat_weights()
                else "5m"
            )

        payload = {
            "model": cfg.model_name,
            "messages": [
                {"role": "user", "content": prompt, "images": [image_b64]},
            ],
            "stream": True,
            **self.ollama_retention(cfg, keep_alive),
            "think": cfg.thinking,
            "options": {
                "temperature": cfg.temperature,
                "num_ctx": cfg.context_length,
                "num_predict": cfg.max_tokens,
            },
        }

        response = post_stream_with_cancellation(
            cfg.chat_url,
            payload=payload,
            timeout=(PROVIDER_CONNECT_TIMEOUT_SECONDS, cfg.timeout),
            cancellation_token=current_cancellation_token(),
        )
        try:
            raise_if_cancelled("vision_connected")
            response.raise_for_status()
            raise_if_cancelled("vision_status_checked")
            result = collect_ollama_stream(
                response,
                cancellation_token=current_cancellation_token(),
            )
            raise_if_cancelled("vision_result")
            return result.content.strip()
        except RequestCancelled:
            raise
        except requests.RequestException as exc:
            raise ModelRouterError(f"vision_request_failed:{exc.__class__.__name__}") from exc
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()
