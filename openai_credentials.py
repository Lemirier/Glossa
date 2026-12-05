"""OpenAI key for Glossa. Windows installations can keep a user-encrypted local copy."""
from __future__ import annotations

import getpass
import os
import tempfile
from pathlib import Path

from api_auth import secure_private_path
from data_paths import resolve_private_dir


def _key_path() -> Path:
    return resolve_private_dir() / "openai.dpapi"


def read_openai_api_key() -> str:
    configured = os.getenv("OPENAI_API_KEY", "").strip()
    if configured or os.name != "nt":
        return configured
    try:
        encrypted = _key_path().read_bytes()
    except OSError:
        return ""
    import pywintypes
    import win32crypt

    try:
        return win32crypt.CryptUnprotectData(encrypted, None, None, None, 1)[1].decode("ascii")
    except (pywintypes.error, UnicodeDecodeError):
        return ""


def save_windows_key(key: str) -> None:
    if os.name != "nt":
        raise RuntimeError("请设置 OPENAI_API_KEY 环境变量。")
    key = key.strip()
    if not key or not key.isascii() or not key.isprintable() or any(c.isspace() for c in key):
        raise ValueError("密钥为空或含有无效字符。")
    import win32crypt

    target = _key_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    secure_private_path(target.parent, directory=True)
    encrypted = win32crypt.CryptProtectData(key.encode("ascii"), "Glossa OpenAI", None, None, None, 1)
    descriptor, name = tempfile.mkstemp(dir=target.parent, prefix=".openai-")
    tmp = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as staging:
            staging.write(encrypted)
        secure_private_path(tmp, directory=False)
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)


if __name__ == "__main__":
    save_windows_key(getpass.getpass("OpenAI API key: "))
    print("Glossa credential saved.")
