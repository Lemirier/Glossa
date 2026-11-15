from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import requests
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

import glossa_desktop


class FakeStreamResponse:
    def __init__(self, result: dict):
        event = {"type": "result", "result": result}
        self.lines = [json.dumps(event, ensure_ascii=False).encode("utf-8")]
        self.closed = False

    def raise_for_status(self):
        return None

    def iter_lines(self, decode_unicode: bool = False):
        return iter(self.lines)

    def close(self):
        self.closed = True


class GlossaAttachmentsUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="glossa-attachment-ui-")
        self.base = Path(self.temp_dir.name)
        self.first = self.base / "first.txt"
        self.second = self.base / "second.md"
        self.first.write_text("first attachment", encoding="utf-8")
        self.second.write_text("second attachment", encoding="utf-8")

        with (
            patch.object(glossa_desktop.GlossaWindow, "refresh_mode_async"),
            patch.object(glossa_desktop.GlossaWindow, "refresh_vision_mode_async"),
            patch.object(glossa_desktop.GlossaWindow, "refresh_health_async"),
            patch.object(glossa_desktop.GlobalHotkey, "enable", return_value=False),
        ):
            self.window = glossa_desktop.GlossaWindow()
        self.window.frame_timer.stop()
        self.window.health_timer.stop()
        self.window.elapsed_timer.stop()
        # Child ``isVisible()`` state depends on the top-level window being
        # shown.  The real desktop client is visible, so mirror that condition
        # even under Qt's offscreen platform plugin.
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.busy = False
        self.window.frame_timer.stop()
        self.window.health_timer.stop()
        self.window.elapsed_timer.stop()
        self.window.global_hotkey.close()
        self.window.code_workspace.hide()
        self.window.hide()
        self.window.deleteLater()
        self.app.processEvents()
        self.temp_dir.cleanup()

    def wait_until_idle(self, timeout: float = 2.0):
        deadline = time.monotonic() + timeout
        while self.window.busy and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.005)
        self.app.processEvents()
        self.assertFalse(self.window.busy, "attachment request did not finish")

    def test_followup_sources_and_failed_steps_are_visible_without_source_bodies(self):
        data = {"tool": "web_search", "query": "项目", "results": [{"url": "https://example.com/manual"}], "tool_steps": [
            {"tool": "web_search", "ok": True},
            {"tool": "web_fetch", "ok": True, "url": "https://example.com/manual", "title": "官方原文"},
            {"tool": "file_read", "ok": False, "error": "not_found"},
        ]}
        evidence = self.window.build_turn_evidence(data)
        self.assertEqual(len(evidence), 3)
        self.assertTrue(any(item.get("url") == "https://example.com/manual" for item in evidence))
        self.assertTrue(any(item.get("detail") == "not_found" for item in evidence))
        self.assertFalse(any("content" in item or "context" in item for item in evidence))

    @staticmethod
    def completed_result(**overrides) -> dict:
        result = {
            "ok": True,
            "reply": "附件已经处理。",
            "emotion": "happy",
            "mode": "normal",
            "used_model": "test-model",
            "workspace": {},
        }
        result.update(overrides)
        return result

    def attachment_chip_count(self) -> int:
        return sum(
            self.window.attachment_layout.itemAt(index).widget() is not None
            for index in range(self.window.attachment_layout.count())
        )

    def test_add_deduplicate_and_remove_attachments(self):
        self.window.add_attachment_paths(
            [str(self.first), str(self.first), str(self.second)]
        )

        self.assertEqual(
            self.window.attachment_paths,
            [self.first.resolve(), self.second.resolve()],
        )
        self.assertEqual(self.attachment_chip_count(), 2)
        self.assertTrue(self.window.attachment_bar.isVisible())
        self.assertTrue(self.window.send_btn.isEnabled())

        self.window.remove_attachment(self.first.resolve())

        self.assertEqual(self.window.attachment_paths, [self.second.resolve()])
        self.assertEqual(self.attachment_chip_count(), 1)

    def test_attachment_only_sends_structured_payload_and_success_clears_draft(self):
        self.window.add_attachment_paths([str(self.first)])
        response = FakeStreamResponse(self.completed_result())

        with patch.object(
            glossa_desktop.requests,
            "post",
            return_value=response,
        ) as post:
            self.window.send_message()
            self.wait_until_idle()

        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["message"], "")
        self.assertEqual(
            payload["attachments"],
            [{"path": str(self.first.resolve())}],
        )
        self.assertEqual(self.window.entry.text(), "")
        self.assertEqual(self.window.attachment_paths, [])
        self.assertIsNone(self.window.inflight_draft)
        self.assertTrue(self.window.entry.isVisible())
        self.assertEqual(self.window.ui_state.value, "conversation")
        self.assertFalse(self.window.attachment_bar.isVisible())
        self.assertTrue(response.closed)

    def test_connection_failure_restores_message_and_attachments(self):
        self.window.add_attachment_paths([str(self.first)])
        self.window.entry.setText("请分析这个附件")

        with patch.object(
            glossa_desktop.requests,
            "post",
            side_effect=requests.exceptions.ConnectionError("offline"),
        ):
            self.window.send_message()
            self.wait_until_idle()

        self.assertEqual(self.window.entry.text(), "请分析这个附件")
        self.assertEqual(self.window.attachment_paths, [self.first.resolve()])
        self.assertTrue(self.window.entry.isVisible())
        self.assertTrue(self.window.attachment_bar.isVisible())
        self.assertTrue(self.window.send_btn.isEnabled())
        self.assertIsNone(self.window.inflight_draft)

    def test_attachment_validation_failure_restores_draft(self):
        self.window.add_attachment_paths([str(self.first), str(self.second)])
        self.window.entry.setText("比较这两个文件")
        response = FakeStreamResponse(
            self.completed_result(
                ok=False,
                reply="附件无法读取，请重新选择。",
                emotion="annoyed",
                error="attachment_validation_failed",
            )
        )

        with patch.object(glossa_desktop.requests, "post", return_value=response):
            self.window.send_message()
            self.wait_until_idle()

        self.assertEqual(self.window.entry.text(), "比较这两个文件")
        self.assertEqual(
            self.window.attachment_paths,
            [self.first.resolve(), self.second.resolve()],
        )
        self.assertTrue(self.window.entry.isVisible())
        self.assertTrue(self.window.attachment_bar.isVisible())
        self.assertIsNone(self.window.inflight_draft)

    def test_escape_hides_input_without_discarding_draft(self):
        self.window.add_attachment_paths([str(self.first)])
        self.window.entry.setText("稍后再发送")
        event = QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier)

        self.window.keyPressEvent(event)
        deadline = time.monotonic() + 0.25
        while time.monotonic() < deadline:
            self.window.tick()
            self.app.processEvents()

        self.assertTrue(event.isAccepted())
        self.assertFalse(self.window.entry.isVisible())
        self.assertFalse(self.window.attachment_bar.isVisible())
        self.assertEqual(self.window.entry.text(), "稍后再发送")
        self.assertEqual(self.window.attachment_paths, [self.first.resolve()])

        self.window.show_input()
        self.assertTrue(self.window.entry.isVisible())
        self.assertTrue(self.window.attachment_bar.isVisible())
        self.assertEqual(self.window.entry.text(), "稍后再发送")
        self.assertEqual(self.window.attachment_paths, [self.first.resolve()])

    def test_stream_attachment_stage_messages_are_explicit(self):
        self.window.busy = True

        self.window.apply_stream_event(
            {"type": "status", "phase": "attachment_loading"}
        )
        self.assertEqual(self.window.bubble_text, "")
        self.assertEqual(self.window.conversation.status_strip.stage_label.text(), "正在安全读取附件…")

        self.window.apply_stream_event(
            {"type": "status", "phase": "attachment_ready"}
        )
        self.assertEqual(self.window.bubble_text, "")
        self.assertEqual(self.window.conversation.status_strip.stage_label.text(), "正在结合附件内容回答…")

        self.window.apply_stream_event(
            {
                "type": "status",
                "phase": "attachment_loading",
                "message": "正在读取 2 个附件…",
            }
        )
        self.assertEqual(self.window.bubble_text, "")
        self.assertEqual(self.window.conversation.status_strip.stage_label.text(), "正在读取 2 个附件…")


if __name__ == "__main__":
    unittest.main()
