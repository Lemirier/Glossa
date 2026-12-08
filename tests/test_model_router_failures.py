from __future__ import annotations

import json
import unittest
from unittest.mock import patch

import requests

from model_router import (
    ModelConfig,
    ModelRouter,
    ModelRouterError,
    collect_ollama_stream,
    empty_workspace,
)


def response_payload(text: str) -> str:
    return json.dumps(
        {
            "text": text,
            "emotion": "idle",
            "action": "speak",
            "intensity": 0.5,
            "duration_ms": 1200,
            "tool_name": "none",
            "tool_args": {},
            "workspace": empty_workspace(),
        },
        ensure_ascii=False,
    )


def config(tier: str) -> ModelConfig:
    return ModelConfig(
        tier=tier,
        label=tier,
        provider="ollama",
        model_name=f"{tier}-test",
        base_url="http://127.0.0.1:11434",
        timeout=1,
        max_tokens=128,
        context_length=2048,
        temperature=0.1,
    )


def router() -> ModelRouter:
    result = ModelRouter()
    result.configs = {"large": config("large"), "medium": config("medium")}
    result.default_mode = "medium"
    result.serious_mode = "large"
    result.fallback_order = ["large", "medium"]
    return result


class RawStreamResponse:
    def __init__(self, lines):
        self.lines = lines

    def iter_lines(self, decode_unicode=True):
        del decode_unicode
        yield from self.lines


class ModelRouterFallbackTests(unittest.TestCase):
    def test_failure_only_calls_selected_mode(self):
        model_router = router()
        for mode in ("normal", "serious"):
            with self.subTest(mode=mode), patch.object(model_router, "call_provider",
                    side_effect=requests.ConnectionError("offline")) as provider:
                with self.assertRaises(ModelRouterError) as raised:
                    model_router.generate([{"role": "user", "content": "现在呢"}], str.strip, mode=mode)
                provider.assert_called_once()
                self.assertEqual(raised.exception.code, "provider_unreachable")
                self.assertEqual(provider.call_args.args[0].tier, model_router.tier_for_mode(mode))

    def test_network_exception_classes_have_stable_codes_on_first_failure(self):
        cases = (
            (requests.Timeout, "provider_timeout"),
            (requests.HTTPError, "provider_http_error"),
            (requests.RequestException, "provider_request_error"),
        )
        for exception_type, expected_code in cases:
            with self.subTest(exception=exception_type.__name__):
                model_router = router()

                def fail(_cfg, _messages, _keep_alive):
                    raise exception_type("simulated provider failure")

                with patch.object(model_router, "call_provider", side_effect=fail):
                    with self.assertRaises(ModelRouterError) as raised:
                        model_router.generate(
                            [{"role": "user", "content": "answer"}],
                            str.strip,
                            mode="normal",
                        )

                self.assertEqual(raised.exception.code, expected_code)
                self.assertEqual(
                    [item["error"] for item in raised.exception.attempts],
                    [expected_code],
                )
                self.assertEqual(
                    [item["tier"] for item in raised.exception.attempts],
                    ["medium"],
                )


class ProviderStreamFailureTests(unittest.TestCase):
    def assert_stream_code(self, lines, expected_code: str) -> None:
        with self.assertRaises(ModelRouterError) as raised:
            collect_ollama_stream(RawStreamResponse(lines))
        self.assertEqual(raised.exception.code, expected_code)

    def test_invalid_ndjson_has_stable_error_code(self):
        self.assert_stream_code([b"{not json"], "provider_invalid_stream")

    def test_non_object_stream_event_has_stable_error_code(self):
        self.assert_stream_code([b"[]"], "provider_invalid_stream")

    def test_incomplete_stream_has_stable_error_code(self):
        self.assert_stream_code(
            [json.dumps({"message": {"content": "partial"}, "done": False}).encode("utf-8")],
            "provider_stream_incomplete",
        )

    def test_empty_stream_has_stable_incomplete_error_code(self):
        self.assert_stream_code([], "provider_stream_incomplete")

    def test_provider_error_event_has_stable_error_code(self):
        self.assert_stream_code(
            [json.dumps({"error": "model runner crashed", "done": True}).encode("utf-8")],
            "provider_stream_error",
        )


if __name__ == "__main__":
    unittest.main()
