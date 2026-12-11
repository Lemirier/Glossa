"""Download the pinned OpenUncensored Basalt pack and activate it after a local chat."""

import argparse
import hashlib
import json
import msvcrt
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from llama_runtime import QWEN4_UNCENSORED_MODEL, local_inference, runtime_files
from model_router import CONFIG_PATH, ModelRouter


TIER = "normal_qwen4"
PENDING = CONFIG_PATH.parent.parent / "data" / "private" / "qwen4-normal.pending"
REPO = "da-z/Qwen4-35B-A3B-Uncensored-NVFP4-Basalt"
REVISION = "2f0787f7104b8c984b063844e1bbf4ff4fc855f6"
SHA256 = "888d861023f886ced799f263479ca1499d57e93a30420645bd81b7b683489df3"


def verify(path):
    print(f"正在校验 SHA-256：{path}", flush=True)
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != SHA256:
            raise ValueError(f"校验不符：{path}。请检查该文件，移走后重新下载。")


def obtain_weights(model, *, fast=False):
    if model.is_file():
        verify(model)
        return
    url = f"https://huggingface.co/{REPO}/resolve/{REVISION}/{model.name}"
    if fast:
        from tools.qwen4_parallel import download
        download(model, [url, url.replace("https://huggingface.co/", "https://hf-mirror.com/", 1)], SHA256, verify)
        return
    partial = model.with_suffix(".basalt.part")
    subprocess.run(["curl.exe", "--fail", "--location", "--retry", "3", "--connect-timeout", "15",
                    "--continue-at", "-", "--output", str(partial), url], check=True)
    verify(partial)
    partial.rename(model)


def activate():
    original = CONFIG_PATH.read_bytes()
    settings = json.loads(original)
    router = ModelRouter(CONFIG_PATH)
    router.default_mode = TIER
    cfg = router.config_for_mode("normal")
    if (cfg.model_name, cfg.provider) != (QWEN4_UNCENSORED_MODEL, "basalt"):
        raise ValueError("默认档候选模型和安装包不匹配。")
    try:
        result = router.generate([{"role": "user", "content": "17 加 25 等于多少？只回答阿拉伯数字。"}],
                                 str.strip, mode="normal", structured=False, reasoning_effort="none")
        if result.model_name != cfg.model_name or result.text.strip().rstrip("。.") != "42":
            raise RuntimeError(f"本机试答未通过：{result.text[:120]!r}")
    finally:
        local_inference.release_idle()
    print(f"本机试答通过：{result.model_name} → {result.text}")
    if settings["default_mode"] == TIER:
        return
    if settings["default_mode"] != "medium":
        raise RuntimeError("默认档已被另行设置，保留当前选择。")
    settings["default_mode"] = TIER
    with tempfile.NamedTemporaryFile(dir=CONFIG_PATH.parent, delete=False) as stream:
        staged = Path(stream.name)
        stream.write((json.dumps(settings, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    try:
        if CONFIG_PATH.read_bytes() != original:
            raise RuntimeError("测试期间模型配置有修改，请重新运行安装命令。")
        os.replace(staged, CONFIG_PATH)
    finally:
        staged.unlink(missing_ok=True)


def finish_install(model, *, verified=False):
    # The browser watcher, desktop startup and manual installer may overlap.
    PENDING.parent.mkdir(parents=True, exist_ok=True)
    with PENDING.with_suffix(".lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except PermissionError:
            print("已有安装进程正在校验或试跑。", flush=True)
            return
        if not PENDING.exists() and json.loads(CONFIG_PATH.read_bytes())["default_mode"] == TIER:
            print("Glossa 默认档已切换。", flush=True)
            return
        if not verified:
            verify(model)
        print("SHA-256 校验通过，开始试跑。", flush=True)
        activate()
        PENDING.unlink(missing_ok=True)
        print("Glossa 默认档已切换，下次启动时生效。", flush=True)


def finish_pending_if_ready():
    _, model, _ = runtime_files(QWEN4_UNCENSORED_MODEL)
    if model.is_file():
        finish_install(model)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--download-only", action="store_true", help="只下载并校验，稍后再试跑和切换")
    parser.add_argument("--fast", action="store_true", help="对官网、国内镜像测速，分段并发续传")
    parser.add_argument("--wait-for-download", action="store_true", help="等待外部下载落盘，校验、试跑后切换")
    args = parser.parse_args()
    executable, model, server_python = runtime_files(QWEN4_UNCENSORED_MODEL)
    if args.wait_for_download:
        if args.fast or args.download_only:
            parser.error("--wait-for-download 必须单独使用")
        print(f"等待下载完成：{model}", flush=True)
        while not model.is_file():
            time.sleep(15)
        finish_install(model)
        return
    model.parent.mkdir(parents=True, exist_ok=True)
    with model.with_suffix(".install.lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        obtain_weights(model, fast=args.fast)
        print(f"权重校验通过：{model}")
        if not args.download_only:
            for file in (executable, server_python):
                if not file.is_file():
                    raise FileNotFoundError(file)
            finish_install(model, verified=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"安装未完成：{exc}")
