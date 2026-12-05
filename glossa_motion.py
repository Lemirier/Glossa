from __future__ import annotations

import ctypes
import sys


def animations_enabled() -> bool:
    """Respect Windows 'Show animations in Windows' accessibility setting (SPI_GETCLIENTAREAANIMATION)."""
    if sys.platform != "win32":
        return True
    try:
        SPI_GETCLIENTAREAANIMATION = 0x1042
        enabled = ctypes.c_int(1)
        ok = ctypes.windll.user32.SystemParametersInfoW(
            SPI_GETCLIENTAREAANIMATION,
            0,
            ctypes.byref(enabled),
            0,
        )
        if not ok:
            return True
        return bool(enabled.value)
    except Exception:
        return True


class DampedSpring:
    """Lightweight 1D damped harmonic oscillator for the desktop pendulum and other UI motion."""

    def __init__(
        self,
        *,
        stiffness: float = 180.0,
        damping: float = 12.0,
        value: float = 0.0,
        target: float = 0.0,
    ) -> None:
        self.stiffness = float(stiffness)
        self.damping = float(damping)
        self.value = float(value)
        self.target = float(target)
        self.velocity = 0.0

    def impulse(self, velocity_delta: float) -> None:
        if not animations_enabled():
            self.value = self.target
            self.velocity = 0.0
            return
        self.velocity += float(velocity_delta)

    def set_target(self, target: float, *, immediate: bool = False) -> None:
        self.target = float(target)
        if immediate or not animations_enabled():
            self.value = self.target
            self.velocity = 0.0

    def step(self, dt: float) -> float:
        if not animations_enabled():
            self.value = self.target
            self.velocity = 0.0
            return self.value
        dt = max(0.001, min(0.05, float(dt)))
        displacement = self.value - self.target
        accel = -self.stiffness * displacement - self.damping * self.velocity
        self.velocity += accel * dt
        self.value += self.velocity * dt
        if abs(self.value - self.target) < 0.002 and abs(self.velocity) < 0.01:
            self.value = self.target
            self.velocity = 0.0
        return self.value

    @property
    def settled(self) -> bool:
        return abs(self.value - self.target) < 0.002 and abs(self.velocity) < 0.01
