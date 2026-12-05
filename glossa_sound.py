"""Quiet desktop cues, synthesized as small mono PCM waves in memory."""
from __future__ import annotations

import io
import math
import os
import struct
import threading
import wave
from functools import lru_cache
from random import Random

try:
    import winsound
except ImportError:
    winsound = None


_RATE = 22_050
# Each impact excites a few modes: onset (s), frequency (Hz), amplitude,
# and decay time (s). Separate strikes stay audible at low playback levels.
_CUES = {
    "maple_switch": (.21, (
        (.000, 590, .052, .033), (.000, 1540, .024, .019),
        (.013, 890, .017, .047), (.037, 2180, .009, .025),
    )),
    "sovereign_enter": (.42, (
        (.000, 1370, .039, .100), (.000, 3190, .018, .052),
        (.022, 1775, .025, .096), (.012, 165, .031, .145),
    )),
    "astra_resonance": (.32, (
        (.000, 2090, .036, .071), (.000, 3270, .012, .047),
        (.032, 2785, .022, .095), (.032, 4160, .008, .047),
    )),
    "reply_done": (.16, (
        (.000, 1230, .044, .013), (.000, 3510, .020, .009),
        (.051, 1640, .030, .020), (.051, 2690, .012, .015),
    )),
}


@lru_cache(maxsize=len(_CUES))
def _wave_bytes(name: str) -> bytes:
    duration, modes = _CUES[name]
    frames = [0.] * round(duration * _RATE)
    for onset, frequency, amplitude, decay in modes:
        start = round(onset * _RATE)
        for i in range(start, len(frames)):
            t = (i - start) / _RATE
            attack = min(1., t / .0035)
            frames[i] += amplitude * attack * math.exp(-t / decay) * math.sin(math.tau * frequency * t)

    if name == "maple_switch":
        # A short, band-limited breath of air behind the wooden tap.
        grain = Random(81)
        fast = slow = 0.
        for i in range(len(frames)):
            pressure = grain.uniform(-1., 1.)
            fast += .34 * (pressure - fast)
            slow += .09 * (pressure - slow)
            t = i / _RATE
            frames[i] += .024 * (fast - slow) * min(1., t / .025) * math.exp(-t / .054)

    pcm = bytearray(2 * len(frames))
    for i, value in enumerate(frames):
        # Taper the last 16 ms down to an exact zero crossing.
        fade = min(1., (len(frames) - 1 - i) / (.016 * _RATE))
        struct.pack_into("<h", pcm, i * 2, round(32767 * value * fade))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as output:
        output.setparams((1, 2, _RATE, 0, "NONE", "not compressed"))
        output.writeframes(pcm)
    return buffer.getvalue()


def _play(name: str) -> None:
    wav = _wave_bytes(name)
    flags = winsound.SND_MEMORY | winsound.SND_NODEFAULT
    try:
        try:
            winsound.PlaySound(wav, flags | winsound.SND_ASYNC)
        except RuntimeError as error:
            # CPython rejects asynchronous memory playback before reaching WinMM.
            # The short-lived worker owns the buffer until synchronous playback ends.
            if "asynchronously from memory" not in str(error):
                return
            winsound.PlaySound(wav, flags)
    except (RuntimeError, OSError):
        pass  # No audio device, or it disappeared during playback.


def play_sound(name: str, *, enabled: bool = True) -> None:
    platform = os.environ.get("QT_QPA_PLATFORM", "").partition(":")[0].lower()
    if not enabled or platform == "offscreen" or winsound is None or name not in _CUES:
        return
    worker = threading.Thread(target=_play, args=(name,), daemon=True, name="GlossaSound")
    try:
        worker.start()
    except RuntimeError:
        pass  # The application may already be shutting down.
