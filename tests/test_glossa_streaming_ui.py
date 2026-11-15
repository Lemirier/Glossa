from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

import glossa_desktop


class GlossaStreamingUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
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
        self.window.busy = True
        self.window.active_request_started_at = 42.0

    def tearDown(self):
        self.window.busy = False
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def test_partial_text_is_not_overwritten_by_animation_or_wait_timer(self):
        self.window.apply_stream_event({"type": "text_delta", "delta": "已经生成的正文"})
        self.assertEqual(self.window.bubble_text, "已经生成的正文")

        self.window.tick()
        self.assertEqual(self.window.bubble_text, "已经生成的正文")
        self.assertEqual(self.window.display_text, "已经生成的正文")

        with patch.object(glossa_desktop.QTimer, "singleShot"):
            self.window.update_request_wait_status(42.0)
        self.assertEqual(self.window.bubble_text, "已经生成的正文")

    def test_reset_clears_partial_and_stage_messages_are_explicit(self):
        self.window.apply_stream_event({"type": "text_delta", "delta": "作废的正文"})
        self.window.apply_stream_event({"type": "reset", "reason": "quality_retry"})
        self.assertEqual(self.window.stream_partial_text, "")

        self.window.apply_stream_event(
            {
                "type": "status",
                "phase": "quality_retry",
                "attempt": 2,
                "max_attempts": 2,
            }
        )
        self.assertEqual(self.window.bubble_text, "")
        self.assertEqual(
            self.window.conversation.status_strip.stage_label.text(),
            "完整性检查未通过，重试 2/2",
        )

        # The generic next-attempt status must not instantly erase the useful
        # retry explanation before replacement text arrives.
        self.window.apply_stream_event(
            {
                "type": "status",
                "phase": "attempt_started",
                "message": "medium-test 正在生成…",
            }
        )
        self.assertEqual(self.window.bubble_text, "")
        self.assertEqual(
            self.window.conversation.status_strip.stage_label.text(),
            "完整性检查未通过，重试 2/2",
        )

        self.window.apply_stream_event({"type": "reset", "reason": "fallback"})
        self.window.apply_stream_event(
            {"type": "status", "phase": "fallback", "message": "切换模型…"}
        )
        self.assertEqual(self.window.bubble_text, "")
        self.assertEqual(self.window.conversation.status_strip.stage_label.text(), "切换模型…")

        self.window.apply_stream_event({"type": "reset", "reason": "tool_analysis"})
        self.window.apply_stream_event({"type": "status", "phase": "tool_analysis"})
        self.assertEqual(self.window.bubble_text, "")
        self.assertEqual(
            self.window.conversation.status_strip.stage_label.text(),
            "正在结合屏幕/文件内容分析…",
        )

        self.window.apply_stream_event(
            {"type": "status", "phase": "tool_analysis", "message": "正在整理搜索结果…"}
        )
        self.assertEqual(
            self.window.conversation.status_strip.stage_label.text(),
            "正在整理搜索结果…",
        )


if __name__ == "__main__":
    unittest.main()
