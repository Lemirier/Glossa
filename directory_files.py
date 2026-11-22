"""Directory ordering and evidence shared by local and project file tools."""
from __future__ import annotations

import fnmatch
import heapq
import os
import stat
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from data_paths import protected_data_roots


@dataclass(frozen=True)
class DirectoryEntry:
    name: str
    directory: bool
    link: bool
    size: int | None
    modified_ns: int | None

    def order(self) -> tuple:
        # Real files first, newest modification first; equal timestamps have a stable order.
        group = 0 if self.modified_ns is not None else (1 if not self.directory else 2)
        return group, -(self.modified_ns or 0), self.name.casefold(), self.name

    def modified_time(self) -> str:
        if self.modified_ns is None:
            return ""
        seconds, fraction = divmod(self.modified_ns, 1_000_000_000)
        stamp = datetime.fromtimestamp(seconds).strftime("%Y-%m-%d %H:%M:%S")
        return stamp + (f".{fraction:09d}".rstrip("0") if fraction else "")


@dataclass
class DirectoryPage:
    entries: list[DirectoryEntry]
    scanned: int
    matched: int
    complete: bool

    def latest(self) -> DirectoryEntry | None:
        if self.complete and self.entries and self.entries[0].modified_ns is not None:
            return self.entries[0]
        return None


def directory_page(path: Path, limit: int, *, scan_limit: int | None = None, file_pattern: str = "") -> DirectoryPage:
    """Rank before clipping the page. A partial scan cannot establish the newest file."""
    pattern = file_pattern.strip().casefold()
    private_roots = protected_data_roots()
    matched = 0
    scanned = 0
    complete = True
    deadline = time.monotonic() + 20

    def rows(iterator):
        nonlocal scanned, complete, matched
        for entry in iterator:
            if (scan_limit is not None and scanned >= scan_limit) or time.monotonic() >= deadline:
                complete = False
                break
            scanned += 1
            if pattern and not fnmatch.fnmatchcase(entry.name.casefold(), pattern):
                continue
            child = Path(entry.path)
            if child in private_roots:
                continue
            try:
                info = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            except OSError:
                complete = False
                matched += 1
                yield DirectoryEntry(entry.name, False, False, None, None)
                continue
            directory = stat.S_ISDIR(info.st_mode)
            link = stat.S_ISLNK(info.st_mode) or getattr(entry, "is_junction", lambda: False)()
            if link:
                target = child.resolve(strict=False)
                if any(target.is_relative_to(root) for root in private_roots):
                    continue
            if pattern and (link or not stat.S_ISREG(info.st_mode)):
                continue
            matched += 1
            modified = info.st_mtime_ns if stat.S_ISREG(info.st_mode) and not link else None
            yield DirectoryEntry(entry.name, directory, link, info.st_size, modified)

    with os.scandir(path) as iterator:
        entries = heapq.nsmallest(limit, rows(iterator), key=DirectoryEntry.order)
    return DirectoryPage(entries, scanned, matched, complete)


def latest_note(directory: Path, entry: DirectoryEntry) -> str:
    return f"本层最近修改的文件：{directory / entry.name}（修改时间 {entry.modified_time()}）"


def read_latest_file(directory: Path, tool: str, reader: Callable[[Path], dict], *, file_pattern: str = "") -> dict:
    page = directory_page(directory, 1, file_pattern=file_pattern)
    entry = page.latest()
    if entry is None:
        return {
            "ok": False, "tool": tool, "path": str(directory),
            "error": "no_files" if page.complete else "incomplete_directory_scan",
            "reply": f"该目录本层没有匹配 {file_pattern or '*'} 的普通文件。" if page.complete else "未能核对目录中所有文件的修改时间，无法确定最新文件。",
        }
    result = reader(directory / entry.name)
    note = latest_note(directory, entry)
    result["modified_time"] = entry.modified_time()
    result["modified_ns"] = entry.modified_ns
    result["reply"] = note + "\n" + result["reply"]
    if result.get("ok") and result.get("context"):
        result["context"] = note + "\n" + result["context"]
    return result
