"""Explicit grants exchanged between the desktop UI and the active model turn."""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from cancellation import raise_if_cancelled
from data_paths import resolve_private_dir
from temporary_session import privacy_active


@dataclass
class Turn:
    folders: list[str] = field(default_factory=list)
    window: dict | None = None
    refused: set = field(default_factory=set)
    blocked: set = field(default_factory=set)
    task: str = ""


_turn = ContextVar("glossa_permission_turn", default=None)
WINDOW_TOOLS = {"window_inspect", "window_click", "window_type"}


@contextmanager
def permission_turn():
    token = _turn.set(Turn())
    try:
        yield
    finally:
        _turn.reset(token)


def describe_turn(task, blocked=()):
    if (turn := _turn.get()) is not None:
        turn.task = task[:600]
        turn.blocked.update(blocked)


def turn_folders():
    turn = _turn.get()
    return tuple(turn.folders) if turn else ()


def _db_path():
    return resolve_private_dir() / "computer_permissions.sqlite3"


@contextmanager
def _db():
    path = _db_path()
    path.parent.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(path, timeout=3)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS requests (
            id TEXT PRIMARY KEY, capability TEXT NOT NULL, target TEXT NOT NULL, reason TEXT NOT NULL,
            task TEXT NOT NULL, expires REAL NOT NULL, state TEXT NOT NULL, choice TEXT)""")
        db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        yield db


def pending_request():
    if not _db_path().exists():
        return None
    with _db() as db:
        row = db.execute("SELECT * FROM requests WHERE state='pending' AND expires>? ORDER BY rowid LIMIT 1",
                         (time.time(),)).fetchone()
        return dict(row) if row else None


def request_active(ticket):
    with _db() as db:
        return db.execute("SELECT 1 FROM requests WHERE id=? AND state='pending' AND expires>?",
                          (ticket, time.time())).fetchone() is not None


def answer_request(ticket, choice=None):
    with _db() as db:
        if isinstance(choice, dict):
            revision = db.execute("SELECT value FROM settings WHERE key='window_revision'").fetchone()
            choice = {"choice": choice, "revision": json.loads(revision[0]) if revision else None}
        return bool(db.execute("""UPDATE requests SET state=?, choice=?
            WHERE id=? AND state='pending' AND expires>?""",
            ("approved" if choice else "denied", json.dumps(choice), ticket, time.time())).rowcount)


def _setting(key):
    if not _db_path().exists():
        return None
    with _db() as db:
        row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None


def set_manual_window(window):
    with _db() as db:
        db.execute("INSERT OR REPLACE INTO settings VALUES ('window', ?)", (json.dumps(window),))
        db.execute("INSERT OR REPLACE INTO settings VALUES ('window_revision', ?)", (json.dumps(uuid.uuid4().hex),))


def window_choice():
    turn = _turn.get()
    if turn and turn.window is not None:
        if turn.window.get("revision") == _setting("window_revision"):
            return turn.window["choice"]
        return None
    return _setting("window")


def _result(name, ok, message):
    return {"tool": name, "ok": ok, "reply": message, "pass_to_model": True}


def request_permission(args, *, timeout=120):
    name = "request_permission"
    turn = _turn.get()
    kind = args.get("capability")
    target, reason = args.get("target"), args.get("reason")
    if (privacy_active() or turn is None or kind not in ("folder", "window")
            or not all(isinstance(v, str) and 0 < len(v.strip()) <= 500 for v in (target, reason))):
        return _result(name, False, "权限申请无效或当前会话不支持授权。")
    if kind in turn.refused:
        return _result(name, False, "这轮该类权限已被拒绝、取消或超时。")
    if kind in turn.blocked:
        return _result(name, False, "原任务已限制此类操作。")
    ticket = uuid.uuid4().hex
    deadline = time.monotonic() + timeout
    with _db() as db:
        db.execute("DELETE FROM requests WHERE expires<=?", (time.time(),))
        db.execute("INSERT INTO requests VALUES (?,?,?,?,?,?,'pending',NULL)",
                   (ticket, kind, target, reason, turn.task, time.time() + timeout))
    try:
        while time.monotonic() < deadline:
            raise_if_cancelled("awaiting_permission")
            with _db() as db:
                row = db.execute("SELECT state, choice FROM requests WHERE id=?", (ticket,)).fetchone()
            if not row or row["state"] == "denied":
                break
            if row["state"] == "approved":
                choice = json.loads(row["choice"])
                if kind == "folder":
                    from designated_workspace import _validate_folder
                    folder = str(_validate_folder(choice))
                    turn.folders.append(folder)
                    return _result(name, True, f"用户已允许本轮读写 {folder}。用绝对路径调用工作区工具。")
                from window_control import verified_window
                if choice["revision"] != _setting("window_revision"):
                    return _result(name, False, "窗口授权已撤销。")
                verified_window(choice["choice"])
                turn.window = choice
                return _result(name, True, "用户已选择本轮窗口。调用 window_inspect 获取窗口标识和控件。")
            time.sleep(0.2)
    finally:
        with _db() as db:
            db.execute("DELETE FROM requests WHERE id=?", (ticket,))
    turn.refused.add(kind)
    return _result(name, False, "该申请已被拒绝、取消或超时。")


def computer_tool(name, args):
    if privacy_active():
        return _result(name, False, "临时会话不提供该权限。")
    try:
        if name == "request_permission":
            return request_permission(args)
        from window_control import operate
        return _result(name, True, operate(name, args, window_choice()))
    except (RuntimeError, OSError, ValueError, TypeError, KeyError, OverflowError, sqlite3.Error) as exc:
        return _result(name, False, str(exc))
