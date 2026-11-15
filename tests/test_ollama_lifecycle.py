from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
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

    def test_start_waits_for_api_and_shutdown_stops_application(self):
        app = self.root / "ollama app.exe"
        app.touch()
        process = Mock(pid=42)
        process.poll.return_value = 0
        starter = Mock(return_value=process)
        manager = ollama_lifecycle.OllamaLifecycle(self.config)
        with (
            patch.object(ollama_lifecycle, "find_ollama_executable", return_value=self.executable),
            patch.object(ollama_lifecycle, "ollama_ready", side_effect=[False, False, True]),
            patch.object(ollama_lifecycle.time, "sleep"),
            patch.object(ollama_lifecycle, "stop_installed_ollama") as stop,
        ):
            manager.start(starter)
            self.assertTrue(manager.active)
            manager.stop()
            manager.stop()
        starter.assert_called_once_with(
            [str(app)], "ollama", extra_env={"OLLAMA_HOST": "127.0.0.1:11434"}
        )
        stop.assert_called_once_with(self.root)
        self.assertFalse(manager.active)

    def test_running_service_is_reused_and_still_closed_with_glossa(self):
        manager = ollama_lifecycle.OllamaLifecycle(self.config)
        starter = Mock()
        with (
            patch.object(ollama_lifecycle, "find_ollama_executable", return_value=self.executable),
            patch.object(ollama_lifecycle, "ollama_ready", return_value=True),
            patch.object(ollama_lifecycle, "stop_installed_ollama") as stop,
        ):
            manager.start(starter)
            manager.stop()
        starter.assert_not_called()
        stop.assert_called_once_with(self.root)

    def test_cli_fallback_and_timeout_allow_cleanup(self):
        manager = ollama_lifecycle.OllamaLifecycle(self.config)
        starter = Mock(return_value=Mock(pid=42))
        with (
            patch.object(ollama_lifecycle, "find_ollama_executable", return_value=self.executable),
            patch.object(ollama_lifecycle, "ollama_ready", return_value=False),
            patch.object(ollama_lifecycle, "stop_installed_ollama") as stop,
        ):
            with self.assertRaisesRegex(RuntimeError, "timeout"):
                manager.start(starter, timeout=0)
            manager.stop()
        self.assertEqual(starter.call_args.args[0], [str(self.executable), "serve"])
        stop.assert_called_once()

    def test_remote_configuration_never_starts_or_stops_local_ollama(self):
        self.write_config("http://192.0.2.1:11434")
        manager = ollama_lifecycle.OllamaLifecycle(self.config)
        starter = Mock()
        with patch.object(ollama_lifecycle, "stop_installed_ollama") as stop:
            manager.start(starter)
            manager.stop()
        starter.assert_not_called()
        stop.assert_not_called()

    def test_ipv6_endpoint_keeps_its_bind_address(self):
        self.write_config("http://[::1]:11435")
        self.assertEqual(ollama_lifecycle.local_ollama_url(self.config), "http://[::1]:11435")

    def test_start_can_be_cancelled_and_cleaned_up(self):
        manager = ollama_lifecycle.OllamaLifecycle(self.config)
        with (
            patch.object(ollama_lifecycle, "find_ollama_executable", return_value=self.executable),
            patch.object(ollama_lifecycle, "ollama_ready", return_value=False),
            patch.object(ollama_lifecycle, "stop_installed_ollama") as stop,
        ):
            with self.assertRaisesRegex(RuntimeError, "cancelled"):
                manager.start(Mock(return_value=Mock(pid=42)), cancelled=lambda: True)
            manager.stop()
        stop.assert_called_once()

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
