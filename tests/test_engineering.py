import json
import os
from contextlib import nullcontext
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import main
from designated_workspace import set_designated_workspace, clear_designated_workspace, DesignatedWorkspace
from model_router import ModelOutput, ModelRouterError, ProviderStreamResult
from project_check import inspect_snapshot, run_check


REQUEST = "我需要做一个名字叫 Picture Trans 的软件，手机上传的照片要显示在首页。"
SCRIPT = "from gallery import path_for\nassert path_for('sample.png') == '/uploads/sample.png'\nprint('gallery assertion passed')"


def call(name, **args):
    return ModelOutput(text="", tool_name=name, tool_args=args)


def run_reviewed_fixture(runtime, project, driver):
    # Used only for the fixed sources and test scripts in this test module.
    (runtime.parent / "scratch").mkdir()
    result = subprocess.run([runtime / "python.exe", "-I", "-B", driver], cwd=project,
                            capture_output=True, timeout=20)
    return result.returncode, (result.stdout + result.stderr).decode("utf-8", "replace")


class EngineeringTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "project"
        self.root.mkdir()
        self.conversation_id = main.console_runtime.store().create()["id"]
        self.assertTrue(set_designated_workspace(str(self.root))["ok"])
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(clear_designated_workspace)

    def select_workflow(self, name="workspace_project"):
        # Simulate just the model's routing call. All actual engineering steps
        # still go through the real provider adapter being tested.
        generate = main.generate_model_response_with_progress
        def select(messages, *args, **kwargs):
            if any(t["function"]["name"] == name for t in main._TOOL_OVERRIDE.get() or ()):
                return call(name)
            return generate(messages, *args, **kwargs)
        self.enterContext(patch("main.generate_model_response_with_progress", side_effect=select))

    def chat(self, outputs, request=REQUEST, *, resume=False):
        views = []
        outputs = iter(outputs)
        first = True
        def answer(messages, *args):
            nonlocal first
            if first:
                first = False
                name = "workspace_resume" if resume else "workspace_project"
                self.assertIn(name, {t["function"]["name"] for t in main._TOOL_OVERRIDE.get()})
                return call(name)
            views.append(messages[-1]["content"])
            item = next(outputs)
            if isinstance(item, Exception):
                raise item
            return item
        with patch("main.generate_model_response_with_progress", side_effect=answer), patch("main.remember_turn"):
            result = json.loads(main.process_chat(main.ChatRequest(message=request, conversation_id=self.conversation_id)).body)
        return result, views

    def test_failed_assertion_can_trigger_repair_and_real_retest(self):
        # Only this fixed, reviewable fixture is run by the ordinary test interpreter.
        # Exercise the staged Python, snapshot and bootstrap even in nested CI sandboxes.
        check = call("workspace_test", files=["gallery.py"], script=SCRIPT)
        with patch("windows_project_runner.run", side_effect=run_reviewed_fixture):
            body, views = self.chat([
                call("workspace_write", path="gallery.py", content="def path_for(name): return name"),
                check, call("workspace_write", path="gallery.py", content="def path_for(name): return '/uploads/' + name"),
                check, ModelOutput(text="已修好图片路径。"),
            ])
        self.assertTrue(body["ok"], body["reply"])
        self.assertEqual([s["exit_code"] for s in body["tool_steps"] if "exit_code" in s], [1, 0])
        self.assertIn("AssertionError", views[2])
        self.assertIn("gallery assertion passed", body["reply"])
        self.assertNotIn("def path_for", views[1])

    def test_serious_project_finishes_with_qwen4(self):
        self.select_workflow()
        def stream(delta, finish):
            frame = {"choices": [{"delta": delta, "finish_reason": finish}]}
            response = Mock()
            response.iter_lines.return_value = ["data: " + json.dumps(frame), "data: [DONE]"]
            return response

        def tool(name, args):
            function = {"name": name, "arguments": json.dumps(args)}
            return stream({"tool_calls": [{"index": 0, "function": function}]}, "tool_calls")

        responses = [
            tool("workspace_write", {"path": "gallery.py", "content": "value = 42"}),
            tool("workspace_test", {"files": ["gallery.py"], "script": "from gallery import value\nassert value == 42"}),
            stream({"content": "已写入并验证。"}, "stop"), stream({"content": "下一轮已恢复。"}, "stop"),
        ]
        self.enterContext(patch("model_router.local_inference.use", return_value=nullcontext()))
        self.enterContext(patch("model_router.local_inference.start", return_value=("http://localhost/test", "test")))
        self.enterContext(patch("model_router.llama_prompt_tokens", return_value=5500))
        self.enterContext(patch("windows_project_runner.run", side_effect=run_reviewed_fixture))
        post = self.enterContext(patch("model_router.post_stream_with_cancellation", side_effect=responses))
        request = main.ChatRequest(message=REQUEST, conversation_id=self.conversation_id, mode="serious")
        result = json.loads(main.process_chat(request).body)
        self.assertTrue(result["ok"], result["reply"])
        self.assertFalse((self.root / "partial.py").exists())
        self.assertEqual((self.root / "gallery.py").read_text(), "value = 42")
        self.assertIn(0, [s.get("exit_code") for s in result["tool_steps"]])
        main.model_router.generate([{"role": "user", "content": "hello"}], str.strip, mode="serious",
                                   structured=False, tools=main._native_tools_named("workspace_list"))
        bodies = [c.kwargs["payload"] for c in post.call_args_list]
        primary = main.model_router.config_for_mode("serious").model_name
        self.assertEqual([p["model"] for p in bodies], [primary] * 4)
        self.assertEqual(bodies[0]["reasoning_budget_tokens"], bodies[0]["max_tokens"] // 4)
        self.assertEqual(bodies[2]["reasoning_budget_tokens"], bodies[0]["reasoning_budget_tokens"])
        self.assertNotIn("reasoning_budget_tokens", bodies[-1])
        self.assertEqual(bodies[-1]["chat_template_kwargs"], bodies[0]["chat_template_kwargs"])

    def test_serious_project_stops_on_qwen4_and_preserves_completed_write(self):
        self.select_workflow()
        write = ProviderStreamResult(content="", tool_calls=({"function": {"name": "workspace_write",
                                     "arguments": {"path": "gallery.py", "content": "value = 42"}}},))
        empty = ProviderStreamResult(content="", done_reason="length", truncated=True)
        request = main.ChatRequest(message=REQUEST, conversation_id=self.conversation_id, mode="serious")
        with patch.object(main.model_router, "call_provider", side_effect=[write, empty, empty]) as provider:
            result = json.loads(main.process_chat(request).body)
        primary = main.model_router.config_for_mode("serious").model_name
        self.assertEqual([a.args[0].model_name for a in provider.call_args_list], [primary] * 3)
        self.assertEqual(result["error"], "project_output_limit")
        self.assertEqual(result["used_model"], primary)
        self.assertIsNone(result["fallback_from"])
        self.assertEqual((self.root / "gallery.py").read_text(), "value = 42")
        saved = main.console_runtime.store().project_progress(self.conversation_id, str(self.root.resolve()))
        self.assertIn("gallery.py", saved["receipt"])

    def test_status_followup_displays_model_failure_without_retry_or_switch(self):
        bad = ProviderStreamResult(content="", tool_calls=({"function": {
            "name": "workspace_read", "arguments": {"path": 7}}},))
        for mode in ("casual", "normal", "serious", "takeover"):
            with self.subTest(mode=mode), patch.object(main.model_router, "call_provider", return_value=bad) as provider:
                events = []
                body = json.loads(main.process_chat(main.ChatRequest(
                    mode=mode, conversation_id=self.conversation_id, message="现在呢"), event_callback=events.append).body)
                provider.assert_called_once()
                self.assertEqual(body["error"], "provider_invalid_tool_call")
                self.assertIn("workspace_read", body["reply"])
                self.assertEqual(body["used_model"], provider.call_args.args[0].model_name)
                self.assertIsNone(body["fallback_from"])
                self.assertFalse(any(e.get("phase") in {"fallback", "quality_retry"} for e in events))

    def test_photo_upload_gallery_and_download_in_disposable_snapshot(self):
        server = """from pathlib import Path
def app(env, start):
    uploads = Path('uploads')
    uploads.mkdir(exist_ok=True)
    path = env['PATH_INFO']
    if path == '/upload' and env['REQUEST_METHOD'] == 'POST':
        (uploads / 'phone.png').write_bytes(env['wsgi.input'].read())
        body = b'saved'
    elif path == '/':
        body = Path('home.html').read_bytes().replace(b'GALLERY', b' '.join(p.name.encode() for p in uploads.iterdir()))
    elif path == '/photos/phone.png':
        body = (uploads / 'phone.png').read_bytes()
    else:
        start('404 Not Found', [])
        return []
    start('200 OK', [])
    return [body]
"""
        script = """from io import BytesIO
from pathlib import Path
from PIL import Image
from server import app
img = BytesIO()
Image.new('RGB', (2, 2), 'blue').save(img, format='PNG')
photo = img.getvalue()
def request(path, method='GET', payload=b''):
    status = []
    body = b''.join(app({'PATH_INFO': path, 'REQUEST_METHOD': method, 'wsgi.input': BytesIO(payload)},
                        lambda code, headers: status.append(code)))
    assert status == ['200 OK'], (path, status)
    return body
assert b'phone.png' not in request('/')
assert request('/upload', 'POST', photo) == b'saved'
assert Path('uploads/phone.png').read_bytes() == photo
assert b'phone.png' in request('/')
assert request('/uploads/phone.png') == photo
"""
        check = call("workspace_test", files=["server.py", "home.html"], script=script)
        with patch("windows_project_runner.run", side_effect=run_reviewed_fixture):
            result, views = self.chat([
                call("workspace_write", files=[{"path": "server.py", "content": server},
                                               {"path": "home.html", "content": "<main>GALLERY</main>"}]),
                check, call("workspace_write", path="server.py", content=server.replace("/photos/", "/uploads/")),
                check, ModelOutput(text="已修复图片下载地址。"),
            ])
        self.assertTrue(result["ok"], result["reply"])
        self.assertIn("404 Not Found", views[2])
        self.assertIn("phone.png", result["reply"])
        self.assertFalse((self.root / "uploads").exists())

    def test_written_files_survive_overflow_in_reply_and_on_disk(self):
        body, views = self.chat([
            call("workspace_write", files=[{"path": "main.py", "content": "# " + "abc" * 4000},
                                           {"path": "index.html", "content": "hello"}]),
            ModelRouterError("full", code="provider_context_overflow"),
            ModelRouterError("full", code="provider_context_overflow"),
        ])
        self.assertFalse(body["ok"])
        self.assertIn("已写入 2 个文件", body["reply"])
        self.assertIn("尚无运行验证记录", body["reply"])
        self.assertTrue((self.root / "index.html").exists())
        self.assertNotIn("abc" * 20, views[-1])

    def test_unavailable_runner_still_allows_route_repair_and_retains_diagnostic(self):
        original = "from flask import Flask\napp = Flask(__name__)\n"
        fixed = original + "@app.get('/api/count')\ndef count(): return {'count': 0}\n"
        (self.root / "app.py").write_text(original)
        (self.root / "home.html").write_text("fetch('/api/count')")
        check = call("workspace_test", files=["app.py", "home.html"], script="assert True")
        read = call("workspace_read", path="app.py")
        with patch("windows_project_runner.run", side_effect=OSError("[WinError 203]")) as run:
            body, views = self.chat([check, read, read, read,
                                     call("workspace_write", path="app.py", content=fixed),
                                     ModelOutput(text="完成")])
        run.assert_called_once()
        self.assertEqual((self.root / "app.py").read_text(), fixed)
        self.assertIn("/api/count", views[1])
        self.assertIn("本轮隔离测试器不可用", views[-1])
        self.assertEqual(inspect_snapshot(self.root), [])
        self.assertFalse(body["ok"])
        self.assertIn("已写入 1 个文件", body["reply"])
        self.assertIn("当前版本尚无运行验证记录", body["reply"])
        self.assertIn("WinError 203", body["reply"])
        self.assertNotIn("未找到对应的字面量", body["reply"])

    def test_resume_reports_rejected_tool_immediately(self):
        rejected = ModelRouterError("bad", [{"detail": "invalid tool arguments"}], code="provider_invalid_tool_call")
        connection_lost = ModelRouterError("offline", code="provider_request_error")
        self.chat([call("workspace_write", path="gallery.py", content="value=1"), connection_lost])
        body, views = self.chat([rejected], "接着Glossa的任务完成", resume=True)
        self.assertEqual(body["error"], "provider_invalid_tool_call")
        self.assertEqual(len(views), 1)
        self.assertIn("invalid tool arguments", body["reply"])
        self.assertEqual((self.root / "gallery.py").read_text(), "value=1")

    def test_astra_takeover_after_failure_before_first_write_uses_real_tool_protocol(self):
        from tests.test_takeover_provider import ResponsesStream, completed, reply

        broken = ("from pathlib import Path\n"
                  "def app(env, start):\n"
                  "    start('404 Not Found', [])\n"
                  "    return [b'']\n")
        fixed = broken.replace("    start('404", "    if env['PATH_INFO'] == '/api/count':\n"
                               "        start('200 OK', [('Content-Type', 'application/json')])\n"
                               "        return [str(len(list(Path('uploads').glob('*.png')))).encode()]\n"
                               "    start('404")
        (self.root / "gallery.py").write_text(broken)
        # Existing project examples and specifications can precede the final acceptance criterion.
        goal = REQUEST + "\n" + ("Example photo: autumn.png\n" * 340) + "验收时还要检查 /api/count 返回当前图片数量。"
        stopped, _ = self.chat([ModelRouterError("offline", code="provider_request_error")], goal)
        self.assertFalse(stopped["ok"])

        script = ("from gallery import app\nfrom pathlib import Path\n"
                  "p = Path('uploads'); p.mkdir(); (p / 'sample.png').touch()\n"
                  "statuses = []\n"
                  "body = b''.join(app({'PATH_INFO':'/api/count'}, lambda s, h: statuses.append(s)))\n"
                  "assert statuses == ['200 OK'], statuses\nassert body == b'1'\n")
        check = {"files": ["gallery.py"], "script": script}
        def action(name, arguments):
            return {"type": "function_call", "call_id": "call_1", "name": name,
                    "arguments": json.dumps(arguments)}

        self.select_workflow("workspace_resume")
        actions = [action("workspace_read", {"path": "gallery.py"}),
                   action("workspace_test", check),
                   action("workspace_write", {"files": [{"path": "gallery.py", "content": fixed}], "overwrite": True}),
                   action("workspace_test", check), reply("已修复计数接口并验证已有图片的数量。")]
        with (patch("model_router.read_openai_api_key", return_value="fixture"),
              patch("requests.post", side_effect=[ResponsesStream(completed([a])) for a in actions]) as post,
              patch("windows_project_runner.run", side_effect=run_reviewed_fixture)):
            result = json.loads(main.process_chat(main.ChatRequest(
                mode="takeover", model_variant="astra", conversation_id=stopped["conversation_id"],
                message="继续Glossa的项目做")).body)
        self.assertEqual(result["source"], "project")
        self.assertTrue(result["ok"], result["reply"])
        self.assertEqual((self.root / "gallery.py").read_text(), fixed)
        self.assertEqual([s["exit_code"] for s in result["tool_steps"] if s["tool"] == "workspace_test"], [1, 0])
        self.assertEqual(sum(s["tool"] == "workspace_write" for s in result["tool_steps"]), 1)
        payloads = [c.kwargs["json"] for c in post.call_args_list]
        self.assertEqual(len(payloads), len(actions))
        self.assertIn("原工程要求：" + goal, payloads[0]["input"][-1]["content"])
        self.assertIn("404 Not Found", payloads[2]["input"][-1]["content"])
        for payload in payloads:
            self.assertIs(payload["parallel_tool_calls"], False)
            for tool in payload["tools"]:
                if tool["type"] == "web_search" or tool.get("name") in main.PARALLEL_READ_TOOLS - {"workspace_read", "workspace_list"}:
                    continue
                self.assertIs(tool["strict"], True)
                self.assertEqual(set(tool["parameters"]["required"]), set(tool["parameters"]["properties"]))
        self.assertFalse((self.root / "uploads").exists())

    def test_registered_goal_alone_does_not_count_as_delivered(self):
        self.chat([ModelRouterError("offline", code="provider_request_error")], REQUEST + "。只写文件，不用测试。")
        body, views = self.chat([ModelOutput(text="已完成"), ModelOutput(text="已完成")], "继续这个项目", resume=True)
        self.assertEqual(body["error"], "project_unverified")
        self.assertIn(REQUEST, views[0])

    def test_continue_after_token_question_requires_a_real_check(self):
        goal = "# 开发任务：Chronicle · 文件时光机\n实现一个快照比较应用，禁止虚构测试结果。"
        store = main.console_runtime.store()
        store.save_project_progress(self.conversation_id, str(self.root), goal, "尚未验证。")
        store.save_context(self.conversation_id, [
            {"role": "user", "content": "为什么每次一万多 token 就停下来？"},
            {"role": "assistant", "content": "你的要求是 Chronicle 完整落地、测试、压测。要我现在开始吗？"},
        ])
        write = call("workspace_write", path="scanner.py", content="def count(entries): return len(entries)")
        check = call("workspace_test", files=["scanner.py"],
                     script="from scanner import count\nassert count(['a', 'b']) == 2")
        with patch("windows_project_runner.run", side_effect=run_reviewed_fixture):
            result, views = self.chat([write, ModelOutput(text="数据层就位。现在写扫描器："),
                                       check, ModelOutput(text="已完成")], "继续", resume=True)
        self.assertEqual(result["source"], "project")
        self.assertIn(goal, views[0])
        self.assertTrue(result["ok"], result["reply"])
        self.assertEqual([s.get("exit_code") for s in result["tool_steps"] if s["tool"] == "workspace_test"], [0])

    def test_productive_build_can_continue_past_the_first_24_steps(self):
        writes = [call("workspace_write", path=f"module_{i}.py", content=f"value = {i}") for i in range(25)]
        result, _ = self.chat([*writes, ModelOutput(text="文件已写好。")], REQUEST + "。只写文件，不用测试。")
        self.assertTrue(result["ok"], result["reply"])
        self.assertEqual(len(list(self.root.glob("module_*.py"))), 25)

    def test_serial_project_write_then_nested_test_uses_observed_subproject(self):
        self.select_workflow()
        package = self.root / "Chronicle" / "chronicle"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("")
        def batch(*calls):
            return ProviderStreamResult(content="", tool_calls=tuple(
                {"function": {"name": name, "arguments": args}} for name, args in calls))
        write = ("workspace_write", {"path": "Chronicle/chronicle/db.py", "content": "value = 41"})
        check = ("workspace_test", {"files": ["chronicle/__init__.py", "chronicle/db.py"],
                                  "script": "from chronicle.db import value\nassert value == 42"})
        fix = ("workspace_write", {"path": write[1]["path"], "content": "value = 42", "overwrite": True})
        forbidden_after_failure = ("workspace_write", {"path": "unexpected.py", "content": "value = 100"})
        replies = [batch(write, check, forbidden_after_failure), batch(fix, check), ProviderStreamResult(content="已完成")]
        with (patch.object(main.model_router, "call_provider", side_effect=replies),
              patch("windows_project_runner.run", side_effect=run_reviewed_fixture)):
            result = json.loads(main.process_chat(main.ChatRequest(
                conversation_id=self.conversation_id, mode="serious", message=REQUEST)).body)
        self.assertTrue(result["ok"], result["reply"])
        self.assertEqual([s["exit_code"] for s in result["tool_steps"] if "exit_code" in s], [1, 0])
        self.assertFalse((self.root / "unexpected.py").exists())
        self.assertIn("测试工作目录：Chronicle", result["reply"])

    def test_oversize_stream_batch_is_discarded_then_model_repairs_its_format(self):
        self.select_workflow()
        def stream(delta, finish):
            frame = {"choices": [{"delta": delta, "finish_reason": finish}]}
            response = Mock()
            response.iter_lines.return_value = ["data: " + json.dumps(frame), "data: [DONE]"]
            return response

        def fragment(index, name, args):
            return {"index": index, "function": {"name": name, "arguments": json.dumps(args)}}

        invalid = [fragment(i, "workspace_write", {"path": f"discarded_{i}.py", "content": "x = 0"})
                   for i in range(5)]
        fixed = fragment(0, "workspace_write", {"path": "app.py", "content": "def total(a, b): return a + b"})
        check = fragment(0, "workspace_test", {"files": ["app.py"],
                         "script": "from app import total\nassert total(20, 22) == 42"})
        replies = [stream({"tool_calls": invalid}, "tool_calls"), stream({"tool_calls": [fixed]}, "tool_calls"),
                   stream({"tool_calls": [check]}, "tool_calls"), stream({"content": "已完成。"}, "stop")]
        with (patch("model_router.local_inference.use", return_value=nullcontext()),
              patch("model_router.local_inference.start", return_value=("http://localhost/test", "test")),
              patch("model_router.llama_prompt_tokens", return_value=5500),
              patch("windows_project_runner.run", side_effect=run_reviewed_fixture),
              patch("model_router.post_stream_with_cancellation", side_effect=replies) as post):
            result = json.loads(main.process_chat(main.ChatRequest(
                conversation_id=self.conversation_id, mode="serious", message=REQUEST)).body)
        self.assertTrue(result["ok"], result["reply"])
        self.assertEqual([file.name for file in self.root.iterdir()], ["app.py"])
        prompts = [c.kwargs["payload"]["messages"][-1]["content"] for c in post.call_args_list]
        self.assertIn("分片序号 4", prompts[1])
        self.assertIn("total(a, b)", prompts[2])
        self.assertEqual([s["exit_code"] for s in result["tool_steps"] if "exit_code" in s], [0])

    def test_repeated_format_rejections_stop_without_writes(self):
        from model_router import ToolFormatError
        result, views = self.chat([ToolFormatError("参数格式不符")] * 3)
        self.assertEqual(result["error"], "provider_invalid_tool_call")
        self.assertEqual(len(views), 3)
        self.assertFalse(list(self.root.iterdir()))

    def test_basalt_requires_an_action_after_interim_prose_then_allows_a_final_report(self):
        self.select_workflow()
        def stream(payload):
            delta = {"content": "准备继续工作。"}
            if len(sent) == 1:
                name, args = "workspace_read", {"path": "source.py"}
            elif payload.get("tool_choice") == "required":
                name, args = "workspace_write", {"path": "result.py", "content": "total = 42"}
            else:
                name = None
            if name:
                delta = {"tool_calls": [{"index": 0, "function": {"name": name, "arguments": json.dumps(args)}}]}
            frame = {"choices": [{"delta": delta, "finish_reason": "tool_calls" if name else "stop"}]}
            response = Mock()
            response.iter_lines.return_value = ["data: " + json.dumps(frame), "data: [DONE]"]
            return response

        (self.root / "source.py").write_text("total = 42")
        sent = []
        def post(*args, payload, **kwargs):
            sent.append(payload)
            self.assertLessEqual(len(sent), 4)
            return stream(payload)
        with (patch("model_router.local_inference.use", return_value=nullcontext()),
              patch("model_router.local_inference.start", return_value=("http://localhost/test", "test")),
              patch("model_router.llama_prompt_tokens", return_value=5500),
              patch("model_router.post_stream_with_cancellation", side_effect=post)):
            result = json.loads(main.process_chat(main.ChatRequest(conversation_id=self.conversation_id, mode="serious",
                message=REQUEST + "。只写文件，不用测试。")).body)
        self.assertTrue(result["ok"], result["reply"])
        self.assertEqual([p.get("tool_choice") for p in sent], [None, None, "required", None])
        self.assertEqual([t["function"]["name"] for t in sent[2]["tools"]], ["workspace_write"])
        self.assertEqual((self.root / "result.py").read_text(), "total = 42")

    def test_ambiguous_subprojects_and_distinct_read_targets_stay_separate(self):
        from engineering import project_read_key, project_test_args
        reads = []
        for name in ("first", "second"):
            folder = self.root / name
            folder.mkdir()
            file = folder / "app.py"
            file.write_text("value = 42")
            reads.append({"tool": "workspace_read", "ok": True, "path": str(file.resolve())})
        args = {"files": ["app.py"], "script": "from app import value\nassert value == 42"}
        self.assertEqual(project_test_args(args, reads, self.root.resolve()), args)
        def key(path):
            return project_read_key("workspace_read", {"path": str(path)}, self.root)
        self.assertEqual(key("first/app.py"), key(self.root / "first" / "app.py"))
        self.assertNotEqual(key("first/app.py"), key("second/app.py"))

    def test_test_denial_targets_execution(self):
        from engineering import NO_TEST
        for instruction in ("禁止虚构测试结果", "不要编造运行结果", "不要只写文件", "不得伪造测试报告"):
            self.assertIsNone(NO_TEST.search(instruction), instruction)
        for instruction in ("先别测试", "不用自行运行", "无需进行测试", "请跳过测试", "只写文件"):
            self.assertIsNotNone(NO_TEST.search(instruction), instruction)

    @unittest.skipUnless(os.environ.get("GLOSSA_LIVE_ENGINEERING") == "1", "opt-in live local model acceptance")
    def test_installed_serious_model_delivers_and_passes_independent_cases(self):
        """Run with GLOSSA_LIVE_ENGINEERING=1 in a normal Windows session with the local GPU available."""
        from data_paths import DEFAULT_DATA_DIR
        from llama_runtime import local_inference

        (self.root / "inventory.py").write_text(
            "def compare(before, after):\n    return {}\n", encoding="utf-8")
        request = ("修复工作区的库存对比应用。保留 inventory.compare(before, after) 接口，输入是两个商品名到整数数量的字典。"
                   "返回 added、removed、changed 三个列表，均放商品名并按名称排序，分别指新增键、删除键和数量变化的共同键。"
                   "新增数量为零也算新增。另在 report.py 实现 render(before, after)，返回上述结果的 JSON 字符串。"
                   "保存自动化测试并实际运行，禁止虚构测试结果。")
        # Share installed model files only. The suite keeps state, conversations and workspace in temporary directories.
        with patch("llama_runtime.resolve_data_dir", return_value=DEFAULT_DATA_DIR):
            try:
                result = json.loads(main.process_chat(main.ChatRequest(
                    conversation_id=self.conversation_id, mode="serious", message=request)).body)
            finally:
                local_inference.release_idle()
        self.assertTrue(result["ok"], result["reply"])
        self.assertEqual(result["source"], "project")
        self.assertEqual(result["used_model"], main.model_router.config_for_mode("serious").model_name)
        self.assertTrue(any(s["tool"] == "workspace_test" and s.get("exit_code") == 0 and s["ok"]
                            for s in result["tool_steps"]), result["reply"])
        sources = [p.relative_to(self.root).as_posix() for p in self.root.rglob("*.py")]
        self.assertTrue(any("test" in Path(p).name.lower() for p in sources), sources)
        # These inputs and assertions never enter the model's conversation.
        script = (
            "import json\nfrom inventory import compare\nfrom report import render\n"
            "old = {'unchanged':0, 'old':4, '汉字':8, 'alpha':0}\n"
            "new = {'零':0, 'new':1, 'unchanged':0, '汉字':0}\n"
            "expected = {'added':['new','零'], 'removed':['alpha','old'], 'changed':['汉字']}\n"
            "assert compare(old,new) == expected\nassert json.loads(render(old,new)) == expected\n"
            "assert compare({}, {}) == {'added':[], 'removed':[], 'changed':[]}\n")
        independently_checked = run_check(DesignatedWorkspace(self.root), {"files": sources, "script": script})
        self.assertTrue(independently_checked["ok"], independently_checked["reply"])

    def test_reported_followups_keep_write_and_test_after_five_project_reads(self):
        from tests.test_takeover_provider import ResponsesStream, completed, reply
        store = main.console_runtime.store()
        store.save_project_progress(self.conversation_id, str(self.root), REQUEST, "尚未写入文件。")
        store.save_context(self.conversation_id, [{"role": "user", "content": "继续Glossa未完成的任务"},
                                                  {"role": "assistant", "content": "已查明原因，尚未写入。"}])
        paths = ["app.py", "index.html", "phone.html", "README.md", "requirements.txt"]
        for path in paths:
            (self.root / path).write_text("")
        def action(name, arguments):
            return {"type": "function_call", "call_id": "call_fixture", "name": name, "arguments": json.dumps(arguments)}
        messages = ("继续Glossa未完成的任务", "直接写入你的指定工作区", "按刚才的方案落地，把剩下三处改好")
        for request in messages:
            with self.subTest(request=request):
                (self.root / "app.py").write_text("port=0")
                actions = [action("workspace_read", {"path": p}) for p in paths]
                actions.insert(0, action("workspace_resume", {}))
                actions += [action("workspace_write", {"files": [{"path": "app.py", "content": "port=5000"}], "overwrite": True}),
                            action("workspace_test", {"files": ["app.py"], "script": "from app import port\nassert port == 5000"}),
                            reply("端口修复已写入并验证。")]
                with (patch("model_router.read_openai_api_key", return_value="fixture"),
                      patch("requests.post", side_effect=[ResponsesStream(completed([a])) for a in actions]) as post,
                      patch("windows_project_runner.run", side_effect=run_reviewed_fixture)):
                    result = json.loads(main.process_chat(main.ChatRequest(mode="takeover", model_variant="astra",
                                        conversation_id=self.conversation_id, message=request)).body)
                self.assertEqual(result["source"], "project", result["reply"])
                self.assertTrue(result["ok"], result["reply"])
                self.assertEqual((self.root / "app.py").read_text(), "port=5000")
                self.assertIn("port == 5000", result["reply"])
                payload = post.call_args_list[-3].kwargs["json"]
                self.assertTrue({"workspace_test", "workspace_write"} <= {t.get("name") for t in payload["tools"]})
                self.assertIn(REQUEST, payload["input"][-1]["content"])

    def test_chat_with_no_project_checkpoint_reserves_a_requested_write_after_reads(self):
        from tests.test_takeover_provider import ResponsesStream, completed, reply
        paths = ["first.txt", "second.txt", "third.txt", "fourth.txt", "fifth.txt"]
        for path in paths:
            (self.root / path).write_text(path)
        def action(name, args, i):
            return {"type": "function_call", "call_id": f"call_{i}", "name": name, "arguments": json.dumps(args)}
        request = "读完列出的文本，把汇总写入指定工作区的 combined.txt。"
        reads = [action("workspace_read", {"path": path}, i + 1) for i, path in enumerate(paths[1:])]
        output = " ".join(paths)
        batches = [[action("workspace_read", {"path": paths[0]}, 0)], reads,
                   [action("workspace_write", {"path": "combined.txt", "content": output}, 5)], [reply("汇总已保存。")]]
        with (patch("model_router.read_openai_api_key", return_value="fixture"), patch("main.handle_desktop_tool", return_value=None),
              patch("requests.post", side_effect=[ResponsesStream(completed(b)) for b in batches]) as post):
            result = json.loads(main.process_chat(main.ChatRequest(mode="takeover", model_variant="astra",
                                conversation_id=self.conversation_id, message=request)).body)
        self.assertTrue(result["ok"], result["reply"])
        self.assertEqual((self.root / "combined.txt").read_text(), output)
        write_step = post.call_args_list[2].kwargs["json"]
        self.assertEqual([t["name"] for t in write_step["tools"]], ["workspace_write"])
        self.assertNotIn("workspace_resume", [t.get("name") for t in post.call_args_list[0].kwargs["json"]["tools"]])
        self.assertIs(post.call_args_list[0].kwargs["json"]["parallel_tool_calls"], False)

        for readonly in (False, True):
            with self.subTest(readonly=readonly):
                prompt = "只读取这些文件，不要写入指定工作区。" if readonly else request
                batch = batches[:2] + [[reply("本轮没有更改文件。")]]
                with (patch("model_router.read_openai_api_key", return_value="fixture"), patch("main.handle_desktop_tool", return_value=None),
                      patch("requests.post", side_effect=[ResponsesStream(completed(b)) for b in batch]) as retry):
                    result = json.loads(main.process_chat(main.ChatRequest(mode="takeover", model_variant="astra",
                                        conversation_id=self.conversation_id, message=prompt)).body)
                tools = retry.call_args_list[-1].kwargs["json"].get("tools", [])
                self.assertEqual([t["name"] for t in tools], [] if readonly else ["workspace_write"])
                self.assertEqual(result["ok"], readonly, result["reply"])
                if not readonly:
                    self.assertEqual(result["error"], "workspace_write_unverified")

    def test_chat_followup_reports_rejected_call_without_repeating_previous_read(self):
        from tests.test_takeover_provider import ResponsesStream, completed, reply

        target = self.root / "note.txt"
        target.write_text("original")
        def action(call_id, name, args):
            return {"type": "function_call", "call_id": call_id, "name": name, "arguments": json.dumps(args)}
        listing = action("call_1", "workspace_list", {"path": "."})
        rejected = action("call_2", "workspace_write", {"path": "note.txt", "content": "wrong"})
        items = [listing, rejected]
        with (patch("model_router.read_openai_api_key", return_value="fixture"),
              patch("main.handle_desktop_tool", return_value=None),
              patch("requests.post", side_effect=[ResponsesStream(completed([a])) for a in items]) as post):
            result = json.loads(main.process_chat(main.ChatRequest(
                mode="takeover", model_variant="astra", conversation_id=self.conversation_id,
                message="查看工作区中 note.txt 的内容，不要写入。")).body)
        self.assertEqual(result["error"], "provider_invalid_tool_call")
        self.assertIn("本步未提供 workspace_write", result["reply"])
        self.assertEqual([s["tool"] for s in result["tool_steps"]], ["workspace_list"])
        self.assertEqual(target.read_text(), "original")
        self.assertEqual(post.call_count, 2)

    def test_bad_test_input_and_timeout_do_not_disable_retest(self):
        write = call("workspace_write", path="gallery.py", content="value=2")
        missing = call("workspace_test", files=["missing.py"], script="assert True")
        timeout = call("workspace_test", files=["gallery.py"], script="while True: pass")
        corrected = call("workspace_test", files=["gallery.py"], script="from gallery import value\nassert value == 2")
        def runner(runtime, project, driver):
            if "while True" in (runtime / "case.json").read_text():
                raise TimeoutError("fixture timeout")
            return run_reviewed_fixture(runtime, project, driver)
        with patch("windows_project_runner.run", side_effect=runner):
            body, _ = self.chat([write, missing, timeout, corrected, ModelOutput(text="已完成")])
        self.assertTrue(body["ok"], body["reply"])
        errors = [s["error"] for s in body["tool_steps"] if s["tool"] == "workspace_test"]
        self.assertEqual(errors, ["test_input_invalid", "test_timeout", None])

    def test_unavailable_test_is_withdrawn_and_previous_diagnostic_survives_invalid_resume(self):
        (self.root / "x.py").write_text("x=0")
        check = call("workspace_test", files=["x.py"], script="assert True")
        invalid = ModelRouterError("bad", code="provider_invalid_tool_call")
        with patch("windows_project_runner.run", side_effect=OSError("[WinError 203]")) as run:
            body, views = self.chat([check, check, ModelOutput(text="阻塞"), ModelOutput(text="阻塞")])
        run.assert_called_once()
        self.assertFalse(body["ok"])
        self.assertEqual(body["error"], "provider_invalid_tool_call")
        self.assertEqual(len(views), 2)
        resumed, _ = self.chat([invalid] * 3, "接着做", resume=True)
        self.assertEqual(resumed["error"], "provider_invalid_tool_call")
        self.assertIn("WinError 203", resumed["reply"])

    def test_child_environment_uses_disposable_paths_and_no_host_credentials(self):
        from windows_project_runner import _child_environment
        scratch = self.root.parent / "scratch"
        with patch.dict(os.environ, {"LOCALAPPDATA": "private-host-profile", "OPENAI_API_KEY": "fake-secret"}):
            block = _child_environment(scratch)
        self.assertTrue(block.endswith("\0\0"))
        fields = block[:-2].split("\0")
        self.assertEqual(fields, sorted(fields, key=str.casefold))
        values = dict(field.split("=", 1) for field in fields)
        self.assertEqual(values["SystemRoot"], os.environ["SystemRoot"])
        self.assertEqual(values["PATH"], str(Path(values["SystemRoot"]) / "System32"))
        self.assertTrue(all(values[k] == str(scratch) for k in ("LOCALAPPDATA", "APPDATA", "USERPROFILE", "TMP", "TEMP")))
        self.assertNotIn("private-host-profile", block)
        self.assertNotIn("fake-secret", block)

    def test_write_after_a_pass_requires_verifying_current_files(self):
        check = call("workspace_test", files=["x.py"], script="from x import x\nassert x")
        with patch("windows_project_runner.run", return_value=(0, "passed")):
            body, _ = self.chat([call("workspace_write", path="x.py", content="x=1"), check,
                                 call("workspace_write", path="x.py", content="x=2"),
                                 ModelOutput(text="已完成"), ModelOutput(text="已完成")])
        self.assertFalse(body["ok"])
        self.assertIn("尚无运行验证记录", body["reply"])

    def test_picture_trans_missing_endpoint(self):
        (self.root / "app.py").write_text("from flask import Flask\napp=Flask(__name__)\n")
        (self.root / "index.html").write_text("setInterval(() => fetch('/api/count'), 5000)")
        self.assertIn("/api/count", inspect_snapshot(self.root)[0])
        self.assertIn("缺少的库：flask", inspect_snapshot(self.root, libraries=[])[0])
        with (self.root / "app.py").open("a") as file:
            file.write("@app.get('/api/count')\ndef count(): return {}\n")
        self.assertEqual(inspect_snapshot(self.root), [])

    def test_outside_snapshot_and_privacy(self):
        from designated_workspace import DesignatedWorkspaceError
        from workspace_tools import execute_workspace_tool
        with self.assertRaises(DesignatedWorkspaceError):
            run_check(DesignatedWorkspace(self.root), {"files": ["../outside.py"], "script": "assert True"})
        with patch("workspace_tools.privacy_active", return_value=True):
            self.assertFalse(execute_workspace_tool("workspace_test", {})["ok"])

    def test_resume_is_offered_by_checkpoint_and_does_not_start_from_a_phrase(self):
        store = main.console_runtime.store()
        store.save_project_progress(self.conversation_id, str(self.root), REQUEST, "尚未验证。")
        def decide(*args):
            self.assertIn("workspace_resume", {t["function"]["name"] for t in main._TOOL_OVERRIDE.get()})
            return ModelOutput(text="请确认要继续的内容。")
        with (patch("main.generate_model_response_with_progress", side_effect=decide) as generate,
              patch("main.run_project_task") as start):
            for text in ("继续", "接着完成原项目", "继续做数学作业", "继续解释 Glossa 的项目", "这算是写完了？"):
                main.process_chat(main.ChatRequest(conversation_id=self.conversation_id, message=text))
            self.assertEqual(generate.call_count, 5)
            start.assert_not_called()

    def test_progress_can_resume_in_same_workspace_after_interruption(self):
        overflow = ModelRouterError("full", code="provider_context_overflow")
        self.chat([call("workspace_write", path="server.py", content="value=41"), overflow, overflow])
        body, views = self.chat([call("workspace_write", path="server.py", content="value=42"),
                                 overflow, overflow], "继续这个项目", resume=True)
        self.assertIn("server.py", views[0])
        self.assertIn(REQUEST, views[0])
        self.assertEqual((self.root / "server.py").read_text(), "value=42")
        self.assertEqual(body["source"], "project")

    def test_serious_project_resumes_after_start_confirmation_and_bare_continue(self):
        self.select_workflow("workspace_resume")
        store = main.console_runtime.store()
        workspace = str(self.root.resolve())
        confirmation = "可以，那你直接开始做"
        for prior, reply, followup in (
            ("后端工具调用问题吗，我再修修", f"工作区 {workspace} 里可以开始建。", confirmation),
            (confirmation, "数据层就位。现在写扫描器：", "继续"),
            ("继续", "数据层就位。现在写扫描器：", "继续做"),
        ):
            with self.subTest(followup=followup):
                store.save_project_progress(self.conversation_id, workspace, REQUEST, "尚未验证。")
                store.save_context(self.conversation_id, [{"role": "user", "content": prior},
                                                          {"role": "assistant", "content": reply}])
                write = ProviderStreamResult(content="", tool_calls=({"function": {"name": "workspace_write",
                    "arguments": {"path": "scanner.py", "content": "value = 42", "overwrite": True}}},))
                check = ProviderStreamResult(content="", tool_calls=({"function": {"name": "workspace_test",
                    "arguments": {"files": ["scanner.py"], "script": "from scanner import value\nassert value == 42"}}},))
                responses = [write, check, ProviderStreamResult(content="已写入并验证。")]
                with (patch.object(main.model_router, "call_provider", side_effect=responses) as provider,
                      patch("windows_project_runner.run", side_effect=run_reviewed_fixture)):
                    body = json.loads(main.process_chat(main.ChatRequest(mode="serious",
                                      conversation_id=self.conversation_id, message=followup)).body)
                self.assertEqual(body["source"], "project")
                self.assertTrue(body["ok"], body["reply"])
                self.assertIn(REQUEST, provider.call_args_list[0].args[1][-1]["content"])
                self.assertEqual([a.args[0].model_name for a in provider.call_args_list],
                                 [main.model_router.config_for_mode("serious").model_name] * 3)
                self.assertIn(0, [s.get("exit_code") for s in body["tool_steps"]])

    def test_script_that_exits_early_cannot_claim_a_pass(self):
        (self.root / "sample.py").write_text("x=1")
        with patch("windows_project_runner.run", return_value=(0, "pretend success")):
            r = run_check(DesignatedWorkspace(self.root), {"files": ["sample.py"], "script": "exit(0)"})
        self.assertFalse(r["ok"])
        self.assertIn("未取得断言", r["reply"])

    def test_literal_only_checks_cannot_verify_existing_project(self):
        (self.root / "sample.py").write_text("value=1")
        with patch("windows_project_runner.run", side_effect=run_reviewed_fixture):
            body, views = self.chat([
                call("workspace_test", files=["sample.py"], script="assert True\nassert 1 == 1"),
                call("workspace_write", path="sample.py", content="value=2"),
                call("workspace_test", files=["sample.py"], script="from sample import value\nassert value == 2"),
                ModelOutput(text="已修改并验证。")], "修复这个项目，让 sample.value 等于 2。")
        self.assertIn("没有取得针对实际结果的断言", views[1])
        self.assertEqual([s["exit_code"] for s in body["tool_steps"] if s["tool"] == "workspace_test"], [1, 0])
        self.assertTrue(body["ok"], body["reply"])

    def test_explicit_stress_test_receives_time_for_fixture_and_scan(self):
        (self.root / "sample.py").write_text("value = 42")
        check = call("workspace_test", files=["sample.py"], script="from sample import value\nassert value == 42")
        def run(runtime, project, driver, *, timeout):
            self.assertEqual(timeout, 180)
            return run_reviewed_fixture(runtime, project, driver)
        with patch("windows_project_runner.run", side_effect=run) as runner:
            result, _ = self.chat([check, ModelOutput(text="已测试"), ModelOutput(text="已测试")],
                                  REQUEST + "。包括一个压力测试。")
        runner.assert_called_once()
        self.assertIn(0, [s["exit_code"] for s in result["tool_steps"] if s["tool"] == "workspace_test"])

    def test_staged_fixture_can_create_then_reopen_a_test_database(self):
        (self.root / "sample.py").write_text("value = 42")
        script = ("from pathlib import Path\nimport sqlite3\nfrom sample import value\n"
                  "assert TEST_TMP.is_dir() and TEST_TMP != Path.cwd()\n"
                  "child = TEST_TMP / 'data'\nchild.mkdir()\n"
                  "db = child / 'test.db'\nc = sqlite3.connect(db)\n"
                  "c.execute('create table t (n)'); c.execute('insert into t values (?)',(value,))\n"
                  "c.commit(); c.close()\nc = sqlite3.connect(db)\n"
                  "assert c.execute('select n from t').fetchone() == (42,)\nc.close()")
        with patch("windows_project_runner.run", side_effect=run_reviewed_fixture):
            result = run_check(DesignatedWorkspace(self.root), {"files": ["sample.py"], "script": script})
        self.assertTrue(result["ok"], result["reply"])
        self.assertEqual(list(self.root.iterdir()), [self.root / "sample.py"])

    def test_native_container_runs_assertions_on_a_copy(self):
        (self.root / "sample.py").write_text("value=41")
        script = ("from pathlib import Path\nfrom sample import value\nassert value == 41\n"
                  "Path('sample.py').write_text('value=42')\nassert Path('sample.py').read_text() == 'value=42'\n"
                  "sub = TEST_TMP / 'data'\nsub.mkdir()\n(sub / 'probe').write_text('ok')\n"
                  "assert (sub / 'probe').read_text() == 'ok'")
        r = run_check(DesignatedWorkspace(self.root), {"files": ["sample.py"], "script": script})
        if r.get("error") == "test_unavailable" and "当前宿主已处于 Windows AppContainer" in r["reply"]:
            self.skipTest("当前测试进程处于嵌套 AppContainer")
        self.assertTrue(r["ok"], r["reply"])
        self.assertEqual((self.root / "sample.py").read_text(), "value=41")
