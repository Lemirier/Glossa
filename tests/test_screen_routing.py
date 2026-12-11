"""Exercise the complete chat path with controlled pixels and no external requests."""

import base64
from collections import deque
from dataclasses import replace
from io import BytesIO
import json
import os
import unittest
from unittest.mock import patch

from PIL import Image

import main
from model_router import ModelOutput, ProviderStreamResult, llama_chat_messages
from screen_context import OCRExtraction, OCRUnavailableError, ScreenCapture
from tests.test_takeover_provider import ResponsesStream, completed, reply


def capture(color):
    return ScreenCapture(Image.new("RGB", (64, 48), color), "external_window", "Fixture", "probe.exe")


def decision(*names):
    return ProviderStreamResult(content="", tool_calls=tuple(
        {"function": {"name": name, "arguments": {}}} for name in names))


def image_pixel(data):
    with Image.open(BytesIO(base64.b64decode(data.split(",")[-1]))) as image:
        return image.getpixel((20, 20))


class ScreenRoutingTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(main, "history", deque()))
        self.enterContext(patch.object(main, "vision_mode_forced", False))
        self.enterContext(patch.object(main, "conversation_context", type(main.conversation_context)()))
        self.screen = main.screen_context_provider
        self.screen.clear_cache()
        self.addCleanup(self.screen.clear_cache)
        self.grab = self.enterContext(patch.object(self.screen, "_capture_for_mode", return_value=capture("red")))
        self.ocr = self.enterContext(patch.object(self.screen, "extract_text_from_image", side_effect=OCRUnavailableError()))
        self.describe = self.enterContext(patch.object(main.model_router, "describe_image",
                                                        side_effect=AssertionError("unnecessary vision model load")))

    def chat(self, message, mode="normal", **kwargs):
        response = main.process_chat(main.ChatRequest(message=message, mode=mode, **kwargs))
        return json.loads(response.body)

    def test_native_images_go_to_selected_local_model_without_ocr(self):
        self.grab.side_effect = [capture("red"), capture("blue"), capture("lime")]
        for mode, expected in (("normal", (255, 0, 0)), ("serious", (0, 0, 255)), ("casual", (0, 255, 0))):
            with (self.subTest(mode=mode),
                  patch.object(main.model_router, "call_provider", side_effect=[
                      decision("screen_context"), ProviderStreamResult(content="已看到图形。")]) as send):
                result = self.chat("识别屏幕", mode)
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["screen_context_vision_mode"], "native")
                self.assertTrue(result["screen_context_vision_succeeded"])
                self.assertFalse(result["screen_context_ocr_succeeded"])
                messages = send.call_args.args[1]
                self.assertEqual([m["role"] for m in messages[-3:]], ["user", "assistant", "tool"])
                data, = messages[-3]["images"]
                self.assertEqual(image_pixel(data), expected)
                self.assertEqual(image_pixel(llama_chat_messages(messages)[-3]["content"][0]["image_url"]["url"]), expected)
                self.assertNotIn(data, json.dumps(result))
                self.assertNotIn(data, str(main.history))
                self.assertNotIn(data, str(send.call_args_list[0].args[1]))
                self.assertIsNone(self.screen._cache)
        self.describe.assert_not_called()
        self.assertEqual(self.grab.call_count, 3)

    def test_takeover_wire_preserves_image_and_tool_call_id(self):
        action = {"type": "function_call", "name": "screen_context", "call_id": "actual_id", "arguments": "{}"}
        with (patch.object(self.screen, "config", replace(self.screen.config, auto_remote_images=True)),
              patch("model_router.read_openai_api_key", return_value="fixture"),
              patch("requests.post", side_effect=[ResponsesStream(completed([item]))
                    for item in (action, reply("红色。"))]) as post):
            result = self.chat("当前窗口里什么颜色？", "takeover", model_variant="astra")
        self.assertTrue(result["ok"], result)
        data = post.call_args.kwargs["json"]["input"]
        self.assertEqual(data[-1]["type"], "function_call_output")
        self.assertEqual(data[-1]["call_id"], "actual_id")
        part = next(p for item in data if item.get("role") == "user" and isinstance(item["content"], list)
                    for p in item["content"] if p["type"] == "input_image")
        self.assertEqual(image_pixel(part["image_url"]), (255, 0, 0))
        self.assertNotIn("base64", data[-1]["output"])

    def test_takeover_auto_uses_local_description_unless_pixels_are_enabled(self):
        self.describe.side_effect = None
        self.describe.return_value = "这是红色图块。"
        with (patch.object(self.screen, "config", replace(self.screen.config, auto_remote_images=False)),
              patch.object(main.model_router, "call_provider", side_effect=[
                  decision("screen_context"), ProviderStreamResult(content="红色。"),
                  ProviderStreamResult(content="红色。")]) as send):
            automatic = self.chat("识别屏幕", "takeover")
            self.assertEqual(automatic["screen_context_vision_mode"], "description")
            self.assertNotIn("images", send.call_args.args[1][-3])
            self.assertIn("红色图块", send.call_args.args[1][-1]["content"])
            manual = self.chat("/screen 里面是什么？", "takeover")
            self.assertEqual(manual["screen_context_vision_mode"], "native")
            self.assertEqual(image_pixel(send.call_args.args[1][-3]["images"][0]), (255, 0, 0))
            self.describe.assert_called_once()

    def test_attachment_and_screen_are_separate_in_both_routes(self):
        out = BytesIO()
        capture("blue").image.save(out, "PNG")
        attachment = {"screenshot_number": 1, "png_base64": base64.b64encode(out.getvalue()).decode()}
        for prefix in ("", "/screen "):
            outputs = [] if prefix else [decision("screen_context")]
            with (self.subTest(prefix=prefix),
                  patch.object(main.model_router, "call_provider",
                               side_effect=outputs + [ProviderStreamResult(content="红和蓝。")]) as send):
                result = self.chat(prefix + "对比附件和屏幕的颜色", attachments=[attachment])
                self.assertTrue(result["ok"], result)
                images = send.call_args.args[1][-3]["images"]
                self.assertEqual(list(map(image_pixel, images)), [(0, 0, 255), (255, 0, 0)])
        self.assertEqual(self.grab.call_count, 2)

    def test_screen_can_inform_a_model_selected_preview(self):
        with (patch("main.generate_model_response_with_progress", side_effect=[
                ModelOutput(text="", tool_name="screen_context"),
                ModelOutput(text="", tool_name="workspace_preview"),
                ModelOutput(text="预览", workspace={"kind": "code", "content": "print(1)", "language": "python",
                                                 "title": "example.py"})]) as generate,
              patch("main.persist_generated_workspace") as persist):
            result = self.chat("先识别屏幕，再写一个示例")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["source"], "workspace_preview")
        messages = generate.call_args.args[0]
        self.assertEqual(sum(len(m.get("images", ())) for m in messages), 1)
        self.assertEqual(image_pixel(messages[-1]["images"][0]), (255, 0, 0))
        persist.assert_not_called()

    def test_batch_preserves_pixels_and_other_evidence(self):
        first = ModelOutput(text="", tool_calls=[
            {"name": "screen_context", "arguments": {}},
            {"name": "file_read", "arguments": {"path": r"C:\sample.txt"}}])
        with (patch("main.generate_model_response_with_progress",
                    side_effect=[first, ModelOutput(text="一致。")]) as generate,
              patch("main.execute_model_tool", return_value={"tool": "file_read", "ok": True, "context": "expected"})):
            result = self.chat("比较文本和屏幕。")
        self.assertTrue(result["ok"], result)
        self.assertEqual([s["tool"] for s in result["tool_steps"]], ["screen_context", "file_read"])
        messages = generate.call_args.args[0]
        self.assertIn("expected", messages[-1]["content"])
        self.assertEqual(image_pixel(messages[-4]["images"][0]), (255, 0, 0))

    def test_black_frame_does_not_count_as_a_capture_or_reuse_previous_pixels(self):
        self.grab.side_effect = [capture("blue"), capture("black")]
        with patch.object(main.model_router, "call_provider", return_value=ProviderStreamResult(content="读取结果。")) as send:
            self.assertTrue(self.chat("/screen")["screen_context_ok"])
            result = self.chat("/screen 再看看")
        self.assertFalse(result["screen_context_ok"])
        self.assertEqual(result["screen_context_error"], "blank_screen_frame")
        self.assertFalse(result["screen_context_image_attached"])
        self.assertFalse(result["ok"])
        self.assertIn("全黑", result["reply"])
        send.assert_called_once()
        self.assertEqual(self.ocr.call_count, 1)

    def test_ocr_fallback_discloses_missing_visual_description(self):
        self.ocr.side_effect = None
        self.ocr.return_value = OCRExtraction("73519", "rapidocr")
        self.describe.side_effect = RuntimeError("unavailable")
        with (patch.object(main.model_router, "default_mode", "medium"),
              patch.object(main.model_router, "call_provider", return_value=ProviderStreamResult(content="仅看到文字。")) as send):
            result = self.chat("/screen 这是什么颜色")
        self.assertEqual(result["screen_context_vision_mode"], "ocr_only")
        self.assertFalse(result["screen_context_vision_succeeded"])
        self.assertFalse(result["screen_context_image_attached"])
        self.assertIn("vision_failed", result["screen_context_vision_error"])
        self.assertIn("不能推测图形", send.call_args.args[1][-1]["content"])

    def test_recognize_is_not_a_prohibition(self):
        for question, names in (
            ("识别屏幕", {"screen_context"}),
            ("帮我识别一下屏幕上的内容", {"screen_context"}),
            ("分别读取屏幕和文件", {"screen_context", "file_read"}),
            ("识别屏幕并联网搜索", {"screen_context", "web_search", "web_fetch"}),
            ("分别读取后写入工作区", {"workspace_write"}),
            ("识别测试结果", {"workspace_test"}),
            ("区别一下这两张截图", {"screenshot"}),
        ):
            for capability in names:
                with self.subTest(question=question, capability=capability):
                    self.assertFalse(main.explicitly_denies_capability(question, capability))

    def test_scope_of_opt_out(self):
        for question, allowed, denied in (
            ("不要联网识别一下当前屏幕", "screen_context", "web_search"),
            ("麻烦别看屏幕，只查网页", "web_search", "screen_context"),
            ("先别识别屏幕，只查网页", "web_search", "screen_context"),
            ("不要联网，看看我现在的屏幕", "screen_context", "web_search"),
            ("别截图，帮我看一下屏幕", "screen_context", "screenshot"),
            ("不要读取屏幕，只搜一下最新的显卡价格", "web_search", "screen_context"),
            ("别联网，帮我读取这个文件", "file_read", "web_fetch"),
            ("不要录屏，只要看一下屏幕", "screen_context", "record_screen"),
        ):
            with self.subTest(question=question):
                names = {tool["function"]["name"] for tool in main.select_native_tools(question)}
                self.assertIn(allowed, names)
                self.assertNotIn(denied, names)

    def test_disabled_and_denied_screen_even_in_forced_mode(self):
        with (patch.object(main, "vision_mode_forced", True),
              patch("main.generate_model_response_with_progress", return_value=ModelOutput(text="", tool_name="screen_context"))):
            for enabled, request in ((True, "不需要读屏，解释一下"), (False, "/screen")):
                with patch.object(self.screen, "config", replace(self.screen.config, enabled=enabled)):
                    self.assertFalse(self.chat(request)["ok"])
        self.grab.assert_not_called()

    def test_keywords_alone_do_not_start_a_workflow_or_invoke_tools(self):
        for question in ("写一个 Python 小程序", "开发一个完整网站", "继续做", "请明确联网搜索 Python", "请读取网页 https://example.org"):
            with (self.subTest(question=question), patch("main.run_project_task") as project,
                  patch("main.execute_model_tool") as execute,
                  patch("main.generate_model_response_with_progress", return_value=ModelOutput(text="请说明需求。")) as generate):
                self.assertTrue(self.chat(question)["ok"])
                generate.assert_called_once()
                execute.assert_not_called()
                project.assert_not_called()
        self.grab.assert_not_called()

    @unittest.skipUnless(os.name == "nt" and os.environ.get("GLOSSA_LIVE_SCREEN") == "1",
                         "opt-in Win32 / local Qwen4 screen test")
    def test_local_model_identifies_repainted_window_without_ocr(self):
        """Use real PrintWindow and local inference without capturing the desktop."""
        import win32con
        import win32gui
        from PIL import ImageDraw, ImageWin
        from data_paths import DEFAULT_DATA_DIR
        from llama_runtime import local_inference
        from screen_windows import window_image

        self.assertTrue(main.model_router.config_for_mode("normal").uses_qwen4_runtime)
        fixture = Image.new("RGB", (600, 340), "white")
        draw = ImageDraw.Draw(fixture)
        draw.ellipse((335, 40, 565, 270), fill="blue")

        def paint(hwnd, msg, dc, flags):
            if msg == win32con.WM_PAINT:
                target, state = win32gui.BeginPaint(hwnd)
                try:
                    ImageWin.Dib(fixture).draw(target, (0, 0, *fixture.size))
                finally:
                    win32gui.EndPaint(hwnd, state)
                return 0
            if msg in (win32con.WM_PRINT, win32con.WM_PRINTCLIENT):
                ImageWin.Dib(fixture).draw(dc, (0, 0, *fixture.size))
                return 1
            return win32gui.DefWindowProc(hwnd, msg, dc, flags)

        wc = win32gui.WNDCLASS()
        wc.lpszClassName = f"GlossaPixelTest{os.getpid()}"
        wc.lpfnWndProc = paint
        atom = win32gui.RegisterClass(wc)
        self.addCleanup(win32gui.UnregisterClass, atom, None)
        hwnd = win32gui.CreateWindowEx(win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_NOACTIVATE,
            atom, "Fixture", win32con.WS_POPUP | win32con.WS_VISIBLE, -20000, -20000,
            *fixture.size, 0, 0, 0, None)
        self.addCleanup(win32gui.DestroyWindow, hwnd)
        self.grab.side_effect = lambda: ScreenCapture(window_image(hwnd), "active_window", "Fixture", "python.exe")
        # No colors or shapes in metadata, OCR, prior evidence or the user's question.
        self.enterContext(patch("llama_runtime.resolve_data_dir", return_value=DEFAULT_DATA_DIR))
        self.enterContext(patch("main.execute_model_tool", side_effect=AssertionError("unexpected side effect")))
        self.addCleanup(local_inference.release_idle)
        for color, expected in (("red", "红"), ("lime", "绿")):
            draw.rectangle((35, 40, 265, 270), fill=color)
            win32gui.InvalidateRect(hwnd, None, True)
            win32gui.UpdateWindow(hwnd)
            win32gui.PumpWaitingMessages()
            result = self.chat("不要联网，识别屏幕上左右两个图形的形状和颜色。只报结果。", reasoning_effort="low")
            self.assertTrue(result.get("screen_context_image_attached"), result)
            self.assertFalse(result["screen_context_ocr_succeeded"])
            for word in (expected, "方", "蓝", "圆"):
                self.assertIn(word, result["reply"])
        self.assertEqual(self.grab.call_count, 2)
