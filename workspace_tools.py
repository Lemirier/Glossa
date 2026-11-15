from __future__ import annotations

import json
import os
import re
import shutil
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from app_logging import get_logger


BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config" / "workspace.json"
LOGGER = get_logger(__name__)

TRASH_DIRECTORY_NAME = "回收站"

WORKSPACE_TOOL_NAMES = {
    "workspace_list",
    "workspace_read",
    "workspace_write",
    "workspace_mkdir",
    "workspace_move",
    "workspace_delete",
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
EXTENSION_LANGUAGES = {extension: language for language, extension in LANGUAGE_EXTENSIONS.items()}


class WorkspaceError(RuntimeError):
    pass


@dataclass(frozen=True)
class WorkspaceConfig:
    enabled: bool
    root: Path
    code_directory: str
    project_directory: str
    max_file_chars: int
    max_files_per_operation: int
    max_list_entries: int


def load_workspace_config(path: Path = CONFIG_PATH) -> WorkspaceConfig:
    payload = json.loads(path.read_text(encoding="utf-8"))
    root = Path(str(payload["root"])).expanduser()
    if not root.is_absolute():
        root = (BASE_DIR / root).resolve()
    return WorkspaceConfig(
        enabled=bool(payload.get("enabled", True)),
        root=root.resolve(strict=False),
        code_directory=str(payload.get("code_directory") or "Glossa的代码"),
        project_directory=str(payload.get("project_directory") or "Glossa的项目"),
        max_file_chars=max(1, int(payload.get("max_file_chars", 500000))),
        max_files_per_operation=max(1, int(payload.get("max_files_per_operation", 32))),
        max_list_entries=max(1, int(payload.get("max_list_entries", 120))),
    )


class GlossaWorkspaceManager:
    def __init__(self, config_path: Path = CONFIG_PATH):
        self.config_path = config_path
        self.config = load_workspace_config(config_path)

    @property
    def root(self) -> Path:
        return self.config.root

    @property
    def code_root(self) -> Path:
        return self.root / self.config.code_directory

    @property
    def project_root(self) -> Path:
        return self.root / self.config.project_directory

    @property
    def trash_root(self) -> Path:
        return self.root / TRASH_DIRECTORY_NAME

    def move_to_trash(self, path: Path) -> Path:
        """Relocate a file/directory into the workspace trash instead of destroying it.

        Model-selected tools can misfire (small models occasionally pick the wrong
        tool), so nothing inside the workspace is ever unlinked/rmtree'd directly —
        recovery is always possible by moving items back out of the trash folder.
        """
        self.trash_root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        candidate = self.trash_root / f"{stamp}_{path.name}"
        if candidate.exists():
            candidate = self.unique_path(candidate)
        return Path(shutil.move(str(path), str(candidate)))

    def is_in_trash(self, path: Path) -> bool:
        try:
            path.resolve(strict=False).relative_to(self.trash_root.resolve(strict=False))
        except ValueError:
            return False
        return True

    def ensure_directories(self) -> None:
        if not self.config.enabled:
            return
        self.root.mkdir(parents=True, exist_ok=True)
        self.code_root.mkdir(parents=True, exist_ok=True)
        self.project_root.mkdir(parents=True, exist_ok=True)

    def status(self) -> dict[str, Any]:
        available, error = self.availability()
        return {
            "enabled": self.config.enabled,
            "available": available,
            "error": error,
            "root": str(self.root),
            "code_directory": str(self.code_root),
            "project_directory": str(self.project_root),
            "trash_directory": str(self.trash_root),
            "permissions": ["read", "write", "create_directory", "move", "rename", "delete_to_trash"],
            "delete_behavior": "workspace deletions move items to the trash directory; only deleting inside the trash is permanent",
            "execute_generated_files": False,
        }

    def availability(self) -> tuple[bool, str | None]:
        """Inspect availability without creating or modifying any directory."""
        if not self.config.enabled:
            return False, "workspace_disabled"
        try:
            if self.root.exists():
                if not self.root.is_dir():
                    return False, "workspace_root_not_directory"
                return True, None
            anchor = Path(self.root.anchor) if self.root.anchor else self.root.parent
            if not anchor.exists():
                return False, "workspace_root_unavailable"
        except OSError as exc:
            return False, exc.__class__.__name__
        # A missing workspace directory is still usable when its drive/anchor exists;
        # it will be created only when an actual workspace operation is requested.
        return True, None

    def area_root(self, area: str) -> Path:
        normalized = str(area or "code").strip().lower()
        if normalized == "code":
            return self.code_root
        if normalized == "project":
            return self.project_root
        if normalized == "root":
            return self.root
        raise WorkspaceError("unknown_area")

    def resolve_path(self, area: str, path_text: str, *, allow_area_root: bool = False) -> Path:
        if not self.config.enabled:
            raise WorkspaceError("workspace_disabled")
        if "\x00" in str(path_text):
            raise WorkspaceError("invalid_path")

        base = self.area_root(area).resolve(strict=False)
        cleaned = str(path_text or "").strip().strip('"\'“”‘’')
        if not cleaned:
            if allow_area_root:
                return base
            raise WorkspaceError("empty_path")

        supplied = Path(os.path.expandvars(os.path.expanduser(cleaned)))
        candidate = supplied if supplied.is_absolute() else base / supplied
        resolved = candidate.resolve(strict=False)
        try:
            resolved.relative_to(self.root.resolve(strict=False))
        except ValueError as exc:
            raise WorkspaceError("path_outside_workspace") from exc
        return resolved

    def execute(self, tool_name: str, args: dict[str, Any] | None = None) -> dict[str, Any] | None:
        if tool_name not in WORKSPACE_TOOL_NAMES:
            return None
        values = args if isinstance(args, dict) else {}
        try:
            self.ensure_directories()
            if tool_name == "workspace_list":
                return self.list_path(values)
            if tool_name == "workspace_read":
                return self.read_path(values)
            if tool_name == "workspace_write":
                return self.write_files(values)
            if tool_name == "workspace_mkdir":
                return self.make_directory(values)
            if tool_name == "workspace_move":
                return self.move_path(values)
            if tool_name == "workspace_delete":
                return self.delete_path(values)
        except (OSError, WorkspaceError, ValueError, TypeError) as exc:
            return self.error_result(tool_name, exc)
        return None

    def list_path(self, args: dict[str, Any]) -> dict[str, Any]:
        area = str(args.get("area") or "root")
        path = self.resolve_path(area, str(args.get("path") or ""), allow_area_root=True)
        if not path.exists():
            raise WorkspaceError("not_found")
        if not path.is_dir():
            raise WorkspaceError("not_directory")

        entries = []
        with os.scandir(path) as rows:
            for row in rows:
                try:
                    is_dir = row.is_dir(follow_symlinks=False)
                    size = None if is_dir else row.stat(follow_symlinks=False).st_size
                except OSError:
                    is_dir = False
                    size = None
                entries.append({"name": row.name, "directory": is_dir, "size": size})
        entries.sort(key=lambda item: (not item["directory"], item["name"].lower()))
        truncated = len(entries) > self.config.max_list_entries
        entries = entries[: self.config.max_list_entries]
        preview = "\n".join(
            f"[DIR] {item['name']}" if item["directory"] else f"[FILE] {item['name']}"
            for item in entries
        ) or "（空目录）"
        return self.ok_result(
            tool="workspace_list",
            reply=f"工作区目录：{path}\n{preview}",
            path=path,
            workspace_area=area,
            entries=entries,
            truncated=truncated,
            pass_to_model=False,
        )

    def read_path(self, args: dict[str, Any]) -> dict[str, Any]:
        area = str(args.get("area") or "root")
        path = self.resolve_path(area, str(args.get("path") or ""))
        if not path.exists():
            raise WorkspaceError("not_found")
        if path.is_dir():
            return self.list_path({"area": area, "path": str(path)})
        raw = path.read_bytes()
        if len(raw) > self.config.max_file_chars * 4:
            raw = raw[: self.config.max_file_chars * 4]
            byte_truncated = True
        else:
            byte_truncated = False
        try:
            content = raw.decode("utf-8-sig")
            encoding = "utf-8"
        except UnicodeDecodeError:
            try:
                content = raw.decode("gb18030")
                encoding = "gb18030"
            except UnicodeDecodeError as exc:
                raise WorkspaceError("binary_or_unsupported_encoding") from exc
        char_truncated = len(content) > self.config.max_file_chars
        content = content[: self.config.max_file_chars]
        return self.ok_result(
            tool="workspace_read",
            reply=f"已读取工作区文件：{path}",
            path=path,
            workspace_area=area,
            encoding=encoding,
            truncated=byte_truncated or char_truncated,
            context=content,
            pass_to_model=bool(args.get("analyze", True)),
        )

    def write_files(self, args: dict[str, Any]) -> dict[str, Any]:
        area = str(args.get("area") or "code")
        overwrite = bool(args.get("overwrite", True))
        raw_files = args.get("files")
        if isinstance(raw_files, list) and raw_files:
            files = raw_files
        else:
            files = [{"path": args.get("path"), "content": args.get("content")}]
        if len(files) > self.config.max_files_per_operation:
            raise WorkspaceError("too_many_files")

        validated: list[tuple[Path, str]] = []
        for item in files:
            if not isinstance(item, dict):
                raise WorkspaceError("invalid_file_entry")
            target = self.resolve_path(area, str(item.get("path") or ""))
            content = item.get("content")
            if not isinstance(content, str):
                raise WorkspaceError("content_must_be_text")
            if len(content) > self.config.max_file_chars:
                raise WorkspaceError("file_too_large")
            if target.exists() and target.is_dir():
                raise WorkspaceError("target_is_directory")
            if target.exists() and not overwrite:
                raise WorkspaceError("target_exists")
            validated.append((target, content))

        written = []
        for target, content in validated:
            target.parent.mkdir(parents=True, exist_ok=True)
            self.atomic_write_text(target, content)
            written.append(str(target))
        extra: dict[str, Any] = {}
        if area.strip().lower() == "code" and len(validated) == 1:
            target, content = validated[0]
            extra["workspace"] = {
                "kind": "code",
                "title": target.name,
                "language": EXTENSION_LANGUAGES.get(target.suffix.lower(), "text"),
                "content": content,
                "target": "code",
                "relative_path": str(target.relative_to(self.code_root)),
            }
        return self.ok_result(
            tool="workspace_write",
            reply=f"已写入 {len(written)} 个工作区文件：\n" + "\n".join(written),
            path=Path(written[0]),
            paths=written,
            workspace_area=area,
            pass_to_model=False,
            **extra,
        )

    def make_directory(self, args: dict[str, Any]) -> dict[str, Any]:
        area = str(args.get("area") or "project")
        path = self.resolve_path(area, str(args.get("path") or ""))
        path.mkdir(parents=True, exist_ok=True)
        return self.ok_result(
            tool="workspace_mkdir",
            reply=f"已创建工作区目录：{path}",
            path=path,
            workspace_area=area,
            pass_to_model=False,
        )

    def move_path(self, args: dict[str, Any]) -> dict[str, Any]:
        area = str(args.get("area") or "root")
        source = self.resolve_path(area, str(args.get("path") or ""))
        destination = self.resolve_path(area, str(args.get("destination") or ""))
        self.ensure_not_protected(source)
        if not source.exists():
            raise WorkspaceError("not_found")
        if destination.exists():
            if not bool(args.get("overwrite", False)):
                raise WorkspaceError("destination_exists")
            self.ensure_not_protected(destination)
            # Overwritten items are recoverable from the trash, never destroyed.
            self.move_to_trash(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        moved = Path(shutil.move(str(source), str(destination)))
        return self.ok_result(
            tool="workspace_move",
            reply=f"已移动：{source}\n到：{moved}",
            path=moved,
            source=str(source),
            destination=str(moved),
            workspace_area=area,
            pass_to_model=False,
        )

    def delete_path(self, args: dict[str, Any]) -> dict[str, Any]:
        area = str(args.get("area") or "root")
        path = self.resolve_path(area, str(args.get("path") or ""))
        self.ensure_not_protected(path)
        if not path.exists():
            raise WorkspaceError("not_found")
        if path.is_dir() and not bool(args.get("recursive", False)):
            raise WorkspaceError("recursive_required")

        if self.is_in_trash(path):
            # Deleting an item that is already inside the trash is the only
            # permanent removal path, and it can only ever touch trash contents.
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
            return self.ok_result(
                tool="workspace_delete",
                reply=f"已从回收站彻底删除：{path}",
                path=path,
                workspace_area=area,
                pass_to_model=False,
            )

        trashed = self.move_to_trash(path)
        return self.ok_result(
            tool="workspace_delete",
            reply=f"已移入工作区回收站：{path}\n回收站位置:{trashed}\n如需彻底删除，请再对回收站里的这一项执行删除。",
            path=path,
            trashed_path=str(trashed),
            workspace_area=area,
            pass_to_model=False,
        )

    def persist_model_workspace(self, workspace: dict[str, Any] | None) -> dict[str, Any] | None:
        value = workspace if isinstance(workspace, dict) else {}
        if value.get("kind") != "code":
            return None
        content = value.get("content")
        if not isinstance(content, str) or not content.strip():
            return None

        self.ensure_directories()

        target = str(value.get("target") or "code").strip().lower()
        area = "project" if target == "project" else "code"
        relative_path = self.strip_area_directory(area, str(value.get("relative_path") or "").strip())
        title = str(value.get("title") or "代码草稿")
        language = str(value.get("language") or "text").lower()
        if not relative_path:
            relative_path = self.generated_filename(title, language)
        if area == "project":
            project_name = self.safe_name(str(value.get("project_name") or title), "Glossa项目")
            relative_path = str(Path(project_name) / relative_path)

        path = self.resolve_path(area, relative_path)
        if path.exists():
            try:
                if path.read_text(encoding="utf-8") == content:
                    return self.ok_result(
                        tool="workspace_auto_save",
                        reply=f"代码已保存在：{path}",
                        path=path,
                        paths=[str(path)],
                        workspace_area=area,
                        pass_to_model=False,
                    )
            except (OSError, UnicodeDecodeError):
                pass
            path = self.unique_path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.atomic_write_text(path, content)
        return self.ok_result(
            tool="workspace_auto_save",
            reply=f"代码已保存到：{path}",
            path=path,
            paths=[str(path)],
            workspace_area=area,
            pass_to_model=False,
        )

    def ensure_not_protected(self, path: Path) -> None:
        resolved = path.resolve(strict=False)
        protected = {
            self.root.resolve(strict=False),
            self.code_root.resolve(strict=False),
            self.project_root.resolve(strict=False),
            self.trash_root.resolve(strict=False),
        }
        if resolved in protected:
            raise WorkspaceError("protected_workspace_directory")

    @staticmethod
    def atomic_write_text(path: Path, content: str) -> None:
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.glossa-tmp")
        try:
            temporary.write_text(content, encoding="utf-8", newline="")
            os.replace(temporary, path)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    def strip_area_directory(self, area: str, relative_path: str) -> str:
        """Drop a leading "Glossa的代码/" the model copied from the saved path.

        The path is already relative to that directory, so keeping the prefix
        nested every such file one level deeper (Glossa的代码/Glossa的代码/x.md).
        """

        if not relative_path or Path(relative_path).is_absolute() or re.match(r"^[A-Za-z]:", relative_path):
            return relative_path
        directory = self.config.project_directory if area == "project" else self.config.code_directory
        parts = [part for part in re.split(r"[\\/]+", relative_path) if part and part != "."]
        if not parts or parts[0].strip() != directory:
            return relative_path
        while parts and parts[0].strip() == directory:
            parts = parts[1:]
        return "/".join(parts)

    @classmethod
    def generated_filename(cls, title: str, language: str) -> str:
        name = cls.safe_name(title, "代码草稿")
        if Path(name).suffix:
            return name
        return name + LANGUAGE_EXTENSIONS.get(language, ".txt")

    @staticmethod
    def safe_name(value: str, fallback: str) -> str:
        cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")
        cleaned = re.sub(r"\s+", " ", cleaned)[:80].strip(" .")
        return cleaned or fallback

    @staticmethod
    def unique_path(path: Path) -> Path:
        for index in range(2, 10000):
            candidate = path.with_name(f"{path.stem}_{index}{path.suffix}")
            if not candidate.exists():
                return candidate
        raise WorkspaceError("too_many_name_collisions")

    @staticmethod
    def ok_result(tool: str, reply: str, path: Path, **extra: Any) -> dict[str, Any]:
        return {
            "ok": True,
            "reply": reply,
            "emotion": "happy",
            "tool": tool,
            "path": str(path),
            **extra,
        }

    @staticmethod
    def error_result(tool: str, exc: Exception) -> dict[str, Any]:
        code = str(exc) if isinstance(exc, WorkspaceError) else exc.__class__.__name__
        return {
            "ok": False,
            "reply": f"工作区操作失败：{code}",
            "emotion": "annoyed",
            "tool": tool,
            "error": code,
        }


_MANAGER_LOCK = threading.RLock()
_MANAGER_CACHE: dict[Path, tuple[tuple[int | None, int | None], GlossaWorkspaceManager]] = {}


def _config_signature(path: Path) -> tuple[int | None, int | None]:
    try:
        stat = path.stat()
    except OSError:
        return None, None
    return stat.st_mtime_ns, stat.st_size


def get_workspace_manager(config_path: Path | None = None) -> GlossaWorkspaceManager:
    """Return a cached manager without touching the configured workspace root."""
    path = Path(config_path or CONFIG_PATH).resolve(strict=False)
    signature = _config_signature(path)
    with _MANAGER_LOCK:
        cached = _MANAGER_CACHE.get(path)
        if cached is not None and cached[0] == signature:
            return cached[1]
        manager = GlossaWorkspaceManager(path)
        _MANAGER_CACHE[path] = (signature, manager)
        return manager


def _workspace_error_code(exc: Exception) -> str:
    if isinstance(exc, WorkspaceError):
        return str(exc) or "workspace_unavailable"
    if isinstance(exc, FileNotFoundError):
        return "workspace_config_missing"
    if isinstance(exc, (json.JSONDecodeError, KeyError, TypeError, ValueError)):
        return "workspace_config_invalid"
    return exc.__class__.__name__


def _workspace_unavailable(tool: str, exc: Exception) -> dict[str, Any]:
    code = _workspace_error_code(exc)
    LOGGER.warning("workspace_unavailable tool=%s error=%s", tool, code)
    return {
        "ok": False,
        "reply": f"工作区当前不可用：{code}",
        "emotion": "annoyed",
        "tool": tool,
        "error": code,
    }


def _argument_path_texts(args: dict[str, Any]) -> list[str]:
    texts: list[str] = []
    for key in ("path", "destination"):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            texts.append(value.strip())
    files = args.get("files")
    if isinstance(files, list):
        for item in files:
            if isinstance(item, dict) and isinstance(item.get("path"), str) and str(item.get("path")).strip():
                texts.append(str(item["path"]).strip())
    return texts


def _uses_designated_workspace(args: dict[str, Any] | None) -> bool:
    """Route designated workspace calls (including omitted area when designated is active).

    Explicit Glossa areas (code/project/root) with relative paths stay in the
    configured Glossa workspace unless the relative file already exists inside
    the designated folder.
    """

    values = args if isinstance(args, dict) else {}
    area = str(values.get("area") or "").strip().lower()
    if area == "designated":
        return True
    from designated_workspace import absolute_path_inside_designated, contains_path, designated_root

    root = designated_root()
    if root is None:
        return False
    try:
        glossa_root = get_workspace_manager().root
    except (OSError, WorkspaceError, ValueError, TypeError, json.JSONDecodeError, KeyError):
        glossa_root = None
    path_texts = _argument_path_texts(values)
    for raw in path_texts:
        if not absolute_path_inside_designated(raw):
            continue
        supplied = Path(os.path.expandvars(os.path.expanduser(raw)))
        try:
            if glossa_root is not None and supplied.is_absolute() and contains_path(glossa_root, supplied):
                continue
        except OSError:
            pass
        return True
    if area == "":
        for raw in path_texts:
            supplied = Path(os.path.expandvars(os.path.expanduser(raw)))
            if supplied.is_absolute():
                return False
        return True
    return False


def execute_workspace_tool(
    tool_name: str,
    args: dict[str, Any] | None = None,
    *,
    config_path: Path | None = None,
) -> dict[str, Any] | None:
    if tool_name not in WORKSPACE_TOOL_NAMES:
        return None
    from temporary_session import privacy_active
    if privacy_active() and tool_name not in {"workspace_list", "workspace_read"}:
        return {"ok": False, "tool": tool_name, "error": "temporary_session_not_saved", "reply": "临时会话不写入、移动或删除文件；退出后本次内容会清除。"}
    values = args if isinstance(args, dict) else {}
    if _uses_designated_workspace(values):
        from designated_workspace import execute_designated_tool

        routed = dict(values)
        routed["area"] = "designated"
        return execute_designated_tool(tool_name, routed)
    try:
        return get_workspace_manager(config_path).execute(tool_name, values)
    except Exception as exc:
        return _workspace_unavailable(tool_name, exc)


def persist_model_workspace(
    workspace: dict[str, Any] | None,
    *,
    config_path: Path | None = None,
) -> dict[str, Any] | None:
    value = workspace if isinstance(workspace, dict) else {}
    if value.get("kind") != "code" or not str(value.get("content") or "").strip():
        return None
    from temporary_session import privacy_active
    if privacy_active():
        return {"ok": True, "saved": False, "error": "temporary_session_not_saved", "reply": "本次代码仅在临时会话中显示，不保存文件。"}
    try:
        return get_workspace_manager(config_path).persist_model_workspace(value)
    except Exception as exc:
        return _workspace_unavailable("workspace_auto_save", exc)


def workspace_status(*, config_path: Path | None = None) -> dict[str, Any]:
    try:
        return get_workspace_manager(config_path).status()
    except Exception as exc:
        code = _workspace_error_code(exc)
        LOGGER.warning("workspace_status_unavailable error=%s", code)
        return {
            "enabled": False,
            "available": False,
            "error": code,
            "root": "",
            "code_directory": "",
            "project_directory": "",
            "trash_directory": "",
            "permissions": [],
            "delete_behavior": "unavailable",
            "execute_generated_files": False,
        }
