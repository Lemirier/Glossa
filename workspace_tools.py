"""Project filesystem entry points. The desktop selection is the only writable root."""
from __future__ import annotations

from typing import Any

from designated_workspace import DESIGNATED_TOOL_NAMES, designated_workspace_status, execute_designated_tool
from temporary_session import privacy_active


WORKSPACE_TOOL_NAMES = DESIGNATED_TOOL_NAMES | {"workspace_test"}


def execute_workspace_tool(tool_name: str, args: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if tool_name not in WORKSPACE_TOOL_NAMES:
        return None
    if privacy_active() and tool_name not in {"workspace_list", "workspace_read"}:
        return {
            "ok": False, "tool": tool_name, "error": "temporary_session_not_saved",
            "reply": "临时会话不写入、移动或删除文件；退出后本次内容会清除。",
        }
    return execute_designated_tool(tool_name, args)


def persist_model_workspace(workspace: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(workspace, dict) or workspace.get("kind") != "code":
        return None
    if not isinstance(workspace.get("content"), str) or not workspace["content"].strip():
        return None
    if privacy_active():
        return {
            "ok": False, "saved": False, "error": "temporary_session_not_saved",
            "reply": "本次代码仅在临时会话中显示，不保存文件。",
        }
    return execute_designated_tool("workspace_auto_save", workspace)


def workspace_status() -> dict[str, Any]:
    # Keep existing health API keys for clients which display the save location.
    status = designated_workspace_status()
    root = status["path"]
    return {
        **status, "enabled": bool(root), "root": root,
        "code_directory": root, "project_directory": root,
        "execute_generated_files": False,
        "delete_behavior": "delete_to_trash" if status["available"] else "unavailable",
    }
