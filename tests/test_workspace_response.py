from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import main
from memory_store import MemoryStore
from main import (
    assistant_history_content,
    envelope,
    persist_generated_workspace,
    reset as reset_endpoint,
)
from model_router import (
    MODEL_RESPONSE_SCHEMA,
    ModelConfig,
    ModelOutput,
    ModelRouter,
    ModelRouterError,
    empty_workspace,
    parse_model_content,
)


def normalize_text(text: str) -> str:
    return text.strip() or "空回复"


def response_payload(**overrides) -> str:
    payload = {
        "text": "已经放进工作区了。",
        "emotion": "happy",
        "action": "spark",
        "intensity": 0.6,
        "duration_ms": 1200,
        "tool_name": "none",
        "tool_args": {},
        "workspace": empty_workspace(),
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False)


class WorkspaceResponseTests(unittest.TestCase):
    def test_schema_requires_stable_workspace_object(self):
        self.assertIn("workspace", MODEL_RESPONSE_SCHEMA["required"])
        workspace_schema = MODEL_RESPONSE_SCHEMA["properties"]["workspace"]
        self.assertEqual(
            workspace_schema["required"],
            ["kind", "title", "language", "content"],
        )

    def test_code_is_preserved_without_prose_cleanup(self):
        code = "for _ in range(2):\n    print('same')\n    print('same')"
        parsed = parse_model_content(
            response_payload(
                workspace={
                    "kind": "code",
                    "title": "重复输出示例",
                    "language": "python",
                    "content": code,
                }
            ),
            normalize_text,
        )

        self.assertEqual(parsed["workspace"]["content"], code)
        self.assertEqual(parsed["workspace"]["language"], "python")
        self.assertEqual(parsed["text"], "已经放进工作区了。")

    def test_invalid_workspace_falls_back_to_empty(self):
        parsed = parse_model_content(
            response_payload(
                workspace={
                    "kind": "run",
                    "title": "不要执行",
                    "language": "python",
                    "content": "print('unsafe')",
                }
            ),
            normalize_text,
        )

        self.assertEqual(parsed["workspace"], empty_workspace())

    def test_fenced_code_in_text_is_recovered_for_compatibility(self):
        raw = response_payload(
            text="这是一个示例。\n```python\nprint('hello')\n```",
        )
        parsed = parse_model_content(raw, normalize_text)

        self.assertEqual(parsed["text"], "这是一个示例。")
        self.assertEqual(parsed["workspace"]["kind"], "code")
        self.assertEqual(parsed["workspace"]["content"], "print('hello')")

    def test_fenced_json_example_is_not_mistaken_for_response_payload(self):
        parsed = parse_model_content(
            '```json\n{"text": "hello", "tool_name": "button", "workspace": {"open": true}}\n```',
            normalize_text,
        )

        self.assertEqual(parsed["workspace"]["language"], "json")
        self.assertEqual(
            parsed["workspace"]["content"],
            '{"text": "hello", "tool_name": "button", "workspace": {"open": true}}',
        )
        self.assertEqual(parsed["text"], "代码已经放进工作区了。")

    def test_fenced_complete_legacy_response_keeps_semantic_fields(self):
        legacy = {
            "text": "旧版回复",
            "emotion": "idle",
            "action": "speak",
            "intensity": 0.5,
            "duration_ms": 1200,
            "tool_name": "screen_context",
            "tool_args": {"force_refresh": True},
        }
        raw = f"```json\n{json.dumps(legacy, ensure_ascii=False)}\n```"
        parsed = parse_model_content(raw, normalize_text)

        self.assertEqual(parsed["text"], "旧版回复")
        self.assertEqual(parsed["tool_name"], "screen_context")
        self.assertEqual(parsed["workspace"], empty_workspace())

    def test_model_response_and_history_keep_workspace(self):
        workspace = {
            "kind": "code",
            "title": "问候脚本",
            "language": "python",
            "content": "print('hello')",
        }
        output = ModelOutput(text="写好了。", workspace=workspace)

        self.assertEqual(output.to_response()["workspace"], workspace)
        history_text = assistant_history_content(output)
        self.assertIn("问候脚本", history_text)
        self.assertIn("print('hello')", history_text)

    def test_plain_api_envelope_always_contains_empty_workspace(self):
        response = envelope(
            ok=True,
            text="普通回复",
            started=time.perf_counter(),
            history_turns=0,
        )
        body = json.loads(response.body)

        self.assertEqual(body["workspace"], empty_workspace())

    def test_reset_endpoint_contains_empty_workspace(self):
        # reset() clears and rewrites the live store, so it must never run
        # against main.memory_store as imported.  tests/__init__.py already
        # redirects the data directory; this keeps the intent local and visible.
        with tempfile.TemporaryDirectory() as raw_dir:
            with patch.object(main, "memory_store", MemoryStore(Path(raw_dir))):
                response = reset_endpoint()
                body = json.loads(response.body) if hasattr(response, "body") else response
                self.assertEqual(body["workspace"], empty_workspace())

    def test_provider_preserves_token_limit_truncation(self):
        response = Mock()
        response.raise_for_status.return_value = None
        response.iter_lines.return_value = [
            json.dumps(
                {
                    "done": True,
                    "done_reason": "length",
                    "message": {"content": '{"text":"partial'},
                }
            ).encode("utf-8")
        ]
        cfg = ModelConfig(
            tier="test",
            label="test",
            provider="ollama",
            model_name="test-model",
            base_url="http://127.0.0.1:11434",
            timeout=1,
            max_tokens=32,
            context_length=1024,
            temperature=0.1,
        )

        with patch("model_router.requests.post", return_value=response):
            result = ModelRouter().call_provider(cfg, [], "1m")

        self.assertTrue(result.truncated)
        self.assertEqual(result.content, '{"text":"partial')

    def test_truncated_workspace_is_displayed_but_never_auto_saved(self):
        output = ModelOutput(
            text="已生成部分。",
            truncated=True,
            truncation_reason="token_limit",
            workspace={
                "kind": "code",
                "title": "partial.py",
                "language": "python",
                "content": "def unfinished(",
                "truncated": True,
            },
        )

        with patch("main.persist_model_workspace") as persist:
            result = persist_generated_workspace(output)

        persist.assert_not_called()
        self.assertEqual(result["error"], "truncated_not_saved")
        self.assertEqual(output.workspace["save_error"], "truncated_not_saved")
        self.assertIn("没有自动保存", output.text)


if __name__ == "__main__":
    unittest.main()
