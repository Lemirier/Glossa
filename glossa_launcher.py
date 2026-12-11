from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from app_logging import CHILD_STREAM_ENV, LOG_PATH, configure_logging, get_logger
from api_auth import api_headers, ensure_api_token
from identity import API_BASE_URL, API_HOST, API_PORT, INSTANCE_MUTEX_NAME, SHUTDOWN_EVENT_NAME, WINDOW_TITLE
from ollama_lifecycle import OllamaLifecycle
from temporary_session import clear_marker


BASE_DIR = Path(__file__).resolve().parent
LIVE_URL = f"{API_BASE_URL}/live"
SW_HIDE = 0
MUTEX_NAME = INSTANCE_MUTEX_NAME
DESKTOP_WINDOW_TITLE = WINDOW_TITLE
SW_RESTORE = 9
WAIT_OBJECT_0 = 0

configure_logging("launcher")
LOGGER = get_logger(__name__)


def python_exe(gui: bool = False) -> Path:
    name = "pythonw.exe" if gui else "python.exe"
    candidate = BASE_DIR / ".venv" / "Scripts" / name
    if candidate.exists():
        return candidate

    fallback = BASE_DIR / ".venv" / "Scripts" / "python.exe"
    if fallback.exists():
        return fallback

    return Path(sys.executable)


def creation_flags() -> int:
    if os.name != "nt":
        return 0
    # DETACHED_PROCESS would override CREATE_NO_WINDOW and leave console
    # helpers started by Ollama without a hidden console to inherit.
    return subprocess.CREATE_NO_WINDOW


def startup_info() -> subprocess.STARTUPINFO | None:
    if os.name != "nt":
        return None

    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = SW_HIDE
    return info


def hide_parent_console() -> None:
    if os.name != "nt":
        return

    try:
        import ctypes

        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, SW_HIDE)
    except Exception:
        LOGGER.exception("hide_parent_console_failed")


def acquire_single_instance() -> int | None:
    if os.name != "nt":
        return 1

    import ctypes

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_bool
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        return None
    if kernel32.GetLastError() == 183:
        kernel32.CloseHandle(handle)
        return None
    return handle


def release_single_instance(handle: int | None) -> None:
    if os.name == "nt" and handle:
        import ctypes

        ctypes.windll.kernel32.CloseHandle(handle)


def create_shutdown_event() -> int | None:
    if os.name != "nt":
        return None

    import ctypes

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateEventW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.CreateEventW.restype = ctypes.c_void_p
    kernel32.ResetEvent.argtypes = [ctypes.c_void_p]
    kernel32.ResetEvent.restype = ctypes.c_bool
    handle = kernel32.CreateEventW(None, True, False, SHUTDOWN_EVENT_NAME)
    if handle:
        kernel32.ResetEvent(handle)
    return handle or None


def shutdown_requested(handle: int | None) -> bool:
    if os.name != "nt" or not handle:
        return False

    import ctypes

    kernel32 = ctypes.windll.kernel32
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    kernel32.WaitForSingleObject.restype = ctypes.c_uint
    return kernel32.WaitForSingleObject(handle, 0) == WAIT_OBJECT_0


def close_shutdown_event(handle: int | None) -> None:
    if os.name == "nt" and handle:
        import ctypes

        ctypes.windll.kernel32.CloseHandle(handle)


def start_process(
    args: list[str], component: str = "child", *, extra_env: dict[str, str] | None = None
) -> subprocess.Popen:
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    env["PYTHONUTF8"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    env[CHILD_STREAM_ENV] = "1"
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8", buffering=1) as log_stream:
        process = subprocess.Popen(
            args,
            cwd=BASE_DIR,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_stream,
            stderr=subprocess.STDOUT,
            creationflags=creation_flags(),
            startupinfo=startup_info(),
        )
    LOGGER.info("process_started component=%s pid=%d", component, process.pid)
    return process


def wait_for_backend(timeout: float = 12.0) -> bool:
    deadline = time.monotonic() + timeout
    last_error = "not_ready"
    while time.monotonic() < deadline:
        try:
            request = urllib.request.Request(LIVE_URL, headers=api_headers())
            with urllib.request.urlopen(request, timeout=0.5) as response:
                if response.status == 200:
                    return True
                last_error = f"http_{response.status}"
        except OSError as exc:
            last_error = exc.__class__.__name__
            time.sleep(0.25)
    LOGGER.warning("backend_health_timeout timeout_seconds=%.1f last_error=%s", timeout, last_error)
    return False


def activate_glossa_window() -> bool:
    if os.name != "nt":
        return False

    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    handles: list[int] = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def visit(hwnd, _):
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        if buffer.value == DESKTOP_WINDOW_TITLE:
            handles.append(int(hwnd))
            return False
        return True

    user32.EnumWindows(callback_type(visit), 0)
    if not handles:
        return False

    hwnd = handles[0]
    user32.ShowWindow(hwnd, SW_RESTORE)
    user32.SetForegroundWindow(hwnd)
    return True


def recover_existing_instance() -> None:
    if activate_glossa_window():
        return
    if not wait_for_backend(timeout=1.5):
        return

    # The original desktop window may still be finishing startup; avoid a duplicate.
    time.sleep(0.5)
    if activate_glossa_window():
        return

    start_process(
        [str(python_exe(gui=True)), str(BASE_DIR / "glossa_desktop.py")],
        "desktop-recovered",
    )


def terminate(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return

    if os.name == "nt":
        try:
            with LOG_PATH.open("a", encoding="utf-8", buffering=1) as log_stream:
                completed = subprocess.run(
                    ["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                    stdin=subprocess.DEVNULL,
                    stdout=log_stream,
                    stderr=subprocess.STDOUT,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                    startupinfo=startup_info(),
                    timeout=5,
                    check=False,
                )
            LOGGER.info("process_taskkill pid=%d returncode=%d", process.pid, completed.returncode)
            process.wait(timeout=2)
            return
        except (OSError, subprocess.SubprocessError) as exc:
            LOGGER.warning("process_taskkill_failed pid=%d error=%s", process.pid, exc.__class__.__name__)

    process.terminate()
    try:
        process.wait(timeout=4)
    except subprocess.TimeoutExpired:
        process.kill()


def main() -> int:
    LOGGER.info("launcher_start")
    ensure_api_token()
    hide_parent_console()

    mutex = acquire_single_instance()
    if mutex is None:
        recover_existing_instance()
        return 0

    shutdown_event = None
    ollama = None
    backend = None
    desktop = None
    try:
        clear_marker()
        shutdown_event = create_shutdown_event()
        if os.name == "nt" and (BASE_DIR / "data" / "private" / "qwen4-normal.pending").is_file():
            try:
                from tools.install_normal_qwen4 import finish_pending_if_ready
                finish_pending_if_ready()
            except (OSError, RuntimeError, ValueError):
                LOGGER.exception("pending_qwen4_install_failed")
        ollama = OllamaLifecycle(BASE_DIR / "config" / "models.json", private=os.name == "nt")
        ollama.start(start_process, cancelled=lambda: shutdown_requested(shutdown_event))
        backend = start_process(
            [
                str(python_exe(gui=True)),
                "-m",
                "uvicorn",
                "main:app",
                "--host",
                API_HOST,
                "--port",
                str(API_PORT),
                "--log-level",
                "warning",
            ],
            "backend",
            extra_env=ollama.backend_env,
        )

        if not wait_for_backend():
            LOGGER.error("backend_start_failed pid=%d returncode=%s", backend.pid, backend.poll())
            return 1

        desktop = start_process(
            [str(python_exe(gui=True)), str(BASE_DIR / "glossa_desktop.py")],
            "desktop",
        )

        while desktop.poll() is None and backend.poll() is None:
            if shutdown_requested(shutdown_event):
                break
            time.sleep(0.2)
        LOGGER.info(
            "launcher_loop_ended desktop_returncode=%s backend_returncode=%s shutdown=%s",
            desktop.poll(),
            backend.poll(),
            shutdown_requested(shutdown_event),
        )
    finally:
        try:
            if desktop is not None:
                terminate(desktop)
        finally:
            try:
                if backend is not None:
                    terminate(backend)
            finally:
                try:
                    if ollama is not None:
                        ollama.stop()
                finally:
                    close_shutdown_event(shutdown_event)
                    clear_marker()
                    release_single_instance(mutex)

    return 0


if __name__ == "__main__":
    try:
        exit_code = main()
    except Exception:
        LOGGER.exception("launcher_unhandled_error")
        exit_code = 1
    raise SystemExit(exit_code)
