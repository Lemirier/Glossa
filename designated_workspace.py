"""User-chosen folder that Glossa may read and modify.

The folder is chosen from the desktop, stored under Glossa's private data
directory, and is never inferred from a chat message. Tools may read, create,
overwrite, move, and delete only inside that folder. Deletes land in
``Glossa回收站`` under the folder; a second delete of something already in the
trash is permanent. Credential paths stay refused, and the folder cannot be a
drive root, a system directory, or Glossa's own program and data directories.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import operation_policy as ops
from app_logging import get_logger
from directory_files import directory_page, latest_note, read_latest_file
from data_paths import protected_data_roots, resolve_data_dir
from privacy import sensitive_path_reason


LOGGER = get_logger(__name__)
STORE_NAME = "designated_workspace.json"
TRASH_DIRECTORY_NAME = "Glossa回收站"
_APP_ROOT = Path(__file__).resolve().parent

_WRITE_PATTERN = re.compile(
    r"(?:写入|写到|写进|修改|覆盖写入|覆盖|保存到|保存进|改掉|改一下|改成|再改|重改|改写|重写|替换|补上|补充|加上|添加|追加|续写|新建文件(?!夹)|创建文件(?!夹))"
)
_PLACEMENT_PATTERN = re.compile(
    r"(?:放(?:进|到)|保存(?:进|到)|输出(?:进|到)|写入|写到|写进|修改|改掉|改一下|改成|创建|新建)"
    r".{0,32}指定工作区|指定工作区.{0,32}"
    r"(?:放(?:进|到)|保存|写入|写到|写进|修改|改掉|改一下|改成|创建|新建)"
)
_MKDIR_PATTERN = re.compile(r"(?:建目录|创建目录|新建目录|创建文件夹|新建文件夹|建一个文件夹)")
_MOVE_PATTERN = re.compile(r"(?:移动到|移动|重命名|剪切到|剪切)")
_DELETE_PATTERN = re.compile(r"(?:删除|删掉|删了|移除|清理)")
_LOOK_PATTERN = re.compile(r"(?:列出|列一下|有哪些|看看|读取|打开|查看)")
_WORKSPACE_FILE_DELIVERY = re.compile(
    r"以\s*\.[A-Za-z0-9_+#-]{1,12}\s*文件"
    r"|(?:放(?:进|到)|保存(?:进|到)|写入|写到|写进|输出(?:进|到)).{0,24}"
    r"(?:指定工作区|(?<!代码)工作区)"
    r"|(?:在|向|到).{0,6}(?:指定工作区|(?<!代码)工作区).{0,24}"
    r"(?:完成|编写|生成|实现|交付|保存|写)"
)
DESIGNATED_TOOL_NAMES = frozenset({
    "workspace_list",
    "workspace_read",
    "workspace_write",
    "workspace_mkdir",
    "workspace_move",
    "workspace_delete",
})

_MESSAGES = {
    "operation_restricted": "用户已限制此操作，本次未执行。",
    "one_folder_per_operation": "一次操作只能使用一个已授权文件夹，请对不同目录分别调用。",
    "folder_edit_only": "额外文件夹仅授权读取、写入、新建和副本测试。",
    "empty_path": "请输入文件夹路径。",
    "invalid_path": "这个路径无效。",
    "not_absolute": "请输入完整的文件夹路径，例如 D:\\Projects\\Demo。",
    "not_found": "找不到这个文件夹。",
    "not_directory": "这不是文件夹。",
    "drive_root_not_allowed": "不能把整个磁盘指定为工作区。",
    "protected_app_data": "Glossa 的内部数据目录受保护。",
    "conflicting_paths": "操作中的路径重复，或存在文件与父目录冲突。",
    "not_directory_parent": "目标路径中的父目录是一个文件。",
    "protected_location": "不能指定系统目录，也不能指定 Glossa 自己的程序或数据目录。",
    "sensitive_directory": "不能指定存放凭据或私钥的目录。",
    "environment_file": "不能指定凭据或环境配置。",
    "credential_file": "不能指定凭据文件。",
    "local_secret_config": "不能指定密钥配置。",
    "private_key_or_keystore": "不能指定私钥或密钥库。",
    "designated_workspace_changed": "指定工作区已更改。请在新工作区重新发起这次操作。",
    "designated_workspace_not_set": "还没有指定工作区。请在右键面板里输入一个文件夹。",
    "designated_workspace_missing": "指定的文件夹已经不在了，请重新选择。",
    "path_outside_workspace": "这个路径不在指定工作区里。",
    "sensitive_path": "凭据、私钥和密钥配置不能读取或修改。",
    "protected_workspace_directory": "不能删除或移动工作区根目录和 Glossa回收站本身。",
}


LANGUAGE_EXTENSIONS = {
    "bash": ".sh",
    "c": ".c",
    "cpp": ".cpp",
    "csharp": ".cs",
    "css": ".css",
    "html": ".html",
    "java": ".java",
    "javascript": ".js",
    "js": ".js",
    "json": ".json",
    "jsx": ".jsx",
    "markdown": ".md",
    "md": ".md",
    "powershell": ".ps1",
    "python": ".py",
    "py": ".py",
    "rust": ".rs",
    "shell": ".sh",
    "sql": ".sql",
    "text": ".txt",
    "tsx": ".tsx",
    "typescript": ".ts",
    "ts": ".ts",
    "xml": ".xml",
    "yaml": ".yaml",
    "yml": ".yml",
}


class DesignatedWorkspaceError(RuntimeError):
    pass


def _message(code: str) -> str:
    return _MESSAGES.get(code, f"指定工作区操作失败：{code}")


def designated_error_message(code: str) -> str:
    return _message(str(code or "invalid_path"))


def store_path() -> Path:
    return resolve_data_dir() / STORE_NAME


# Freeze the project selected at the start of a chat across all its tool steps.
_REQUEST_ROOT = ContextVar("glossa_request_workspace", default=None)
_REQUEST_EXTRAS = ContextVar("glossa_request_extra_folders", default=None)


@contextmanager
def designated_workspace_scope():
    from computer_permissions import permission_turn
    token = _REQUEST_ROOT.set(_read_store())
    extras = _REQUEST_EXTRAS.set(tuple(_stored_extras()))
    try:
        with permission_turn():
            yield
    finally:
        _REQUEST_EXTRAS.reset(extras)
        _REQUEST_ROOT.reset(token)


def _normalize_text(path: Path) -> str:
    try:
        text = str(path.resolve(strict=False))
    except OSError:
        text = str(path)
    return os.path.normcase(text).rstrip("\\/")


def contains_path(root: Path, candidate: Path) -> bool:
    """Whether ``candidate`` is ``root`` or a path inside it, case-insensitively."""

    root_text = _normalize_text(root)
    candidate_text = _normalize_text(candidate)
    if not root_text or not candidate_text:
        return False
    return candidate_text == root_text or candidate_text.startswith(root_text + os.sep)


def _expand_path(path_text: str) -> Path:
    cleaned = str(path_text or "").strip().strip("\"'“”‘’")
    if not cleaned or "\x00" in cleaned or "\n" in cleaned or "\r" in cleaned or "{{" in cleaned:
        raise DesignatedWorkspaceError("invalid_path")
    if len(cleaned) > 32767:
        raise DesignatedWorkspaceError("invalid_path")
    return Path(os.path.expandvars(os.path.expanduser(cleaned)))


def _is_drive_root(path: Path) -> bool:
    anchor = path.anchor
    if not anchor:
        return path.parent == path
    try:
        return _normalize_text(path) == _normalize_text(Path(anchor))
    except OSError:
        return False


def _system_directories() -> list[Path]:
    found: list[Path] = []
    seen: set[str] = set()
    for key in ("WINDIR", "SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        value = os.environ.get(key, "").strip()
        if not value:
            continue
        candidate = Path(value)
        key_text = _normalize_text(candidate)
        if key_text in seen:
            continue
        seen.add(key_text)
        found.append(candidate)
    return found


@lru_cache(maxsize=8)
def _check_project_location(folder: Path, data_roots: tuple[Path, ...]) -> None:
    # Called with canonical paths. Existence and junction targets are checked on every lookup.
    if _is_drive_root(folder):
        raise DesignatedWorkspaceError("drive_root_not_allowed")
    reason = sensitive_path_reason(folder)
    if reason:
        raise DesignatedWorkspaceError(reason)
    if any(contains_path(system_root, folder) for system_root in _system_directories()):
        raise DesignatedWorkspaceError("protected_location")
    if any(contains_path(folder, p) or contains_path(p, folder) for p in (_APP_ROOT, *data_roots)):
        raise DesignatedWorkspaceError("protected_location")


def _validate_folder(path_text: str) -> Path:
    if not str(path_text or "").strip():
        raise DesignatedWorkspaceError("empty_path")
    from desktop_tools import normalize_local_path_text

    try:
        supplied = _expand_path(normalize_local_path_text(path_text))
    except DesignatedWorkspaceError:
        raise
    except (OSError, ValueError) as exc:
        raise DesignatedWorkspaceError("invalid_path") from exc
    if not supplied.is_absolute():
        raise DesignatedWorkspaceError("not_absolute")
    if reason := sensitive_path_reason(supplied):
        raise DesignatedWorkspaceError(reason)
    try:
        if not supplied.exists():
            raise DesignatedWorkspaceError("not_found")
        if not supplied.is_dir():
            raise DesignatedWorkspaceError("not_directory")
        resolved = supplied.resolve(strict=True)
    except DesignatedWorkspaceError:
        raise
    except OSError as exc:
        raise DesignatedWorkspaceError(exc.__class__.__name__) from exc
    _check_project_location(resolved, protected_data_roots())
    return resolved


def _settings() -> dict:
    path = store_path()
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError) as exc:
        LOGGER.warning("designated_workspace_store_unreadable error=%s", exc.__class__.__name__)
        return {}
    return payload if isinstance(payload, dict) else {}


def _read_store() -> str:
    return str(_settings().get("path") or "").strip()


def _stored_extras() -> list[str]:
    paths = _settings().get("additional_paths", [])
    return [p for p in paths if isinstance(p, str) and p] if isinstance(paths, list) else []


def _write_store(folder: str, extras=None) -> None:
    target = store_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    payload = {"path": folder, "additional_paths": [p for p in (_stored_extras() if extras is None else extras)
                                                    if Path(p) != Path(folder)]}
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.replace(temporary, target)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def designated_workspace_status() -> dict[str, Any]:
    from computer_permissions import turn_folders
    temporary = turn_folders()
    stored = _read_store() or next(iter(temporary), "")
    extras = [p for p in dict.fromkeys([*_stored_extras(), *temporary]) if p != stored]
    if not stored:
        return {
            "path": "",
            "additional_paths": extras,
            "available": False,
            "error": None,
            "message": "",
            "trash_directory": "",
            "permissions": [],
        }
    try:
        folder = _validate_folder(stored)
        if folder != Path(stored):
            raise DesignatedWorkspaceError("designated_workspace_changed")
    except DesignatedWorkspaceError as exc:
        code = str(exc) or "designated_workspace_missing"
        if code == "not_found":
            code = "designated_workspace_missing"
        return {
            "path": stored,
            "additional_paths": extras,
            "available": False,
            "error": code,
            "message": _message(code),
            "trash_directory": "",
            "permissions": [],
        }
    return {
        "path": str(folder),
        "additional_paths": extras,
        "available": True,
        "error": None,
        "message": "",
        "trash_directory": str(folder / TRASH_DIRECTORY_NAME),
        "permissions": ["read", "write", "create_directory", "move", "rename", "delete_to_trash"],
    }


def designated_root() -> Path | None:
    status = designated_workspace_status()
    if not status.get("available") or not status.get("path"):
        return None
    return Path(str(status["path"]))


def change_extra_folder(path_text: str, *, remove=False) -> dict:
    primary = _read_store()
    if not primary and not remove:
        return set_designated_workspace(path_text)
    try:
        extras = _stored_extras()
        if remove:
            extras = [p for p in extras if Path(p) != Path(path_text)]
        else:
            folder = str(_validate_folder(path_text))
            if folder != primary and folder not in extras:
                extras.append(folder)
        _write_store(primary, extras)
        return {"ok": True, **designated_workspace_status()}
    except (DesignatedWorkspaceError, OSError, ValueError) as exc:
        return {"ok": False, "message": _message(str(exc))}


def set_designated_workspace(path_text: str) -> dict[str, Any]:
    try:
        folder = _validate_folder(path_text)
    except DesignatedWorkspaceError as exc:
        code = str(exc) or "invalid_path"
        LOGGER.info("designated_workspace_rejected error=%s", code)
        return {"ok": False, "error": code, "message": _message(code), "path": "", "available": False}
    try:
        _write_store(str(folder))
    except OSError as exc:
        LOGGER.warning("designated_workspace_save_failed error=%s", exc.__class__.__name__)
        return {
            "ok": False,
            "error": exc.__class__.__name__,
            "message": "指定工作区没有保存成功。",
            "path": "",
            "available": False,
        }
    status = designated_workspace_status()
    LOGGER.info("designated_workspace_set path=%s", status.get("path"))
    return {"ok": True, **status, "message": f"已指定工作区：{status.get('path')}"}


def clear_designated_workspace() -> dict[str, Any]:
    try:
        store_path().unlink(missing_ok=True)
    except OSError as exc:
        LOGGER.warning("designated_workspace_clear_failed error=%s", exc.__class__.__name__)
        return {"ok": False, "error": exc.__class__.__name__, "message": "没有取消成功。", "path": "", "available": False}
    status = designated_workspace_status()
    return {"ok": True, **status, "message": "已取消指定工作区。这个文件夹恢复为只读。"}


def _limits() -> tuple[int, int, int]:
    defaults = 500_000, 32, 120
    try:
        config = json.loads((_APP_ROOT / "config" / "workspace.json").read_text(encoding="utf-8"))
        if not isinstance(config, dict):
            return defaults
        return (
            max(1, int(config.get("max_file_chars", defaults[0]))),
            max(1, int(config.get("max_files_per_operation", defaults[1]))),
            max(1, int(config.get("max_list_entries", defaults[2]))),
        )
    except (OSError, ValueError, TypeError):
        return defaults


def _argument_paths(args: dict[str, Any]) -> list[str]:
    texts: list[str] = []
    for key in ("path", "destination"):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            texts.append(value.strip())
    files = args.get("files")
    if isinstance(files, list):
        for item in files:
            if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"].strip():
                texts.append(str(item["path"]).strip())
    return texts


def absolute_path_inside_designated(path_text: str) -> bool:
    try:
        supplied = _expand_path(path_text)
        return supplied.is_absolute() and contains_path(_open_workspace([path_text]).root, supplied)
    except (DesignatedWorkspaceError, OSError, ValueError):
        return False


def _extracted_paths(text: str) -> list[str]:
    from desktop_tools import extract_local_paths

    return extract_local_paths(text)


def request_targets_designated(text: str) -> bool:
    source = text or ""
    if "指定工作区" in source and designated_root() is not None:
        return True
    return any(absolute_path_inside_designated(path) for path in _extracted_paths(source))


def mutation_tool_names(text: str, history: list[str] | None = None) -> set[str]:
    del history
    if designated_root() is None:
        return set()
    denied = ops.current(text).denied
    names = DESIGNATED_TOOL_NAMES | {"file_read", "directory_list"}
    return {name for name in names if not ops.blocks(name, denied)}


def designated_tool_names(text: str) -> set[str]:
    return mutation_tool_names(text) & DESIGNATED_TOOL_NAMES


def blocks_code_workspace_delivery(text: str) -> bool:
    """When a designated folder is active, let the model use native workspace tools."""

    del text
    return designated_root() is not None


def workspace_file_delivery_requested(text: str) -> bool:
    """The user asked for a file to be finished or saved in a workspace."""

    source = text or ""
    return bool(_WORKSPACE_FILE_DELIVERY.search(source) or _PLACEMENT_PATTERN.search(source))


def mentions_designated_workspace(text: str) -> bool:
    """Determine whether to use file tools for this request or return a code preview."""

    if designated_root() is None:
        return False
    source = text or ""
    if "指定工作区" in source or any(absolute_path_inside_designated(path) for path in _extracted_paths(source)):
        return True
    return bool(re.search(r"(?<!代码)工作区", source))


def requires_designated_file_delivery(text: str) -> bool:
    """The user asked for a file in the designated folder.

    This keeps the sentence off Glossa's code-workspace delivery. The file is
    written only when the model calls a designated workspace tool.
    """

    return mentions_designated_workspace(text) and workspace_file_delivery_requested(text)


class DesignatedWorkspace:
    def __init__(self, root: Path):
        self.root = root.resolve(strict=False)
        self.max_file_chars, self.max_files, self.max_list_entries = _limits()

    @property
    def trash_root(self) -> Path:
        return self.root / TRASH_DIRECTORY_NAME

    def resolve(self, path_text: str, *, allow_root: bool = False) -> Path:
        if not str(path_text or "").strip():
            if allow_root:
                return self.root
            raise DesignatedWorkspaceError("empty_path")
        supplied = _expand_path(path_text)
        candidate = supplied if supplied.is_absolute() else self.root / supplied
        self._reject_sensitive(candidate)
        try:
            resolved = candidate.resolve(strict=False)
        except OSError as exc:
            raise DesignatedWorkspaceError("invalid_path") from exc
        if not contains_path(self.root, resolved):
            raise DesignatedWorkspaceError("path_outside_workspace")
        self._reject_sensitive(resolved)
        return resolved

    @staticmethod
    def _reject_sensitive(path: Path) -> None:
        if reason := sensitive_path_reason(path):
            raise DesignatedWorkspaceError("protected_app_data" if reason == "protected_app_data" else "sensitive_path")

    def _same(self, left: Path, right: Path) -> bool:
        return _normalize_text(left) == _normalize_text(right)

    def ensure_not_protected(self, path: Path) -> None:
        if self._same(path, self.root) or self._same(path, self.trash_root):
            raise DesignatedWorkspaceError("protected_workspace_directory")

    def is_in_trash(self, path: Path) -> bool:
        return contains_path(self.trash_root, path)

    @staticmethod
    def _ensure_directory(directory: Path, *, check_only=False) -> None:
        if "mkdir" in ops.current().denied:
            if not directory.is_dir():
                raise DesignatedWorkspaceError("operation_restricted")
        elif not check_only:
            directory.mkdir(parents=True, exist_ok=True)

    def move_to_trash(self, path: Path) -> Path:
        trash = self.resolve(str(self.trash_root))
        self._ensure_directory(trash)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        candidate = trash / f"{stamp}_{path.name}"
        if candidate.exists():
            candidate = candidate.with_name(f"{candidate.stem}_{uuid.uuid4().hex[:6]}{candidate.suffix}")
        return Path(shutil.move(str(path), str(candidate)))

    def list_path(self, args: dict[str, Any]) -> dict[str, Any]:
        path = self.resolve(str(args.get("path") or ""), allow_root=True)
        if not path.exists():
            raise DesignatedWorkspaceError("not_found")
        if not path.is_dir():
            raise DesignatedWorkspaceError("not_directory")
        page = directory_page(path, self.max_list_entries, file_pattern=str(args.get("file_pattern") or ""))
        entries = []
        preview_lines = []
        for item in page.entries:
            protected = sensitive_path_reason(path / item.name) is not None
            stamp = item.modified_time() if not protected else ""
            entries.append({
                "name": item.name, "directory": item.directory, "protected": protected,
                "size": None if item.directory or protected else item.size,
                "modified_time": stamp, "modified_ns": None if protected else item.modified_ns,
            })
            kind = "DIR" if item.directory else "FILE"
            if protected:
                kind += " 受保护"
            elif not item.directory:
                kind += f" {item.size}B" if item.size is not None else ""
            preview_lines.append(f"[{kind}] {item.name}" + (f" · 修改于 {stamp}" if stamp else ""))
        preview = "\n".join(preview_lines) or "（空目录）"
        newest = page.latest()
        if newest:
            preview = latest_note(path, newest) + "\n" + preview
        elif not page.complete:
            preview = "本层未扫描完整，无法确定最新文件。\n" + preview
        truncated = not page.complete or page.matched > len(entries)
        if truncated:
            preview += '\n（目录列表不完整。）'
        return _ok("workspace_list", f"指定工作区目录：{path}\n{preview}", path, entries=entries, truncated=truncated, pass_to_model=False)

    def read_path(self, args: dict[str, Any]) -> dict[str, Any]:
        path = self.resolve(str(args.get("path") or ""))
        if not path.exists():
            raise DesignatedWorkspaceError("not_found")
        if (args.get("latest_file") is True or path.is_dir()) and ops.blocks("workspace_list"):
            raise DesignatedWorkspaceError("operation_restricted")
        if args.get("latest_file") is True:
            if not path.is_dir():
                raise DesignatedWorkspaceError("not_directory")
            return read_latest_file(
                path, "workspace_read",
                lambda child: self.read_path({**args, "path": str(child), "latest_file": False}),
                file_pattern=str(args.get("file_pattern") or ""),
            )
        if path.is_dir():
            return self.list_path({**args, "path": str(path)})
        byte_limit = self.max_file_chars * 4
        with path.open("rb") as stream:
            raw = stream.read(byte_limit + 1)
        byte_truncated = len(raw) > byte_limit
        if byte_truncated:
            raw = raw[:byte_limit]
        from desktop_tools import decode_text_bytes

        decoded = decode_text_bytes(raw)
        if decoded is None:
            raise DesignatedWorkspaceError("binary_or_unsupported_encoding")
        content, encoding = decoded
        char_truncated = len(content) > self.max_file_chars
        content = content[: self.max_file_chars]
        return _ok(
            "workspace_read",
            f"已读取指定工作区文件：{path}",
            path,
            encoding=encoding,
            truncated=byte_truncated or char_truncated,
            context=content,
            pass_to_model=bool(args.get("analyze", True)),
        )

    def write_files(self, args: dict[str, Any]) -> dict[str, Any]:
        denied = ops.current().denied
        overwrite = bool(args.get("overwrite", True)) and "overwrite" not in denied
        raw_files = args.get("files")
        files = raw_files if isinstance(raw_files, list) and raw_files else [{"path": args.get("path"), "content": args.get("content")}]
        if len(files) > self.max_files:
            raise DesignatedWorkspaceError("too_many_files")
        validated: list[tuple[Path, str]] = []
        for item in files:
            if not isinstance(item, dict):
                raise DesignatedWorkspaceError("invalid_file_entry")
            target = self.resolve(str(item.get("path") or ""))
            self.ensure_not_protected(target)
            content = item.get("content")
            if not isinstance(content, str):
                raise DesignatedWorkspaceError("content_must_be_text")
            if len(content) > self.max_file_chars:
                raise DesignatedWorkspaceError("file_too_large")
            self._ensure_directory(target.parent, check_only=True)
            if not target.exists() and "create" in denied:
                raise DesignatedWorkspaceError("operation_restricted")
            if target.exists() and target.is_dir():
                raise DesignatedWorkspaceError("target_is_directory")
            if target.exists() and not overwrite:
                raise DesignatedWorkspaceError("target_exists")
            if any(parent.exists() and not parent.is_dir() for parent in target.parents):
                raise DesignatedWorkspaceError("not_directory_parent")
            if any(target.is_relative_to(other) or other.is_relative_to(target) for other, _ in validated):
                raise DesignatedWorkspaceError("conflicting_paths")
            validated.append((target, content))
        written: dict[str, str] = {}
        for target, content in validated:
            try:
                self._ensure_directory(target.parent)
                _atomic_write_text(target, content, overwrite=overwrite)
            except (OSError, UnicodeError) as exc:
                pending = [str(path) for path, _ in validated[len(written):]]
                reason = type(exc).__name__
                detail = "已写入：" + ("、".join(written) or "无")
                return {
                    "ok": False, "tool": "workspace_write", "workspace_area": "designated",
                    "error": "partial_write" if written else reason, "paths": list(written),
                    "written_contents": written,
                    "failed_path": str(target), "pending_paths": pending,
                    "reply": f"{detail}。未写入：{'、'.join(pending)}。失败原因：{reason}。",
                }
            written[str(target)] = content
        latest_content = (
            validated[0][1]
            if len(validated) == 1
            else "\n\n".join(f"--- {target} ---\n{content}" for target, content in validated)
        )
        return _ok(
            "workspace_write",
            f"已写入 {len(written)} 个指定工作区文件：\n" + "\n".join(written),
            validated[0][0],
            paths=list(written), written_contents=written,
            context=latest_content,
            pass_to_model=False,
        )

    def save_generated(self, value: dict[str, Any]) -> dict[str, Any]:
        content = value["content"]
        if len(content) > self.max_file_chars:
            raise DesignatedWorkspaceError("file_too_large")
        title = _safe_filename(value.get("title"), "代码草稿")
        relative = value.get("relative_path")
        if not relative:
            extension = LANGUAGE_EXTENSIONS.get(str(value.get("language") or "").lower(), ".txt")
            relative = title if Path(title).suffix else title + extension
        relative = Path(relative)
        if value.get("target") == "project" and value.get("project_name") and not relative.is_absolute():
            project = _safe_filename(value["project_name"], "项目")
            if relative.parts and relative.parts[0] != project:
                relative = Path(project) / relative

        original = self.resolve(str(relative))
        self.ensure_not_protected(original)
        self._ensure_directory(original.parent)
        encoded = content.encode("utf-8")
        for index in range(1, 10000):
            candidate = original if index == 1 else original.with_name(f"{original.stem}_{index}{original.suffix}")
            path = self.resolve(str(candidate))
            if not path.exists():
                try:
                    _atomic_write_text(path, content, overwrite=False)
                    break
                except FileExistsError:
                    pass  # Another request published this version first.
            if (not ops.blocks("workspace_read") and path.is_file()
                    and path.stat().st_size == len(encoded) and path.read_bytes() == encoded):
                break
        else:
            raise DesignatedWorkspaceError("too_many_name_collisions")
        return _ok("workspace_auto_save", f"代码已保存到：{path}", path,
                   paths=[str(path)], pass_to_model=False)

    def make_directory(self, args: dict[str, Any]) -> dict[str, Any]:
        path = self.resolve(str(args.get("path") or ""))
        self.ensure_not_protected(path)
        path.mkdir(parents=True, exist_ok=True)
        return _ok("workspace_mkdir", f"已创建目录：{path}", path, pass_to_model=False)

    def move_path(self, args: dict[str, Any]) -> dict[str, Any]:
        source = self.resolve(str(args.get("path") or ""))
        destination = self.resolve(str(args.get("destination") or ""))
        self.ensure_not_protected(source)
        if not source.exists():
            raise DesignatedWorkspaceError("not_found")
        if self._same(source, destination):
            return _ok("workspace_move", f"文件已在目标位置：{source}", source,
                       source=str(source), destination=str(destination), unchanged=True, pass_to_model=False)
        self.ensure_not_protected(destination)
        if source.is_relative_to(destination) or destination.is_relative_to(source):
            raise DesignatedWorkspaceError("conflicting_paths")
        self._ensure_directory(destination.parent, check_only=True)
        displaced = None
        if destination.exists():
            if {"overwrite", "delete", "write"} & ops.current().denied:
                raise DesignatedWorkspaceError("operation_restricted")
            if not bool(args.get("overwrite", False)):
                raise DesignatedWorkspaceError("destination_exists")
            displaced = self.move_to_trash(destination)
        try:
            self._ensure_directory(destination.parent)
            # Windows rename fails if the destination appeared after validation.
            moved = source.rename(destination) if os.name == "nt" else Path(shutil.move(str(source), str(destination)))
        except OSError:
            if displaced and not destination.exists():
                displaced.rename(destination)
            raise
        return _ok(
            "workspace_move",
            f"已移动：{source}\n到：{moved}",
            moved,
            source=str(source),
            destination=str(moved),
            pass_to_model=False,
        )

    def delete_path(self, args: dict[str, Any]) -> dict[str, Any]:
        path = self.resolve(str(args.get("path") or ""))
        self.ensure_not_protected(path)
        if not path.exists():
            raise DesignatedWorkspaceError("not_found")
        if path.is_dir() and not bool(args.get("recursive", False)):
            raise DesignatedWorkspaceError("recursive_required")
        if self.is_in_trash(path):
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
            return _ok("workspace_delete", f"已从 Glossa回收站彻底删除：{path}", path, pass_to_model=False)
        trashed = self.move_to_trash(path)
        return _ok(
            "workspace_delete",
            f"已移入 Glossa回收站：{path}\n回收站位置:{trashed}\n如需彻底删除，请再对回收站里的这一项执行删除。",
            path,
            trashed_path=str(trashed),
            pass_to_model=False,
        )


def _open_workspace(paths=()) -> DesignatedWorkspace:
    status = designated_workspace_status()
    selected = _REQUEST_ROOT.get()
    if selected is not None and selected != _read_store():
        raise DesignatedWorkspaceError("designated_workspace_changed")
    from computer_permissions import turn_folders
    initial = _REQUEST_EXTRAS.get()
    extras = [p for p in status["additional_paths"] if initial is None or p in initial or p in turn_folders()]
    roots = [Path(status["path"])] if status["available"] else []
    for stored in extras:
        try:
            folder = _validate_folder(stored)
            if folder == Path(stored):
                roots.append(folder)
        except DesignatedWorkspaceError:
            continue
    if not roots:
        raise DesignatedWorkspaceError(status["error"] or "designated_workspace_not_set")
    matched = set()
    for raw in paths:
        path = _expand_path(raw)
        if path.is_absolute():
            choices = [r for r in roots if contains_path(r, path)]
            if not choices:
                raise DesignatedWorkspaceError("path_outside_workspace")
            matched.add(max(choices, key=lambda r: len(r.parts)))
        elif status["available"]:
            matched.add(Path(status["path"]))
        else:
            raise DesignatedWorkspaceError("designated_workspace_missing")
    if len(matched) > 1:
        raise DesignatedWorkspaceError("one_folder_per_operation")
    if not matched and not status["available"]:
        raise DesignatedWorkspaceError("designated_workspace_missing")
    return DesignatedWorkspace(next(iter(matched), roots[0]))


def paths_confined_to_designated(args: dict[str, Any] | None) -> bool:
    values = args if isinstance(args, dict) else {}
    texts = _argument_paths(values)
    if not texts:
        return False
    try:
        workspace = _open_workspace(texts)
        for raw in texts:
            workspace.resolve(raw, allow_root=True)
    except (DesignatedWorkspaceError, OSError, ValueError):
        return False
    return True


def execute_designated_tool(tool_name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    if ops.blocks(tool_name):
        return ops.refusal(tool_name)
    values = args if isinstance(args, dict) else {}
    try:
        paths = _argument_paths(values)
        if tool_name == "workspace_test":
            if values.get("workdir"):
                paths = [values["workdir"]]
            elif isinstance(values.get("files"), list):
                paths = [p for p in values["files"] if isinstance(p, str)]
        workspace = _open_workspace(paths)
        if tool_name in {"workspace_move", "workspace_delete"} and workspace.root != Path(_read_store()):
            raise DesignatedWorkspaceError("folder_edit_only")
        if tool_name == "workspace_auto_save":
            return workspace.save_generated(values)
        if tool_name == "workspace_list":
            return workspace.list_path(values)
        if tool_name == "workspace_read":
            return workspace.read_path(values)
        if tool_name == "workspace_write":
            return workspace.write_files(values)
        if tool_name == "workspace_test":
            from project_check import run_check
            try:
                return run_check(workspace, values)
            except ValueError as exc:
                return {"ok": False, "tool": tool_name, "error": "test_input_invalid",
                        "reply": f"测试输入无效：{exc}", "pass_to_model": True}
            except (OSError, ImportError) as exc:
                return {"ok": False, "tool": tool_name, "error": "test_unavailable",
                        "reply": f"未取得运行结果：{exc}", "pass_to_model": True}
        if tool_name == "workspace_mkdir":
            return workspace.make_directory(values)
        if tool_name == "workspace_move":
            return workspace.move_path(values)
        if tool_name == "workspace_delete":
            return workspace.delete_path(values)
    except DesignatedWorkspaceError as exc:
        code = str(exc) or "designated_workspace_not_set"
        reply = _message(code)
        if code not in _MESSAGES:
            reply = f"指定工作区操作失败：{code}"
        return {"ok": False, "reply": reply, "emotion": "annoyed", "tool": tool_name, "error": code, "workspace_area": "designated"}
    except (OSError, ValueError, TypeError) as exc:
        return {
            "ok": False,
            "reply": f"指定工作区操作失败：{exc.__class__.__name__}",
            "emotion": "annoyed",
            "tool": tool_name,
            "error": exc.__class__.__name__,
            "workspace_area": "designated",
        }
    return {"ok": False, "reply": "不认识的指定工作区操作。", "emotion": "annoyed", "tool": tool_name, "error": "unknown_tool", "workspace_area": "designated"}


def _ok(tool: str, reply: str, path: Path, **extra: Any) -> dict[str, Any]:
    return {
        "ok": True,
        "reply": reply,
        "emotion": "happy",
        "tool": tool,
        "path": str(path),
        "workspace_area": "designated",
        **extra,
    }


def _safe_filename(value: object, fallback: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(value or ""))
    return re.sub(r"\s+", " ", cleaned)[:80].strip(" .") or fallback


def _atomic_write_text(path: Path, content: str, *, overwrite: bool = True) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.glossa-tmp")
    try:
        temporary.write_text(content, encoding="utf-8", newline="")
        if overwrite:
            os.replace(temporary, path)
        elif os.name == "nt":
            os.rename(temporary, path)  # Windows refuses an existing destination.
        else:
            os.link(temporary, path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
