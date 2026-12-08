"""Prepare a disposable, explicit project snapshot for an isolated Python test."""
from __future__ import annotations

import importlib.util
import importlib.metadata
import ast
import json
import os
from pathlib import Path
import shutil
import re
import secrets
import sys
import tempfile
import zipfile

from cancellation import raise_if_cancelled


MAX_FILES = 96
MAX_BYTES = 12 * 1024 * 1024
# Only installed runtime libraries are staged. Project files never select host packages.
PACKAGES = ("flask", "werkzeug", "jinja2", "markupsafe", "click", "blinker", "itsdangerous",
            "colorama", "qrcode", "PIL", "fastapi", "starlette", "pydantic", "pydantic_core",
            "annotated_types", "annotated_doc", "typing_extensions", "typing_inspection",
            "anyio", "sniffio", "idna", "httpx", "httpcore", "h11", "certifi", "httpx2", "httpcore2")


TEST_LIBRARIES = ("flask", "fastapi", "qrcode", "PIL")


def available_test_libraries():
    return [name for name in TEST_LIBRARIES if importlib.util.find_spec(name)]


def inspect_snapshot(project, *, libraries=None):
    """Report literal endpoint mismatches as leads; dynamic registrations may supply a route."""
    routes, fetches, findings = set(), [], []
    flask = False
    imports = set()
    for file in project.rglob("*"):
        if file.suffix not in {".py", ".js", ".html"} or not file.is_file():
            continue
        source = file.read_text(encoding="utf-8-sig", errors="replace")
        name = file.relative_to(project).as_posix()
        if file.suffix != ".py":
            for match in re.finditer(r"""\bfetch\(\s*(['"])(/[^'"/?][^'"?]*?)\1\s*[,)]""", source):
                fetches.append((name, match[2]))
            continue
        try:
            tree = ast.parse(source, filename=name)
        except SyntaxError as exc:
            findings.append(f"{name}:{exc.lineno} {exc.msg}")
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                imports.add(node.module.split(".")[0])
            if isinstance(node, ast.ImportFrom) and node.module == "flask":
                flask = True
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"route", "get", "post", "add_url_rule"}
                    and node.args and isinstance(node.args[0], ast.Constant)):
                routes.add(node.args[0].value)
    if flask:
        for name, url in fetches:
            if url not in routes:
                findings.append(f"{name} 请求 {url}，在副本中未找到对应的字面量 Flask 路由，请实测。")
    if libraries is not None:
        missing = sorted(imports.intersection(TEST_LIBRARIES).difference(libraries))
        if missing:
            findings.insert(0, "项目引用了隔离 Python 环境缺少的库：" + "、".join(missing) + "。")
    return findings[:6]


def _stage_runtime(dest):
    base = Path(sys.base_prefix)
    version = f"python{sys.version_info.major}{sys.version_info.minor}"
    for file in [base / "python.exe", *base.glob("*.dll")]:
        shutil.copyfile(file, dest / file.name)
    shutil.copytree(base / "DLLs", dest / "DLLs", ignore=shutil.ignore_patterns("*.pdb", "*.lib"))
    ignore = {"site-packages", "__pycache__", "test", "tests", "idlelib", "tkinter", "turtledemo", "ensurepip"}
    with zipfile.ZipFile(dest / (version + ".zip"), "w") as lib:
        for parent, dirs, files in os.walk(base / "Lib"):
            dirs[:] = [name for name in dirs if name not in ignore]
            for name in files:
                if name.endswith(".py"):
                    path = Path(parent, name)
                    lib.write(path, path.relative_to(base / "Lib").as_posix())
    packages = dest / "packages"
    packages.mkdir()
    for name in PACKAGES:
        spec = importlib.util.find_spec(name)
        if not spec or not spec.origin:
            continue
        src = Path(spec.origin)
        if spec.submodule_search_locations:
            shutil.copytree(src.parent, packages / name, ignore=shutil.ignore_patterns("__pycache__", "tests"))
        else:
            shutil.copyfile(src, packages / src.name)
        # Flask's test client, among others, reads installed distribution versions.
        dist_name = {"PIL": "pillow", "annotated_doc": "annotated-doc"}.get(name, name)
        try:
            dist = importlib.metadata.distribution(dist_name)
        except importlib.metadata.PackageNotFoundError:
            continue
        for entry in dist.files or ():
            if len(entry.parts) == 2 and entry.parts[0].endswith(".dist-info") and entry.name in {"METADATA", "entry_points.txt"}:
                target = packages / entry
                target.parent.mkdir(exist_ok=True)
                shutil.copyfile(dist.locate_file(entry), target)
    (dest / (version + "._pth")).write_text(f"{version}.zip\nDLLs\npackages\n", encoding="ascii")


def _stage_node(dest):
    # Only use a runtime installed outside user-designated project directories.
    candidates = [Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "nodejs/node.exe"]
    local_dirs = {Path.home() / "AppData/Local", Path(os.environ.get("LOCALAPPDATA", ""))}
    for local in sorted(local_dirs):
        winget = local / "Microsoft/WinGet/Packages"
        candidates.extend(sorted(winget.glob("OpenJS.NodeJS*_Microsoft.Winget.Source_*/node-v*-win-*/node.exe"),
                                 reverse=True))
    from designated_workspace import absolute_path_inside_designated
    for candidate in candidates:
        if candidate.is_absolute() and candidate.is_file() and not absolute_path_inside_designated(str(candidate)):
            shutil.copyfile(candidate, dest / "node.exe")
            return
    raise OSError("未找到已安装的 Node.js，支持 Windows 官方安装目录和 WinGet 安装目录。")


def run_check(workspace, args):
    files, script = args.get("files"), args.get("script")
    if not isinstance(files, list) or not 1 <= len(files) <= MAX_FILES:
        raise ValueError("请列出测试副本所需的文件。")
    if not isinstance(script, str) or not script.strip() or len(script) > 24000:
        raise ValueError("请提供 1 至 24000 字的测试脚本。")
    javascript = script.lstrip().splitlines()[0].strip() == "// glossa:javascript"
    if sys.platform != "win32":
        raise OSError("工程隔离运行当前需要 Windows。")
    from windows_project_runner import run
    workdir = args.get("workdir") or "."
    if not isinstance(workdir, str):
        raise ValueError("测试工作目录必须是路径。")
    source_root = workspace.resolve(workdir, allow_root=True)
    if not source_root.is_dir():
        raise ValueError(f"测试工作目录不存在：{workdir}")
    with tempfile.TemporaryDirectory(prefix="glossa-project-") as temp:
        runtime, project = Path(temp, "runtime"), Path(temp, "project")
        runtime.mkdir()
        project.mkdir()
        size = 0
        for name in files:
            raise_if_cancelled("test_snapshot")
            if not isinstance(name, str):
                raise ValueError("测试文件路径无效。")
            src = workspace.resolve(str(source_root / name))
            if not src.is_relative_to(source_root):
                raise ValueError(f"测试文件不在所选项目子目录内：{name}")
            if not src.is_file():
                raise ValueError(f"测试文件不存在：{name}")
            dest = project / src.relative_to(source_root)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with src.open("rb") as stream:
                data = stream.read(MAX_BYTES - size + 1)
            size += len(data)
            if size > MAX_BYTES:
                raise ValueError("测试副本超过 12 MiB。请缩小文件范围。")
            dest.write_bytes(data)
        findings = inspect_snapshot(project, libraries=available_test_libraries())
        static = "\n静态检查线索：" + "；".join(findings) if findings else ""
        # The trusted bootstrap is outside the project and runs under the same restricted token.
        extension = "cjs" if javascript else "py"
        driver = runtime / ("check." + extension)
        shutil.copyfile(Path(__file__).parent / "tools" / ("project_test_driver." + extension), driver)
        marker = "GLOSSA_CHECK_" + secrets.token_hex(12) + " "
        (runtime / "case.json").write_text(json.dumps({"script": script, "marker": marker}), encoding="utf-8")
        language = "JavaScript" if javascript else "Python"
        stage = f"准备隔离 {language} 环境"
        try:
            if javascript:
                _stage_node(runtime)
            else:
                _stage_runtime(runtime)
            raise_if_cancelled("before_workspace_test")
            stage = "调用 Windows 隔离测试器"
            # A file-scale benchmark includes fixture creation, hashing, database writes and cleanup.
            options = {"timeout": 180} if args.get("stress_test") is True else {}
            code, output = run(runtime, project, driver, **options)
        except TimeoutError as exc:
            return {"ok": False, "tool": "workspace_test", "error": "test_timeout", "pass_to_model": True,
                    "reply": f"隔离测试超时：{exc}{static}"}
        except (OSError, ImportError) as exc:
            return {"ok": False, "tool": "workspace_test", "error": "test_unavailable",
                    "runtime_unavailable": not (javascript and stage == "准备隔离 JavaScript 环境"),
                    "language": language, "pass_to_model": True,
                    "reply": f"{stage}失败，未取得运行结果：{exc}{static}"}
    log, found, evidence = output.rpartition(marker)
    checks = []
    if found:
        try:
            checks = json.loads(evidence)
        except ValueError:
            pass
    passed = code == 0 and isinstance(checks, list) and bool(checks) and all(isinstance(c, str) for c in checks)
    label = "隔离测试通过" if passed else "隔离测试未通过"
    detail = log if found else output
    if passed:
        detail += "\n已执行断言：" + "；".join(checks[:8])
    elif code == 0:
        detail += "\n脚本提前结束，未取得断言完成记录。"
    return {"ok": passed, "tool": "workspace_test", "language": language, "exit_code": code,
            "error": None if passed else "test_failed", "pass_to_model": True,
            "reply": f"{label}（退出码 {code}）。\n测试工作目录：{source_root.relative_to(workspace.root)}\n{detail.strip()}{static}"}
