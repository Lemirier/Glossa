from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from model_router import (
    CONTEXT_TRIM_NOTICE,
    ModelConfig,
    ModelRouter,
    ModelRouterError,
    OLLAMA_CHAT_TOOLS,
    ProviderStreamResult,
    TRUNCATION_NOTICE,
    WORKSPACE_RESPONSE_SCHEMA,
    collect_ollama_stream,
    estimate_text_tokens,
    parse_native_tool_calls,
    trim_text_to_token_budget,
)


class FakeResponse:
    def __init__(self, events: list[dict]):
        self.events = events

    def raise_for_status(self):
        return None

    def iter_lines(self, decode_unicode: bool = False):
        del decode_unicode
        for event in self.events:
            yield json.dumps(event, ensure_ascii=False).encode("utf-8")


def model_config(*, thinking: bool = False) -> ModelConfig:
    return ModelConfig(
        tier="large",
        label="test",
        provider="ollama",
        model_name="test-model",
        base_url="http://127.0.0.1:11434",
        timeout=180,
        max_tokens=512,
        context_length=4096,
        temperature=0.1,
        thinking=thinking,
    )


def native_tool(name: str) -> dict:
    return next(item for item in OLLAMA_CHAT_TOOLS if item["function"]["name"] == name)


def native_call(name: str, arguments) -> tuple[dict, ...]:
    return ({"function": {"name": name, "arguments": arguments}},)


class ModelStreamingTests(unittest.TestCase):
    def test_context_trimming_preserves_head_and_final_instruction(self):
        source = "HEAD-CONTEXT\n" + ("中间" * 4000) + "\nTAIL-FINAL-INSTRUCTION"
        trimmed = trim_text_to_token_budget(source, 160)

        self.assertIn("HEAD-CONTEXT", trimmed)
        self.assertIn("TAIL-FINAL-INSTRUCTION", trimmed)
        self.assertIn(CONTEXT_TRIM_NOTICE.strip(), trimmed)
        self.assertLessEqual(estimate_text_tokens(trimmed), 160)

    def test_native_stream_keeps_thinking_private_and_collects_tool_call(self):
        seen: list[str] = []
        response = FakeResponse(
            [
                {
                    "message": {
                        "thinking": "PRIVATE-REASONING",
                        "content": "先看一下。",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "file_read",
                                    "arguments": {"path": "notes.txt", "analyze": True},
                                }
                            }
                        ],
                    },
                    "done": True,
                    "done_reason": "stop",
                }
            ]
        )

        result = collect_ollama_stream(response, seen.append)

        self.assertEqual(result.content, "先看一下。")
        self.assertEqual(seen, ["先看一下。"])
        self.assertNotIn("PRIVATE-REASONING", "".join(seen) + result.content)
        call = parse_native_tool_calls(result.tool_calls)
        self.assertEqual(call.name, "file_read")
        self.assertEqual(call.arguments["path"], "notes.txt")

    def test_native_stream_filters_inline_thinking_across_chunk_boundaries(self):
        seen: list[str] = []
        response = FakeResponse(
            [
                {"message": {"content": "<th"}, "done": False},
                {"message": {"content": "ink>PRIVATE-REASONING</thi"}, "done": False},
                {"message": {"content": "nk>公开答案。"}, "done": True, "done_reason": "stop"},
            ]
        )

        result = collect_ollama_stream(response, seen.append)

        self.assertEqual(result.content, "公开答案。")
        self.assertEqual("".join(seen), "公开答案。")
        self.assertNotIn("PRIVATE-REASONING", result.content + "".join(seen))

    def test_unclosed_inline_thinking_is_not_streamed_or_returned(self):
        seen: list[str] = []
        response = FakeResponse(
            [
                {
                    "message": {"content": "<think>PRIVATE-UNFINISHED"},
                    "done": True,
                    "done_reason": "length",
                }
            ]
        )

        result = collect_ollama_stream(response, seen.append)

        self.assertEqual(result.content, "")
        self.assertEqual(seen, [])
        self.assertTrue(result.truncated)

    def test_native_generation_omits_format_and_streams_unescaped_content(self):
        router = ModelRouter()
        events: list[dict] = []
        response = FakeResponse(
            [
                {"message": {"content": '第一行，包含 "JSON"。\n'}, "done": False},
                {"message": {"content": "第二行。"}, "done": True, "done_reason": "stop"},
            ]
        )
        tools = [item for item in OLLAMA_CHAT_TOOLS if item["function"]["name"] == "file_read"]

        with patch("model_router.requests.post", return_value=response) as post:
            output = router.generate(
                [{"role": "user", "content": "自然回答"}],
                str.strip,
                structured=False,
                tools=tools,
                event_callback=events.append,
            )

        payload = post.call_args.kwargs["json"]
        self.assertNotIn("format", payload)
        self.assertEqual(payload["tools"], tools)
        self.assertEqual(output.text, '第一行，包含 "JSON"。\n第二行。')
        self.assertEqual(
            "".join(item.get("delta", "") for item in events),
            '第一行，包含 "JSON"。\n第二行。',
        )

    def test_native_tool_call_becomes_model_output_without_text_leak(self):
        router = ModelRouter()
        events: list[dict] = []
        response = FakeResponse(
            [
                {
                    "message": {
                        "content": "",
                        "thinking": "DO-NOT-LEAK",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "screen_context",
                                    "arguments": {"force_refresh": False},
                                }
                            }
                        ],
                    },
                    "done": True,
                    "done_reason": "stop",
                }
            ]
        )

        with patch("model_router.requests.post", return_value=response):
            output = router.generate(
                [{"role": "user", "content": "看屏幕"}],
                str.strip,
                structured=False,
                tools=OLLAMA_CHAT_TOOLS,
                event_callback=events.append,
            )

        self.assertEqual(output.tool_name, "screen_context")
        self.assertEqual(output.tool_args, {"force_refresh": False})
        self.assertEqual("".join(item.get("delta", "") for item in events), "")

    def test_multiple_native_tool_calls_are_rejected(self):
        calls = (
            {"function": {"name": "file_read", "arguments": {"path": "a.txt"}}},
            {"function": {"name": "file_read", "arguments": {"path": "b.txt"}}},
        )
        with self.assertRaises(ModelRouterError) as raised:
            parse_native_tool_calls(calls)
        self.assertEqual(raised.exception.code, "provider_invalid_tool_call")

    def test_native_generation_rejects_unoffered_tool_and_falls_back(self):
        router = ModelRouter()
        bad = ProviderStreamResult(
            content="",
            tool_calls=native_call(
                "workspace_delete",
                {"area": "root", "path": "victim.txt"},
            ),
        )
        good = ProviderStreamResult(content="备用模型正常回答。")

        with patch.object(router, "call_provider", side_effect=[bad, good]) as call:
            output = router.generate(
                [{"role": "user", "content": "读取 notes.txt"}],
                str.strip,
                mode="serious",
                structured=False,
                tools=[native_tool("file_read")],
            )

        self.assertEqual(call.call_count, 2)
        self.assertEqual(output.model_tier, "medium")
        self.assertEqual(output.fallback_from, router.configs["large"].model_name)
        self.assertEqual(output.attempts[0]["error"], "provider_invalid_tool_call")

    def test_native_generation_rejects_invalid_arguments_and_falls_back(self):
        router = ModelRouter()
        bad = ProviderStreamResult(
            content="",
            tool_calls=native_call("file_read", {"analyze": True}),
        )
        good = ProviderStreamResult(content="备用模型正常回答。")

        with patch.object(router, "call_provider", side_effect=[bad, good]):
            output = router.generate(
                [{"role": "user", "content": "读取 notes.txt"}],
                str.strip,
                mode="serious",
                structured=False,
                tools=[native_tool("file_read")],
            )

        self.assertEqual(output.model_tier, "medium")
        self.assertEqual(output.attempts[0]["error"], "provider_invalid_tool_call")

    def test_native_generation_with_no_tools_rejects_any_tool_call(self):
        router = ModelRouter()
        bad = ProviderStreamResult(
            content="",
            tool_calls=native_call("file_read", {"path": "notes.txt"}),
        )

        with patch.object(router, "call_provider", side_effect=[bad, bad]):
            with self.assertRaises(ModelRouterError) as raised:
                router.generate(
                    [{"role": "user", "content": "普通闲聊"}],
                    str.strip,
                    structured=False,
                    tools=None,
                )

        self.assertEqual(raised.exception.code, "provider_invalid_tool_call")

    def test_native_tool_arguments_follow_offered_json_schema(self):
        invalid_cases = (
            ("file_read", {}, [native_tool("file_read")]),
            ("file_read", {"path": 123}, [native_tool("file_read")]),
            (
                "file_read",
                {"path": "notes.txt", "analyze": "yes"},
                [native_tool("file_read")],
            ),
            (
                "file_read",
                {"path": "notes.txt", "unexpected": True},
                [native_tool("file_read")],
            ),
            ("record_screen", {"seconds": 0}, [native_tool("record_screen")]),
            ("record_screen", {"seconds": 11}, [native_tool("record_screen")]),
            ("record_screen", {"seconds": 1.5}, [native_tool("record_screen")]),
            (
                "workspace_read",
                {"path": "demo.py", "area": "outside"},
                [native_tool("workspace_read")],
            ),
            (
                "workspace_write",
                {"files": [{"path": "demo.py"}]},
                [native_tool("workspace_write")],
            ),
            (
                "workspace_write",
                {"files": [{"path": "demo.py", "content": "ok", "extra": 1}]},
                [native_tool("workspace_write")],
            ),
        )
        for name, arguments, allowed in invalid_cases:
            with self.subTest(name=name, arguments=arguments):
                with self.assertRaises(ModelRouterError) as raised:
                    parse_native_tool_calls(native_call(name, arguments), allowed)
                self.assertEqual(raised.exception.code, "provider_invalid_tool_call")

        file_call = parse_native_tool_calls(
            native_call(
                "file_read",
                json.dumps({"path": "notes.txt", "analyze": True}),
            ),
            [native_tool("file_read")],
        )
        self.assertEqual(file_call.arguments, {"path": "notes.txt", "analyze": True})

        write_call = parse_native_tool_calls(
            native_call(
                "workspace_write",
                {"files": [{"path": "demo.py", "content": "print('ok')"}]},
            ),
            [native_tool("workspace_write")],
        )
        self.assertEqual(write_call.name, "workspace_write")

        number_tool = {
            "type": "function",
            "function": {
                "name": "file_read",
                "parameters": {
                    "type": "object",
                    "properties": {"score": {"type": "number", "minimum": 0, "maximum": 1}},
                    "required": ["score"],
                    "additionalProperties": False,
                },
            },
        }
        self.assertEqual(
            parse_native_tool_calls(native_call("file_read", {"score": 0.5}), [number_tool]).arguments,
            {"score": 0.5},
        )
        with self.assertRaises(ModelRouterError):
            parse_native_tool_calls(native_call("file_read", {"score": True}), [number_tool])

    def test_workspace_profile_uses_small_schema_and_hides_code_from_delta(self):
        router = ModelRouter()
        events: list[dict] = []
        raw = json.dumps(
            {
                "workspace": {
                    "kind": "code",
                    "title": "demo.py",
                    "language": "python",
                    "content": "print('secret workspace code')",
                    "relative_path": "demo.py",
                }
            },
            ensure_ascii=False,
        )
        response = FakeResponse(
            [{"message": {"content": raw}, "done": True, "done_reason": "stop"}]
        )

        with patch("model_router.requests.post", return_value=response) as post:
            output = router.generate(
                [{"role": "user", "content": "写 demo.py"}],
                str.strip,
                response_schema=WORKSPACE_RESPONSE_SCHEMA,
                event_callback=events.append,
            )

        self.assertEqual(post.call_args.kwargs["json"]["format"], WORKSPACE_RESPONSE_SCHEMA)
        self.assertEqual(output.workspace["content"], "print('secret workspace code')")
        self.assertEqual("".join(item.get("delta", "") for item in events), "")

    def test_collects_content_across_stream_events(self):
        response = FakeResponse(
            [
                {"message": {"content": '{"text":"'} , "done": False},
                {"message": {"content": "完整回答"}, "done": False},
                {"message": {"content": '"}'}, "done": True, "done_reason": "stop"},
            ]
        )

        result = collect_ollama_stream(response)
        self.assertEqual(result.content, '{"text":"完整回答"}')
        self.assertFalse(result.truncated)
        self.assertEqual(result.done_reason, "stop")

    def test_rejects_stream_that_ends_without_done_event(self):
        response = FakeResponse([{"message": {"content": "partial"}, "done": False}])

        with self.assertRaisesRegex(ModelRouterError, "before completion"):
            collect_ollama_stream(response)

    def test_preserves_token_limit_truncation(self):
        response = FakeResponse(
            [{"message": {"content": "partial"}, "done": True, "done_reason": "length"}]
        )

        result = collect_ollama_stream(response)

        self.assertEqual(result.content, "partial")
        self.assertTrue(result.truncated)
        self.assertEqual(result.done_reason, "length")

    def test_provider_requests_streaming_with_inactivity_timeout(self):
        router = ModelRouter()
        response = FakeResponse(
            [{"message": {"content": "done"}, "done": True, "done_reason": "stop"}]
        )

        with patch("model_router.requests.post", return_value=response) as post:
            result = router.call_provider(
                model_config(),
                [{"role": "user", "content": "test"}],
                "30m",
            )

        self.assertEqual(result.content, "done")
        self.assertFalse(result.truncated)
        self.assertTrue(post.call_args.kwargs["stream"])
        self.assertTrue(post.call_args.kwargs["json"]["stream"])
        self.assertFalse(post.call_args.kwargs["json"]["think"])
        self.assertEqual(post.call_args.kwargs["timeout"], (10, 180))

    def test_provider_uses_per_model_thinking_setting(self):
        router = ModelRouter()
        response = FakeResponse(
            [{"message": {"content": "done"}, "done": True, "done_reason": "stop"}]
        )

        with patch("model_router.requests.post", return_value=response) as post:
            router.call_provider(
                model_config(thinking=True),
                [{"role": "user", "content": "test"}],
                "30m",
            )

        self.assertTrue(post.call_args.kwargs["json"]["think"])

    def test_default_config_shares_one_low_refusal_model_and_thinks_only_when_serious(self):
        router = ModelRouter()
        shared = "huihui_ai/Qwen3.8-abliterated:27b-q3_K"

        self.assertEqual(router.configs["medium"].model_name, shared)
        self.assertEqual(router.configs["large"].model_name, shared)
        self.assertEqual(router.configs["vision"].model_name, shared)
        self.assertFalse(router.configs["medium"].thinking)
        self.assertIn(router.configs["large"].thinking, ("low", "medium"))
        self.assertFalse(router.configs["vision"].thinking)
        # One num_ctx for every tier, otherwise Ollama reloads the shared weights
        # whenever Glossa switches mode or reads the screen.
        self.assertEqual(
            {cfg.context_length for cfg in router.configs.values()},
            {router.configs["medium"].context_length},
        )
        self.assertTrue(router.vision_shares_chat_weights())

        summary = router.mode_summary()
        self.assertFalse(summary["normal"]["thinking"])
        self.assertTrue(summary["serious"]["thinking"])
        self.assertEqual(summary["normal"]["thinking_label"], "不思考")

    def test_thinking_level_string_is_sent_to_ollama_unchanged(self):
        router = ModelRouter()
        response = FakeResponse(
            [{"message": {"content": "done"}, "done": True, "done_reason": "stop"}]
        )
        cfg = ModelConfig(
            tier="large",
            label="test",
            provider="ollama",
            model_name="test-model",
            base_url="http://127.0.0.1:11434",
            timeout=180,
            max_tokens=512,
            context_length=4096,
            temperature=1.0,
            thinking="low",
            presence_penalty=1.5,
        )

        with patch("model_router.requests.post", return_value=response) as post:
            router.call_provider(cfg, [{"role": "user", "content": "test"}], "30m")

        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["think"], "low")
        self.assertEqual(payload["options"]["presence_penalty"], 1.5)
        self.assertEqual(payload["options"]["num_ctx"], 4096)

    def test_presence_penalty_is_omitted_when_not_configured(self):
        router = ModelRouter()
        response = FakeResponse(
            [{"message": {"content": "done"}, "done": True, "done_reason": "stop"}]
        )
        with patch("model_router.requests.post", return_value=response) as post:
            router.call_provider(model_config(), [{"role": "user", "content": "test"}], "30m")
        self.assertNotIn("presence_penalty", post.call_args.kwargs["json"]["options"])

    def test_thinking_setting_accepts_levels_and_rejects_typos(self):
        from model_router import parse_thinking_setting

        self.assertIs(parse_thinking_setting(False, "medium"), False)
        self.assertIs(parse_thinking_setting(True, "large"), True)
        self.assertEqual(parse_thinking_setting(" Medium ", "large"), "medium")
        self.assertEqual(parse_thinking_setting("xhigh", "large"), "xhigh")
        for bad in ("banana", "", 1, None):
            with self.assertRaises(ValueError):
                parse_thinking_setting(bad, "large")

    def test_same_weight_fallback_says_reasoning_changed_not_model(self):
        router = ModelRouter()
        events: list[dict] = []
        bad = ProviderStreamResult(content="", done_reason="length", truncated=True)
        good = ProviderStreamResult(content="不思考也能答。")

        with patch.object(router, "call_provider", side_effect=[bad, bad, good]):
            router.generate(
                [{"role": "user", "content": "请回答"}],
                str.strip,
                mode="serious",
                structured=False,
                output_validator=lambda candidate: bool(candidate.text.strip()),
                event_callback=events.append,
            )

        fallback = [item for item in events if item.get("phase") == "fallback"]
        self.assertEqual(len(fallback), 1)
        self.assertNotIn("切换模型", fallback[0]["message"])
        self.assertIn("不思考", fallback[0]["message"])

    def test_shared_vision_model_keeps_chat_keep_alive(self):
        router = ModelRouter()
        vision_response = FakeResponse(
            [{"message": {"content": "description"}, "done": True, "done_reason": "stop"}]
        )
        with (
            patch.dict("os.environ", {"GLOSSA_KEEP_ALIVE": "45m"}),
            patch(
                "model_router.post_stream_with_cancellation",
                return_value=vision_response,
            ) as post_stream,
        ):
            router.describe_image("aW1hZ2U=", "describe")

        payload = post_stream.call_args.kwargs["payload"]
        self.assertEqual(payload["keep_alive"], "45m")
        self.assertEqual(payload["options"]["num_ctx"], router.configs["medium"].context_length)

    def test_plain_and_vision_calls_use_their_model_thinking_setting(self):
        router = ModelRouter()
        plain_response = unittest.mock.Mock()
        plain_response.raise_for_status.return_value = None
        plain_response.json.return_value = {"message": {"content": "summary"}}

        with patch("model_router.requests.post", return_value=plain_response) as post:
            self.assertEqual(router.plain_chat("summarize", tier="large"), "summary")

        self.assertTrue(post.call_args.kwargs["json"]["think"])

        vision_response = FakeResponse(
            [
                {
                    "message": {"content": "description"},
                    "done": True,
                    "done_reason": "stop",
                }
            ]
        )
        with patch(
            "model_router.post_stream_with_cancellation",
            return_value=vision_response,
        ) as post_stream:
            self.assertEqual(router.describe_image("aW1hZ2U=", "describe"), "description")

        self.assertFalse(post_stream.call_args.kwargs["payload"]["think"])

    def test_generate_returns_recoverable_partial_json_without_quality_retry(self):
        router = ModelRouter()
        partial = (
            '{"text":"先保留这段说明","emotion":"idle","workspace":'
            '{"kind":"code","title":"demo.py","language":"python",'
            '"content":"print(\\"hello\\")\\npri'
        )

        with patch.object(
            router,
            "call_provider",
            return_value=ProviderStreamResult(partial, "length", True),
        ) as call:
            output = router.generate(
                [{"role": "user", "content": "写代码"}],
                str.strip,
                output_validator=lambda _output: False,
            )

        self.assertEqual(call.call_count, 1)
        self.assertTrue(output.truncated)
        self.assertEqual(output.truncation_reason, "token_limit")
        self.assertIn("先保留这段说明", output.text)
        self.assertIn(TRUNCATION_NOTICE, output.text)
        self.assertEqual(output.workspace["content"], 'print("hello")\npri')
        self.assertTrue(output.workspace["truncated"])
        self.assertEqual(output.attempts[-1]["status"], "truncated")

    def test_empty_truncated_native_answer_retries_then_falls_back(self):
        router = ModelRouter()
        hidden_only = ProviderStreamResult(
            content="<think>PRIVATE-ONLY",
            done_reason="length",
            truncated=True,
        )
        fallback = ProviderStreamResult(content="备用模型给出了可见答案。")
        events: list[dict] = []

        with patch.object(
            router,
            "call_provider",
            side_effect=[hidden_only, hidden_only, fallback],
        ) as call:
            output = router.generate(
                [{"role": "user", "content": "请给出答案"}],
                lambda value: value.replace("<think>PRIVATE-ONLY", "").strip(),
                mode="serious",
                structured=False,
                tools=None,
                output_validator=lambda candidate: bool(candidate.text.strip()),
                event_callback=events.append,
            )

        self.assertEqual(call.call_count, 3)
        self.assertEqual(output.model_tier, "medium")
        self.assertEqual(output.text, "备用模型给出了可见答案。")
        self.assertNotIn(TRUNCATION_NOTICE, output.text)
        self.assertEqual(
            [item.get("reason") for item in events if item.get("type") == "reset"],
            ["quality_retry", "fallback"],
        )

    def test_normal_mode_can_fallback_up_to_large(self):
        router = ModelRouter()
        self.assertEqual(router.fallback_chain("medium"), ["medium", "large"])

    def test_medium_output_budget_is_4096(self):
        self.assertEqual(ModelRouter().configs["medium"].max_tokens, 4096)

    def test_truncated_text_cannot_impersonate_workspace_fields(self):
        router = ModelRouter()
        partial = (
            '{"text":"示例里写着 \\"workspace\\": {\\"content\\": '
            '\\"do not save\\"}，但这仍然只是正文'
        )

        with patch.object(
            router,
            "call_provider",
            return_value=ProviderStreamResult(partial, "length", True),
        ):
            output = router.generate(
                [{"role": "user", "content": "解释 JSON"}],
                str.strip,
            )

        self.assertTrue(output.truncated)
        self.assertEqual(output.workspace["kind"], "none")
        self.assertIn('"workspace"', output.text)


if __name__ == "__main__":
    unittest.main()
