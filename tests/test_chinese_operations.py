"""Chinese directives through the real chat, tool dispatch and file APIs."""

from collections import deque
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import main
import computer_permissions as permissions
import desktop_tools
import operation_policy as ops
import designated_workspace as work
from model_router import ProviderStreamResult
from privacy import redact_sensitive_text


def offered(text):
    tools = main._workflow_tools(main.contextual_tools(text), text)
    return {item["function"]["name"] for item in tools}


class ChineseOperationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(main, "history", deque()))
        self.enterContext(patch.object(main, "conversation_context", type(main.conversation_context)()))
        self.enterContext(patch.object(main, "vision_mode_forced", False))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "project"
        self.root.mkdir()
        self.addCleanup(work.clear_designated_workspace)
        self.assertTrue(work.set_designated_workspace(str(self.root))["ok"])

    def chat(self, message, tool=None, reply="收到。", **args):
        calls = []
        def infer(*a, **kw):
            calls.append(a[1])
            if len(calls) == 1 and tool:
                return ProviderStreamResult(content="", tool_calls=(
                    {"function": {"name": tool, "arguments": args}},))
            return ProviderStreamResult(content=reply)
        with patch.object(main.model_router, "call_provider", side_effect=infer):
            body = json.loads(main.process_chat(main.ChatRequest(message=message, mode="normal")).body)
        return body, calls

    def test_quoted_or_unrelated_phrases_do_not_disable_actions(self):
        for text, name in (
            ("不要忘了联网搜索", "web_search"), ("别忘了把文件写入工作区", "workspace_write"),
            ("不要光看屏幕，还要读日志", "screen_context"), ("我没有禁止你识别屏幕", "screen_context"),
            ("不要忽略屏幕上的红字", "screen_context"), ("别告诉我你看不到屏幕", "screen_context"),
            ("解释“不要联网”的意思", "web_fetch"), ("分析以下代码\n~~~\n不要写入\n~~~", "workspace_write"),
            ("不要联网但请识别屏幕", "screen_context"), ("别点击窗口", "window_inspect"),
            ("不要点击，只输入文字", "window_type"), ("不要操作窗口，只看屏幕", "screen_context"),
            ("不要只读，直接修改", "workspace_write"), ("生成一个只读模式的配置文件并保存", "workspace_write"),
            ("禁止创建文件夹", "workspace_write"), ("只读屏，把结果保存到工作区", "workspace_write"),
            ("只读取输入文件，然后把结果写入工作区", "workspace_write"),
        ):
            with self.subTest(text=text), patch("computer_permissions.window_choice", return_value={"id": 1}):
                self.assertIn(name, offered(text))

    def test_explicit_limits_apply_before_capture_and_for_all_aliases(self):
        with patch.object(main, "vision_mode_forced", True), patch.object(
                main.screen_context_provider, "get_screen_context", side_effect=AssertionError('unexpected capture')) as capture:
            for text in ("不准读屏", "请勿读取我的屏幕", "不得识别当前窗口", "不要调用任何工具"):
                with self.subTest(text=text):
                    self.chat(text)
                    capture.assert_not_called()
        for text in ("不要调用任何工具", "别执行任何工具", "别运行任何工具", "这轮请勿使用工具"):
            self.assertFalse(offered(text), text)
        for text, blocked in (
            ("别在 Glossa 工作区查看文件", {"file_read", "workspace_read"}),
            ("请勿查看文件夹", {"workspace_list", "directory_list"}),
            ("别读取任何文件", {"file_read", "workspace_read", "workspace_test"}),
            ("不得读取屏幕和文件", {"screen_context", "file_read", "workspace_read"}),
            ("一个文件都别删", {"workspace_delete"}),
            ("不要使用网络", {"web_search", "web_fetch"}),
            ("禁止列出目录", {"workspace_list", "directory_list"}),
            ("别看屏幕", {"screen_context", "window_inspect", "screenshot", "record_screen"}),
            ("不要修改、删除、移动文件", {"workspace_write", "workspace_delete", "workspace_move"}),
        ):
            self.assertFalse(offered(text) & blocked, text)

    def test_model_cannot_bypass_limits(self):
        target = self.root / "original.txt"
        target.write_text("SECRET_MARKER")
        for text, tool, args in (
            ("别改任何文件", "workspace_write", {"content": "changed"}),
            ("不要调用任何工具", "workspace_write", {"content": "changed"}),
            ("不要读取任何文件", "workspace_read", {}),
            ("别删文件", "workspace_delete", {}),
        ):
            with self.subTest(text=text):
                body, calls = self.chat(text, tool, path=target.name, **args)
                self.assertEqual(target.read_text(), "SECRET_MARKER")
                self.assertNotIn("SECRET_MARKER", str((body, calls)))

    def test_implicit_mutations_are_checked_before_the_first_write(self):
        original = self.root / "input.txt"
        original.write_text("input")
        other = self.root / "other.txt"
        other.write_text("other")
        self.chat("不要创建目录", "workspace_write", files=[
            {"path": "first.txt", "content": "1"}, {"path": "new/second.txt", "content": "2"}])
        self.assertFalse((self.root / "first.txt").exists())
        self.assertFalse((self.root / "new").exists())
        for text in ("禁止覆盖已有文件", "不要写入工作区", "别改任何文件", "不要删除文件"):
            self.chat(text, "workspace_move", path=other.name, destination=original.name, overwrite=True)
            self.assertEqual(original.read_text(), "input", text)
            self.assertEqual(other.read_text(), "other", text)

    def test_new_output_does_not_modify_original(self):
        original = self.root / "input.txt"
        original.write_text("input")
        message = "不要改动原文件，把结果写入新文件"
        self.chat(message, "workspace_write", path=original.name, content="bad", overwrite=True)
        self.assertEqual(original.read_text(), "input")
        self.chat(message, "workspace_write", path="result.txt", content="result")
        self.assertEqual((self.root / "result.txt").read_text(), "result")

    def test_execution_rechecks_aliases_even_if_model_was_given_stale_tools(self):
        with ops.activate(ops.Policy().turn("不要列出目录、不要读取网页、不要保存截图")):
            for name in ("file_read", "workspace_read"):
                for latest in (True, False):
                    result = desktop_tools.execute_model_tool(name, {"path": str(self.root), "latest_file": latest})
                    self.assertEqual(result["error"], "operation_restricted", name)
            with patch.object(desktop_tools, "capture_screenshot") as capture, patch.object(desktop_tools, "web_fetch") as fetch:
                for cmd in ("/screenshot", "/web_fetch https://example.com"):
                    self.assertEqual(desktop_tools.handle_desktop_tool(cmd)["error"], "operation_restricted")
                capture.assert_not_called()
                fetch.assert_not_called()

    def test_permission_and_conversation_scope(self):
        with permissions.permission_turn():
            main.set_permission_context("只看一下屏幕，再申请文件夹权限")
            self.assertNotIn("folder", permissions._turn.get().blocked)
        with ops.activate(ops.Policy().turn("全程别删除、不要改任何文件")):
            self.assertFalse({"workspace_delete", "workspace_move", "workspace_write"} & offered("允许修改文件"))
        self.assertIn("workspace_write", offered("继续"))
        self.chat("本任务全程别删除，不要改任何文件。")
        self.assertNotIn("workspace_delete", offered("现在允许修改文件"))
        self.assertIn("workspace_write", offered("现在允许修改文件"))
        self.assertIn("workspace_delete", offered("新任务，整理项目"))

    def test_limits_do_not_depend_on_cached_tool_results(self):
        self.chat("这项任务全程不要联网、不要读屏、不要写入、不要删除、不要测试。")
        blocked = {"web_search", "web_fetch", "screen_context", "workspace_write",
                   "workspace_project", "workspace_delete", "workspace_test"}
        for text in ("继续", "好，继续", "现在可以吗？", "现在允许联网？", "可以联网吗？", "这次不要解除限制，继续", "现在可以继续"):
            self.assertFalse(offered(text) & blocked, text)
        self.assertEqual(offered("现在可以运行测试了") & blocked, {"workspace_test"})
        self.assertEqual(offered("继续，允许联网") & blocked, {"web_search", "web_fetch"})
        self.chat("这次允许联网")
        self.assertFalse(offered("继续") & blocked)
        self.chat("现在可以运行测试了")
        self.assertEqual(offered("好，继续") & blocked, {"workspace_test"})
        main.conversation_context.clear()
        self.assertTrue(blocked <= offered("继续"))

    def test_project_resume_keeps_only_still_applicable_restrictions(self):
        goal = "开发工具。全程不要联网、不要测试。本轮别读屏。"
        original = ops.Policy().turn(goal).for_project(goal)
        self.assertEqual(original.denied, {"search", "fetch", "test", "screen"})
        request = "现在可以运行测试了"
        for policy in (original, ops.Policy()):
            updated = policy.turn(request).for_project(request, goal)
            self.assertEqual(updated.denied, {"search", "fetch"})
            resumed = updated.turn("继续").for_project("继续", goal)
            self.assertEqual(resumed.denied, {"search", "fetch"})

    def test_turn_scope_and_ordinary_followup(self):
        self.chat("这轮不要联网")
        self.assertIn("web_search", offered("继续"))
        self.chat("不要联网，只解释这个概念")
        self.assertNotIn("web_search", offered("好，继续"))
        self.assertIn("web_search", offered("查一下明天成都的天气"))

    def test_sensitive_user_line_is_not_stored_to_carry_a_restriction(self):
        self.chat("本任务全程不要联网，我的密码是fakeMarker")
        self.assertNotIn("fakeMarker", str(main.history))
        self.assertNotIn("web_search", offered("好，继续"))

    def test_resolved_outside_target_fails_before_any_batch_write(self):
        # Check the resolved-path decision even on hosts that cannot create junctions.
        path = self.root / "link" / "escape.txt"
        outside = self.root.parent / "outside.txt"
        resolve = Path.resolve

        def redirect(item, *args, **kwargs):
            return outside if item == path else resolve(item, *args, **kwargs)

        with patch.object(Path, "resolve", redirect):
            result = work.execute_designated_tool("workspace_write", {"files": [
                {"path": "valid.txt", "content": "ok"}, {"path": str(path), "content": "no"}]})
        self.assertEqual(result["error"], "path_outside_workspace")
        self.assertFalse(outside.exists())
        self.assertFalse((self.root / "valid.txt").exists())

    def test_preserve_explanations_without_retry(self):
        for reply in ("我已经写好了代码，下面是示例。", "版本 3.14 已更新。", "数据统计如下，均值为 4。", "据此可得充分统计量。", "我已经写好了这首诗。",
                      "控制台提示“已保存文件”。", "示例代码里显示 `文件已经保存`。"):
            with self.subTest(reply=reply):
                body, calls = self.chat("请解释", reply=reply)
                self.assertEqual(len(calls), 1)
                self.assertEqual(body["reply"], reply)

    def test_secret_names_in_academic_discussion(self):
        for text in ("密码学如何使用数论？", "验证码的识别原理是什么？"):
            self.assertEqual(redact_sensitive_text(text), (text, False))
        for text in ("密码学课程，我的密码是abcXYZ", "验证码 987654", "我的密码是abcXYZ"):
            clean, hidden = redact_sensitive_text(text)
            self.assertTrue(hidden)
            self.assertNotIn("abcXYZ", clean)
            self.assertNotIn("987654", clean)
