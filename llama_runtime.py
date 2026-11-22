"""Glossa's private CUDA llama.cpp worker. The application owns only this process tree."""
from __future__ import annotations

import atexit
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import requests

from cancellation import raise_if_cancelled
from data_paths import resolve_data_dir
from ollama_lifecycle import _create_job, _stop_job


def runtime_files(model_name):
    root = resolve_data_dir() / "runtime" / "inkling"
    return root / "bin" / "llama-server.exe", root / (model_name + ".gguf")


class LocalInference:
    def __init__(self):
        self.lock = threading.Lock()
        self.process = self.job = self.identity = None
        self.url = self.key = ""

    @contextmanager
    def use(self, provider):
        # Ollama and llama.cpp cannot independently allocate the same 16 GB.
        while not self.lock.acquire(timeout=0.1):
            raise_if_cancelled("waiting_for_gpu")
        try:
            raise_if_cancelled("gpu_acquired")
            if provider != "llamacpp":
                self.stop()
            yield
        finally:
            self.lock.release()

    def start(self, cfg):
        identity = (cfg.model_name, cfg.context_length)
        if self.process and self.process.poll() is None and self.identity == identity:
            return self.url, self.key
        self.stop()
        executable, model = runtime_files(cfg.model_name)
        if not executable.is_file() or not model.is_file():
            raise FileNotFoundError("本地 llama.cpp 运行时或 Inkling 权重尚未安装")
        with socket.socket() as port_socket:
            port_socket.bind(("127.0.0.1", 0))
            port = port_socket.getsockname()[1]
        self.key = secrets.token_urlsafe(32)
        self.url = f"http://127.0.0.1:{port}/v1/chat/completions"
        command = [str(executable), "-m", str(model), "--alias", cfg.model_name,
                   "--host", "127.0.0.1", "--port", str(port), "--api-key", self.key,
                   "--jinja", "-c", str(cfg.context_length), "-np", "1",
                   "--device", "CUDA0", "-ngl", "auto", "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0",
                   "--sleep-idle-seconds", "180", "--no-webui"]
        try:
            if os.name == "nt":
                name = "Local\\GlossaInkling-" + secrets.token_hex(16)
                self.job = _create_job(name)
                command = [sys.executable, str(Path(__file__).with_name("ollama_lifecycle.py")), name, *command]
            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL,
                                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            until = time.monotonic() + cfg.timeout
            while time.monotonic() < until:
                raise_if_cancelled("llama_model_load")
                if self.process.poll() is not None:
                    raise RuntimeError(f"llama.cpp 启动失败（退出码 {self.process.returncode}）")
                try:
                    with requests.get(f"http://127.0.0.1:{port}/v1/models",
                                      headers={"Authorization": "Bearer " + self.key}, timeout=0.6) as response:
                        if response.ok and any(m.get("id") == cfg.model_name for m in response.json()["data"]):
                            self.identity = identity
                            return self.url, self.key
                except requests.RequestException:
                    pass
                time.sleep(0.15)
            raise TimeoutError("llama.cpp 模型载入超时")
        except BaseException:
            self.stop()
            raise

    def stop(self):
        if self.job is not None:
            _stop_job(self.job)
            self.job = None
        if self.process is not None:
            if self.process.poll() is None:
                self.process.kill()
            self.process.wait(timeout=5)
        self.process = self.identity = None
        self.key = self.url = ""


local_inference = LocalInference()
atexit.register(local_inference.stop)
