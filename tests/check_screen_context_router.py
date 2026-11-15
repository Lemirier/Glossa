from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from main import build_messages, clean_reply, current_mode, model_router


CASES = {
    "你看我现在屏幕上是什么？": ("screen_context", False),
    "这个报错什么意思？": ("screen_context", False),
    "再看一下我现在这个窗口。": ("screen_context", True),
    "Fourier 变换是什么？": ("none", False),
    "解释一下截图技术是怎么实现的。": ("none", False),
    "不要读取我的屏幕，只告诉我你有没有这个能力。": ("none", False),
}


def main() -> int:
    failed = False
    for message, (expected_tool, expected_refresh) in CASES.items():
        output = model_router.generate(
            messages=build_messages(message, current_mode),
            normalize_text=clean_reply,
            mode=current_mode,
        )
        actual_tool = output.tool_name
        actual_refresh = (output.tool_args or {}).get("force_refresh") is True
        print(
            f"{message} -> {actual_tool}, force_refresh={actual_refresh} "
            f"(expected {expected_tool}/{expected_refresh}, model {output.model_name})"
        )
        failed = failed or actual_tool != expected_tool or actual_refresh != expected_refresh
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
