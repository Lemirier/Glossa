from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from textwrap import dedent
from unittest.mock import MagicMock, Mock, patch

import glossa_launcher
import ollama_lifecycle


class OllamaLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = self.root / "models.json"
        self.write_config("http://localhost:11434")
        self.executable = self.root / "ollama.exe"
        self.executable.touch()

    def write_config(self, url):
        self.config.write_text(json.dumps({"models": {
            "medium": {"provider": "ollama", "base_url": url},
            "large": {"provider": "ollama", "base_url": url},
        }}), encoding="utf-8")

    def test_cold_start_uses_headless_server_even_with_desktop_app_installed(self):
        (self.root / "ollama app.exe").touch()
        process = Mock(pid=42)
        process.poll.return_value = None
        starter = Mock(return_value=process)
        manager = ollama_lifecycle.OllamaLifecycle(self.config)
        with (
            patch.object(ollama_lifecycle, "find_ollama_executable", return_value=self.executable),
            patch.object(ollama_lifecycle, "ollama_ready", side_effect=[False, False, True]),
            patch.object(ollama_lifecycle.time, "sleep"),
        ):
            manager.start(starter)
            self.assertIs(manager.process, process)
            manager.stop()
            manager.stop()
        args, kwargs = starter.call_args
        self.assertEqual(args[0][-2:], [str(self.executable), "serve"])
        self.assertEqual(args[1], "ollama")
        self.assertEqual(kwargs["extra_env"], {"OLLAMA_HOST": "127.0.0.1:11434"})
        process.wait.assert_called_once()
        self.assertIsNone(manager.process)

    def test_running_service_is_reused_without_claiming_its_service_or_models(self):
        manager = ollama_lifecycle.OllamaLifecycle(self.config)
        starter = Mock()
        with (
            patch.object(ollama_lifecycle, "find_ollama_executable") as find,
            patch.object(ollama_lifecycle, "ollama_ready", return_value=True) as probe,
            patch.object(ollama_lifecycle, "_create_job") as create,
        ):
            manager.start(starter)
            manager.stop()
        starter.assert_not_called()
        find.assert_not_called()
        create.assert_not_called()
        probe.assert_called_once()

    def test_server_start_timeout_allows_cleanup(self):
        manager = ollama_lifecycle.OllamaLifecycle(self.config)
        starter = Mock(return_value=Mock(pid=42))
        with (
            patch.object(ollama_lifecycle, "find_ollama_executable", return_value=self.executable),
            patch.object(ollama_lifecycle, "ollama_ready", return_value=False),
        ):
            with self.assertRaisesRegex(RuntimeError, "timeout"):
                manager.start(starter, timeout=0)
            manager.stop()
        self.assertEqual(starter.call_args.args[0][-2:], [str(self.executable), "serve"])
        starter.return_value.wait.assert_called_once()

    def test_remote_configuration_never_starts_or_stops_local_ollama(self):
        self.write_config("http://192.0.2.1:11434")
        manager = ollama_lifecycle.OllamaLifecycle(self.config)
        starter = Mock()
        with patch.object(ollama_lifecycle, "ollama_ready") as probe:
            manager.start(starter)
            manager.stop()
        starter.assert_not_called()
        probe.assert_not_called()

    def test_ipv6_endpoint_keeps_its_bind_address(self):
        self.write_config("http://[::1]:11435")
        self.assertEqual(ollama_lifecycle.local_ollama_url(self.config), "http://[::1]:11435")

    def test_start_can_be_cancelled_and_cleaned_up(self):
        manager = ollama_lifecycle.OllamaLifecycle(self.config)
        process = Mock(pid=42)
        with (
            patch.object(ollama_lifecycle, "find_ollama_executable", return_value=self.executable),
            patch.object(ollama_lifecycle, "ollama_ready", return_value=False),
        ):
            with self.assertRaisesRegex(RuntimeError, "cancelled"):
                manager.start(Mock(return_value=process), cancelled=lambda: True)
            manager.stop()
        process.wait.assert_called_once()

    @unittest.skipUnless(os.name == "nt", "Windows job ownership")
    def test_spawn_failure_releases_job(self):
        import pywintypes
        import win32job

        manager = ollama_lifecycle.OllamaLifecycle(self.config)
        start = Mock(side_effect=OSError("spawn failed"))
        with (
            patch.object(ollama_lifecycle, "find_ollama_executable", return_value=self.executable),
            patch.object(ollama_lifecycle, "ollama_ready", return_value=False),
        ):
            with self.assertRaises(OSError):
                manager.start(start)
            manager.stop()
        job_name = start.call_args.args[0][2]
        with self.assertRaises(pywintypes.error) as failure:
            win32job.OpenJobObject(win32job.JOB_OBJECT_QUERY, False, job_name)
        self.assertEqual(failure.exception.winerror, 2)  # ERROR_FILE_NOT_FOUND

    @unittest.skipUnless(os.name == "nt", "Windows job ownership")
    def test_owned_runner_exits_even_when_server_already_exited_and_peer_stays_alive(self):
        import win32api
        import win32con
        import win32event

        marker = self.root / "runner.pid"
        leave = self.root / "exit-server"
        runner = "import os, pathlib, sys, time; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(60)"
        server = (
            "import pathlib, subprocess, sys, time\n"
            "subprocess.Popen([sys.executable, '-c', *sys.argv[1:3]], creationflags=subprocess.CREATE_NO_WINDOW)\n"
            "while not pathlib.Path(sys.argv[3]).exists(): time.sleep(0.02)"
        )
        python = sys._base_executable
        peer = subprocess.Popen([python, "-c", "import time; time.sleep(60)"], creationflags=subprocess.CREATE_NO_WINDOW)
        self.addCleanup(peer.wait, 5)
        self.addCleanup(peer.kill)
        manager = ollama_lifecycle.OllamaLifecycle(self.config)
        self.addCleanup(manager.stop)

        def start(command, component, **kwargs):
            return glossa_launcher.start_process(
                [*command[:-2], python, "-c", server, runner, str(marker), str(leave)], component, **kwargs
            )

        with (
            patch.object(ollama_lifecycle, "find_ollama_executable", return_value=self.executable),
            patch.object(ollama_lifecycle, "ollama_ready", side_effect=lambda url: marker.exists() and marker.stat().st_size > 0),
        ):
            manager.start(start)
        handle = win32api.OpenProcess(win32con.SYNCHRONIZE, False, int(marker.read_text()))
        self.addCleanup(handle.Close)
        self.assertEqual(win32event.WaitForSingleObject(handle, 0), win32event.WAIT_TIMEOUT)
        leave.touch()
        self.assertEqual(manager.process.wait(10), 0)
        manager.stop()
        self.assertEqual(win32event.WaitForSingleObject(handle, 5000), win32event.WAIT_OBJECT_0)
        self.assertIsNone(peer.poll())

    def test_health_probe_requires_ollama_version_payload(self):
        response = MagicMock(status=200)
        response.__enter__.return_value = response
        opener = Mock()
        opener.open.return_value = response
        with patch.object(ollama_lifecycle.urllib.request, "build_opener", return_value=opener):
            response.read.return_value = b'{"version":"0.35.1"}'
            self.assertTrue(ollama_lifecycle.ollama_ready("http://127.0.0.1:11434"))
            response.read.return_value = b'[]'
            self.assertFalse(ollama_lifecycle.ollama_ready("http://127.0.0.1:11434"))

    @unittest.skipUnless(os.name == "nt", "Windows job ownership")
    def test_abrupt_launcher_exit_releases_live_runner(self):
        import win32api
        import win32con
        import win32event

        # A separate owner can disappear without running Python finally blocks.
        controller = dedent("""\
            import os, sys, time, uuid
            from pathlib import Path
            import ollama_lifecycle
            from glossa_launcher import start_process
            name = "Local\\\\GlossaOllama-" + uuid.uuid4().hex
            job = ollama_lifecycle._create_job(name)
            runner = "import os, pathlib, sys, time; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(60)"
            start_process([sys.executable, ollama_lifecycle.__file__, name, sys._base_executable,
                           "-c", runner, sys.argv[1]], "ollama")
            while not Path(sys.argv[2]).exists():
                time.sleep(0.02)
            os._exit(17)
        """)
        marker, crash = self.root / "runner.pid", self.root / "crash"
        owner = glossa_launcher.start_process([sys.executable, "-c", controller, str(marker), str(crash)])
        self.addCleanup(owner.wait, 10)
        self.addCleanup(crash.touch)
        deadline = time.monotonic() + 10
        while not (marker.exists() and marker.stat().st_size) and time.monotonic() < deadline:
            time.sleep(0.02)
        handle = win32api.OpenProcess(win32con.SYNCHRONIZE, False, int(marker.read_text()))
        self.addCleanup(handle.Close)
        self.assertEqual(win32event.WaitForSingleObject(handle, 0), win32event.WAIT_TIMEOUT)
        crash.touch()
        self.assertEqual(owner.wait(10), 17)
        self.assertEqual(win32event.WaitForSingleObject(handle, 5000), win32event.WAIT_OBJECT_0)


class LauncherLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.manager = Mock()
        for name, value in (
            ("ensure_api_token", None), ("hide_parent_console", None),
            ("acquire_single_instance", 123), ("release_single_instance", None),
            ("clear_marker", None), ("create_shutdown_event", 456),
            ("close_shutdown_event", None), ("shutdown_requested", False),
            ("OllamaLifecycle", self.manager),
        ):
            patcher = patch.object(glossa_launcher, name, return_value=value)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    def test_normal_exit_closes_ollama_after_glossa(self):
        backend = Mock(pid=100)
        desktop = Mock(pid=200)
        desktop.poll.return_value = 0
        with (
            patch.object(glossa_launcher, "start_process", side_effect=[backend, desktop]),
            patch.object(glossa_launcher, "wait_for_backend", return_value=True),
            patch.object(glossa_launcher, "terminate") as terminate,
        ):
            calls = Mock()
            calls.attach_mock(terminate, "terminate")
            calls.attach_mock(self.manager.stop, "stop")
            self.assertEqual(glossa_launcher.main(), 0)
        self.assertEqual([call[0] for call in calls.mock_calls], ["terminate", "terminate", "stop"])
        self.manager.start.assert_called_once()
        self.release_single_instance.assert_called_once_with(123)

    def test_backend_failure_also_closes_ollama(self):
        backend = Mock(pid=100)
        with (
            patch.object(glossa_launcher, "start_process", return_value=backend),
            patch.object(glossa_launcher, "wait_for_backend", return_value=False),
            patch.object(glossa_launcher, "terminate") as terminate,
        ):
            self.assertEqual(glossa_launcher.main(), 1)
        terminate.assert_called_once_with(backend)
        self.manager.stop.assert_called_once()

    def test_desktop_creation_error_cleans_up_backend_and_ollama(self):
        backend = Mock(pid=100)
        with (
            patch.object(glossa_launcher, "start_process", side_effect=[backend, OSError("failed")]),
            patch.object(glossa_launcher, "wait_for_backend", return_value=True),
            patch.object(glossa_launcher, "terminate") as terminate,
        ):
            with self.assertRaises(OSError):
                glossa_launcher.main()
        terminate.assert_called_once_with(backend)
        self.manager.stop.assert_called_once()

    def test_ollama_start_error_cleans_up_and_releases_mutex(self):
        self.manager.start.side_effect = RuntimeError("timeout")
        with patch.object(glossa_launcher, "start_process") as start:
            with self.assertRaises(RuntimeError):
                glossa_launcher.main()
        start.assert_not_called()
        self.manager.stop.assert_called_once()
        self.release_single_instance.assert_called_once_with(123)

    def test_repeated_launch_only_recovers_existing_window(self):
        self.acquire_single_instance.return_value = None
        with patch.object(glossa_launcher, "recover_existing_instance") as recover:
            self.assertEqual(glossa_launcher.main(), 0)
        recover.assert_called_once()
        self.OllamaLifecycle.assert_not_called()
        self.manager.stop.assert_not_called()


if __name__ == "__main__":
    unittest.main()
