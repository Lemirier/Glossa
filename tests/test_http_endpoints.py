from __future__ import annotations

import json
import tempfile
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import Mock, patch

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

    def test_mode_selection_never_opens_a_gpu_slot(self):
        with patch.object(main.local_inference, "use") as use:
            for mode in ("serious", "casual", "takeover", "normal", "casual"):
                result = self.client.post("/mode", headers=self.headers, json={"mode": mode})
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.json()["mode"], mode)
            self.assertEqual(self.client.get("/mode", headers=self.headers).json()["mode"], "casual")
            use.assert_not_called()

    def test_manual_release_is_authenticated_refuses_busy_and_reports_failure(self):
        with patch.object(main, "idle_memory", main.IdleMemory()), patch.object(main.local_inference, "release_idle") as unload:
            self.assertEqual(self.client.post("/runtime/release").status_code, 401)
            with main.idle_memory.foreground():
                self.assertEqual(self.client.post("/runtime/release", headers=self.headers).status_code, 409)
            unload.assert_not_called()
            ok = self.client.post("/runtime/release", headers=self.headers)
            self.assertEqual(ok.status_code, 200)
            self.assertTrue(ok.json()["ok"])
            unload.side_effect = OSError("old worker still present")
            self.assertEqual(self.client.post("/runtime/release", headers=self.headers).status_code, 503)

    def test_desktop_stream_reports_numeric_thinking_progress_before_the_answer(self):
        def provider(url, *, json, **kwargs):
            self.assertTrue(json["logprobs"])
            response = Mock(status_code=200)
            response.iter_lines.return_value = [
                b'{"message":{"thinking":"hidden trace"},"logprobs":[{},{}]}',
                b'{"message":{"content":"The result is five."},"logprobs":[{}]}',
                b'{"done":true,"eval_count":7,"prompt_eval_count":20}',
            ]
            return response

        with patch("model_router.requests.post", side_effect=provider):
            response = self.client.post("/chat/stream?token_progress=true", headers=self.headers,
                                        json={"message": "What is two plus three?", "mode": "casual", "request_id": "live-count"})
        self.assertEqual(response.status_code, 200)
        events = [json.loads(line) for line in response.text.splitlines()]
        usage = [event for event in events if event["type"] == "token_usage"]
        self.assertEqual(usage[0], {"type": "token_usage", "output_tokens": 2, "estimated": False})
        self.assertEqual(usage[-1]["output_tokens"], 7)
        self.assertLess(events.index(usage[0]), next(i for i, event in enumerate(events) if event["type"] == "text_delta"))
        self.assertTrue(events[-1]["result"]["ok"])
        self.assertNotIn("hidden trace", response.text)

    def test_takeover_stream_returns_cost_only_with_metered_api_response(self):
        receipt = {
            "model": "gpt-6.2-sol", "output": [{"type": "message", "content": [
                {"type": "output_text", "text": "The result is five."}]}],
            "usage": {"input_tokens": 1000, "output_tokens": 100,
                      "input_tokens_details": {"cached_tokens": 240, "cache_write_tokens": 160}},
        }
        for measured in (True, False):
            with self.subTest(measured=measured):
                if not measured:
                    del receipt["usage"]["input_tokens_details"]
                upstream = Mock(status_code=200)
                upstream.iter_lines.return_value = [
                    b"data: " + json.dumps({"type": "response.completed", "response": receipt}).encode(), b""]
                with patch("model_router.requests.post", return_value=upstream), patch(
                    "model_router.read_openai_api_key", return_value="test-placeholder"
                ):
                    response = self.client.post("/chat/stream?token_progress=true", headers=self.headers,
                                                json={"mode": "takeover", "message": "What is two plus three?"})
                events = [json.loads(line) for line in response.text.splitlines()]
                result = events[-1]["result"]
                self.assertTrue(result["ok"])
                self.assertEqual(result["mode"], "takeover")
                self.assertEqual([e for e in events if e["type"] == "token_usage"][-1]["output_tokens"], 100)
                if measured:
                    self.assertEqual(result["estimated_cost_usd"], "0.002624")
                else:
                    self.assertNotIn("estimated_cost_usd", result)

    def test_effort_reaches_inkling_through_both_routes_and_resets_next_request(self):
        self.enterContext(patch.object(main.model_router, "default_mode", "medium"))
        provider_response = Mock()
        provider_response.iter_lines.return_value = [
            b'data: {"choices":[{"delta":{"reasoning_content":"hidden trace"}}]}',
            b'data: {"choices":[{"delta":{"content":"The result is five."},"finish_reason":"stop"}]}',
            b'data: {"usage":{"completion_tokens":9,"prompt_tokens":22},"choices":[]}',
            b'data: [DONE]',
        ]
        with patch("model_router.local_inference.start", return_value=("http://localhost/test", "key")), patch("model_router.llama_prompt_tokens", return_value=90), patch("model_router.requests.post", return_value=provider_response) as post:
            for route, kwargs, effort in (("/chat/stream", {"reasoning_effort": "minimal"}, "minimal"),
                                         ("/chat", {}, "medium")):
                response = self.client.post(route, headers=self.headers,
                                            json={"mode": "normal", "message": "What is two plus three?", **kwargs})
                self.assertEqual(response.status_code, 200)
                result = response.json() if route == "/chat" else json.loads(response.text.splitlines()[-1])["result"]
                self.assertEqual(result["used_model"], "Inkling-2-Mini-UD-IQ3_XXS")
                self.assertEqual(post.call_args.kwargs["json"]["chat_template_kwargs"]["reasoning_effort"], effort)
                instructions = main.model_router.config_for_mode("normal").chat_instructions
                system = post.call_args.kwargs["json"]["messages"][0]["content"]
                self.assertTrue(instructions)
                self.assertEqual(system.count(instructions), 1)
                self.assertNotIn("hidden trace", response.text)
            post.reset_mock()
            rejected = self.client.post("/chat", headers=self.headers, json={
                "mode": "casual", "message": "hello", "reasoning_effort": "minimal"})
            self.assertEqual(rejected.status_code, 422)
            post.assert_not_called()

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
        takeover = self.client.post("/mode", headers=self.headers)
        wrapped = self.client.post("/mode", headers=self.headers)
        invalid = self.client.post(
            "/mode",
            headers=self.headers,
            json={"mode": "not-a-mode"},
        )

        self.assertEqual(initial.status_code, 200)
        self.assertEqual(initial.json()["mode"], "normal")
        self.assertEqual(serious.json()["mode"], "serious")
        self.assertEqual(toggled.json()["mode"], "casual")
        self.assertEqual(takeover.json()["mode"], "takeover")
        self.assertEqual(set(takeover.json()["model_variants"]), {"sol", "astra"})
        self.assertEqual(toggled.json()["reasoning_effort"], "medium")
        self.assertEqual(serious.json()["reasoning_effort"], "xhigh")
        self.assertEqual(wrapped.json()["mode"], "normal")
        self.assertEqual(wrapped.json()["reasoning_effort"], "medium")
        self.assertEqual(main.ChatRequest(message="test", mode="casual").mode, "casual")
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
