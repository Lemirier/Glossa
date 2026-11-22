from __future__ import annotations

import json
import tempfile
import time
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import patch

import requests
from fastapi.testclient import TestClient
from PySide6.QtWidgets import QApplication, QPushButton

import main
import glossa_desktop
from conversation_context import ConversationContext
from memory_store import MemoryStore
from temporary_session import TemporarySessions
from tests.test_glossa_attachments_ui import FakeStreamResponse


class NewDialogueUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        for name, value in (("memory_store", MemoryStore(Path(directory.name))), ("history", deque()), ("conversation_context", ConversationContext()), ("temporary_sessions", TemporarySessions()), ("current_mode", "normal")):
            p = patch.object(main, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.client = TestClient(main.app, base_url="http://127.0.0.1:8765")
        self.addCleanup(self.client.close)
        self.store = main.console_runtime.store()
        self.old = self.store.active_id()
        main.history.extend([{"role": "user", "content": "旧问题"}, {"role": "assistant", "content": "旧回答"}])
        self.store.append_turn(self.old, "old-turn", "旧问题", "旧回答")
        self.store.save_context(self.old, main.history)
        with patch.object(glossa_desktop.GlossaWindow, "refresh_mode_async"), patch.object(glossa_desktop.GlossaWindow, "refresh_vision_mode_async"), patch.object(glossa_desktop.GlossaWindow, "refresh_health_async"), patch.object(glossa_desktop.GlobalHotkey, "enable", return_value=False):
            self.window = glossa_desktop.GlossaWindow()
        for name in ("frame_timer", "health_timer", "elapsed_timer"):
            getattr(self.window, name).stop()
        self.window.show()
        self.window.show_input()
        self.window.apply_session_result({"ok": True, "temporary": False, "conversation_id": self.old, "conversation_title": "原对话"})
        self.window.entry.setText("原来的草稿")
        self.window.set_bubble("原对话回复")
        self.window.code_workspace.set_workspace({"kind": "code", "title": "old.py", "language": "python", "content": "print('keep')"})

    def tearDown(self):
        self.window.shutting_down = True
        for thread in tuple(self.window._workers):
            thread.join(2)
        self.window.global_hotkey.close()
        self.window.hide()
        self.window.code_workspace.hide()
        self.window.deleteLater()
        self.app.processEvents()

    def click_new(self):
        panel = glossa_desktop.GlossaContextPanel(self.window)
        button = next(button for button in panel.findChildren(QPushButton) if button.text() == "另开一则对话")
        button.click()
        deadline = time.monotonic() + 5
        while self.window.busy and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.01)
        self.app.processEvents()
        self.assertFalse(self.window.busy)

    def test_real_menu_button_uses_stream_and_switches_saved_conversation(self):
        paths = []
        def send(url, **kwargs):
            paths.append(url)
            response = self.client.post("/chat/stream", json=kwargs["json"], headers=kwargs["headers"])
            result = [json.loads(line) for line in response.text.splitlines()][-1]["result"]
            return FakeStreamResponse(result)
        with patch.object(glossa_desktop.requests, "post", side_effect=send), patch.object(self.window, "persist_turn_record") as persist:
            self.click_new()
        self.assertEqual(paths, [glossa_desktop.API_STREAM_URL])
        new = self.store.active_id()
        self.assertNotEqual(new, self.old)
        self.assertEqual(self.window.active_conversation_id, new)
        self.assertIn("新对话", self.window.conversation.windowTitle())
        self.assertFalse(self.window.conversation.session_bar.isVisible())
        self.assertIn("已另开", self.window.bubble_text)
        self.assertIn("原对话已保留", self.window.conversation.status_strip.stage_label.text())
        self.assertEqual(self.window.entry.text(), "")
        self.assertEqual(self.store.messages(new)["items"], [])
        self.assertEqual(len(self.store.get(self.old)["context"]), 2)
        self.assertEqual(len(self.store.messages(self.old)["items"]), 2)
        persist.assert_not_called()

    def test_connection_failure_preserves_old_conversation_draft_and_workspace(self):
        with patch.object(glossa_desktop.requests, "post", side_effect=requests.ConnectionError):
            self.click_new()
        self.assertEqual(self.store.active_id(), self.old)
        self.assertEqual(len(self.store.list()), 1)
        self.assertEqual(self.window.entry.text(), "原来的草稿")
        self.assertEqual(self.window.code_workspace.editor.toPlainText(), "print('keep')")

    def test_health_switch_updates_identity_and_clears_stale_reply(self):
        self.window.apply_session_result({"ok": True, "temporary": False, "conversation_id": "different", "conversation_title": "控制台切换的对话"})
        self.assertEqual(self.window.bubble_text, "")
        self.assertIn("控制台切换的对话", self.window.conversation.windowTitle())
        self.assertFalse(self.window.conversation.session_bar.isVisible())


if __name__ == "__main__":
    unittest.main()
