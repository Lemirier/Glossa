"""Transactional conversation archive and numeric usage records for the local console."""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

from privacy import redact_sensitive_text


def now():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _model_label(model):
    name = model.strip()
    remote = re.fullmatch(
        r"(?:openai[/ :]+)?(?:(?:gpt|takeover)[ _-]+)?(?:6\.2[ _-]+)?"
        r"(sol|astra)(?:[ _:-]+(?:medium|high|xhigh))?",
        name, re.IGNORECASE,
    )
    return "6.2 " + remote[1].title() if remote else "本地 · " + (name or "未标记模型")


class ConversationError(Exception):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


class ConsoleStore:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "console.sqlite3"
        self._lock = threading.RLock()
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL, archived INTEGER NOT NULL DEFAULT 0,
                    pinned INTEGER NOT NULL DEFAULT 0, memory_enabled INTEGER NOT NULL DEFAULT 1,
                    context_json TEXT NOT NULL DEFAULT '[]'
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations(id),
                    request_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL,
                    created_at TEXT NOT NULL, model TEXT NOT NULL DEFAULT '',
                    UNIQUE(conversation_id, request_id, role)
                );
                CREATE INDEX IF NOT EXISTS messages_conversation ON messages(conversation_id,id);
                CREATE TABLE IF NOT EXISTS usage (
                    id TEXT PRIMARY KEY, conversation_id TEXT, request_id TEXT,
                    model TEXT NOT NULL, purpose TEXT NOT NULL, created_at TEXT NOT NULL,
                    input_tokens INTEGER, output_tokens INTEGER, eval_duration INTEGER,
                    total_duration INTEGER, status TEXT NOT NULL,
                    reasoning_tokens INTEGER, first_text_duration INTEGER
                );
                CREATE INDEX IF NOT EXISTS usage_conversation ON usage(conversation_id,created_at);
                CREATE INDEX IF NOT EXISTS usage_date ON usage(created_at);
                CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS conversation_checkpoints (
                    conversation_id TEXT PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
                    state_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS project_progress (
                    conversation_id TEXT PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
                    workspace TEXT NOT NULL, goal TEXT NOT NULL, receipt TEXT NOT NULL
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(usage)")}
            for column in ("reasoning_tokens", "first_text_duration"):
                if column not in columns:
                    db.execute(f"ALTER TABLE usage ADD COLUMN {column} INTEGER")
        self._migrate()
        self._repair_legacy_dates()

    @contextmanager
    def connect(self):
        with self._lock:
            db = sqlite3.connect(self.path, timeout=10)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA journal_mode=WAL")
            try:
                with db:
                    yield db
            finally:
                db.close()

    def _legacy_rows(self, filename):
        path = self.data_dir / filename
        if not path.is_file():
            return []
        result = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                result.append(row)
        return result

    def _migrate(self):
        with self.connect() as db:
            if db.execute("SELECT 1 FROM metadata WHERE key='migration_v1'").fetchone():
                return
            backup = self.data_dir / "backups" / ("before-console-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
            legacy = ["chat_history.jsonl", "turn_ledger.jsonl", "memory_pending.jsonl", "long_term_memory.json", "core_memory.md"]
            for name in legacy:
                source = self.data_dir / name
                if source.is_file():
                    backup.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, backup / name)
            stamp = now()
            db.execute("INSERT OR IGNORE INTO conversations(id,title,created_at,updated_at) VALUES('desktop','桌面对话',?,?)", (stamp, stamp))
            seen = set()
            for row in self._legacy_rows("turn_ledger.jsonl"):
                user, assistant = row.get("user_text", ""), row.get("assistant_text", "")
                if not user and not assistant:
                    continue
                seen.add((user, assistant))
                request_id = str(row.get("request_id") or uuid.uuid4().hex)
                for role, content in (("user", user), ("assistant", assistant)):
                    safe, _ = redact_sensitive_text(str(content))
                    db.execute("INSERT OR IGNORE INTO messages(conversation_id,request_id,role,content,created_at,model) VALUES('desktop',?,?,?,?,?)", (request_id, role, safe, str(row.get("timestamp") or stamp), str(row.get("model") or "")))
            history = [{"role": row["role"], "content": str(row.get("content", ""))} for row in self._legacy_rows("chat_history.jsonl") if row.get("role") in {"user", "assistant"}]
            for index in range(0, len(history) - 1, 2):
                pair = history[index:index + 2]
                if (pair[0]["content"], pair[1]["content"]) in seen:
                    continue
                request_id = "legacy-" + uuid.uuid4().hex
                for message in pair:
                    safe, _ = redact_sensitive_text(message["content"])
                    db.execute("INSERT INTO messages(conversation_id,request_id,role,content,created_at) VALUES('desktop',?,?,?,?)", (request_id, message["role"], safe, ""))
            db.execute("UPDATE conversations SET context_json=? WHERE id='desktop'", (json.dumps(history, ensure_ascii=False),))
            db.execute("INSERT OR IGNORE INTO metadata VALUES('active_conversation','desktop')")
            db.execute("INSERT INTO metadata VALUES('migration_v1',?)", (stamp,))

    def _repair_legacy_dates(self):
        # The rolling history contains no timestamps. Never invent message dates
        # from the import time, including databases made by the initial migration.
        with self.connect() as db:
            if db.execute("SELECT 1 FROM metadata WHERE key='legacy_dates_v1'").fetchone():
                return
            stamp = db.execute("SELECT value FROM metadata WHERE key='migration_v1'").fetchone()[0]
            db.execute("UPDATE messages SET created_at='' WHERE request_id LIKE 'legacy-%' AND created_at=?", (stamp,))
            db.execute("INSERT INTO metadata VALUES('legacy_dates_v1',?)", (now(),))

    def active_id(self):
        with self.connect() as db:
            return db.execute("SELECT value FROM metadata WHERE key='active_conversation'").fetchone()[0]

    def activate(self, conversation_id):
        self.get(conversation_id)
        with self.connect() as db:
            db.execute("UPDATE conversations SET archived=0 WHERE id=?", (conversation_id,))
            db.execute("UPDATE metadata SET value=? WHERE key='active_conversation'", (conversation_id,))

    def create(self, title="新对话"):
        conversation_id = uuid.uuid4().hex
        stamp = now()
        safe, _ = redact_sensitive_text(title.strip() or "新对话")
        with self.connect() as db:
            db.execute("INSERT INTO conversations(id,title,created_at,updated_at) VALUES(?,?,?,?)", (conversation_id, safe[:100], stamp, stamp))
        return self.get(conversation_id)

    def create_successor(self, previous_id, context, title, *, activate, checkpoint=None):
        """Preserve the old context and create its successor in one transaction."""
        self.get(previous_id)
        cid, stamp = uuid.uuid4().hex, now()
        with self.connect() as db:
            self._write_context(db, previous_id, context, checkpoint)
            db.execute("INSERT INTO conversations(id,title,created_at,updated_at) VALUES(?,?,?,?)", (cid, title, stamp, stamp))
            if activate:
                db.execute("UPDATE metadata SET value=? WHERE key='active_conversation'", (cid,))
        return self.get(cid)

    def get(self, conversation_id):
        with self.connect() as db:
            row = db.execute("SELECT * FROM conversations WHERE id=?", (conversation_id,)).fetchone()
        if row is None:
            raise ConversationError("这段对话不存在。", 404)
        result = dict(row)
        result["context"] = json.loads(result.pop("context_json"))
        return result

    def list(self, query="", archived=False, offset=0, limit=60):
        with self.connect() as db:
            rows = db.execute("""SELECT c.id,c.title,c.created_at,c.updated_at,c.archived,c.pinned,c.memory_enabled,
                (SELECT substr(content,1,90) FROM messages m WHERE m.conversation_id=c.id ORDER BY m.id DESC LIMIT 1) AS preview,
                (SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id) AS message_count
                FROM conversations c WHERE c.archived=? AND c.title LIKE ? ESCAPE '\\'
                ORDER BY c.pinned DESC,c.updated_at DESC LIMIT ? OFFSET ?""", (int(archived), "%" + self._like(query) + "%", min(100, limit), offset)).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _like(query):
        return query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    def update(self, conversation_id, changes):
        self.get(conversation_id)
        fields = {key: value for key, value in changes.items() if key in {"title", "archived", "pinned", "memory_enabled"} and value is not None}
        if "title" in fields:
            fields["title"] = redact_sensitive_text(fields["title"].strip() or "未命名对话")[0][:100]
        if fields:
            with self.connect() as db:
                db.execute("UPDATE conversations SET " + ",".join(key + "=?" for key in fields) + ",updated_at=? WHERE id=?", (*fields.values(), now(), conversation_id))
        return self.get(conversation_id)

    def load_checkpoint(self, conversation_id):
        with self.connect() as db:
            row = db.execute("SELECT state_json FROM conversation_checkpoints WHERE conversation_id=?",
                             (conversation_id,)).fetchone()
        return json.loads(row[0]) if row else {}

    def project_progress(self, conversation_id, workspace):
        with self.connect() as db:
            row = db.execute("SELECT workspace,goal,receipt FROM project_progress WHERE conversation_id=?",
                             (conversation_id,)).fetchone()
        if not row or not workspace or Path(row["workspace"]) != Path(workspace):
            return {}
        return {"goal": row["goal"], "receipt": row["receipt"]}

    def save_project_progress(self, conversation_id, workspace, goal, receipt):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO project_progress VALUES(?,?,?,?)",
                       (conversation_id, workspace, redact_sensitive_text(goal)[0],
                        redact_sensitive_text(receipt)[0][:6000]))

    def save_context(self, conversation_id, context, checkpoint=None):
        with self.connect() as db:
            self._write_context(db, conversation_id, context, checkpoint)

    @staticmethod
    def _write_context(db, conversation_id, context, checkpoint):
        encoded = json.dumps(list(context), ensure_ascii=False)
        updated = db.execute("UPDATE conversations SET context_json=? WHERE id=? AND context_json<>?",
                             (encoded, conversation_id, encoded))
        if checkpoint is not None and (checkpoint.note or checkpoint.deferred):
            db.execute("INSERT OR REPLACE INTO conversation_checkpoints VALUES(?,?)",
                       (conversation_id, json.dumps(checkpoint.dump(), ensure_ascii=False)))
        elif checkpoint is not None or updated.rowcount:
            db.execute("DELETE FROM conversation_checkpoints WHERE conversation_id=?", (conversation_id,))

    def append_turn(self, conversation_id, request_id, user, assistant, model=""):
        stamp = now()
        with self.connect() as db:
            for role, content in (("user", user), ("assistant", assistant)):
                safe, _ = redact_sensitive_text(content)
                db.execute("INSERT OR IGNORE INTO messages(conversation_id,request_id,role,content,created_at,model) VALUES(?,?,?,?,?,?)", (conversation_id, request_id, role, safe, stamp, model))
            db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (stamp, conversation_id))

    def set_model(self, conversation_id, request_id, model):
        with self.connect() as db:
            db.execute("UPDATE messages SET model=? WHERE conversation_id=? AND request_id=? AND role='assistant'", (model, conversation_id, request_id))

    def messages(self, conversation_id, before=None, limit=50):
        self.get(conversation_id)
        with self.connect() as db:
            rows = db.execute("SELECT * FROM messages WHERE conversation_id=? AND id<? ORDER BY id DESC LIMIT ?", (conversation_id, before or 9223372036854775807, min(100, limit) + 1)).fetchall()
        return {"items": [dict(row) for row in reversed(rows[:limit])], "has_more": len(rows) > limit}

    def search(self, query, offset=0, limit=30):
        with self.connect() as db:
            rows = db.execute("""SELECT m.*,c.title,c.archived FROM messages m JOIN conversations c ON c.id=m.conversation_id
                WHERE m.content LIKE ? ESCAPE '\\' ORDER BY m.id DESC LIMIT ? OFFSET ?""", ("%" + self._like(query) + "%", min(100, limit) + 1, offset)).fetchall()
        return {"items": [dict(row) for row in rows[:limit]], "has_more": len(rows) > limit}

    def export_data(self, conversation_id):
        conversation = self.get(conversation_id)
        with self.connect() as db:
            rows = db.execute("SELECT role,content,created_at,model FROM messages WHERE conversation_id=? ORDER BY id", (conversation_id,)).fetchall()
        return {"title": conversation["title"], "messages": [dict(row) for row in rows]}

    def export(self, conversation_id):
        archive = self.export_data(conversation_id)
        parts = ["# " + archive["title"], ""]
        for row in archive["messages"]:
            parts += ["## " + ("你" if row["role"] == "user" else "Glossa") + " · " + row["created_at"], "", row["content"], ""]
        return "\n".join(parts)

    def add_usage(self, row):
        fields = ("id", "conversation_id", "request_id", "model", "purpose", "created_at",
                  "input_tokens", "output_tokens", "reasoning_tokens", "eval_duration",
                  "first_text_duration", "total_duration", "status")
        with self.connect() as db:
            db.execute(f"INSERT OR IGNORE INTO usage ({','.join(fields)}) VALUES ({','.join('?' for _ in fields)})",
                       tuple(row.get(key) for key in fields))

    def usage(self, conversation_id=None, period="all"):
        today = date.fromisoformat(now()[:10])
        conditions, args = [], []
        if conversation_id:
            conditions.append("conversation_id=?")
            args.append(conversation_id)
        if period in {"today", "month"}:
            conditions.append("substr(created_at,1,?)=?")
            size = 10 if period == "today" else 7
            args += [size, today.isoformat()[:size]]
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        aggregate = """COUNT(*) AS calls, COALESCE(SUM(input_tokens),0) AS input_tokens,
            COALESCE(SUM(output_tokens),0) AS output_tokens, SUM(reasoning_tokens) AS reasoning_tokens,
            COUNT(reasoning_tokens) AS reasoning_calls,
            COUNT(*) FILTER (WHERE input_tokens IS NULL OR output_tokens IS NULL) AS incomplete_calls"""
        # Each rate uses the same subset for its token and duration sums.
        eligible = "output_tokens IS NOT NULL AND status NOT IN ('failed','cancelled')"
        timing = """, AVG(total_duration) FILTER (WHERE total_duration > 0) / 1e6 AS avg_total_ms,
            AVG(first_text_duration) / 1e6 AS avg_first_text_ms"""
        for duration, rate in (("eval_duration", "generation_tokens_per_sec"), ("total_duration", "total_tokens_per_sec")):
            subset = f"FILTER (WHERE {eligible} AND {duration} > 0)"
            timing += f", SUM(output_tokens) {subset} * 1e9 / SUM({duration}) {subset} AS {rate}"
        with self.connect() as db:
            db.create_function("model_label", 1, _model_label)
            db.execute("BEGIN")  # Keep totals, charts and recent calls on the same snapshot.
            total = dict(db.execute("SELECT " + aggregate + " FROM usage" + where, args).fetchone())
            groups = [dict(row) for row in db.execute(
                "SELECT model,model_label(model) AS model_label,purpose," + aggregate + timing
                + " FROM usage" + where + " GROUP BY model,purpose ORDER BY calls DESC", args)]
            models = [dict(row) for row in db.execute(
                "SELECT model_label(model) AS model_label," + aggregate + timing
                + " FROM usage" + where + " GROUP BY model_label ORDER BY SUM(COALESCE(input_tokens,0) + COALESCE(output_tokens,0)) DESC, model_label", args)]
            recent = [dict(row) for row in db.execute("SELECT * FROM usage" + where + " ORDER BY created_at DESC LIMIT 30", args)]
            daily = [dict(row) for row in db.execute("SELECT substr(created_at,1,10) AS date," + aggregate + " FROM usage" + where + " GROUP BY date ORDER BY date DESC LIMIT 14", args)]
            # daily is the historical active-day series. trend covers calendar
            # days in the desktop's timezone, independent of the summary period.
            start = today - timedelta(days=13)
            local_date = "CASE WHEN length(created_at)=10 THEN created_at ELSE date(created_at,'localtime') END"
            trend_sql = "SELECT " + local_date + " AS day," + aggregate + " FROM usage WHERE "
            trend_args = []
            if conversation_id:
                trend_sql += "conversation_id=? AND "
                trend_args.append(conversation_id)
            trend_sql += local_date + " BETWEEN ? AND ? GROUP BY day"
            by_day = {row["day"]: dict(row) for row in db.execute(trend_sql, [*trend_args, start.isoformat(), today.isoformat()])}
        trend = []
        for offset in range(14):
            day = (start + timedelta(days=offset)).isoformat()
            row = by_day.get(day, {})
            trend.append({"date": day, **{key: row.get(key, None if key == "reasoning_tokens" else 0) for key in total}})
        return {"total": total, "groups": groups, "recent": recent, "daily": daily[::-1],
                "trend": trend, "models": models}
