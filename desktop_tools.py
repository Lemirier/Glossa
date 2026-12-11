from __future__ import annotations

import fnmatch
import os
import re
import string
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

import operation_policy as ops
from data_paths import protected_data_roots
from directory_files import directory_page, latest_note, read_latest_file
from app_logging import get_logger
from privacy import SENSITIVE_DIRECTORY_NAMES, redact_sensitive_text, resolved_read_path, sensitive_path_reason
from web_tools import web_fetch, web_search
from workspace_tools import WORKSPACE_TOOL_NAMES, execute_workspace_tool, workspace_status
from computer_permissions import WINDOW_TOOLS, computer_tool


BASE_DIR = Path(__file__).resolve().parent
LOGGER = get_logger(__name__)
DESKTOP_DIR = Path.home() / "Desktop"
CAPTURE_DIR = DESKTOP_DIR / "Glossa Captures" if DESKTOP_DIR.exists() else BASE_DIR / "captures"
SCREENSHOT_DIR = CAPTURE_DIR / "screenshots"
RECORDING_DIR = CAPTURE_DIR / "recordings"

MAX_RECORD_SECONDS = 10
DEFAULT_RECORD_SECONDS = 5
RECORD_FPS = 4
MAX_SEARCH_RESULTS = 12
MAX_SEARCH_SECONDS = 20.0
MAX_DIRECTORY_CHILD_ENTRIES = 40
MAX_LISTING_LINES = 160
MAX_DIRECTORY_SCAN = 5000
MAX_FILE_READ_BYTES = 512 * 1024
MAX_FILE_CONTEXT_CHARS = 24000
MAX_EXPLICIT_PATH_READS = 3
# A missing path is located only long enough to be useful in conversation.
# The full-disk file search keeps its own longer budget.
LOCATE_PARENT_SECONDS = 8.0
LOCATE_USER_SECONDS = 4.0
_PATH_TRAILING_JUNK = ").,，。！？!?；;：:、」】》）>\"'”’"
_QUOTED_LOCAL_PATH = re.compile(
    r'["“「](?P<quoted>(?:[A-Za-z]:[\\/]|\\\\|~[\\/]|%[A-Za-z0-9_()]+%[\\/]|file:///)[^"”」\r\n]+)["”」]'
    r"|'(?P<single>(?:[A-Za-z]:[\\/]|\\\\|~[\\/]|%[A-Za-z0-9_()]+%[\\/]|file:///)[^'\r\n]+)'"
)
_BARE_LOCAL_PATH = re.compile(
    r"(?<![A-Za-z0-9_])(?:"
    r"[A-Za-z]:[\\/][^\s\"'“”‘’「」<>|，,。！？!?；;：:、]+"
    r"|\\\\[^\s\"'“”‘’「」<>|，,。！？!?；;：:、]+"
    r"|~[\\/][^\s\"'“”‘’「」<>|，,。！？!?；;：:、]+"
    r"|%[A-Za-z0-9_()]+%[\\/][^\s\"'“”‘’「」<>|，,。！？!?；;：:、]+"
    r"|file:///[^\s\"'“”‘’「」<>|，,。！？!?；;：:、]+"
    r")"
)

# Whole-drive searches must not spend their time walking operating-system trees,
# package caches, or development dependency directories.  Root-only names are
# kept separate so a normal user folder such as ``Documents\Windows`` remains
# searchable.
SEARCH_EXCLUDED_ROOT_DIRECTORY_NAMES = frozenset(
    {
        "$recycle.bin",
        "boot",
        "config.msi",
        "documents and settings",
        "msocache",
        "perflogs",
        "program files",
        "program files (x86)",
        "programdata",
        "recovery",
        "system volume information",
        "windows",
    }
)
SEARCH_EXCLUDED_DIRECTORY_NAMES = frozenset(
    {
        ".cache",
        ".git",
        ".hg",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".svn",
        ".tox",
        ".venv",
        "__pycache__",
        "appdata",
        "cache",
        "caches",
        "node_modules",
        "temp",
        "tmp",
        "venv",
    }
)

MODEL_TOOL_NAMES = {
    "request_permission", *WINDOW_TOOLS,
    "none",
    "screenshot",
    "record_screen",
    "file_search",
    "file_read",
    "directory_list",
    "web_search",
    "web_fetch",
    *WORKSPACE_TOOL_NAMES,
}


def exact_web_search_query(message: str) -> str | None:
    text = message.strip()
    command = re.fullmatch(r"/web_search\s+(.+)", text, flags=re.I | re.S)
    if command:
        return command.group(1)
    return None


def handle_desktop_tool(message: str) -> dict | None:
    """Execute only explicit slash commands.

    Natural-language intent is deliberately left to the configured model.
    """
    text = message.strip()

    command = text.split(maxsplit=1)[0].lower() if text else ""
    name = {
        "/capabilities": "capabilities", "/screenshot": "screenshot", "/record": "record_screen", "/workspace": "workspace_list",
        "/read": "file_read", "/cat": "file_read", "/open": "file_read", "/ls": "directory_list",
        "/dir": "directory_list", "/find": "file_search", "/search": "file_search",
        "/web_search": "web_search", "/web_fetch": "web_fetch",
    }.get(command)
    if name and ops.blocks(name):
        return ops.refusal(name)

    if re.fullmatch(r"/capabilities", text, flags=re.I):
        workspace = workspace_status()
        if workspace.get("enabled") and workspace.get("available"):
            workspace_text = (
                f"当前指定工作区是 {workspace['root']}。所有项目和代码文件都保存在这里，"
                "可以在其中读取、写入、建目录、移动、重命名和删除。其余路径只读。"
            )
        else:
            workspace_text = "请右键 Glossa 选择「指定工作区」后再保存项目文件。"
            if workspace.get("error"):
                workspace_text = f"指定工作区当前不可用（{workspace['error']}）。" + workspace_text
        return ok_result(
            "我能截图、录屏、搜索文件、联网检索，在工程副本中运行 Python 和 JavaScript 测试。"
            "需要额外文件夹或点击、输入应用窗口时，我可以向你申请本轮权限。" + workspace_text,
            "idle",
            "capabilities",
        )

    if re.fullmatch(r"/workspace", text, flags=re.I):
        return execute_workspace_tool("workspace_list", {"path": ""})

    if re.fullmatch(r"/screenshot", text, flags=re.I):
        return capture_screenshot()

    record_match = re.fullmatch(r"/record(?:\s+(\d+(?:\.\d+)?))?", text, flags=re.I)
    if record_match:
        return record_screen(parse_duration(record_match.group(1) or ""))

    if query := exact_web_search_query(text):
        return web_search(query)

    web_fetch_match = re.fullmatch(r"/web_fetch\s+(\S+)", text, flags=re.I)
    if web_fetch_match:
        return web_fetch(web_fetch_match.group(1))

    path_match = re.fullmatch(r"/(read|cat|open|ls|dir)\s+(.+)", text, flags=re.I)
    if path_match:
        path = resolve_read_path(path_match.group(2))
        force_directory = path_match.group(1).lower() in {"ls", "dir"}
        return inspect_path_read_only(path, force_directory, False)

    search_match = re.fullmatch(r"/(?:find|search)\s+(.+)", text, flags=re.I)
    if search_match:
        return find_files(cleanup_query(search_match.group(1)), "")

    return None


def execute_model_tool(tool_name: str, tool_args: dict | None = None) -> dict | None:
    """Execute one model-selected tool through explicit capability allowlists."""
    if tool_name not in MODEL_TOOL_NAMES or tool_name == "none":
        return None

    if ops.blocks(tool_name):
        return ops.refusal(tool_name)
    args = tool_args if isinstance(tool_args, dict) else {}
    if tool_name == "request_permission" or tool_name in WINDOW_TOOLS:
        return computer_tool(tool_name, args)
    if tool_name in WORKSPACE_TOOL_NAMES:
        return execute_workspace_tool(tool_name, args)
    if tool_name == "screenshot":
        return capture_screenshot()
    if tool_name == "record_screen":
        return record_screen(clamp_record_seconds(args.get("seconds")))
    if tool_name == "file_search":
        return find_files(cleanup_query(str(args.get("query") or "")), str(args.get("scope") or ""))
    if tool_name == "web_search":
        return web_search(str(args.get("query") or ""), args.get("max_results"))
    if tool_name == "web_fetch":
        return web_fetch(str(args.get("url") or ""))
    if tool_name in {"file_read", "directory_list"}:
        raw_path = str(args.get("path") or "").strip()
        if not raw_path:
            return error_result("没有给出可读取的路径。", tool_name, "empty_path")
        return inspect_path_read_only(
            resolve_read_path(raw_path),
            tool_name == "directory_list",
            bool_arg(args.get("analyze"), default=True),
            file_pattern=str(args.get("file_pattern") or ""),
            latest_file=tool_name == "file_read" and bool_arg(args.get("latest_file"), default=False),
        )

    return None


def glossa_workspace_status() -> dict:
    return workspace_status()


def ok_result(reply: str, emotion: str, tool: str, **extra) -> dict:
    return {"ok": True, "reply": reply, "emotion": emotion, "tool": tool, **extra}


def error_result(reply: str, tool: str, error: str, **extra) -> dict:
    return {
        "ok": False,
        "reply": reply,
        "emotion": "annoyed",
        "tool": tool,
        "error": error,
        **extra,
    }


def bool_arg(value, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def resolve_read_path(path_text: str) -> Path:
    cleaned = normalize_local_path_text(path_text)
    expanded = os.path.expandvars(os.path.expanduser(cleaned))
    path = Path(expanded)
    return path if path.is_absolute() else BASE_DIR / path


def normalize_local_path_text(path_text: str) -> str:
    text = str(path_text or "").strip()
    if len(text) >= 2 and (text[0], text[-1]) in {('"', '"'), ("'", "'"), ("“", "”"), ("‘", "’")}:
        text = text[1:-1]
    if text.lower().startswith("file:///"):
        text = unquote(text[8:]).strip()
    return text


def extract_local_paths(text: str) -> list[str]:
    """Concrete local paths written in a message, in appearance order."""

    source = text or ""
    found: list[str] = []
    seen: set[str] = set()
    occupied = [False] * len(source)
    for match in _QUOTED_LOCAL_PATH.finditer(source):
        _add_extracted_path(match.group("quoted") or match.group("single") or "", found, seen)
        for index in range(match.start(), match.end()):
            occupied[index] = True
    for match in _BARE_LOCAL_PATH.finditer(source):
        if any(occupied[index] for index in range(match.start(), match.end())):
            continue
        _add_extracted_path(match.group(0).rstrip(_PATH_TRAILING_JUNK), found, seen)
    return found


def _add_extracted_path(raw: str, found: list[str], seen: set[str]) -> None:
    cleaned = normalize_local_path_text(raw)
    if not _looks_like_local_path(cleaned):
        return
    key = os.path.normcase(cleaned)
    if key in seen:
        return
    seen.add(key)
    found.append(cleaned)


def _looks_like_local_path(text: str) -> bool:
    if re.fullmatch(r"[A-Za-z]:[\\/]?", text):
        return False
    if re.fullmatch(r"\\\\[^\\/]+\\?", text):
        return False
    return bool(
        re.match(
            r"(?:[A-Za-z]:[\\/]|\\\\|~[\\/]|%[A-Za-z0-9_()]+%[\\/])\S",
            text,
        )
    )


def timestamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def import_pillow():
    try:
        from PIL import Image, ImageGrab
    except ImportError as exc:
        raise RuntimeError("缺少 Pillow。运行：.\\.venv\\Scripts\\python.exe -m pip install pillow") from exc
    return Image, ImageGrab


def capture_screenshot() -> dict:
    from temporary_session import privacy_active
    if privacy_active():
        return error_result("临时会话不保存截图文件；可以使用识图读取屏幕。", "screenshot", "temporary_session_not_saved")
    try:
        _, image_grab = import_pillow()
        if "mkdir" in ops.current().denied:
            if not SCREENSHOT_DIR.is_dir():
                return ops.refusal("screenshot")
        else:
            SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
        path = SCREENSHOT_DIR / f"glossa_screenshot_{timestamp()}.png"
        image = image_grab.grab(all_screens=True)
        image.save(path)
    except Exception as exc:
        return error_result(f"截图失败：{exc}", "screenshot", exc.__class__.__name__)

    return ok_result(f"截图好了：{path}", "happy", "screenshot", path=str(path))


def parse_duration(text: str) -> int:
    match = re.search(r"(\d+(?:\.\d+)?)\s*(?:秒|s|sec|seconds)?", text)
    if not match:
        return DEFAULT_RECORD_SECONDS

    return clamp_record_seconds(match.group(1))


def clamp_record_seconds(value) -> int:
    try:
        seconds = int(float(value))
    except (TypeError, ValueError):
        return DEFAULT_RECORD_SECONDS
    return max(1, min(seconds, MAX_RECORD_SECONDS))


def shrink_frame(image, max_width: int = 1280):
    if image.width <= max_width:
        return image

    ratio = max_width / image.width
    size = (max_width, max(1, int(image.height * ratio)))
    return image.resize(size)


def record_screen(seconds: int) -> dict:
    from temporary_session import privacy_active
    if privacy_active():
        return error_result("临时会话不保存录屏文件。", "record_screen", "temporary_session_not_saved")
    try:
        _, image_grab = import_pillow()
        if "mkdir" in ops.current().denied:
            if not RECORDING_DIR.is_dir():
                return ops.refusal("record_screen")
        else:
            RECORDING_DIR.mkdir(parents=True, exist_ok=True)
        path = RECORDING_DIR / f"glossa_recording_{timestamp()}_{seconds}s.gif"

        frames = []
        interval = 1 / RECORD_FPS
        frame_count = max(1, int(seconds * RECORD_FPS))
        started = time.perf_counter()

        for index in range(frame_count):
            frame = image_grab.grab(all_screens=True)
            frames.append(shrink_frame(frame))

            next_time = started + ((index + 1) * interval)
            sleep_for = next_time - time.perf_counter()
            if sleep_for > 0:
                time.sleep(sleep_for)

        frames[0].save(
            path,
            save_all=True,
            append_images=frames[1:],
            duration=int(1000 / RECORD_FPS),
            loop=0,
            optimize=True,
        )
    except Exception as exc:
        return error_result(f"录屏失败：{exc}", "record_screen", exc.__class__.__name__)

    return ok_result(f"录好了 {seconds} 秒：{path}", "happy", "record_screen", path=str(path), seconds=seconds)


def read_given_local_paths(paths: list[str]) -> dict:
    """Read the paths the user gave. A missing path is opened only on one exact name hit."""

    selected = [str(path).strip() for path in paths if str(path).strip()][:MAX_EXPLICIT_PATH_READS]
    if not selected:
        return error_result("没有给出可读取的路径。", "file_read", "empty_path")
    results = [locate_and_read(path) for path in selected]
    if len(results) == 1:
        return results[0]

    readable = [item for item in results if item.get("ok")]
    sections = []
    for item in results:
        label = item.get("path") or "未知路径"
        body = item.get("context") or item.get("reply") or "（没有可读取的内容）"
        sections.append(f"路径：{label}\n{body}")
    note = ""
    if len(paths) > len(selected):
        note = f"\n还有 {len(paths) - len(selected)} 个路径这次没有读取。"
    reply = "\n\n".join(str(item.get("reply") or "") for item in results) + note
    if not readable:
        first = results[0]
        return error_result(
            reply,
            str(first.get("tool") or "file_read"),
            str(first.get("error") or "not_found"),
            path=first.get("path"),
            matches=[item.get("path") for item in results if item.get("path")],
        )
    return ok_result(
        reply,
        "thinking",
        "file_read",
        path=readable[0].get("path"),
        matches=[item.get("path") for item in results if item.get("path")],
        pass_to_model=any(item.get("pass_to_model") for item in results),
        context="\n\n".join(sections) + note,
        truncated=len(paths) > len(selected) or any(item.get("truncated") for item in results),
        sensitive_content_omitted=any(item.get("sensitive_content_omitted") for item in results),
    )


def locate_and_read(raw_path: str) -> dict:
    """Open one user-given path, or the single same-named file when that path is missing."""

    path = resolve_read_path(raw_path)
    result = inspect_path_read_only(path, False, True)
    if result.get("error") != "not_found":
        return result
    name = path.name
    if not _searchable_filename(name):
        return result
    roots, timeout = _locate_roots(path)
    candidates, incomplete = _locate_exact_name(name, roots, timeout)
    if not candidates and not incomplete:
        return result
    if len(candidates) != 1 or incomplete:
        lines = "\n".join(f"{index + 1}. {item}" for index, item in enumerate(candidates[:3]))
        more = f"\n还有 {len(candidates) - 3} 个同名文件。" if len(candidates) > 3 else ""
        listing = "\n".join(str(item) for item in candidates)
        notice = "搜索不完整，无法核实唯一匹配。\n" if incomplete else ""
        return ok_result(
            f"{notice}路径不存在：{path}\n找到 {len(candidates)} 个同名文件，没有擅自打开：\n{lines}{more}",
            "thinking",
            "file_search",
            query=name,
            matches=[str(item) for item in candidates],
            path=str(path),
            pass_to_model=True,
            context=f"{notice}原路径不存在：{path}\n同名文件：\n{listing}",
            truncated=incomplete,
        )
    located = candidates[0]
    opened = inspect_path_read_only(located, False, True)
    if not opened.get("ok"):
        # A discovered credential path is not a result. Report the original miss.
        return result
    opened["located_from"] = str(path)
    opened["reply"] = (
        f"给出的路径不存在：{path}\n改为只读打开同名文件 {located}。\n{opened.get('reply') or ''}"
    )
    opened["context"] = f"给出的路径不存在：{path}\n实际只读打开：{located}\n{opened.get('context') or ''}"
    return opened


def _searchable_filename(name: str) -> bool:
    if not name or name in {".", ".."}:
        return False
    return not any(char in name for char in '*?<>|"')


def _locate_roots(path: Path) -> tuple[list[Path], float]:
    parent = path.parent
    try:
        parent_exists = parent.exists() and parent.is_dir()
    except OSError:
        parent_exists = False
    # A drive root is too wide for an automatic locate.
    if parent_exists and os.path.normcase(str(parent)) != os.path.normcase(parent.anchor):
        return [parent], LOCATE_PARENT_SECONDS

    home = Path.home()
    candidates = [home / "Desktop", home / "Documents", home / "Downloads", home, BASE_DIR]
    roots: list[Path] = []
    seen: set[str] = set()
    for root in candidates:
        try:
            if not root.exists() or not root.is_dir():
                continue
            key = os.path.normcase(str(root.resolve()))
        except OSError:
            continue
        if key in seen:
            continue
        seen.add(key)
        roots.append(root)
    return roots, LOCATE_USER_SECONDS


def _locate_exact_name(name: str, roots: list[Path], timeout: float) -> tuple[list[Path], bool]:
    if not roots:
        return [], False
    matches, _, incomplete = search_paths(name, roots, timeout=timeout)
    exact: list[Path] = []
    for item in matches:
        if item.name.casefold() != name.casefold() or sensitive_path_reason(item):
            continue
        try:
            if item.is_file() or item.is_dir():
                exact.append(item)
        except OSError:
            continue
    return exact, incomplete


def inspect_path_read_only(path: Path, force_directory: bool, pass_to_model: bool, *, latest_file: bool = False, file_pattern: str = "") -> dict:
    reason = sensitive_path_reason(path)
    if reason:
        LOGGER.warning("sensitive_path_blocked reason=%s", reason)
        return error_result(
            "Glossa 的内部数据目录受保护。" if reason == "protected_app_data" else "出于安全保护，Glossa 不读取凭据、私钥或本地密钥配置文件。",
            "file_access",
            "protected_app_data" if reason == "protected_app_data" else "sensitive_path",
            path=str(path),
            sensitive_content_omitted=True,
        )

    path = resolved_read_path(path)
    try:
        exists = path.exists()
    except OSError as exc:
        return error_result(f"无法访问这个路径：{path}", "file_access", exc.__class__.__name__)

    if not exists:
        return error_result(f"路径不存在：{path}", "file_access", "not_found")

    try:
        if (latest_file or path.is_dir()) and ops.blocks("directory_list"):
            return ops.refusal("directory_list")
        if latest_file:
            if not path.is_dir():
                return error_result(f"需要提供目录路径：{path}", "file_read", "not_directory")
            return read_latest_file(path, "file_read", lambda child: inspect_path_read_only(child, False, pass_to_model), file_pattern=file_pattern)
        if path.is_dir():
            return list_directory_read_only(path, pass_to_model, file_pattern=file_pattern)
        if force_directory:
            return error_result(f"这不是目录：{path}", "directory_list", "not_directory")
        return read_file_read_only(path, pass_to_model)
    except PermissionError:
        return error_result(f"Windows 拒绝读取：{path}", "file_access", "permission_denied")
    except OSError as exc:
        return error_result(f"读取失败：{path}", "file_access", exc.__class__.__name__)


def list_directory_read_only(path: Path, pass_to_model: bool, *, file_pattern: str = "") -> dict:
    """List a directory and the files inside each immediate subdirectory.

    The next level is included because a directory-first cap used to fill the
    whole result with folder names and leave those files unseen. Contents
    below that stay unlisted until the user points at that folder or file.
    """

    lines: list[str] = []
    scanned = 0
    truncated = False

    summary = ""

    def consume(directory: Path, prefix: str, descend: bool) -> None:
        nonlocal scanned, truncated, summary
        remaining = MAX_LISTING_LINES - len(lines)
        if remaining <= 0 or (not descend and scanned >= MAX_DIRECTORY_SCAN):
            truncated = True
            return
        page = directory_page(
            directory, min(remaining, MAX_DIRECTORY_CHILD_ENTRIES),
            file_pattern=file_pattern,
            scan_limit=None if descend else MAX_DIRECTORY_SCAN - scanned,
        )
        scanned += page.scanned
        truncated |= not page.complete or page.matched > len(page.entries)
        if descend:
            newest = page.latest()
            if newest:
                summary = latest_note(directory, newest)
            elif not page.complete:
                summary = "本层未扫描完整，无法确定最新文件。"
        for item in page.entries:
            if len(lines) >= MAX_LISTING_LINES:
                truncated = True
                return
            relative = f"{prefix}/{item.name}" if prefix else item.name
            child = directory / item.name
            protected = sensitive_path_reason(child) is not None
            if item.directory:
                lines.append(f"[DIR] {relative}")
                if descend and not item.link and not protected:
                    try:
                        consume(child, relative, False)
                    except OSError:
                        truncated = True
            else:
                label = "[FILE 受保护]" if protected else f"[FILE {format_bytes(item.size)}]"
                stamp = f" · 修改于 {item.modified_time()}" if item.modified_ns is not None and not protected else ""
                lines.append(f"{label} {relative}{stamp}")

    consume(path, "", True)
    preview_lines = lines[:10]
    preview = "\n".join(preview_lines) or "（空目录）"
    suffix = ""
    hidden = len(lines) - len(preview_lines)
    if hidden:
        suffix += f"\n另有 {hidden} 项未在气泡中展开。"
    if truncated:
        suffix += "\n目录较大，更多条目这次没有列出。"
    context = (f"本层匹配 {file_pattern} 的文件。\n" if file_pattern else "直接内容，以及下一层子目录中的文件和文件夹。更深层未展开。\n") + (
        "\n".join(lines) if lines else "（空目录）"
    )
    if truncated:
        context += "\n（还有未列出的条目。）"
    if summary:
        preview = summary + "\n" + preview
        context = summary + "\n" + context
    return ok_result(
        f"只读列出 {path}：\n{preview}{suffix}",
        "thinking",
        "directory_list",
        path=str(path),
        entries=lines,
        scanned=scanned,
        truncated=truncated,
        pass_to_model=pass_to_model,
        context=context,
    )


def read_file_read_only(path: Path, pass_to_model: bool) -> dict:
    stat = path.stat()
    with path.open("rb") as stream:
        data = stream.read(MAX_FILE_READ_BYTES + 1)

    byte_truncated = len(data) > MAX_FILE_READ_BYTES
    if byte_truncated:
        data = data[:MAX_FILE_READ_BYTES]

    decoded = decode_text_bytes(data)
    if decoded is None:
        metadata = f"路径：{path}\n大小：{format_bytes(stat.st_size)}\n类型：二进制或不支持的文本编码"
        return ok_result(
            f"这是二进制文件，我只读取了元数据：{path}（{format_bytes(stat.st_size)}）。",
            "thinking",
            "file_read",
            path=str(path),
            size=stat.st_size,
            binary=True,
            truncated=False,
            pass_to_model=pass_to_model,
            context=metadata,
        )

    content, encoding = decoded
    safe_content, sensitive_omitted = redact_sensitive_text(content)
    char_truncated = len(safe_content) > MAX_FILE_CONTEXT_CHARS
    context = safe_content[:MAX_FILE_CONTEXT_CHARS]
    truncated = byte_truncated or char_truncated
    snippet = re.sub(r"\s+", " ", context.strip())[:320]
    if not snippet:
        snippet = "（空文件）"
    suffix = " 内容较长，只读取了开头。" if truncated else ""
    if sensitive_omitted:
        suffix += " 检测到的敏感值已打码。"
    return ok_result(
        f"只读打开 {path}（{encoding}，{format_bytes(stat.st_size)}）：\n{snippet}{suffix}",
        "thinking",
        "file_read",
        path=str(path),
        size=stat.st_size,
        encoding=encoding,
        binary=False,
        truncated=truncated,
        pass_to_model=pass_to_model,
        context=context,
        sensitive_content_omitted=sensitive_omitted,
    )


def decode_text_bytes(data: bytes) -> tuple[str, str] | None:
    if not data:
        return "", "empty"
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16"), "utf-16"
        except UnicodeDecodeError:
            return None
    if is_probably_binary(data):
        return None

    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    return data.decode("cp1252", errors="replace"), "cp1252"


def is_probably_binary(data: bytes) -> bool:
    sample = data[:8192]
    if b"\x00" in sample:
        return True
    control_count = sum(byte < 32 and byte not in {9, 10, 13} for byte in sample)
    return control_count / max(1, len(sample)) > 0.03


def format_bytes(size: int | None) -> str:
    if size is None:
        return "?"
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{size} B"


def cleanup_query(query: str) -> str | None:
    query = query.strip().strip("\"'“”‘’.,，。:：?？")
    query = re.sub(r"\s+", " ", query)

    if len(query) < 2:
        return ""

    return query


def find_files(query: str | None, scope: str) -> dict:
    if not query:
        return error_result("请说清楚要找的文件名，我还不能凭空定位。", "file_search", "empty_query")

    roots = choose_search_roots(scope)
    if not roots:
        return error_result("没有可搜索的位置。这个电脑有点沉默。", "file_search", "no_roots")

    matches, scanned, incomplete = search_paths(query, roots)
    locations = "、".join(str(root) for root in roots)
    paths = [str(path) for path in matches]
    if paths:
        summary = f"在 {locations} 搜索“{query}”，找到 {len(paths)} 个匹配项。"
    else:
        summary = f"在 {locations} 已扫描的范围内没有找到“{query}”。"
    if incomplete:
        summary += "搜索不完整（结果上限、超时或部分目录无法读取），无法确认全部匹配项。"
    preview = "\n".join(paths[:3])
    if len(paths) > 3:
        preview += f"\n另有 {len(paths) - 3} 项。"
    return ok_result(
        (summary + "\n" + preview).rstrip(), "happy" if paths else "thinking", "file_search",
        query=query, matches=paths, scanned=scanned, truncated=incomplete,
        context="\n".join([summary, *paths]),
    )


def choose_search_roots(scope: str) -> list[Path]:
    normalized = scope.strip().lower()
    home = Path.home()
    roots: list[Path] = []

    named_roots = {
        "桌面": home / "Desktop",
        "desktop": home / "Desktop",
        "下载": home / "Downloads",
        "downloads": home / "Downloads",
        "文档": home / "Documents",
        "documents": home / "Documents",
        "图片": home / "Pictures",
        "pictures": home / "Pictures",
        "视频": home / "Videos",
        "videos": home / "Videos",
        "音乐": home / "Music",
        "music": home / "Music",
    }

    if normalized in named_roots:
        roots.append(named_roots[normalized])
    elif re.fullmatch(r"[a-z](?::|盘)?", normalized, flags=re.I):
        roots.append(Path(f"{normalized[0].upper()}:\\"))
    elif normalized in {"all", "全盘", "整个电脑", "所有磁盘", "全电脑"}:
        # Search likely user-owned locations first, then fan out to the rest of
        # every drive.  ``search_paths`` de-duplicates directories, so the later
        # drive traversal will not rescan these trees.
        roots.extend(named_roots.values())
        roots.append(home)
        roots.extend(existing_drive_roots())
    elif normalized in {"指定工作区", "workspace", "."}:
        from designated_workspace import designated_root

        root = designated_root()
        if root is not None:
            roots.append(root)
    elif normalized:
        path = Path(os.path.expandvars(normalize_local_path_text(scope))).expanduser()
        if path.is_absolute():
            roots.append(path)
    else:
        roots.extend(named_roots.values())
        roots.append(home)
        roots.append(BASE_DIR)
        roots.extend(existing_drive_roots())

    unique: list[Path] = []
    seen = set()
    for root in roots:
        try:
            if sensitive_path_reason(root) or not root.is_dir():
                continue
            resolved = root.resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            continue
        key = str(resolved).lower()
        if key not in seen:
            unique.append(resolved)
            seen.add(key)

    return unique


def existing_drive_roots() -> list[Path]:
    roots = []
    for letter in string.ascii_uppercase:
        root = Path(f"{letter}:\\")
        if root.exists():
            roots.append(root)
    return roots


def search_paths(query: str, roots: list[Path], timeout: float | None = None) -> tuple[list[Path], int, bool]:
    deadline = time.monotonic() + (MAX_SEARCH_SECONDS if timeout is None else timeout)
    matches: list[Path] = []
    seen_matches: set[str] = set()
    scanned = 0

    query_lower = query.lower()
    wildcard = any(char in query for char in "*?")
    private_roots = protected_data_roots()
    queue = deque(
        root.resolve() for root in roots
        if root.is_dir() and not sensitive_path_reason(root) and not is_search_directory_excluded(root)
    )
    incomplete = False
    seen_directories: set[str] = set()

    while queue:
        if time.monotonic() > deadline:
            return matches, scanned, True

        current = queue.popleft()
        directory_key = os.path.normcase(os.path.abspath(current))
        if directory_key in seen_directories:
            continue
        seen_directories.add(directory_key)
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    scanned += 1
                    if scanned % 128 == 0 and time.monotonic() > deadline:
                        return matches, scanned, True
                    path = Path(entry.path)

                    if is_search_reparse_directory(entry) or path in private_roots:
                        continue
                    directory = entry.is_dir(follow_symlinks=False)
                    if directory:
                        if is_search_directory_excluded(path) or path.name.casefold() in SENSITIVE_DIRECTORY_NAMES:
                            continue
                        queue.append(path)
                    if path_matches(entry.name, query, query_lower, wildcard) and not sensitive_path_reason(path):
                        add_match(path, matches, seen_matches)
                        if len(matches) > MAX_SEARCH_RESULTS:
                            return matches[:MAX_SEARCH_RESULTS], scanned, True
        except OSError:
            incomplete = True
    return matches, scanned, incomplete


def is_search_directory_excluded(path: Path) -> bool:
    """Return whether *path* is an intentionally unsearchable directory.

    System-directory names are excluded only when they are direct children of a
    drive root.  Cache/dependency names are excluded wherever they occur.  The
    check is lexical and does not resolve the path, avoiding extra filesystem IO
    for every directory encountered by the BFS.
    """

    name = path.name.casefold()
    if name in SEARCH_EXCLUDED_DIRECTORY_NAMES:
        return True

    if name not in SEARCH_EXCLUDED_ROOT_DIRECTORY_NAMES:
        return False

    anchor = path.anchor
    if not anchor:
        return False
    try:
        return os.path.normcase(os.path.abspath(path.parent)) == os.path.normcase(os.path.abspath(Path(anchor)))
    except OSError:
        return False


def is_search_reparse_directory(entry: os.DirEntry) -> bool:
    """Avoid following symlinks and Windows junctions into duplicate/unsafe trees."""

    try:
        if entry.is_symlink():
            return True
        is_junction = getattr(entry, "is_junction", None)
        return bool(is_junction()) if callable(is_junction) else False
    except OSError:
        return True


def add_match(path: Path, matches: list[Path], seen_matches: set[str]) -> None:
    try:
        key = str(path.resolve()).lower()
    except OSError:
        key = str(path).lower()

    if key in seen_matches:
        return

    seen_matches.add(key)
    matches.append(path)


def path_matches(name: str, query: str, query_lower: str, wildcard: bool) -> bool:
    if wildcard:
        return fnmatch.fnmatch(name.lower(), query_lower)
    return query_lower in name.lower()
