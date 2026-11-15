from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from workspace_tools import (
    GlossaWorkspaceManager,
    execute_workspace_tool,
    workspace_status,
)


class WorkspaceToolsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        base = Path(self.temporary.name)
        self.root = base / "Glossa工作区"
        config_path = base / "workspace.json"
        config_path.write_text(
            json.dumps(
                {
                    "enabled": True,
                    "root": str(self.root),
                    "code_directory": "Glossa的代码",
                    "project_directory": "Glossa的项目",
                    "max_file_chars": 10000,
                    "max_files_per_operation": 8,
                    "max_list_entries": 20,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        self.manager = GlossaWorkspaceManager(config_path)

    def tearDown(self):
        self.temporary.cleanup()

    def test_constructor_and_status_do_not_create_directories(self):
        self.assertFalse(self.root.exists())
        status = workspace_status(config_path=self.manager.config_path)
        self.assertTrue(status["available"])
        self.assertFalse(self.root.exists())

    def test_first_operation_creates_configured_directories(self):
        result = self.manager.execute("workspace_list", {"area": "root", "path": ""})
        self.assertTrue(result["ok"])
        self.assertTrue(self.manager.code_root.is_dir())
        self.assertTrue(self.manager.project_root.is_dir())

    def test_bad_config_is_reported_without_raising(self):
        bad_config = Path(self.temporary.name) / "bad-workspace.json"
        bad_config.write_text("{not-json", encoding="utf-8")

        status = workspace_status(config_path=bad_config)
        result = execute_workspace_tool(
            "workspace_list",
            {"area": "root", "path": ""},
            config_path=bad_config,
        )

        self.assertFalse(status["available"])
        self.assertEqual(status["error"], "workspace_config_invalid")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "workspace_config_invalid")

    def test_directory_creation_failure_is_structured(self):
        with patch.object(
            GlossaWorkspaceManager,
            "ensure_directories",
            side_effect=PermissionError("denied"),
        ):
            result = execute_workspace_tool(
                "workspace_list",
                {"area": "root", "path": ""},
                config_path=self.manager.config_path,
            )

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "PermissionError")

    def test_path_escape_is_rejected(self):
        result = self.manager.execute(
            "workspace_write",
            {"area": "code", "path": "..\\..\\escape.txt", "content": "no"},
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "path_outside_workspace")
        self.assertFalse((Path(self.temporary.name) / "escape.txt").exists())

    def test_code_and_project_writes_use_separate_roots(self):
        code = self.manager.execute(
            "workspace_write",
            {"area": "code", "path": "hello.py", "content": "print('hello')"},
        )
        project = self.manager.execute(
            "workspace_write",
            {
                "area": "project",
                "files": [
                    {"path": "demo/main.py", "content": "print('demo')"},
                    {"path": "demo/README.md", "content": "# Demo"},
                ],
            },
        )

        self.assertTrue(code["ok"])
        self.assertTrue(project["ok"])
        self.assertEqual((self.manager.code_root / "hello.py").read_text(encoding="utf-8"), "print('hello')")
        self.assertEqual((self.manager.project_root / "demo" / "README.md").read_text(encoding="utf-8"), "# Demo")
        self.assertEqual(code["workspace"]["kind"], "code")
        self.assertEqual(code["workspace"]["relative_path"], "hello.py")
        self.assertNotIn("workspace", project)

    def test_move_and_delete_are_confined_to_workspace(self):
        self.manager.execute(
            "workspace_write",
            {"area": "project", "path": "old/file.txt", "content": "data"},
        )
        moved = self.manager.execute(
            "workspace_move",
            {"area": "project", "path": "old", "destination": "renamed"},
        )
        deleted = self.manager.execute(
            "workspace_delete",
            {"area": "project", "path": "renamed", "recursive": True},
        )

        self.assertTrue(moved["ok"])
        self.assertTrue(deleted["ok"])
        self.assertFalse((self.manager.project_root / "renamed").exists())

    def test_generated_code_is_saved_and_versioned(self):
        first = self.manager.persist_model_workspace(
            {
                "kind": "code",
                "title": "问候脚本",
                "language": "python",
                "content": "print('first')",
            }
        )
        second = self.manager.persist_model_workspace(
            {
                "kind": "code",
                "title": "问候脚本",
                "language": "python",
                "content": "print('second')",
            }
        )

        self.assertTrue(Path(first["path"]).is_file())
        self.assertTrue(Path(second["path"]).is_file())
        self.assertNotEqual(first["path"], second["path"])
        self.assertTrue(str(first["path"]).startswith(str(self.manager.code_root)))

    def test_generated_path_that_repeats_the_code_directory_is_not_nested(self):
        cases = {
            "Glossa的代码/人类为什么需要独处.md": "人类为什么需要独处.md",
            "Glossa的代码\\笔记.md": "笔记.md",
            "./Glossa的代码/a/b.py": "a/b.py",
            "notes/Glossa的代码.md": "notes/Glossa的代码.md",
        }
        for supplied, expected in cases.items():
            with self.subTest(supplied=supplied):
                result = self.manager.persist_model_workspace(
                    {
                        "kind": "code",
                        "title": "短文",
                        "language": "markdown",
                        "content": f"正文 {supplied}",
                        "relative_path": supplied,
                    }
                )
                saved = Path(result["path"]).resolve()
                self.assertEqual(
                    saved.relative_to(self.manager.code_root.resolve()).as_posix(),
                    expected,
                )

    def test_protected_workspace_roots_cannot_be_deleted(self):
        result = self.manager.execute(
            "workspace_delete",
            {"area": "root", "path": "Glossa的代码", "recursive": True},
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "protected_workspace_directory")
        self.assertTrue(self.manager.code_root.exists())


if __name__ == "__main__":
    unittest.main()
