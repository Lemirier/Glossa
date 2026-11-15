from __future__ import annotations

import logging
import os
import sys
import threading
from pathlib import Path

from data_paths import resolve_log_path
from temporary_session import PrivacyLogFilter, PrivacyStream


BASE_DIR = Path(__file__).resolve().parent
# Snapshot for the launcher, which redirects child output before any logger is
# configured.  Everything else resolves lazily so tests never append to the
# production log.
LOG_PATH = resolve_log_path()
MAX_LOG_BYTES = 5 * 1024 * 1024
LOG_BACKUP_COUNT = 5
LOGGER_NAMESPACE = "glossa"
CHILD_STREAM_ENV = "GLOSSA_LOG_TO_STDERR"

_CONFIG_LOCK = threading.Lock()


def rotate_log_file(
    path: Path | None = None,
    max_bytes: int = MAX_LOG_BYTES,
    backup_count: int = LOG_BACKUP_COUNT,
) -> bool:
    """Rotate an oversized log before processes start writing to it."""

    path = Path(path) if path is not None else resolve_log_path()
    try:
        if not path.exists() or path.stat().st_size < max(1, max_bytes):
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        oldest = path.with_name(f"{path.name}.{backup_count}")
        if oldest.exists():
            oldest.unlink()
        for index in range(backup_count - 1, 0, -1):
            source = path.with_name(f"{path.name}.{index}")
            if source.exists():
                source.replace(path.with_name(f"{path.name}.{index + 1}"))
        path.replace(path.with_name(f"{path.name}.1"))
        return True
    except OSError:
        # Logging must never make the application unstartable.  The caller will
        # still attempt to append to the current file or stderr.
        return False


def configure_logging(
    component: str,
    *,
    log_path: Path | None = None,
    stream_only: bool | None = None,
    force: bool = False,
) -> logging.Logger:
    """Configure privacy-conscious diagnostics for one Glossa process.

    Child processes launched by ``glossa_launcher`` log to stderr, which the
    launcher redirects into the same file.  Direct/manual runs append to the
    file themselves.  Rotation happens only during configuration so multiple
    child processes never race a live rotating handler.
    """

    resolved_log_path = Path(log_path) if log_path is not None else resolve_log_path()
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if stream is not None and not isinstance(stream, PrivacyStream):
            setattr(sys, name, PrivacyStream(stream))
    for configured in [logging.getLogger(), *list(logging.Logger.manager.loggerDict.values())]:
        if isinstance(configured, logging.Logger):
            for existing in configured.handlers:
                if not any(isinstance(item, PrivacyLogFilter) for item in existing.filters):
                    existing.addFilter(PrivacyLogFilter())
    logger = logging.getLogger(LOGGER_NAMESPACE)
    with _CONFIG_LOCK:
        owned_handlers = [handler for handler in logger.handlers if getattr(handler, "_glossa_handler", False)]
        if force:
            for handler in owned_handlers:
                logger.removeHandler(handler)
                handler.close()
            owned_handlers = []
        if owned_handlers:
            return logger

        logger.setLevel(logging.INFO)
        logger.propagate = False
        use_stream = (
            os.getenv(CHILD_STREAM_ENV) == "1"
            if stream_only is None
            else bool(stream_only)
        )

        if use_stream and sys.stderr is not None:
            handler: logging.Handler = logging.StreamHandler(sys.stderr)
        else:
            resolved_log_path.parent.mkdir(parents=True, exist_ok=True)
            rotate_log_file(resolved_log_path)
            handler = logging.FileHandler(resolved_log_path, encoding="utf-8")

        handler.setLevel(logging.INFO)
        handler.addFilter(PrivacyLogFilter())
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s | %(levelname)s | pid=%(process)d | %(threadName)s | "
                "%(name)s | %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
        setattr(handler, "_glossa_handler", True)
        logger.addHandler(handler)

    logger.info("logging_initialized component=%s", component)
    return logger


def get_logger(module_name: str) -> logging.Logger:
    normalized = module_name.rsplit(".", 1)[-1]
    return logging.getLogger(f"{LOGGER_NAMESPACE}.{normalized}")
