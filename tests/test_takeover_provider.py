import base64
import io
import json
import unittest
from unittest.mock import patch

from cancellation import RequestCancelled, cancel_request, cancellation_scope
from PIL import Image

from model_router import ModelRouter, ModelRouterError, OLLAMA_CHAT_TOOLS, _ROLLING_TURN, use_model_variant
from rolling_context import Checkpoint, RollingTurn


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
