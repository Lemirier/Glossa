"""Numeric-only provider accounting; missing final metrics stay unknown."""
from __future__ import annotations

import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime

from app_logging import get_logger
from temporary_session import privacy_active

LOGGER = get_logger(__name__)
_scope = ContextVar("usage_scope", default={})
_call = ContextVar("usage_call", default=None)
_sink = None


def configure_sink(callback):
    global _sink
    _sink = callback


@contextmanager
def usage_scope(conversation_id=None, request_id=None, private=False):
    token = _scope.set({"conversation_id": conversation_id, "request_id": request_id, "private": private})
    try:
        yield
    finally:
        _scope.reset(token)


def report_metrics(event):
    target = _call.get()
    if target is not None and isinstance(event, dict):
        for source, dest in (("prompt_eval_count", "input_tokens"), ("eval_count", "output_tokens"), ("eval_duration", "eval_duration"), ("total_duration", "total_duration")):
            value = event.get(source)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                target[dest] = value


@contextmanager
def usage_call(model, purpose="chat"):
    scope = _scope.get()
    row = {"id": uuid.uuid4().hex, "conversation_id": scope.get("conversation_id"), "request_id": scope.get("request_id"), "model": model, "purpose": purpose, "created_at": datetime.now().astimezone().isoformat(timespec="milliseconds"), "input_tokens": None, "output_tokens": None, "eval_duration": None, "total_duration": None, "status": "incomplete"}
    token = _call.set(row)
    try:
        yield
    finally:
        _call.reset(token)
        if row["input_tokens"] is not None and row["output_tokens"] is not None:
            row["status"] = "measured"
        if _sink is not None and not scope.get("private") and not privacy_active():
            try:
                _sink(row)
            except Exception:
                LOGGER.exception("usage_record_failed")
