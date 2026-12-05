import io
import math
import os
import struct
import threading
import unittest
import wave
from unittest.mock import Mock, call, patch

import glossa_sound


class DesktopSoundTests(unittest.TestCase):
    def test_four_quiet_distinct_pcm_cues_are_cached_in_memory(self):
        names = ("maple_switch", "sovereign_enter", "astra_resonance", "reply_done")
        waves = []
        for name in names:
            with self.subTest(name=name):
                wav = glossa_sound._wave_bytes(name)
                self.assertIs(glossa_sound._wave_bytes(name), wav)
                with wave.open(io.BytesIO(wav)) as source:
                    self.assertEqual((source.getnchannels(), source.getsampwidth()), (1, 2))
                    count = source.getnframes()
                    self.assertGreater(count / source.getframerate(), .1)
                    self.assertLess(count / source.getframerate(), .5)
                    pcm = struct.unpack(f"<{count}h", source.readframes(count))
                self.assertEqual((pcm[0], pcm[-1]), (0, 0))
                self.assertGreater(max(pcm), 300)
                self.assertLess(max(map(abs, pcm)), 3277)
                self.assertLess(math.sqrt(sum(x * x for x in pcm) / count), 983)
                waves.append(wav)
        self.assertEqual(len(set(waves)), len(names))

    def test_muted_offscreen_and_missing_backend_never_schedule_playback(self):
        for enabled, platform, backend, name in (
            (False, "windows", Mock(), "reply_done"),
            (True, "offscreen", Mock(), "maple_switch"),
            (True, "windows", None, "sovereign_enter"),
            (True, "windows", Mock(), "unknown"),
        ):
            with (
                self.subTest(platform=platform, enabled=enabled, name=name),
                patch.dict(os.environ, QT_QPA_PLATFORM=platform),
                patch.object(glossa_sound, "winsound", backend),
                patch.object(glossa_sound.threading, "Thread") as worker,
            ):
                glossa_sound.play_sound(name, enabled=enabled)
                worker.assert_not_called()

    def test_windows_async_request_and_cpython_memory_fallback_use_same_buffer(self):
        backend = Mock(SND_MEMORY=4, SND_ASYNC=1, SND_NODEFAULT=2)
        wav = glossa_sound._wave_bytes("reply_done")
        with patch.object(glossa_sound, "winsound", backend):
            glossa_sound._play("reply_done")
            backend.PlaySound.assert_called_once_with(wav, 7)
            backend.PlaySound.reset_mock()
            backend.PlaySound.side_effect = [
                RuntimeError("Cannot play asynchronously from memory"),
                OSError("device unavailable"),
            ]
            glossa_sound._play("reply_done")
            self.assertEqual(backend.PlaySound.call_args_list, [call(wav, 7), call(wav, 6)])

    def test_synthesis_and_playback_run_off_the_caller_thread(self):
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        workers = []

        def hold(name):
            workers.append((name, threading.current_thread()))
            entered.set()
            release.wait(2)
            finished.set()

        with (patch.dict(os.environ, QT_QPA_PLATFORM="windows"),
              patch.object(glossa_sound, "winsound", Mock()),
              patch.object(glossa_sound, "_play", side_effect=hold)):
            try:
                glossa_sound.play_sound("astra_resonance")
                self.assertTrue(entered.wait(2))
                self.assertFalse(finished.is_set())
                self.assertEqual(workers[0][0], "astra_resonance")
                self.assertIsNot(workers[0][1], threading.current_thread())
            finally:
                release.set()
                self.assertTrue(finished.wait(2))
