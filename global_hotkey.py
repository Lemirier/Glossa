from __future__ import annotations

import ctypes
import logging
import sys
import threading
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from PySide6.QtCore import QCoreApplication, QObject, Signal


LOGGER = logging.getLogger("glossa.global_hotkey")

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
PM_NOREMOVE = 0x0000
ERROR_HOTKEY_ALREADY_REGISTERED = 1409
HOTKEY_ID = 0x474C


@dataclass(frozen=True, slots=True)
class HotkeySpec:
    """One Win32 hotkey registration.

    ``MOD_NOREPEAT`` is included in the default modifiers so holding the key
    down produces one activation instead of a stream of repeated signals.
    """

    modifiers: int
    virtual_key: int
    display_name: str

    def __post_init__(self) -> None:
        if not 1 <= self.virtual_key <= 0xFE:
            raise ValueError("virtual_key must be a Win32 virtual-key code")
        if not self.display_name.strip():
            raise ValueError("display_name must not be empty")


DEFAULT_HOTKEY = HotkeySpec(
    modifiers=MOD_CONTROL | MOD_ALT | MOD_NOREPEAT,
    virtual_key=ord("G"),
    display_name="Ctrl+Alt+G",
)


class HotkeyState(str, Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    REGISTERED = "registered"
    CONFLICT = "conflict"
    FAILED = "failed"
    STOPPING = "stopping"
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True, slots=True)
class HotkeyStatus:
    state: HotkeyState
    shortcut: str
    message: str
    error_code: int | None = None

    @property
    def registered(self) -> bool:
        return self.state is HotkeyState.REGISTERED


RegistrationCallback = Callable[[bool, int | None], None]
ActivationCallback = Callable[[], None]


class HotkeyBackend(Protocol):
    def run(
        self,
        spec: HotkeySpec,
        hotkey_id: int,
        stop_requested: threading.Event,
        on_registration: RegistrationCallback,
        on_activation: ActivationCallback,
    ) -> None: ...

    def request_stop(self) -> None: ...


BackendFactory = Callable[[], HotkeyBackend]


class _Win32HotkeyBackend:
    """Blocking Win32 message loop intended to run only on a worker thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread_id = 0
        self._user32 = None

    @staticmethod
    def _configure_functions(user32, kernel32) -> None:
        user32.RegisterHotKey.argtypes = (
            wintypes.HWND,
            ctypes.c_int,
            wintypes.UINT,
            wintypes.UINT,
        )
        user32.RegisterHotKey.restype = wintypes.BOOL
        user32.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.UnregisterHotKey.restype = wintypes.BOOL
        user32.PeekMessageW.argtypes = (
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
            wintypes.UINT,
        )
        user32.PeekMessageW.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = (
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        )
        user32.GetMessageW.restype = ctypes.c_int
        user32.PostThreadMessageW.argtypes = (
            wintypes.DWORD,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        )
        user32.PostThreadMessageW.restype = wintypes.BOOL
        kernel32.GetCurrentThreadId.argtypes = ()
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    def run(
        self,
        spec: HotkeySpec,
        hotkey_id: int,
        stop_requested: threading.Event,
        on_registration: RegistrationCallback,
        on_activation: ActivationCallback,
    ) -> None:
        if sys.platform != "win32":
            raise RuntimeError("Win32 hotkey backend used on a non-Windows platform")

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._configure_functions(user32, kernel32)

        message = wintypes.MSG()
        # A thread cannot receive PostThreadMessage until its message queue has
        # been created. PeekMessage creates it without consuming anything.
        user32.PeekMessageW(ctypes.byref(message), None, 0, 0, PM_NOREMOVE)
        thread_id = int(kernel32.GetCurrentThreadId())
        with self._lock:
            self._user32 = user32
            self._thread_id = thread_id

        registered = False
        try:
            if stop_requested.is_set():
                return

            ctypes.set_last_error(0)
            if not user32.RegisterHotKey(
                None,
                hotkey_id,
                spec.modifiers,
                spec.virtual_key,
            ):
                on_registration(False, ctypes.get_last_error() or None)
                return

            registered = True
            on_registration(True, None)

            while True:
                result = int(user32.GetMessageW(ctypes.byref(message), None, 0, 0))
                if result == 0:
                    break
                if result == -1:
                    error_code = ctypes.get_last_error() or 1
                    raise OSError(error_code, "GetMessageW failed")
                if message.message == WM_HOTKEY and int(message.wParam) == hotkey_id:
                    on_activation()
        finally:
            if registered:
                user32.UnregisterHotKey(None, hotkey_id)
            with self._lock:
                self._thread_id = 0
                self._user32 = None

    def request_stop(self) -> None:
        with self._lock:
            thread_id = self._thread_id
            user32 = self._user32
        if thread_id and user32 is not None:
            user32.PostThreadMessageW(thread_id, WM_QUIT, 0, 0)


class GlobalHotkey(QObject):
    """Asynchronous, process-owned Windows global hotkey.

    ``enable`` returns immediately. Registration success, conflicts, and
    failures arrive through ``status_changed`` and are also available through
    ``status``/``wait_until_ready``. ``activated`` is emitted from the worker
    thread through Qt's signal bridge, so QObject receivers execute on their
    own (normally the GUI) thread without a polling loop in the UI.
    """

    activated = Signal()
    status_changed = Signal(object)

    def __init__(
        self,
        spec: HotkeySpec = DEFAULT_HOTKEY,
        parent: QObject | None = None,
        *,
        platform_name: str | None = None,
        backend_factory: BackendFactory | None = None,
    ) -> None:
        super().__init__(parent)
        self.spec = spec
        self._platform_name = sys.platform if platform_name is None else platform_name
        self._backend_factory = backend_factory or _Win32HotkeyBackend
        self._lock = threading.RLock()
        self._stop_requested = threading.Event()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._backend: HotkeyBackend | None = None
        self._bound_application: QCoreApplication | None = None
        self._status = self._make_status(HotkeyState.STOPPED)

    @property
    def status(self) -> HotkeyStatus:
        with self._lock:
            return self._status

    @property
    def is_registered(self) -> bool:
        return self.status.registered

    @property
    def is_running(self) -> bool:
        with self._lock:
            return bool(self._thread and self._thread.is_alive())

    def enable(self) -> bool:
        """Begin registering the shortcut without blocking the caller."""

        if self._platform_name != "win32":
            self._publish_status(HotkeyState.UNSUPPORTED)
            return False

        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self._status.state in {
                    HotkeyState.STARTING,
                    HotkeyState.REGISTERED,
                }
            try:
                backend = self._backend_factory()
            except Exception as exc:
                LOGGER.exception("global_hotkey_backend_creation_failed")
                self._publish_status(
                    HotkeyState.FAILED,
                    message=f"全局热键后端创建失败：{exc.__class__.__name__}",
                )
                return False

            self._backend = backend
            self._stop_requested = threading.Event()
            self._ready.clear()
            self._thread = threading.Thread(
                target=self._thread_main,
                args=(backend, self._stop_requested),
                daemon=True,
                name="glossa-global-hotkey",
            )
            thread = self._thread
            self._publish_status(HotkeyState.STARTING)
            thread.start()
        return True

    def set_enabled(self, enabled: bool) -> bool:
        return self.enable() if enabled else self.disable()

    def disable(self, *, wait: bool = True, timeout: float = 2.0) -> bool:
        """Request unregistration and optionally wait for the worker to exit."""

        with self._lock:
            thread = self._thread
            backend = self._backend
            if thread is None or not thread.is_alive():
                self._thread = None
                self._backend = None
                self._publish_status(HotkeyState.STOPPED)
                return True
            stop_requested = self._stop_requested
            stop_requested.set()
            self._publish_status(HotkeyState.STOPPING)

        try:
            if backend is not None:
                backend.request_stop()
        except Exception:
            LOGGER.exception("global_hotkey_stop_request_failed")

        if wait and thread is not threading.current_thread():
            thread.join(max(0.0, timeout))
        stopped = not thread.is_alive()
        if stopped:
            self._publish_status(HotkeyState.STOPPED)
        return stopped

    def close(self) -> bool:
        return self.disable()

    def wait_until_ready(self, timeout: float = 2.0) -> HotkeyStatus:
        """Testing/CLI helper; GUI code should prefer ``status_changed``."""

        self._ready.wait(max(0.0, timeout))
        return self.status

    def bind_to_application_shutdown(self, app: QCoreApplication | None = None) -> bool:
        """Connect clean shutdown to the current Qt application's lifetime."""

        application = app or QCoreApplication.instance()
        if application is None:
            return False
        if self._bound_application is application:
            return True
        if self._bound_application is not None:
            try:
                self._bound_application.aboutToQuit.disconnect(self.close)
            except (RuntimeError, TypeError):
                pass
        application.aboutToQuit.connect(self.close)
        self._bound_application = application
        return True

    def _thread_main(
        self,
        backend: HotkeyBackend,
        stop_requested: threading.Event,
    ) -> None:
        registration_reported = False

        def on_registration(ok: bool, error_code: int | None) -> None:
            nonlocal registration_reported
            registration_reported = True
            if stop_requested.is_set():
                return
            if ok:
                self._publish_status(HotkeyState.REGISTERED)
            elif error_code == ERROR_HOTKEY_ALREADY_REGISTERED:
                self._publish_status(HotkeyState.CONFLICT, error_code=error_code)
            else:
                self._publish_status(HotkeyState.FAILED, error_code=error_code)

        def on_activation() -> None:
            if not stop_requested.is_set():
                self.activated.emit()

        try:
            backend.run(
                self.spec,
                HOTKEY_ID,
                stop_requested,
                on_registration,
                on_activation,
            )
            current_state = self.status.state
            if stop_requested.is_set():
                self._publish_status(HotkeyState.STOPPED)
            elif not registration_reported:
                self._publish_status(
                    HotkeyState.FAILED,
                    message="全局热键线程结束，但没有返回注册结果。",
                )
            elif current_state is HotkeyState.REGISTERED:
                self._publish_status(
                    HotkeyState.FAILED,
                    message="全局热键消息线程意外结束。",
                )
        except Exception as exc:
            LOGGER.exception("global_hotkey_worker_failed")
            if stop_requested.is_set():
                self._publish_status(HotkeyState.STOPPED)
            else:
                self._publish_status(
                    HotkeyState.FAILED,
                    message=f"全局热键线程失败：{exc.__class__.__name__}",
                )
        finally:
            with self._lock:
                if self._thread is threading.current_thread():
                    self._thread = None
                    self._backend = None

    def _publish_status(
        self,
        state: HotkeyState,
        *,
        error_code: int | None = None,
        message: str | None = None,
    ) -> None:
        status = self._make_status(state, error_code=error_code, message=message)
        with self._lock:
            if status == self._status:
                return
            self._status = status
            if state in {
                HotkeyState.REGISTERED,
                HotkeyState.CONFLICT,
                HotkeyState.FAILED,
                HotkeyState.STOPPED,
                HotkeyState.UNSUPPORTED,
            }:
                self._ready.set()
        self.status_changed.emit(status)

    def _make_status(
        self,
        state: HotkeyState,
        *,
        error_code: int | None = None,
        message: str | None = None,
    ) -> HotkeyStatus:
        if message is None:
            messages = {
                HotkeyState.STOPPED: "全局热键未启用。",
                HotkeyState.STARTING: f"正在注册 {self.spec.display_name}。",
                HotkeyState.REGISTERED: f"全局热键已启用：{self.spec.display_name}。",
                HotkeyState.CONFLICT: f"{self.spec.display_name} 已被其他程序占用。",
                HotkeyState.FAILED: f"{self.spec.display_name} 注册失败。",
                HotkeyState.STOPPING: "正在关闭全局热键。",
                HotkeyState.UNSUPPORTED: "当前系统不支持 Windows 全局热键。",
            }
            message = messages[state]
        return HotkeyStatus(state, self.spec.display_name, message, error_code)


__all__ = [
    "DEFAULT_HOTKEY",
    "ERROR_HOTKEY_ALREADY_REGISTERED",
    "GlobalHotkey",
    "HotkeySpec",
    "HotkeyState",
    "HotkeyStatus",
    "MOD_ALT",
    "MOD_CONTROL",
    "MOD_NOREPEAT",
    "MOD_SHIFT",
    "MOD_WIN",
]
