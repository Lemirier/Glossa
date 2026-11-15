from __future__ import annotations

import threading
import time
import unittest

from PySide6.QtCore import QCoreApplication, QObject, Slot

from global_hotkey import (
    DEFAULT_HOTKEY,
    ERROR_HOTKEY_ALREADY_REGISTERED,
    MOD_ALT,
    MOD_CONTROL,
    MOD_NOREPEAT,
    GlobalHotkey,
    HotkeyState,
)


class FakeBackend:
    def __init__(
        self,
        *,
        registration_ok: bool = True,
        error_code: int | None = None,
        activate_once: bool = False,
        exception: Exception | None = None,
    ) -> None:
        self.registration_ok = registration_ok
        self.error_code = error_code
        self.activate_once = activate_once
        self.exception = exception
        self.stop_calls = 0
        self.spec = None
        self.hotkey_id = None

    def run(
        self,
        spec,
        hotkey_id,
        stop_requested,
        on_registration,
        on_activation,
    ) -> None:
        self.spec = spec
        self.hotkey_id = hotkey_id
        if self.exception is not None:
            raise self.exception
        on_registration(self.registration_ok, self.error_code)
        if not self.registration_ok:
            return
        if self.activate_once:
            on_activation()
        while not stop_requested.wait(0.005):
            pass

    def request_stop(self) -> None:
        self.stop_calls += 1


class ActivationReceiver(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.thread_ids: list[int] = []

    @Slot()
    def receive(self) -> None:
        self.thread_ids.append(threading.get_ident())


class GlobalHotkeyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def pump_until(self, predicate, timeout: float = 1.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return True
            time.sleep(0.005)
        self.app.processEvents()
        return bool(predicate())

    def test_default_shortcut_is_ctrl_alt_g_without_key_repeat(self):
        self.assertEqual(DEFAULT_HOTKEY.virtual_key, ord("G"))
        self.assertEqual(DEFAULT_HOTKEY.display_name, "Ctrl+Alt+G")
        self.assertTrue(DEFAULT_HOTKEY.modifiers & MOD_CONTROL)
        self.assertTrue(DEFAULT_HOTKEY.modifiers & MOD_ALT)
        self.assertTrue(DEFAULT_HOTKEY.modifiers & MOD_NOREPEAT)

    def test_registration_activation_bridge_and_clean_shutdown(self):
        backend = FakeBackend(activate_once=True)
        hotkey = GlobalHotkey(
            platform_name="win32",
            backend_factory=lambda: backend,
        )
        receiver = ActivationReceiver()
        hotkey.activated.connect(receiver.receive)
        self.addCleanup(hotkey.close)

        main_thread_id = threading.get_ident()
        self.assertTrue(hotkey.enable())
        status = hotkey.wait_until_ready()

        self.assertEqual(status.state, HotkeyState.REGISTERED)
        self.assertTrue(hotkey.is_registered)
        self.assertTrue(self.pump_until(lambda: len(receiver.thread_ids) == 1))
        self.assertEqual(receiver.thread_ids, [main_thread_id])

        self.assertTrue(hotkey.disable())
        self.assertEqual(backend.stop_calls, 1)
        self.assertEqual(hotkey.status.state, HotkeyState.STOPPED)
        self.assertFalse(hotkey.is_running)

    def test_conflict_is_reported_separately_from_generic_failure(self):
        conflict = FakeBackend(
            registration_ok=False,
            error_code=ERROR_HOTKEY_ALREADY_REGISTERED,
        )
        hotkey = GlobalHotkey(
            platform_name="win32",
            backend_factory=lambda: conflict,
        )
        self.addCleanup(hotkey.close)

        self.assertTrue(hotkey.enable())
        status = hotkey.wait_until_ready()

        self.assertEqual(status.state, HotkeyState.CONFLICT)
        self.assertEqual(status.error_code, ERROR_HOTKEY_ALREADY_REGISTERED)
        self.assertIn("占用", status.message)
        self.assertFalse(hotkey.is_registered)

        failure = FakeBackend(registration_ok=False, error_code=5)
        failed_hotkey = GlobalHotkey(
            platform_name="win32",
            backend_factory=lambda: failure,
        )
        self.addCleanup(failed_hotkey.close)

        self.assertTrue(failed_hotkey.enable())
        failed_status = failed_hotkey.wait_until_ready()
        self.assertEqual(failed_status.state, HotkeyState.FAILED)
        self.assertEqual(failed_status.error_code, 5)

    def test_worker_exception_becomes_failure_status(self):
        backend = FakeBackend(exception=RuntimeError("boom"))
        hotkey = GlobalHotkey(
            platform_name="win32",
            backend_factory=lambda: backend,
        )
        self.addCleanup(hotkey.close)

        with self.assertLogs("glossa.global_hotkey", level="ERROR") as captured:
            self.assertTrue(hotkey.enable())
            status = hotkey.wait_until_ready()

        self.assertEqual(status.state, HotkeyState.FAILED)
        self.assertIn("RuntimeError", status.message)
        self.assertIn("global_hotkey_worker_failed", "\n".join(captured.output))

    def test_non_windows_platform_degrades_without_starting_a_thread(self):
        factory_called = False

        def backend_factory():
            nonlocal factory_called
            factory_called = True
            return FakeBackend()

        hotkey = GlobalHotkey(
            platform_name="linux",
            backend_factory=backend_factory,
        )

        self.assertFalse(hotkey.enable())
        self.assertEqual(hotkey.status.state, HotkeyState.UNSUPPORTED)
        self.assertFalse(factory_called)
        self.assertFalse(hotkey.is_running)
        self.assertTrue(hotkey.disable())

    def test_enable_is_idempotent_while_registered(self):
        backend = FakeBackend()
        factory_calls = 0

        def backend_factory():
            nonlocal factory_calls
            factory_calls += 1
            return backend

        hotkey = GlobalHotkey(
            platform_name="win32",
            backend_factory=backend_factory,
        )
        self.addCleanup(hotkey.close)

        self.assertTrue(hotkey.enable())
        self.assertEqual(hotkey.wait_until_ready().state, HotkeyState.REGISTERED)
        self.assertTrue(hotkey.enable())
        self.assertEqual(factory_calls, 1)

    def test_can_bind_cleanup_to_qt_application(self):
        hotkey = GlobalHotkey(platform_name="linux")

        self.assertTrue(hotkey.bind_to_application_shutdown(self.app))
        self.assertTrue(hotkey.bind_to_application_shutdown(self.app))


if __name__ == "__main__":
    unittest.main()
