from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit
from uuid import uuid4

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


def _create_job(name: str):
    import win32job

    job = win32job.CreateJobObject(None, name)
    try:
        limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
        return job
    except BaseException:
        job.Close()
        raise


def _serve_in_job(name: str, command: list[str]) -> int:
    import win32api
    import win32job

    # Join before Ollama can create a runner. Only the launcher keeps a job
    # handle after this point, so even a launcher crash releases the whole tree.
    job = win32job.OpenJobObject(win32job.JOB_OBJECT_ASSIGN_PROCESS, False, name)
    try:
        win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
    finally:
        job.Close()
    return subprocess.call(
        command, stdin=subprocess.DEVNULL, stdout=sys.stdout,
        stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW,
    )


def _stop_job(job) -> None:
    import pywintypes
    import win32job

    try:
        win32job.TerminateJobObject(job, 0)
        # A runner may still be tearing down its CUDA context after the server
        # exits. Wait for the job before the launcher releases its instance lock.
        deadline = time.monotonic() + 5
        while win32job.QueryInformationJobObject(job, win32job.JobObjectBasicAccountingInformation)["ActiveProcesses"]:
            if time.monotonic() >= deadline:
                LOGGER.warning("owned_ollama_job_exit_timeout")
                break
            time.sleep(0.05)
    except pywintypes.error:
        LOGGER.exception("owned_ollama_job_shutdown_failed")
    finally:
        job.Close()


class OllamaLifecycle:
    def __init__(self, config_path: Path):
        self.base_url = local_ollama_url(config_path)
        self.process: subprocess.Popen | None = None
        self._job = None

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
        if self.process is not None:
            return
        if ollama_ready(self.base_url):
            LOGGER.info("ollama_existing_service_reused")
            return
        command = [str(find_ollama_executable()), "serve"]
        try:
            if os.name == "nt":
                name = "Local\\GlossaOllama-" + uuid4().hex
                self._job = _create_job(name)
                command = [sys.executable, str(Path(__file__).resolve()), name, *command]
            self.process = start_process(
                command, "ollama", extra_env={"OLLAMA_HOST": self.base_url.removeprefix("http://")},
            )
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if cancelled():
                    raise RuntimeError("Glossa startup was cancelled")
                if ollama_ready(self.base_url):
                    LOGGER.info("ollama_service_ready supervisor_pid=%d", self.process.pid)
                    return
                if self.process.poll() is not None:
                    raise RuntimeError("Ollama exited before becoming ready")
                time.sleep(0.2)
            raise RuntimeError("Ollama did not become ready before the startup timeout")
        except BaseException:
            self.stop()
            raise

    def stop(self) -> None:
        try:
            if self._job is not None:
                _stop_job(self._job)
                self._job = None
            elif self.process is not None and self.process.poll() is None:
                self.process.terminate()
            if self.process is not None:
                self.process.wait(timeout=4)
                LOGGER.info("owned_ollama_stopped supervisor_pid=%d", self.process.pid)
                self.process = None
        except (OSError, subprocess.SubprocessError):
            LOGGER.exception("owned_ollama_shutdown_failed")


if __name__ == "__main__":
    raise SystemExit(_serve_in_job(sys.argv[1], sys.argv[2:]))
