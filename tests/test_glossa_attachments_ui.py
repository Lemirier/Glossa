from __future__ import annotations

import base64
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import requests
from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, QRect, QSize, Qt, QUrl
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent, QImage, QKeyEvent, QPixmap, QScreen
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

import glossa_desktop
from attachments import AttachmentPolicyError, ClipboardImage
from glossa_snipper import ScreenSnipperOverlay, ScreenTile, crop_selection, image_to_clipboard


class SnipCropTests(unittest.TestCase):
    def test_fractional_pointer_at_last_physical_pixel_stays_on_scaled_screen(self):
        overlay = ScreenSnipperOverlay(1, "carbon")
        surface = Mock()
        surface.geometry.return_value = QRect(-1920, 0, 960, 540)
        surface.tile = ScreenTile(QRect(-1920, 0, 1920, 1080), QImage())
        overlay.surfaces.append(surface)
        self.assertEqual(overlay.desktop_point(QPointF(-960.5, 12.5)), QPoint(-1, 25))

    def test_negative_origin_mixed_density_and_exact_pixel_selection(self):
        left = QImage(4, 4, QImage.Format_RGB32)
        left.fill(Qt.red)
        right = QImage(8, 8, QImage.Format_RGB32)
        right.fill(Qt.green)
        right.setPixelColor(1, 3, QColor("blue"))
        tiles = (ScreenTile(QRect(-4, -1, 4, 4), left), ScreenTile(QRect(0, -1, 4, 4), right))
        image = crop_selection(tiles, QRect(-2, 0, 4, 2))
        self.assertEqual(image.size(), QSize(8, 4))
        self.assertEqual(image.pixelColor(3, 2), QColor("red"))
        self.assertEqual(image.pixelColor(4, 1), QColor(Qt.green))
        self.assertEqual(image.pixelColor(5, 1), QColor("blue"))
        shot = image_to_clipboard(image, 7)
        self.assertIsInstance(shot, ClipboardImage)
        self.assertEqual(shot.name, "截图-7.png")
        self.assertEqual(QImage.fromData(shot.png).convertToFormat(image.format()), image)
        self.assertEqual(crop_selection(tiles, QRect(-10, -8, 8, 8)).size(), QSize(2, 1))
        self.assertTrue(crop_selection(tiles, QRect(15, 10, 2, 3)).isNull())
        with self.assertRaises(AttachmentPolicyError):
            image_to_clipboard(QImage(), 1)
        with patch("glossa_snipper.MAX_IMAGE_PIXELS", 3), self.assertRaises(AttachmentPolicyError):
            crop_selection(tiles, QRect(0, 0, 4, 2))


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

    def test_ctrl_v_pastes_screenshot_as_attachment_and_preserves_text_and_pixels(self):
        self.window.show_input()
        editor = self.window.entry
        clipboard = self.app.clipboard()
        self.addCleanup(clipboard.clear)
        image = QImage(9, 5, QImage.Format.Format_ARGB32)
        image.fill(QColor(17, 51, 85, 170))
        editor.setText("看看这张图")
        clipboard.setImage(image)
        self.assertTrue(editor.canPaste())
        QTest.keyClick(editor, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(editor.text(), "看看这张图")
        shot, = self.window.attachment_paths
        self.assertEqual(self.attachment_chip_count(), 1)
        self.assertTrue(self.window.send_btn.isEnabled())
        mime = QMimeData()
        mime.setData("image/png", shot.png)
        clipboard.setMimeData(mime)
        menu = editor.createStandardContextMenu()
        paste = next(action for action in menu.actions() if action.objectName() == "edit-paste")
        self.assertTrue(paste.isEnabled())
        paste.trigger()
        self.assertEqual(self.attachment_chip_count(), 2)
        self.window.remove_attachment(self.window.attachment_paths[-1])
        clipboard.setText("，谢谢")
        QTest.keyClick(editor, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        with patch.object(glossa_desktop.requests, "post", return_value=FakeStreamResponse(self.completed_result())) as post:
            self.window.send_message()
            self.wait_until_idle()
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["message"], "看看这张图，谢谢")
        sent, = payload["attachments"]
        self.assertNotIn("path", sent)
        decoded = QImage.fromData(base64.b64decode(sent["png_base64"]))
        self.assertEqual(decoded.size(), image.size())
        self.assertEqual(decoded.pixelColor(0, 0), image.pixelColor(0, 0))
        self.assertEqual(self.window.attachment_paths, [])

    def test_snip_command_and_context_menu_share_memory_only_attachment_pipeline(self):
        window = self.window
        window.show_input()
        self.app.processEvents()
        original = QImage(self.app.primaryScreen().size(), QImage.Format_RGB32)
        original.fill(QColor("#406184"))
        original.setPixelColor(22, 18, QColor("red"))
        with patch.object(QScreen, "grabWindow", return_value=QPixmap.fromImage(original)):
            window.entry.setText("/snip")
            QTest.keyClick(window.entry, Qt.Key_Return)
            overlay = window._snipper
            self.assertIsNotNone(overlay)
            overlay.start()
            surface, = overlay.surfaces
            QTest.mousePress(surface, Qt.LeftButton, pos=QPoint(20, 15))
            QTest.mouseMove(surface, QPoint(41, 32))
            self.assertEqual(overlay.selection().size(), QSize(21, 17))
            self.assertEqual(surface.grab().toImage().pixelColor(22, 18), QColor("red"))
            QTest.mouseRelease(surface, Qt.LeftButton, pos=QPoint(41, 32))
            self.assertIsNone(window._snipper)
            shot, = window.attachment_paths
            self.assertIsInstance(shot, ClipboardImage)
            self.assertEqual(QImage.fromData(shot.png).pixelColor(2, 3), QColor("red"))
            self.assertEqual(QImage.fromData(shot.png).size(), QSize(21, 17))
            self.assertEqual(window.entry.text(), "")
            window.entry.setText("保留草稿")
            for method in ("right", "escape", "close"):
                panel = glossa_desktop.GlossaContextPanel(window)
                button = next(b for b in panel.findChildren(QPushButton) if b.text() == "框选截屏")
                button.click()
                overlay = window._snipper
                overlay.start()
                surface, = overlay.surfaces
                if method == "escape":
                    QTest.keyClick(surface, Qt.Key_Escape)
                elif method == "right":
                    QTest.mouseClick(surface, Qt.RightButton, pos=QPoint(10, 10))
                else:
                    surface.close()
                self.assertIsNone(window._snipper)
                self.assertEqual(window.attachment_paths, [shot])
                self.assertEqual(window.entry.text(), "保留草稿")

    def test_commands_use_mode_preset_and_existing_desktop_actions(self):
        window = self.window
        window.show_input()
        self.app.processEvents()
        def run(command):
            window.entry.setFocus()
            window.entry.setText(command)
            QTest.keyClick(window.entry, Qt.Key_Return)
            self.assertEqual(window.entry.text(), "")

        settings = window.reasoning_control.settings
        old_variant = settings.value("takeover/model_variant")
        old_effort = settings.value("effort/takeover")
        for key, value in (("takeover/model_variant", old_variant), ("effort/takeover", old_effort)):
            if value is None:
                self.addCleanup(settings.remove, key)
            else:
                self.addCleanup(settings.setValue, key, value)
        with patch.object(window, "_post_mode_preference") as post:
            for command, mode in (("/astra", "takeover"), ("/sol", "takeover"), ("/casual", "casual"),
                                  ("/normal", "normal"), ("/serious", "serious")):
                run(command)
                self.assertEqual(window.mode, mode)
                if mode == "takeover":
                    self.assertEqual(window.reasoning_control.model_variant, command[1:])
                post.assert_called_once_with(mode)
                post.reset_mock()
        for command, method in (("/reader", "open_answer_reader"), ("/new", "reset_chat"),
                                ("/temp", "toggle_temporary_chat")):
            with patch.object(window, method) as action:
                run(command)
                action.assert_called_once_with()
        window.add_attachment_paths([str(self.first)])
        run("/clear")
        self.assertEqual(window.attachment_paths, [])
        self.assertEqual(window.entry.input_history(), ())

    def test_sent_history_isolated_between_temporary_and_ordinary_dialogues(self):
        window = self.window
        with patch.object(window, "_start_worker"):
            window.entry.setText("普通对话")
            window.send_message()
            window.apply_reply(self.completed_result(request_id=window.active_request_id))
            window._activate_temporary_ui("private-history")
            self.assertEqual(window.entry.input_history(), ())
            window.entry.setText("临时文字")
            window.send_message()
            self.assertEqual(window.entry.input_history(), ("临时文字",))
            window.toggle_temporary_chat()
            self.assertEqual(window.entry.input_history(), ())
            window.apply_session_result({"_session_action": "exit", "ok": True, "temporary": False})
            self.assertEqual(window.entry.input_history(), ("普通对话",))
            window.update_conversation_identity({"conversation_id": "first"})
            window.update_conversation_identity({"conversation_id": "second"})
            self.assertEqual(window.entry.input_history(), ())

    def test_pasted_screenshot_stays_with_its_draft_across_cancel_and_session_switch(self):
        self.window.show_input()
        mime = QMimeData()
        image = QImage(2, 2, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.red)
        mime.setImageData(image)
        self.window.entry.insertFromMimeData(mime)
        first, = self.window.attachment_paths
        with patch.object(self.window, "_start_worker"):
            self.window.send_message()
            request_id = self.window.active_request_id
            self.window.entry.insertFromMimeData(mime)
            second, = self.window.attachment_paths
            self.assertNotEqual(first.number, second.number)
            self.assertFalse(self.window.send_btn.isEnabled())
            self.window.stop_active_request()
            self.window.apply_stream_event({"type": "status", "phase": "cancel_confirmed", "request_id": request_id})
            self.window.swap_composer_draft()
            self.assertEqual(self.window.attachment_paths, [first])
        self.window._activate_temporary_ui("screenshot-test")
        self.assertEqual(self.window.attachment_paths, [])
        self.window.entry.insertFromMimeData(mime)
        self.window._restore_normal_ui()
        self.assertEqual(self.window.attachment_paths, [first])
        self.assertEqual(self.window.alternate_draft["attachments"], (second,))

    def test_rejected_screenshot_preserves_draft_and_attachment(self):
        self.window.show_input()
        self.window.entry.setText("已有草稿")
        self.window.add_attachment_paths([str(self.first)])
        image = QImage(4, 3, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.red)
        with patch("attachments.MAX_TOTAL_ATTACHMENT_BYTES", self.first.stat().st_size + 1):
            self.window.add_pasted_image(image)
        self.assertEqual(self.window.attachment_paths, [self.first.resolve()])
        self.assertEqual(self.window.entry.text(), "已有草稿")
        self.assertIn("附件合计", self.window.conversation.status_strip.stage_label.text())

    def test_can_compose_and_attach_during_generation_but_cannot_send(self):
        self.window.show_input()
        self.assertEqual(self.window.entry.placeholderText(), "")
        self.assertFalse(self.window.conversation.session_bar.isVisible())
        self.assertFalse(self.window.conversation.status_strip.isVisible())
        self.window.entry.setText("第一条")
        self.window.add_attachment_paths([str(self.first)])
        with patch.object(self.window, "_start_worker") as start:
            self.window.send_message()
            request_id = self.window.turn.request_id
            self.assertTrue(self.window.entry.isEnabled())
            self.assertTrue(self.window.attachment_btn.isEnabled())
            self.window.entry.insertPlainText("下一条")
            with patch.object(glossa_desktop.QFileDialog, "getOpenFileNames", return_value=([str(self.second)], "")):
                self.window.attachment_btn.click()
            self.assertFalse(self.window.send_btn.isEnabled())
            self.app.sendEvent(self.window.entry, QKeyEvent(QEvent.Type.KeyPress, Qt.Key_Return, Qt.NoModifier))
            self.window.send_btn.click()
            self.assertEqual(start.call_count, 1)
            self.assertEqual(self.window.inflight_draft["attachments"], (self.first.resolve(),))
            self.window.apply_reply(self.completed_result(request_id=request_id))
            self.assertEqual(self.window.entry.text(), "下一条")
            self.assertEqual(self.window.attachment_paths, [self.second.resolve()])
            self.assertTrue(self.window.send_btn.isEnabled())

    def test_file_dropped_on_busy_editor_attaches_to_next_message(self):
        self.window.show_input()
        with patch.object(self.window, "_start_worker"):
            self.window.send_payload({"message": "前一条"})
        self.window.entry.setText("下一条")
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(self.second))])
        args = (Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        viewport = self.window.entry.viewport()
        self.app.sendEvent(viewport, QDragEnterEvent(QPoint(4, 4), *args))
        drop = QDropEvent(QPointF(4, 4), *args)
        self.app.sendEvent(viewport, drop)
        self.assertTrue(drop.isAccepted())
        self.assertEqual(self.window.attachment_paths, [self.second.resolve()])
        self.assertEqual(self.window.entry.text(), "下一条")
        self.assertFalse(self.window.send_btn.isEnabled())

    def test_stopping_preserves_both_drafts_and_their_attachments(self):
        self.window.show_input()
        self.window.entry.setText("原问题")
        self.window.add_attachment_paths([str(self.first)])
        with patch.object(self.window, "_start_worker"):
            self.window.send_message()
            rid = self.window.active_request_id
            self.window.entry.setText("接下来的问题")
            self.window.add_attachment_paths([str(self.second)])
            self.window.stop_active_request()
            self.window.apply_stream_event({"type": "status", "phase": "cancel_confirmed", "request_id": rid})
            self.assertEqual(self.window.entry.text(), "接下来的问题")
            self.assertEqual(self.window.attachment_paths, [self.second.resolve()])
            action = self.window.conversation.status_strip.draft_button
            self.assertTrue(action.isVisible())
            action.click()
            self.assertEqual(self.window.entry.text(), "原问题")
            self.assertEqual(self.window.attachment_paths, [self.first.resolve()])
            self.window.send_message()
            self.assertEqual(self.window.entry.text(), "接下来的问题")
            self.assertEqual(self.window.attachment_paths, [self.second.resolve()])
            self.assertFalse(action.isVisible())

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
