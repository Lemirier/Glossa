"""Read-only desktop navigation through one conversation's assistant replies."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from app_logging import get_logger
from glossa_ui_state import DesktopTurn

LOGGER = get_logger(__name__)


@dataclass
class ReplyPage:
    request_id: str
    body: str | None = None
    message_id: int | None = None


class ReplyHistory:
    def __init__(self):
        self.earlier: list[ReplyPage] = []
        self.latest: ReplyPage | None = None
        self.index: int | None = None
        self.view: DesktopTurn | None = None
        self.follow_when_ready = False
        self.archive: Path | None = None
        self.conversation_id = ""

    def _connect(self):
        return closing(sqlite3.connect(self.archive.resolve().as_uri() + "?mode=ro", uri=True, timeout=.2))

    def bind_archive(self, directory: Path, conversation_id: str, current_request: str = ""):
        # Keep just the index. Read an archived answer's body when it is opened.
        self.archive = directory / "console.sqlite3"
        self.conversation_id = conversation_id
        if not self.archive.is_file():
            return
        try:
            with self._connect() as db:
                rows = db.execute(
                    "SELECT id, request_id FROM messages WHERE conversation_id=? AND role='assistant' "
                    "AND content != '' ORDER BY id", (conversation_id,),
                ).fetchall()
        except sqlite3.Error as exc:
            LOGGER.warning("reply_index_unavailable error=%s", type(exc).__name__)
            return
        known = {page.request_id for page in self.earlier}
        if self.latest:
            known.add(self.latest.request_id)
        archived = []
        for message_id, request_id in rows:
            if request_id == current_request:
                break
            if request_id not in known:
                archived.append(ReplyPage(request_id, message_id=message_id))
        self.earlier[:0] = archived
        if self.index is not None:
            self.index += len(archived)

    def _body(self, page):
        if page.body is not None:
            return page.body
        try:
            with self._connect() as db:
                row = db.execute("SELECT content FROM messages WHERE id=? AND conversation_id=? AND role='assistant'",
                                 (page.message_id, self.conversation_id)).fetchone()
        except sqlite3.Error as exc:
            LOGGER.warning("reply_page_unavailable error=%s", type(exc).__name__)
            return None
        return row[0] if row else None

    def restore_latest(self):
        if not self.earlier or self.latest is not None:
            return None
        body = self._body(self.earlier[-1])
        if body:
            self.latest = self.earlier.pop()
            self.latest.body = body
        return body

    def begin_turn(self):
        self.index = self.view = None
        self.follow_when_ready = False
        if self.latest:
            self.earlier.append(self.latest)
            self.latest = None
            # Keep the last page readable while the new reply has no text yet.
            self.step(-1, "")
            self.follow_when_ready = True

    def follow_live(self):
        self.index = self.view = None
        self.follow_when_ready = False

    def remember(self, request_id, body):
        if self.latest and self.latest.request_id != request_id:
            self.earlier.append(self.latest)
        self.latest = ReplyPage(request_id, body)

    def can_step(self, step, live_body):
        pos = len(self.earlier) if self.index is None else self.index
        if step == -1:
            return pos > 0
        return step == 1 and self.index is not None and (pos + 1 < len(self.earlier) or bool(live_body))

    def step(self, direction, live_body):
        if not self.can_step(direction, live_body):
            return False
        pos = len(self.earlier) if self.index is None else self.index
        target = pos + direction
        if target == len(self.earlier):
            self.follow_live()
        else:
            page = self.earlier[target]
            body = self._body(page)
            if body is None:
                return False
            self.index = target
            self.view = DesktopTurn(request_id=page.request_id, body=body, finished=True)
            self.follow_when_ready = False
        return True
