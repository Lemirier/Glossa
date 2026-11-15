from __future__ import annotations

import csv
import os
import re
import secrets
import subprocess
import threading
from pathlib import Path

from data_paths import resolve_token_path


BASE_DIR = Path(__file__).resolve().parent
TOKEN_PATH = resolve_token_path()
PRIVATE_DATA_DIR = TOKEN_PATH.parent
TOKEN_HEADER = "X-Glossa-Token"
TOKEN_ENV = "GLOSSA_API_TOKEN"
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{32,256}")

_TOKEN_LOCK = threading.Lock()


class ApiTokenError(RuntimeError):
    pass


def _valid_token(value: str) -> bool:
    return TOKEN_PATTERN.fullmatch(str(value or "").strip()) is not None


def _windows_creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _current_windows_user_sid() -> str:
    completed = subprocess.run(
        ["whoami.exe", "/user", "/fo", "csv", "/nh"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
        timeout=5,
        creationflags=_windows_creation_flags(),
    )
    rows = list(csv.reader(completed.stdout.splitlines()))
    if not rows or len(rows[0]) < 2 or not rows[0][1].startswith("S-1-"):
        raise ApiTokenError("cannot_resolve_current_user_sid")
    return rows[0][1]


def _run_icacls(path: Path, directory: bool) -> None:
    user_sid = _current_windows_user_sid()
    inheritance = "(OI)(CI)F" if directory else "F"
    grants = [
        f"*{user_sid}:{inheritance}",
        f"*S-1-5-18:{inheritance}",
        f"*S-1-5-32-544:{inheritance}",
    ]
    completed = subprocess.run(
        [
            "icacls.exe",
            str(path),
            "/inheritance:r",
            "/grant:r",
            *grants,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=10,
        creationflags=_windows_creation_flags(),
    )
    if completed.returncode != 0:
        raise ApiTokenError(f"cannot_secure_token_acl:{completed.returncode}")


def secure_private_path(path: Path, directory: bool) -> None:
    if os.name == "nt":
        _run_icacls(path, directory)
        return
    path.chmod(0o700 if directory else 0o600)


def _read_token_file(path: Path) -> str:
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return value if _valid_token(value) else ""


def ensure_api_token(path: Path | None = None) -> str:
    """Return a stable 256-bit local API token, creating it with private ACLs."""

    with _TOKEN_LOCK:
        path = Path(path) if path is not None else resolve_token_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        secure_private_path(path.parent, directory=True)

        configured = os.getenv(TOKEN_ENV, "").strip()
        existing = _read_token_file(path)
        token = configured if _valid_token(configured) else existing
        if not token:
            token = secrets.token_urlsafe(32)

        if existing != token:
            temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
            try:
                temporary.write_text(token + "\n", encoding="utf-8")
                secure_private_path(temporary, directory=False)
                temporary.replace(path)
            finally:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
        secure_private_path(path, directory=False)

        if not _valid_token(token):
            raise ApiTokenError("invalid_api_token")
        return token


def read_api_token(path: Path | None = None) -> str:
    configured = os.getenv(TOKEN_ENV, "").strip()
    if _valid_token(configured):
        return configured
    resolved = Path(path) if path is not None else resolve_token_path()
    token = _read_token_file(resolved)
    if token:
        return token
    return ensure_api_token(resolved)


def api_headers(token: str | None = None) -> dict[str, str]:
    return {TOKEN_HEADER: token or read_api_token()}


def token_matches(expected: str, provided: str | None) -> bool:
    candidate = str(provided or "")
    return bool(candidate) and secrets.compare_digest(expected, candidate)
