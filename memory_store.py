from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Literal

from data_paths import DEFAULT_DATA_DIR, resolve_data_dir
from privacy import redact_sensitive_text


BASE_DIR = Path(__file__).resolve().parent
# Deliberately outside the user-designated project workspace:
# Glossa's own tools must not be able to edit or trash her memory files.
DATA_DIR = DEFAULT_DATA_DIR
HISTORY_NAME = "chat_history.jsonl"
PENDING_NAME = "memory_pending.jsonl"
MEMORY_NAME = "long_term_memory.json"
CORE_MEMORY_NAME = "core_memory.md"
CORE_MEMORY_TAKEOVER_NAME = "takeover_core_memory.md"
CoreMemoryScope = Literal["local", "takeover"]

MAX_SUMMARY_CHARS = 1600
MAX_CORE_MEMORY_CHARS = 6000
# One summarization request is bounded to this many messages.  The on-disk
# pending queue itself is deliberately not capped: dropping its oldest entries
# while a summarizer is in flight can make a later prefix deletion consume
# newly appended, never-summarized messages.
MAX_PENDING_MESSAGES = 400


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _normalize_message(value: Any) -> dict[str, str] | None:
    if not isinstance(value, dict):
        return None
    role = str(value.get("role") or "")
    content, _ = redact_sensitive_text(str(value.get("content") or ""))
    if role not in {"user", "assistant"} or not content.strip():
        return None
    return {"role": role, "content": content}


class MemoryStore:
    """Disk persistence for conversation, long-term and core memory layers.

    Layout (all under data/):
    - chat_history.jsonl   active rolling history, restored on startup
    - memory_pending.jsonl turns that fell out of active history, awaiting summary
    - long_term_memory.json {"summary": ..., "updated_at": ..., "turns_summarized": ...}
    - core_memory.md       owner-maintained stable self-knowledge; never summarized
    """

    def __init__(self, data_dir: Path | None = None):
        # Resolved per construction, never as a default argument: see
        # data_paths.resolve_data_dir() for why that distinction matters.
        self.data_dir = Path(data_dir) if data_dir is not None else resolve_data_dir()
        self.history_path = self.data_dir / HISTORY_NAME
        self.pending_path = self.data_dir / PENDING_NAME
        self.memory_path = self.data_dir / MEMORY_NAME
        self.core_memory_path = self.data_dir / CORE_MEMORY_NAME
        self._lock = threading.Lock()
        self._summary_cache_initialized = False
        self._summary_cache_signature: tuple[int, int] | None = None
        self._summary_cache_payload: dict[str, Any] = {}
        self.data_dir.mkdir(parents=True, exist_ok=True)

    # ---------- active history ----------

    def load_history(self) -> list[dict[str, str]]:
        with self._lock:
            return self._read_jsonl(self.history_path)

    def save_history(self, messages: Iterable[dict[str, str]]) -> None:
        with self._lock:
            self._write_jsonl(self.history_path, messages)

    # ---------- pending buffer ----------

    def append_pending(self, messages: Iterable[dict[str, str]]) -> None:
        rows = [message for message in (_normalize_message(m) for m in messages) if message]
        if not rows:
            return
        with self._lock:
            existing = self._read_jsonl(self.pending_path)
            self._write_jsonl(self.pending_path, existing + rows)

    def load_pending(self) -> list[dict[str, str]]:
        with self._lock:
            return self._read_jsonl(self.pending_path)

    def pending_message_count(self) -> int:
        with self._lock:
            if not self.pending_path.exists():
                return 0
            try:
                with self.pending_path.open("r", encoding="utf-8") as stream:
                    return sum(1 for line in stream if line.strip())
            except OSError:
                return 0

    def consume_pending(self, snapshot: Iterable[dict[str, str]]) -> bool:
        """Consume one exact summarized prefix, leaving concurrent appends intact.

        The caller must provide the complete message snapshot sent to the
        summarizer.  A count is not sufficient because the queue may have been
        replaced or otherwise changed while the model was generating.  If the
        current queue no longer begins with the snapshot, nothing is removed.
        """

        expected = [
            message
            for message in (_normalize_message(value) for value in snapshot)
            if message
        ]
        if not expected:
            return False
        with self._lock:
            current = self._read_jsonl(self.pending_path)
            if len(current) < len(expected) or current[: len(expected)] != expected:
                return False
            remaining = current[len(expected) :]
            self._write_jsonl(self.pending_path, remaining)
            return True

    # ---------- long-term summary ----------

    def get_summary(self) -> str:
        with self._lock:
            payload = self._summary_payload_locked()
        cleaned, _ = redact_sensitive_text(str(payload.get("summary") or ""))
        return cleaned.strip()[:MAX_SUMMARY_CHARS]

    def set_summary(self, summary: str, messages_added: int = 0) -> None:
        cleaned, _ = redact_sensitive_text(str(summary or ""))
        cleaned = cleaned.strip()[:MAX_SUMMARY_CHARS]
        with self._lock:
            payload = dict(self._summary_payload_locked())
            payload["summary"] = cleaned
            payload["updated_at"] = _now_iso()
            payload["messages_summarized"] = int(payload.get("messages_summarized") or 0) + max(0, messages_added)
            self._write_json(self.memory_path, payload)
            self._summary_cache_payload = dict(payload)
            self._summary_cache_signature = self._path_signature(self.memory_path)
            self._summary_cache_initialized = True

    def clear_long_term_memory(self) -> None:
        """Clear both the visible summary and its unsummarized source queue.

        Leaving ``memory_pending.jsonl`` intact would silently recreate a
        summary after the user pressed “clear”, which violates the meaning of
        that control. Active chat history remains a separate conversation
        layer and is intentionally not touched here.
        """

        with self._lock:
            payload = dict(self._summary_payload_locked())
            payload["summary"] = ""
            payload["updated_at"] = _now_iso()
            payload["messages_summarized"] = 0
            self._write_json(self.memory_path, payload)
            self._write_jsonl(self.pending_path, [])
            self._summary_cache_payload = dict(payload)
            self._summary_cache_signature = self._path_signature(self.memory_path)
            self._summary_cache_initialized = True

    def commit_summary_for_pending(
        self,
        snapshot: Iterable[dict[str, str]],
        summary: str,
        *,
        expected_summary: str | None = None,
    ) -> bool:
        """Atomically replace the summary and consume its exact source prefix.

        This makes a user-initiated clear authoritative even when an older
        summarization request is still in flight: clearing changes the pending
        prefix, so the stale worker cannot recreate the deleted memory.
        Concurrent appends remain safe because an unchanged prefix still
        matches and only that prefix is removed.
        """

        expected = [
            message
            for message in (_normalize_message(value) for value in snapshot)
            if message
        ]
        if not expected:
            return False
        cleaned, _ = redact_sensitive_text(str(summary or ""))
        cleaned = cleaned.strip()[:MAX_SUMMARY_CHARS]
        if not cleaned and expected_summary != "":
            return False
        with self._lock:
            current = self._read_jsonl(self.pending_path)
            if len(current) < len(expected) or current[: len(expected)] != expected:
                return False
            payload = dict(self._summary_payload_locked())
            current_summary, _ = redact_sensitive_text(str(payload.get("summary") or ""))
            if expected_summary is not None and current_summary.strip()[:MAX_SUMMARY_CHARS] != expected_summary:
                return False
            payload["summary"] = cleaned
            payload["updated_at"] = _now_iso()
            payload["messages_summarized"] = int(payload.get("messages_summarized") or 0) + len(expected)
            self._write_json(self.memory_path, payload)
            self._write_jsonl(self.pending_path, current[len(expected) :])
            self._summary_cache_payload = dict(payload)
            self._summary_cache_signature = self._path_signature(self.memory_path)
            self._summary_cache_initialized = True
            return True

    def status(self) -> dict[str, Any]:
        with self._lock:
            payload = self._summary_payload_locked()
            pending = len(self._read_jsonl(self.pending_path))
            history = len(self._read_jsonl(self.history_path))
        summary = str(payload.get("summary") or "")
        return {
            "history_messages_on_disk": history,
            "pending_messages": pending,
            "summary_chars": len(summary),
            "summary_updated_at": payload.get("updated_at"),
            "messages_summarized": payload.get("messages_summarized") or 0,
            "data_dir": str(self.data_dir),
        }

    # ---------- stable core memory ----------

    def _core_path(self, scope: CoreMemoryScope) -> Path:
        if scope == "takeover":
            return self.data_dir / CORE_MEMORY_TAKEOVER_NAME
        return self.core_memory_path

    def get_core_memory(self, scope: CoreMemoryScope = "local") -> str:
        """Return owner-maintained self-knowledge without mixing in chat summaries.

        The file is deliberately plain Markdown so the owner can edit it with any
        text editor. Reading it on every request also means an external edit is
        visible to the next prompt without restarting Glossa.
        """

        with self._lock:
            try:
                path = self._core_path(scope)
                if scope == "takeover" and not path.exists():
                    path = BASE_DIR / "config" / "takeover_core.md"
                text = path.read_text(encoding="utf-8-sig")
            except OSError:
                return ""
        cleaned, _ = redact_sensitive_text(text)
        return cleaned.strip()[:MAX_CORE_MEMORY_CHARS]

    def set_core_memory(self, content: str, scope: CoreMemoryScope = "local") -> None:
        """Atomically replace the stable core memory.

        This layer is intentionally not touched by history reset, pending-memory
        summarization, or long-term-memory clearing.
        """

        cleaned, _ = redact_sensitive_text(str(content or ""))
        cleaned = cleaned.strip()[:MAX_CORE_MEMORY_CHARS]
        text = cleaned + ("\n" if cleaned else "")
        with self._lock:
            self._atomic_write(self._core_path(scope), text)

    def core_memory_status(self, scope: CoreMemoryScope = "local") -> dict[str, Any]:
        path = self._core_path(scope)
        content = self.get_core_memory(scope)
        try:
            stat = path.stat()
            updated_at = datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(
                timespec="seconds"
            )
        except OSError:
            updated_at = None
        return {
            "chars": len(content),
            "updated_at": updated_at,
            "path": str(path),
            "scope": scope,
            "max_chars": MAX_CORE_MEMORY_CHARS,
        }

    # ---------- low-level helpers (caller holds the lock) ----------

    @staticmethod
    def _path_signature(path: Path) -> tuple[int, int] | None:
        try:
            stat = path.stat()
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    def _summary_payload_locked(self) -> dict[str, Any]:
        """Return cached summary data, refreshing after an external file change."""
        signature = self._path_signature(self.memory_path)
        if self._summary_cache_initialized and signature == self._summary_cache_signature:
            return self._summary_cache_payload

        payload = self._read_json(self.memory_path)
        self._summary_cache_payload = payload
        # Re-stat after the read so a concurrent atomic replacement is noticed
        # on the next call instead of being cached under the old signature.
        final_signature = self._path_signature(self.memory_path)
        self._summary_cache_signature = signature if final_signature != signature else final_signature
        self._summary_cache_initialized = True
        return self._summary_cache_payload

    @staticmethod
    def _read_jsonl(path: Path) -> list[dict[str, str]]:
        if not path.exists():
            return []
        rows: list[dict[str, str]] = []
        try:
            with path.open("r", encoding="utf-8") as stream:
                for line in stream:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        message = _normalize_message(json.loads(line))
                    except json.JSONDecodeError:
                        continue
                    if message:
                        rows.append(message)
        except OSError:
            return []
        return rows

    def _write_jsonl(self, path: Path, messages: Iterable[dict[str, str]]) -> None:
        rows = [message for message in (_normalize_message(m) for m in messages) if message]
        text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
        self._atomic_write(path, text)

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def _write_json(self, path: Path, payload: dict[str, Any]) -> None:
        self._atomic_write(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")

    def _atomic_write(self, path: Path, text: str) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(path)
