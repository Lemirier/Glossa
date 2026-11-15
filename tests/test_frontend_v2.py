from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, QRect, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

import glossa_desktop
from glossa_frontend import AutoGrowTextEdit, TurnStatusStrip
from glossa_ui_state import OverlayAnchor, UiState
from turn_store import TurnStore


class FrontendV2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="glossa-frontend-v2-")
        store = TurnStore(Path(self.temp_dir.name))
        with (
            patch.object(glossa_desktop.GlossaWindow, "refresh_mode_async"),
            patch.object(glossa_desktop.GlossaWindow, "refresh_vision_mode_async"),
            patch.object(glossa_desktop.GlossaWindow, "refresh_health_async"),
            patch.object(glossa_desktop.GlobalHotkey, "enable", return_value=False),
            patch.object(glossa_desktop, "TurnStore", return_value=store),
        ):
            self.window = glossa_desktop.GlossaWindow()
        self.window.frame_timer.stop()
        self.window.elapsed_timer.stop()
        self.window.health_timer.stop()
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.busy = False
        self.window.global_hotkey.close()
        self.window.conversation.hide()
        self.window.focus_panel.hide()
        self.window.code_workspace.hide()
        self.window.hide()
        self.window.deleteLater()
        self.app.processEvents()
        self.temp_dir.cleanup()

    def settle(self, seconds: float = 0.20):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.window.tick()
            self.app.processEvents()

    def mouse_event(
        self,
        event_type: QEvent.Type,
        local_pos: QPointF,
        global_pos: QPointF,
        *,
        button: Qt.MouseButton = Qt.MouseButton.NoButton,
        buttons: Qt.MouseButton = Qt.MouseButton.NoButton,
    ) -> QMouseEvent:
        return QMouseEvent(
            event_type,
            local_pos,
            global_pos,
            button,
            buttons,
            Qt.KeyboardModifier.NoModifier,
        )

    def test_context_menu_collapses_and_restores_the_side_dialog(self):
        self.window.show_input()
        self.window.entry.setText("留下的草稿")
        self.window.set_bubble("留下的回答")
        self.settle()

        panel = glossa_desktop.GlossaContextPanel(self.window)
        labels = {button.text() for button in panel.findChildren(QPushButton)}
        self.assertFalse(
            labels
            & {"输入", "开启识图模式", "关闭识图模式", "开启主动提醒", "关闭主动提醒"}
        )
        collapse = next(button for button in panel.findChildren(QPushButton) if button.text() == "收起对话框")
        collapse.click()
        self.settle()

        self.assertEqual(self.window.ui_state, UiState.SILENT)
        self.assertFalse(self.window.conversation.isVisible())
        self.assertFalse(self.window.focus_panel.isVisible())
        self.assertEqual(self.window.entry.text(), "留下的草稿")
        self.assertEqual(self.window.bubble_text, "留下的回答")

        panel = glossa_desktop.GlossaContextPanel(self.window)
        expand = next(button for button in panel.findChildren(QPushButton) if button.text() == "展开对话框")
        expand.click()
        self.settle()

        self.assertEqual(self.window.ui_state, UiState.CONVERSATION)
        self.assertTrue(self.window.conversation.isVisible())
        self.assertEqual(self.window.entry.text(), "留下的草稿")
        self.assertEqual(self.window.bubble_text, "留下的回答")

    def test_context_menu_assigns_and_clears_a_designated_workspace(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QDialog

        from designated_workspace import clear_designated_workspace, designated_workspace_status

        clear_designated_workspace()
        self.addCleanup(clear_designated_workspace)
        folder = Path(self.temp_dir.name) / "proj"
        folder.mkdir()

        with patch.object(self.window, "choose_designated_workspace") as choose:
            panel = glossa_desktop.GlossaContextPanel(self.window)
            assign = next(button for button in panel.findChildren(QPushButton) if button.text() == "指定工作区")
            assign.click()
        choose.assert_called_once()

        dialog = glossa_desktop.DesignatedWorkspaceDialog(self.window)
        dialog.path_edit.setText(str(folder / "missing"))
        dialog.confirm()
        self.assertIn("找不到", dialog.error_label.text())
        self.assertFalse(designated_workspace_status()["path"])

        dialog.path_edit.setText(str(folder))
        dialog.confirm()
        self.assertEqual(Path(designated_workspace_status()["path"]), folder.resolve())

        panel = glossa_desktop.GlossaContextPanel(self.window)
        self.assertTrue(any(button.text() == "更改指定工作区" for button in panel.findChildren(QPushButton)))

        class AcceptedDialog:
            notice = f"已指定工作区：{folder}"

            def exec(self):
                return QDialog.DialogCode.Accepted

        self.window.set_ui_state(UiState.SILENT)
        with patch.object(glossa_desktop, "DesignatedWorkspaceDialog", return_value=AcceptedDialog()):
            self.window.choose_designated_workspace()
        self.assertIn("已指定工作区", self.window.bubble_text)

        live = glossa_desktop.DesignatedWorkspaceDialog(self.window)
        live.path_edit.setText(str(folder))
        QTimer.singleShot(0, live.confirm)
        self.assertEqual(live.exec(), QDialog.DialogCode.Accepted)
        self.assertEqual(Path(designated_workspace_status()["path"]), folder.resolve())

        dialog = glossa_desktop.DesignatedWorkspaceDialog(self.window)
        dialog.clear_assignment()
        self.assertFalse(designated_workspace_status()["path"])

    def test_silent_conversation_focus_and_escape_are_one_way_stairs(self):
        self.assertEqual(self.window.ui_state, UiState.SILENT)
        self.assertFalse(self.window.conversation.isVisible())
        self.assertFalse(self.window.focus_panel.isVisible())
        self.assertFalse(self.window.bubble.isVisible())

        self.window.show_input()
        self.settle()
        self.assertEqual(self.window.ui_state, UiState.CONVERSATION)
        self.assertTrue(self.window.conversation.isVisible())
        self.assertTrue(self.window.entry.isVisible())

        self.window.show_focus("history")
        self.settle()
        self.assertEqual(self.window.ui_state, UiState.FOCUS)
        self.assertTrue(self.window.focus_panel.isVisible())
        self.assertFalse(self.window.bubble.isVisible())
        self.assertTrue(self.window.entry.isVisible())

        self.window.step_back_ui()
        self.settle()
        self.assertEqual(self.window.ui_state, UiState.CONVERSATION)
        self.assertFalse(self.window.focus_panel.isVisible())
        self.assertTrue(self.window.conversation.isVisible())

        self.window.step_back_ui()
        self.settle()
        self.assertEqual(self.window.ui_state, UiState.SILENT)
        self.assertFalse(self.window.conversation.isVisible())

    def test_anchor_never_covers_character_and_side_only_changes_when_recomputed(self):
        anchor = OverlayAnchor()
        area = QRect(0, 0, 1920, 1080)
        role = QRect(1350, 350, 520, 660)
        side = anchor.choose_side(
            role,
            area,
            conversation_width=500,
            focus_width=390,
        )
        self.assertEqual(side, "left")
        layout = anchor.place(
            role,
            area,
            conversation_width=500,
            conversation_height=420,
            focus_width=390,
            side=side,
        )
        self.assertFalse(role.intersects(layout.conversation))
        self.assertIsNotNone(layout.focus)
        self.assertFalse(role.intersects(layout.focus))
        self.assertFalse(layout.conversation.intersects(layout.focus))

        # Placement honors the frozen side even if content changes size.
        frozen = anchor.place(
            QRect(80, 350, 520, 660),
            area,
            conversation_width=500,
            conversation_height=200,
            focus_width=0,
            side=side,
        )
        self.assertEqual(frozen.side, "left")

    def test_hide_animation_keeps_a_collapsed_target_during_reposition(self):
        self.window.set_ui_state(UiState.CONVERSATION, animate=False)
        self.window.set_bubble("整列应该带着回答一起收回 Glossa 身边。")
        self.app.processEvents()
        full_height = self.window.conversation.height()
        self.window.set_ui_state(UiState.SILENT, animate=True)
        animation = next(
            item
            for item in self.window.overlay_animations
            if item.get("widget") is self.window.conversation
        )
        self.assertFalse(animation["showing"])
        self.assertEqual(animation["start"].height(), full_height)
        self.assertEqual((animation["end"].width(), animation["end"].height()), (1, 1))

        self.window.reposition_overlays()
        self.assertEqual((animation["end"].width(), animation["end"].height()), (1, 1))

    def test_inertia_completion_reclamps_and_recomputes_overlay_side(self):
        self.window.velocity = QPointF(0.1, 0.1)
        with (
            patch.object(self.window, "keep_role_on_available_screen") as keep,
            patch.object(self.window, "reposition_overlays") as reposition,
        ):
            self.window.tick()
        keep.assert_called_once_with()
        reposition.assert_called_once_with(recompute_side=True)
        self.assertEqual(self.window.velocity, QPointF(0, 0))

    def test_plain_mouse_move_reaches_serious_mode_hover_without_moving_glossa(self):
        self.window.mode = "serious"
        self.window.serious_model_name = "qwen-test:32b"
        before = self.window.pos()
        fire_local = self.window.renderer.mode_button_rect().center()
        fire_global = QPointF(self.window.mapToGlobal(fire_local.toPoint()))

        self.window.mouseMoveEvent(
            self.mouse_event(QEvent.Type.MouseMove, fire_local, fire_global)
        )
        self.assertEqual(self.window.pos(), before)
        self.assertTrue(self.window.companion_hover)
        self.assertEqual(self.window.toolTip(), "认真模式 · 32B")
        self.assertEqual(self.window.cursor().shape(), Qt.CursorShape.PointingHandCursor)

        self.window.leaveEvent(QEvent(QEvent.Type.Leave))
        self.assertFalse(self.window.companion_hover)
        self.assertEqual(self.window.toolTip(), "")
        self.assertEqual(self.window.cursor().shape(), Qt.CursorShape.ArrowCursor)

        role_local = QPointF(226, 327)
        role_global = QPointF(self.window.mapToGlobal(role_local.toPoint()))
        self.window.mouseMoveEvent(
            self.mouse_event(QEvent.Type.MouseMove, role_local, role_global)
        )
        self.assertEqual(self.window.pos(), before)
        self.assertFalse(self.window.companion_hover)
        self.assertEqual(self.window.cursor().shape(), Qt.CursorShape.ArrowCursor)

    def test_drag_requires_held_left_button_and_mode_click_stops_inertia(self):
        role_local = QPointF(226, 327)
        role_global = QPointF(self.window.mapToGlobal(role_local.toPoint()))
        before = self.window.pos()
        self.window.mousePressEvent(
            self.mouse_event(
                QEvent.Type.MouseButtonPress,
                role_local,
                role_global,
                button=Qt.MouseButton.LeftButton,
                buttons=Qt.MouseButton.LeftButton,
            )
        )
        self.assertTrue(self.window.dragging)

        lost_release_global = role_global + QPointF(70, 35)
        self.window.mouseMoveEvent(
            self.mouse_event(QEvent.Type.MouseMove, role_local, lost_release_global)
        )
        self.assertEqual(self.window.pos(), before)
        self.assertFalse(self.window.dragging)
        self.assertEqual(self.window.velocity, QPointF(0, 0))

        role_global = QPointF(self.window.mapToGlobal(role_local.toPoint()))
        self.window.mousePressEvent(
            self.mouse_event(
                QEvent.Type.MouseButtonPress,
                role_local,
                role_global,
                button=Qt.MouseButton.LeftButton,
                buttons=Qt.MouseButton.LeftButton,
            )
        )
        drag_global = role_global + QPointF(40, 20)
        self.window.mouseMoveEvent(
            self.mouse_event(
                QEvent.Type.MouseMove,
                role_local,
                drag_global,
                buttons=Qt.MouseButton.LeftButton,
            )
        )
        self.assertTrue(self.window.dragging)
        self.assertEqual(self.window.pos(), drag_global.toPoint() - self.window.drag_offset)
        self.assertEqual(self.window.velocity, QPointF(40, 20))

        self.window.mouseReleaseEvent(
            self.mouse_event(
                QEvent.Type.MouseButtonRelease,
                role_local,
                drag_global,
                button=Qt.MouseButton.LeftButton,
            )
        )
        self.assertFalse(self.window.dragging)
        self.assertEqual(self.window.velocity, QPointF(0, 0))
        released_at = self.window.pos()
        self.window.tick()
        self.assertEqual(self.window.pos(), released_at)
        self.window.mouseMoveEvent(
            self.mouse_event(QEvent.Type.MouseMove, role_local, drag_global + QPointF(30, 10))
        )
        self.assertEqual(self.window.pos(), released_at)

        self.window.velocity = QPointF(24, 0)
        fire_local = self.window.renderer.mode_button_rect().center()
        fire_global = QPointF(self.window.mapToGlobal(fire_local.toPoint()))
        with patch.object(self.window, "toggle_serious_mode") as toggle:
            self.window.mousePressEvent(
                self.mouse_event(
                    QEvent.Type.MouseButtonPress,
                    fire_local,
                    fire_global,
                    button=Qt.MouseButton.LeftButton,
                    buttons=Qt.MouseButton.LeftButton,
                )
            )
        toggle.assert_called_once_with()
        self.assertFalse(self.window.dragging)
        self.assertEqual(self.window.velocity, QPointF(0, 0))
        mode_click_position = self.window.pos()
        self.window.tick()
        self.assertEqual(self.window.pos(), mode_click_position)

    def test_role_and_detached_workspace_are_recovered_from_offscreen(self):
        screen = self.app.primaryScreen()
        self.assertIsNotNone(screen)
        assert screen is not None
        area = screen.availableGeometry()
        self.window.move(area.right() + 5000, area.bottom() + 5000)
        self.window.keep_role_on_available_screen()
        role = self.window.role_anchor_geometry()
        self.assertTrue(area.contains(role.center()))

        self.window.detach_code_workspace()
        self.window.code_workspace.move(area.right() + 5000, area.bottom() + 5000)
        self.window.code_workspace.keep_on_available_screen()
        self.assertTrue(area.contains(self.window.code_workspace.frameGeometry().center()))

    def test_enter_sends_shift_enter_inserts_newline_and_height_is_capped(self):
        editor = AutoGrowTextEdit()
        sent: list[bool] = []
        editor.returnPressed.connect(lambda: sent.append(True))
        editor.show()

        editor.keyPressEvent(
            QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        )
        self.assertEqual(editor.toPlainText(), "\n")
        self.assertEqual(sent, [])

        editor.keyPressEvent(
            QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)
        )
        self.assertEqual(sent, [True])

        editor.setPlainText("\n".join(f"line {index}" for index in range(20)))
        self.app.processEvents()
        metrics = editor.fontMetrics()
        maximum = metrics.lineSpacing() * editor.MAX_LINES + editor.frameWidth() * 2 + 18
        self.assertLessEqual(editor.height(), maximum)
        editor.deleteLater()

    def test_bubble_renders_markdown_but_keeps_source_text(self):
        source = "## 结果\n\n- 第一步 **累加**\n- 第二步得到 `n*n`"
        self.window.set_bubble(source)
        self.assertTrue(self.window.bubble.rich)
        self.assertEqual(self.window.bubble_text, source)
        rendered = self.window.bubble.text_edit.toPlainText()
        self.assertIn("结果", rendered)
        self.assertNotIn("##", rendered)
        self.assertNotIn("**", rendered)

        self.window.set_bubble("普通的一句话。")
        self.assertFalse(self.window.bubble.rich)
        self.assertEqual(self.window.bubble.text_edit.toPlainText(), "普通的一句话。")

    def test_history_renders_glossa_markdown_and_keeps_user_text_plain(self):
        self.window.focus_panel.set_active_tab("history")
        self.window.focus_panel.set_turns(
            [
                {
                    "request_id": "rich",
                    "user_text": "**别渲染我**",
                    "assistant_text": "## 推导\n\n**381**",
                }
            ]
        )
        bodies = [
            label
            for label in self.window.focus_panel.history_list.findChildren(QLabel)
            if label.objectName() == "turnText"
        ]
        by_source = {label.property("sourceText"): label for label in bodies}
        self.assertEqual(by_source["**别渲染我**"].textFormat(), Qt.TextFormat.PlainText)
        self.assertEqual(by_source["## 推导\n\n**381**"].textFormat(), Qt.TextFormat.RichText)

    def test_mode_labels_read_size_from_current_model_names(self):
        shared = "huihui_ai/Qwen3.8-abliterated:27b-q3_K"
        strip = TurnStatusStrip()
        strip.set_mode_model("serious", shared)
        # "27b" must not be read as "7b", and the "3.8" version is not a size.
        self.assertEqual(strip.mode_label.text(), "认真 · 27B")
        strip.set_mode_model("normal", "qwen2.5:1.5b")
        self.assertEqual(strip.mode_label.text(), "普通 · 1.5B")
        strip.set_mode_model("normal", "someone/custom-model")
        self.assertEqual(strip.mode_label.text(), "普通 · custom-model")
        strip.deleteLater()

        self.window.mode = "normal"
        self.window.normal_model_name = shared
        self.assertEqual(self.window.mode_label_text(), "普通模式 · 27B")
        self.window.mode = "serious"
        self.window.serious_model_name = shared
        self.assertEqual(self.window.mode_label_text(), "认真模式 · 27B")
        self.window.serious_model_name = "custom-model"
        self.window.current_model_name = ""
        self.assertEqual(self.window.mode_label_text(), "认真模式")

    def test_status_strip_caps_chips_and_keeps_stage_out_of_body(self):
        strip = TurnStatusStrip()
        strip.set_evidence(
            [{"label": f"source-{index}", "detail": f"detail-{index}"} for index in range(7)]
        )
        buttons = strip.evidence_host.findChildren(QPushButton)
        self.assertEqual(len(buttons), strip.MAX_EVIDENCE_CHIPS)
        self.assertEqual(buttons[-1].text(), "+5")

        self.window.busy = True
        self.window.apply_stream_event(
            {"type": "status", "phase": "quality_retry", "attempt": 2, "max_attempts": 2}
        )
        self.assertEqual(self.window.bubble_text, "")
        self.assertEqual(
            self.window.conversation.status_strip.stage_label.text(),
            "完整性检查未通过，重试 2/2",
        )
        strip.deleteLater()

    def test_pause_unlocks_at_30_seconds_and_cannot_be_called_early(self):
        strip = self.window.conversation.status_strip
        self.window.busy = True
        self.window.active_request_id = "pause-boundary"
        self.window.active_request_started_at = 100.0
        strip.clear_turn()
        self.window.conversation.set_busy(True)

        with patch.object(glossa_desktop.time, "monotonic", return_value=129.999):
            self.window.update_elapsed_status()
        self.assertFalse(strip.pause_available)
        self.assertFalse(strip.stop_button.isEnabled())
        self.assertEqual(strip.stop_button.text(), "1 秒后可暂停")
        with patch.object(self.window, "_start_worker") as start_worker:
            self.window.stop_active_request()
        start_worker.assert_not_called()

        with patch.object(glossa_desktop.time, "monotonic", return_value=130.0):
            self.window.update_elapsed_status()
        self.assertTrue(strip.pause_available)
        self.assertTrue(strip.stop_button.isEnabled())
        self.assertEqual(strip.stop_button.text(), "暂停思考")
        with patch.object(self.window, "_start_worker") as start_worker:
            self.window.stop_active_request()
        start_worker.assert_called_once()
        self.assertFalse(strip.pause_available)
        self.assertEqual(strip.stop_button.text(), "正在暂停…")

    def test_new_turn_resets_pause_countdown_and_failed_pause_respects_delay(self):
        strip = self.window.conversation.status_strip
        strip.set_busy(True)
        strip.set_elapsed(30)
        self.assertTrue(strip.pause_available)

        strip.clear_turn()
        strip.set_busy(True)
        self.assertFalse(strip.pause_available)
        self.assertEqual(strip.stop_button.text(), "30 秒后可暂停")

        strip.set_pause_pending(True)
        strip.set_pause_pending(False)
        self.assertFalse(strip.pause_available)
        strip.set_elapsed(30)
        strip.set_pause_pending(True)
        strip.set_pause_pending(False)
        self.assertTrue(strip.pause_available)

    def test_desktop_stream_request_has_no_read_deadline(self):
        class FakeResponse:
            def __init__(self):
                self.closed = False

            def raise_for_status(self):
                return None

            def iter_lines(self, decode_unicode=False):
                del decode_unicode
                yield (
                    b'{"type":"result","result":{"ok":true,"reply":"done",'
                    b'"emotion":"idle","workspace":{}}}'
                )

            def close(self):
                self.closed = True

        workers = []
        with patch.object(
            self.window,
            "_start_worker",
            side_effect=lambda worker, name: workers.append((worker, name)),
        ):
            self.window.send_payload({"message": "wait without a deadline"})
        self.assertEqual(len(workers), 1)

        response = FakeResponse()
        with patch.object(glossa_desktop.requests, "post", return_value=response) as post:
            workers[0][0]()

        self.assertEqual(post.call_args.kwargs["timeout"], (8, None))
        self.assertTrue(response.closed)

    def test_answer_body_can_collapse_without_moving_input_or_leaving_conversation(self):
        self.window.show_input()
        self.settle()
        button = self.window.conversation.status_strip.body_toggle_button
        self.assertFalse(button.isVisible())

        self.window.set_bubble("这段回答可以单独收起，输入框仍然留在原位。")
        self.settle()
        self.assertTrue(self.window.bubble.isVisible())
        self.assertTrue(button.isVisible())
        self.assertEqual(button.text(), "收起回答")
        before_height = self.window.conversation.height()
        before_bottom = self.window.conversation.geometry().bottom()
        before_side = self.window.overlay_side
        before_entry_bottom = self.window.entry.mapToGlobal(
            self.window.entry.rect().bottomLeft()
        ).y()

        button.click()
        self.settle(0.05)
        self.assertEqual(self.window.ui_state, UiState.CONVERSATION)
        self.assertFalse(self.window.bubble.isVisible())
        self.assertTrue(self.window.conversation.status_strip.isVisible())
        self.assertTrue(self.window.entry.isVisible())
        self.assertEqual(self.window.bubble_text, "这段回答可以单独收起，输入框仍然留在原位。")
        self.assertEqual(button.text(), "展开回答")
        self.assertLess(self.window.conversation.height(), before_height)
        self.assertEqual(self.window.conversation.geometry().bottom(), before_bottom)
        self.assertEqual(self.window.overlay_side, before_side)
        self.assertFalse(
            self.window.role_anchor_geometry().intersects(self.window.conversation.geometry())
        )
        self.assertEqual(
            self.window.entry.mapToGlobal(self.window.entry.rect().bottomLeft()).y(),
            before_entry_bottom,
        )

        self.window.show_focus("history")
        self.settle()
        self.assertFalse(button.isVisible())
        self.window.step_back_ui()
        self.settle()
        self.assertEqual(self.window.ui_state, UiState.CONVERSATION)
        self.assertFalse(self.window.bubble.isVisible())
        self.assertTrue(button.isVisible())
        self.assertEqual(button.text(), "展开回答")

        button.click()
        self.settle(0.05)
        self.assertTrue(self.window.bubble.isVisible())
        self.assertEqual(button.text(), "收起回答")
        self.assertEqual(self.window.bubble.text_edit.toPlainText(), self.window.bubble_text)

        self.window.show_focus("history")
        self.settle()
        self.window.step_back_ui()
        self.settle()
        self.assertTrue(self.window.bubble.isVisible())
        self.assertEqual(button.text(), "收起回答")

        button.click()
        self.window.set_ui_state(UiState.SILENT, animate=False)
        self.window.unread_message = "静默期间收到的新回答"
        self.window.set_ui_state(UiState.CONVERSATION, animate=False)
        self.assertFalse(self.window.answer_collapsed)
        self.assertTrue(self.window.bubble.isVisible())
        self.assertEqual(self.window.bubble_text, "静默期间收到的新回答")

    def test_streaming_keeps_collapsed_body_hidden_until_the_next_request(self):
        self.window.show_input()
        self.settle()
        self.window.busy = True
        self.window.active_request_id = "current-request"
        self.window.conversation.set_busy(True)
        self.window.apply_stream_event({"type": "text_delta", "delta": "第一段"})
        button = self.window.conversation.status_strip.body_toggle_button
        self.assertTrue(self.window.bubble.isVisible())

        button.click()
        self.window.apply_stream_event({"type": "text_delta", "delta": "第二段"})
        self.assertEqual(self.window.bubble_text, "第一段第二段")
        self.assertEqual(self.window.bubble.text_edit.toPlainText(), "第一段第二段")
        self.assertFalse(self.window.bubble.isVisible())
        self.assertEqual(button.text(), "展开回答")
        self.assertTrue(self.window.busy)
        self.assertEqual(self.window.active_request_id, "current-request")
        self.assertTrue(self.window.conversation.status_strip.stop_button.isVisible())
        self.assertTrue(self.window.entry.isVisible())

        self.window.apply_stream_event({"type": "reset"})
        self.assertFalse(button.isVisible())
        self.window.apply_stream_event({"type": "text_delta", "delta": "替代正文"})
        self.assertEqual(self.window.bubble_text, "替代正文")
        self.assertFalse(self.window.bubble.isVisible())
        self.assertTrue(button.isVisible())

        self.window.busy = False
        with patch.object(self.window, "_start_worker"):
            self.window.send_payload({"message": "新一轮"}, draft={"message": "新一轮"})
        self.assertFalse(self.window.answer_collapsed)
        self.assertFalse(button.isVisible())
        self.window.apply_stream_event({"type": "text_delta", "delta": "新回答"})
        self.assertTrue(self.window.bubble.isVisible())
        self.assertTrue(button.isVisible())
        self.assertEqual(button.text(), "收起回答")

    def test_long_body_is_bounded_and_expand_opens_history(self):
        self.window.show_input()
        self.settle()
        self.window.set_bubble("很长的回答。" * 1000, follow_tail=True)
        self.app.processEvents()
        area = self.window._screen_area()
        self.assertIsNotNone(area)
        self.assertLessEqual(self.window.bubble.height(), int(area.height() * 0.40) + 1)
        self.assertTrue(self.window.bubble.overflow)
        self.assertTrue(self.window.conversation.status_strip.expand_button.isVisible())

        self.window.conversation.status_strip.body_toggle_button.click()
        self.settle(0.05)
        self.assertFalse(self.window.bubble.isVisible())
        self.assertFalse(self.window.conversation.status_strip.expand_button.isVisible())
        self.window.conversation.status_strip.body_toggle_button.click()
        self.settle(0.05)
        self.assertTrue(self.window.bubble.isVisible())
        self.assertTrue(self.window.conversation.status_strip.expand_button.isVisible())

        self.window.conversation.status_strip.expand_requested.emit()
        self.settle()
        self.assertEqual(self.window.ui_state, UiState.FOCUS)
        self.assertEqual(self.window.focus_panel.active_tab(), "history")

    def test_workspace_is_one_view_that_detaches_and_redocks(self):
        payload = {
            "kind": "code",
            "title": "demo.py",
            "language": "python",
            "content": "print('Glossa')\n",
        }
        self.window.code_workspace.set_workspace(payload)
        self.settle()
        editor = self.window.code_workspace.editor
        self.assertEqual(editor.toPlainText(), payload["content"])
        self.assertEqual(self.window.focus_panel.active_tab(), "code")

        self.window.detach_code_workspace()
        self.app.processEvents()
        self.assertTrue(self.window.workspace_detached)
        self.assertTrue(self.window.code_workspace.isWindow())
        self.assertIs(self.window.code_workspace.editor, editor)

        self.window.redock_code_workspace()
        self.app.processEvents()
        self.assertFalse(self.window.workspace_detached)
        self.assertFalse(self.window.code_workspace.isWindow())
        self.assertIs(self.window.code_workspace.editor, editor)
        self.assertEqual(editor.toPlainText(), payload["content"])

    def test_core_memory_is_an_independent_plain_text_tab_with_refresh_and_save(self):
        panel = self.window.focus_panel
        self.assertIn("core_memory", panel.TAB_ORDER)
        self.assertEqual(panel.tab_buttons["core_memory"].text(), "核心")
        self.assertFalse(panel.core_memory_editor.acceptRichText())

        with patch.object(self.window, "_start_worker") as start_worker:
            self.window.show_focus("core_memory")
        self.assertEqual(panel.active_tab(), "core_memory")
        self.assertEqual(panel.core_memory_status.text(), "正在读取…")
        start_worker.assert_called_once()

        saved: list[str] = []
        panel.core_memory_save_requested.connect(saved.append)
        panel.core_memory_editor.setPlainText("稳定、诚实的核心认识。")
        save_button = next(
            button
            for button in panel.pages["core_memory"].findChildren(QPushButton)
            if button.text() == "保存"
        )
        with patch.object(self.window, "_start_worker") as start_worker:
            save_button.click()
            self.app.processEvents()
        self.assertEqual(saved, ["稳定、诚实的核心认识。"])
        self.assertEqual(panel.core_memory_status.text(), "正在保存…")
        start_worker.assert_called_once()

    def test_core_memory_requests_use_dedicated_endpoint_and_content_field(self):
        loaded = Mock()
        loaded.raise_for_status.return_value = None
        loaded.json.return_value = {"content": "从核心读取"}
        with (
            patch.object(glossa_desktop.requests, "get", return_value=loaded) as request_get,
            patch.object(
                self.window,
                "_start_worker",
                side_effect=lambda worker, name: worker(),
            ),
        ):
            self.window.refresh_core_memory_async()

        self.assertEqual(
            request_get.call_args.args[0],
            "http://127.0.0.1:8765/core-memory",
        )
        self.assertEqual(self.window.focus_panel.core_memory_editor.toPlainText(), "从核心读取")
        self.assertEqual(self.window.focus_panel.core_memory_status.text(), "已读取核心记忆")

        saved = Mock()
        saved.raise_for_status.return_value = None
        saved.json.return_value = {"content": "写回核心"}
        with (
            patch.object(glossa_desktop.requests, "put", return_value=saved) as request_put,
            patch.object(
                self.window,
                "_start_worker",
                side_effect=lambda worker, name: worker(),
            ),
        ):
            self.window.save_core_memory_async("写回核心")

        self.assertEqual(
            request_put.call_args.args[0],
            "http://127.0.0.1:8765/core-memory",
        )
        self.assertEqual(request_put.call_args.kwargs["json"], {"content": "写回核心"})
        self.assertEqual(self.window.focus_panel.core_memory_editor.toPlainText(), "写回核心")
        self.assertEqual(self.window.focus_panel.core_memory_status.text(), "核心记忆已保存")

    def test_stale_async_generations_cannot_overwrite_newer_ui_state(self):
        old_mode = self.window._next_async_generation("mode")
        new_mode = self.window._next_async_generation("mode")
        self.window.mode_switching = True
        self.window.apply_mode_result(
            {
                "generation": old_mode,
                "mode": "serious",
                "current_model": "stale:32b",
                "ok": True,
            }
        )
        self.assertEqual(self.window.mode, "normal")
        self.assertTrue(self.window.mode_switching)
        self.window.apply_mode_result(
            {
                "generation": new_mode,
                "mode": "serious",
                "current_model": "current:32b",
                "ok": True,
            }
        )
        self.assertEqual(self.window.mode, "serious")
        self.assertFalse(self.window.mode_switching)

        old_memory = self.window._next_async_generation("memory")
        new_memory = self.window._next_async_generation("memory")
        self.window.focus_panel.set_memory("baseline")
        self.window.apply_memory_result(
            {"generation": old_memory, "ok": True, "summary": "stale"}
        )
        self.assertEqual(self.window.focus_panel.memory_editor.toPlainText(), "baseline")
        self.window.apply_memory_result(
            {"generation": new_memory, "ok": True, "summary": "current"}
        )
        self.assertEqual(self.window.focus_panel.memory_editor.toPlainText(), "current")

        old_core_memory = self.window._next_async_generation("core_memory")
        new_core_memory = self.window._next_async_generation("core_memory")
        self.window._next_async_generation("memory")
        self.window.focus_panel.set_core_memory("core baseline")
        self.window.apply_core_memory_result(
            {"generation": old_core_memory, "ok": True, "content": "core stale"}
        )
        self.assertEqual(
            self.window.focus_panel.core_memory_editor.toPlainText(),
            "core baseline",
        )
        self.window.apply_core_memory_result(
            {"generation": new_core_memory, "ok": True, "content": "core current"}
        )
        self.assertEqual(
            self.window.focus_panel.core_memory_editor.toPlainText(),
            "core current",
        )

        old_vision = self.window._next_async_generation("vision")
        new_vision = self.window._next_async_generation("vision")
        self.window.apply_vision_mode_result(
            {"generation": old_vision, "enabled": True, "ok": True}
        )
        self.assertFalse(self.window.vision_mode)
        self.window.apply_vision_mode_result(
            {"generation": new_vision, "enabled": True, "ok": True}
        )
        self.assertTrue(self.window.vision_mode)

    def test_focus_history_uses_latest_turns_in_chronological_order(self):
        self.window.turn_store.append_turn(
            request_id="old",
            user_text="old",
            assistant_text="old reply",
            mode="normal",
            model="model-old",
        )
        self.window.turn_store.append_turn(
            request_id="new",
            user_text="new",
            assistant_text="new reply",
            mode="serious",
            model="model-new",
        )
        self.window.refresh_focus_turns()
        self.assertEqual(
            [turn["request_id"] for turn in self.window.focus_panel._turns],
            ["old", "new"],
        )
        self.assertEqual(self.window.focus_panel.history_list.count(), 4)
        roles = [
            label.text()
            for label in self.window.focus_panel.history_list.findChildren(QLabel)
            if label.objectName() == "turnRole"
        ]
        self.assertEqual(roles, ["你", "Glossa", "你", "Glossa"])
        metadata = [
            label.text()
            for label in self.window.focus_panel.history_list.findChildren(QLabel)
            if label.objectName() == "turnMeta"
        ]
        self.assertEqual(sum("model-old" in value for value in metadata), 1)
        self.assertEqual(sum("model-new" in value for value in metadata), 1)

    def test_history_is_paged_and_long_text_starts_as_a_preview(self):
        turns = [
            {
                "request_id": f"turn-{index}",
                "user_text": "question",
                "assistant_text": "answer",
            }
            for index in range(45)
        ]
        self.window.focus_panel.set_active_tab("history")
        self.window.focus_panel.set_turns(turns)
        self.assertEqual(
            self.window.focus_panel.history_list.count(),
            self.window.focus_panel.HISTORY_PAGE_SIZE * 2,
        )
        self.assertFalse(self.window.focus_panel.history_more_button.isHidden())
        self.window.focus_panel.history_more_button.click()
        self.assertEqual(self.window.focus_panel.history_list.count(), 45 * 2)

        full_text = "很长的历史正文。" * 1000
        self.window.focus_panel.set_turns(
            [{"request_id": "long", "user_text": "question", "assistant_text": full_text}]
        )
        bodies = [
            label
            for label in self.window.focus_panel.history_list.findChildren(QLabel)
            if label.objectName() == "turnText"
        ]
        self.assertTrue(any("已折叠" in label.text() for label in bodies))
        expand = next(
            button
            for button in self.window.focus_panel.history_list.findChildren(QPushButton)
            if button.text() == "展开全文"
        )
        expand.click()
        self.assertTrue(any(label.text() == full_text for label in bodies))

    def test_focus_cursor_paging_reaches_turns_older_than_two_hundred(self):
        for index in range(205):
            self.window.turn_store.append_turn(
                request_id=f"turn-{index}",
                user_text=f"question {index}",
                assistant_text=f"answer {index}",
                evidence=(
                    [{"kind": "file", "path": f"C:/docs/{index}.txt"}]
                    if index % 2 == 0
                    else []
                ),
            )

        self.window.refresh_focus_turns()
        self.assertEqual(len(self.window.focus_panel._history_turns), 30)
        self.assertEqual(self.window.focus_panel.history_list.count(), 60)
        self.window.focus_panel.history_more_button.click()
        self.assertEqual(len(self.window.focus_panel._history_turns), 60)
        while self.window.focus_panel._history_has_more:
            self.window.load_older_history()
        self.assertEqual(len(self.window.focus_panel._history_turns), 205)
        self.assertEqual(self.window.focus_panel._history_turns[0]["request_id"], "turn-0")

        self.window.focus_panel.set_active_tab("sources")
        self.window.focus_panel.sources_more_button.click()
        self.assertEqual(len(self.window.focus_panel._source_turns), 80)
        while self.window.focus_panel._sources_have_more:
            self.window.load_older_sources()
        self.assertEqual(len(self.window.focus_panel._source_turns), 103)
        self.assertEqual(self.window.focus_panel._source_turns[0]["request_id"], "turn-0")

    def test_too_late_and_cancel_statuses_are_bound_to_their_request(self):
        class FakeResponse:
            def raise_for_status(self):
                return None

            def json(self):
                return {
                    "ok": True,
                    "request_id": "old-request",
                    "status": "committing",
                    "cancelled": False,
                    "too_late": True,
                }

        self.window.busy = True
        self.window.active_request_id = "old-request"
        self.window.conversation.set_busy(True)
        self.window.conversation.status_strip.set_elapsed(30)
        with patch.object(glossa_desktop.requests, "post", return_value=FakeResponse()):
            self.window.stop_active_request()
            self.window._join_workers(timeout=2.0)
        self.app.processEvents()
        self.assertEqual(
            self.window.conversation.status_strip._stage,
            "本轮已完成关键写入，无法暂停",
        )

        self.window.active_request_id = "new-request"
        self.window.conversation.status_strip.set_stage("新一轮正在生成")
        self.window.apply_stream_event(
            {
                "type": "status",
                "phase": "cancel_failed",
                "message": "旧轮停止失败",
                "request_id": "old-request",
            }
        )
        self.assertEqual(self.window.conversation.status_strip._stage, "新一轮正在生成")
        self.window.apply_stream_event(
            {
                "type": "status",
                "phase": "cancel_failed",
                "message": "新轮停止失败",
                "request_id": "new-request",
            }
        )
        self.assertEqual(self.window.conversation.status_strip._stage, "新轮停止失败")

    def test_active_response_is_closed_and_new_responses_are_rejected_during_shutdown(self):
        class FakeResponse:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

        response = FakeResponse()
        self.assertTrue(self.window._register_active_response(response))
        self.window._close_active_response()
        self.assertTrue(response.closed)

        rejected = FakeResponse()
        self.window.shutting_down = True
        self.assertFalse(self.window._register_active_response(rejected))
        self.assertTrue(rejected.closed)
        self.window.shutting_down = False

    def test_completed_turn_populates_history_and_cancelled_turn_does_not(self):
        self.window.inflight_draft = {"message": "给我代码", "attachments": ()}
        self.window.active_request_id = "turn-ok"
        self.window.busy = True
        self.window.apply_reply(
            {
                "ok": True,
                "reply": "完成。",
                "request_id": "turn-ok",
                "mode": "normal",
                "used_model": "qwen-test:14b",
                "latency_ms": 1200,
                "workspace": {
                    "kind": "code",
                    "title": "demo.py",
                    "language": "python",
                    "content": "print('ok')\n",
                },
                "_delivery": "completed",
            }
        )
        turns = self.window.turn_store.list_turns()
        self.assertEqual(len(turns), 1)
        self.assertEqual(self.window.code_workspace.editor.toPlainText(), "print('ok')\n")
        self.assertEqual(turns[0]["workspace"]["kind"], "code")
        self.assertEqual(turns[0]["workspace"]["content"], "print('ok')\n")

        self.window.code_workspace.clear_content()
        self.window.replay_workspace(turns[0]["workspace"])
        self.assertEqual(self.window.code_workspace.editor.toPlainText(), "print('ok')\n")

        self.window.inflight_draft = {"message": "再来", "attachments": ()}
        self.window.active_request_id = "turn-stop"
        self.window.busy = True
        self.window.stream_partial_text = "部分正文"
        self.window.set_ui_state(UiState.CONVERSATION, animate=False)
        self.window.set_bubble("部分正文")
        self.window.conversation.status_strip.body_toggle_button.click()
        self.window.apply_reply(
            {
                "ok": False,
                "reply": "已停止生成。",
                "request_id": "turn-stop",
                "error": "request_cancelled",
                "workspace": {},
                "_delivery": "completed",
            }
        )
        self.assertEqual(len(self.window.turn_store.list_turns()), 1)
        self.assertEqual(self.window.bubble_text, "部分正文")
        self.assertTrue(self.window.answer_collapsed)
        self.assertFalse(self.window.bubble.isVisible())
        self.assertEqual(
            self.window.conversation.status_strip.body_toggle_button.text(),
            "展开回答",
        )
        self.assertIn("未写入记忆", self.window.conversation.status_strip.stage_label.text())

    def test_fire_spirit_signal_priority(self):
        self.window.mode = "serious"
        self.window.backend_available = False
        self.window.unread_message = "有提醒"
        self.window.busy = True
        self.assertEqual(self.window._companion_signal(), "generating")
        self.window.busy = False
        self.assertEqual(self.window._companion_signal(), "unavailable")
        self.window.backend_available = True
        self.assertEqual(self.window._companion_signal(), "unread")
        self.window.unread_message = ""
        self.assertEqual(self.window._companion_signal(), "mode")

    def test_material_switches_across_daylight_lamplit_and_carbon(self):
        self.assertEqual(self.window.current_material(), "daylight")
        self.assertEqual(self.window.bubble.material, "daylight")

        self.window.set_mode_visual("serious")
        self.assertEqual(self.window.current_material(), "lamplit")
        self.assertEqual(self.window.bubble.material, "lamplit")
        self.assertEqual(self.window.conversation._material, "lamplit")
        self.assertEqual(self.window.focus_panel._material, "lamplit")

        self.window._activate_temporary_ui("temp-session-id")
        self.assertEqual(self.window.current_material(), "carbon")
        self.assertEqual(self.window.bubble.material, "carbon")
        self.assertEqual(self.window.conversation._material, "carbon")
        self.assertEqual(self.window.focus_panel._material, "carbon")

        self.window._restore_normal_ui()
        self.assertEqual(self.window.current_material(), "lamplit")
        self.window.set_mode_visual("normal")
        self.assertEqual(self.window.current_material(), "daylight")

    def test_bubble_tail_points_toward_character_side(self):
        self.window.set_bubble("朝向 Glossa 的火焰尾角测试。")
        self.window.bubble.resize(380, 180)
        self.window.bubble.set_side("left")
        tip_left = self.window.bubble.tail_tip_point()
        self.assertGreater(tip_left.x(), self.window.bubble.width() * 0.75)

        self.window.bubble.set_side("right")
        tip_right = self.window.bubble.tail_tip_point()
        self.assertLess(tip_right.x(), self.window.bubble.width() * 0.25)

    def test_idle_bubble_stops_ink_timer_to_preserve_zero_idle_gpu(self):
        self.window.set_bubble("静态文本不应保持定时器常驻。")
        self.assertFalse(self.window.bubble.ink_timer.isActive())

        self.window.busy = True
        self.window.apply_stream_event({"type": "text_delta", "delta": "流式墨迹渐显"})
        deadline = time.monotonic() + 0.5
        while self.window.bubble.ink_timer.isActive() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.02)
        self.assertFalse(self.window.bubble.ink_timer.isActive())

    def test_history_search_filter_filters_turns_in_place(self):
        self.window.focus_panel.set_active_tab("history")
        self.window.focus_panel.set_turns(
            [
                {"request_id": "t1", "user_text": "火灵在哪里", "assistant_text": "在手账旁边"},
                {"request_id": "t2", "user_text": "写一段 Python", "assistant_text": "print(42)"},
            ]
        )
        self.assertEqual(self.window.focus_panel.history_list.count(), 4)
        self.window.focus_panel.history_search_edit.setText("Python")
        visible = sum(
            1
            for i in range(self.window.focus_panel.history_list.count())
            if not self.window.focus_panel.history_list.item(i).isHidden()
        )
        self.assertEqual(visible, 1)
        self.window.focus_panel.history_search_edit.setText("")
        visible_after = sum(
            1
            for i in range(self.window.focus_panel.history_list.count())
            if not self.window.focus_panel.history_list.item(i).isHidden()
        )
        self.assertEqual(visible_after, 4)

    def test_latest_history_turn_is_fully_sized_and_scrolled_into_view(self):
        self.window.focus_panel.hide()
        self.window.focus_panel.set_active_tab("history")
        self.window.focus_panel.set_turns(
            [
                {
                    "request_id": "t1",
                    "user_text": "第一轮对话",
                    "assistant_text": "这是第一轮的回答。",
                },
                {
                    "request_id": "t2",
                    "user_text": "请详细说明为什么左侧展开的历史对话中最新一段内容以前会显示不全？",
                    "assistant_text": (
                        "## 历史卡片折行高度与滚动修复\n\n"
                        "1. **折行高度精算**：在面板未展开或动画起始帧时，按目标卡片宽度计算 `heightForWidth` 与富文本 `QTextDocument` 高度。\n"
                        "2. **列表项内边距补偿**：补偿 `QListWidget::item` 上下内边距，防止底部文字被裁切。\n"
                        "3. **动画收尾定位**：展开动画到达终态尺寸后自动重算高度并贴底滚动。"
                    ),
                },
            ]
        )
        # Simulate the 1x1 collapsed origin of the 140ms open animation followed by target geometry
        self.window.focus_panel.setGeometry(120, 120, 1, 1)
        self.window.focus_panel.show()
        self.app.processEvents()
        self.window.focus_panel.setGeometry(120, 120, 390, 420)
        self.window.focus_panel.ensure_latest_visible()
        self.app.processEvents()

        hist = self.window.focus_panel.history_list
        last_item = hist.item(hist.count() - 1)
        last_card = hist.itemWidget(last_item)
        self.assertIsNotNone(last_card)
        required_h = last_card.layout().totalHeightForWidth(last_card.width())
        self.assertGreaterEqual(last_card.height(), required_h)
        bar = hist.verticalScrollBar()
        self.assertEqual(bar.value(), bar.maximum())


if __name__ == "__main__":
    unittest.main()
