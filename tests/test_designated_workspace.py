from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import patch

import main
from designated_workspace import (
    clear_designated_workspace,
    designated_workspace_status,
    set_designated_workspace,
)
from model_router import ModelOutput
from workspace_tools import execute_workspace_tool


def tool_names(request: str) -> set[str]:
    return {item["function"]["name"] for item in main.select_native_tools(request)}


DESIGNATED_TOOLS = {
    "workspace_list",
    "workspace_read",
    "workspace_write",
    "workspace_mkdir",
    "workspace_move",
    "workspace_delete",
}


class DesignatedWorkspaceTests(unittest.TestCase):
    def setUp(self):
        clear_designated_workspace()
        self.temporary = tempfile.TemporaryDirectory()
        self.folder = Path(self.temporary.name) / "project"
        self.folder.mkdir()
        self.original_history = main.history
        main.history = deque()

    def tearDown(self):
        main.history = self.original_history
        clear_designated_workspace()
        link = self.folder / "link"
        if link.is_dir():
            try:
                link.rmdir()
            except OSError:
                pass
        self.temporary.cleanup()

    def test_folder_can_be_set_cleared_and_refused_when_it_is_too_broad(self):
        missing = set_designated_workspace(str(self.folder / "missing"))
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["error"], "not_found")

        file_path = self.folder / "notes.txt"
        file_path.write_text("x", encoding="utf-8")
        not_directory = set_designated_workspace(str(file_path))
        self.assertEqual(not_directory["error"], "not_directory")

        drive = set_designated_workspace(Path(self.folder.anchor))
        self.assertEqual(drive["error"], "drive_root_not_allowed")
        self.assertEqual(set_designated_workspace("notes").get("error"), "not_absolute")
        self.assertEqual(set_designated_workspace(str(Path(__file__).resolve().parents[1])).get("error"), "protected_location")

        windir = os.environ.get("WINDIR", "").strip()
        if windir:
            self.assertEqual(set_designated_workspace(windir).get("error"), "protected_location")

        secret = self.folder / ".ssh"
        secret.mkdir()
        self.assertEqual(set_designated_workspace(str(secret)).get("error"), "sensitive_directory")

        assigned = set_designated_workspace(str(self.folder))
        self.assertTrue(assigned["ok"])
        self.assertTrue(designated_workspace_status()["available"])
        self.assertEqual(Path(assigned["path"]), self.folder.resolve())

        cleared = clear_designated_workspace()
        self.assertTrue(cleared["ok"])
        self.assertFalse(designated_workspace_status()["path"])

    def test_reads_and_modifies_only_inside_the_folder(self):
        self.assertTrue(set_designated_workspace(str(self.folder))["ok"])
        outside = Path(self.temporary.name) / "outside.txt"

        written = execute_workspace_tool(
            "workspace_write",
            {"area": "designated", "path": "notes\\a.txt", "content": "你好"},
        )
        self.assertTrue(written["ok"])
        target = self.folder / "notes" / "a.txt"
        self.assertEqual(target.read_text(encoding="utf-8"), "你好")

        read = execute_workspace_tool("workspace_read", {"area": "designated", "path": str(target)})
        self.assertTrue(read["ok"])
        self.assertEqual(read["context"], "你好")

        listed = execute_workspace_tool("workspace_list", {"area": "designated", "path": ""})
        self.assertIn("notes", listed["reply"])

        escaped = execute_workspace_tool(
            "workspace_write",
            {"area": "designated", "path": "..\\outside.txt", "content": "no"},
        )
        self.assertFalse(escaped["ok"])
        self.assertEqual(escaped["error"], "path_outside_workspace")
        self.assertFalse(outside.exists())

        absolute_outside = execute_workspace_tool(
            "workspace_write",
            {"area": "designated", "path": str(outside), "content": "no"},
        )
        self.assertFalse(absolute_outside["ok"])
        self.assertFalse(outside.exists())

        rerouted = execute_workspace_tool(
            "workspace_write",
            {"area": "code", "path": str(self.folder / "from-code.txt"), "content": "routed"},
        )
        self.assertTrue(rerouted["ok"])
        self.assertEqual((self.folder / "from-code.txt").read_text(encoding="utf-8"), "routed")

        secret = execute_workspace_tool(
            "workspace_write",
            {"area": "designated", "path": ".env", "content": "TOKEN=1"},
        )
        self.assertFalse(secret["ok"])
        self.assertEqual(secret["error"], "sensitive_path")
        self.assertFalse((self.folder / ".env").exists())

        (self.folder / ".env").write_text("TOKEN=1", encoding="utf-8")
        hidden = execute_workspace_tool("workspace_read", {"area": "designated", "path": ".env"})
        self.assertFalse(hidden["ok"])
        self.assertNotIn("TOKEN=1", hidden["reply"])
        visible = execute_workspace_tool("workspace_list", {"area": "designated", "path": ""})
        self.assertIn("[FILE 受保护] .env", visible["reply"])
        self.assertNotIn("TOKEN=1", visible["reply"])

        removed = execute_workspace_tool(
            "workspace_delete",
            {"area": "designated", "path": str(target)},
        )
        self.assertTrue(removed["ok"])
        self.assertFalse(target.exists())
        trashed = Path(removed["trashed_path"])
        self.assertTrue(trashed.is_file())
        self.assertIn("Glossa回收站", str(trashed))

        root_delete = execute_workspace_tool(
            "workspace_delete",
            {"area": "designated", "path": str(self.folder), "recursive": True},
        )
        self.assertEqual(root_delete["error"], "protected_workspace_directory")
        self.assertTrue(self.folder.is_dir())

        permanent = execute_workspace_tool(
            "workspace_delete",
            {"area": "designated", "path": str(trashed)},
        )
        self.assertTrue(permanent["ok"])
        self.assertFalse(trashed.exists())

    def test_junction_out_of_the_folder_cannot_be_written(self):
        self.assertTrue(set_designated_workspace(str(self.folder))["ok"])
        outside = Path(self.temporary.name) / "outside"
        outside.mkdir()
        link = self.folder / "link"
        completed = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
            capture_output=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        result = execute_workspace_tool(
            "workspace_write",
            {"area": "designated", "path": str(link / "escape.txt"), "content": "no"},
        )
        self.assertFalse(result["ok"])
        self.assertFalse((outside / "escape.txt").exists())

    def test_legacy_area_absolute_path_cannot_write_outside_selection(self):
        self.assertTrue(set_designated_workspace(str(self.folder))["ok"])
        outside = Path(self.temporary.name) / "old-code" / "hello.py"
        result = execute_workspace_tool("workspace_write", {"area": "code", "path": str(outside), "content": "print(1)"})
        self.assertEqual(result["error"], "path_outside_workspace")
        self.assertFalse(outside.parent.exists())

    def test_temporary_session_cannot_modify_the_folder(self):
        self.assertTrue(set_designated_workspace(str(self.folder))["ok"])
        with patch("workspace_tools.privacy_active", return_value=True):
            result = execute_workspace_tool(
                "workspace_write",
                {"area": "designated", "path": "a.txt", "content": "x"},
            )
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "temporary_session_not_saved")
        self.assertFalse((self.folder / "a.txt").exists())

    def test_tools_and_prompt_follow_the_designated_folder(self):
        self.assertTrue(set_designated_workspace(str(self.folder))["ok"])
        target = self.folder / "a.py"
        self.assertTrue(DESIGNATED_TOOLS <= tool_names("你好"))
        self.assertTrue(DESIGNATED_TOOLS <= tool_names(f"把 {target} 改成 print(1)"))
        self.assertTrue(DESIGNATED_TOOLS <= tool_names(r"删除 C:\notes.txt"))
        self.assertTrue({"file_read", "directory_list"} <= tool_names(str(target)))
        self.assertTrue(DESIGNATED_TOOLS <= tool_names(str(target)))
        self.assertTrue(DESIGNATED_TOOLS <= tool_names("写一个程序放到指定工作区"))
        self.assertNotIn("workspace_write", tool_names("不要写入指定工作区"))
        self.assertIn("workspace_list", tool_names("不要写入指定工作区"))
        self.assertIn("workspace_write", tool_names("写一个解释指定工作区的程序"))
        self.assertFalse(main.requires_code_workspace("写一个解释指定工作区的程序"))
        self.assertFalse(main.delivers_generated_file("写一个解释指定工作区的程序"))
        self.assertFalse(main.requires_code_workspace(r"写一个读取 C:\notes.txt 的程序"))
        self.assertTrue(main.requires_code_workspace("写一个程序放进代码工作区"))
        self.assertFalse(main.requires_code_workspace(f"把 {target} 改成 print(1)"))
        self.assertFalse(main.requires_code_workspace("写一个程序放到指定工作区"))
        self.assertFalse(main.delivers_generated_file("写一个程序放到指定工作区"))
        self.assertTrue(main.requires_designated_file_delivery("写一个程序放到指定工作区"))
        self.assertFalse(main.requires_designated_file_delivery("写一个解释指定工作区的程序"))

        main.history = deque([{"role": "user", "content": f"看看 {target}"}])
        followup = {item["function"]["name"] for item in main.contextual_tools("再改一下")}
        self.assertIn("workspace_write", followup)
        retry = {item["function"]["name"] for item in main.contextual_tools("现在再试试")}
        self.assertTrue(DESIGNATED_TOOLS <= retry)

        prompt = main.system_prompt("normal")
        self.assertIn(str(self.folder.resolve()), prompt)
        self.assertIn("由你判断要不要调用", prompt)
        self.assertIn("area 必须填 designated", prompt)
        self.assertNotIn("系统会把文件写入", prompt)

        self.assertTrue(
            main.continuation_target_allowed(
                "workspace_write",
                {"area": "designated", "path": "a.py", "content": "x"},
                [],
            )
        )
        self.assertTrue(
            main.continuation_target_allowed(
                "workspace_write",
                {"path": "a.py", "content": "x"},
                [],
            )
        )
        self.assertTrue(
            main.continuation_target_allowed(
                "workspace_write",
                {"area": "code", "path": "a.py", "content": "x"},
                [],
            )
        )
        self.assertFalse(
            main.continuation_target_allowed(
                "workspace_write",
                {"area": "designated", "path": str(Path(self.temporary.name) / "outside.txt"), "content": "x"},
                [],
            )
        )

        clear_designated_workspace()
        self.assertNotIn(str(self.folder.resolve()), main.system_prompt("normal"))
        self.assertEqual(main.designated_tool_names("你好"), set())

    def test_designated_folder_lets_the_model_choose_the_write_tool(self):
        self.assertTrue(set_designated_workspace(str(self.folder))["ok"])
        request = "在工作区完成下面的问题，以.py文件交付：写一个打印 hello 的程序"
        self.assertTrue(main.requires_designated_file_delivery(request))
        self.assertFalse(main.requires_code_workspace(request))
        self.assertFalse(main.delivers_generated_file(request))
        self.assertTrue(DESIGNATED_TOOLS <= tool_names(request))
        self.assertTrue(
            main.is_acceptable_output_for_request(
                ModelOutput(text="先看一下这个题目。"),
                request,
            )
        )
        ready = ModelOutput(text="我来判断要不要写入。", tool_name="none", tool_args={})
        with patch.object(main.model_router, "generate", return_value=ready) as generate:
            main.generate_model_response(
                [{"role": "user", "content": request}],
                "normal",
                validation_request=request,
            )
        self.assertFalse(generate.call_args.kwargs["structured"])
        self.assertNotIn("response_schema", generate.call_args.kwargs)
        offered = {item["function"]["name"] for item in generate.call_args.kwargs["tools"]}
        self.assertTrue(DESIGNATED_TOOLS <= offered)

        output = ModelOutput(
            text="代码如下。",
            workspace={
                "kind": "code",
                "title": "cnn",
                "language": "python",
                "content": "print('hello')\n",
                "relative_path": r"D:\Projects\Demo\样例分类.py",
            },
        )
        with patch("main.persist_model_workspace", side_effect=AssertionError("code workspace")):
            saved = main.persist_generated_workspace(output, request)
        self.assertIsNone(saved)
        self.assertFalse((self.folder / "样例分类.py").exists())
        self.assertEqual(output.text, "代码如下。")

        written = execute_workspace_tool(
            "workspace_write",
            {"area": "designated", "path": "hello.py", "content": "print('hello')\n"},
        )
        self.assertTrue(written["ok"])
        self.assertEqual((self.folder / "hello.py").read_text(encoding="utf-8"), "print('hello')\n")

        clear_designated_workspace()
        self.assertFalse(main.requires_designated_file_delivery(request))
        self.assertTrue(main.requires_code_workspace(request))
        self.assertTrue(main.delivers_generated_file(request))

    def test_batch_preflight_and_partial_write_receipt(self):
        import designated_workspace as workspace

        self.assertTrue(set_designated_workspace(str(self.folder))["ok"])
        def batch(names):
            return execute_workspace_tool("workspace_write", {"files": [
                {"path": name, "content": name} for name in names
            ]})

        (self.folder / "ordinary").touch()
        for names in (["first", "ordinary/child"], ["first", "first"], ["first", "first/child"]):
            self.assertFalse(batch(names)["ok"])
            self.assertFalse((self.folder / "first").exists())

        original_write = workspace._atomic_write_text
        def write(path, content, *, overwrite):
            if path.name == "locked":
                raise PermissionError
            original_write(path, content, overwrite=overwrite)

        with patch.object(workspace, "_atomic_write_text", side_effect=write):
            result = batch(["first", "locked", "last"])
        self.assertEqual(result["error"], "partial_write")
        self.assertEqual(result["paths"], [str(self.folder / "first")])
        self.assertEqual(result["failed_path"], str(self.folder / "locked"))
        self.assertEqual(result["pending_paths"], [str(self.folder / name) for name in ("locked", "last")])
        self.assertEqual((self.folder / "first").read_text(), "first")
        self.assertFalse((self.folder / "last").exists())

        initial = {"ok": True, "tool": "workspace_read", "path": str(self.folder / "first"), "context": "old"}
        with (
            patch("main._execute_named_tool", return_value=result) as execute,
            patch("main.generate_model_response_with_progress", side_effect=[
                ModelOutput(text="", tool_name="workspace_write", tool_args={"path": "first", "content": "updated"}),
                ModelOutput(text="所有文件已经保存好了。"),
            ]),
            patch("main.remember_turn") as remember,
        ):
            response = main.run_read_only_tool_analysis("在指定工作区修改文件 first", initial, 0, "test")
        body = json.loads(response.body)
        self.assertFalse(body["ok"])
        self.assertEqual(body["error"], "partial_write")
        self.assertEqual(body["reply"], result["reply"])
        self.assertEqual(body["tool_steps"][-1]["paths"], result["paths"])
        self.assertIn(result["reply"], remember.call_args.args[1])
        self.assertEqual(execute.call_count, 1)

    def test_move_to_same_path_and_nested_targets_preserves_source(self):
        self.assertTrue(set_designated_workspace(str(self.folder))["ok"])
        folder = self.folder / "docs"
        folder.mkdir()
        source = folder / "a.txt"
        source.write_text("original")
        for overwrite in (True, False):
            result = execute_workspace_tool("workspace_move", {"path": "docs/a.txt", "destination": str(source), "overwrite": overwrite})
            self.assertTrue(result["unchanged"])
        for start, end in (("docs", "docs/sub"), ("docs/a.txt", "docs")):
            result = execute_workspace_tool("workspace_move", {"path": start, "destination": end, "overwrite": True})
            self.assertEqual(result["error"], "conflicting_paths")
        self.assertEqual(source.read_text(), "original")
        self.assertEqual(list(self.folder.iterdir()), [folder])

    def test_read_analysis_rechecks_write_claim_only_when_authorized(self):
        self.assertTrue(set_designated_workspace(str(self.folder))["ok"])
        target = self.folder / "demo.py"
        target.write_text("original")
        result = {"ok": True, "tool": "workspace_read", "path": str(target), "context": "original"}
        false_receipt = "已经保存 demo.py。"
        write = ModelOutput(text="", tool_name="workspace_write", tool_args={"path": "demo.py", "content": "new"})
        with patch("main.generate_model_response_with_progress", side_effect=[
            ModelOutput(text=false_receipt), write, ModelOutput(text="已保存 demo.py。")
        ]) as generate, patch("main.remember_turn"):
            body = json.loads(main.run_read_only_tool_analysis("在指定工作区修改 demo.py", result, 0, "test").body)
        self.assertTrue(body["ok"])
        self.assertEqual(generate.call_count, 3)
        self.assertEqual(target.read_text(), "new")

        for request, expected_calls in (("只读查看 demo.py，不要写入", 1), ("在指定工作区修改 demo.py", 2)):
            with patch("main.generate_model_response_with_progress", side_effect=lambda *a: ModelOutput(text=false_receipt + "计算结果为 5。")) as generate, patch("main.remember_turn") as remember:
                body = json.loads(main.run_read_only_tool_analysis(request, result, 0, "test").body)
            self.assertEqual(generate.call_count, expected_calls)
            self.assertNotIn(false_receipt, body["reply"])
            self.assertIn("没有成功写入", body["reply"])
            self.assertIn("计算结果为 5", body["reply"])
            self.assertNotIn(false_receipt, remember.call_args.args[1])

    def test_read_then_write_closes_tools_and_unverified_write_claim_triggers_recheck(self):
        self.assertTrue(set_designated_workspace(str(self.folder))["ok"])
        target = self.folder / "demo.py"
        target.write_text("#4. empty\n", encoding="utf-8")

        initial_read = {
            "ok": True,
            "pass_to_model": True,
            "tool": "file_read",
            "path": str(target),
            "context": "#4. empty\n",
        }
        write_step = ModelOutput(
            text="",
            tool_name="workspace_write",
            tool_args={"area": "designated", "path": "demo.py", "content": "def dm04():\n    return 42\n"},
        )
        final_answer = ModelOutput(text="已经把 dm04() 写进 demo.py 了。", tool_name="none")
        seen_Prompts: list[tuple[str, list]] = []

        def fake_generate(messages, _mode, _callback=None, _request=None):
            seen_Prompts.append((messages[-1]["content"], list(main._TOOL_OVERRIDE.get() or [])))
            return write_step if len(seen_Prompts) == 1 else final_answer

        with (
            patch("main.generate_model_response_with_progress", side_effect=fake_generate),
            patch("main.remember_turn"),
        ):
            response = main.run_read_only_tool_analysis(
                "在刚才那个文件的dm04()补上演练",
                initial_read,
                0.0,
                "model_tool_analysis",
            )

        body = json.loads(response.body)
        self.assertTrue(body["ok"])
        self.assertEqual(target.read_text(encoding="utf-8"), "def dm04():\n    return 42\n")
        self.assertEqual(len(seen_Prompts), 2)
        verify_names = {item["function"]["name"] for item in seen_Prompts[1][1]}
        self.assertIn("workspace_read", verify_names)
        self.assertIn("file_read", verify_names)
        self.assertNotIn("workspace_write", verify_names)
        self.assertNotIn("workspace_delete", verify_names)
        self.assertIn("def dm04():", seen_Prompts[1][0])
        self.assertNotIn("#4. empty", seen_Prompts[1][0])

        hallucinated = ModelOutput(text="已经帮你把 dm04() 补上了，直接写进了文件里～", tool_name="none")
        real_write = ModelOutput(
            text="",
            tool_name="workspace_write",
            tool_args={"area": "designated", "path": "demo.py", "content": "def dm04():\n    return 99\n"},
        )
        post_write_reply = ModelOutput(text="这次真写进去了。", tool_name="none")
        with (
            patch("main.handle_desktop_tool", return_value=None),
            patch("main.generate_model_response_with_progress", side_effect=[hallucinated, real_write, post_write_reply]),
            patch("main.remember_turn"),
        ):
            chat_resp = main.process_chat(main.ChatRequest(message="再补上这个演示#4"))
        chat_body = json.loads(chat_resp.body)
        self.assertTrue(chat_body["ok"])
        self.assertEqual(target.read_text(encoding="utf-8"), "def dm04():\n    return 99\n")
        self.assertEqual(chat_body["reply"], "这次真写进去了。")


if __name__ == "__main__":
    unittest.main()
