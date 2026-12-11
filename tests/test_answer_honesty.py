"""Routing, date and honesty guards added after the October 2026 correctness review."""

from __future__ import annotations

import json
import tempfile
import unittest
from collections import deque
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import main
from api_auth import api_headers
from memory_store import MemoryStore
from model_router import (
    ModelConfig,
    ModelOutput,
    ProviderStreamResult,
    effective_thinking,
    empty_workspace,
    _PROVIDER_REASONING_HINT,
)


def answer(text: str, tool: str = "none") -> ModelOutput:
    return ModelOutput(
        text=text,
        emotion="idle",
        action="speak",
        mode="normal",
        model_tier="medium",
        model_name="mock-medium",
        provider="ollama",
        tool_name=tool,
        workspace=empty_workspace(),
    )


def tool_names(request: str) -> set[str]:
    return {item["function"]["name"] for item in main.select_native_tools(request)}


class WebRoutingTests(unittest.TestCase):
    def test_lookup_phrases_anywhere_in_the_sentence_offer_web_search(self):
        for request in (
            "千禧年七大数学难题的进展，查一下",
            "（正确性测试）查一下今天武汉的天气",
            "帮我查查 Python 3.14 有什么新特性",
            "今天武汉天气怎么样",
            "明天会下雨吗",
            "人民币对美元汇率多少",
            "最新的 Python 版本是多少",
        ):
            with self.subTest(request=request):
                self.assertIn("web_search", tool_names(request))

    def test_checks_local_lookups_and_personal_topics_stay_offline(self):
        for request in (
            "帮我检查一下这段代码",
            "查一下这道题哪里错了",
            "调查一下原因",
            "我小说最近的进展怎么样",
            "我们最新的版本发布了吗",
            "搜索算法是什么？",
        ):
            with self.subTest(request=request):
                self.assertFalse(main.exact_web_search_query(request))
                self.assertIn("web_search", tool_names(request))
        self.assertNotIn("web_search", tool_names("不要查一下，直接凭记忆回答今天的新闻是什么"))
        self.assertIn("file_search", tool_names("搜索一下本地文件"))


class ExplicitLookupTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.original_store = main.memory_store
        self.original_history = main.history
        self.original_mode = main.current_mode
        main.memory_store = MemoryStore(Path(self.temporary.name))
        main.history = deque()
        main.current_mode = "normal"
        self.client = TestClient(main.app)
        self.headers = api_headers(main.API_TOKEN)

    def tearDown(self):
        self.client.close()
        main.memory_store = self.original_store
        main.history = self.original_history
        main.current_mode = self.original_mode
        self.temporary.cleanup()

    def test_normal_questions_are_passed_intact_to_the_model(self):
        for request in ("（复测）查一下今天武汉的天气", "千禧年七大数学难题的进展，查一下", "搜索算法是什么？"):
            with (self.subTest(request=request), patch("main.execute_model_tool") as execute,
                  patch("main.generate_model_response", return_value=ModelOutput(text="请确认查询范围。")) as generate):
                self.client.post("/chat", json={"message": request}, headers=self.headers)
                self.assertIn(request, generate.call_args.args[0][-1]["content"])
                self.assertIn("web_search", tool_names(request))
                execute.assert_not_called()

    def test_takeover_explicit_search_bypasses_both_local_shortcuts(self):
        from tests.test_takeover_provider import ResponsesStream, completed, reply
        search = {"type": "web_search_call", "status": "completed", "action": {"type": "search"}}
        for question in ("/web_search Python 最新版本", "联网查询 Python 最新版本", "查一下 Python 最新版本"):
            with (self.subTest(question=question), patch("model_router.read_openai_api_key", return_value="test"),
                  patch("desktop_tools.web_search") as desktop, patch("main.execute_model_tool") as local,
                  patch("requests.post", return_value=ResponsesStream(
                      completed([search, reply("根据最新报道，新版本已经发布。")]))) as post):
                request = self.client.post("/chat", json={"message": question, "mode": "takeover"}, headers=self.headers)
                self.assertTrue(request.json()["searched_web"])
                self.assertNotIn(main.UNVERIFIED_SOURCE_NOTICE, request.json()["reply"])
                post.assert_called_once()
                payload = post.call_args.kwargs["json"]
                if question.startswith("/"):
                    self.assertEqual(payload["tool_choice"], {"type": "web_search"})
                else:
                    self.assertNotEqual(payload.get("tool_choice"), {"type": "web_search"})
                    self.assertIn("web_search", {t["type"] for t in payload["tools"]})
                desktop.assert_not_called()
                local.assert_not_called()

    def test_takeover_respects_search_opt_out_and_global_setting(self):
        from tests.test_takeover_provider import ResponsesStream, completed, reply
        for question, enabled in (("不要联网，直接解释递归", True), ("现在的天气怎么样", False)):
            with (self.subTest(question=question), patch("model_router.read_openai_api_key", return_value="test"),
                  patch.object(main.web_tools_provider, "config", replace(main.web_tools_provider.config, enabled=enabled)),
                  patch("requests.post", return_value=ResponsesStream(completed([reply("递归包含基本情形和递归步骤。")]))) as post):
                result = self.client.post("/chat", json={"message": question, "mode": "takeover"}, headers=self.headers)
                self.assertTrue(result.json()["ok"])
                tools = post.call_args.kwargs["json"]["tools"]
                self.assertFalse(any(t["type"] == "web_search" or t.get("name") in {"web_search", "web_fetch"} for t in tools))

    def test_lookup_executes_the_query_selected_by_the_model(self):
        search_result = {
            "ok": True,
            "pass_to_model": True,
            "tool": "web_search",
            "query": "千禧年七大数学难题被解决了几个",
            "context": "搜索结果……",
            "reply": "",
        }
        with (
            patch("main.handle_desktop_tool", return_value=None),
            patch("main.execute_model_tool", return_value=search_result) as execute,
            patch("main.run_read_only_tool_analysis", return_value=main.JSONResponse({"reply": "分析"})) as analyse,
            patch("main.generate_model_response", return_value=ModelOutput(
                text="", tool_name="web_search", tool_args={"query": "Clay Millennium Problems solved"})) as generate,
        ):
            response = self.client.post(
                "/chat", json={"message": "再查一下千禧年七大数学难题被解决了几个"}, headers=self.headers
            )
        self.assertEqual(response.status_code, 200)
        execute.assert_called_once_with("web_search", {"query": "Clay Millennium Problems solved"})
        analyse.assert_called_once()
        generate.assert_called_once()


class LocalPathRoutingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.original_store = main.memory_store
        self.original_history = main.history
        self.original_mode = main.current_mode
        main.memory_store = MemoryStore(Path(self.temporary.name))
        main.history = deque()
        main.current_mode = "normal"

    def tearDown(self):
        main.memory_store = self.original_store
        main.history = self.original_history
        main.current_mode = self.original_mode
        self.temporary.cleanup()

    def test_a_given_path_is_read_authorization(self):
        self.assertTrue({"file_read", "directory_list"} <= tool_names(r"C:\notes.txt"))
        self.assertTrue({"file_read", "directory_list"} <= tool_names(r"请读取 C:\notes.txt 并分析"))

    def test_examples_denials_and_mutations_are_not_read_authorization(self):
        for request in (
            r"例如 C:\notes.txt 这种路径怎么写",
            r"别读取 C:\notes.txt，只解释路径格式",
            r"禁止列出 C:\Temp 目录",
            r"删除 C:\notes.txt",
        ):
            with self.subTest(request=request):
                with (patch("main.execute_model_tool") as execute,
                      patch("main.generate_model_response_with_progress", return_value=answer("只讨论这个示例。"))):
                    main.process_chat(main.ChatRequest(message=request))
                    execute.assert_not_called()
        self.assertNotIn("file_read", tool_names(r"别读取 C:\notes.txt，只解释路径格式"))
        self.assertNotIn("directory_list", tool_names(r"禁止列出 C:\Temp 目录"))

    def test_a_path_is_offered_for_the_model_to_call(self):
        path = Path(self.temporary.name) / "notes.txt"
        path.write_text("文件正文标记", encoding="utf-8")
        offered: list[set[str]] = []

        def generate(*_args, **_kwargs):
            offered.append({item["function"]["name"] for item in (main._TOOL_OVERRIDE.get() or [])})
            return answer("由我决定要不要读。")

        with (
            patch("main.handle_desktop_tool", return_value=None),
            patch("main.generate_model_response_with_progress", side_effect=generate),
            patch("main.remember_turn"),
        ):
            response = main.process_chat(main.ChatRequest(message=f"请看看 {path}", request_id="model-decides-read"))

        self.assertEqual(json.loads(response.body)["reply"], "由我决定要不要读。")
        self.assertEqual(len(offered), 1)
        self.assertTrue({"file_read", "directory_list"} <= offered[0])

    def test_followup_without_a_path_still_offers_the_file_tools(self):
        root = Path(self.temporary.name)
        main.history = deque(
            [
                {"role": "user", "content": f"能看到这个文件夹吗 {root}"},
                {"role": "assistant", "content": "里面有两个文件。"},
            ]
        )
        names = {item["function"]["name"] for item in main.contextual_tools("看看第一个代码")}
        self.assertTrue({"file_read", "directory_list"} <= names)
        main.history.append({"role": "user", "content": "看看第一个代码"})
        retry = {item["function"]["name"] for item in main.contextual_tools("现在再试试")}
        self.assertTrue({"file_read", "directory_list"} <= retry)
        main.history.clear()
        fresh = {item["function"]["name"] for item in main.contextual_tools("现在再试试")}
        self.assertTrue({"file_read", "directory_list"} <= fresh)

    def test_a_code_request_that_mentions_a_path_is_not_read_first(self):
        request = r"写一个读取 C:\notes.txt 的程序"
        self.assertTrue(main.requires_code_workspace(request))
        with (
            patch("main.generate_model_response_with_progress", return_value=answer("代码已经放进工作区了。")) as generate,
            patch("main.persist_generated_workspace"),
            patch("main.remember_turn"),
        ):
            response = main.process_chat(main.ChatRequest(message=request, request_id="path-inside-code-request"))
        generate.assert_called()
        self.assertEqual(json.loads(response.body)["reply"], "代码已经放进工作区了。")


class ReasoningHintTests(unittest.TestCase):
    def test_maths_comparisons_counting_and_code_tracing_need_reasoning(self):
        for request in (
            "9.11 和 9.9 哪个大？",
            "单词 strawberry 里有几个字母 r？",
            "2 的 100 次方除以 7，余数是多少？",
            "1 到 100 中能被 3 或 5 整除的整数有多少个？",
            "求函数 f(x) = x³ − 3x 的最大值",
            "17×24 等于多少？",
            "C 语言里 int i = 5; printf(\"%d\", i++ + ++i); 会输出什么？",
            "x = [3, 1, 2].sort() 执行后 x 是什么？",
            "解释一下 $\\frac{a}{b}$ 怎么化简",
            "下面两段代码的时间复杂度分别是多少？\nfor (int i = 1; i < n; i *= 2)\n    for (int j = 0; j < i; j++) cnt++;",
            "这个双重循环的复杂度是多少",
            "这段代码有什么 bug？\ndef first_ge(a, x):\n    lo, hi = 0, len(a) - 1",
        ):
            with self.subTest(request=request):
                self.assertTrue(main.needs_reasoning(request))

    def test_ordinary_sentences_with_numbers_do_not(self):
        for request in (
            "你好呀",
            "我今天睡了 8 个小时",
            "今天是 2026-10-04",
            "50%的人都这么说",
            "这首歌 3 分钟",
            "这个社会问题的复杂度太高了",
            "我的方案有什么问题吗",
        ):
            with self.subTest(request=request):
                self.assertFalse(main.needs_reasoning(request))

    def test_hint_only_upgrades_non_thinking_tiers(self):
        quick = ModelConfig(
            tier="medium", label="m", provider="ollama", model_name="m", base_url="http://x",
            timeout=1, max_tokens=64, context_length=1024, temperature=0.7,
            thinking=False, auto_thinking="low",
        )
        deep = ModelConfig(
            tier="large", label="l", provider="ollama", model_name="l", base_url="http://x",
            timeout=1, max_tokens=64, context_length=1024, temperature=1.0,
            thinking="medium", auto_thinking="low",
        )
        self.assertIs(effective_thinking(quick), False)
        token = _PROVIDER_REASONING_HINT.set(True)
        try:
            self.assertEqual(effective_thinking(quick), "low")
            self.assertEqual(effective_thinking(deep), "medium")
        finally:
            _PROVIDER_REASONING_HINT.reset(token)

    def test_generation_passes_the_hint_and_announces_it(self):
        events: list[dict] = []
        adaptive = replace(main.model_router.config_for_mode("normal"), thinking=False, auto_thinking="low")
        with patch.object(main.model_router, "config_for_mode", return_value=adaptive), patch.object(main.model_router, "generate", return_value=answer("9.9 更大。")) as generate:
            with main.generation_profile("plain"):
                main.generate_model_response(
                    [{"role": "user", "content": "9.11 和 9.9 哪个大？"}], "normal", events.append
                )
        self.assertTrue(generate.call_args.kwargs.get("reasoning_hint"))
        self.assertIn("reasoning_hint", [event.get("phase") for event in events])

    def test_router_sends_the_auto_level_to_ollama(self):
        router = main.model_router
        cfg = router.config_for_mode("normal")
        adaptive = replace(cfg, thinking=False, auto_thinking="low")
        with patch.dict(router.configs, {cfg.tier: adaptive}), patch.object(
            router,
            "call_provider",
            side_effect=lambda config, *_args: (
                seen.append(effective_thinking(config)) or ProviderStreamResult(content="2")
            ),
        ):
            seen: list = []
            router.generate(
                [{"role": "user", "content": "1+1"}], str.strip, mode="normal",
                structured=False, reasoning_hint=True,
            )
        self.assertEqual(seen, ["low"])


class DatePromptTests(unittest.TestCase):
    def test_both_prompts_carry_todays_date(self):
        snapshot = main.create_prompt_snapshot("normal")
        today = datetime.now()
        expected = f"{today.year}年{today.month}月{today.day}日"
        self.assertIn(expected, snapshot.content)
        self.assertIn(expected, snapshot.answer_content)
        self.assertNotIn("{{CURRENT_DATE}}", snapshot.content + snapshot.answer_content)

    def test_date_rule_is_appended_when_a_template_has_no_slot(self):
        rule = main.current_date_rule(datetime(2026, 10, 4))
        self.assertIn("2026年10月4日（星期日）", rule)
        self.assertTrue(main._with_date_rule("模板正文", rule).endswith(rule))

    def test_template_validation_accepts_one_optional_date_slot(self):
        template = main.FALLBACK_PROMPT_TEMPLATE + "\n{{CURRENT_DATE}}"
        self.assertIsNone(main._validate_prompt_template(template))
        self.assertIn("duplicate_tokens", main._validate_prompt_template(template + "{{CURRENT_DATE}}"))


class UnverifiedSourceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.original_store = main.memory_store
        self.original_history = main.history
        self.original_mode = main.current_mode
        main.memory_store = MemoryStore(Path(self.temporary.name))
        main.history = deque()
        main.current_mode = "normal"
        self.client = TestClient(main.app)
        self.headers = api_headers(main.API_TOKEN)

    def tearDown(self):
        self.client.close()
        main.memory_store = self.original_store
        main.history = self.original_history
        main.current_mode = self.original_mode
        self.temporary.cleanup()

    def chat(self, message: str) -> dict:
        response = self.client.post("/chat", json={"message": message}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_detector_flags_cited_sources_but_not_ordinary_wording(self):
        for text in (
            "根据截至 2026 年 9 月的最新权威信息（来源：Clay 研究所官网）",
            "根据最新气象数据，今天武汉多云",
            "📌 数据来源：中国天气网、武汉市气象局实时发布",
            "据新华社报道，……",
            "我查了一下资料发现",
            "根据最新检索结果，截至现在：",
            "搜索结果显示，……",
        ):
            with self.subTest(text=text):
                self.assertTrue(main.claims_unverified_sources(text))
        for text in ("这句话的来源是《论语》。", "据说这个梗来自贴吧", "根据题意可得", "数据来源可以是数据库", "根据刚才的检索结果"):
            with self.subTest(text=text):
                self.assertFalse(main.claims_unverified_sources(text))

    def test_fabricated_sources_trigger_one_rewrite(self):
        outputs = [answer("武汉今天 25℃。数据来源：中国天气网"), answer("我没有联网，无法确认今天的天气。")]
        with (
            patch("main.handle_desktop_tool", return_value=None),
            patch("main.generate_model_response", side_effect=outputs) as generate,
        ):
            body = self.chat("今天武汉的天气怎么样")
        self.assertEqual(generate.call_count, 2)
        self.assertEqual(body["reply"], "我没有联网，无法确认今天的天气。")
        retry_messages = generate.call_args_list[1].args[0]
        self.assertIn("系统核查", retry_messages[-1]["content"])
        self.assertIn("web_search", retry_messages[-1]["content"])

    def test_rewrite_that_still_cites_sources_is_annotated(self):
        outputs = [answer("据气象局发布，明天有雨。"), answer("据气象局发布，明天有雨。")]
        with (
            patch("main.handle_desktop_tool", return_value=None),
            patch("main.generate_model_response", side_effect=outputs),
        ):
            body = self.chat("明天会下雨吗")
        self.assertIn(main.UNVERIFIED_SOURCE_NOTICE, body["reply"])

    def test_rewrite_may_choose_the_offered_search_tool(self):
        outputs = [answer("根据最新报道，……"), answer("", tool="web_search")]
        with (
            patch("main.handle_desktop_tool", return_value=None),
            patch("main.generate_model_response", side_effect=outputs),
            patch("main.execute_model_tool", return_value={"ok": True, "pass_to_model": False, "tool": "web_search", "reply": "已搜索"}) as execute,
        ):
            self.chat("千禧年难题最近有什么新进展？")
        execute.assert_called_once()
        self.assertEqual(execute.call_args.args[0], "web_search")

    def test_honest_answers_are_not_touched(self):
        with (
            patch("main.handle_desktop_tool", return_value=None),
            patch("main.generate_model_response", return_value=answer("9.9 更大。")) as generate,
        ):
            body = self.chat("9.11 和 9.9 哪个大？")
        self.assertEqual(generate.call_count, 1)
        self.assertEqual(body["reply"], "9.9 更大。")


if __name__ == "__main__":
    unittest.main()
