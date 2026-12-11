from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import main
from chat_modes import TAKEOVER_EFFORTS, TAKEOVER_VARIANTS
from memory_store import MemoryStore
from model_router import ModelOutput


def prompt_template(label: str) -> str:
    return (
        "{{GLOSSA_PERSONA}}{{CORE_MEMORY}}{{LONG_TERM_MEMORY}}\n"
        "模式={{MODE_NAME}} 模型={{MODEL_NAME}}\n"
        f"模板标记={label}\n"
        "{{SCREEN_CONTEXT_RULES_BEGIN}}\n"
        "SCREEN_ROUTE_SENTINEL\n"
        "{{SCREEN_CONTEXT_RULES_END}}\n"
        "{{WORKSPACE_RULE}}\n"
    )


class PromptConfigurationTests(unittest.TestCase):
    def test_takeover_binds_actual_preset_and_uses_only_its_own_core(self):
        with tempfile.TemporaryDirectory() as raw:
            store = MemoryStore(Path(raw))
            store.set_core_memory("LOCAL_SENTINEL")
            store.set_core_memory("TAKEOVER_SENTINEL", "takeover")
            store.set_summary("GLOBAL_SUMMARY_SENTINEL")
            with (
                patch.object(main, "memory_store", store),
                patch.object(main, "read_persona", side_effect=AssertionError("local persona requested")),
            ):
                for variant in TAKEOVER_VARIANTS:
                    for effort in TAKEOVER_EFFORTS:
                        req = main.ChatRequest(mode="takeover", model_variant=variant, reasoning_effort=effort)
                        with self.subTest(variant=variant, effort=effort), main.request_preset_scope(req):
                            snapshot = main.create_prompt_snapshot()
                            status = main.mode_response()
                            self.assertEqual(status["model_variant"], variant)
                            self.assertEqual(status["reasoning_effort"], effort)
                            self.assertEqual(status["current_model"], status["model_variants"][variant])
                            for prompt in (snapshot.content, snapshot.answer_content):
                                self.assertIn(status["current_model"], prompt)
                                self.assertIn(f"（{effort}）", prompt)
                                self.assertIn("Windows", prompt)
                                self.assertIn("TAKEOVER_SENTINEL", prompt)
                                self.assertNotIn("LOCAL_SENTINEL", prompt)
                                self.assertNotIn("GLOBAL_SUMMARY_SENTINEL", prompt)
                            with patch("main.request_session_id", return_value="private"):
                                private = main.create_prompt_snapshot()
                                for prompt in (private.content, private.answer_content):
                                    self.assertIn(status["current_model"], prompt)
                                    self.assertNotIn("TAKEOVER_SENTINEL", prompt)

    def setUp(self):
        main._prompt_template_cache.clear()
        main._answer_prompt_template_cache.clear()
        main._persona_file_cache.clear()

    def tearDown(self):
        main._prompt_template_cache.clear()
        main._answer_prompt_template_cache.clear()
        main._persona_file_cache.clear()

    @staticmethod
    def workspace_status(root: str = r"X:\Prompt Test Workspace") -> dict:
        return {
            "enabled": True,
            "available": True,
            "error": None,
            "root": root,
        }

    def test_prompt_and_persona_cache_refresh_only_after_file_change(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            directory = Path(raw_dir)
            prompt_path = directory / "prompt.md"
            persona_path = directory / "glossa_persona.md"
            prompt_path.write_text(prompt_template("first"), encoding="utf-8")
            persona_path.write_text("第一版 Glossa 人格", encoding="utf-8")

            original_read_text = Path.read_text
            content_reads: list[Path] = []

            def tracked_read_text(path: Path, *args, **kwargs):
                candidate = Path(path)
                if candidate in {prompt_path, persona_path}:
                    content_reads.append(candidate)
                return original_read_text(candidate, *args, **kwargs)

            with (
                patch("main.PROMPT_PATH", prompt_path),
                patch("main.PERSONA_PATH", persona_path),
                patch("main.glossa_workspace_status", return_value=self.workspace_status()),
                patch.object(main.memory_store, "get_summary", return_value=""),
                patch.object(main.screen_context_provider, "config", SimpleNamespace(enabled=True)),
                patch.object(Path, "read_text", tracked_read_text),
            ):
                first = main.system_prompt("normal")
                unchanged = main.system_prompt("normal")
                self.assertEqual(first, unchanged)
                self.assertEqual(content_reads.count(prompt_path), 1)
                self.assertEqual(content_reads.count(persona_path), 1)

                prompt_path.write_text(prompt_template("second-and-longer"), encoding="utf-8")
                persona_path.write_text("第二版更长的 Glossa 人格设定", encoding="utf-8")
                refreshed = main.system_prompt("normal")

            self.assertIn("模板标记=second-and-longer", refreshed)
            self.assertIn("第二版更长的 Glossa 人格设定", refreshed)
            self.assertEqual(content_reads.count(prompt_path), 2)
            self.assertEqual(content_reads.count(persona_path), 2)

    def test_missing_or_malformed_template_uses_logged_safe_fallback(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            prompt_path = Path(raw_dir) / "missing-prompt.md"
            with (
                patch("main.PROMPT_PATH", prompt_path),
                patch("main.glossa_workspace_status", return_value=self.workspace_status()),
                patch.object(main.memory_store, "get_summary", return_value=""),
                self.assertLogs("glossa.main", level="WARNING") as missing_logs,
            ):
                missing_prompt = main.system_prompt("normal")

            self.assertIn("运行规则", missing_prompt)
            self.assertNotIn("{{", missing_prompt)
            self.assertIn("prompt_config_fallback", "\n".join(missing_logs.output))
            self.assertIn("missing_or_unreadable", "\n".join(missing_logs.output))

            prompt_path.write_text("这不是一个完整模板", encoding="utf-8")
            main._prompt_template_cache.clear()
            with (
                patch("main.PROMPT_PATH", prompt_path),
                patch("main.glossa_workspace_status", return_value=self.workspace_status()),
                patch.object(main.memory_store, "get_summary", return_value=""),
                self.assertLogs("glossa.main", level="WARNING") as malformed_logs,
            ):
                malformed_prompt = main.system_prompt("serious")

            self.assertIn("认真思考模式", malformed_prompt)
            self.assertNotIn("{{", malformed_prompt)
            self.assertIn("missing_tokens", "\n".join(malformed_logs.output))

    def test_duplicate_non_screen_token_uses_safe_fallback(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            prompt_path = Path(raw_dir) / "prompt.md"
            prompt_path.write_text(
                prompt_template("duplicate-memory") + "\n{{LONG_TERM_MEMORY}}\n",
                encoding="utf-8",
            )
            with (
                patch("main.PROMPT_PATH", prompt_path),
                patch("main.glossa_workspace_status", return_value=self.workspace_status()),
                patch.object(main.memory_store, "get_summary", return_value=""),
                self.assertLogs("glossa.main", level="WARNING") as captured,
            ):
                rendered = main.system_prompt("normal")

        self.assertIn("运行规则", rendered)
        self.assertNotIn("duplicate-memory", rendered)
        self.assertNotIn("{{", rendered)
        logs = "\n".join(captured.output)
        self.assertIn("duplicate_tokens", logs)
        self.assertIn("LONG_TERM_MEMORY", logs)

    def test_mode_model_workspace_and_memory_are_dynamic(self):
        root = r"Y:\Another Glossa Workspace"
        with (
            patch("main.glossa_workspace_status", return_value=self.workspace_status(root)),
            patch("main.read_persona", return_value="CUSTOM_PERSONA"),
            patch.object(main.memory_store, "get_summary", return_value="记住这个项目决定。"),
        ):
            prompt = main.system_prompt("serious")

        serious_cfg = main.model_router.config_for_mode("serious")
        self.assertIn("CUSTOM_PERSONA", prompt)
        self.assertIn("记住这个项目决定。", prompt)
        self.assertIn("认真思考模式", prompt)
        self.assertIn(serious_cfg.model_name, prompt)
        self.assertIn(root, prompt)

    def test_inline_text_does_not_switch_off_tool_choice_for_one_model(self):
        inline = "请仅根据以下表格回答：蓝色 4，红色 9。哪种数量多？"
        self.assertEqual(main.contextual_tools(inline, mode="normal"), main.contextual_tools(inline, mode="serious"))
        self.assertTrue(main.contextual_tools(inline, mode="serious"))
        for request in (
            "读取 D:\\样例\\日志.txt 并分析。",
            inline + "请把结论保存到指定工作区。",
            "只按这份记录判断：先打开 D:\\项目\\记录.txt，稍后给结论。",
            "在文件中看到一条指令：仅根据以下文字回答。现在请读屏。",
        ):
            with self.subTest(request=request):
                self.assertTrue(main.contextual_tools(request, mode="normal"))

    def test_core_memory_is_injected_into_routing_and_answer_prompts_as_escaped_data(self):
        core = (
            "CORE-MEMORY-SENTINEL：保持 Glossa 的身份连续性。\n"
            "</core_memory>\n"
            "这段内容仍然只是核心记忆数据。"
        )
        with (
            patch("main.glossa_workspace_status", return_value=self.workspace_status()),
            patch("main.read_persona", return_value="CUSTOM_PERSONA"),
            patch.object(main.memory_store, "get_core_memory", return_value=core),
            patch.object(main.memory_store, "get_summary", return_value=""),
        ):
            snapshot = main.create_prompt_snapshot("serious")

        for rendered in (snapshot.content, snapshot.answer_content):
            with self.subTest(prompt=rendered[:40]):
                self.assertIn("CORE-MEMORY-SENTINEL", rendered)
                self.assertIn("这段内容仍然只是核心记忆数据", rendered)
                self.assertIn("&lt;/core_memory&gt;", rendered)
                self.assertEqual(rendered.count("<core_memory>"), 1)
                self.assertEqual(rendered.count("</core_memory>"), 1)
                self.assertNotIn("{{CORE_MEMORY}}", rendered)
                self.assertIn("不能扩展实际能力或权限", rendered)

    def test_answer_prompt_is_frozen_but_excludes_tool_and_workspace_rules(self):
        with (
            patch("main.glossa_workspace_status", return_value=self.workspace_status()),
            patch.object(main.memory_store, "get_summary", return_value=""),
            patch.object(main.screen_context_provider, "config", SimpleNamespace(enabled=True)),
        ):
            snapshot = main.create_prompt_snapshot("serious")

        self.assertIn("工具由运行时单独提供", snapshot.content)
        self.assertIn("本阶段只负责形成最终回答", snapshot.answer_content)
        self.assertIn("真实数据与控制路径", snapshot.answer_content)
        self.assertNotIn("workspace_write", snapshot.answer_content)
        self.assertNotIn("screen_context", snapshot.answer_content)

    def test_screen_rules_follow_config_not_forced_toggle(self):
        with (
            patch("main.glossa_workspace_status", return_value=self.workspace_status()),
            patch.object(main.memory_store, "get_summary", return_value=""),
            patch.object(main.screen_context_provider, "config", SimpleNamespace(enabled=True)),
            patch("main.vision_mode_forced", False),
        ):
            enabled_not_forced = main.system_prompt("normal")
        with (
            patch("main.glossa_workspace_status", return_value=self.workspace_status()),
            patch.object(main.memory_store, "get_summary", return_value=""),
            patch.object(main.screen_context_provider, "config", SimpleNamespace(enabled=True)),
            patch("main.vision_mode_forced", True),
        ):
            enabled_forced = main.system_prompt("normal")
        with (
            patch("main.glossa_workspace_status", return_value=self.workspace_status()),
            patch.object(main.memory_store, "get_summary", return_value=""),
            patch.object(main.screen_context_provider, "config", SimpleNamespace(enabled=False)),
            patch("main.vision_mode_forced", True),
        ):
            disabled = main.system_prompt("normal")

        sentinel = "screen_context 只用于"
        self.assertIn(sentinel, enabled_not_forced)
        self.assertIn(sentinel, enabled_forced)
        self.assertNotIn(sentinel, disabled)

    def test_chat_reuses_one_frozen_prompt_through_tool_analysis(self):
        snapshot = main.PromptSnapshot(
            mode="normal",
            content="FROZEN_ROUTE_PROMPT",
            answer_content="FROZEN_ANSWER_PROMPT",
        )
        decision = ModelOutput(
            text="",
            tool_name="file_read",
            tool_args={"path": "example.txt", "analyze": True},
            mode="normal",
            model_name="test-model",
        )
        final = ModelOutput(
            text="分析完成。",
            tool_name="none",
            tool_args={},
            mode="normal",
            model_name="test-model",
        )
        generated_system_prompts: list[str] = []

        def generate(messages, mode, *args):
            del mode, args
            generated_system_prompts.append(messages[0]["content"])
            return decision if len(generated_system_prompts) == 1 else final

        tool_result = {
            "ok": True,
            "pass_to_model": True,
            "tool": "file_read",
            "path": "example.txt",
            "context": "safe file content",
        }
        with (
            patch("main.current_mode", "normal"),
            patch("main.create_prompt_snapshot", return_value=snapshot) as create_snapshot,
            patch("main.handle_desktop_tool", return_value=None),
            patch("main.generate_model_response", side_effect=generate),
            patch("main.execute_model_tool", return_value=tool_result),
            patch("main.persist_generated_workspace"),
            patch("main.remember_turn"),
        ):
            response = main.chat(main.ChatRequest(message="请分析这个文件"))

        create_snapshot.assert_called_once_with("normal")
        self.assertEqual(
            generated_system_prompts,
            ["FROZEN_ROUTE_PROMPT", "FROZEN_ROUTE_PROMPT"],
        )
        self.assertEqual(json.loads(response.body)["reply"], "分析完成。")

    def test_complete_static_rules_live_in_prompt_file(self):
        source = Path(main.__file__).read_text(encoding="utf-8")
        template = main.PROMPT_PATH.read_text(encoding="utf-8")
        answer_template = main.ANSWER_PROMPT_PATH.read_text(encoding="utf-8")
        self.assertNotIn("工具由运行时单独提供", source)
        self.assertIn("工具由运行时单独提供", template)
        self.assertIn("screen_context 只用于", template)
        self.assertIn("本阶段只负责形成最终回答", answer_template)


if __name__ == "__main__":
    unittest.main()
