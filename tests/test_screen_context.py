from __future__ import annotations

import unittest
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
        from main import need_screen_context, screen_context_message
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
        self.assertIn("我现在看不到屏幕内容", screen_context_message("看看屏幕", unavailable))


if __name__ == "__main__":
    unittest.main()
