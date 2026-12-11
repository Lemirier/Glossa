from __future__ import annotations

import os
import sys
import unittest
from contextlib import ExitStack
from unittest.mock import patch

from PIL import Image

from model_router import ModelOutput
from screen_context import (
    OCRExtraction,
    ScreenCapture,
    ScreenContextConfig,
    ScreenContextProvider,
    redact_sensitive_text,
)


class FakeScreenContextProvider(ScreenContextProvider):
    def __init__(self, *, ocr_text: str = "错误 500\n服务不可用"):
        super().__init__(
            config=ScreenContextConfig(
                cache_seconds=10,
                max_ocr_chars=4000,
                max_summary_chars=1200,
            )
        )
        self.capture_calls = 0
        self.ocr_text = ocr_text

    def capture_active_window(self) -> ScreenCapture:
        self.capture_calls += 1
        return ScreenCapture(
            image=Image.new("RGB", (320, 180), "white"),
            capture_mode="active_window",
            window_title="测试窗口",
            application="test.exe",
        )

    def extract_text_from_image(self, image) -> OCRExtraction:
        return OCRExtraction(text=self.ocr_text, engine="fake_ocr")


class ScreenContextTests(unittest.TestCase):
    def test_result_is_cached_and_force_refresh_bypasses_cache(self):
        provider = FakeScreenContextProvider()

        first = provider.get_screen_context()
        second = provider.get_screen_context()
        third = provider.get_screen_context(force_refresh=True)

        self.assertTrue(first.ok)
        self.assertFalse(first.cached)
        self.assertTrue(second.cached)
        self.assertFalse(third.cached)
        self.assertEqual(provider.capture_calls, 2)

    def test_sensitive_values_are_redacted(self):
        safe, found = redact_sensitive_text(
            "账号：DemoUser\n密码：hunter2\n身份证 99000020000101999X\n卡号 6222 0200 0000 0000"
        )

        self.assertTrue(found)
        self.assertNotIn("hunter2", safe)
        self.assertNotIn("99000020000101999X", safe)
        self.assertNotIn("6222 0200 0000 0000", safe)

    def test_ocr_failure_does_not_raise(self):
        provider = FakeScreenContextProvider()
        with patch.object(provider, "extract_text_from_image", side_effect=RuntimeError("broken")):
            result = provider.get_screen_context(force_refresh=True)

        self.assertFalse(result.ok)
        self.assertTrue(result.capture_succeeded)
        self.assertTrue(result.error.startswith("ocr_failed:"))
        self.assertIn("不能据此判断屏幕细节", result.summary)

    def test_unexpected_provider_failure_does_not_escape(self):
        provider = FakeScreenContextProvider()
        with patch.object(provider, "_read_screen_context", side_effect=RuntimeError("broken")):
            result = provider.get_screen_context(force_refresh=True)

        self.assertFalse(result.ok)
        self.assertEqual(result.error, "internal_error:RuntimeError")

    def test_semantic_decision_controls_screen_access(self):
        from main import need_screen_context, _execute_named_tool, screen_context_provider
        from screen_context import ScreenContextResult

        screen_decision = ModelOutput(text="", tool_name="screen_context")
        ordinary_decision = ModelOutput(text="Fourier 变换是……", tool_name="none")

        self.assertTrue(need_screen_context(screen_decision))
        self.assertFalse(need_screen_context(ordinary_decision))

        unavailable = ScreenContextResult(
            ok=False,
            captured_at="2026-07-10T00:00:00+08:00",
            error="ocr_unavailable",
        )
        with patch.object(screen_context_provider, "get_screen_context", return_value=unavailable):
            self.assertIn("我现在看不到屏幕内容", _execute_named_tool("screen_context", {})["context"])


@unittest.skipUnless(sys.platform == "win32", "Win32 window selection")
class WindowCaptureTests(unittest.TestCase):
    def setUp(self):
        self.provider = ScreenContextProvider(config=ScreenContextConfig())
        self.mocks = ExitStack()
        self.addCleanup(self.mocks.close)
        self.foreground = self.mocks.enter_context(patch.object(self.provider, "_active_window_metadata",
            return_value=("新对话 12-06 21:38:42", "pythonw.exe", 10)))
        self.mocks.enter_context(patch("win32process.GetWindowThreadProcessId", return_value=(1, 100)))
        self.own = self.mocks.enter_context(patch("screen_windows.is_glossa_process", return_value=True))
        self.target = self.mocks.enter_context(patch("screen_windows.external_window", return_value=20))
        self.metadata = self.mocks.enter_context(patch.object(self.provider, "_window_metadata",
            return_value=("正在看的网页", "msedge.exe")))
        self.image = self.mocks.enter_context(patch("screen_windows.window_image",
            return_value=Image.new("RGB", (30, 20), "blue")))
        self.desktop = self.mocks.enter_context(patch.object(self.provider, "capture_screen"))

    def test_conversation_title_uses_external_pixels_and_metadata(self):
        result = self.provider._capture_for_mode()
        self.image.assert_called_once_with(20)
        self.metadata.assert_called_once_with(20)
        self.assertIs(result.image, self.image.return_value)
        self.assertEqual((result.capture_mode, result.window_title, result.application),
                         ("external_window", "正在看的网页", "msedge.exe"))
        self.desktop.assert_not_called()

    def test_ordinary_python_window_with_glossa_in_title_is_captured(self):
        self.foreground.return_value = ("Glossa 项目编辑器", "pythonw.exe", 10)
        self.own.return_value = False
        result = self.provider._capture_for_mode()
        self.image.assert_called_once_with(10)
        self.target.assert_not_called()
        self.assertEqual(result.window_title, "Glossa 项目编辑器")

    def test_missing_or_unreadable_external_window_never_recaptures_chat(self):
        for target, failure, reason in [(0, None, "no_external_window"),
                                        (20, OSError(), "external_window_unreadable"),
                                        (20, PermissionError(), "capture_failed:PermissionError")]:
            with self.subTest(reason=reason):
                self.target.return_value = target
                self.image.side_effect = failure
                result = self.provider.get_screen_context(force_refresh=True)
                self.assertFalse(result.capture_succeeded)
                self.assertEqual(result.error, reason)
                self.desktop.assert_not_called()


@unittest.skipUnless(sys.platform == "win32", "Win32 desktop process registration")
class DesktopProcessTests(unittest.TestCase):
    def test_process_marker_lives_only_while_desktop_owns_it(self):
        from screen_windows import is_glossa_process, register_desktop_process

        marker = register_desktop_process()
        try:
            self.assertTrue(is_glossa_process(os.getpid()))
        finally:
            marker.Close()
        self.assertFalse(is_glossa_process(os.getpid()))

    def test_capture_reads_target_pixels_when_another_window_covers_it(self):
        import win32con
        import win32gui
        from screen_windows import window_image

        # Two overlapping, non-activating test windows outside the visible desktop.
        with ExitStack() as cleanup:
            def rectangle(style):
                hwnd = win32gui.CreateWindowEx(
                    win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_NOACTIVATE, "STATIC", "Fixture",
                    win32con.WS_POPUP | win32con.WS_VISIBLE | style,
                    -20000, -20000, 80, 60, 0, 0, 0, None)
                cleanup.callback(win32gui.DestroyWindow, hwnd)
                win32gui.UpdateWindow(hwnd)
                return hwnd

            target = rectangle(win32con.SS_WHITERECT)
            overlay = rectangle(win32con.SS_GRAYRECT)
            win32gui.SetWindowPos(overlay, win32con.HWND_TOP, -20000, -20000, 80, 60,
                                  win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW)
            self.assertNotEqual(window_image(overlay).getpixel((40, 30)), (255, 255, 255))
            self.assertEqual(window_image(target).getpixel((40, 30)), (255, 255, 255))


if __name__ == "__main__":
    unittest.main()
