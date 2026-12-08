"""WSL entry point for Glossa's private, pipe-owned Strata worker."""
from __future__ import annotations

import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile


INSTALL = Path.home() / ".local/share/glossa-strata"


def serve(config, port):
    sys.path.insert(0, str(INSTALL / "terminal"))
    from serve import frontend, server

    # This pinned frontend's default Qwen dialect aliases high to xhigh.
    # Qwen4's exported template has distinct low, high and xhigh positions.
    frontend._EFFORT_QWEN["high"] = frontend.EFFORT["high"] = "high"
    make_handler = server.make_handler

    def glossa_handler(service):
        class Handler(make_handler(service)):
            def _openai(self, req):
                if not req.pop("glossa_count_only", False):
                    return super()._openai(req)
                req = service.with_shared(req, "openai")
                messages, tools, kwargs = server.openai_to_messages(req)
                messages, _ = server.prepare_format(req.get("response_format"), messages, with_tools=bool(tools))
                ids = service.encode_prompt(messages, tools, kwargs, store=False)
                self._json(200, {"input_tokens": len(ids)})
        return Handler

    server.make_handler = glossa_handler
    return server.main(["--engine", "strata", "--config", config, "--host", "127.0.0.1",
                        "--port", port, "--strict-model", "--offline"])


def supervise(root, model, context, port):
    # The only writer lives in the Windows backend. Closing it also works when
    # the desktop or backend is killed during the long WSL startup.
    key = sys.stdin.buffer.readline(128).decode("ascii").strip()
    if not key:
        return 1
    weights = Path(root)
    data = weights / "strata"
    trunk = str(data / "trunk40.gguf")
    ple = weights / f"{model}-00002-of-00002.gguf"
    if not ple.is_file():
        ple = weights / "Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf"
    with tempfile.TemporaryDirectory(prefix="glossa-strata-") as directory:
        temp = Path(directory)
        config = temp / "worker.json"
        config.write_text(json.dumps({
            "exe": str(INSTALL / "bin/strata"), "cwd": directory, "model_name": model,
            "tokenizer": str(data / "pack/tokenizer"), "backend": "cuda", "arch": "qwen4exp",
            "answer_room": False, "gpu": [0],
            "args": ["--pack", str(data / "pack"), "--native", trunk, "--native-dense-gguf", trunk,
                     "--ple-gguf", str(ple),
                     "--expert-profile", str(data / "expert-profile.bin"), "--expert-cache", "auto",
                     "--prefill", "2048", "--max-context", context, "--kv", "fp16",
                     "--spec", "2", "--vram-reserve-mib", "1024"],
            "env": {"CUDA_DEVICE_ORDER": "PCI_BUS_ID", "STRATA_NO_ARENA_THP": "1"},
        }), encoding="utf-8")
        env = dict(os.environ, LD_LIBRARY_PATH=f"{INSTALL}/lib:/usr/lib/wsl/lib", STRATA_API_KEY=key,
                   XDG_CONFIG_HOME=str(temp / "config"), XDG_STATE_HOME=str(temp / "state"),
                   XDG_CACHE_HOME=str(temp / "cache"))
        proc = subprocess.Popen([INSTALL / "venv/bin/python", __file__, "serve", str(config), port],
                                env=env, cwd=temp, stdin=subprocess.DEVNULL, start_new_session=True)
        try:
            while proc.poll() is None:
                if select.select([sys.stdin], [], [], 0.3)[0]:
                    break
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    # Strata's Linux engine uses PR_SET_PDEATHSIG.
                    proc.kill()
            proc.wait()
        return proc.returncode


if __name__ == "__main__":
    if sys.argv[1] == "serve":
        raise SystemExit(serve(*sys.argv[2:]))
    raise SystemExit(supervise(*sys.argv[1:]))
