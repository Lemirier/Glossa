from __future__ import annotations

import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient

import desktop_tools
import main
from api_auth import TOKEN_HEADER
from designated_workspace import clear_designated_workspace, designated_workspace_scope, set_designated_workspace
from model_router import ModelOutput
from workspace_tools import execute_workspace_tool, persist_model_workspace, workspace_status


class WorkspaceToolsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        store = patch("designated_workspace.store_path", return_value=base / "selection.json")
        store.start()
        self.addCleanup(store.stop)
        self.root = base / "project"
        self.root.mkdir()
        self.outside = base / "other"
        self.outside.mkdir()

    def select(self, folder=None):
        self.assertTrue(set_designated_workspace(str(folder or self.root))["ok"])

    def code(self, content="print(1)", path="main.py", **extra):
        return dict(kind="code", language="python", title="main", content=content, relative_path=path, **extra)

    def test_no_selection_keeps_generated_code_as_preview(self):
        self.assertFalse(workspace_status()["available"])
        result = desktop_tools.handle_desktop_tool("/workspace")
        self.assertEqual(result["error"], "designated_workspace_not_set")
        output = ModelOutput(text="生成完成。", workspace=self.code())
        main.persist_generated_workspace(output, "把代码保存到代码工作区")
        self.assertFalse(output.workspace["saved"])
        self.assertIsNone(output.workspace["saved_path"])
        self.assertIn("指定工作区", output.text)
        self.assertEqual(output.workspace["content"], "print(1)")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_code_preview_and_slash_command_use_selected_directory(self):
        self.select()
        output = ModelOutput(text="", workspace=self.code(path="src/main.py"))
        main.persist_generated_workspace(output, "把代码保存到代码工作区")
        target = self.root / "src" / "main.py"
        self.assertEqual(Path(output.workspace["saved_path"]), target)
        self.assertEqual(target.read_text(encoding="utf-8"), "print(1)")
        self.assertEqual(Path(desktop_tools.handle_desktop_tool("/workspace")["path"]), self.root)

    def test_chat_api_saves_to_selected_project_then_returns_preview_when_cleared(self):
        self.select()
        with TestClient(main.app) as client, patch("main.remember_turn"):
            for selected in (True, False):
                if not selected:
                    clear_designated_workspace()
                name = "project.py" if selected else "preview.py"
                output = ModelOutput(text="代码已生成。", workspace=self.code(path=name))
                with patch("main.generate_model_response_with_progress", return_value=output):
                    response = client.post("/chat", headers={TOKEN_HEADER: main.API_TOKEN},
                                           json={"message": f"把 {name} 保存到代码工作区"})
                self.assertEqual(response.status_code, 200)
                workspace = response.json()["workspace"]
                self.assertEqual(workspace["saved"], selected)
                self.assertEqual(workspace["content"], "print(1)")
                self.assertEqual((self.root / name).exists(), selected)
                if selected:
                    self.assertEqual(Path(workspace["saved_path"]), self.root / name)
                else:
                    self.assertEqual(workspace["save_error"], "designated_workspace_not_set")

    def test_legacy_areas_and_omitted_area_share_the_selected_directory(self):
        self.select()
        for area in ("code", "project", "root", "designated", ""):
            args = {"path": f"src/{area or 'omitted'}.txt", "content": "ok"}
            if area:
                args["area"] = area
            result = execute_workspace_tool("workspace_write", args)
            self.assertTrue(result["ok"], result)
            self.assertEqual(Path(result["path"]), self.root / args["path"])
        self.assertEqual([p.name for p in self.root.iterdir()], ["src"])

    def test_missing_folder_is_not_recreated(self):
        self.select()
        self.root.rmdir()
        self.assertFalse(workspace_status()["available"])
        result = persist_model_workspace(self.code())
        self.assertEqual(result["error"], "designated_workspace_missing")
        self.assertFalse(self.root.exists())

    def test_clearing_revokes_native_tools_and_auto_save(self):
        self.select()
        clear_designated_workspace()
        result = execute_workspace_tool("workspace_write", {"path": "note.txt", "content": "x"})
        self.assertEqual(result["error"], "designated_workspace_not_set")
        self.assertEqual(persist_model_workspace(self.code())["error"], result["error"])
        tools = main.select_native_tools("修改项目文件")
        self.assertEqual({t["function"]["name"] for t in tools if t["function"]["name"].startswith("workspace_")}, {"workspace_preview"})
        self.assertEqual(list(self.root.iterdir()), [])

    def test_changing_folder_during_generation_does_not_redirect_writes(self):
        self.select()
        with designated_workspace_scope():
            self.select(self.outside)
            result = execute_workspace_tool("workspace_write", {"path": "main.py", "content": "x"})
            self.assertEqual(result["error"], "designated_workspace_changed")
            self.assertEqual(persist_model_workspace(self.code())["error"], result["error"])
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(list(self.outside.iterdir()), [])
        self.assertEqual(Path(persist_model_workspace(self.code())["path"]), self.outside / "main.py")

    def test_mixed_batch_and_auto_save_reject_paths_outside_project(self):
        self.select()
        target = self.outside / "outside.py"
        result = execute_workspace_tool("workspace_write", {"area": "project", "files": [
            {"path": "valid.py", "content": "1"}, {"path": str(target), "content": "2"}]})
        self.assertEqual(result["error"], "path_outside_workspace")
        self.assertFalse((self.root / "valid.py").exists())
        self.assertEqual(persist_model_workspace(self.code(path=str(target)))["error"], "path_outside_workspace")
        self.assertFalse(target.exists())

    def test_multifile_project_uses_paths_relative_to_selected_folder(self):
        self.select()
        result = execute_workspace_tool("workspace_write", {"area": "project", "files": [
            {"path": "demo/src/main.py", "content": "print(1)"},
            {"path": "demo/README.md", "content": "demo"},
        ]})
        self.assertTrue(result["ok"], result)
        self.assertEqual((self.root / "demo/src/main.py").read_text(), "print(1)")
        self.assertEqual((self.root / "demo/README.md").read_text(), "demo")

    def test_generated_code_is_versioned_and_retries_are_idempotent(self):
        self.select()
        first = persist_model_workspace(self.code())
        second = persist_model_workspace(self.code(content="print(2)"))
        again = persist_model_workspace(self.code(content="print(2)"))
        self.assertEqual(Path(first["path"]), self.root / "main.py")
        self.assertEqual(Path(second["path"]), self.root / "main_2.py")
        self.assertEqual(second["path"], again["path"])
        self.assertEqual((self.root / "main.py").read_text(), "print(1)")

    def test_parallel_auto_saves_do_not_overwrite_each_other(self):
        self.select()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda n: persist_model_workspace(self.code(str(n))), range(4)))
        self.assertEqual({Path(r["path"]).read_text() for r in results}, {"0", "1", "2", "3"})

    def test_named_project_and_generated_filename_stay_in_selection(self):
        self.select()
        result = persist_model_workspace(self.code(path="", target="project", project_name="demo"))
        self.assertEqual(Path(result["path"]), self.root / "demo" / "main.py")
        self.assertEqual(persist_model_workspace(self.code(path=".env"))["error"], "sensitive_path")


if __name__ == "__main__":
    unittest.main()
