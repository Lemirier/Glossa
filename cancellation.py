from __future__ import annotations

from collections import OrderedDict
from time import monotonic
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import re
from threading import Event, RLock
from typing import Callable, Iterator, Literal

from app_logging import get_logger


LOGGER = get_logger(__name__)
CancelCallback = Callable[[], None]
REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}\Z")
CancellationStatus = Literal[
    "cancellation_requested",
    "already_cancelled",
    "committing",
    "committed",
    "not_active",
]


def normalize_request_id(request_id: str) -> str:
    """Return one response-header-safe request identity.

    Request ids cross JSON, logs, the cancellation registry and the
    ``X-Glossa-Request-ID`` response header.  Keeping that shared identity to a
    small ASCII alphabet avoids inconsistent normalization, control-character
    injection and response-construction failures after a worker was started.
    """

    if not isinstance(request_id, str):
        raise TypeError("request_id must be a string")
    normalized = request_id.strip()
    if not normalized:
        raise ValueError("request_id must not be empty")
    if REQUEST_ID_PATTERN.fullmatch(normalized) is None:
        raise ValueError(
            "request_id must be 1-200 ASCII letters, digits, dot, underscore, colon or hyphen"
        )
    return normalized


@dataclass(frozen=True, slots=True)
class CancellationRequestResult:
    """Public result for callers that need more detail than the legacy bool API."""

    request_id: str
    status: CancellationStatus
    cancelled: bool
    too_late: bool = False

    @property
    def found(self) -> bool:
        return self.status != "not_active"

    def to_dict(self) -> dict[str, str | bool]:
        return {
            "request_id": self.request_id,
            "status": self.status,
            "cancelled": self.cancelled,
            "too_late": self.too_late,
        }


class RequestCancelled(RuntimeError):
    """Raised when an active request has been explicitly cancelled."""

    code = "request_cancelled"

    def __init__(self, request_id: str, stage: str = ""):
        self.request_id = request_id
        self.stage = stage
        suffix = f" during {stage}" if stage else ""
        super().__init__(f"Request {request_id!r} was cancelled{suffix}")


class DuplicateRequestIdError(RuntimeError):
    """Raised when two in-flight requests try to use the same identifier."""

    code = "request_id_conflict"

    def __init__(self, request_id: str):
        self.request_id = request_id
        super().__init__(f"Request id {request_id!r} is already active")


class CancellationToken:
    """Thread-safe cancellation signal for one request.

    Callbacks are used for resources such as a streaming HTTP response: setting
    only an Event cannot interrupt a thread that is blocked inside ``iter_lines``.
    A callback registered after cancellation runs immediately, closing that
    race without requiring callers to poll first.
    """

    def __init__(self, request_id: str):
        self.request_id = request_id
        self._event = Event()
        self._lock = RLock()
        self._callbacks: dict[int, CancelCallback] = {}
        self._next_callback_id = 0
        self._state = "active"

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self, stage: str = "") -> None:
        if self.is_cancelled:
            raise RequestCancelled(self.request_id, stage)

    def add_cancel_callback(self, callback: CancelCallback) -> Callable[[], None]:
        """Register a callback and return an idempotent unregister function."""

        if not callable(callback):
            raise TypeError("cancellation callback must be callable")

        callback_id: int | None = None
        run_immediately = False
        with self._lock:
            if self._state == "cancelled":
                run_immediately = True
            elif self._state == "active":
                callback_id = self._next_callback_id
                self._next_callback_id += 1
                self._callbacks[callback_id] = callback

        if run_immediately:
            self._invoke_callback(callback)

        def remove_callback() -> None:
            if callback_id is None:
                return
            with self._lock:
                self._callbacks.pop(callback_id, None)

        return remove_callback

    def cancel(self) -> bool:
        """Set the signal and invoke each registered resource closer once."""

        status, callbacks = self._request_cancel()
        self._invoke_callbacks(callbacks)
        return status == "cancellation_requested"

    def _request_cancel(self) -> tuple[CancellationStatus, list[CancelCallback]]:
        """Atomically resolve cancellation against the irreversible commit gate."""

        with self._lock:
            if self._state == "cancelled":
                return "already_cancelled", []
            if self._state == "committing":
                return "committing", []
            if self._state == "committed":
                return "committed", []
            if self._state == "finished":
                return "not_active", []

            self._state = "cancelled"
            self._event.set()
            callbacks = list(self._callbacks.values())
            self._callbacks.clear()
            return "cancellation_requested", callbacks

    def begin_commit(self) -> bool:
        """Win the cancellation/commit race; return whether this gate owns it.

        Once one commit gate wins, later or nested gates may safely proceed: the
        request is already beyond its cancellable boundary. Only the first gate
        is responsible for transitioning ``committing`` to ``committed``.
        """

        with self._lock:
            if self._state == "cancelled":
                raise RequestCancelled(self.request_id, "before_commit")
            if self._state in {"committing", "committed"}:
                return False
            if self._state != "active":
                raise RuntimeError(
                    f"Request {self.request_id!r} cannot begin commit from {self._state}"
                )
            self._state = "committing"
            # A committing request can no longer be cancelled. Resource closers
            # should normally already be removed, but clearing them here makes
            # their lifetime deterministic if a caller forgot to unregister one.
            self._callbacks.clear()
            return True

    def finish_commit(self) -> None:
        """Mark the commit body complete while keeping cancellation too late."""

        with self._lock:
            if self._state != "committing":
                raise RuntimeError(
                    f"Request {self.request_id!r} cannot finish commit from {self._state}"
                )
            self._state = "committed"

    @contextmanager
    def project_step(self):
        """Serialize one durable edit and its receipt with cancel; later steps remain cancellable."""
        with self._lock:
            self.raise_if_cancelled("before_project_edit")
            yield

    def _retire(self) -> str:
        """Move the token out of the registry and return its prior state."""

        with self._lock:
            previous = self._state
            # Keep a cancelled token cancelled after registry retirement.  A
            # disconnected streaming response may retire the public id before
            # its worker reaches the next cooperative boundary; preserving the
            # state makes a subsequent commit gate raise RequestCancelled
            # instead of a generic invalid-state error.
            if previous != "cancelled":
                self._state = "finished"
            self._callbacks.clear()
            return previous

    @classmethod
    def _invoke_callbacks(cls, callbacks: list[CancelCallback]) -> None:
        for callback in callbacks:
            cls._invoke_callback(callback)

    @staticmethod
    def _invoke_callback(callback: CancelCallback) -> None:
        try:
            callback()
        except Exception as exc:
            # One failed closer must not prevent the other active resources
            # from being interrupted.
            LOGGER.warning(
                "request_cancel_callback_failed error=%s",
                exc.__class__.__name__,
                exc_info=True,
            )


class CancellationRegistry:
    """Own all active request tokens and provide atomic lookup/cancellation."""

    def __init__(self):
        self._lock = RLock()
        self._tokens: dict[str, CancellationToken] = {}
        # A stop can beat the stream POST. Remember intent briefly without
        # counting it as an active chat. Retired IDs distinguish late clicks.
        self._recent: OrderedDict[str, tuple[float, str]] = OrderedDict()

    def _remember(self, request_id: str, state: str) -> None:
        now = monotonic()
        while self._recent and next(iter(self._recent.values()))[0] <= now:
            self._recent.popitem(last=False)
        self._recent[request_id] = (now + 120, state)
        self._recent.move_to_end(request_id)
        while len(self._recent) > 4096:
            self._recent.popitem(last=False)

    def _recent_state(self, request_id: str) -> str:
        expiry, state = self._recent.get(request_id, (0, ""))
        return state if expiry > monotonic() else ""

    @staticmethod
    def normalize_request_id(request_id: str) -> str:
        return normalize_request_id(request_id)

    def register(self, request_id: str) -> CancellationToken:
        normalized = self.normalize_request_id(request_id)
        with self._lock:
            if normalized in self._tokens:
                raise DuplicateRequestIdError(normalized)
            token = CancellationToken(normalized)
            if self._recent_state(normalized) == "early_stop":
                token.cancel()
            self._recent.pop(normalized, None)
            self._tokens[normalized] = token
            return token

    def unregister(self, token: CancellationToken) -> bool:
        """Remove ``token`` only if it is still the current registration.

        The identity check prevents delayed cleanup from an old request from
        removing a newer request that legitimately reused the same id.
        """

        return self.finish(token, completed_normally=False)

    def contains_token(self, token: CancellationToken) -> bool:
        if not isinstance(token, CancellationToken):
            return False
        with self._lock:
            return self._tokens.get(token.request_id) is token

    def finish(self, token: CancellationToken, *, completed_normally: bool) -> bool:
        """Identity-safely retire a token, resolving a final cancel race.

        If cancellation won before normal completion, this method raises the
        same distinct exception as an in-body cancellation check.  If normal
        completion retires the token first, a later cancel observes not_active.
        """

        with self._lock:
            if self._tokens.get(token.request_id) is not token:
                return False
            previous_state = token._retire()
            del self._tokens[token.request_id]
            self._remember(token.request_id, previous_state)
        if completed_normally and previous_state == "cancelled":
            raise RequestCancelled(token.request_id, "request_complete")
        return True

    def cancel_status(self, request_id: str, *, allow_early: bool = False) -> CancellationRequestResult:
        """Return a structured, race-safe cancellation result."""

        try:
            normalized = self.normalize_request_id(request_id)
        except (TypeError, ValueError):
            return CancellationRequestResult(
                request_id=request_id if isinstance(request_id, str) else "",
                status="not_active",
                cancelled=False,
            )

        with self._lock:
            token = self._tokens.get(normalized)
            if token is None:
                if allow_early:
                    state = self._recent_state(normalized)
                    if state in {"", "early_stop"}:
                        self._remember(normalized, "early_stop")
                        return CancellationRequestResult(normalized, "cancellation_requested", True)
                    if state == "cancelled":
                        return CancellationRequestResult(normalized, "already_cancelled", True)
                    if state in {"committed", "committing"}:
                        return CancellationRequestResult(normalized, "committed", False, True)
                return CancellationRequestResult(
                    request_id=normalized,
                    status="not_active",
                    cancelled=False,
                )
            # Completion uses the same registry lock, while the token lock
            # resolves cancel versus begin_commit. Exactly one transition wins.
            status, callbacks = token._request_cancel()

        token._invoke_callbacks(callbacks)
        return CancellationRequestResult(
            request_id=normalized,
            status=status,
            cancelled=status in {"cancellation_requested", "already_cancelled"},
            too_late=status in {"committing", "committed"},
        )

    def cancel(self, request_id: str) -> bool:
        # Preserve the original bool API: accepted and already-requested cancels
        # are True; committing, committed and absent requests are False.
        return self.cancel_status(request_id).cancelled

    def is_active(self, request_id: str) -> bool:
        try:
            normalized = self.normalize_request_id(request_id)
        except (TypeError, ValueError):
            return False
        with self._lock:
            return normalized in self._tokens

    @property
    def active_count(self) -> int:
        with self._lock:
            return len(self._tokens)

    @contextmanager
    def track(self, request_id: str | None) -> Iterator[CancellationToken | None]:
        if request_id is None:
            yield None
            return

        token = self.register(request_id)
        completed_normally = False
        try:
            yield token
            completed_normally = True
        finally:
            self.finish(token, completed_normally=completed_normally)


REQUEST_CANCELLATIONS = CancellationRegistry()
_CURRENT_CANCELLATION: ContextVar[CancellationToken | None] = ContextVar(
    "glossa_current_cancellation",
    default=None,
)


def register_request(request_id: str) -> CancellationToken:
    """Reserve a request id before dispatching work to another thread."""

    return REQUEST_CANCELLATIONS.register(request_id)


def finish_request(
    token: CancellationToken,
    *,
    completed_normally: bool = True,
) -> bool:
    """Release a pre-registered token with identity-safe final race handling."""

    return REQUEST_CANCELLATIONS.finish(token, completed_normally=completed_normally)


@contextmanager
def bind_cancellation(token: CancellationToken, *, registry: CancellationRegistry | None = None) -> Iterator[CancellationToken]:
    """Bind a pre-registered token to this thread's ContextVar.

    Binding deliberately does not unregister the token. The owner that called
    ``register_request`` must call ``finish_request`` after the worker exits.
    """

    if not isinstance(token, CancellationToken):
        raise TypeError("token must be a CancellationToken")
    owner = REQUEST_CANCELLATIONS if registry is None else registry
    if not owner.contains_token(token):
        raise RuntimeError(f"Request {token.request_id!r} is not registered")

    existing = _CURRENT_CANCELLATION.get()
    if existing is token:
        token.raise_if_cancelled("request_start")
        yield token
        return
    if existing is not None:
        raise RuntimeError(
            f"Cannot bind request {token.request_id!r} over {existing.request_id!r}"
        )

    context_token = _CURRENT_CANCELLATION.set(token)
    try:
        token.raise_if_cancelled("request_start")
        yield token
    finally:
        _CURRENT_CANCELLATION.reset(context_token)


@contextmanager
def cancellation_scope(request_id: str | None) -> Iterator[CancellationToken | None]:
    """Register and bind one request token for the current execution context."""

    existing = _CURRENT_CANCELLATION.get()
    if request_id is None:
        # Preserve an outer HTTP/request scope when lower-level code does not
        # repeat the id explicitly.
        yield existing
        return

    normalized = REQUEST_CANCELLATIONS.normalize_request_id(request_id)
    if existing is not None and existing.request_id == normalized:
        # This lets the HTTP handler bind cancellation before preprocessing and
        # still pass the same id into ModelRouter.generate without a duplicate
        # registration or premature unregister.
        existing.raise_if_cancelled("request_start")
        yield existing
        return

    token = register_request(normalized)
    completed_normally = False
    try:
        with bind_cancellation(token):
            yield token
        completed_normally = True
    finally:
        finish_request(token, completed_normally=completed_normally)


def current_cancellation_token() -> CancellationToken | None:
    return _CURRENT_CANCELLATION.get()


def raise_if_cancelled(stage: str = "") -> None:
    token = current_cancellation_token()
    if token is not None:
        token.raise_if_cancelled(stage)


@contextmanager
def request_commit_gate() -> Iterator[CancellationToken | None]:
    """Atomically make irreversible side effects win or lose against cancel.

    Cancellation that transitions first raises before the body is entered.
    Once the body starts, detailed cancellation reports ``committing`` and the
    legacy bool API returns False, so callers cannot promise a rollback.
    """

    token = current_cancellation_token()
    if token is None:
        yield None
        return

    owns_transition = token.begin_commit()
    try:
        yield token
    finally:
        if owns_transition:
            token.finish_commit()


def cancel_request_status(request_id: str, *, allow_early: bool = False) -> CancellationRequestResult:
    """Request cancellation and report accepted, repeated or too-late state."""

    return REQUEST_CANCELLATIONS.cancel_status(request_id, allow_early=allow_early)


def cancel_request(request_id: str) -> bool:
    """Legacy bool API: True only when cancellation is accepted/idempotent."""

    return cancel_request_status(request_id).cancelled


def is_request_active(request_id: str) -> bool:
    return REQUEST_CANCELLATIONS.is_active(request_id)
