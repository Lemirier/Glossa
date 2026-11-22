from __future__ import annotations

import json
import unittest
from unittest.mock import patch

import requests
import main

from main import (
    PromptSnapshot,
    clean_reply,
    explicitly_allows_acknowledgement_only,
    fallback_model_output,
    fit_user_message_with_suffix,
    is_acknowledgement_only,
    is_acceptable_model_output,
    is_acceptable_output_for_request,
    is_meta_non_answer,
    requires_code_workspace,
    requires_substantive_response,
    select_native_tools,
)
from model_router import (
    MESSAGE_OVERHEAD_TOKENS,
    ModelConfig,
    ModelOutput,
    ModelRouter,
    ModelRouterError,
    empty_workspace,
    fit_messages_to_context,
    estimate_messages_tokens,
    input_token_budget,
)


def response_payload(text: str) -> str:
    return json.dumps(
        {
            "text": text,
            "emotion": "idle",
            "action": "speak",
            "intensity": 0.45,
            "duration_ms": 1200,
            "tool_name": "none",
            "tool_args": {},
            "workspace": empty_workspace(),
        },
        ensure_ascii=False,
    )


def config(tier: str, model_name: str) -> ModelConfig:
    return ModelConfig(
        tier=tier,
        label=tier,
        provider="ollama",
        model_name=model_name,
        base_url="http://127.0.0.1:11434",
        timeout=1,
        max_tokens=128,
        context_length=2048,
        temperature=0.1,
    )


def make_test_router() -> ModelRouter:
    router = ModelRouter()
    router.configs = {
        "large": config("large", "large-test"),
        "medium": config("medium", "medium-test"),
    }
    router.default_mode = "medium"
    router.serious_mode = "large"
    router.fallback_order = ["large", "medium"]
    return router


class ResponseQualityTests(unittest.TestCase):
    def test_application_does_not_silently_cut_complete_long_reply(self):
        # Keep the sample above the former 12k application clamp without also
        # making it an intentional model-output loop (which the separate
        # trailing-repetition guard is supposed to collapse).
        reply = "".join(f"第{index:04d}项结果保持完整。" for index in range(1500))
        self.assertGreater(len(reply), 12_000)
        self.assertEqual(clean_reply(reply), reply)

    def test_suffix_aware_context_fit_keeps_safety_tail_within_budget(self):
        snapshot = PromptSnapshot(
            mode="normal",
            content="ROUTE SYSTEM",
            answer_content="ANSWER SYSTEM",
        )
        suffix = "\n--- SAFE DATA END ---\n本阶段没有工具可用。"
        fitted, truncated = fit_user_message_with_suffix(
            "USER-REQUEST-START\n" + ("资料正文" * 30000),
            suffix,
            "normal",
            snapshot,
            answer_only=True,
        )
        cfg = main.model_router.config_for_mode("normal")

        self.assertTrue(truncated)
        self.assertTrue(fitted.endswith(suffix))
        self.assertIn("USER-REQUEST-START", fitted)
        total = estimate_messages_tokens(
            [
                {"role": "system", "content": snapshot.answer_content},
                {"role": "user", "content": fitted},
            ]
        )
        self.assertLessEqual(total, input_token_budget(cfg) + MESSAGE_OVERHEAD_TOKENS)

    @staticmethod
    def tool_names(request: str) -> set[str]:
        return {item["function"]["name"] for item in select_native_tools(request)}

    def test_ordinary_conversation_still_offers_tools(self):
        self.assertIn("web_search", self.tool_names("傅里叶变换在数学上意味着什么？"))
        self.assertIn("file_read", self.tool_names("搜索算法是什么？"))

    def test_tool_words_without_an_action_still_offer_tools(self):
        requests = (
            "窗口函数是什么？",
            "截图技术是什么？",
            "网上为什么有人这么说？",
            "请分析界面设计原理",
            "网上搜索技术是什么？",
            "文件搜索算法是什么？",
            "目录结构是什么意思？",
            "工作区隔离是什么？",
        )

        for request in requests:
            with self.subTest(request=request):
                self.assertIn("file_read", self.tool_names(request))

    def test_only_relevant_native_tools_are_exposed(self):
        self.assertIn("web_search", self.tool_names("请联网搜索一下最新的 Python 发布信息"))
        self.assertIn("web_search", self.tool_names("搜一下今天上海的天气"))
        self.assertIn("screen_context", self.tool_names("看看我现在屏幕上的报错"))
        self.assertTrue({"file_read", "directory_list"} <= self.tool_names(r"请读取 C:\notes.txt 并分析"))
        self.assertNotIn("workspace_delete", self.tool_names("删除 Glossa 工作区文件"))

    def test_screen_and_file_tools_stay_available(self):
        self.assertIn("screen_context", self.tool_names("看看这个报错是什么意思"))
        self.assertIn("file_search", self.tool_names("搜索一下本地文件"))

    def test_explicit_capability_denials_expose_no_matching_tool(self):
        cases = (
            ("不要联网搜索，只用已有知识回答", "web_search"),
            (r"别读取 C:\notes.txt，只解释路径格式", "file_read"),
            (r"不要对 C:\notes.txt 进行读取", "file_read"),
            ("无需找文件，给我一个命名建议", "file_search"),
            (r"禁止列出 C:\Temp 目录", "directory_list"),
            (r"不要把 C:\Temp 目录列出来", "directory_list"),
            ("不要列出 Glossa 工作区文件", "workspace_list"),
            ("别读取 Glossa 工作区文件", "workspace_read"),
            ("无需修改 Glossa 工作区文件", "workspace_write"),
            ("禁止在 Glossa 工作区创建目录", "workspace_mkdir"),
            ("不要移动 Glossa 工作区文件", "workspace_move"),
            ("别删除 Glossa 工作区文件", "workspace_delete"),
            ("不要在 Glossa 工作区列出文件", "workspace_list"),
            ("别在 Glossa 工作区查看文件", "workspace_read"),
            ("无需在 Glossa 工作区修改文件", "workspace_write"),
            ("禁止在 Glossa 工作区移动文件", "workspace_move"),
            ("不要在 Glossa 工作区删除文件", "workspace_delete"),
        )

        for request, denied in cases:
            with self.subTest(request=request):
                self.assertNotIn(denied, self.tool_names(request))

    def test_explicit_screen_denial_removes_screen_capabilities(self):
        names = self.tool_names("不要看我的屏幕，只解释一下截图技术")
        self.assertNotIn("screen_context", names)

    def test_generation_profiles_separate_plain_tools_and_workspace(self):
        output = ModelOutput(text="ok", workspace=empty_workspace())
        messages = [{"role": "user", "content": "测试"}]

        with patch.object(main.model_router, "generate", return_value=output) as generate:
            with main.generation_profile("plain"):
                main.generate_model_response(messages, "normal", validation_request="普通闲聊")
            plain_kwargs = generate.call_args.kwargs
            self.assertFalse(plain_kwargs["structured"])
            self.assertIsNone(plain_kwargs["tools"])

            with main.generation_profile("native"):
                main.generate_model_response(messages, "normal", validation_request="看看我的屏幕")
            native_kwargs = generate.call_args.kwargs
            self.assertFalse(native_kwargs["structured"])
            self.assertIn(
                "screen_context",
                {item["function"]["name"] for item in native_kwargs["tools"]},
            )

            with main.generation_profile("workspace"):
                main.generate_model_response(
                    messages,
                    "serious",
                    validation_request="请写一个 demo.py 文件",
                )
            workspace_kwargs = generate.call_args.kwargs
            self.assertTrue(workspace_kwargs["structured"])
            self.assertEqual(workspace_kwargs["response_schema"], main.WORKSPACE_RESPONSE_SCHEMA)
            self.assertIsNone(workspace_kwargs["tools"])

    def test_long_request_rejects_acknowledgement_only_answer(self):
        request = "\u8bf7\u5b8c\u6574\u5206\u6790\u8fd9\u4e2a\u590d\u6742\u4efb\u52a1\uff0c\u5217\u51fa\u539f\u56e0\u3001\u65b9\u6848\u3001\u98ce\u9669\u548c\u6d4b\u8bd5\u6b65\u9aa4\uff0c" * 3
        output = ModelOutput(text="\u597d\u7684\u3002", workspace=empty_workspace())

        self.assertTrue(is_acknowledgement_only(output.text))
        self.assertTrue(requires_substantive_response(request))
        self.assertFalse(is_acceptable_output_for_request(output, request))

    def test_explicit_acknowledgement_request_is_allowed(self):
        request = "\u53ea\u56de\u590d\u201c\u597d\u7684\u201d"
        output = ModelOutput(text="\u597d\u7684\u3002", workspace=empty_workspace())

        self.assertTrue(explicitly_allows_acknowledgement_only(request))
        self.assertFalse(requires_substantive_response(request))
        self.assertTrue(is_acceptable_output_for_request(output, request))

    def test_short_preference_update_can_still_be_acknowledged(self):
        request = "\u4ee5\u540e\u56de\u7b54\u7b80\u77ed\u4e00\u70b9"
        output = ModelOutput(text="\u597d\u7684\u3002", workspace=empty_workspace())

        self.assertFalse(requires_substantive_response(request))
        self.assertTrue(is_acceptable_output_for_request(output, request))

    def test_question_rejects_acknowledgement_only_answer(self):
        request = "Fourier \u53d8\u6362\u662f\u4ec0\u4e48\uff1f"
        output = ModelOutput(text="\u6536\u5230\u3002", workspace=empty_workspace())

        self.assertTrue(requires_substantive_response(request))
        self.assertFalse(is_acceptable_output_for_request(output, request))

    def test_short_chinese_requests_reject_acknowledgement_only_answer(self):
        output = ModelOutput(text="好的。", workspace=empty_workspace())
        requests = (
            "这是真的吗",
            "这啥意思",
            "现在该不该改",
            "要不要继续",
            "这是不是坏了",
            "回答这个问题",
            "概括一下",
            "说明原因",
            "请简要说明原因",
        )

        for request in requests:
            with self.subTest(request=request):
                self.assertTrue(requires_substantive_response(request))
                self.assertFalse(is_acceptable_output_for_request(output, request))

    def test_tool_decision_is_allowed_even_when_text_is_acknowledgement(self):
        request = "\u4f60\u770b\u6211\u73b0\u5728\u5c4f\u5e55\u4e0a\u662f\u4ec0\u4e48\uff1f"
        output = ModelOutput(text="\u597d\u7684\u3002", tool_name="screen_context")

        self.assertTrue(is_acceptable_output_for_request(output, request))

    def test_detects_the_observed_progress_placeholder(self):
        self.assertTrue(
            is_meta_non_answer("我正在分析这个问题，并且试图找到最合适的表达方式来回答你。")
        )

    def test_detects_short_thinking_only_placeholder(self):
        self.assertTrue(is_meta_non_answer("让我先思考一下这个问题。"))

    def test_detects_task_recap_followed_by_compliance_promise(self):
        self.assertTrue(
            is_meta_non_answer(
                "你让我一次性完成一个复杂的任务，并且还要求我以特定的格式输出。"
                "现在我得按照你的要求来。"
            )
        )

    def test_task_recap_with_actual_answer_is_not_rejected(self):
        self.assertFalse(
            is_meta_non_answer(
                "你要求我比较两个方案。结论是第二个方案更稳，因为它保留了现有接口。"
            )
        )
        self.assertFalse(is_meta_non_answer("你希望我以后回答简短，我会按这个要求来。"))

    def test_does_not_reject_an_actual_analysis(self):
        self.assertFalse(
            is_meta_non_answer("分析结果是：端口 8765 已被占用，结束旧进程后重启即可。")
        )
        self.assertFalse(
            is_meta_non_answer("我分析了两种方案，第二种更稳，因为它保留了现有接口。")
        )

    def test_tool_decision_is_not_rejected_for_empty_text(self):
        output = ModelOutput(text="", tool_name="screen_context")
        self.assertTrue(is_acceptable_model_output(output))

    def test_empty_answer_without_tool_or_workspace_is_rejected(self):
        output = ModelOutput(text="", tool_name="none", workspace=empty_workspace())
        self.assertFalse(is_acceptable_model_output(output))

    def test_explicit_code_delivery_requires_workspace_payload(self):
        request = "请直接写一个 Python 文件 test.py，把完整代码放进代码工作区。"
        plain = ModelOutput(text="def add(a, b): return a + b", workspace=empty_workspace())
        code = ModelOutput(
            text="写好了。",
            workspace={
                "kind": "code",
                "title": "test.py",
                "language": "python",
                "content": "def add(a, b):\n    return a + b",
            },
        )

        self.assertTrue(requires_code_workspace(request))
        self.assertFalse(is_acceptable_output_for_request(plain, request))
        self.assertTrue(is_acceptable_output_for_request(code, request))

    def test_technology_first_code_delivery_requires_workspace(self):
        requests = (
            "用python作为后端写一个贪吃蛇游戏",
            "帮我写一个 Python 贪吃蛇游戏",
            "请使用 JavaScript 实现一个待办应用",
            "基于 Pygame 开发贪吃蛇",
        )
        for request in requests:
            with self.subTest(request=request):
                self.assertTrue(requires_code_workspace(request))

        discussions = (
            "解释一下用 Python 写游戏的基本思路",
            "比较 Python 和 Java 哪个更适合开发游戏",
            "我正在用 Python 写游戏，帮我分析这个报错",
        )
        for request in discussions:
            with self.subTest(request=request):
                self.assertFalse(requires_code_workspace(request))

    def test_plain_c_requests_reach_the_workspace_without_catching_c_words(self):
        for request in (
            "用C语言写一个链表",
            "C语言实现快速排序",
            "用 C 写一个函数 reverse_words",
            "用c写一个冒泡排序",
            "C 实现一个栈",
            "用C#写个控制台程序",
        ):
            with self.subTest(request=request):
                self.assertTrue(requires_code_workspace(request))
        for request in (
            "C盘满了怎么清理",
            "写一篇关于C罗的文章",
            "写一个 Plan C 的故事",
            "解释一下 C 语言的指针",
            "写一篇Google的介绍",
        ):
            with self.subTest(request=request):
                self.assertFalse(requires_code_workspace(request))

    def test_writing_requests_stay_prose_even_when_they_mention_code_words(self):
        # Ten of these went to the code workspace in the October 2026 writing
        # review because 类/项目/程序/Python appeared somewhere after "写".
        for request in (
            "写一篇 300 字左右的短文，谈谈人类为什么需要独处。",
            "写一首关于另类青春的诗",
            "写一个关于外星人的科幻故事，主角是程序员",
            "写一份社团招新的策划，包括项目分工",
            "写一段 Python 学习心得",
            "写一封给导师的邮件，说明我的项目进度",
            "写一个故事：主角在类脑实验室工作",
            "写一篇作文，题目是《分类》",
            "写一篇讲 Python 装饰器的文章，附上示例代码",
        ):
            with self.subTest(request=request):
                self.assertFalse(requires_code_workspace(request))
        for request in (
            "写一个生成日记的程序",
            "写一个 Python 脚本生成报告",
            "写一个发送消息的函数",
            "写一个邮件模板的 HTML",
            "写一个学生类",
            "把这首诗放进代码工作区",
        ):
            with self.subTest(request=request):
                self.assertTrue(requires_code_workspace(request))

    def test_reported_snake_request_enters_workspace_generation_profile(self):
        request = "用python作为后端写一个贪吃蛇游戏"
        workspace = {
            "kind": "code",
            "title": "snake_game.py",
            "language": "python",
            "content": "print('snake')",
        }
        observed_profiles: list[str] = []

        def generate(*_args, **_kwargs):
            observed_profiles.append(main._GENERATION_PROFILE.get())
            return ModelOutput(text="代码已经放进工作区了。", workspace=dict(workspace))

        with (
            patch("main.generate_model_response_with_progress", side_effect=generate),
            patch("main.persist_generated_workspace", return_value=None) as persist,
            patch("main.remember_turn"),
        ):
            response = main.process_chat(
                main.ChatRequest(message=request, request_id="snake-workspace-regression")
            )

        payload = json.loads(response.body)
        self.assertEqual(observed_profiles, ["workspace"])
        persist.assert_called_once()
        self.assertEqual(payload["workspace"], workspace)

    def test_code_delivery_rejects_incomplete_workspace_write_tool(self):
        request = "请写一个 Python 文件 test.py。"
        incomplete = ModelOutput(
            text="",
            tool_name="workspace_write",
            tool_args={"area": "code", "path": "", "content": ""},
        )
        complete = ModelOutput(
            text="",
            tool_name="workspace_write",
            tool_args={"area": "code", "path": "test.py", "content": "print('ok')"},
        )

        self.assertFalse(is_acceptable_output_for_request(incomplete, request))
        self.assertTrue(is_acceptable_output_for_request(complete, request))

    def test_code_discussion_and_negation_do_not_require_workspace(self):
        self.assertFalse(requires_code_workspace("解释一下 Python 函数是什么。"))
        self.assertFalse(requires_code_workspace("不要生成代码，只讨论设计。"))
        self.assertFalse(requires_code_workspace("为什么这个脚本会报错？"))

    def test_same_model_retries_once_after_quality_rejection(self):
        router = make_test_router()
        bad = response_payload("我正在分析这个问题，稍后回答你。")
        good = response_payload("这句话没有实际回答；问题在于模型输出了过程占位语。")

        with patch.object(router, "call_provider", side_effect=[bad, good]) as call:
            output = router.generate(
                messages=[{"role": "user", "content": "这是什么回答？"}],
                normalize_text=str.strip,
                mode="serious",
                output_validator=is_acceptable_model_output,
                quality_retry_instruction="直接回答原问题。",
            )

        self.assertEqual(call.call_count, 2)
        self.assertEqual(output.text, "这句话没有实际回答；问题在于模型输出了过程占位语。")
        self.assertEqual([item["status"] for item in output.attempts], ["rejected", "ok"])
        self.assertIsNone(output.fallback_from)

    def test_quality_retry_keeps_original_request_under_context_pressure(self):
        router = make_test_router()
        original = "ORIGINAL-START\n" + ("中间资料" * 4000) + "\nFINAL-DO-NOT-LOSE"
        bad = response_payload("我正在分析这个问题，稍后回答你。")
        good = response_payload("已保留原始请求末尾。")
        fitted_attempts: list[list[dict[str, str]]] = []

        def provider(cfg, messages, _keep_alive):
            fitted_attempts.append(fit_messages_to_context(messages, cfg))
            return bad if len(fitted_attempts) == 1 else good

        with patch.object(router, "call_provider", side_effect=provider):
            output = router.generate(
                messages=[{"role": "user", "content": original}],
                normalize_text=str.strip,
                mode="serious",
                output_validator=is_acceptable_model_output,
                quality_retry_instruction="直接回答原问题。",
            )

        self.assertEqual(output.text, "已保留原始请求末尾。")
        retry_content = fitted_attempts[1][-1]["content"]
        self.assertIn("ORIGINAL-START", retry_content)
        self.assertIn("FINAL-DO-NOT-LOSE", retry_content)
        self.assertIn("系统完整性重试要求", retry_content)

    def test_quality_retry_keeps_a_tool_transcript(self):
        router = make_test_router()
        bad = response_payload("我正在分析这个问题，稍后回答你。")
        good = response_payload("核对后的答案。")
        seen: list[list[dict]] = []

        def provider(_cfg, messages, _keep_alive):
            seen.append(messages)
            return bad if len(seen) == 1 else good

        messages = [
            {"role": "user", "content": "ORIGINAL-REQUEST"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": {"name": "file_read", "arguments": {"path": "a.txt"}}}],
            },
            {"role": "tool", "tool_name": "file_read", "content": "FILE-BODY"},
        ]
        with patch.object(router, "call_provider", side_effect=provider):
            output = router.generate(
                messages=messages,
                normalize_text=str.strip,
                mode="serious",
                output_validator=is_acceptable_model_output,
                quality_retry_instruction="直接回答原问题。",
            )

        self.assertEqual(output.text, "核对后的答案。")
        retry = seen[1]
        self.assertEqual(retry[0]["content"], "ORIGINAL-REQUEST")
        self.assertEqual(retry[2]["role"], "tool")
        self.assertIn("FILE-BODY", retry[2]["content"])
        self.assertEqual(retry[-1]["role"], "user")
        self.assertIn("系统完整性重试要求", retry[-1]["content"])

    def test_repeated_rejection_falls_back_to_next_model(self):
        router = make_test_router()
        bad = response_payload("我正在思考如何回答你。")
        good = response_payload("32B 连续空转后，已由 14B 给出实际答案。")

        with patch.object(router, "call_provider", side_effect=[bad, bad, good]):
            output = router.generate(
                messages=[{"role": "user", "content": "给出答案。"}],
                normalize_text=str.strip,
                mode="serious",
                output_validator=is_acceptable_model_output,
                quality_retry_instruction="直接回答原问题。",
            )

        self.assertEqual(output.model_name, "medium-test")
        self.assertEqual(output.fallback_from, "large-test")
        self.assertEqual(
            [item["status"] for item in output.attempts],
            ["rejected", "rejected", "ok"],
        )

    def test_connection_failure_has_specific_error_code_and_copy(self):
        router = make_test_router()
        with patch.object(router, "call_provider", side_effect=requests.ConnectionError("offline")):
            with self.assertRaises(ModelRouterError) as raised:
                router.generate(
                    messages=[{"role": "user", "content": "给出答案。"}],
                    normalize_text=str.strip,
                    mode="normal",
                )

        self.assertEqual(raised.exception.code, "provider_unreachable")
        self.assertEqual(
            [item["tier"] for item in raised.exception.attempts],
            ["medium", "large"],
        )
        output = fallback_model_output(raised.exception, "normal")
        self.assertIn("连不上 Ollama", output.text)
        self.assertNotIn("检查 Ollama 和模型名", output.text)

    def test_quality_failure_copy_does_not_claim_connection_failure(self):
        error = ModelRouterError("quality", code="response_quality")
        output = fallback_model_output(error, "normal")

        self.assertIn("两轮输出", output.text)
        self.assertNotIn("连不上", output.text)


if __name__ == "__main__":
    unittest.main()
