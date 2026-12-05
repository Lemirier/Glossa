from __future__ import annotations

import threading
from collections import deque
from contextlib import contextmanager
from datetime import datetime

from console_store import ConsoleStore, ConversationError
from conversation_context import ConversationContext
from rolling_context import Checkpoint
from usage_tracking import configure_sink, usage_scope


class ConsoleRuntime:
    def __init__(self, backend):
        self.backend = backend
        self._guard = threading.RLock()
        self._stores = {}
        self._locks = {}
        self._contexts = {}
        self._temporary_chat = threading.Lock()
        store = self.store()
        backend.history.clear()
        backend.history.extend(store.get(store.active_id())["context"])
        configure_sink(lambda row: self.store().add_usage(row))

    def store(self):
        path = self.backend.memory_store.data_dir.resolve()
        with self._guard:
            if path not in self._stores:
                self._stores[path] = ConsoleStore(path)
            return self._stores[path]

    def _key(self, cid):
        return (self.backend.memory_store.data_dir.resolve(), cid)

    @staticmethod
    def _checkpoint(store, conversation, retained):
        saved = Checkpoint(**store.load_checkpoint(conversation["id"]))
        return saved.for_history(conversation["context"], retained)

    def busy(self, cid):
        with self._guard:
            lock = self._locks.get(self._key(cid))
            return lock is not None and lock.locked()

    @contextmanager
    def request_scope(self, req):
        b = self.backend
        if req.session_id:
            if not self._temporary_chat.acquire(blocking=False):
                raise ConversationError("这段临时对话正在生成回复，请稍后再试。")
            try:
                with usage_scope(private=True):
                    yield
            finally:
                self._temporary_chat.release()
            return
        store = self.store()
        with self._guard:
            cid = req.conversation_id or store.active_id()
            conversation = store.get(cid)
            if conversation["archived"]:
                raise ConversationError("这段对话已归档，请先恢复再继续。")
            key = self._key(cid)
            lock = self._locks.setdefault(key, threading.Lock())
            if not lock.acquire(blocking=False):
                raise ConversationError("这段对话正在生成回复，请稍后再试。")
            if cid == store.active_id():
                chat_history = b.history
                context = b.conversation_context
            else:
                chat_history = deque(conversation["context"], maxlen=b.HISTORY_TURN_LIMIT * 2 or None)
                context = self._contexts.setdefault(key, ConversationContext())
        bindings = [
            (b._BOUND_HISTORY, b._BOUND_HISTORY.set(chat_history)),
            (b._BOUND_CONTEXT, b._BOUND_CONTEXT.set(context)),
            (b._BOUND_MODE, b._BOUND_MODE.set(req.mode or b.current_mode)),
            (b._CONSOLE_REQUEST, b._CONSOLE_REQUEST.set({"id": cid, "request_id": req.request_id, "memory_enabled": bool(conversation["memory_enabled"]), "store": store})),
        ]
        try:
            retained = list(chat_history)
            context.sync(retained)
            context.checkpoint = self._checkpoint(store, conversation, retained)
            try:
                with usage_scope(cid, req.request_id):
                    yield
            finally:
                store.save_context(cid, chat_history, context.checkpoint)
        finally:
            for variable, token in reversed(bindings):
                variable.reset(token)
            lock.release()

    def activate(self, cid, *, save_previous=True):
        b = self.backend
        with self._guard:
            if b.temporary_sessions.session_id or b.REQUEST_CANCELLATIONS.active_count or any(lock.locked() for key, lock in self._locks.items() if key[0] == b.memory_store.data_dir.resolve()):
                raise ConversationError("请先结束当前生成或退出临时会话，再切换桌面对话。")
            store = self.store()
            conversation = store.get(cid)
            old = store.active_id()
            self._contexts[self._key(old)] = b.conversation_context
            if save_previous:
                # The first action after restarting can be a conversation switch.
                retained = list(b.history)
                store.save_context(old, retained, self._checkpoint(store, store.get(old), retained))
            store.activate(cid)
            b.history = deque(conversation["context"], maxlen=b.HISTORY_TURN_LIMIT * 2 or None)
            b.conversation_context = self._contexts.setdefault(self._key(cid), ConversationContext())
            b.memory_store.save_history(b.history)
            return store.get(cid)

    def edit(self, cid, changes):
        with self._guard:
            if self.busy(cid):
                raise ConversationError("这段对话正在生成回复，暂时不能修改。")
            if changes.get("archived") and cid == self.store().active_id():
                raise ConversationError("这是桌面正在使用的对话，请先切换桌面对话再归档。")
            return self.store().update(cid, changes)

    def start_new(self):
        b = self.backend
        with self._guard:
            scope = b._CONSOLE_REQUEST.get()
            own_request = b.current_cancellation_token() is not None
            store = self.store()
            old = scope["id"] if scope else store.active_id()
            if b.REQUEST_CANCELLATIONS.active_count > int(own_request) or any(
                lock.locked() and not (scope and key == self._key(old))
                for key, lock in self._locks.items() if key[0] == b.memory_store.data_dir.resolve()
            ):
                raise ConversationError("请先结束当前生成，再另开对话。")
            old_history = list(b._current_history())
            previous = store.get(old)
            contribute_memory = bool(previous["memory_enabled"])
            switch_desktop = old == store.active_id()
            with b.request_commit_gate():
                created = store.create_successor(old, old_history, "新对话 " + datetime.now().strftime("%m-%d %H:%M:%S"),
                                                 activate=switch_desktop, checkpoint=self._checkpoint(store, previous, old_history))
                self._contexts[self._key(old)] = b._current_context()
                if switch_desktop:
                    b.history = deque(maxlen=b.HISTORY_TURN_LIMIT * 2 or None)
                    b.conversation_context = ConversationContext()
                    self._contexts[self._key(created["id"])] = b.conversation_context
                    b.memory_store.save_history([])
                if contribute_memory:
                    b.memory_store.append_pending(old_history)
            if contribute_memory:
                b.maybe_summarize_async()
            return {"new_conversation": True, "conversation_id": created["id"], "conversation_title": created["title"], "previous_conversation_id": old}
