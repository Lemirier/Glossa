from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from app_logging import get_logger


LOGGER = get_logger(__name__)


def local_ollama_url(config_path: Path) -> str | None:
    """Manage only the local Ollama endpoint used by the configured models."""
    config = json.loads(config_path.read_text(encoding="utf-8"))
    endpoints: set[str] = set()
    for model in config.get("models", {}).values():
        if model.get("provider", "").casefold() != "ollama":
            continue
        parsed = urlsplit(model.get("base_url", ""))
        if parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
            continue
        if parsed.scheme != "http" or parsed.path not in {"", "/"}:
            raise ValueError("Local Ollama must use an HTTP base URL without a path")
        host = "[::1]" if parsed.hostname == "::1" else "127.0.0.1"
        endpoints.add(f"http://{host}:{parsed.port or 11434}")
    if len(endpoints) > 1:
        raise ValueError("Automatic startup supports one local Ollama port")
    return next(iter(endpoints), None)


def find_ollama_executable() -> Path:
    candidates: list[Path] = []
    command = shutil.which("ollama")
    if command:
        candidates.append(Path(command))
    for variable, suffix in (
        ("LOCALAPPDATA", "Programs/Ollama/ollama.exe"),
        ("ProgramFiles", "Ollama/ollama.exe"),
    ):
        directory = os.environ.get(variable)
        if directory:
            candidates.append(Path(directory) / suffix)
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise FileNotFoundError("Ollama is not installed or cannot be located")


def ollama_ready(base_url: str) -> bool:
    try:
        # A local service must not be routed through a system HTTP proxy.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(base_url + "/api/version", timeout=0.5) as response:
            payload = json.load(response)
            return response.status == 200 and isinstance(payload, dict) and bool(payload.get("version"))
    except (OSError, ValueError):
        return False


def _process_image(handle: int) -> Path | None:
    from ctypes import wintypes

    query = ctypes.windll.kernel32.QueryFullProcessImageNameW
    query.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    query.restype = wintypes.BOOL
    buffer = ctypes.create_unicode_buffer(32768)
    size = wintypes.DWORD(len(buffer))
    if query(int(handle), 0, buffer, ctypes.byref(size)):
        return Path(buffer.value)
    return None


def stop_installed_ollama(install_dir: Path) -> None:
    """Stop the tray app first, then its server/runners, using verified handles."""
    if os.name != "nt":
        return
    import win32api
    import win32con
    import win32event
    import win32process
    import pywintypes

    handles = []
    try:
        for pid in win32process.EnumProcesses():
            handle = None
            try:
                handle = win32api.OpenProcess(
                    win32con.PROCESS_QUERY_LIMITED_INFORMATION
                    | win32con.PROCESS_TERMINATE
                    | win32con.SYNCHRONIZE,
                    False,
                    pid,
                )
                image = _process_image(handle)
                if (
                    image is not None
                    and image.name.casefold().startswith("ollama")
                    and image.is_relative_to(install_dir)
                ):
                    handles.append((image.name.casefold() != "ollama app.exe", pid, handle))
                    handle = None
            except (OSError, pywintypes.error):
                continue  # System and already-exited processes are expected.
            finally:
                if handle is not None:
                    handle.Close()
        for _, pid, handle in sorted(handles, key=lambda item: item[0]):
            try:
                if win32event.WaitForSingleObject(handle, 0) == win32event.WAIT_OBJECT_0:
                    continue
                win32api.TerminateProcess(handle, 0)
                win32event.WaitForSingleObject(handle, 2000)
                LOGGER.info("ollama_process_stopped pid=%d", pid)
            except (OSError, pywintypes.error):
                LOGGER.exception("ollama_process_stop_failed pid=%d", pid)
    finally:
        for _, _, handle in handles:
            handle.Close()


class OllamaLifecycle:
    def __init__(self, config_path: Path):
        self.base_url = local_ollama_url(config_path)
        self.executable: Path | None = None
        self.process: subprocess.Popen | None = None
        self.active = False

    def start(
        self,
        start_process: Callable,
        *,
        timeout: float = 20.0,
        cancelled: Callable[[], bool] = lambda: False,
    ) -> None:
        if self.base_url is None:
            LOGGER.info("ollama_lifecycle_skipped reason=no_local_endpoint")
            return
        self.executable = find_ollama_executable()
        self.active = True
        if ollama_ready(self.base_url):
            LOGGER.info("ollama_existing_service_reused")
            return
        app = self.executable.with_name("ollama app.exe")
        args = [str(app)] if os.name == "nt" and app.is_file() else [str(self.executable), "serve"]
        self.process = start_process(
            args,
            "ollama",
            extra_env={"OLLAMA_HOST": self.base_url.removeprefix("http://")},
        )
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if cancelled():
                raise RuntimeError("Glossa startup was cancelled")
            if ollama_ready(self.base_url):
                LOGGER.info("ollama_service_ready pid=%d", self.process.pid)
                return
            time.sleep(0.2)
        raise RuntimeError("Ollama did not become ready before the startup timeout")

    def stop(self) -> None:
        if not self.active:
            return
        try:
            if self.executable is not None:
                stop_installed_ollama(self.executable.parent)
            if self.process is not None:
                if self.process.poll() is None:
                    self.process.terminate()
                self.process.wait(timeout=4)
        except (OSError, subprocess.SubprocessError):
            LOGGER.exception("ollama_shutdown_failed")
        finally:
            self.active = False
