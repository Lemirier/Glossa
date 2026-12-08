import base64
import io
import json
import unittest
from decimal import Decimal
from unittest.mock import patch

from cancellation import RequestCancelled, cancel_request, cancellation_scope
from PIL import Image

from model_router import (ModelRouter, ModelRouterError, OLLAMA_CHAT_TOOLS, _ROLLING_TURN,
                          collect_ollama_stream, use_model_variant)
from rolling_context import Checkpoint, RollingTurn
from openai_responses import ResponsesError, response_cost_usd
from usage_tracking import current_live_output, live_output_scope, usage_call


class ResponsesStream:
    def __init__(self, *events, status=200):
        self.events = events
        self.status_code = status
        self.closed = False

    def iter_lines(self, decode_unicode=False):
        for event in self.events:
            yield b"data: " + json.dumps(event, ensure_ascii=False).encode()
            yield b""

    def close(self):
        self.closed = True


def completed(items):
    return {"type": "response.completed", "response": {
        "output": items, "usage": {"input_tokens": 37, "output_tokens": 9}}}


def reply(text):
    return {"type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": text, "annotations": []}]}


class TakeoverProviderTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict("os.environ", {"OPENAI_API_KEY": "test-placeholder",
                                             "GLOSSA_SOL_MODEL": "sol-test", "GLOSSA_ASTRA_MODEL": "astra-test"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.router = ModelRouter()
        self.messages = [{"role": "system", "content": "identity"}, {"role": "user", "content": "continue"}]

    def generate(self, **kwargs):
        return self.router.generate(self.messages, str.strip, mode="takeover", structured=False, **kwargs)

    def test_all_six_positions_use_selected_wire_model_and_effort(self):
        for variant in ("sol", "astra"):
            for effort in ("medium", "high", "xhigh"):
                with self.subTest(variant=variant, effort=effort):
                    response = ResponsesStream({"type": "response.output_text.delta", "delta": "答"},
                                               completed([reply("答案")]))
                    with use_model_variant(variant), patch("requests.post", return_value=response) as post:
                        output = self.generate(reasoning_effort=effort)
                    self.assertEqual(output.text, "答案")
                    self.assertEqual(output.model_name, f"{variant}-test")
                    payload = post.call_args.kwargs["json"]
                    self.assertEqual((payload["model"], payload["reasoning"]["effort"]), (output.model_name, effort))
                    self.assertFalse(payload["store"])
                    self.assertEqual(payload["input"], self.messages)
                    self.assertTrue(response.closed)

    def test_encrypted_continuation_and_real_call_id_stay_in_one_turn(self):
        tool = next(t for t in OLLAMA_CHAT_TOOLS if t["function"]["name"] == "workspace_list")
        reason = {"type": "reasoning", "id": "rs_9", "summary": [], "encrypted_content": "opaque"}
        call = {"type": "function_call", "id": "fc_10", "call_id": "call_77",
                "name": "workspace_list", "arguments": "{}"}
        with patch("requests.post", return_value=ResponsesStream(completed([reason, call]))) as post:
            decision = self.generate(tools=[tool])
            self.assertNotIn("parallel_tool_calls", post.call_args.kwargs["json"])
            self.assertEqual(post.call_args.kwargs["json"]["include"], ["reasoning.encrypted_content"])
            self.assertFalse(post.call_args.kwargs["json"]["tools"][0]["strict"])
        self.assertNotIn("opaque", repr(decision.to_response()))
        self.assertEqual(decision.tool_name, "workspace_list")
        self.messages += [
            {"role": "assistant", "content": "", "response_items": decision.response_items,
             "tool_calls": [{"function": {"name": "workspace_list", "arguments": {}}}]},
            {"role": "tool", "tool_name": "workspace_list", "content": "result"}]
        with patch("requests.post", return_value=ResponsesStream(completed([reply("done")]))) as post:
            self.assertEqual(self.generate().text, "done")
        self.assertEqual(post.call_args.kwargs["json"]["input"][-3:],
                         [reason, call, {"type": "function_call_output", "call_id": "call_77", "output": "result"}])

    def test_engineering_tool_request_uses_serial_calls(self):
        tools = [tool for tool in OLLAMA_CHAT_TOOLS if tool["function"]["name"] in {"workspace_read", "workspace_write"}]
        with patch("requests.post", return_value=ResponsesStream(completed([reply("done")]))) as post:
            self.generate(tools=tools)
        self.assertIs(post.call_args.kwargs["json"]["parallel_tool_calls"], False)

    def test_hosted_search_receipt_and_inline_citation(self):
        tool = next(t for t in OLLAMA_CHAT_TOOLS if t["function"]["name"] == "web_search")
        message = reply("版本已发布。后续说明")
        url = "https://example.org/releases"
        note = {"type": "url_citation", "title": "发行记录", "url": url, "start_index": 0, "end_index": 6}
        message["content"][0]["annotations"] = [note, note, {**note, "url": "file:///secret"}]
        search = {"type": "web_search_call", "status": "completed", "action": {"type": "search"}}
        events = []
        with patch("requests.post", return_value=ResponsesStream(
                {"type": "response.web_search_call.in_progress"},
                {"type": "response.output_text.delta", "delta": "版本已发布。后续说明"},
                completed([search, message]))) as post:
            output = self.generate(tools=[tool], event_callback=events.append)
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["tools"], [{"type": "web_search"}])
        self.assertNotIn("tool_choice", payload)
        self.assertIn("web_search", [event.get("phase") for event in events])
        self.assertEqual(output.tool_name, "none")
        self.assertTrue(output.searched_web)
        self.assertEqual(output.to_response()["web_citations"], [{"title": "发行记录", "url": url}])
        self.assertEqual(output.text, f"版本已发布。 [example.org]({url})后续说明")

    def test_required_search_requires_completed_receipt(self):
        tool = next(t for t in OLLAMA_CHAT_TOOLS if t["function"]["name"] == "web_search")
        failed = {"type": "web_search_call", "status": "failed", "action": {"type": "search"}}
        with patch("requests.post", return_value=ResponsesStream(completed([failed, reply("answer")]))):
            with self.assertRaises(ModelRouterError) as error:
                self.generate(tools=[tool], require_web_search=True)
        self.assertEqual(error.exception.code, "remote_search_incomplete")

    def test_cost_includes_all_remote_calls_in_this_turn_only(self):
        def metered(items, model):
            event = completed(items)
            event["response"].update(model=model, service_tier="default", usage={
                "input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100,
                "input_tokens_details": {"cached_tokens": 240, "cache_write_tokens": 160,
                    "cache_write_tokens_details": {"ttl_30m_tokens": 120, "ttl_12h_tokens": 40}},
                "output_tokens_details": {"reasoning_tokens": 60},
            })
            return ResponsesStream(event)

        tool = next(t for t in OLLAMA_CHAT_TOOLS if t["function"]["name"] == "workspace_list")
        call = {"type": "function_call", "id": "fc_1", "call_id": "call_1",
                "name": "workspace_list", "arguments": "{}"}
        records = []
        with patch("usage_tracking._sink", records.append), live_output_scope(lambda event: None), patch("requests.post", side_effect=[
            metered([call], "gpt-6.2-sol"), metered([reply("done")], "gpt-6.2-astra-2026-11-23"),
            ResponsesStream(completed([reply("done")])),
        ]):
            self.generate(tools=[tool])
            self.generate()
            self.assertEqual(current_live_output().estimated_cost_usd(), "0.01362")
            self.generate()
            self.assertIsNone(current_live_output().estimated_cost_usd())
        self.assertEqual([row["reasoning_tokens"] for row in records], [60, 60, None])
        self.assertEqual([row["output_tokens"] for row in records], [100, 100, 9])
        self.assertIsNone(records[0]["first_text_duration"])  # A tool-only call.
        self.assertGreater(records[1]["first_text_duration"], 0)
        self.assertIsNone(records[1]["eval_duration"])
        with live_output_scope(lambda event: None):
            self.assertIsNone(current_live_output().estimated_cost_usd())

    def test_context_threshold_and_unpriceable_receipts(self):
        details = {"cached_tokens": 0, "cache_write_tokens": 0}
        usage = {"input_tokens": 272000, "output_tokens": 10, "input_tokens_details": details}
        response = {"model": "gpt-6.2-sol", "service_tier": "default", "usage": usage}
        self.assertEqual(response_cost_usd(response), Decimal("0.5441"))
        actions = [{"type": "web_search_call", "status": "completed", "action": {"type": a}}
                   for a in ("search", "search", "open_page", "find_in_page")]
        self.assertEqual(response_cost_usd({**response, "output": actions}), Decimal("0.5641"))
        usage["input_tokens"] += 1
        self.assertEqual(response_cost_usd(response), Decimal("1.088154"))
        self.assertEqual(response_cost_usd({**response, "service_tier": "fast"}), Decimal("2.176308"))
        for change in ({"model": "unpriced"}, {"service_tier": "scale"}, {"usage": {}},
                       {"usage": {**usage, "total_tokens": 12}},
                       {"usage": {**usage, "input_tokens_details": {"cached_tokens": 2}}},
                       {"usage": {**usage, "input_tokens_details": {**details, "cached_tokens": 300000}}}):
            with self.subTest(change=change):
                self.assertIsNone(response_cost_usd({**response, **change}))

    def test_reasoning_only_or_failed_response_retains_reported_usage(self):
        rows = []
        response = {"output": [], "usage": {"output_tokens": 8, "input_tokens": 9,
                    "output_tokens_details": {"reasoning_tokens": 8}}}
        with patch("usage_tracking._sink", rows.append):
            limited = {**response, "incomplete_details": {"reason": "max_output_tokens"}}
            with usage_call("astra"):
                result = collect_ollama_stream(ResponsesStream({"type": "response.incomplete", "response": limited}),
                                               openai_items=[])
            self.assertTrue(result.truncated)
            with self.assertRaises(ResponsesError), usage_call("astra"):
                collect_ollama_stream(ResponsesStream({"type": "response.failed", "response": response}), openai_items=[])
        self.assertEqual([row["status"] for row in rows], ["measured", "failed"])
        for row in rows:
            self.assertEqual((row["output_tokens"], row["reasoning_tokens"]), (8, 8))
            self.assertIsNone(row["first_text_duration"])

    def test_provider_error_stream_drop_and_missing_key_do_not_fallback(self):
        for response, code in [(ResponsesStream(status=429), "remote_rate_limited"),
                               (ResponsesStream({"type": "response.output_text.delta", "delta": "cut"}),
                                "provider_stream_incomplete")]:
            with patch("requests.post", return_value=response) as post, self.assertRaises(ModelRouterError) as ctx:
                self.generate()
            self.assertEqual(ctx.exception.code, code)
            post.assert_called_once()
            self.assertTrue(response.closed)
        with patch.dict("os.environ", {"OPENAI_API_KEY": ""}), patch("requests.post") as post:
            with self.assertRaises(ModelRouterError) as ctx:
                self.generate()
            self.assertEqual(ctx.exception.code, "remote_api_key_missing")
            post.assert_not_called()

    def test_takeover_receives_committed_checkpoint_and_current_image(self):
        note = {"requirements": "Keep the original slope", "done": "", "pending": ""}
        turn = RollingTurn(Checkpoint(note=note), [], "continue")
        image = Image.new("RGB", (3, 2), color="red")
        with io.BytesIO() as buffer:
            image.save(buffer, format="BMP")
            encoded = base64.b64encode(buffer.getvalue()).decode()
        self.messages[-1]["images"] = [encoded]
        token = _ROLLING_TURN.set(turn)
        try:
            with patch("requests.post", return_value=ResponsesStream(completed([reply("fine")]))) as post:
                self.generate()
        finally:
            _ROLLING_TURN.reset(token)
        content = post.call_args.kwargs["json"]["input"][-1]["content"]
        self.assertIn("Keep the original slope", content[1]["text"])
        self.assertTrue(content[0]["image_url"].startswith("data:image/png;base64,"))

    def test_cancel_interrupts_remote_stream(self):
        response = ResponsesStream()

        def read_stream(**kwargs):
            cancel_request("remote-cancel-test")
            yield b""

        response.iter_lines = read_stream
        with self.assertRaises(RequestCancelled), cancellation_scope("remote-cancel-test"):
            with patch("requests.post", return_value=response):
                self.generate()
        self.assertTrue(response.closed)
