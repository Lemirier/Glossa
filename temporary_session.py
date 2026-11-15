"""Volatile session lifecycle and cross-process log suppression.

The sole disk flag contains the constant ``active`` (no conversation, ID or
timestamp). It coordinates the desktop/backend log guards and is removed on
exit, shutdown, or fresh launcher startup. All session data stays in RAM.
"""
from __future__ import annotations

import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar

from data_paths import resolve_private_dir


_PRIVATE_LOGS = ContextVar("glossa_private_logs", default=False)
_REQUEST_SESSION = ContextVar("glossa_request_session", default=None)


def marker_path():
    return resolve_private_dir() / "temporary_session_active"


def privacy_active() -> bool:
    return bool(_PRIVATE_LOGS.get() or marker_path().exists())


def request_session_id() -> str | None:
    return _REQUEST_SESSION.get()


@contextmanager
def private_logs(enabled=True):
    token = _PRIVATE_LOGS.set(bool(enabled) or _PRIVATE_LOGS.get())
    try:
        yield
    finally:
        _PRIVATE_LOGS.reset(token)


def clear_marker():
    marker_path().unlink(missing_ok=True)


class SessionConflict(Exception):
    def __init__(self, message, code="session_changed"):
        super().__init__(message)
        self.code = code


class TemporarySessions:
    def __init__(self):
        self._condition = threading.Condition(threading.RLock())
        self.session_id = None
        self.ending = False
        self._requests = {}

    def status(self):
        with self._condition:
            return {"temporary": self.session_id is not None, "session_id": self.session_id,
                    "ending": self.ending, "active_requests": len(self._requests)}

    def start(self, on_enter):
        with self._condition:
            if self.session_id:
                if self.ending:
                    raise SessionConflict("临时会话正在退出，请稍后重试。")
                return self.status()
            if self._requests:
                raise SessionConflict("请等待当前回复完成，再进入临时会话。")
            marker = marker_path()
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("active", encoding="ascii")
            try:
                on_enter()
            except Exception:
                clear_marker()
                raise
            self.session_id = uuid.uuid4().hex
            return self.status()

    def end(self, on_exit, cancel, timeout=2.0):
        with self._condition:
            if not self.session_id:
                return self.status()
            target_session_id = self.session_id
            self.ending = True
            request_ids = tuple(self._requests)
        for request_id in request_ids:
            cancel(request_id)
        deadline = time.monotonic() + timeout
        with self._condition:
            while self._requests and self.session_id == target_session_id:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return self.status()
                self._condition.wait(remaining)
            if self.session_id != target_session_id:
                return self.status()
            # Keep the log flag until all private workers and cleanup finish.
            on_exit()
            clear_marker()
            self.session_id = None
            self.ending = False
            return self.status()

    def assert_current(self):
        with self._condition:
            if self.ending or request_session_id() != self.session_id:
                raise SessionConflict("会话已变化，这条消息未发送；请在当前会话重试。")

    @contextmanager
    def request_scope(self, request_id, session_id=None):
        with private_logs(bool(session_id)):
            with self._condition:
                if self.ending or session_id != self.session_id:
                    raise SessionConflict("会话已变化，这条消息未发送；请在当前会话重试。")
                if request_id in self._requests:
                    raise SessionConflict("这条消息正在处理，请勿重复发送。", "request_id_conflict")
                self._requests[request_id] = session_id
            token = _REQUEST_SESSION.set(session_id)
            try:
                yield
            finally:
                _REQUEST_SESSION.reset(token)
                with self._condition:
                    self._requests.pop(request_id, None)
                    self._condition.notify_all()


class PrivacyLogFilter:
    def filter(self, record):
        # Access logs run outside the app request context, sometimes after an
        # exit has cleared the flag. Never retain chat/session endpoint traces.
        if record.name == "uvicorn.access" and isinstance(record.args, tuple) and len(record.args) > 2:
            path = str(record.args[2]).split("?", 1)[0]
            if path == "/chat" or path.startswith("/chat/") or path.startswith("/session"):
                return False
        return not privacy_active()


class PrivacyStream:
    """Drop unstructured Python diagnostics as well as structured logs."""
    def __init__(self, stream):
        self.stream = stream

    def write(self, text):
        return len(text) if privacy_active() else self.stream.write(text)

    def flush(self):
        if not privacy_active():
            self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)

    @property
    def buffer(self):
        return PrivacyStream(self.stream.buffer)
