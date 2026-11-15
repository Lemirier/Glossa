"""Static self-check for code Glossa writes into her workspace.

Nothing here runs the generated program.  Python is parsed (``compile`` +
pyflakes, both AST-only); C and C++ are compiled to a throw-away object file
with a local compiler when one is installed, never linked or executed.  The
result is a short list of problems the model gets one chance to fix.
"""

from __future__ import annotations

import ast
import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from app_logging import get_logger


LOGGER = get_logger(__name__)

MAX_REPORTED_PROBLEMS = 6
COMPILER_TIMEOUT_SECONDS = 15
COMPILER_ENV = "GLOSSA_C_COMPILER"

PYTHON_LANGUAGES = {"python", "py"}
C_LANGUAGES = {"c"}
CPP_LANGUAGES = {"cpp", "c++", "cxx", "cc"}
EXTENSION_LANGUAGE = {
    ".py": "python",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
}

# pyflakes messages that mean the program is wrong, not merely untidy.
# Unused imports/variables and style findings are deliberately left out.
PYFLAKES_ERRORS = frozenset(
    {
        "UndefinedName",
        "UndefinedLocal",
        "UndefinedExport",
        "DuplicateArgument",
        "ReturnOutsideFunction",
        "YieldOutsideFunction",
        "ContinueOutsideLoop",
        "BreakOutsideLoop",
        "DefaultExceptNotLast",
        "TwoStarredExpressions",
        "TooManyExpressionsInStarredAssignment",
        "ForwardAnnotationSyntaxError",
        "RaiseNotImplemented",
        "InvalidPrintSyntax",
    }
)

# Compiler warnings that point at real bugs (wrong output, crashes, UB).
C_BUG_WARNINGS = frozenset(
    {
        "-Wreturn-type",
        "-Wuninitialized",
        "-Wmaybe-uninitialized",
        "-Wsometimes-uninitialized",
        "-Wformat",
        "-Wformat=",
        "-Wformat-extra-args",
        "-Wformat-overflow=",
        "-Wimplicit-function-declaration",
        "-Wincompatible-pointer-types",
        "-Wint-conversion",
        "-Warray-bounds",
        "-Warray-bounds=",
        "-Wsizeof-pointer-memaccess",
        "-Wsizeof-array-argument",
        "-Wreturn-local-addr",
        "-Wreturn-stack-address",
        "-Wdangling-pointer=",
        "-Wuse-after-free=",
        "-Wfree-nonheap-object",
        "-Wsequence-point",
        "-Wunsequenced",
        "-Wstringop-overflow=",
        "-Wdiv-by-zero",
    }
)
_COMPILER_LINE = re.compile(
    r"^(?P<file>.*?):(?P<line>\d+):(?:\d+:)?\s*(?P<kind>error|fatal error|warning):\s*(?P<message>.*?)"
    r"(?:\s*\[(?P<flag>-W[^\]]+)\])?$"
)

WINDOWS_COMPILER_GLOBS = (
    r"C:\Program Files\JetBrains\CLion*\bin\mingw\bin\gcc.exe",
    r"C:\msys64\ucrt64\bin\gcc.exe",
    r"C:\msys64\mingw64\bin\gcc.exe",
    r"C:\MinGW\bin\gcc.exe",
    r"C:\Program Files\LLVM\bin\clang.exe",
)


@dataclass(frozen=True)
class CodeCheckResult:
    language: str
    checker: str
    problems: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.problems


def workspace_language(workspace: dict) -> str:
    language = str(workspace.get("language") or "").strip().lower()
    if language in PYTHON_LANGUAGES:
        return "python"
    if language in C_LANGUAGES:
        return "c"
    if language in CPP_LANGUAGES:
        return "cpp"
    suffix = Path(str(workspace.get("relative_path") or "")).suffix.lower()
    return EXTENSION_LANGUAGE.get(suffix, language)


def check_workspace_code(workspace: dict | None) -> CodeCheckResult | None:
    """Check one generated code workspace; ``None`` when no checker applies."""

    value = workspace if isinstance(workspace, dict) else {}
    if value.get("kind") != "code":
        return None
    content = value.get("content")
    if not isinstance(content, str) or not content.strip():
        return None
    language = workspace_language(value)
    try:
        if language == "python":
            return check_python(content)
        if language in {"c", "cpp"}:
            return check_c_family(content, language)
    except Exception as exc:  # a checker bug must never block the answer
        LOGGER.warning("code_check_failed language=%s error=%s", language, exc.__class__.__name__)
    return None


def check_python(content: str) -> CodeCheckResult:
    try:
        tree = ast.parse(content, filename="glossa_code.py")
        compile(tree, "glossa_code.py", "exec")
    except SyntaxError as exc:
        line = f"第 {exc.lineno} 行：" if exc.lineno else ""
        return CodeCheckResult("python", "compile", (f"{line}语法错误 {exc.msg}",))

    try:
        from pyflakes import checker as pyflakes_checker
    except ImportError:
        return CodeCheckResult("python", "compile", ())

    findings = pyflakes_checker.Checker(tree, filename="glossa_code.py")
    problems = []
    for message in sorted(findings.messages, key=lambda item: item.lineno):
        if message.__class__.__name__ not in PYFLAKES_ERRORS:
            continue
        text = message.message % message.message_args
        problems.append(f"第 {message.lineno} 行：{text}")
    return CodeCheckResult("python", "pyflakes", tuple(problems[:MAX_REPORTED_PROBLEMS]))


@lru_cache(maxsize=1)
def find_c_compiler() -> str | None:
    configured = os.getenv(COMPILER_ENV, "").strip()
    if configured and Path(configured).is_file():
        return configured
    for name in ("gcc", "clang", "cc"):
        found = shutil.which(name)
        if found:
            return found
    if sys.platform == "win32":
        for pattern in WINDOWS_COMPILER_GLOBS:
            matches = sorted(glob.glob(pattern), reverse=True)
            if matches:
                return matches[0]
    return None


def check_c_family(content: str, language: str) -> CodeCheckResult | None:
    compiler = find_c_compiler()
    if compiler is None:
        return None
    source_language = "c++" if language == "cpp" else "c"
    standard = "-std=c++17" if language == "cpp" else "-std=c11"
    suffix = ".cpp" if language == "cpp" else ".c"
    from temporary_session import privacy_active
    if privacy_active():
        env = dict(os.environ)
        env["PATH"] = str(Path(compiler).parent) + os.pathsep + env.get("PATH", "")
        env.update(LANG="C", LC_ALL="C")
        try:
            completed = subprocess.run(
                [compiler, "-x", source_language, standard, "-Wall", "-fdiagnostics-color=never", "-fsyntax-only", "-"],
                input=content, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=COMPILER_TIMEOUT_SECONDS, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        problems = parse_compiler_output(completed.stderr, "<stdin>")
        if completed.returncode and not problems:
            problems = ["语法检查失败（编译器没有给出可定位的错误行）"]
        return CodeCheckResult(language, Path(compiler).stem, tuple(problems[:MAX_REPORTED_PROBLEMS]))
    with tempfile.TemporaryDirectory(prefix="glossa-check-") as directory:
        source = Path(directory) / f"glossa_code{suffix}"
        source.write_text(content, encoding="utf-8")
        command = [
            compiler,
            "-x",
            source_language,
            standard,
            "-O1",
            "-Wall",
            "-fdiagnostics-color=never",
            "-c",
            source.name,
            "-o",
            "glossa_code.o",
        ]
        env = dict(os.environ)
        # MinGW's cc1 needs the DLLs that sit next to gcc.exe, and English
        # diagnostics keep the "error:"/"warning:" parsing below stable.
        env["PATH"] = str(Path(compiler).parent) + os.pathsep + env.get("PATH", "")
        env["LANG"] = "C"
        env["LC_ALL"] = "C"
        try:
            completed = subprocess.run(
                command,
                cwd=directory,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=COMPILER_TIMEOUT_SECONDS,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            LOGGER.warning("code_check_compiler_unavailable error=%s", exc.__class__.__name__)
            return None
    problems = parse_compiler_output(completed.stderr, source.name)
    if completed.returncode != 0 and not problems:
        problems = ["编译失败（编译器没有给出可定位的错误行）"]
    checker = Path(compiler).stem
    return CodeCheckResult(language, checker, tuple(problems[:MAX_REPORTED_PROBLEMS]))


def parse_compiler_output(stderr: str, source_name: str) -> list[str]:
    problems: list[str] = []
    for raw in (stderr or "").splitlines():
        match = _COMPILER_LINE.match(raw.strip())
        if not match or not match.group("file").endswith(source_name):
            continue
        kind = match.group("kind")
        flag = match.group("flag") or ""
        if kind == "warning" and flag not in C_BUG_WARNINGS:
            continue
        label = "错误" if kind != "warning" else "警告"
        problem = f"第 {match.group('line')} 行：{label} {match.group('message').strip()}"
        if problem not in problems:
            problems.append(problem)
    return problems


def repair_instruction(result: CodeCheckResult, code: str, language: str) -> str:
    listed = "\n".join(f"- {problem}" for problem in result.problems)
    fence = "python" if language == "python" else ("cpp" if language == "cpp" else "c")
    return (
        "【系统自检，不是用户说的话】你刚才交付的代码没有运行过，但静态检查"
        f"（{result.checker}）已经发现下面的问题：\n{listed}\n\n"
        "请修正这些问题，同时检查同类错误是否出现在别处，其余功能保持不变；"
        "然后像刚才一样把完整代码重新放进 workspace，说明文字里简单提一句改了什么。\n\n"
        f"你刚才的代码：\n```{fence}\n{code}\n```"
    )


def unresolved_notice(result: CodeCheckResult) -> str:
    shown = "；".join(result.problems[:3])
    more = f"等 {len(result.problems)} 处" if len(result.problems) > 3 else ""
    return f"⚠️ 静态检查仍提示：{shown}{more}。这段代码还没运行过，请先实际运行确认。"
