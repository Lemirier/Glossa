from __future__ import annotations

import os
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR_ENV = "GLOSSA_DATA_DIR"
# Deliberately outside the user-designated project workspace: Glossa's own tools must not reach her private state.
DEFAULT_DATA_DIR = BASE_DIR / "data"


def resolve_data_dir() -> Path:
    """Resolve Glossa's private data directory at call time.

    Every consumer must resolve through here instead of binding a module-level
    default argument.  A default argument is evaluated once at import time, and
    that is precisely what let the test suite share the live store: importing
    ``main`` constructed a ``MemoryStore`` over the real ``data/`` directory, so
    a single ``reset()`` assertion truncated real chat history.  Resolving per
    call lets ``tests/_bootstrap.py`` (or anyone relocating Glossa's state)
    point ``GLOSSA_DATA_DIR`` somewhere else before the first store is built.
    """

    override = os.getenv(DATA_DIR_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    return DEFAULT_DATA_DIR


def protected_data_roots() -> tuple[Path, ...]:
    roots = (DEFAULT_DATA_DIR, resolve_data_dir())
    return tuple(dict.fromkeys(p for root in roots for p in (root.absolute(), root.resolve(strict=False))))


def resolve_log_path() -> Path:
    return resolve_data_dir() / "glossa.log"


def resolve_private_dir() -> Path:
    return resolve_data_dir() / "private"


def resolve_token_path() -> Path:
    return resolve_private_dir() / "api_token"
