"""Process-wide, idempotent isolation for every unittest discovery mode.

This module intentionally imports only the Python standard library. In
particular, it must set ``GLOSSA_DATA_DIR`` before importing any Glossa module:
several application modules construct stores, API tokens, or log paths during
import, and changing the environment afterwards is too late for those objects.
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from pathlib import Path


DATA_DIR_ENV = "GLOSSA_DATA_DIR"
QT_PLATFORM_ENV = "QT_QPA_PLATFORM"
SHUTDOWN_SIGNAL_DISABLE_ENV = "GLOSSA_DISABLE_GLOBAL_SHUTDOWN_SIGNAL"
_OWNER_PID_ENV = "GLOSSA_TEST_BOOTSTRAP_PID"
_DATA_DIR_MARKER_ENV = "GLOSSA_TEST_BOOTSTRAP_DIR"
_TEMP_PREFIX = "glossa-tests-"


def _remove_test_directory(path: Path) -> None:
    """Best-effort process-exit cleanup; teardown must never mask results."""

    shutil.rmtree(path, ignore_errors=True)


def ensure_test_environment() -> Path:
    """Return this process's unique temporary Glossa data directory.

    The PID marker keeps this idempotent even if the file is imported once as
    ``tests._bootstrap`` and once as top-level ``_bootstrap``. An inherited
    marker from a parent process is never reused, so parallel runners cannot
    race through a shared test store.
    """

    pid = os.getpid()
    # Qt closes remaining top-level widgets while a test interpreter exits.
    # A production GlossaWindow responds by signalling the launcher's named
    # Windows shutdown event; tests must never terminate a separately running
    # desktop instance on the same machine.
    os.environ[SHUTDOWN_SIGNAL_DISABLE_ENV] = "1"
    marker_pid = os.environ.get(_OWNER_PID_ENV, "")
    marker_dir = os.environ.get(_DATA_DIR_MARKER_ENV, "")
    if marker_pid == str(pid) and marker_dir:
        existing = Path(marker_dir)
        if existing.is_dir():
            os.environ[DATA_DIR_ENV] = str(existing)
            os.environ[QT_PLATFORM_ENV] = "offscreen"
            return existing

    temporary = Path(tempfile.mkdtemp(prefix=f"{_TEMP_PREFIX}{pid}-")).resolve()
    os.environ[DATA_DIR_ENV] = str(temporary)
    os.environ[QT_PLATFORM_ENV] = "offscreen"
    os.environ[_OWNER_PID_ENV] = str(pid)
    os.environ[_DATA_DIR_MARKER_ENV] = str(temporary)
    atexit.register(_remove_test_directory, temporary)
    return temporary


TEST_DATA_DIR = ensure_test_environment()
