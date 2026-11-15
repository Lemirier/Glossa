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
    def test_serious_mode_provider_failure_falls_back_large_to_medium(self):
        model_router = router()

        def provider(cfg, _messages, _keep_alive):
            if cfg.tier == "large":
                raise requests.ConnectionError("large offline")
            return response_payload("medium recovered")

        with patch.object(model_router, "call_provider", side_effect=provider) as call:
            output = model_router.generate(
                [{"role": "user", "content": "answer"}],
                str.strip,
                mode="serious",
            )

        self.assertEqual(call.call_count, 2)
        self.assertEqual(output.model_tier, "medium")
        self.assertEqual(output.model_name, "medium-test")
        self.assertEqual(output.fallback_from, "large-test")
        self.assertEqual(
            [(item["tier"], item["status"]) for item in output.attempts],
            [("large", "failed"), ("medium", "ok")],
        )

    def test_normal_mode_provider_failure_falls_back_medium_to_large(self):
        model_router = router()

        def provider(cfg, _messages, _keep_alive):
            if cfg.tier == "medium":
                raise requests.ConnectionError("medium offline")
            return response_payload("large recovered")

        with patch.object(model_router, "call_provider", side_effect=provider) as call:
            output = model_router.generate(
                [{"role": "user", "content": "answer"}],
                str.strip,
                mode="normal",
            )

        self.assertEqual(call.call_count, 2)
        self.assertEqual(output.model_tier, "large")
        self.assertEqual(output.model_name, "large-test")
        self.assertEqual(output.fallback_from, "medium-test")
        self.assertEqual(
            [(item["tier"], item["status"]) for item in output.attempts],
            [("medium", "failed"), ("large", "ok")],
        )

    def test_all_quality_rejections_exhaust_both_models_with_stable_code(self):
        model_router = router()
        bad = response_payload("still unusable")

        with patch.object(model_router, "call_provider", return_value=bad) as call:
            with self.assertRaises(ModelRouterError) as raised:
                model_router.generate(
                    [{"role": "user", "content": "answer"}],
                    str.strip,
                    mode="serious",
                    output_validator=lambda _output: False,
                    quality_retry_instruction="try again",
                )

        self.assertEqual(call.call_count, 4)
        self.assertEqual(raised.exception.code, "response_quality")
        self.assertEqual(
            [(item["tier"], item["status"], item["error"]) for item in raised.exception.attempts],
            [
                ("large", "rejected", "response_quality"),
                ("large", "rejected", "response_quality"),
                ("medium", "rejected", "response_quality"),
                ("medium", "rejected", "response_quality"),
            ],
        )

    def test_network_exception_classes_have_stable_codes_after_full_fallback(self):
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
                    [expected_code, expected_code],
                )
                self.assertEqual(
                    [item["tier"] for item in raised.exception.attempts],
                    ["medium", "large"],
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
