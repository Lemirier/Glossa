from __future__ import annotations

import json
import unittest
from contextlib import nullcontext
from dataclasses import replace
from unittest.mock import Mock, patch

from model_router import (
    CONTEXT_TRIM_NOTICE,
    ModelConfig,
    ModelRouter,
    ModelRouterError,
    OLLAMA_CHAT_TOOLS,
    ProviderStreamResult,
    TRUNCATION_NOTICE,
    WORKSPACE_RESPONSE_SCHEMA,
    _STRATA_REQUESTED,
    collect_ollama_stream,
    estimate_text_tokens,
    fit_llama_prompt,
    fit_messages_to_context,
    llama_chat_messages,
    llama_prompt_tokens,
    llama_usage_metrics,
    parse_native_tool_call_list,
    parse_native_tool_calls,
    post_stream_with_cancellation,
    trim_text_to_token_budget,
)
from usage_tracking import live_output_scope, usage_call, usage_scope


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
    def test_qwen4_summary_switches_and_native_usage_for_both_engines(self):
        cfg = ModelRouter().config_for_mode("serious")
        for provider in ("llamacpp", "strata"):
            cfg = replace(cfg, provider=provider)
            self.assertEqual(cfg.llama_template_kwargs("none"), {"enable_thinking": False, "reasoning_effort": "off"})
            self.assertEqual(cfg.llama_template_kwargs("medium"), {"reasoning_effort": "high"})
        self.assertEqual(llama_usage_metrics({"usage": {"prompt_tokens": 29, "completion_tokens": 11},
                                              "timings": {"predicted_ms": 378.25}}),
                         {"prompt_eval_count": 29, "eval_count": 11, "eval_duration": 378250000})
        self.assertEqual(llama_usage_metrics({"timings": {"predicted_ms": None}}), {})

    def test_llama_measures_rendered_template_with_tools_and_effort(self):
        url = "http://127.0.0.1:1234/v1/chat/completions"
        headers = {"Authorization": "Bearer test"}
        payload = {"messages": [{"role": "user", "content": "题目"}], "tools": [native_tool("file_read")],
                   "chat_template_kwargs": {"reasoning_effort": "medium"}}
        template, tokens = Mock(), Mock()
        template.json.return_value = {"prompt": "rendered"}
        tokens.json.return_value = {"tokens": [1, 2, 3]}
        with patch("model_router.post_stream_with_cancellation", side_effect=[template, tokens]) as post:
            self.assertEqual(llama_prompt_tokens(url, headers, payload, (1, 5)), 3)
        first, second = post.call_args_list
        self.assertEqual(first.args[0], "http://127.0.0.1:1234/apply-template")
        self.assertEqual(first.kwargs["payload"], payload)
        self.assertEqual(second.args[0], "http://127.0.0.1:1234/tokenize")
        self.assertEqual(second.kwargs["payload"], {"content": "rendered", "add_special": True, "parse_special": True})
        self.assertEqual(second.kwargs["headers"], headers)
        template.close.assert_called_once()
        tokens.close.assert_called_once()

    def test_llama_removes_only_the_needed_old_turn_and_reserves_output(self):
        messages = [{"role": "system", "content": "系统"}, {"role": "user", "content": "旧" * 7000},
                    {"role": "assistant", "content": "旧回答"}, {"role": "user", "content": "题面"},
                    {"role": "assistant", "content": "已收到"}, {"role": "user", "content": "给出代码"}]
        def count(rows):
            return 23500 + sum(len(m["content"]) for m in rows)
        fitted = fit_llama_prompt(messages, 32768 - 8192 - 512, count)
        self.assertEqual(fitted, [messages[0], *messages[3:]])
        self.assertEqual(len(messages), 6)

    def test_llama_keeps_tool_pairs_and_original_question_when_multiple_files_exceed_budget(self):
        files = ["头" + "甲" * 7000 + "尾", "短文件", "头" + "乙" * 9000 + "尾"]
        messages = [{"role": "system", "content": "系统"}, {"role": "user", "content": "保留完整题目"},
                    {"role": "assistant", "content": "", "tool_calls": [dict(native_call("file_read", {"path":str(i)})[0]) for i in range(3)]},
                    *[{"role": "tool", "tool_name": "file_read", "content": value} for value in files],
                    {"role": "user", "content": "直接输出代码"}]
        wire = llama_chat_messages(messages)
        def count(rows):
            return 300 + sum(len(m["content"]) for m in rows)
        fitted = fit_llama_prompt(wire, 2400, count)
        self.assertLessEqual(count(fitted), 2400)
        self.assertEqual(fitted[:3], wire[:3])
        self.assertEqual(fitted[-1], wire[-1])
        for i, item in enumerate(fitted[3:6]):
            self.assertEqual(item["tool_call_id"], wire[2]["tool_calls"][i]["id"])
            self.assertEqual(wire[i + 3]["content"], files[i])
            if i == 1:
                self.assertEqual(item["content"], files[i])
            else:
                self.assertTrue(item["content"].startswith("头") and item["content"].endswith("尾"))
                self.assertIn(CONTEXT_TRIM_NOTICE, item["content"])
        with self.assertRaises(ModelRouterError) as error:
            fit_llama_prompt(wire, 200, count)
        self.assertEqual(error.exception.code, "provider_context_overflow")

    def test_inkling_wire_pairs_parallel_tool_results_without_changing_the_shared_transcript(self):
        calls = [
            {"function": {"name": "file_read", "arguments": {"path": "甲.txt"}}},
            {"function": {"name": "directory_list", "arguments": {"path": "."}}},
            {"function": {"name": "file_read", "arguments": {"path": "乙.txt"}}},
        ]
        messages = [{"role": "assistant", "content": "", "tool_calls": calls},
                    {"role": "tool", "tool_name": "directory_list", "content": "目录"},
                    {"role": "tool", "tool_name": "file_read", "content": "甲"},
                    {"role": "tool", "tool_name": "file_read", "content": "乙"}]
        wire = llama_chat_messages(messages)
        first, second, third = wire[0]["tool_calls"]
        self.assertTrue(all(c["type"] == "function" for c in (first, second, third)))
        self.assertEqual(json.loads(first["function"]["arguments"]), {"path": "甲.txt"})
        self.assertEqual(len({c["id"] for c in (first, second, third)}), 3)
        self.assertEqual([m["tool_call_id"] for m in wire[1:]], [second["id"], first["id"], third["id"]])
        self.assertEqual([m["name"] for m in wire[1:]], ["directory_list", "file_read", "file_read"])
        self.assertEqual(llama_chat_messages(wire), wire)
        mixed = [wire[0], {"role": "tool", "tool_call_id": first["id"], "content": "甲"},
                 {"role": "tool", "tool_name": "file_read", "content": "乙"}]
        restored = llama_chat_messages(mixed)
        self.assertEqual(restored[1]["name"], "file_read")
        self.assertEqual(restored[2]["tool_call_id"], third["id"])
        self.assertIsInstance(messages[0]["tool_calls"][0]["function"]["arguments"], dict)
        self.assertNotIn("tool_call_id", messages[1])

    def test_inkling_chat_profile_binds_to_actual_provider_on_fallback(self):
        router = ModelRouter()
        instructions = router.config_for_mode("normal").chat_instructions
        self.assertIn("本地 AI 助手", instructions)
        self.assertIn("给用户的答复", instructions)
        for mode in ("serious", "casual"):
            self.assertFalse(router.config_for_mode(mode).chat_instructions)
        original = [{"role": "system", "content": "共享规则和用户记忆"}, {"role": "user", "content": "问题"}]
        for mode in ("normal", "serious"):
            seen = {}

            def record(cfg, messages, *args):
                seen[cfg.tier] = [dict(item) for item in messages]
                if len(seen) == 1:
                    raise ConnectionError("first provider unavailable")
                return ProviderStreamResult(content="答复")

            with (
                self.subTest(mode=mode),
                patch.object(router, "provider_slot", return_value=nullcontext()),
                patch.object(router, "_llama_chat", side_effect=record),
                patch.object(router, "_call_provider", side_effect=record),
            ):
                result = router.generate(original, str.strip, mode=mode, structured=False)
                self.assertEqual(result.text, "答复")
                self.assertEqual(seen["large"], original)
                self.assertEqual(seen["medium"][0]["content"], "共享规则和用户记忆\n\n" + instructions)
                self.assertEqual(original[0]["content"], "共享规则和用户记忆")

    def test_inkling_reply_rules_do_not_enter_memory_summarization(self):
        router = ModelRouter()
        with patch.object(router, "_llama_chat", return_value=ProviderStreamResult(content="摘要")) as chat:
            self.assertEqual(router.plain_chat("仅整理本段记忆"), "摘要")
        self.assertEqual(chat.call_args.args[1], [{"role": "user", "content": "仅整理本段记忆"}])

    def test_live_output_combines_attempts_and_reconciles_estimates_with_ollama(self):
        events = []
        with live_output_scope(events.append), usage_scope(private=True):
            with usage_call("qwen"):
                collect_ollama_stream(FakeResponse([
                    {"message": {"thinking": "private thinking"}, "logprobs": [{}, {}, {}]},
                    {"done": True, "message": {}, "prompt_eval_count": 100, "eval_count": 4},
                ]))
            with usage_call("qwen"):
                with patch("usage_tracking.time.monotonic", return_value=1e20):
                    collect_ollama_stream(FakeResponse([
                        {"message": {"thinking": "private retry"}},
                        {"done": True, "eval_count": 2, "prompt_eval_count": 97},
                    ]))
        self.assertEqual([(e["output_tokens"], e["estimated"]) for e in events],
                         [(3, False), (4, False), (5, True), (6, False)])
        self.assertTrue(all(set(e) == {"type", "output_tokens", "estimated"} for e in events))

    def test_unsupported_logprobs_retries_without_changing_the_generation_payload(self):
        payload = {"model": "local", "stream": True}
        rejected = Mock(status_code=400, text="logprobs unsupported")
        accepted = Mock(status_code=200)
        with live_output_scope(lambda event: None), patch("model_router.requests.post", side_effect=[rejected, accepted]) as post:
            response = post_stream_with_cancellation("http://localhost/api/chat", payload=payload, timeout=(1, 2))
        self.assertIs(response, accepted)
        self.assertEqual([call.kwargs["json"] for call in post.call_args_list],
                         [{**payload, "logprobs": True}, {"model": "local", "stream": True}])
        rejected.close.assert_called_once()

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

    def test_stream_delta_and_cumulative_calls_preserve_order_and_batch_checks(self):
        first, = native_call("file_read", {"path": "a"})
        second, = native_call("workspace_read", {"path": "b"})
        write, = native_call("workspace_write", {"path": "a", "content": "changed"})

        def stream(*batches):
            return collect_ollama_stream(FakeResponse([
                {"message": {"tool_calls": calls}, "done": n == len(batches) - 1}
                for n, calls in enumerate(batches)
            ])).tool_calls

        for batches in (([first], [second]), ([first], [first, second], [second])):
            self.assertEqual(stream(*batches), (first, second))
        with self.assertRaises(ModelRouterError):
            parse_native_tool_call_list(stream([first], [write]))
        with self.assertRaises(ModelRouterError):
            parse_native_tool_call_list(stream([{**write, "id": "1"}], [{**write, "id": "2"}]))
        self.assertEqual(stream([write], [write]), (write,))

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
                mode="casual",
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
                mode="casual",
                structured=False,
                tools=OLLAMA_CHAT_TOOLS,
                event_callback=events.append,
            )

        self.assertEqual(output.tool_name, "screen_context")
        self.assertEqual(output.tool_args, {"force_refresh": False})
        self.assertEqual(output.tool_calls, [{"name": "screen_context", "arguments": {"force_refresh": False}}])
        self.assertEqual("".join(item.get("delta", "") for item in events), "")

    def test_read_only_native_tool_calls_can_share_one_step(self):
        calls = (
            {"function": {"name": "file_read", "arguments": {"path": "a.txt"}}},
            {"function": {"name": "file_read", "arguments": {"path": "b.txt"}}},
        )
        parsed = parse_native_tool_call_list(calls)
        self.assertEqual([item.name for item in parsed], ["file_read", "file_read"])
        self.assertEqual(parsed[1].arguments["path"], "b.txt")
        with self.assertRaises(ModelRouterError) as raised:
            parse_native_tool_calls(calls)
        self.assertEqual(raised.exception.code, "provider_invalid_tool_call")

        mixed = calls + ({"function": {"name": "workspace_write", "arguments": {"path": "a.txt", "content": "x"}}},)
        with self.assertRaises(ModelRouterError):
            parse_native_tool_call_list(mixed)
        two_writes = (
            {"function": {"name": "workspace_write", "arguments": {"path": "a.txt", "content": "x"}}},
            {"function": {"name": "workspace_mkdir", "arguments": {"path": "nested"}}},
        )
        with self.assertRaises(ModelRouterError):
            parse_native_tool_call_list(two_writes)
        too_many = tuple(
            {"function": {"name": "file_read", "arguments": {"path": f"{index}.txt"}}}
            for index in range(5)
        )
        with self.assertRaises(ModelRouterError):
            parse_native_tool_call_list(too_many)

    def test_context_fit_keeps_the_tool_exchange_with_the_current_request(self):
        cfg = model_config()
        cfg = ModelConfig(
            tier=cfg.tier,
            label=cfg.label,
            provider=cfg.provider,
            model_name=cfg.model_name,
            base_url=cfg.base_url,
            timeout=cfg.timeout,
            max_tokens=256,
            context_length=1024,
            temperature=cfg.temperature,
        )
        history = "旧对话" * 800
        messages = [
            {"role": "system", "content": "系统"},
            {"role": "user", "content": history},
            {"role": "assistant", "content": "旧回答"},
            {"role": "user", "content": "CURRENT-REQUEST"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": {"name": "file_read", "arguments": {"path": "a.txt"}}}],
            },
            {"role": "tool", "tool_name": "file_read", "content": "TOOL-BODY"},
        ]
        fitted = fit_messages_to_context(messages, cfg)
        blob = "\n".join(str(item.get("content") or "") for item in fitted)
        self.assertIn("CURRENT-REQUEST", blob)
        self.assertIn("TOOL-BODY", blob)
        self.assertNotIn("旧对话", blob)
        self.assertTrue(any(item.get("tool_calls") for item in fitted))
        self.assertLess(
            next(index for index, item in enumerate(fitted) if item.get("tool_calls")),
            next(index for index, item in enumerate(fitted) if item.get("role") == "tool"),
        )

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
                mode="casual",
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

    def test_configured_modes_select_their_weights_and_context(self):
        router = ModelRouter()
        shared = "huihui_ai/Qwen3.8-abliterated:27b-q3_K"
        serious = router.config_for_mode("serious")
        self.assertEqual((serious.provider, serious.model_name, serious.context_length, serious.thinking),
                         ("llamacpp", "Qwen4-35B-A3B-UD-IQ4_XS", 16384, "xhigh"))
        self.assertGreater(serious.context_length, serious.max_tokens)
        self.assertEqual(router.config_for_mode("casual").model_name, shared)
        self.assertEqual(router.configs["vision"].model_name, shared)
        self.assertFalse(router.configs["vision"].thinking)
        self.assertEqual(
            router.config_for_mode("casual").context_length, router.configs["vision"].context_length,
        )
        self.assertTrue(router.vision_shares_chat_weights())

        self.assertEqual(router.fallback_chain("casual"), ["casual"])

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

    def test_strata_fallback_and_image_requests_keep_the_native_serious_model(self):
        router = ModelRouter()
        good = ProviderStreamResult(content="回答")
        events = []
        prompt = {"role": "user", "content": "请回答"}
        token = _STRATA_REQUESTED.set(True)
        self.addCleanup(_STRATA_REQUESTED.reset, token)
        with patch.object(router, "call_provider", side_effect=[ModelRouterError("Strata 断开"), good]) as call:
            result = router.generate([prompt], str.strip, mode="serious", structured=False, event_callback=events.append)
        attempts = [attempt.args[0] for attempt in call.call_args_list]
        self.assertEqual([a.provider for a in attempts], ["strata", "llamacpp"])
        self.assertEqual(attempts[0].model_name, attempts[1].model_name)
        self.assertEqual(result.provider, "llamacpp")
        self.assertIn("第三档默认引擎", next(e["message"] for e in events if e.get("phase") == "fallback"))
        with patch.object(router, "call_provider", return_value=good) as call:
            router.generate([{**prompt, "images": ["test-image"]}], str.strip, mode="serious", structured=False)
        self.assertEqual(call.call_count, 1)
        self.assertEqual(call.call_args.args[0].provider, "llamacpp")

    def test_same_weight_fallback_says_reasoning_changed_not_model(self):
        router = ModelRouter()
        router.configs["medium"] = replace(router.configs["large"], tier="medium", thinking="medium")
        events: list[dict] = []
        bad = ProviderStreamResult(content="", done_reason="length", truncated=True)
        good = ProviderStreamResult(content="调整推理强度后得到了答案。")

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
        self.assertIn("深度思考 → 思考", fallback[0]["message"])

    def test_shared_vision_model_keeps_chat_keep_alive(self):
        router = ModelRouter()
        router.configs["medium"] = router.configs["large"] = router.configs["casual"]  # Single-provider deployment.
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

    def test_inkling_stream_uses_selected_effort_and_assembles_tool_deltas(self):
        router = ModelRouter()
        cfg = router.config_for_mode("normal")
        self.assertEqual((cfg.model_name, cfg.thinking), ("Inkling-2-Mini-UD-IQ3_XXS", "medium"))
        frames = [
            {"choices": [{"delta": {"reasoning_content": "hidden"}}]},
            {"choices": [{"delta": {"content": "收到"}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1",
                "function": {"name": "file_read", "arguments": '{"path":'}}]}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": '"notes.txt"}'}}]},
                          "finish_reason": "tool_calls"}]},
            {"choices": [], "usage": {"completion_tokens": 19, "prompt_tokens": 11}},
        ]
        response = Mock()
        response.iter_lines.return_value = [("data: " + json.dumps(item)).encode() for item in frames] + [b"data: [DONE]"]
        for effort in router.mode_info("normal")["thinking_levels"]:
            with self.subTest(effort=effort), patch("model_router.local_inference.start", return_value=("http://localhost/test", "secret")), patch("model_router.llama_prompt_tokens", return_value=90), patch("model_router.requests.post", return_value=response) as post:
                result = router.generate([{"role":"user", "content":"read notes"}], str.strip, mode="normal",
                                         structured=False, tools=[native_tool("file_read")], reasoning_effort=effort)
                body = post.call_args.kwargs["json"]
                self.assertEqual(body["chat_template_kwargs"], {"reasoning_effort": effort})
                self.assertEqual(body["model"], cfg.model_name)
                self.assertEqual(result.text, "收到")
                self.assertEqual(result.tool_args["path"], "notes.txt")
                self.assertEqual(cfg.thinking, "medium")

    def test_ollama_effort_overrides_leave_external_server_retention_alone_in_mixed_setup(self):
        router = ModelRouter()
        response = FakeResponse([{"message": {"content": "ok"}, "done": True}])
        for effort in router.mode_info("casual")["thinking_levels"]:
            with self.subTest(effort=effort), patch("model_router.requests.post", return_value=response) as post:
                router.generate([{"role": "user", "content": "hello"}], str.strip, mode="casual",
                                structured=False, reasoning_effort=effort)
                payload = post.call_args.kwargs["json"]
                self.assertEqual((payload["model"], payload["think"]), (router.configs["casual"].model_name, effort))
                self.assertNotIn("keep_alive", payload)

    def test_serious_mode_sends_qwen4_template_levels_and_native_images(self):
        router = ModelRouter()
        response = Mock()
        response.iter_lines.return_value = [
            b'data: {"choices":[{"delta":{"content":"42"},"finish_reason":"stop"}]}',
            b'data: [DONE]',
        ]
        messages = [{"role": "user", "content": "read this", "images": ["iVBORw0KGgo="]}]
        for position, level in (("low", "low"), ("medium", "high"), ("xhigh", "xhigh")):
            with self.subTest(position=position), patch("model_router.local_inference.start", return_value=(
                    "http://localhost:1234/v1/chat/completions", "key")), patch(
                    "model_router.llama_prompt_tokens", return_value=20) as count, patch(
                    "model_router.requests.post", return_value=response) as post:
                out = router.generate(messages, str.strip, mode="serious", structured=False, reasoning_effort=position)
                payload = post.call_args.kwargs["json"]
                self.assertEqual(out.text, "42")
                self.assertEqual(payload["model"], "Qwen4-35B-A3B-UD-IQ4_XS")
                self.assertEqual(payload["chat_template_kwargs"]["reasoning_effort"], level)
                self.assertEqual(count.call_args.args[2]["messages"], payload["messages"])
                self.assertEqual(payload["messages"][0]["content"][0]["image_url"]["url"], "data:image/png;base64,iVBORw0KGgo=")

    def test_incomplete_inkling_tool_stream_cannot_publish_a_call(self):
        response = Mock()
        response.iter_lines.return_value = [
            b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"name":"file_read"}}]}}]}',
            b"data: [DONE]",
        ]
        with self.assertRaises(ModelRouterError) as failure:
            collect_ollama_stream(response, llama_cpp=True)
        self.assertEqual(failure.exception.code, "provider_stream_incomplete")
        response.close.assert_called_once()

    def test_plain_and_vision_calls_use_their_model_thinking_setting(self):
        router = ModelRouter()
        plain_response = unittest.mock.Mock()
        plain_response.raise_for_status.return_value = None
        plain_response.json.return_value = {"message": {"content": "summary"}}

        with patch("model_router.requests.post", return_value=plain_response) as post:
            self.assertEqual(router.plain_chat("summarize", tier="casual"), "summary")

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

    def test_default_medium_thinking_output_budget_is_8192(self):
        self.assertEqual(ModelRouter().configs["medium"].max_tokens, 8192)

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
