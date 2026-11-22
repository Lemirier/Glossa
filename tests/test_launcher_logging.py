from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from textwrap import dedent
from unittest.mock import MagicMock, Mock, patch

import glossa_launcher
from app_logging import CHILD_STREAM_ENV


class LauncherLoggingTests(unittest.TestCase):
    def test_launcher_waits_on_fast_liveness_endpoint(self):
        self.assertEqual(glossa_launcher.LIVE_URL, "http://127.0.0.1:8765/live")
        response = MagicMock(status=200)
        response.__enter__.return_value = response
        with patch.object(glossa_launcher.urllib.request, "urlopen", return_value=response) as urlopen:
            self.assertTrue(glossa_launcher.wait_for_backend(timeout=0.1))

        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:8765/live")
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 0.5)

    def test_child_stdout_and_stderr_are_redirected_to_log(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            log_path = Path(raw_dir) / "glossa.log"
            process = Mock(pid=4321)
            with (
                patch.object(glossa_launcher, "LOG_PATH", log_path),
                patch.object(glossa_launcher.subprocess, "Popen", return_value=process) as popen,
            ):
                result = glossa_launcher.start_process(["python.exe", "child.py"], "test-child")

        self.assertIs(result, process)
        kwargs = popen.call_args.kwargs
        self.assertIsNot(kwargs["stdout"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stderr"], subprocess.STDOUT)
        self.assertEqual(kwargs["env"][CHILD_STREAM_ENV], "1")
        self.assertEqual(kwargs["env"]["PYTHONUNBUFFERED"], "1")

    @unittest.skipUnless(os.name == "nt", "Windows console inheritance")
    def test_background_service_helpers_share_an_invisible_console(self):
        # Ollama starts console helpers without passing Glossa's creation flags.
        service = dedent("""\
            import os, subprocess, sys
            subprocess.run([sys.executable, "-c", sys.argv[1], str(os.getpid())], check=True)
        """)
        helper = dedent("""\
            import ctypes, sys
            from ctypes import wintypes
            kernel = ctypes.windll.kernel32
            kernel.GetConsoleWindow.restype = wintypes.HWND
            ctypes.windll.user32.IsWindowVisible.argtypes = [wintypes.HWND]
            members = (wintypes.DWORD * 32)()
            count = kernel.GetConsoleProcessList(members, len(members))
            assert int(sys.argv[1]) in members[:count], "helper allocated a separate console"
            assert not ctypes.windll.user32.IsWindowVisible(kernel.GetConsoleWindow()), "console visible"
        """)
        with tempfile.TemporaryDirectory() as raw_dir:
            log_path = Path(raw_dir) / "child.log"
            with patch.object(glossa_launcher, "LOG_PATH", log_path):
                python = str(Path(sys.executable).with_name("python.exe"))
                process = glossa_launcher.start_process([python, "-c", service, helper])
                try:
                    self.assertEqual(process.wait(timeout=10), 0, log_path.read_text(encoding="utf-8"))
                finally:
                    glossa_launcher.terminate(process)


if __name__ == "__main__":
    unittest.main()
