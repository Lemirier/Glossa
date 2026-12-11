from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QInputMethodEvent, QKeyEvent, QMouseEvent, QTextCursor, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QLayout, QPushButton

import glossa_desktop
from glossa_frontend import AutoGrowTextEdit, TurnStatusStrip
from glossa_ui_state import OverlayAnchor, UiState
from turn_store import TurnStore


class AnswerReaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from glossa_frontend import AnswerReader
        from glossa_ui_state import DesktopTurn

        directory = tempfile.TemporaryDirectory(prefix="glossa-reader-")
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        settings_path = patch("glossa_frontend.resolve_data_dir", return_value=self.directory)
        settings_path.start()
        self.addCleanup(settings_path.stop)
        self.reader = AnswerReader(None)
        self.addCleanup(self.reader.close)
        self.addCleanup(self.reader.clear_turn)
        self.turn = DesktopTurn(body="# 推导\n\n公式 $x^2$。\n\n```python\ndef f():\n    return 42\n```",
                                mode="takeover")
        self.reader.open_turn(self.turn, "sovereign", QRect(0, 0, 900, 650))
        self.app.processEvents()

    def test_toolbar_wheel_and_keyboard_reflow_formulas_and_persist(self):
        from PySide6.QtCore import QSettings
        from glossa_frontend import AnswerReader

        def formula_width():
            block = self.reader.editor.document().begin()
            while block.isValid():
                iterator = block.begin()
                while not iterator.atEnd():
                    fmt = iterator.fragment().charFormat()
                    if fmt.isImageFormat() and not fmt.isAnchor():
                        return fmt.toImageFormat().width()
                    iterator += 1
                block = block.next()
            self.fail("公式没有渲染成图片")

        reader = self.reader
        self.assertEqual(reader.font_size, 16)
        original_width = formula_width()
        QTest.keyClick(reader.editor, Qt.Key_Equal, Qt.ControlModifier)
        self.assertEqual(reader.font_size, 17)
        self.assertGreater(formula_width(), original_width)
        wheel = QWheelEvent(QPointF(4, 4), QPointF(4, 4), QPoint(), QPoint(0, 240),
                            Qt.NoButton, Qt.ControlModifier, Qt.NoScrollPhase, False)
        QApplication.sendEvent(reader.editor.viewport(), wheel)
        self.assertEqual(reader.size_label.text(), "19 px")
        self.assertEqual(reader.editor.document().defaultFont().pixelSize(), 19)
        QTest.keyClick(reader.editor, Qt.Key_Minus, Qt.ControlModifier)
        self.assertEqual(reader.font_size, 18)
        reader.larger.click()
        self.assertEqual(reader.font_size, 19)
        reader.smaller.click()
        self.assertEqual(reader.font_size, 18)
        for _ in range(20):
            reader.larger.click()
        self.assertEqual(reader.font_size, 26)
        self.assertFalse(reader.larger.isEnabled())
        ini = QSettings(str(self.directory / "desktop.ini"), QSettings.IniFormat)
        self.assertEqual(int(ini.value("reader/font_size")), 26)
        reopened = AnswerReader(None)
        self.assertEqual(reopened.font_size, 26)
        reopened.deleteLater()
        for _ in range(20):
            reader.smaller.click()
        self.assertEqual(reader.font_size, 12)
        self.assertFalse(reader.smaller.isEnabled())
        QTest.keyClick(reader.editor, Qt.Key_0, Qt.ControlModifier)
        self.assertEqual(reader.font_size, 16)
        self.assertEqual(original_width, formula_width())

    def test_raw_markdown_copy_and_both_save_dialogs(self):
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QDialog
        from glossa_frontend import render_answer_card_image

        self.reader.copy_markdown_button.click()
        self.assertEqual(self.app.clipboard().text(), self.turn.body)
        with patch("glossa_frontend.QFileDialog", autospec=True) as chooser:
            dialog = chooser.return_value
            dialog.exec.return_value = QDialog.DialogCode.Rejected
            self.reader.export_md_button.click()
            self.assertFalse(list(self.directory.glob("*.md")))
            dialog.exec.return_value = QDialog.DialogCode.Accepted
            md_path = self.directory / "回答.md"
            png_path = self.directory / "回答.png"
            dialog.selectedFiles.side_effect = [[str(md_path)], [str(png_path)]]
            self.reader.export_md_button.click()
            self.reader.export_png_button.click()
            self.assertEqual(md_path.read_bytes(), self.turn.body.encode("utf-8"))
            result = QImage(str(png_path))
            expected = render_answer_card_image(self.turn.body, "sovereign", "takeover")
            self.assertFalse(result.isNull())
            self.assertEqual(result.convertToFormat(expected.format()), expected)

    def test_long_card_includes_last_paragraph_formula_footer_and_opaque_material(self):
        from PySide6.QtGui import QColor
        from glossa_frontend import render_answer_card_image
        from glossa_theme import get_palette

        body = self.turn.body + "\n\n" + "段落 " * 160
        for material in ("daylight", "lamplit", "carbon", "sovereign"):
            with self.subTest(material=material):
                card = render_answer_card_image(body, material, "serious", width=320)
                self.assertEqual(card.width(), 640)
                self.assertFalse(card.hasAlphaChannel())
                self.assertEqual(card.pixelColor(0, 0), QColor(get_palette(material).paper))
                self.assertGreater(card.height(), card.width())
        card = render_answer_card_image(body, "sovereign", "serious", width=320)
        other_mode = render_answer_card_image(body, "sovereign", "normal", width=320)
        self.assertNotEqual(card.copy(0, card.height() - 80, 640, 80),
                            other_mode.copy(0, card.height() - 80, 640, 80))
        ending = render_answer_card_image(body + "\n\n最后一行", "sovereign", "serious", width=320)
        self.assertGreater(ending.height(), card.height())
        with_formula = render_answer_card_image("$$x^2$$", width=320)
        blank = render_answer_card_image("", width=320)
        self.assertNotEqual(with_formula.copy(64, 64, 512, 32), blank.copy(64, 64, 512, 32))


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
            patch("glossa_frontend.resolve_data_dir", return_value=Path(self.temp_dir.name)),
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

    def test_ring_slider_remembers_each_mode_and_snapshots_effort_before_sending(self):
        w = self.window
        control = w.reasoning_control
        self.assertGreater(control.y(), w.renderer.mode_button_rect().bottom())
        self.assertTrue(w.rect().contains(control.geometry()))
        self.assertEqual(control.effort, "medium")
        control.slider.setValue(2)
        w.set_mode_visual("serious")
        self.assertEqual(control.effort, "xhigh")
        control.slider.setValue(0)
        w.set_mode_visual("casual")
        self.assertEqual(control.effort, "medium")
        w.set_mode_visual("normal")
        self.assertEqual(control.effort, "low")
        with patch.object(w, "_start_worker") as worker:
            w.send_payload({"message": "hello"})
        control.slider.setValue(5)
        with patch("glossa_desktop.requests.post", side_effect=ConnectionError) as post:
            worker.call_args.args[0]()
        self.assertEqual(post.call_args.kwargs["json"]["reasoning_effort"], "low")
        self.assertEqual(post.call_args.kwargs["json"]["mode"], "normal")
        w.set_mode_visual("serious")
        self.assertEqual(control.effort, "low")
        with patch("glossa_frontend.resolve_data_dir", return_value=Path(self.temp_dir.name)):
            reopened = glossa_desktop.ReasoningControl(w)
        self.assertEqual(reopened.effort, "xhigh")

    def test_strata_switch_preloads_on_click_and_only_marks_serious_requests(self):
        w = self.window
        w.show_input()
        button = w.conversation.strata_button
        self.assertTrue(button.isHidden())
        w.set_mode_visual("serious")
        self.settle()
        self.assertTrue(button.isVisible())
        self.assertFalse(button.isChecked())
        plus = w.conversation.attachment_button
        for draft in ("单行", "一\n二\n三"):
            w.entry.setText(draft)
            self.settle()
            self.assertEqual(button.geometry().center().y(), plus.geometry().center().y())
            self.assertLess(button.geometry().right(), plus.x())
            self.assertLess(plus.geometry().right(), w.entry.x())
        with patch.object(w, "_start_worker") as worker, patch("glossa_desktop.requests.post") as post:
            post.return_value.json.return_value = {"ok": True}
            QTest.mouseClick(button, Qt.LeftButton)
            worker.call_args.args[0]()
            token = post.call_args.kwargs["json"]["request_id"]
            self.assertEqual(post.call_args.kwargs["json"], {"request_id": token, "enabled": True})
            self.assertIn("已开启", button.toolTip())
            w.send_payload({"message": "你好"})
            post.side_effect = ConnectionError
            worker.call_args.args[0]()
            self.assertTrue(post.call_args.kwargs["json"]["strata"])
            post.side_effect = None
            w.set_mode_visual("normal")
            worker.call_args.args[0]()
            self.assertEqual(post.call_args.kwargs["json"], {"request_id": token, "enabled": False})
            w._strata_prepared(token, True)
            self.assertTrue(button.isHidden())
            w.set_mode_visual("serious")
            self.assertFalse(button.isChecked())
            self.assertEqual(button.toolTip(), "启动 Strata 高速处理")

    def test_reasoning_bar_selects_each_drawn_stop_by_mouse_and_keyboard(self):
        from chat_modes import EFFORT_LABELS, MODE_EFFORTS

        self.enterContext(patch.object(self.window, "_post_mode_preference"))
        control = self.window.reasoning_control
        slider = control.slider
        self.assertEqual(slider.size(), control.size())
        for mode, levels in MODE_EFFORTS.items():
            self.window.set_mode_visual(mode)
            if mode == "takeover":
                levels = levels * 2
            for i, effort in enumerate(levels):
                x = round(slider.INSET + i * (slider.width() - 2 * slider.INSET) / (len(levels) - 1))
                QTest.mouseClick(slider, Qt.LeftButton, pos=QPoint(x, slider.height()//2))
                self.assertEqual(control.effort, effort)
                if mode == "takeover":
                    self.assertEqual(control.model_variant, "sol" if i < 3 else "astra")
                self.assertIn(EFFORT_LABELS[effort], slider.toolTip())
            QTest.keyClick(slider, Qt.Key_Home)
            QTest.keyClick(slider, Qt.Key_Right)
            self.assertEqual(control.effort, levels[1])
            QTest.mousePress(slider, Qt.LeftButton, pos=QPoint(2, 20))
            QTest.mouseMove(slider, QPoint(slider.width()-2, 20))
            QTest.mouseRelease(slider, Qt.LeftButton, pos=QPoint(slider.width()-2, 20))
            self.assertEqual(control.effort, levels[-1])
            control.apply_material("carbon")
            self.assertTrue(slider.carbon)
            self.assertEqual(control.effort, levels[-1])

    def test_takeover_choice_is_remembered_and_snapshotted_when_sending(self):
        w = self.window
        w.takeover_models.update(sol="model-a", astra="model-b")
        w.set_mode_visual("takeover")
        control = w.reasoning_control
        with patch.object(w, "_post_mode_preference"), patch.object(w, "_start_worker") as worker:
            control.slider.setValue(4)
            w.set_mode_visual("normal")
            w.set_mode_visual("takeover")
            self.assertEqual((control.model_variant, control.effort), ("astra", "high"))
            self.assertEqual(w.current_model_name, "model-b")
            w.send_payload({"message": "接着第三步"})
            control.slider.setValue(0)
            self.assertEqual(w.turn.model, "model-b")
            self.assertEqual(w.current_model_name, "model-a")
            with patch("glossa_desktop.requests.post", side_effect=ConnectionError) as post:
                worker.call_args.args[0]()
        sent = post.call_args.kwargs["json"]
        self.assertEqual((sent["mode"], sent["model_variant"], sent["reasoning_effort"]),
                         ("takeover", "astra", "high"))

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
        fire_local = self.window.renderer.mode_button_rect().topLeft() + QPointF(24, 69)
        fire_global = QPointF(self.window.mapToGlobal(fire_local.toPoint()))

        self.window.mouseMoveEvent(
            self.mouse_event(QEvent.Type.MouseMove, fire_local, fire_global)
        )
        self.assertEqual(self.window.pos(), before)
        self.assertTrue(self.window.companion_hover)
        self.assertEqual(self.window.toolTip(), "认真思考 · 32B")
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
        fire_local = self.window.renderer.mode_button_rect().topLeft() + QPointF(24, 69)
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

    def test_maple_demo_closes_the_gap_without_sending_a_turn(self):
        from glossa_maple import CYCLE_END, ROOT, TIP, flight_point

        w = self.window
        panel = glossa_desktop.GlossaContextPanel(w)
        demo = next(b for b in panel.findChildren(QPushButton) if b.text() == "演示生成")
        original_mode = w.mode
        with patch.object(w, "_start_worker") as worker:
            demo.click()
            started = w.maple_started
            self.assertLess(w._render_state(time.monotonic()).maple_age, .3)
            w.play_maple_demo()
            self.assertEqual(started, w.maple_started)
            worker.assert_not_called()
        self.assertEqual(w.mode, original_mode)
        self.assertFalse(w.busy)
        self.assertEqual(w.ui_state, UiState.SILENT)
        self.assertEqual(flight_point(0), TIP)
        self.assertEqual(flight_point(1), ROOT)
        self.assertTrue(w._on_maple(w.renderer.mode_button_rect().center()))
        w.maple_started -= CYCLE_END + 1
        with patch.object(w, "_start_worker"):
            w.send_payload({"message": "test"})
        self.assertTrue(w.busy)
        self.assertLess(w._render_state(time.monotonic()).maple_age, .3)
        self.assertEqual(w._companion_signal(), "generating")

    def test_maple_circle_keeps_empty_pixels_clickable_during_regrowth(self):
        w = self.window
        center = w.renderer.mode_button_rect().center()
        inside = (center, center + QPointF(77, 0), center + QPointF(-55, -55))
        corner = center + QPointF(70, -70)
        w.maple_started = time.monotonic() - 2
        image = w.grab().toImage()
        def alpha(point):
            pixel = (point * image.devicePixelRatio()).toPoint()
            return image.pixelColor(pixel).alpha()

        with patch.object(w, "toggle_serious_mode") as toggle:
            for point in inside:
                self.assertTrue(w._on_maple(point))
                self.assertGreater(alpha(point), 0)
                w.mousePressEvent(self.mouse_event(
                    QEvent.Type.MouseButtonPress, point, QPointF(w.mapToGlobal(point.toPoint())),
                    button=Qt.MouseButton.LeftButton, buttons=Qt.MouseButton.LeftButton,
                ))
            self.assertEqual(toggle.call_count, len(inside))
        self.assertEqual(alpha(center), 1)
        self.assertFalse(w._on_maple(corner))
        self.assertEqual(alpha(corner), 0)

    def test_maple_quivers_only_for_a_confirmed_user_switch(self):
        w = self.window
        w.apply_mode_change("serious", "model", "", "", True, "")
        self.assertEqual(w.maple_quivered, float("-inf"))
        w.mode_switching = True
        w.apply_mode_change("normal", "model", "", "", True, "")
        acknowledged = w.maple_quivered
        self.assertLess(w._render_state(time.monotonic()).maple_quiver, .3)
        self.assertEqual(w.ui_state, UiState.SILENT)
        w.apply_mode_change("normal", "model", "", "", True, "")
        self.assertEqual(w.maple_quivered, acknowledged)

    def test_single_pat_waits_for_double_click_and_excludes_empty_pixels_and_ring(self):
        w = self.window
        face, empty = QPointF(226, 440), QPointF(32, 273)
        left = Qt.MouseButton.LeftButton

        def click(point):
            screen = QPointF(w.mapToGlobal(point.toPoint()))
            w.mousePressEvent(self.mouse_event(QEvent.MouseButtonPress, point, screen, button=left, buttons=left))
            w.mouseReleaseEvent(self.mouse_event(QEvent.MouseButtonRelease, point, screen, button=left))

        with (
            patch.object(glossa_desktop, "animations_enabled", return_value=True),
            patch("glossa_desktop.time.monotonic", return_value=w.start_time + 2.) as clock,
            patch.object(w, "show_input") as open_dialog,
            patch.object(w, "toggle_serious_mode") as switch,
        ):
            start = clock() + QApplication.doubleClickInterval() / 1000.
            click(face)
            self.assertEqual(w._render_state(start - .01).pat_progress, 1.)
            self.assertAlmostEqual(w._render_state(start + .24).pat_progress, .5)
            self.assertEqual(w._render_state(start + .49).pat_progress, 1.)
            open_dialog.assert_not_called()
            screen = QPointF(w.mapToGlobal(face.toPoint()))
            w.mouseDoubleClickEvent(self.mouse_event(QEvent.MouseButtonDblClick, face, screen, button=left, buttons=left))
            w.mouseReleaseEvent(self.mouse_event(QEvent.MouseButtonRelease, face, screen, button=left))
            open_dialog.assert_called_once_with()
            self.assertEqual(w._render_state(start + .24).pat_progress, 1.)
            click(empty)
            self.assertEqual(w._render_state(start + .24).pat_progress, 1.)
            click(w.renderer.mode_button_rect().center())
            switch.assert_called_once_with()
            self.assertEqual(w._render_state(start + .24).pat_progress, 1.)
            with patch.object(glossa_desktop, "animations_enabled", return_value=False):
                click(face)
                self.assertEqual(w._render_state(start + .24).pat_progress, 1.)

    def test_drag_sway_tracks_velocity_and_rebounds_once_without_moving_the_window(self):
        w = self.window
        face = QPointF(226, 440)
        screen = QPointF(w.mapToGlobal(face.toPoint()))
        left = Qt.MouseButton.LeftButton
        with (
            patch.object(glossa_desktop, "animations_enabled", return_value=True),
            patch("glossa_desktop.time.monotonic", return_value=w.start_time + 2.) as clock,
        ):
            w.mousePressEvent(self.mouse_event(QEvent.MouseButtonPress, face, screen, button=left, buttons=left))
            before = w.pos()
            w.mouseMoveEvent(self.mouse_event(QEvent.MouseMove, face, screen + QPointF(1, 0), buttons=left))
            self.assertEqual(w.pos(), before)
            for step in range(1, 5):
                clock.return_value += .02
                mouse = screen + QPointF(18 * step, -9 * step)
                w.mouseMoveEvent(self.mouse_event(QEvent.MouseMove, face, mouse, buttons=left))
                lean = w._render_state(clock()).drag_lean
                self.assertGreater(lean, 0.)
                self.assertLess(lean, 1.)
                self.assertLess(w._render_state(clock()).drag_vertical, 0.)
            with patch.object(glossa_desktop, "animations_enabled", return_value=False):
                self.assertEqual(w._render_state(clock()).drag_lean, 0.)
                self.assertEqual(w._render_state(clock()).drag_vertical, 0.)
            w.mouseReleaseEvent(self.mouse_event(QEvent.MouseButtonRelease, face, mouse, button=left))
            self.assertAlmostEqual(w._render_state(clock()).drag_lean, lean)
            rebound = w._render_state(clock() + .23).drag_lean
            self.assertLess(rebound, 0.)
            self.assertLess(abs(rebound), lean)
            self.assertEqual(w._render_state(clock() + .48).drag_lean, 0.)
            self.assertEqual(w._render_state(clock() + QApplication.doubleClickInterval() / 1000. + .24).pat_progress, 1.)
            released = w.pos()
            w.tick()
            self.assertEqual(w.pos(), released)

    def test_desktop_audio_switch_persists_in_desktop_ini(self):
        from PySide6.QtCore import QSettings

        w = self.window
        self.assertTrue(w.audio_enabled)
        ini = Path(self.temp_dir.name) / "desktop.ini"
        for before, enabled in (("关闭桌面音效", False), ("开启桌面音效", True)):
            panel = glossa_desktop.GlossaContextPanel(w)
            self.assertEqual(panel.audio_btn.text(), before)
            panel.audio_btn.click()
            self.assertEqual(w.audio_enabled, enabled)
            self.assertTrue(ini.is_file())
            saved = QSettings(str(ini), QSettings.IniFormat)
            self.assertEqual(saved.value("audio/enabled", type=bool), enabled)

    def test_desktop_sounds_follow_user_actions_and_successful_reply_only(self):
        w = self.window
        with (
            patch.object(glossa_desktop, "play_sound") as sound,
            patch.object(w, "_post_mode_preference"),
            patch.object(w, "persist_turn_record"),
        ):
            w.apply_mode_change("casual", "model", "", "", True, "")
            sound.assert_not_called()
            w.toggle_serious_mode()
            sound.assert_called_once_with("sovereign_enter", enabled=True)
            w.reasoning_control.slider.setValue(3)
            w.reasoning_control.slider.setValue(5)
            self.assertEqual(sound.call_count, 2)
            sound.assert_called_with("astra_resonance", enabled=True)
            w.toggle_serious_mode()
            sound.assert_called_with("maple_switch", enabled=True)
            w.toggle_desktop_audio()
            w.toggle_serious_mode()
            sound.assert_called_with("maple_switch", enabled=False)
            w.toggle_desktop_audio()
            sound.reset_mock()
            w.turn.request_id, w.turn.busy = "current", True
            result = {"ok": True, "request_id": "current", "reply": "完成"}
            w.apply_reply(dict(result, request_id="stale"))
            sound.assert_not_called()
            w.apply_reply(result)
            w.apply_reply(result)
            sound.assert_called_once_with("reply_done", enabled=True)
            for extra in ({"error": "request_cancelled"}, {"_delivery": "interrupted"}, {"ok": False},
                          {"new_conversation": True}):
                w.turn.request_id, w.turn.busy = "current", True
                w.apply_reply({**result, **extra})
            self.assertEqual(sound.call_count, 1)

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
        self.assertEqual(strip.mode_label.toolTip(), "认真思考 · 27B")
        self.assertTrue(strip.mode_label.isHidden())
        strip.set_mode_model("normal", "qwen2.5:1.5b")
        self.assertEqual(strip.mode_label.toolTip(), "默认 · 1.5B")
        strip.set_mode_model("normal", "someone/custom-model")
        self.assertEqual(strip.mode_label.toolTip(), "默认 · custom-model")
        strip.deleteLater()

        self.window.mode = "normal"
        self.window.normal_model_name = shared
        self.assertEqual(self.window.mode_label_text(), "默认 · 27B")
        mode, current, normal, serious = self.window.parse_mode_payload(
            {"mode": "casual", "used_model": shared}
        )
        self.window.apply_mode_change(mode, current, normal, serious, True, "")
        self.assertEqual(self.window.mode, "casual")
        self.assertEqual(self.window.mode_label_text(), "闲的没事 · 27B")
        self.window.mode = "serious"
        self.window.serious_model_name = shared
        self.assertEqual(self.window.mode_label_text(), "认真思考 · 27B")
        self.window.serious_model_name = "custom-model"
        self.window.current_model_name = ""
        self.assertEqual(self.window.mode_label_text(), "认真思考")
        self.assertEqual(self.window.mode_status_label(), "认真思考")
        self.assertNotIn("当前模式", self.window.mode_status_label())

    def test_status_and_menu_use_local_fonts_without_changing_prose(self):
        strip = self.window.conversation.status_strip
        for material in ("daylight", "lamplit", "carbon", "sovereign"):
            with self.subTest(material=material):
                strip.apply_material(material)
                strip.ensurePolished()
                for label, family, size in ((strip.mode_label, "Segoe UI", 12),
                                            (strip.voice_label, "KaiTi", 14),
                                            (strip.stage_label, "Noto Sans SC", 12)):
                    self.assertEqual(label.font().families()[0], family)
                    self.assertEqual(label.font().pixelSize(), size)
        panel = glossa_desktop.GlossaContextPanel(self.window)
        self.addCleanup(panel.deleteLater)
        panel.ensurePolished()
        self.assertEqual(panel.status_label.font().families(), panel.font().families())
        for button in panel.findChildren(QPushButton):
            self.assertEqual(button.font().families()[0], "Noto Sans SC")
            self.assertEqual(button.font().pixelSize(), 13)

    def test_status_strip_selects_the_sovereign_voice_by_material_or_mode(self):
        strip = TurnStatusStrip()
        self.addCleanup(strip.deleteLater)
        self.assertGreaterEqual(len(set(strip.SOVEREIGN_GENERATION_PHRASES)), 14)
        self.assertGreaterEqual(len(set(strip.SOVEREIGN_COMPLETION_PHRASES)), 10)
        for phrase in strip.SOVEREIGN_COMPLETION_PHRASES:
            self.assertNotRegex(phrase, r"token|\{count\}")
        strip.set_busy(True)
        for mode in ("casual", "normal", "serious", "takeover"):
            for material in ("daylight", "carbon", "sovereign"):
                with self.subTest(mode=mode, material=material):
                    strip.set_mode_model(mode, "test-model")
                    strip.apply_material(material)
                    pool = (strip.SOVEREIGN_GENERATION_PHRASES if mode == "takeover"
                            or material == "sovereign" else strip.GENERATION_PHRASES)
                    first = strip.voice_label.text()
                    self.assertIn(first, pool)
                    strip.phrase_timer.timeout.emit()
                    second = strip.voice_label.text()
                    self.assertIn(second, pool)
                    self.assertNotEqual(first, second)
        strip.set_stage("正在保存回复…")
        strip.set_mode_model("normal", "test-model")
        strip.apply_material("daylight")
        self.assertEqual(strip.stage_label.text(), "正在保存回复…")
        strip.set_stage("")
        self.assertIn(strip.voice_label.text(), strip.GENERATION_PHRASES)
        strip.clear_turn()

    def test_completed_turn_keeps_its_metadata_when_the_character_changes(self):
        w = self.window
        strip = w.conversation.status_strip
        w.temporary_mode = True  # Both characters use the carbon material.
        w.set_mode_visual("takeover")
        strip.set_mode_model("takeover", "Astra")
        strip.set_output_tokens(73, True)
        strip.finish_timing(65, completed=True)

        def check_voice(phrases):
            self.assertEqual(strip.mode_label.text(), "1:05  ·  约 73 tokens")
            self.assertIn(strip.voice_label.text(), phrases)

        check_voice(strip.SOVEREIGN_COMPLETION_PHRASES)
        w.set_mode_visual("normal")
        check_voice(strip.COMPLETION_PHRASES)
        self.assertIn("第四态 · Astra", strip.mode_label.toolTip())
        w.set_mode_visual("takeover")
        check_voice(strip.SOVEREIGN_COMPLETION_PHRASES)
        chosen = strip.voice_label.text()
        w.sync_material()
        strip.finish_timing(65, completed=True)
        self.assertEqual(strip.voice_label.text(), chosen)
        w.set_mode_visual("normal")
        w.current_model_name = "Inkling"
        with patch.object(w, "_start_worker"):
            w.send_payload({"message": "继续"})
        w.apply_stream_event({"type": "status", "phase": "generating"})
        w.apply_stream_event({"type": "token_usage", "output_tokens": 73, "estimated": True})
        w.set_mode_visual("takeover")
        self.assertIn(strip.voice_label.text(), strip.SOVEREIGN_GENERATION_PHRASES)
        w.apply_reply({"ok": True, "request_id": w.active_request_id, "reply": "完成",
                       "mode": "normal", "used_model": "Inkling", "latency_ms": 65000})
        check_voice(strip.SOVEREIGN_COMPLETION_PHRASES)
        self.assertIn("默认 · Inkling", strip.mode_label.toolTip())

    def test_status_strip_caps_chips_and_keeps_stage_out_of_body(self):
        strip = TurnStatusStrip()
        strip.set_evidence(
            [{"label": f"source-{index}", "detail": f"detail-{index}"} for index in range(7)]
        )
        buttons = strip.evidence_host.findChildren(QPushButton)
        self.assertEqual(len(buttons), strip.MAX_EVIDENCE_CHIPS)
        self.assertEqual(buttons[-1].text(), "…")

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

    def test_stop_is_immediate_and_duplicate_clicks_share_one_request(self):
        with patch.object(self.window, "_start_worker") as start:
            self.window.entry.setText("  保留原问题  ")
            self.window.send_message()
            strip = self.window.conversation.status_strip
            self.assertTrue(strip.stop_button.isEnabled())
            self.assertEqual(strip.stop_button.text(), "停止生成")
            strip.stop_button.click()
            self.window.stop_active_request()
            self.assertEqual(start.call_count, 2)  # chat + one cancel
            self.assertFalse(strip.stop_button.isEnabled())
            rid = self.window.turn.request_id
            self.window.apply_stream_event({"type": "status", "phase": "cancel_failed",
                                            "message": "可以重试", "request_id": rid})
            self.assertTrue(strip.stop_button.isEnabled())
            strip.stop_button.click()
            self.assertEqual(start.call_count, 3)
            self.window.apply_reply({"request_id": rid, "error": "request_cancelled"})
            self.assertEqual(self.window.entry.text(), "  保留原问题  ")
            self.assertFalse(self.window.busy)

    def test_stop_ack_restores_attachments_before_stream_finishes(self):
        workers = []
        path = Path(self.temp_dir.name) / "example.txt"
        with patch.object(self.window, "_start_worker", side_effect=lambda fn, name: workers.append(fn)):
            self.window.send_payload({"message": "原问题"}, draft={"message": "原问题", "attachments": (path,)})
            rid = self.window.turn.request_id
            self.window.apply_stream_event({"type": "text_delta", "request_id": rid, "delta": "部分回答"})
            self.window.stop_active_request()
        ack = Mock()
        ack.json.return_value = {"cancelled": True, "status": "cancellation_requested"}
        with patch.object(glossa_desktop.requests, "post", return_value=ack) as post:
            workers[-1]()
        self.app.processEvents()
        self.assertEqual(post.call_args.kwargs["json"], {"request_id": rid, "allow_early": True})
        self.assertFalse(self.window.busy)
        self.assertEqual(self.window.attachment_paths, [path])
        self.assertEqual(self.window.entry.text(), "原问题")
        self.window.entry.setText("重新编辑")
        self.window.apply_reply({"request_id": rid, "error": "request_cancelled"})
        self.assertEqual(self.window.entry.text(), "重新编辑")
        self.assertEqual(self.window.turn.body, "部分回答")

    def test_previous_result_cannot_finish_a_new_turn(self):
        with patch.object(self.window, "_start_worker"):
            self.window.send_payload({"message": "第一轮"})
            first = self.window.turn.request_id
            self.window.apply_reply({"ok": True, "request_id": first, "reply": "完成"})
            self.window.send_payload({"message": "第二轮"})
            self.window.apply_reply({"request_id": first, "error": "request_cancelled"})
            self.assertTrue(self.window.busy)
            self.assertNotEqual(self.window.turn.request_id, first)
            self.assertEqual(self.window.turn.body, "")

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
        star = self.window.conversation.status_strip.expand_button
        self.assertFalse(button.isVisible())

        self.window.set_bubble("这段回答可以单独收起，输入框仍然留在原位。")
        self.settle()
        self.assertTrue(self.window.bubble.isVisible())
        self.assertTrue(button.isVisible())
        self.assertEqual(button.text(), "收起气泡")
        self.assertEqual(button.accessibleName(), "收起气泡")
        self.assertIs(button.parentWidget(), self.window.bubble)
        self.assertGreater(button.x(), self.window.bubble.width() // 2)
        self.assertLessEqual(button.geometry().bottom(), self.window.bubble.text_edit.y())
        before_height = self.window.conversation.height()
        before_bottom = self.window.conversation.geometry().bottom()
        before_side = self.window.overlay_side
        before_entry_bottom = self.window.entry.mapToGlobal(
            self.window.entry.rect().bottomLeft()
        ).y()

        # First click on gear collapses the bubble only; gear becomes '收起对话框', star becomes '展开气泡'
        button.click()
        self.settle(0.05)
        self.assertEqual(self.window.ui_state, UiState.CONVERSATION)
        self.assertFalse(self.window.bubble.isVisible())
        self.assertTrue(self.window.conversation.status_strip.isVisible())
        self.assertTrue(self.window.entry.isVisible())
        self.assertEqual(self.window.bubble_text, "这段回答可以单独收起，输入框仍然留在原位。")
        self.assertEqual(button.text(), "收起对话框")
        self.assertEqual(button.accessibleName(), "收起对话框")
        self.assertTrue(star.isVisible())
        self.assertEqual(star.text(), "展开气泡")
        self.assertEqual(star.accessibleName(), "展开气泡")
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
        self.assertEqual(button.text(), "收起对话框")
        self.assertTrue(star.isVisible())
        self.assertEqual(star.text(), "展开气泡")

        # Clicking star expands the collapsed bubble back
        star.click()
        self.settle(0.05)
        self.assertTrue(self.window.bubble.isVisible())
        self.assertEqual(button.text(), "收起气泡")
        self.assertEqual(self.window.bubble.text_edit.toPlainText(), self.window.bubble_text)

        self.window.show_focus("history")
        self.settle()
        self.window.step_back_ui()
        self.settle()
        self.assertTrue(self.window.bubble.isVisible())
        self.assertEqual(button.text(), "收起气泡")

        # Clicking gear once collapses bubble; clicking gear a second time collapses the whole dialog to SILENT
        button.click()
        self.settle(0.05)
        self.assertEqual(self.window.ui_state, UiState.CONVERSATION)
        self.assertTrue(self.window.answer_collapsed)
        button.click()
        self.settle()
        self.assertEqual(self.window.ui_state, UiState.SILENT)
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
        star = self.window.conversation.status_strip.expand_button
        self.assertTrue(self.window.bubble.isVisible())

        button.click()
        self.window.apply_stream_event({"type": "text_delta", "delta": "第二段"})
        self.assertEqual(self.window.bubble_text, "第一段第二段")
        self.assertEqual(self.window.bubble.text_edit.toPlainText(), "第一段第二段")
        self.assertFalse(self.window.bubble.isVisible())
        self.assertEqual(button.text(), "收起对话框")
        self.assertTrue(star.isVisible())
        self.assertEqual(star.text(), "展开气泡")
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
        self.assertEqual(button.text(), "收起气泡")

    def test_long_body_is_bounded_and_expand_opens_current_turn(self):
        self.window.show_input()
        self.settle()
        self.window.set_bubble("很长的回答。" * 1000, follow_tail=True)
        self.app.processEvents()
        area = self.window._screen_area()
        self.assertIsNotNone(area)
        self.assertLessEqual(self.window.bubble.height(), int(area.height() * 0.40) + 1)
        self.assertTrue(self.window.bubble.overflow)
        star = self.window.conversation.status_strip.expand_button
        self.assertTrue(star.isVisible())
        self.assertEqual(star.text(), "展开全文")

        # Collapse bubble with gear -> star stays visible as '展开气泡'
        self.window.conversation.status_strip.body_toggle_button.click()
        self.settle(0.05)
        self.assertFalse(self.window.bubble.isVisible())
        self.assertTrue(star.isVisible())
        self.assertEqual(star.text(), "展开气泡")

        # First click on star expands bubble -> star switches back to '展开全文'
        star.click()
        self.settle(0.05)
        self.assertTrue(self.window.bubble.isVisible())
        self.assertTrue(star.isVisible())
        self.assertEqual(star.text(), "展开全文")

        # Second click on star (bubble already open) opens full AnswerReader
        star.click()
        self.settle()
        self.assertEqual(self.window.ui_state, UiState.CONVERSATION)
        self.assertTrue(self.window.reader.isVisible())
        self.assertEqual(self.window.reader.editor.toPlainText(), self.window.turn.body)
        self.assertFalse(self.window.focus_panel.isVisible())

    def test_stream_reader_and_bubble_preserve_scroll_through_math_and_stop(self):
        self.window.show_input()
        self.settle()
        draft = {"message": "推导", "attachments": (Path(self.temp_dir.name) / "附件.txt",)}
        with patch.object(self.window, "_start_worker"):
            self.window.send_payload({"message": "推导"}, draft=draft)
        rid = self.window.turn.request_id
        def delta(text):
            self.window.apply_stream_event({"type": "text_delta", "delta": text, "request_id": rid})
            self.app.processEvents()
        delta("开始推导。\n\n")
        self.assertFalse(self.window.bubble.overflow)
        self.assertTrue(self.window.conversation.status_strip.expand_button.isVisible())
        self.window.conversation.status_strip.expand_button.click()
        self.assertIn("开始推导", self.window.reader.editor.toPlainText())
        delta("".join(f"第 {i} 步：计算前后两项的差。\n\n" for i in range(70)))
        self.window.conversation.status_strip.expand_button.click()
        self.settle()
        reader = self.window.reader
        bubble = self.window.bubble
        bars = [bubble.text_edit.verticalScrollBar(), reader.editor.verticalScrollBar()]
        initial = reader.editor.toPlainText()
        self.assertIn("第 69 步", initial)
        for bar in bars:
            self.assertGreater(bar.maximum(), 200)
            bar.setValue(120)
        delta(r"\[\frac{1}{2}")
        delta(r" + \frac{1}{3}\]")
        self.assertIs(reader.turn, self.window.turn)
        for bar in bars:
            self.assertEqual(bar.value(), 120)
        self.assertTrue(bubble.latest_button.isVisible())
        self.assertTrue(reader.latest.isVisible())
        for side in ("left", "right"):
            bubble.set_side(side)
            sheet = bubble.ledger_painter.sheet_rect(bubble.rect(), side)
            center = bubble.latest_button.geometry().center()
            self.assertAlmostEqual(center.x(), sheet.left() + .75 * sheet.width(), delta=1.5)
            self.assertLess(abs(center.y() - sheet.bottom()), bubble.latest_button.height() / 2)
            self.assertFalse(bubble.latest_button.geometry().intersects(bubble.text_edit.geometry()))
        self.assertEqual(reader.latest.text(), "")
        self.assertEqual(bubble.latest_button.text(), "")
        self.assertAlmostEqual(reader.latest.geometry().center().x(), reader.width() * .75, delta=1.5)
        self.assertEqual(reader.latest.geometry().bottom(), reader.rect().bottom())
        reader.latest.click()
        bubble.latest_button.click()
        self.assertFalse(reader.latest.isVisible())
        self.assertFalse(bubble.latest_button.isVisible())
        delta("\n\n最后一步" * 12)
        for bar in bars:
            self.assertEqual(bar.value(), bar.maximum())
            bar.setValue(80)
        with patch.object(self.window, "_start_worker"):
            self.window.stop_active_request()
        self.window.apply_reply({"request_id": rid, "error": "request_cancelled"})
        self.app.processEvents()
        self.assertIn("最后一步", reader.editor.toPlainText())
        self.assertEqual(self.window.attachment_paths, list(draft["attachments"]))
        self.assertEqual(self.window.entry.text(), draft["message"])
        self.assertEqual([bar.value() for bar in bars], [80, 80])
        self.window.apply_session_result({"ok": True, "temporary": True, "session_id": "test-session", "_session_action": "enter"})
        self.assertFalse(reader.isVisible())
        self.assertIsNone(reader.turn)
        self.assertEqual(reader.editor.toPlainText(), "")
        self.window.set_bubble("临时正文")
        self.window.open_answer_reader()
        self.window.apply_session_result({"ok": True, "temporary": False, "_session_action": "exit"})
        self.assertFalse(reader.isVisible())
        self.assertEqual(reader.editor.toPlainText(), "")
        self.assertNotIn("临时正文", self.window.turn.body)

    def test_wrapped_generation_status_keeps_one_native_window_geometry(self):
        w = self.window
        w.set_ui_state(UiState.CONVERSATION, animate=False)
        with patch.object(w, "_start_worker"):
            w.send_payload({"message": "test"})
        strip = w.conversation.status_strip
        for phase in ("思考中……", "掉进陷阱了，正在往外爬……") * 3:
            strip.set_stage(phase + "（已经思考 141 秒，消耗约 6541 token）")
            w.apply_stream_event({"type": "text_delta", "delta": "当前段落。\n\n" * 4})
            strip.set_stage(phase + "（已经思考 142 秒，消耗约 6550 token）")
            self.app.processEvents()
            target = w._current_overlay_layout().conversation
            self.assertEqual(w.conversation.geometry(), target)
            # Qt's Windows plugin negotiates another rectangle for top-level
            # widgets with height-for-width. It must accept the anchor as-is,
            # including intermediate sizes while the overlay animates.
            if w.conversation.hasHeightForWidth():
                smaller = target.size()
                smaller.setHeight(smaller.height() // 2)
                self.assertEqual(QLayout.closestAcceptableSize(w.conversation, smaller), smaller)
            self.assertTrue(w.conversation.rect().contains(w.conversation.composer.geometry()))
            self.assertGreaterEqual(strip.stage_label.height(),
                                    strip.stage_label.heightForWidth(strip.stage_label.width()))

    def test_live_answer_accepts_draft_ime_and_wheel_through_completion(self):
        w = self.window
        w.set_ui_state(UiState.CONVERSATION, animate=False)
        with patch.object(w, "_start_worker"):
            w.send_payload({"message": "解释推导"})
        rid = w.turn.request_id
        text = "".join(f"第 {i} 行推导结果。\n\n" for i in range(45))
        w.apply_stream_event({"type": "text_delta", "delta": text, "request_id": rid})
        self.app.processEvents()

        QTest.mouseClick(w.entry.viewport(), Qt.LeftButton)
        QTest.keyClicks(w.entry, "draft ")
        commit = QInputMethodEvent()
        commit.setCommitString("下一问")
        self.app.sendEvent(w.entry, commit)
        QTest.keyClick(w.entry, Qt.Key_Return)
        self.assertEqual(w.turn.request_id, rid)
        self.assertFalse(w.send_btn.isEnabled())
        viewport = w.bubble.text_edit.viewport()
        pos = viewport.rect().center()
        bar = w.bubble.text_edit.verticalScrollBar()
        self.assertEqual(bar.value(), bar.maximum())
        wheel = QWheelEvent(QPointF(pos), QPointF(viewport.mapToGlobal(pos)), QPoint(),
                            QPoint(0, 120), Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
        self.app.sendEvent(viewport, wheel)
        reading = bar.value()
        self.assertLess(reading, bar.maximum())
        w.apply_stream_event({"type": "text_delta", "delta": "最后一段", "request_id": rid})
        self.app.processEvents()
        self.assertEqual(bar.value(), reading)
        self.assertTrue(w.bubble.latest_button.isVisible())

        w.apply_reply({"request_id": rid, "ok": True, "reply": text + "最后一段"})
        self.app.processEvents()
        self.assertEqual(bar.value(), reading)
        self.assertEqual(w.entry.text(), "draft 下一问")
        self.assertTrue(w.send_btn.isEnabled())
        self.assertFalse(w.conversation.status_strip.stop_button.isVisible())
        QTest.mouseClick(w.bubble.latest_button, Qt.LeftButton)
        self.assertGreater(bar.value(), reading)
        self.assertEqual(bar.value(), bar.maximum())
        self.assertTrue(w.bubble.text_edit.toPlainText().endswith("最后一段"))

    def test_copy_code_from_individual_blocks_and_unfinished_turn(self):
        self.window.show_input()
        first = "\tprint('枫')  \n\n    pass"
        second = "\tvalue = 1\n"
        partial = f"说明\n```py\n{first}\n```\n```py\n{second}"
        self.window.set_bubble(partial)
        self.window.open_answer_reader()
        editors = [self.window.bubble.text_edit, self.window.reader.editor]

        def click_block(editor, index, expected):
            block = editor.document().begin()
            href = editor.copy_links.prefix + str(index)
            while block.isValid():
                fragment = block.begin().fragment()
                if fragment.isValid() and fragment.charFormat().anchorHref() == href:
                    break
                block = block.next()
            self.assertTrue(block.isValid(), href)
            cursor = QTextCursor(block)
            editor.setTextCursor(cursor)
            editor.ensureCursorVisible()
            left = editor.cursorRect(cursor)
            point = QPoint(left.x() + 10, left.center().y())
            self.assertGreater(point.x(), editor.viewport().width() // 2)
            self.assertEqual(editor.anchorAt(point), href)
            QTest.mouseClick(editor.viewport(), Qt.LeftButton, pos=point)
            self.assertEqual(self.app.clipboard().text(), expected)

        for editor in editors:
            click_block(editor, 1, second)
            click_block(editor, 0, first)
        self.window.set_bubble(partial + "  done\n```\n结束")
        for editor in editors:
            click_block(editor, 1, second + "  done")
        self.window.reader.clear_turn()
        self.assertFalse(editors[1].copy_links.blocks)

    def test_collapsed_history_copies_entire_stored_code(self):
        from PySide6.QtWidgets import QWidget, QVBoxLayout

        card = QWidget()
        layout = QVBoxLayout(card)
        code = "\n".join("\tline_" + str(i) for i in range(450))
        body, preview, full = self.window.focus_panel._add_turn_text(
            layout, card, f"说明\n\n~~~py\n{code}\n~~~", rich=True)
        self.assertNotEqual(preview, full)
        self.assertIn(body.copy_links.prefix + "0", body.text())
        body.linkActivated.emit(body.copy_links.prefix + "0")
        self.assertEqual(self.app.clipboard().text(), code)

    def test_reply_blades_browse_while_streaming_without_changing_live_turn_or_draft(self):
        w = self.window
        w.show_input()
        left, right = w.bubble.previous_reply_button, w.bubble.next_reply_button
        with patch.object(w, "_start_worker"):
            for text in ("第一条", "第二条"):
                w.send_payload({"message": "测试"})
                w.apply_reply({"ok": True, "request_id": w.active_request_id, "reply": text})
            w.send_payload({"message": "第三条"})
        rid = w.active_request_id
        w.entry.setText("留在输入框里的草稿")
        self.assertEqual(w.bubble.text_edit.toPlainText(), "第二条")
        self.assertTrue(left.isVisible())
        self.assertTrue(right.isVisible())
        self.assertFalse(right.isEnabled())
        QTest.mouseClick(left, Qt.LeftButton)
        self.assertTrue(left.isVisible())
        self.assertFalse(left.isEnabled())
        QTest.mouseClick(left, Qt.LeftButton)
        self.assertEqual(w.bubble.text_edit.toPlainText(), "第一条")
        w.open_answer_reader()
        w.apply_stream_event({"type": "text_delta", "request_id": rid, "delta": "第三条正在生成"})
        self.assertTrue(w.busy)
        self.assertEqual(w.turn.body, "第三条正在生成")
        self.assertEqual(w.reader.editor.toPlainText(), "第一条")
        QTest.mouseClick(right, Qt.LeftButton)
        self.assertEqual(w.reader.editor.toPlainText(), "第二条")
        self.assertTrue(left.isEnabled() and right.isEnabled())
        for side in ("left", "right"):
            w.bubble.set_side(side)
            sheet = w.bubble.ledger_painter.sheet_rect(w.bubble.rect(), side)
            for blade in (left, right):
                self.assertEqual(blade.y() + blade.GROUND_Y, round(sheet.bottom()))
                self.assertFalse(blade.geometry().intersects(w.bubble.text_edit.geometry()))
                self.assertFalse(blade.geometry().intersects(w.bubble.latest_button.geometry()))
            self.assertLess(left.x(), right.x())
        w.apply_reply({"ok": True, "request_id": rid, "reply": "第三条已完成"})
        self.assertEqual(w.bubble.text_edit.toPlainText(), "第二条")
        QTest.mouseClick(right, Qt.LeftButton)
        self.assertTrue(right.isVisible())
        self.assertFalse(right.isEnabled())
        self.assertEqual(w.bubble.text_edit.toPlainText(), "第三条已完成")
        self.assertEqual(w.reader.editor.toPlainText(), "第三条已完成")
        self.assertEqual(w.entry.text(), "留在输入框里的草稿")

    def test_reply_blades_restore_scoped_archive_and_isolate_temporary_pages(self):
        from console_store import ConsoleStore

        w = self.window
        store = ConsoleStore(w.turn_store.data_dir)
        cid = store.active_id()
        other = store.create("其他对话")["id"]
        for key, text in (("1", "普通第一条"), ("2", "普通第二条")):
            store.append_turn(cid, key, "提问", text)
        store.append_turn(other, "3", "另一问", "另外的回答")
        w.update_conversation_identity({"conversation_id": cid})
        w.show_input()
        self.assertEqual(w.bubble.text_edit.toPlainText(), "普通第二条")
        w.browse_reply(-1)
        self.assertEqual(w.bubble.text_edit.toPlainText(), "普通第一条")
        w._activate_temporary_ui("private")
        self.assertTrue(w.bubble.previous_reply_button.isHidden())
        with patch.object(w, "_start_worker"):
            for text in ("临时第一条", "临时第二条"):
                w.send_payload({"message": "临时"})
                w.apply_reply({"ok": True, "temporary": True, "request_id": w.active_request_id, "reply": text})
        w.browse_reply(-1)
        self.assertEqual(w.bubble.text_edit.toPlainText(), "临时第一条")
        w._restore_normal_ui()
        self.assertEqual(w.bubble.text_edit.toPlainText(), "普通第一条")
        w.browse_reply(1)
        self.assertEqual(w.bubble.text_edit.toPlainText(), "普通第二条")
        w.update_conversation_identity({"conversation_id": other})
        self.assertEqual(w.bubble.text_edit.toPlainText(), "另外的回答")
        for blade in (w.bubble.previous_reply_button, w.bubble.next_reply_button):
            self.assertTrue(blade.isVisible())
            self.assertFalse(blade.isEnabled())

    def test_reading_samples_in_bubble_and_resizable_reader(self):
        samples = json.loads(Path(__file__).with_name("reading_samples.json").read_text(encoding="utf-8"))
        self.window.show_input()
        for name, lines in samples.items():
            with self.subTest(name=name):
                text = "\n".join(lines)
                self.window.set_bubble(text)
                self.settle(0.05)
                if name == "short":
                    self.assertFalse(self.window.bubble.overflow)
                    continue
                self.assertTrue(self.window.bubble.overflow)
                self.window.open_answer_reader()
                reader = self.window.reader
                width = reader.width()
                reader.resize(width - 100, reader.height())
                self.app.processEvents()
                self.assertEqual(reader.width(), width - 100)
                for editor in (self.window.bubble.text_edit, reader.editor):
                    body = editor.toPlainText()
                    if name == "math":
                        self.assertIn("解二元方程", body)
                        self.assertGreaterEqual(body.count("\ufffc"), 10)
                        self.assertNotIn(r"\begin{bmatrix}", body)
                    else:
                        self.assertIn("def daily_means(rows):", body)
                reader.close()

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
        self.assertEqual(self.window.focus_panel.tab_buttons["code"].text(), "代码与来源")

        # Verify single-line attachment overflow adds a plain "…" button that opens the file table
        files = []
        for idx in range(5):
            fp = Path(self.temp_dir.name) / f"long_attachment_sample_{idx}.py"
            fp.write_text(f"# file {idx}\n", encoding="utf-8")
            files.append(str(fp))
        self.window.add_attachment_paths(files)
        self.settle()
        overflow_btn = self.window.attachment_bar.findChild(QPushButton, "attachmentOverflowButton")
        self.assertIsNotNone(overflow_btn)
        self.assertEqual(overflow_btn.text(), "…")
        overflow_btn.click()
        self.settle()
        self.assertEqual(self.window.ui_state, UiState.FOCUS)
        self.assertEqual(self.window.focus_panel.active_tab(), "sources")
        self.assertTrue(self.window.focus_panel.attached_files_section.isVisible())
        self.assertEqual(len(self.window.focus_panel._attached_files), 5)
        self.window.attachment_paths.clear()
        self.window.refresh_attachment_bar()
        self.window.show_focus("code")
        self.settle()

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

    def test_takeover_editor_writes_the_scope_it_loaded(self):
        w = self.window
        w.set_mode_visual("takeover")
        payload = Mock()
        payload.json.return_value = {"content": "用户的重要记忆"}
        with (
            patch.object(w, "_start_worker", side_effect=lambda worker, name: worker()),
            patch.object(glossa_desktop.requests, "get", return_value=payload) as get,
            patch.object(glossa_desktop.requests, "put", return_value=payload) as put,
        ):
            w.refresh_core_memory_async()
            self.assertEqual(get.call_args.kwargs["params"], {"scope": "takeover"})
            self.assertEqual(w.focus_panel.core_memory_scope, "takeover")
            w.set_mode_visual("normal")
            w.save_core_memory_async("用户的重要记忆")
            self.assertEqual(put.call_args.kwargs["params"], {"scope": "takeover"})
            w.refresh_core_memory_async()
            self.assertEqual(get.call_args.kwargs["params"], {"scope": "local"})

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
            "正在保存回复…",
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
            "收起对话框",
        )
        self.assertEqual(
            self.window.conversation.status_strip.expand_button.text(),
            "展开气泡",
        )
        self.assertIn("未写入记忆", self.window.conversation.status_strip.stage_label.text())

    def test_maple_companion_signal_priority(self):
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

        self.window.set_mode_visual("takeover")
        self.assertEqual(self.window.current_material(), "sovereign")
        self.assertEqual(self.window.bubble.material, "sovereign")
        self.assertEqual(self.window.conversation._material, "sovereign")
        self.assertEqual(self.window.focus_panel._material, "sovereign")

        self.window._activate_temporary_ui("temp-session-id")
        self.assertEqual(self.window.current_material(), "carbon")
        self.assertEqual(self.window.bubble.material, "carbon")
        self.assertEqual(self.window.conversation._material, "carbon")
        self.assertEqual(self.window.focus_panel._material, "carbon")

        self.window._restore_normal_ui()
        self.assertEqual(self.window.current_material(), "sovereign")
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
        timer = self.window.bubble.text_edit.fade_timer
        self.assertFalse(timer.isActive())

        self.window.busy = True
        self.window.apply_stream_event({"type": "text_delta", "delta": "流式墨迹渐显"})
        deadline = time.monotonic() + 0.5
        while timer.isActive() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.02)
        self.assertFalse(timer.isActive())

    def test_stream_fades_only_new_glyphs_in_bubble_and_reader(self):
        w = self.window
        w.show_input()
        w.busy = True
        w.set_bubble("已经读过😀 ")
        w.open_answer_reader()
        editors = [w.bubble.text_edit, w.reader.editor]
        with patch("glossa_frontend.animations_enabled", return_value=True), patch("glossa_frontend.time.monotonic") as clock:
            clock.return_value = 100
            w.apply_stream_event({"type": "text_delta", "delta": "**新字**"})
            clock.return_value += 0.12
            w.apply_stream_event({"type": "text_delta", "delta": "又来一段"})
            for editor in editors:
                spans = editor.extraSelections()
                self.assertEqual([s.cursor.selectedText() for s in spans], ["新字", "又来一段"])
                self.assertGreater(spans[0].format.foreground().color().alpha(), 0)
                self.assertLess(spans[0].format.foreground().color().alpha(), 255)
                self.assertEqual(spans[1].format.foreground().color().alpha(), 0)
            clock.return_value += 0.32
            for editor in editors:
                editor._paint_fades()
                self.assertEqual(editor.extraSelections(), [])
                self.assertFalse(editor.fade_timer.isActive())
        with patch("glossa_frontend.animations_enabled", return_value=False):
            w.apply_stream_event({"type": "text_delta", "delta": "直接显示"})
            for editor in editors:
                self.assertTrue(editor.toPlainText().endswith("直接显示"))
                self.assertFalse(editor.fade_timer.isActive())

    def test_history_search_filter_filters_turns_in_place(self):
        self.window.focus_panel.set_active_tab("history")
        self.window.focus_panel.set_turns(
            [
                {"request_id": "t1", "user_text": "枫枝在哪里", "assistant_text": "在手账旁边"},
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

    def test_star_expand_button_no_latest_prefix_and_opaque_surfaces(self):
        from PySide6.QtGui import QImage
        from glossa_frontend import ExpandStarButton

        self.window.show_input()
        self.window.set_bubble("测试不透明瓷釉质感。")
        strip = self.window.conversation.status_strip
        self.assertIsInstance(strip.expand_button, ExpandStarButton)
        self.assertEqual(strip.expand_button.text(), "展开全文")
        self.assertLessEqual(strip.expand_button.sizeHint().width(), 28)

        # Browsing an older reply while a new reply is streaming must not show '最新回复'
        strip.set_busy(True)
        strip.set_browsing_reply(True)
        self.app.processEvents()
        self.assertTrue(strip.voice_label.isVisible())
        self.assertIn(strip.voice_label.text(), strip.GENERATION_PHRASES)
        self.assertNotIn("最新回复", strip.voice_label.text() + strip.stage_label.text())
        strip.set_busy(False)
        self.assertTrue(strip.stage_label.isVisible())
        self.assertEqual(strip.stage_label.text(), "正在翻阅较早的回复")
        self.assertTrue(strip.voice_label.isHidden())
        self.assertTrue(strip.mode_label.isHidden())
        self.assertTrue(strip.status_divider.isHidden())

        # Both the reply bubble and conversation deck must render fully opaque (alpha == 255)
        self.window.conversation.resize(500, 320)
        self.window.conversation.layout().activate()
        self.app.processEvents()
        img = QImage(self.window.conversation.size(), QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        self.window.conversation.render(img, QPoint(0, 0))
        bubble_center = self.window.bubble.geometry().center()
        deck_center = self.window.conversation.composer.geometry().center()
        self.assertEqual(img.pixelColor(bubble_center).alpha(), 255)
        self.assertEqual(img.pixelColor(deck_center).alpha(), 255)

    def test_generating_dialog_solar_time_light_and_idle_fade(self):
        from PySide6.QtGui import QImage
        from glossa_frontend import compute_solar_state

        dawn = compute_solar_state(0.08)
        noon = compute_solar_state(0.39)
        golden = compute_solar_state(0.66)
        twilight = compute_solar_state(0.89)

        # Sun glides left -> right across daylight and slant pivots Dawn (+) -> Noon (~0) -> Sunset (-)
        self.assertLess(dawn.sun_x, noon.sun_x)
        self.assertLess(noon.sun_x, golden.sun_x)
        self.assertGreater(dawn.slant, 0.2)
        self.assertLess(abs(noon.slant), 0.15)
        self.assertLess(golden.slant, -0.2)
        self.assertGreater(noon.altitude, dawn.altitude)
        self.assertGreater(twilight.dusk_strength, noon.dusk_strength)

        # Live tick smoothly ramps light up while busy and settles cleanly to 0 when idle
        conv = self.window.conversation
        self.window.show_input()
        t0 = 100.0
        conv._last_light_tick = t0
        conv._light_intensity = 0.0
        for step in range(1, 20):
            conv.tick_time_light(t0 + step * 0.04, busy=True)
        self.assertGreater(conv._light_intensity, 0.95)
        phase_before = conv._time_phase
        conv.tick_time_light(t0 + 25 * 0.04, busy=True)
        self.assertNotAlmostEqual(conv._time_phase, phase_before, places=4)

        # Render two distinct solar moments on the dialog deck and confirm opaque + visibly distinct
        conv.resize(500, 140)
        conv.layout().activate()
        self.app.processEvents()
        samples = []
        for ph in (0.08, 0.66, 0.89):
            conv._time_phase = ph
            conv._light_intensity = 1.0
            conv.composer.set_time_light(ph, 1.0)
            img = QImage(conv.size(), QImage.Format.Format_ARGB32_Premultiplied)
            img.fill(Qt.GlobalColor.transparent)
            conv.render(img, QPoint(0, 0))
            pt = conv.composer.geometry().center()
            col = img.pixelColor(pt)
            self.assertEqual(col.alpha(), 255)
            samples.append((col.red(), col.green(), col.blue()))
        self.assertNotEqual(samples[0], samples[2])

        # Fading out cleanly to zero idle intensity when generation ends
        t_end = t0 + 2.0
        conv._last_light_tick = t_end
        for step in range(1, 30):
            conv.tick_time_light(t_end + step * 0.04, busy=False)
        self.assertEqual(conv._light_intensity, 0.0)

    def test_gear_toggle_stays_visible_while_generating_with_open_bubble(self):
        w = self.window
        w.show_input()
        gear = w.conversation.status_strip.body_toggle_button
        with patch.object(w, "_start_worker"):
            w.send_payload({"message": "第一问"})
            w.apply_reply({"ok": True, "request_id": w.active_request_id, "reply": "上一轮回答内容"})
            self.app.processEvents()
            self.assertTrue(w.bubble.isVisible())
            self.assertTrue(gear.isVisible())

            # Sending a follow-up keeps the previous reply bubble open while thinking;
            # the top-right gear toggle must remain visible during thinking AND streaming!
            w.send_payload({"message": "第二问"})
            self.app.processEvents()
            self.assertTrue(w.busy)
            self.assertTrue(w.bubble.isVisible())
            self.assertTrue(gear.isVisible())
            self.assertIs(gear.parentWidget(), w.bubble)

            # Elapsed/token status refreshes during thinking must not hide the gear
            w.conversation.status_strip.set_elapsed(6)
            w.conversation.status_strip.set_output_tokens(42, False)
            self.app.processEvents()
            self.assertTrue(gear.isVisible())

            # Streaming deltas arrive -> gear stays visible and on top-right of bubble
            w.apply_stream_event({"type": "text_delta", "request_id": w.active_request_id, "delta": "正在流式输出新的回答。"})
            self.app.processEvents()
            self.assertTrue(w.bubble.isVisible())
            self.assertTrue(gear.isVisible())
            self.assertGreater(gear.x(), w.bubble.width() // 2)

            # Clicking the gear while generating collapses the bubble and moves mini-gear beside star
            star = w.conversation.status_strip.expand_button
            gear.click()
            self.app.processEvents()
            self.assertFalse(w.bubble.isVisible())
            self.assertTrue(gear.isVisible())
            self.assertEqual(gear.text(), "收起对话框")
            self.assertIs(gear.parentWidget(), w.conversation.status_strip)
            self.assertTrue(star.isVisible())
            self.assertEqual(star.text(), "展开气泡")
            # Clicking star expands the bubble back
            star.click()
            self.app.processEvents()
            self.assertTrue(w.bubble.isVisible())
            self.assertTrue(gear.isVisible())
            self.assertEqual(gear.text(), "收起气泡")
            # Collapsing bubble then clicking gear again collapses the whole dialog to SILENT
            gear.click()
            self.app.processEvents()
            self.assertEqual(w.ui_state, UiState.CONVERSATION)
            self.assertFalse(w.bubble.isVisible())
            gear.click()
            self.app.processEvents()
            self.assertEqual(w.ui_state, UiState.SILENT)

    def test_sovereign_takeover_opaque_surfaces_causality_light_and_selector(self):
        from PySide6.QtCore import QPoint, QSize, Qt
        from PySide6.QtGui import QImage
        from glossa_frontend import compute_solar_state

        w = self.window
        w.set_mode_visual("takeover")
        self.assertEqual(w.current_material(), "sovereign")
        self.assertEqual(w.reasoning_control.size(), QSize(174, 46))

        # Sovereign bubble & deck stay 100% opaque (alpha == 255) with cool frost-alabaster tones
        w.show_input()
        w.set_bubble("## 因果收束\n\n`conv_out(5, 2, 2) == 2`")
        w.conversation.set_body_visible(True)
        w.bubble.resize(420, 200)
        w.conversation.resize(500, 320)
        w.conversation.layout().activate()
        self.app.processEvents()

        bubble_img = QImage(w.bubble.size(), QImage.Format.Format_ARGB32_Premultiplied)
        bubble_img.fill(Qt.GlobalColor.transparent)
        w.bubble.render(bubble_img, QPoint(0, 0))
        b_col = bubble_img.pixelColor(w.bubble.width() // 2, w.bubble.height() // 2)
        self.assertEqual(b_col.alpha(), 255)
        self.assertGreaterEqual(b_col.blue(), b_col.red())

        # Sovereign generating light varies smoothly across phases & stays opaque
        s_dawn = compute_solar_state(0.08, sovereign=True)
        s_crimson = compute_solar_state(0.64, sovereign=True)
        s_dusk = compute_solar_state(0.89, sovereign=True)
        self.assertNotEqual(s_dawn.glow_rgb, s_crimson.glow_rgb)
        self.assertNotEqual(s_crimson.light_rgb, s_dusk.light_rgb)

        conv = w.conversation
        conv.set_body_visible(False)
        conv.resize(500, 128)
        conv.layout().activate()
        self.app.processEvents()
        samples = []
        for ph in (0.10, 0.64, 0.89):
            conv._time_phase = ph
            conv._light_intensity = 1.0
            conv.composer.set_time_light(ph, 1.0)
            deck_img = QImage(conv.size(), QImage.Format.Format_ARGB32_Premultiplied)
            deck_img.fill(Qt.GlobalColor.transparent)
            conv.render(deck_img, QPoint(0, 0))
            d_col = deck_img.pixelColor(conv.composer.geometry().center())
            self.assertEqual(d_col.alpha(), 255)
            samples.append((d_col.red(), d_col.green(), d_col.blue()))
        self.assertNotEqual(samples[0], samples[2])

        # Floating twin-wing Sol/Astra selector renders cleanly for every stop (both sovereign & carbon)
        slider = w.reasoning_control.slider
        for is_carbon in (False, True):
            slider.carbon = is_carbon
            for stop in range(6):
                slider.setValue(stop)
                slider.sync_mode("takeover")
                s_img = QImage(slider.size(), QImage.Format.Format_ARGB32_Premultiplied)
                s_img.fill(Qt.GlobalColor.transparent)
                slider.render(s_img, QPoint(0, 0))
                self.assertGreater(s_img.width(), 150)


class ComposerInputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.entry = AutoGrowTextEdit()
        self.entry.resize(320, 30)
        self.entry.move(self.app.primaryScreen().availableGeometry().center())
        self.entry.show()
        self.entry.activateWindow()
        self.entry.setFocus()
        self.app.processEvents()

    def tearDown(self):
        self.entry.close()
        self.entry.deleteLater()
        self.app.processEvents()

    def press(self, key, modifiers=Qt.NoModifier):
        QTest.keyClick(self.entry, key, modifiers)

    def test_history_limit_and_session_replacement_reset_browsing(self):
        e = self.entry
        for i in range(55):
            e.record_sent_text(f"消息 {i}")
        e.record_sent_text("  ")
        regular = e.input_history()
        self.assertEqual(regular, tuple(f"消息 {i}" for i in range(5, 55)))
        self.press(Qt.Key_Up)
        self.assertEqual(e.text(), "消息 54")
        e.replace_input_history()
        e.setText("临时草稿")
        self.press(Qt.Key_Up)
        self.assertEqual(e.text(), "临时草稿")
        e.record_sent_text("临时输入")
        e.clear()
        self.press(Qt.Key_Up)
        self.assertEqual(e.text(), "临时输入")
        e.replace_input_history(regular)
        e.clear()
        self.press(Qt.Key_Up)
        self.assertEqual(e.text(), "消息 54")
        self.press(Qt.Key_Down)
        self.assertEqual(e.text(), "")

    def test_multiline_history_and_draft_keep_text_and_cursor(self):
        e = self.entry
        e.record_sent_text("旧消息")
        e.record_sent_text("最近一条\n还有第二行")
        draft = "  第一行草稿\n第二行  "
        e.setText(draft)
        self.press(Qt.Key_Up)
        self.assertEqual(e.text(), draft)
        self.assertEqual(e.textCursor().blockNumber(), 0)
        original_position = e.textCursor().position()
        self.press(Qt.Key_Up)
        self.assertEqual(e.text(), "最近一条\n还有第二行")
        self.press(Qt.Key_Up)
        self.assertEqual(e.textCursor().blockNumber(), 0)
        self.press(Qt.Key_Down)
        self.assertEqual(e.textCursor().blockNumber(), 1)
        self.press(Qt.Key_Up)
        self.press(Qt.Key_Up)
        self.assertEqual(e.text(), "旧消息")
        self.press(Qt.Key_Down)
        self.press(Qt.Key_Down)
        self.assertEqual((e.text(), e.textCursor().position()), (draft, original_position))

    def test_history_respects_wrapped_visual_lines_and_selection(self):
        e = self.entry
        e.record_sent_text("上一条")
        e.setFixedWidth(100)
        draft = "hello world " * 9
        e.setText(draft)
        self.assertGreater(e.document().firstBlock().layout().lineCount(), 1)
        self.press(Qt.Key_Up)
        self.assertEqual(e.text(), draft)
        self.assertLess(e.textCursor().position(), len(draft))
        cursor = e.textCursor()
        cursor.movePosition(QTextCursor.Start)
        e.setTextCursor(cursor)
        self.press(Qt.Key_Down, Qt.ShiftModifier)
        self.assertTrue(e.textCursor().hasSelection())
        self.assertEqual(e.text(), draft)

    def test_prefix_selection_execution_escape_and_literal_input(self):
        e = self.entry
        sent, commands, escaped = [], [], []
        e.returnPressed.connect(lambda: sent.append(e.text()))
        e.command_requested.connect(commands.append)
        e.escape_requested.connect(lambda: escaped.append(True))
        e.record_sent_text("普通消息")
        e.setText("/")
        menu = e.command_menu
        self.assertTrue(menu.isVisible())
        self.assertLess(menu.geometry().bottom(), e.mapToGlobal(QPoint()).y())
        self.assertEqual(menu.topLevelItemCount(), 11)
        e.setText("/S")
        visible = [menu.topLevelItem(i).text(0) for i in range(menu.topLevelItemCount()) if not menu.topLevelItem(i).isHidden()]
        self.assertEqual(visible, ["/sol", "/serious", "/screen", "/snip"])
        self.press(Qt.Key_Down)
        self.press(Qt.Key_Down)
        self.press(Qt.Key_Up)
        self.press(Qt.Key_Tab)
        self.assertEqual(commands, ["/serious"])
        self.assertEqual(e.text(), "")
        e.setText("/sn")
        self.press(Qt.Key_Return)
        self.assertEqual(commands, ["/serious", "/snip"])
        self.assertFalse(sent)
        e.setText("/read")
        self.press(Qt.Key_Escape)
        self.assertEqual((e.text(), escaped), ("/read", []))
        self.assertFalse(menu.isVisible())
        self.press(Qt.Key_Escape)
        self.assertEqual(escaped, [True])
        for text in ("/usr/bin", "/new\n", "path /snip", "/unknown", "/new draft"):
            with self.subTest(text=text):
                e.setText(text)
                self.assertFalse(menu.isVisible())
                self.press(Qt.Key_Return)
                self.assertEqual(sent[-1], text)

    def test_popup_materials_render_opaque_and_close_with_editor(self):
        from PySide6.QtGui import QColor, QImage
        from glossa_theme import get_palette

        e = self.entry
        e.setText("/")
        menu = e.command_menu
        for material in ("daylight", "lamplit", "carbon", "sovereign"):
            with self.subTest(material=material):
                e.set_command_material(material)
                image = QImage(menu.size(), QImage.Format_ARGB32)
                image.fill(Qt.transparent)
                menu.render(image, QPoint())
                self.assertEqual(min(image.constBits()[3::4]), 255)
                self.assertEqual(image.pixelColor(2, 2), QColor(get_palette(material).paper_card))
        e.hide()
        self.assertFalse(menu.isVisible())


if __name__ == "__main__":
    unittest.main()
