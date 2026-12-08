"""Trusted entry point copied to the disposable Python runtime alongside case.json."""
import ast
import json
import os
from pathlib import Path
import sys


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    case = json.loads(Path(__file__).with_name("case.json").read_text(encoding="utf-8"))
    passed = []

    class RecordAssertions(ast.NodeTransformer):
        def visit_Assert(self, node):
            # Keep literal-only assertions executable (assert False still fails),
            # but they provide no evidence about project code or its output.
            if not any(isinstance(part, (ast.Name, ast.Call, ast.Attribute)) for part in ast.walk(node.test)):
                return node
            expression = ast.unparse(node.test)[:160]
            record = ast.Expr(ast.Call(ast.Name("_glossa_passed", ast.Load()), [ast.Constant(expression)], []))
            return [node, ast.copy_location(record, node)]

    tree = ast.fix_missing_locations(RecordAssertions().visit(ast.parse(case["script"])))
    sys.path.insert(0, os.getcwd())
    # The native runner provisions this empty directory for this invocation.
    test_tmp = Path(__file__).resolve().parent.parent / "scratch"
    try:
        exec(compile(tree, "<workspace_test>", "exec"),
             {"__name__": "__main__", "__file__": os.path.abspath("workspace_test.py"),
              "TEST_TMP": test_tmp,
              "_glossa_passed": lambda expr: passed.append(expr) if len(passed) < 32 else None})
    except PermissionError as exc:
        if exc.filename and (Path(exc.filename).absolute().is_relative_to(Path.cwd())
                             or Path(exc.filename).absolute().is_relative_to(test_tmp)):
            exc.add_note("测试副本内创建或访问文件被拒绝。TEST_TMP 是本次已建的独立目录；"
                         "可直接在其中写测试文件或打开 SQLite，子目录用 (TEST_TMP / 'data').mkdir()。")
        raise
    if not passed:
        raise AssertionError("没有取得针对实际结果的断言。请检查项目的返回值、文件内容或测试套件的运行结果。")
    print("\n" + case["marker"] + json.dumps(passed, ensure_ascii=False))


if __name__ == "__main__":
    main()
