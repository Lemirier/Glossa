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
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from app_logging import get_logger
from data_paths import resolve_data_dir, resolve_private_dir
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
    "empty_path": "请输入文件夹路径。",
    "invalid_path": "这个路径无效。",
    "not_absolute": "请输入完整的文件夹路径，例如 D:\\Learn\\DL\\train。",
    "not_found": "找不到这个文件夹。",
    "not_directory": "这不是文件夹。",
    "drive_root_not_allowed": "不能把整个磁盘指定为工作区。",
    "protected_location": "不能指定系统目录，也不能指定 Glossa 自己的程序或数据目录。",
    "sensitive_directory": "不能指定存放凭据或私钥的目录。",
    "environment_file": "不能指定凭据或环境配置。",
    "credential_file": "不能指定凭据文件。",
    "local_secret_config": "不能指定密钥配置。",
    "private_key_or_keystore": "不能指定私钥或密钥库。",
    "designated_workspace_not_set": "还没有指定工作区。请在右键面板里输入一个文件夹。",
    "designated_workspace_missing": "指定的文件夹已经不在了，请重新选择。",
    "path_outside_workspace": "这个路径不在指定工作区里。",
    "sensitive_path": "凭据、私钥和密钥配置不能读取或修改。",
    "protected_workspace_directory": "不能删除或移动工作区根目录和 Glossa回收站本身。",
}


class DesignatedWorkspaceError(RuntimeError):
    pass


def _message(code: str) -> str:
    return _MESSAGES.get(code, f"指定工作区操作失败：{code}")


def designated_error_message(code: str) -> str:
    return _message(str(code or "invalid_path"))


def store_path() -> Path:
    return resolve_data_dir() / STORE_NAME


def _signature(path: Path) -> tuple[int | None, int | None]:
    try:
        stat = path.stat()
    except OSError:
        return None, None
    return stat.st_mtime_ns, stat.st_size


_LOCK = threading.RLock()
_CACHE: tuple[tuple[int | None, int | None], dict[str, Any]] | None = None


def _invalidate() -> None:
    global _CACHE
    with _LOCK:
        _CACHE = None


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


def _overlaps_app_state(folder: Path) -> bool:
    protected = [_APP_ROOT, resolve_data_dir(), resolve_private_dir()]
    return any(contains_path(folder, item) or contains_path(item, folder) for item in protected)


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
    if _is_drive_root(resolved):
        raise DesignatedWorkspaceError("drive_root_not_allowed")
    reason = sensitive_path_reason(resolved)
    if reason:
        raise DesignatedWorkspaceError(reason)
    if any(contains_path(system_root, resolved) for system_root in _system_directories()):
        raise DesignatedWorkspaceError("protected_location")
    if _overlaps_app_state(resolved):
        raise DesignatedWorkspaceError("protected_location")
    return resolved


def _read_store() -> str:
    path = store_path()
    if not path.is_file():
        return ""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError) as exc:
        LOGGER.warning("designated_workspace_store_unreadable error=%s", exc.__class__.__name__)
        return ""
    if not isinstance(payload, dict):
        return ""
    return str(payload.get("path") or "").strip()


def _write_store(folder: str) -> None:
    directory = resolve_data_dir()
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / STORE_NAME
    temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(json.dumps({"path": folder}, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.replace(temporary, target)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _status_from_store() -> dict[str, Any]:
    stored = _read_store()
    if not stored:
        return {
            "path": "",
            "available": False,
            "error": None,
            "message": "",
            "trash_directory": "",
            "permissions": [],
        }
    try:
        folder = _validate_folder(stored)
    except DesignatedWorkspaceError as exc:
        code = str(exc) or "designated_workspace_missing"
        if code == "not_found":
            code = "designated_workspace_missing"
        return {
            "path": stored,
            "available": False,
            "error": code,
            "message": _message(code),
            "trash_directory": "",
            "permissions": [],
        }
    return {
        "path": str(folder),
        "available": True,
        "error": None,
        "message": "",
        "trash_directory": str(folder / TRASH_DIRECTORY_NAME),
        "permissions": ["read", "write", "create_directory", "move", "rename", "delete_to_trash"],
    }


def designated_workspace_status() -> dict[str, Any]:
    global _CACHE
    path = store_path()
    signature = _signature(path)
    with _LOCK:
        if _CACHE is not None and _CACHE[0] == signature:
            return dict(_CACHE[1])
        status = _status_from_store()
        _CACHE = (signature, status)
        return dict(status)


def designated_root() -> Path | None:
    status = designated_workspace_status()
    if not status.get("available") or not status.get("path"):
        return None
    return Path(str(status["path"]))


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
    _invalidate()
    status = designated_workspace_status()
    LOGGER.info("designated_workspace_set path=%s", status.get("path"))
    return {"ok": True, **status, "message": f"已指定工作区：{status.get('path')}"}


def clear_designated_workspace() -> dict[str, Any]:
    try:
        store_path().unlink(missing_ok=True)
    except OSError as exc:
        LOGGER.warning("designated_workspace_clear_failed error=%s", exc.__class__.__name__)
        return {"ok": False, "error": exc.__class__.__name__, "message": "没有取消成功。", "path": "", "available": False}
    _invalidate()
    status = designated_workspace_status()
    return {"ok": True, **status, "message": "已取消指定工作区。这个文件夹恢复为只读。"}


def _limits() -> tuple[int, int, int]:
    try:
        from workspace_tools import load_workspace_config

        config = load_workspace_config()
        return config.max_file_chars, config.max_files_per_operation, config.max_list_entries
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return 500_000, 32, 120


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
    root = designated_root()
    if root is None:
        return False
    try:
        supplied = _expand_path(path_text)
    except DesignatedWorkspaceError:
        return False
    if not supplied.is_absolute():
        return False
    try:
        return contains_path(root, supplied.resolve(strict=False))
    except OSError:
        return False


def _extracted_paths(text: str) -> list[str]:
    from desktop_tools import extract_local_paths

    return extract_local_paths(text)


def request_targets_designated(text: str) -> bool:
    source = text or ""
    if "指定工作区" in source and designated_root() is not None:
        return True
    return any(absolute_path_inside_designated(path) for path in _extracted_paths(source))


def _drop_negated_mutations(source: str, names: set[str]) -> set[str]:
    if re.search(
        r"(?:不要|别|禁止|不许|不需要|不用).{0,32}(?:写入|写到|写进|修改|覆盖|保存到|改掉|改一下|改成|新建文件|创建文件)",
        source,
    ):
        names.discard("workspace_write")
    if re.search(r"(?:不要|别|禁止|不许|不需要|不用).{0,16}(?:删除|删掉|移除)", source):
        names.discard("workspace_delete")
    if re.search(r"(?:不要|别|禁止|不许|不需要|不用).{0,16}(?:移动|重命名|剪切)", source):
        names.discard("workspace_move")
    return names


def mutation_tool_names(text: str, history: list[str] | None = None) -> set[str]:
    """All designated workspace tools stay available when a designated folder is active.

    The model autonomously decides when to read, write, move, mkdir, or delete
    inside the designated workspace; only explicit user negations remove a tool.
    """

    del history
    if designated_root() is None:
        return set()
    source = text or ""
    names = set(DESIGNATED_TOOL_NAMES) | {"file_read", "directory_list"}
    return _drop_negated_mutations(source, names)


def designated_tool_names(text: str) -> set[str]:
    """Tools offered on every turn after a folder is designated.

    The model decides whether to call them. Negation still removes a verb.
    """

    if designated_root() is None:
        return set()
    return _drop_negated_mutations(text or "", set(DESIGNATED_TOOL_NAMES))


def blocks_code_workspace_delivery(text: str) -> bool:
    """When a designated folder is active, let the model use native workspace tools."""

    del text
    return designated_root() is not None


def workspace_file_delivery_requested(text: str) -> bool:
    """The user asked for a file to be finished or saved in a workspace."""

    source = text or ""
    return bool(_WORKSPACE_FILE_DELIVERY.search(source) or _PLACEMENT_PATTERN.search(source))


def mentions_designated_workspace(text: str) -> bool:
    """Whether this sentence is about the user-chosen folder, not Glossa's code workspace."""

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
        if sensitive_path_reason(path):
            raise DesignatedWorkspaceError("sensitive_path")

    def _same(self, left: Path, right: Path) -> bool:
        return _normalize_text(left) == _normalize_text(right)

    def ensure_not_protected(self, path: Path) -> None:
        if self._same(path, self.root) or self._same(path, self.trash_root):
            raise DesignatedWorkspaceError("protected_workspace_directory")

    def is_in_trash(self, path: Path) -> bool:
        return contains_path(self.trash_root, path)

    def move_to_trash(self, path: Path) -> Path:
        self.trash_root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        candidate = self.trash_root / f"{stamp}_{path.name}"
        if candidate.exists():
            candidate = candidate.with_name(f"{candidate.stem}_{uuid.uuid4().hex[:6]}{candidate.suffix}")
        return Path(shutil.move(str(path), str(candidate)))

    def list_path(self, args: dict[str, Any]) -> dict[str, Any]:
        path = self.resolve(str(args.get("path") or ""), allow_root=True)
        if not path.exists():
            raise DesignatedWorkspaceError("not_found")
        if not path.is_dir():
            raise DesignatedWorkspaceError("not_directory")
        entries = []
        with os.scandir(path) as rows:
            for row in rows:
                child = Path(row.path)
                protected = sensitive_path_reason(child) is not None
                try:
                    is_dir = row.is_dir(follow_symlinks=False)
                    size = None if is_dir or protected else row.stat(follow_symlinks=False).st_size
                except OSError:
                    is_dir = False
                    size = None
                entries.append({"name": row.name, "directory": is_dir, "size": size, "protected": protected})
        entries.sort(key=lambda item: (not item["directory"], item["name"].casefold()))
        truncated = len(entries) > self.max_list_entries
        entries = entries[: self.max_list_entries]
        preview_lines = []
        for item in entries:
            if item["protected"]:
                kind = "DIR 受保护" if item["directory"] else "FILE 受保护"
            else:
                kind = "DIR" if item["directory"] else "FILE"
            preview_lines.append(f"[{kind}] {item['name']}")
        preview = "\n".join(preview_lines) or "（空目录）"
        return _ok("workspace_list", f"指定工作区目录：{path}\n{preview}", path, entries=entries, truncated=truncated, pass_to_model=False)

    def read_path(self, args: dict[str, Any]) -> dict[str, Any]:
        path = self.resolve(str(args.get("path") or ""))
        if not path.exists():
            raise DesignatedWorkspaceError("not_found")
        if path.is_dir():
            return self.list_path({"path": str(path)})
        raw = path.read_bytes()
        byte_limit = self.max_file_chars * 4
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
        overwrite = bool(args.get("overwrite", True))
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
            if target.exists() and target.is_dir():
                raise DesignatedWorkspaceError("target_is_directory")
            if target.exists() and not overwrite:
                raise DesignatedWorkspaceError("target_exists")
            validated.append((target, content))
        written = []
        for target, content in validated:
            target.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write_text(target, content)
            written.append(str(target))
        latest_content = (
            validated[0][1]
            if len(validated) == 1
            else "\n\n".join(f"--- {target} ---\n{content}" for target, content in validated)
        )
        return _ok(
            "workspace_write",
            f"已写入 {len(written)} 个指定工作区文件：\n" + "\n".join(written),
            Path(written[0]),
            paths=written,
            context=latest_content,
            pass_to_model=False,
        )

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
        if destination.exists():
            if not bool(args.get("overwrite", False)):
                raise DesignatedWorkspaceError("destination_exists")
            self.ensure_not_protected(destination)
            self.move_to_trash(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        moved = Path(shutil.move(str(source), str(destination)))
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


def _open_workspace() -> DesignatedWorkspace:
    root = designated_root()
    if root is None:
        status = designated_workspace_status()
        code = str(status.get("error") or "designated_workspace_not_set")
        raise DesignatedWorkspaceError(code)
    return DesignatedWorkspace(root)


def paths_confined_to_designated(args: dict[str, Any] | None) -> bool:
    values = args if isinstance(args, dict) else {}
    texts = _argument_paths(values)
    if not texts:
        return False
    root = designated_root()
    if root is None:
        return False
    area = str(values.get("area") or "").strip().lower()
    try:
        for raw in texts:
            supplied = _expand_path(raw)
            if supplied.is_absolute():
                candidate = supplied.resolve(strict=False)
            elif area in {"", "designated"}:
                candidate = (root / supplied).resolve(strict=False)
            else:
                return False
            if not contains_path(root, candidate) or sensitive_path_reason(candidate):
                return False
    except (DesignatedWorkspaceError, OSError, ValueError):
        return False
    return True


def execute_designated_tool(tool_name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    values = args if isinstance(args, dict) else {}
    try:
        workspace = _open_workspace()
        if tool_name == "workspace_list":
            return workspace.list_path(values)
        if tool_name == "workspace_read":
            return workspace.read_path(values)
        if tool_name == "workspace_write":
            return workspace.write_files(values)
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


def _atomic_write_text(path: Path, content: str) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.glossa-tmp")
    try:
        temporary.write_text(content, encoding="utf-8", newline="")
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
