from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QWidget

from glossa_desktop import GlossaWorkspace


class WorkspaceWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.workspace = GlossaWorkspace()

    def tearDown(self):
        self.workspace.hide()
        self.workspace.deleteLater()
        self.app.processEvents()

    def test_workspace_displays_and_copies_code(self):
        code = "def greet(name):\n    return f'Hello, {name}!'"
        self.workspace.set_workspace(
            {
                "kind": "code",
                "title": "问候函数",
                "language": "python",
                "content": code,
            }
        )
        self.app.processEvents()

        self.assertTrue(self.workspace.isVisible())
        self.assertTrue(self.workspace.editor.isReadOnly())
        self.assertEqual(self.workspace.title_label.text(), "问候函数")
        self.assertEqual(self.workspace.language_label.text(), "Python")
        self.assertEqual(self.workspace.editor.toPlainText(), code)

        self.assertFalse(self.workspace.copy_button.icon().isNull())
        self.assertLess(self.workspace.copy_button.y(), self.workspace.editor.y())
        self.workspace.copy_button.click()
        self.assertEqual(QApplication.clipboard().text(), code)

    def test_empty_or_non_code_payload_does_not_replace_content(self):
        self.workspace.set_workspace(
            {
                "kind": "code",
                "title": "保留内容",
                "language": "text",
                "content": "keep me",
            }
        )
        self.workspace.set_workspace(
            {
                "kind": "none",
                "title": "",
                "language": "",
                "content": "",
            }
        )

        self.assertEqual(self.workspace.editor.toPlainText(), "keep me")

    def test_owned_workspace_is_clamped_to_the_current_screen(self):
        owner = QWidget()
        owned_workspace = GlossaWorkspace(owner)
        owned_workspace.resize(2400, 1600)
        owned_workspace.move_near_owner()
        area = QApplication.primaryScreen().availableGeometry()

        self.assertIs(owned_workspace.parentWidget(), owner)
        self.assertLessEqual(owned_workspace.width(), max(owned_workspace.minimumWidth(), area.width() - 16))
        self.assertLessEqual(owned_workspace.height(), max(owned_workspace.minimumHeight(), area.height() - 16))

        owned_workspace.hide()
        owned_workspace.deleteLater()
        owner.deleteLater()
        self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
