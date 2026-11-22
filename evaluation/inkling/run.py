"""Paired, local first-response evaluation. No model-generated tool calls are executed."""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sys
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("variant", choices=("baseline", "profile"))
    parser.add_argument("split", choices=("D", "H", "V", "R", "F"))
    parser.add_argument("output", type=Path)
    parser.add_argument("--seed", type=int, default=260322)
    parser.add_argument("--ids", nargs="+", help="Run specific cases from this split")
    parser.add_argument("--extra-rule", type=Path, help="Append a candidate rule to the profile for this run only")
    args = parser.parse_args()

    from data_paths import resolve_data_dir
    weights = resolve_data_dir().resolve() / "runtime" / "inkling"
    questions = json.loads((HERE / "questions.json").read_text(encoding="utf-8"))
    fixtures = [q for q in questions if q["id"].startswith(args.split + "-")]
    if args.ids:
        fixtures = [q for q in fixtures if q["id"] in args.ids]
        if {q["id"] for q in fixtures} != set(args.ids):
            parser.error("unknown case or incorrect split")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="glossa-inkling-eval-", ignore_cleanup_errors=True) as temp, ExitStack() as setup:
        setup.enter_context(patch.dict(os.environ, GLOSSA_DATA_DIR=temp, GLOSSA_DISABLE_GLOBAL_SHUTDOWN_SIGNAL="1"))
        import main as app
        import llama_runtime
        import model_router
        import usage_tracking
        setup.callback(logging.shutdown)

        router = app.model_router
        cfg = router.config_for_mode("normal")
        if cfg.provider != "llamacpp" or not cfg.model_name.startswith("Inkling-2-Mini-"):
            raise ValueError("Select Inkling 2 Mini as the default model before running the evaluation")
        if args.variant == "profile" and not getattr(cfg, "chat_instructions", ""):
            raise ValueError("Inkling prompt profile missing")
        if args.variant == "baseline" and getattr(cfg, "chat_instructions", ""):
            router.configs[cfg.tier] = replace(cfg, chat_instructions="")
        if args.extra_rule:
            if args.variant != "profile":
                parser.error("--extra-rule requires the profile variant")
            rule = args.extra_rule.read_text(encoding="utf-8-sig").strip()
            router.configs[cfg.tier] = replace(cfg, chat_instructions=cfg.chat_instructions + "\n" + rule)
        router.fallback_order = [cfg.tier]
        setup.enter_context(patch.object(llama_runtime, "runtime_files", lambda name: (
            weights / "bin" / "llama-server.exe", weights / (name + ".gguf"))))
        setup.enter_context(patch.object(app, "glossa_workspace_status", return_value={"available": False}))
        setup.enter_context(patch.object(app, "designated_tool_names", return_value=set()))
        snapshot = app.create_prompt_snapshot("normal")
        setup.callback(llama_runtime.local_inference.stop)
        real_post = model_router.post_stream_with_cancellation

        # Each arm uses the same seed, sampling, tool schemas and context.
        # Keep only visible replies, token counts and a digest of the system text.
        with args.output.open("x", encoding="utf-8") as out:
            for q in fixtures:
                metrics = []
                wire = {}

                def seeded_post(url, *, payload, **kwargs):
                    system = payload["messages"][0]["content"]
                    wire["system_sha256"] = hashlib.sha256(system.encode()).hexdigest()
                    return real_post(url, payload={**payload, "seed": args.seed}, **kwargs)

                native = q.get("stage") == "native"
                tools = app.contextual_tools(q["question"], mode="normal") if native else None
                messages = app.base_messages(snapshot, answer_only=not tools)
                messages.append({"role": "user", "content": q["question"]})
                with patch.object(model_router, "post_stream_with_cancellation", seeded_post), patch.object(usage_tracking, "_sink", metrics.append):
                    try:
                        output = router.generate(messages, app.clean_reply, mode="normal", structured=False, tools=tools)
                        answer = {"text": output.text, "calls": output.tool_calls or [],
                                  "truncated": output.truncated, "ms": output.latency_ms}
                    except model_router.ModelRouterError as exc:
                        answer = {"text": "", "calls": [], "error": exc.code, "attempts": exc.attempts, "ms": None}
                row = {
                    "id": q["id"], "variant": args.variant, "model": cfg.model_name,
                    "seed": args.seed, "effort": cfg.thinking, **wire, **answer,
                    "output_tokens": metrics[-1]["output_tokens"] if metrics else None,
                }
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
                out.flush()
                print(q["id"], row["output_tokens"], row["ms"], flush=True)


if __name__ == "__main__":
    main()
