"""Glossa's private CUDA workers and shared local model residency."""
from __future__ import annotations

import atexit
import http.client
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import requests

from cancellation import current_cancellation_token, raise_if_cancelled
from data_paths import resolve_data_dir
from ollama_lifecycle import _create_job, _stop_job, listener_pid

OLLAMA_KEEP_LOADED = -1
QWEN4_MODEL = "Qwen4-35B-A3B-UD-IQ4_XS"
QWEN4_BASALT_MODEL = "Qwen4-35B-A3B-NVFP4"
QWEN4_UNCENSORED_MODEL = "Qwen4-35B-A3B-Uncensored-NVFP4"
QWEN4_BASALT_MODELS = frozenset({QWEN4_BASALT_MODEL, QWEN4_UNCENSORED_MODEL})
QWEN4_MODELS = QWEN4_BASALT_MODELS | {QWEN4_MODEL}


def private_ollama(url):
    if not url or url != os.getenv("GLOSSA_PRIVATE_OLLAMA_URL"):
        return False
    parsed = urlsplit(url)
    return (parsed.scheme == "http" and parsed.hostname == "127.0.0.1"
            and os.getenv("GLOSSA_PRIVATE_OLLAMA_PID", "").isdigit())


def local_json(url, payload, timeout, *, cancellable=True, headers=None):
    """Shutdown the actual socket on preemption, even while waiting for headers."""
    parsed = urlsplit(url)
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=timeout)
    token = current_cancellation_token() if cancellable else None
    try:
        if token:
            token.raise_if_cancelled("local_request")
        conn.connect()
        sock = conn.sock

        def interrupt():
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        unregister = token.add_cancel_callback(interrupt) if token else lambda: None
        try:
            conn.request("GET" if payload is None else "POST", parsed.path,
                         body=None if payload is None else json.dumps(payload).encode(),
                         headers={"Content-Type": "application/json", **(headers or {})})
            with conn.getresponse() as response:
                if response.status != 200:
                    raise OSError(f"Local model HTTP {response.status}")
                return json.loads(response.read())
        finally:
            unregister()
            if token:
                token.raise_if_cancelled("local_response")
    finally:
        conn.close()


def _basalt_runtime_paths(root: Path) -> tuple[Path, Path]:
    default_dir = root / "basalt-v0.7.1"
    default_exe = default_dir / "basalt-v0.7.1-windows-x64" / "bin" / "basalt.exe"
    default_py = default_dir / "server-venv" / "Scripts" / "python.exe"
    if default_exe.is_file() and default_py.is_file():
        return default_exe, default_py
    if root.is_dir():
        for release_dir in sorted(root.glob("basalt-*"), reverse=True):
            if not release_dir.is_dir():
                continue
            exe = next(release_dir.rglob("basalt.exe"), None)
            server_py = release_dir / "server-venv" / "Scripts" / "python.exe"
            if exe is not None and exe.is_file() and server_py.is_file():
                return exe, server_py
    return default_exe, default_py


def runtime_files(model_name):
    runtime = resolve_data_dir() / "runtime"
    if model_name in QWEN4_BASALT_MODELS:
        root = runtime / "qwen4"
        exe, server_py = _basalt_runtime_paths(root)
        model = root / f"{model_name}.basalt"
        location = runtime / f"{model_name}.path"
        if not model.is_file() and location.is_file():
            external = Path(location.read_text(encoding="utf-8-sig").strip())
            if external.is_absolute() and external.is_file():
                model = external
        return exe, model, server_py
    if model_name == QWEN4_MODEL:
        root = runtime / "qwen4"
        return (root / "bin" / "llama-server.exe",
                root / f"{model_name}-00001-of-00002.gguf",
                root / f"{model_name}-00002-of-00002.gguf",
                root / "mmproj-BF16.gguf")
    root = runtime / "inkling"
    return root / "bin" / "llama-server.exe", root / (model_name + ".gguf")


def _identity(cfg):
    identity = (cfg.model_name, cfg.context_length)
    return (*identity, cfg.provider) if cfg.provider in ("strata", "basalt") else identity


def _wsl_path(path):
    path = path.resolve()
    return "/mnt/" + path.drive[0].lower() + "/" + "/".join(path.parts[1:])


class LocalInference:
    def __init__(self):
        self.lock = threading.Lock()
        self.process = self.job = self.identity = None
        self.url = self.key = ""
        self.resident = None
        self.opening = None
        self.strata_pipe = None
        self.keyfile = None

    def wait_for_opener(self):
        # A cancelled requests.post may still be waiting for Ollama's headers.
        # Its late connection must close before an unload can overtake the load.
        pending = self.opening
        deadline = time.monotonic() + 30
        while pending and not pending.wait(0.1):
            raise_if_cancelled("waiting_for_previous_provider")
            if time.monotonic() >= deadline:
                raise RuntimeError("上一个模型请求尚未退出，请稍后重试。")

    def _verify_ollama(self, url):
        if not private_ollama(url) or listener_pid(urlsplit(url).port) != int(os.environ["GLOSSA_PRIVATE_OLLAMA_PID"]):
            raise RuntimeError("Glossa 专属 Ollama 服务已断开，请重新启动 Glossa。")

    def _release(self):
        cfg = self.resident
        if cfg and cfg.provider == "ollama":
            self.wait_for_opener()
            self._verify_ollama(cfg.base_url)
            local_json(cfg.base_url + "/api/generate", {"model": cfg.model_name, "keep_alive": 0}, 30, cancellable=False)
            until = time.monotonic() + 15
            while local_json(cfg.base_url + "/api/ps", None, 3, cancellable=False)["models"]:
                if time.monotonic() >= until:
                    raise RuntimeError("旧模型仍在释放显存，请稍后重试。")
                time.sleep(0.1)
        self.stop()
        self.resident = None

    def release_idle(self):
        with self.lock:
            self._release()

    def release_idle_strata(self):
        if self.lock.acquire(blocking=False):
            try:
                if self.resident and self.resident.provider == "strata":
                    self._release()
            finally:
                self.lock.release()

    @contextmanager
    def use(self, cfg, notify=None, *, background=False):
        # Ollama and llama.cpp cannot independently allocate the same 16 GB.
        if not self.lock.acquire(blocking=False):
            if notify:
                notify("gpu_wait", "正在等待本地显卡…")
            while not self.lock.acquire(timeout=0.1):
                raise_if_cancelled("waiting_for_gpu")
        try:
            raise_if_cancelled("gpu_acquired")
            self.wait_for_opener()
            owned = cfg.provider in ("llamacpp", "basalt", "strata") or (cfg.provider == "ollama" and private_ollama(cfg.base_url))
            old = self.resident
            same = bool(old and (old.provider, old.base_url, old.model_name, old.context_length) ==
                        (cfg.provider, cfg.base_url, cfg.model_name, cfg.context_length))
            if background and (not owned or not same):
                raise RuntimeError("No idle resident model")
            if old and not same:
                if notify:
                    notify("model_release", "正在释放上一个模型的显存…")
                self._release()
            if owned:
                if cfg.provider == "ollama":
                    self._verify_ollama(cfg.base_url)
                    if same:
                        rows = local_json(cfg.base_url + "/api/ps", None, 3)["models"]
                        same = any(row.get("name") == cfg.model_name for row in rows)
                elif same:
                    same = self.process is not None and self.process.poll() is None and self.identity == _identity(cfg)
                if background and not same:
                    raise RuntimeError("Idle model is no longer loaded")
                if not same and notify:
                    notify("model_load", "正在启动 Strata 高速引擎…" if cfg.provider == "strata" else f"正在载入{cfg.label}模型…")
                # A cancelled preload can still have placed weights on the GPU.
                self.resident = cfg
                if not same and cfg.provider == "ollama":
                    local_json(cfg.chat_url, {"model": cfg.model_name, "messages": [], "stream": False,
                               "keep_alive": OLLAMA_KEEP_LOADED, "options": {"num_ctx": cfg.context_length}}, cfg.timeout)
            try:
                yield
            finally:
                if cfg.provider == "strata" and self.process is None:
                    # A failed or cancelled cold start leaves no worker for idle summaries.
                    self._release()
        finally:
            self.lock.release()

    def start(self, cfg):
        identity = _identity(cfg)
        if self.process and self.process.poll() is None and self.identity == identity:
            return self.url, self.key
        self.stop()
        strata = cfg.provider == "strata"
        basalt = cfg.provider == "basalt"
        files = runtime_files(QWEN4_MODEL if strata else cfg.model_name)
        root = files[1].parent
        required = (root / "strata" / "trunk40.gguf", root / "strata" / "pack" / "dense.bin",
                    root / "strata" / "expert-profile.bin", files[2]) if strata else files
        for path in required:
            if not path.is_file():
                raise FileNotFoundError(f"{cfg.model_name} 缺少运行文件：{path.name}")
        executable, model = files[:2]
        with socket.socket() as port_socket:
            port_socket.bind(("127.0.0.1", 0))
            port = port_socket.getsockname()[1]
        self.key = secrets.token_urlsafe(32)
        self.url = f"http://127.0.0.1:{port}/v1/chat/completions"
        env = None
        cwd = None
        if basalt:
            server_py = files[2]
            fd, keypath = tempfile.mkstemp(prefix="glossa-basalt-", suffix=".key")
            try:
                with os.fdopen(fd, "w", encoding="ascii") as fh:
                    fh.write(self.key)
            except BaseException:
                Path(keypath).unlink(missing_ok=True)
                raise
            self.keyfile = Path(keypath)
            command = [
                str(executable), "serve", str(model),
                "--python", str(server_py),
                "--alias", cfg.model_name,
                "--host", "127.0.0.1",
                "--port", str(port),
                "--api-key-file", str(self.keyfile),
                "--max-context", str(cfg.context_length),
                "--kv", "int8",
                "--max-running", "1",
                "--vision", "dynamic",
                "--answer-room", "0",
            ]
            env = os.environ.copy()
            runtime_bin = resolve_data_dir() / "runtime" / "qwen4" / "bin"
            env["PATH"] = str(runtime_bin) + os.pathsep + env.get("PATH", "")
            env["PYTHONIOENCODING"] = "utf-8"
            cwd = executable.parent.parent
        else:
            command = [str(executable), "-m", str(model), "--alias", cfg.model_name,
                       "--host", "127.0.0.1", "--port", str(port), "--api-key", self.key,
                       "--jinja", "-c", str(cfg.context_length), "-np", "1",
                       "--device", "CUDA0", "-fa", "on",
                       "--sleep-idle-seconds", "-1", "--no-webui"]
            if cfg.model_name == QWEN4_MODEL:
                command += ["--mmproj", str(files[3]), "--load-mode", "mmap", "--lazy-mode", "on",
                            "-ot", "per_layer_token_embd=CPU", "-ngl", "all",
                            "--cpu-moe", "--moe-cache-mib", "8192"]
            else:
                command += ["-ngl", "auto", "-ctk", "q8_0", "-ctv", "q8_0"]
        try:
            if strata:
                strata_ctx = min(cfg.context_length, 32768)
                command = ["wsl.exe", "--distribution", "Ubuntu-24.04", "--exec", "/usr/bin/python3",
                           _wsl_path(Path(__file__).with_name("strata_worker.py")), _wsl_path(root),
                           cfg.model_name, str(strata_ctx), str(port)]
            elif os.name == "nt":
                prefix = "Local\\GlossaBasalt-" if basalt else "Local\\GlossaLlama-"
                name = prefix + secrets.token_hex(16)
                self.job = _create_job(name)
                command = [sys.executable, str(Path(__file__).with_name("ollama_lifecycle.py")), name, *command]
            self.process = subprocess.Popen(command, stdin=subprocess.PIPE if strata else subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL, env=env, cwd=cwd,
                                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if strata:
                self.strata_pipe = self.process.stdin
                self.strata_pipe.write((self.key + "\n").encode("ascii"))
                self.strata_pipe.flush()
            until = time.monotonic() + (max(cfg.timeout, 240) if strata else max(cfg.timeout, 180) if basalt else cfg.timeout)
            session = requests.Session()
            session.trust_env = False
            try:
                while time.monotonic() < until:
                    raise_if_cancelled("llama_model_load")
                    if self.process.poll() is not None:
                        raise RuntimeError(f"{cfg.provider} 启动失败（退出码 {self.process.returncode}）")
                    try:
                        if basalt:
                            with session.get(f"http://127.0.0.1:{port}/health", timeout=0.6) as health:
                                if not health.ok:
                                    time.sleep(0.15)
                                    continue
                                info = health.json()
                                if info.get("status") != "ok" or info.get("loaded") is not True or info.get("loading"):
                                    time.sleep(0.15)
                                    continue
                        with session.get(f"http://127.0.0.1:{port}/v1/models",
                                         headers={"Authorization": "Bearer " + self.key}, timeout=0.6) as response:
                            if response.ok and any(m.get("id") == cfg.model_name for m in response.json()["data"]):
                                self.identity = identity
                                return self.url, self.key
                    except (requests.RequestException, ValueError, KeyError):
                        pass
                    time.sleep(0.15)
            finally:
                session.close()
            raise TimeoutError(f"{cfg.provider} 模型载入超时")
        except BaseException:
            self.stop()
            raise

    def stop(self):
        try:
            if (self.process is not None and self.process.poll() is None
                    and self.identity and len(self.identity) > 2 and self.identity[2] == "basalt" and self.url):
                # Ask Basalt to cleanly unload its CUDA engine before terminating the job,
                # so VRAM and pinned RAM are confirmed released before the next mode loads.
                try:
                    root = self.url.rsplit("/", 3)[0]
                    local_json(root + "/unload", {}, 6, cancellable=False,
                               headers={"Authorization": "Bearer " + self.key})
                except Exception:
                    pass
            if self.strata_pipe is not None:
                # Close the WSL supervisor's lifeline and wait for the CUDA engine.
                try:
                    self.strata_pipe.close()
                except BrokenPipeError:
                    pass  # The WSL supervisor already exited.
                self.process.wait(timeout=25)
                self.strata_pipe = None
            if self.job is not None:
                _stop_job(self.job, require_empty=True)
                self.job = None
            if self.process is not None:
                if self.process.poll() is None:
                    self.process.kill()
                self.process.wait(timeout=5)
        finally:
            if self.keyfile is not None:
                try:
                    self.keyfile.unlink(missing_ok=True)
                except OSError:
                    pass
                self.keyfile = None
            self.process = self.identity = None
            self.key = self.url = ""


local_inference = LocalInference()
atexit.register(local_inference.stop)
