from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication
import glossa_desktop
from turn_store import TurnStore
from tests.test_glossa_attachments_ui import FakeStreamResponse


class TemporarySessionUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.base = Path(self.directory.name)
        with patch.object(glossa_desktop.GlossaWindow, 'refresh_mode_async'), \
             patch.object(glossa_desktop.GlossaWindow, 'refresh_vision_mode_async'), \
             patch.object(glossa_desktop.GlossaWindow, 'refresh_health_async'), \
             patch.object(glossa_desktop.GlobalHotkey, 'enable', return_value=False):
            self.window = glossa_desktop.GlossaWindow()
        for name in ('frame_timer', 'health_timer', 'elapsed_timer'):
            getattr(self.window, name).stop()
        self.window.turn_store = TurnStore(self.base)
        self.window.turn_store.append_turn(request_id='ordinary', user_text='ordinary user', assistant_text='ordinary reply')
        self.baseline = self.window.turn_store.path.read_bytes()
        self.window.show()
        self.window.show_input()
        self.app.processEvents()

    def tearDown(self):
        self.window.shutting_down = True
        for thread in tuple(self.window._workers):
            thread.join(2)
        self.window.global_hotkey.close()
        self.window.code_workspace.hide()
        self.window.hide()
        self.window.deleteLater()
        self.app.processEvents()
        self.directory.cleanup()

    def enter(self):
        self.window.apply_session_result({'ok': True, 'temporary': True, 'session_id': 'private-ui', '_session_action': 'enter'})
        self.app.processEvents()

    def test_explicit_exit_is_available_during_generation_and_restores_normal_draft(self):
        window = self.window
        normal_store = window.turn_store
        window.entry.setText('ordinary draft')
        window.set_bubble('ordinary reply')
        window.code_workspace.set_workspace({'kind': 'code', 'title': 'normal.py', 'language': 'python', 'content': 'print("ordinary")'})
        window.code_workspace.hide()
        self.enter()
        self.assertTrue(window.turn_store.memory_only)
        self.assertIn('不保存记录与日志', window.conversation.session_label.text())
        self.assertEqual(window.conversation.session_button.text(), '退出临时会话')
        self.assertTrue(window.conversation.session_button.isVisible())
        self.assertEqual(window.entry.text(), '')
        window.entry.setText('PRIVATE-SENTINEL-draft')
        window.set_bubble('PRIVATE-SENTINEL-reply')
        window.turn_store.append_turn(request_id='private', user_text='PRIVATE-SENTINEL', assistant_text='PRIVATE-SENTINEL-answer')
        window.busy = True
        window.conversation.set_busy(True)
        self.assertTrue(window.conversation.session_button.isEnabled())
        with patch.object(window, '_request_session_change') as request:
            window.conversation.session_button.click()
            request.assert_called_once_with('exit')
        self.assertEqual(window.entry.text(), '')
        self.assertEqual(window.turn_store.status()['turns_in_memory'], 0)
        self.assertEqual(window.bubble_text, '')
        window.apply_session_result({'ok': True, 'temporary': False, '_session_action': 'exit'})
        self.assertFalse(window.temporary_mode)
        self.assertIs(window.turn_store, normal_store)
        self.assertEqual(window.entry.text(), 'ordinary draft')
        self.assertEqual(window.bubble_text, 'ordinary reply')
        self.assertEqual(window.code_workspace.editor.toPlainText(), 'print("ordinary")')
        self.assertEqual(window.turn_store.path.read_bytes(), self.baseline)

    def test_late_private_reply_and_old_health_status_cannot_write_or_reenter(self):
        self.enter()
        epoch = self.window._chat_generation
        self.window.apply_session_result({'ok': True, 'temporary': False, '_session_action': 'exit'})
        self.window.apply_reply({'ok': True, 'reply': 'PRIVATE-SENTINEL-late', '_chat_generation': epoch, '_private_delivery': True, 'session_id': 'private-ui'})
        self.window.apply_session_result({'ok': True, 'temporary': True, 'session_id': 'private-ui', '_expected_chat_generation': epoch})
        self.assertFalse(self.window.temporary_mode)
        self.assertNotIn('PRIVATE-SENTINEL', self.window.bubble_text)
        self.assertEqual(self.window.turn_store.path.read_bytes(), self.baseline)

    def test_failed_exit_stays_private_and_memory_edits_are_blocked(self):
        self.enter()
        with patch('glossa_desktop.requests.put') as put, patch('glossa_desktop.requests.delete') as delete:
            self.window.save_memory_async('PRIVATE-SENTINEL')
            self.window.save_core_memory_async('PRIVATE-SENTINEL')
            self.window.clear_memory_async()
            put.assert_not_called()
            delete.assert_not_called()
        self.window.apply_session_result({'ok': False, '_session_action': 'exit', 'message': 'retry'})
        self.assertTrue(self.window.temporary_mode)
        self.assertEqual(self.window.temporary_session_id, 'private-ui')
        self.assertTrue(self.window.conversation.session_button.isEnabled())
        self.assertEqual(self.window.conversation.session_button.text(), '退出临时会话')

    def test_private_send_carries_session_nonce_and_never_writes_normal_ledger(self):
        self.enter()
        response = FakeStreamResponse({'ok': True, 'reply': 'PRIVATE-SENTINEL-answer', 'temporary': True, 'session_id': 'private-ui', 'mode': 'normal', 'used_model': 'test-model', 'workspace': {}})
        with patch('glossa_desktop.requests.post', return_value=response) as post:
            self.window.entry.setText('PRIVATE-SENTINEL-user')
            self.window.send_message()
            deadline = time.monotonic() + 2
            while self.window.busy and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.005)
            self.app.processEvents()
            self.assertFalse(self.window.busy)
            self.assertEqual(post.call_args.kwargs['json']['session_id'], 'private-ui')
        self.assertEqual(self.window.turn_store.status()['turns_in_memory'], 1)
        self.assertEqual((self.base / 'turn_ledger.jsonl').read_bytes(), self.baseline)
        self.window.apply_session_result({'ok': True, 'temporary': False, '_session_action': 'exit'})
        self.assertEqual((self.base / 'turn_ledger.jsonl').read_bytes(), self.baseline)


if __name__ == '__main__':
    unittest.main()
