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
        self.window.conversation.set_busy(True)

    def tearDown(self):
        self.window.busy = False
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def test_partial_text_is_not_overwritten_by_animation_or_phrase_timer(self):
        self.window.apply_stream_event({"type": "text_delta", "delta": "已经生成的正文"})
        self.assertEqual(self.window.bubble_text, "已经生成的正文")

        self.window.tick()
        self.assertEqual(self.window.bubble_text, "已经生成的正文")
        self.assertEqual(self.window.display_text, "已经生成的正文")

        strip = self.window.conversation.status_strip
        strip.set_busy(True)
        strip.phrase_timer.timeout.emit()
        self.assertEqual(self.window.bubble_text, "已经生成的正文")

    def test_generation_phrases_rotate_during_stream_and_real_status_takes_precedence(self):
        self.window.show_input()
        strip = self.window.conversation.status_strip
        strip.set_mode_model("normal", "qwen-27b")
        strip.set_busy(True)
        self.assertTrue(strip.phrase_timer.isActive())
        self.assertEqual(strip.phrase_timer.interval(), 3000)
        for phrase in strip.GENERATION_PHRASES:
            self.assertRegex(phrase, r"[^…]……\Z")
        first = strip.voice_label.text()
        self.assertIn(first, strip.GENERATION_PHRASES)
        self.assertEqual(strip.mode_label.text(), "0:00  ·  0 tokens")
        self.window.apply_stream_event({"type": "status", "phase": "attempt_started", "message": "27B 正在生成…"})
        self.window.apply_stream_event({"type": "text_delta", "delta": "正文"})
        self.assertEqual(strip.voice_label.text(), first)
        strip.phrase_timer.timeout.emit()
        self.assertNotEqual(strip.voice_label.text(), first)
        self.assertIn(strip.voice_label.text(), strip.GENERATION_PHRASES)
        self.assertTrue(strip.mode_label.isVisible())
        self.assertTrue(strip.status_divider.isVisible())
        self.assertTrue(strip.stop_button.isVisible())
        self.window.apply_stream_event({"type": "status", "phase": "cancel_too_late", "message": "正在保存回复…"})
        strip.phrase_timer.timeout.emit()
        self.assertEqual(strip.stage_label.text(), "正在保存回复…")
        self.assertTrue(strip.voice_label.isHidden())
        self.assertTrue(strip.mode_label.isHidden())
        self.assertTrue(strip.status_divider.isHidden())
        strip.clear_turn()
        self.assertFalse(strip.phrase_timer.isActive())
        self.assertEqual(strip.stage_label.text(), "")

    def test_mode_clicks_preselect_only_the_next_request_and_late_reply_preserves_selection(self):
        win = self.window
        win.mode_models = {"normal": "Inkling", "serious": "Qwen-A", "casual": "Qwen-B"}
        win.turn.mode, win.turn.model, win.turn.request_id = "normal", "Inkling", "old"
        with patch.object(win, "_start_worker") as workers:
            win.toggle_serious_mode()
            win.toggle_serious_mode()
            self.assertEqual(win.mode, "casual")
            self.assertEqual(win.turn.request_id, "old")
            self.assertEqual(win.turn.mode, "normal")
            workers.assert_called_once()
            win.apply_mode_result({"generation": win._async_generations["mode"],
                                   "mode": "serious", "selected": "serious", "ok": True})
            self.assertEqual(workers.call_count, 2)
            win.apply_mode_result({"generation": win._async_generations["mode"], "mode": "casual",
                                   "selected": "casual", "current_model": "Qwen-B", "ok": True})
            win.apply_reply({"ok": True, "request_id": "old", "reply": "第一答", "mode": "normal", "used_model": "Inkling"})
            self.assertEqual((win.mode, win.current_model_name), ("casual", "Qwen-B"))
            self.assertEqual(win.conversation.status_strip._model, "Inkling")
            win.reasoning_control.slider.setValue(0)
            win.send_payload({"message": "第二问"})
            send_worker = workers.call_args.args[0]
            self.assertEqual((win.turn.mode, win.turn.model), ("casual", "Qwen-B"))
            win.toggle_serious_mode()
            with patch.object(glossa_desktop.requests, "post", side_effect=glossa_desktop.requests.ConnectionError) as post:
                send_worker()
                body = post.call_args.kwargs["json"]
            self.assertEqual((body["mode"], body["reasoning_effort"]), ("casual", "low"))

    def test_generation_counters_follow_the_current_request_through_phrase_changes(self):
        self.window.active_request_id = "current"
        strip = self.window.conversation.status_strip
        strip.set_elapsed(12)
        self.window.apply_stream_event({"type": "token_usage", "request_id": "current", "output_tokens": 67})
        strip.phrase_timer.timeout.emit()
        self.assertIn(strip.voice_label.text(), strip.GENERATION_PHRASES)
        self.assertEqual(strip.mode_label.text(), "0:12  ·  67 tokens")
        self.window.apply_stream_event({"type": "token_usage", "request_id": "old", "output_tokens": 999})
        self.assertEqual(strip.mode_label.text(), "0:12  ·  67 tokens")
        self.window.apply_stream_event({"type": "token_usage", "request_id": "current", "output_tokens": 70, "estimated": True})
        self.assertEqual(strip.mode_label.text(), "0:12  ·  约 70 tokens")
        strip.clear_turn()
        strip.set_busy(True)
        self.assertEqual(strip.mode_label.text(), "0:00  ·  0 tokens")
        self.assertIn(strip.voice_label.text(), strip.GENERATION_PHRASES)

    def test_completed_turn_displays_elapsed_and_final_token_count(self):
        self.window.show_input()
        strip = self.window.conversation.status_strip
        self.window.apply_stream_event({"type": "token_usage", "output_tokens": 500, "estimated": True})
        self.window.apply_stream_event({"type": "token_usage", "output_tokens": 12345})
        self.window.apply_reply({"ok": True, "reply": "写完了", "latency_ms": 223000})
        self.assertTrue(strip.mode_label.isVisible())
        self.assertEqual(strip.mode_label.text(), "3:43  ·  12345 tokens")
        self.assertIn(strip.voice_label.text(), strip.COMPLETION_PHRASES)
        strip.set_overflow(True)
        strip.set_evidence([{"label": "长来源名称" * 10} for _ in range(3)])
        self.app.processEvents()
        self.assertGreater(strip.evidence_host.y(), strip.mode_label.geometry().bottom())
        self.assertGreater(strip.evidence_host.y(), strip.voice_label.geometry().bottom())
        self.assertGreater(strip.voice_label.x(), strip.mode_label.geometry().right())
        self.assertGreater(strip.expand_button.x(), strip.voice_label.geometry().right())
        self.assertLess(strip.expand_button.geometry().right(), strip.width())
        strip.clear_turn()
        self.assertTrue(strip.mode_label.isHidden())
        self.assertTrue(strip.voice_label.isHidden())
        self.assertTrue(strip.status_divider.isHidden())
        self.assertNotIn("12345", strip.mode_label.text())

    def test_takeover_shows_this_turn_cost_and_drops_it_on_mode_exit(self):
        win = self.window
        win.set_mode_visual("takeover")
        win.turn.mode = "takeover"
        strip = win.conversation.status_strip
        win.apply_stream_event({"type": "token_usage", "output_tokens": 512})
        win.apply_reply({"ok": True, "mode": "takeover", "reply": "写完了", "estimated_cost_usd": "0.01258"})
        self.assertTrue(strip.mode_label.text().endswith("512 tokens  ·  约 0.01258 美元"))
        self.assertIn(strip.voice_label.text(), strip.SOVEREIGN_COMPLETION_PHRASES)
        win.set_mode_visual("normal")
        self.assertNotIn("美元", strip.mode_label.text())
        win.set_mode_visual("takeover")
        self.assertNotIn("美元", strip.mode_label.text())
        strip.clear_turn()
        strip.set_output_tokens(7, True)
        strip.finish_timing(1, completed=False)
        self.assertNotIn("美元", strip.mode_label.text())
        strip.finish_timing(1, completed=True)
        self.assertIn("约 7 tokens", strip.mode_label.text())
        self.assertNotIn("美元", strip.mode_label.text())

    def test_completion_distinguishes_estimated_zero_unknown_and_incomplete_counts(self):
        strip = self.window.conversation.status_strip
        for count, estimated, completed, expected in (
            (7, True, True, "0:00  ·  约 7 tokens"),
            (1, False, True, "0:00  ·  1 token"),
            (0, False, True, "0:00  ·  0 tokens"),
            (None, False, True, ""),
            (7, False, False, ""),
        ):
            with self.subTest(count=count, completed=completed):
                strip.clear_turn()
                if count is not None:
                    strip.set_output_tokens(count, estimated)
                with patch("glossa_frontend.random.choice", return_value=strip.COMPLETION_PHRASES[0]):
                    strip.finish_timing(0, completed=completed)
                self.assertEqual(strip.mode_label.text(), expected)
                self.assertEqual(strip.voice_label.text(), "累死我了。" if expected else "")
                self.assertEqual(strip.has_active_content(), bool(expected))

    def test_all_completion_phrases_show_turn_usage_and_are_chosen_once_per_turn(self):
        strip = self.window.conversation.status_strip
        phrases = strip.COMPLETION_PHRASES
        self.assertEqual(len(phrases), 26)
        self.assertEqual(len(set(phrases)), 26)
        self.assertIn("下次谁再说「显然」，就让谁来算。", phrases)
        with patch("glossa_frontend.random.choice", side_effect=phrases) as choose:
            for index, phrase in enumerate(phrases):
                strip.clear_turn()
                count = 80400 + index
                strip.set_output_tokens(count, False)
                self.assertNotRegex(phrase, r"token|\{count\}|\d")
                strip.finish_timing(12, completed=True)
                expected = f"0:12  ·  {count} tokens"
                self.assertEqual(strip.voice_label.text(), phrase)
                self.assertEqual(strip.mode_label.text(), expected)
                strip.set_body_state(True, True)
                strip.set_overflow(True)
                strip.finish_timing(12, completed=True)
                self.assertEqual(strip.mode_label.text(), expected)
                self.assertEqual(strip.voice_label.text(), phrase)
                self.assertEqual(choose.call_count, index + 1)
                choose.assert_called_with(phrases)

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

        self.window.apply_stream_event(
            {
                "type": "status",
                "phase": "attempt_started",
                "message": "medium-test 正在生成…",
            }
        )
        self.assertEqual(self.window.bubble_text, "")
        strip = self.window.conversation.status_strip
        self.assertEqual(strip.stage_label.text(), "正在准备本轮请求…")
        for phase, message in [("gpu_wait", "正在等待本地显卡…"), ("model_load", "正在载入模型…"),
                               ("context_read", "正在读取本对话上下文…")]:
            self.window.apply_stream_event({"type": "status", "phase": phase, "message": message})
            strip.phrase_timer.timeout.emit()
            self.assertEqual(strip.stage_label.text(), message)
        self.window.apply_stream_event({"type": "status", "phase": "generating"})
        self.assertIn(strip.voice_label.text(), strip.GENERATION_PHRASES)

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
