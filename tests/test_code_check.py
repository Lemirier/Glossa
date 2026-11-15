"""Static self-check of generated workspace code (nothing is executed)."""

from __future__ import annotations

import tempfile
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import code_check
import main
from api_auth import api_headers
from memory_store import MemoryStore
from model_router import ModelOutput, empty_workspace


# Trimmed from the calc() Glossa wrote during the October 2026 code review:
# the nested functions assign ``i`` without ``nonlocal``, so every operator
# raised UnboundLocalError although the parsing logic itself was right.
BROKEN_CALC = '''def calc(s: str) -> int:
    i = 0
    n = len(s)

    def peek() -> str:
        return s[i] if i < n else ''

    def number() -> int:
        nonlocal i
        start = i
        while i < n and s[i].isdigit():
            i += 1
        return int(s[start:i])

    def expr() -> int:
        val = number()
        while peek() == '+':
            i += 1
            val += number()
        return val

    return expr()
'''
FIXED_CALC = BROKEN_CALC.replace("    def expr() -> int:\n", "    def expr() -> int:\n        nonlocal i\n")


def code_answer(code: str, language: str = "python", text: str = "代码已经放进工作区了。") -> ModelOutput:
    return ModelOutput(
        text=text,
        emotion="happy",
        action="spark",
        mode="normal",
        model_tier="medium",
        model_name="mock-medium",
        provider="ollama",
        tool_name="none",
        workspace={
            "kind": "code",
            "title": "calc 表达式求值",
            "language": language,
            "content": code,
            "relative_path": "calc.py",
        },
    )


class PythonCheckTests(unittest.TestCase):
    def test_missing_nonlocal_is_reported_with_its_line(self):
        result = code_check.check_python(BROKEN_CALC)
        self.assertFalse(result.ok)
        self.assertEqual(result.checker, "pyflakes")
        self.assertIn("第 18 行", result.problems[0])
        self.assertIn("referenced before assignment", result.problems[0])

    def test_fixed_code_and_untidy_code_pass(self):
        self.assertTrue(code_check.check_python(FIXED_CALC).ok)
        # Unused imports and variables are style, not bugs.
        self.assertTrue(code_check.check_python("import os\n\ndef f():\n    unused = 1\n    return 2\n").ok)

    def test_syntax_errors_are_reported(self):
        result = code_check.check_python("def f(:\n    return 1\n")
        self.assertFalse(result.ok)
        self.assertIn("第 1 行", result.problems[0])
        self.assertIn("语法错误", result.problems[0])

    def test_undefined_names_are_reported(self):
        result = code_check.check_python("def area(r):\n    return math.pi * r * r\n")
        self.assertIn("undefined name 'math'", result.problems[0])

    def test_only_code_workspaces_in_known_languages_are_checked(self):
        self.assertIsNone(code_check.check_workspace_code(empty_workspace()))
        self.assertIsNone(
            code_check.check_workspace_code({"kind": "code", "language": "rust", "content": "fn main() {}"})
        )
        by_extension = {"kind": "code", "language": "", "content": "x = (", "relative_path": "a.py"}
        self.assertFalse(code_check.check_workspace_code(by_extension).ok)


class CompilerOutputTests(unittest.TestCase):
    def test_errors_and_bug_warnings_are_kept_and_style_warnings_dropped(self):
        stderr = "\n".join(
            [
                "glossa_code.c: In function 'f':",
                "glossa_code.c:4:12: warning: unused variable 'x' [-Wunused-variable]",
                "glossa_code.c:7:5: warning: implicit declaration of function 'strlen' [-Wimplicit-function-declaration]",
                r"C:\Temp\glossa-check-1\glossa_code.c:9:1: warning: control reaches end of non-void function [-Wreturn-type]",
                "glossa_code.c:12:9: error: expected ';' before 'return'",
                "glossa_code.c:12:9: note: some note",
                "other.h:1:1: error: not ours",
            ]
        )
        problems = code_check.parse_compiler_output(stderr, "glossa_code.c")
        self.assertEqual(
            problems,
            [
                "第 7 行：警告 implicit declaration of function 'strlen'",
                "第 9 行：警告 control reaches end of non-void function",
                "第 12 行：错误 expected ';' before 'return'",
            ],
        )

    @unittest.skipIf(code_check.find_c_compiler() is None, "no C compiler on this machine")
    def test_real_compiler_flags_a_missing_return_but_not_valid_code(self):
        broken = "int twice(int x) {\n    if (x > 0) return x * 2;\n}\n"
        result = code_check.check_c_family(broken, "c")
        self.assertFalse(result.ok)
        self.assertIn("第 3 行", result.problems[0])
        valid = "#include <string.h>\nsize_t n(const char *s) { return strlen(s); }\n"
        self.assertTrue(code_check.check_c_family(valid, "c").ok)


class SelfCheckFlowTests(unittest.TestCase):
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

    def ask(self, outputs):
        with (
            patch("main.handle_desktop_tool", return_value=None),
            patch("main.generate_model_response", side_effect=outputs) as generate,
            patch("main.persist_model_workspace", return_value=None) as persist,
        ):
            response = self.client.post(
                "/chat",
                json={"message": "用 Python 写一个函数 calc(s) 计算加法表达式"},
                headers=self.headers,
            )
        self.assertEqual(response.status_code, 200)
        return response.json(), generate, persist

    def test_broken_code_gets_one_repair_and_the_fix_is_saved(self):
        body, generate, persist = self.ask(
            [code_answer(BROKEN_CALC), code_answer(FIXED_CALC, text="补上了 nonlocal。")]
        )
        self.assertEqual(generate.call_count, 2)
        repair_prompt = generate.call_args_list[1].args[0][-1]["content"]
        self.assertIn("系统自检", repair_prompt)
        self.assertIn("referenced before assignment", repair_prompt)
        self.assertIn(BROKEN_CALC.strip(), repair_prompt)
        saved = persist.call_args.args[0]
        self.assertEqual(saved["content"], FIXED_CALC)
        self.assertEqual(saved["relative_path"], "calc.py")
        self.assertIn("已自动修正一次", body["reply"])

    def test_a_repair_that_does_not_help_keeps_the_original_and_says_so(self):
        body, generate, persist = self.ask([code_answer(BROKEN_CALC), code_answer(BROKEN_CALC)])
        self.assertEqual(generate.call_count, 2)
        self.assertEqual(persist.call_args.args[0]["content"], BROKEN_CALC)
        self.assertIn("静态检查仍提示", body["reply"])
        self.assertIn("第 18 行", body["reply"])

    def test_clean_code_is_not_regenerated(self):
        body, generate, persist = self.ask([code_answer(FIXED_CALC)])
        self.assertEqual(generate.call_count, 1)
        self.assertNotIn("静态检查", body["reply"])
        self.assertEqual(persist.call_args.args[0]["content"], FIXED_CALC)


if __name__ == "__main__":
    unittest.main()
