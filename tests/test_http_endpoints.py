from __future__ import annotations

import tempfile
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import main
from api_auth import api_headers
from memory_store import MemoryStore
from model_router import ModelOutput, ModelRouterError, empty_workspace


class HttpEndpointTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.original_store = main.memory_store
        self.original_history = main.history
        self.original_mode = main.current_mode
        self.original_vision_mode = main.vision_mode_forced
        main.memory_store = MemoryStore(Path(self.temporary.name))
        main.history = deque()
        main.current_mode = "normal"
        main.vision_mode_forced = False
        main._summarize_in_flight.clear()
        self.client = TestClient(main.app)
        self.headers = api_headers(main.API_TOKEN)

    def tearDown(self):
        self.client.close()
        main._summarize_in_flight.clear()
        main.memory_store = self.original_store
        main.history = self.original_history
        main.current_mode = self.original_mode
        main.vision_mode_forced = self.original_vision_mode
        self.temporary.cleanup()

    def test_chat_runs_through_real_http_route_and_persists_the_turn(self):
        output = ModelOutput(
            text="端点回答成功。",
            emotion="happy",
            action="speak",
            mode="normal",
            model_tier="medium",
            model_name="mock-medium",
            provider="ollama",
            workspace=empty_workspace(),
        )
        with (
            patch("main.handle_desktop_tool", return_value=None),
            patch("main.generate_model_response", return_value=output) as generate,
            patch("main.persist_generated_workspace", return_value=None),
        ):
            response = self.client.post(
                "/chat",
                headers=self.headers,
                json={"message": "请给出端点测试答案"},
            )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["reply"], "端点回答成功。")
        self.assertEqual(body["source"], "model_router")
        self.assertEqual(body["history_turns"], 1)
        self.assertEqual(body["used_model"], "mock-medium")
        self.assertIsNone(body["error"])
        self.assertEqual(
            main.memory_store.load_history(),
            [
                {"role": "user", "content": "请给出端点测试答案"},
                {"role": "assistant", "content": "端点回答成功。"},
            ],
        )
        self.assertEqual(generate.call_count, 1)
        self.assertEqual(generate.call_args.args[1], "normal")

    def test_chat_surfaces_stable_router_error_through_http(self):
        error = ModelRouterError(
            "timed out",
            attempts=[
                {
                    "tier": "medium",
                    "model": "mock-medium",
                    "status": "failed",
                    "error": "provider_timeout",
                }
            ],
            code="provider_timeout",
        )
        with (
            patch("main.handle_desktop_tool", return_value=None),
            patch("main.generate_model_response", side_effect=error),
            patch("main.persist_generated_workspace", return_value=None),
        ):
            response = self.client.post(
                "/chat",
                headers=self.headers,
                json={"message": "这次会超时吗？"},
            )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertFalse(body["ok"])
        self.assertEqual(body["error"], "provider_timeout")
        self.assertIn("太久没有继续输出", body["reply"])
        self.assertNotIn("模型名", body["reply"])
        self.assertEqual(body["history_turns"], 1)

    def test_mode_get_explicit_set_and_toggle_use_real_http_routes(self):
        initial = self.client.get("/mode", headers=self.headers)
        serious = self.client.post(
            "/mode",
            headers=self.headers,
            json={"mode": "serious"},
        )
        toggled = self.client.post("/mode", headers=self.headers)
        invalid = self.client.post(
            "/mode",
            headers=self.headers,
            json={"mode": "not-a-mode"},
        )

        self.assertEqual(initial.status_code, 200)
        self.assertEqual(initial.json()["mode"], "normal")
        self.assertEqual(serious.json()["mode"], "serious")
        self.assertEqual(toggled.json()["mode"], "normal")
        self.assertEqual(invalid.json()["mode"], "normal")
        self.assertEqual(main.current_mode, "normal")

    def test_reset_archives_active_history_then_clears_memory_and_disk_history(self):
        main.remember_turn("还要记住的用户消息", "还要记住的助手消息")

        response = self.client.post("/reset", headers=self.headers)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")
        self.assertEqual(list(main.history), [])
        self.assertEqual(main.memory_store.load_history(), [])
        self.assertEqual(
            main.memory_store.load_pending(),
            [
                {"role": "user", "content": "还要记住的用户消息"},
                {"role": "assistant", "content": "还要记住的助手消息"},
            ],
        )


if __name__ == "__main__":
    unittest.main()
