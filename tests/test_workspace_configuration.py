from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

import desktop_tools
import main


BASE_DIR = Path(__file__).resolve().parents[1]


class WorkspaceConfigurationTests(unittest.TestCase):
    def test_prompt_and_capabilities_use_runtime_workspace_status(self):
        root = r"X:\Custom Glossa Workspace"
        status = {
            "enabled": True,
            "available": True,
            "error": None,
            "root": root,
        }

        with patch("main.glossa_workspace_status", return_value=status):
            prompt = main.system_prompt()
        with patch("desktop_tools.workspace_status", return_value=status):
            capabilities = desktop_tools.handle_desktop_tool("/capabilities")

        self.assertIn(root, prompt)
        self.assertIn(root, capabilities["reply"])

    def test_unavailable_workspace_is_not_claimed_writable(self):
        status = {
            "enabled": False,
            "available": False,
            "error": "workspace_config_invalid",
            "root": "",
        }

        with patch("main.glossa_workspace_status", return_value=status):
            prompt = main.system_prompt()
        with patch("desktop_tools.workspace_status", return_value=status):
            capabilities = desktop_tools.handle_desktop_tool("/capabilities")

        self.assertIn("工作区当前不可用", prompt)
        self.assertIn("workspace_config_invalid", prompt)
        self.assertIn("工作区当前不可用", capabilities["reply"])

    def test_configuration_has_no_default_project_path(self):
        stale_literal = "D:" + "\\AI\\Glossa工作区"
        checked = [
            BASE_DIR / "config" / "workspace.json",
            BASE_DIR / "main.py",
            BASE_DIR / "desktop_tools.py",
            BASE_DIR / "memory_store.py",
            BASE_DIR / "README.md",
        ]
        for path in checked:
            self.assertNotIn(stale_literal, path.read_text(encoding="utf-8"), path.name)


if __name__ == "__main__":
    unittest.main()
