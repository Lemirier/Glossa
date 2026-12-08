"""Per-call numeric accounting and completion status, without prompt or reply content."""
from __future__ import annotations

import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from decimal import Decimal

from app_logging import get_logger
from cancellation import RequestCancelled
from temporary_session import privacy_active

LOGGER = get_logger(__name__)
_scope = ContextVar("usage_scope", default={})
_call = ContextVar("usage_call", default=None)
_live_output = ContextVar("live_output", default=None)
_sink = None


def configure_sink(callback):
    global _sink
    _sink = callback


class LiveOutputTokens:
    """Request-local numeric progress across provider calls, including retries."""

    def __init__(self, emit):
        self.emit = emit
        self.counts = {}
        self.estimated = set()
        self.next_publish = 0.0
        self.last_published = None
        self.openai_costs: list[Decimal | None] = []

    def estimated_cost_usd(self) -> str | None:
        # Missing usage on even one attempt makes a per-turn total unknown.
        if not self.openai_costs or None in self.openai_costs:
            return None
        total = sum(self.openai_costs, Decimal(0))
        return format(total.normalize(), "f")

    def update(self, count, *, cumulative=False, estimated=False):
        call = _call.get()
        if call is None:
            return
        key = call["id"]
        if cumulative:
            self.counts[key] = count
            self.estimated.discard(key)
        else:
            self.counts[key] = self.counts.get(key, 0) + count
            if estimated:
                self.estimated.add(key)
        now = time.monotonic()
        if cumulative or now >= self.next_publish:
            self.next_publish = now + 0.25
            self.publish()

    def publish(self):
        total, estimated = sum(self.counts.values()), bool(self.estimated)
        if self.counts and (total, estimated) != self.last_published:
            self.last_published = (total, estimated)
            self.emit({"type": "token_usage", "output_tokens": total, "estimated": estimated})


@contextmanager
def live_output_scope(emit):
    binding = _live_output.set(LiveOutputTokens(emit) if emit is not None else None)
    try:
        yield
    finally:
        _live_output.reset(binding)


def current_live_output() -> LiveOutputTokens | None:
    return _live_output.get()


@contextmanager
def usage_scope(conversation_id=None, request_id=None, private=False):
    token = _scope.set({"conversation_id": conversation_id, "request_id": request_id, "private": private})
    try:
        yield
    finally:
        _scope.reset(token)


def report_metrics(event, *, publish=True):
    target = _call.get()
    if target is not None and isinstance(event, dict):
        for source, dest in (("prompt_eval_count", "input_tokens"), ("eval_count", "output_tokens"),
                             ("reasoning_tokens", "reasoning_tokens"), ("eval_duration", "eval_duration"),
                             ("total_duration", "total_duration")):
            value = event.get(source)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                target[dest] = value
                if publish and dest == "output_tokens" and (progress := current_live_output()) is not None:
                    progress.update(value, cumulative=True)


def record_first_text():
    row = _call.get()
    if row is not None and row["first_text_duration"] is None:
        row["first_text_duration"] = time.monotonic_ns() - row["started_ns"]


@contextmanager
def usage_call(model, purpose="chat"):
    scope = _scope.get()
    row = {"id": uuid.uuid4().hex, "conversation_id": scope.get("conversation_id"), "request_id": scope.get("request_id"),
           "model": model, "purpose": purpose, "created_at": datetime.now().astimezone().isoformat(timespec="milliseconds"),
           "input_tokens": None, "output_tokens": None, "reasoning_tokens": None, "eval_duration": None,
           "first_text_duration": None, "total_duration": None, "started_ns": time.monotonic_ns(), "status": "incomplete"}
    token = _call.set(row)
    try:
        yield
    except RequestCancelled:
        row["status"] = "cancelled"
        raise
    except Exception:
        row["status"] = "failed"
        raise
    else:
        if row["input_tokens"] is not None and row["output_tokens"] is not None:
            row["status"] = "measured"
    finally:
        started = row.pop("started_ns")
        if row["total_duration"] is None:
            row["total_duration"] = time.monotonic_ns() - started
        _call.reset(token)
        if (progress := current_live_output()) is not None:
            progress.publish()
        if _sink is not None and not scope.get("private") and not privacy_active():
            try:
                _sink(row)
            except Exception:
                LOGGER.exception("usage_record_failed")
