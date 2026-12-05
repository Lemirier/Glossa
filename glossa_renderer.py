from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Mapping

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)

from chat_modes import MODE_CYCLE, normalize_mode
from glossa_maple import MapleCompanion
from glossa_sovereign_fx import SovereignEffects, smooth, unit


BASE_DIR = Path(__file__).resolve().parent
GLOSSA_ASSET_DIR = BASE_DIR / "assets" / "glossa"
GLOSSA_SPEECH_BUBBLE_PATH = GLOSSA_ASSET_DIR / "glossa_speech_bubble.png"
CHARACTER_Y_OFFSET = 140.0
CHARACTER_FRAME = QRectF(31, 132, 390, 390)
CHARACTER_SPRITE_FILES = {
    (mode, state): f"glossa_{mode}_{pose}.png"
    for mode in MODE_CYCLE
    for state, pose in (("normal", "idle"), ("thinking", "thinking"))
}

RenderStrategy = Literal["glossa_sprites", "branded_fallback"]


def _load_image(path: Path) -> QImage:
    return QImage(str(path)) if path.exists() else QImage()


def _load_alpha_bounds(path: Path) -> QRectF:
    """Read the visible-pixel box once without scanning millions of pixels in Python."""

    try:
        from PIL import Image as PILImage

        with PILImage.open(path) as image:
            alpha = image.getchannel("A") if "A" in image.getbands() else None
            box = alpha.getbbox() if alpha is not None else image.getbbox()
    except (OSError, ValueError):
        return QRectF()
    if not box:
        return QRectF()
    left, top, right, bottom = box
    return QRectF(float(left), float(top), float(right - left), float(bottom - top))


@dataclass(frozen=True, slots=True)
class GlossaAssets:
    """Decoded Glossa character assets, independent from the QWidget layer."""

    character_sprites: Mapping[tuple[str, str], QImage] = field(default_factory=dict)
    character_bounds: Mapping[tuple[str, str], QRectF] = field(default_factory=dict)

    @classmethod
    def load(cls, base_dir: Path = BASE_DIR) -> "GlossaAssets":
        asset_dir = base_dir / "assets" / "glossa"
        sprite_paths = {key: asset_dir / name for key, name in CHARACTER_SPRITE_FILES.items()}
        original_sprites = {key: _load_image(path) for key, path in sprite_paths.items()}
        sprites = {}
        character_bounds: dict[tuple[str, str], QRectF] = {}
        for key, path in sprite_paths.items():
            bounds = _load_alpha_bounds(path)
            image = original_sprites[key]
            # The first three sets face away from the controls in the source art.
            # The fourth set is composed in its final orientation.
            if key[0] != "takeover" and not image.isNull():
                image = image.flipped(Qt.Horizontal)
                if not bounds.isNull():
                    bounds.moveLeft(image.width() - bounds.right())
            sprites[key] = image
            character_bounds[key] = bounds
        return cls(
            character_sprites=sprites,
            character_bounds=character_bounds,
        )

    def has_any_character_sprite(self) -> bool:
        return any(not image.isNull() for image in self.character_sprites.values())

    def has_complete_character_set(self) -> bool:
        return all(not self.character_sprites.get(key, QImage()).isNull() for key in CHARACTER_SPRITE_FILES)


@dataclass(frozen=True, slots=True)
class GlossaRenderState:
    """One immutable animation snapshot consumed by :class:`GlossaRenderer`."""

    phase: float = 0.0
    breath: float = 0.0
    mode: str = "normal"
    previous_mode: str = "normal"
    mode_switching: bool = False
    companion_hover: bool = False
    companion_signal: str = "mode"
    visual_state: str = "normal"
    previous_visual_state: str = "normal"
    transition_progress: float = 1.0
    maple_age: float = math.inf
    maple_quiver: float = math.inf
    reduced_motion: bool = False
    transition_raw_progress: float | None = None
    astra_resonance: float = 1.0
    astra_xhigh: bool = False


class GlossaRenderer:
    """Paint the Glossa girl and her maple branch without owning a QWidget."""

    def __init__(self, assets: GlossaAssets):
        self.assets = assets
        self.maple = MapleCompanion()
        self.mode_hit_area = QPainterPath()
        # The outermost swaying leaf reaches 80 logical pixels from the centre.
        self.mode_hit_area.addEllipse(self.mode_button_rect().adjusted(-11, -11, 11, 11))
        self._content_rect = self._calculate_content_rect()
        key = ("takeover", "normal")
        image = assets.character_sprites.get(key, QImage())
        source = assets.character_bounds.get(key, QRectF())
        visible = self._mapped_bounds(image, source)
        if visible.isEmpty():
            visible = CHARACTER_FRAME.translated(0, CHARACTER_Y_OFFSET)
        self.sovereign = SovereignEffects(visible, self.mode_button_rect(), image, source)

    def content_rect(self) -> QRectF:
        """Stable visible bounds used to anchor chrome to Glossa, not her window."""

        return QRectF(self._content_rect)

    @staticmethod
    def _mapped_bounds(image: QImage, source: QRectF) -> QRectF:
        if image.isNull() or source.isEmpty():
            return QRectF()
        target = CHARACTER_FRAME.translated(0, CHARACTER_Y_OFFSET)
        return QRectF(
            target.x() + source.x() / image.width() * target.width(),
            target.y() + source.y() / image.height() * target.height(),
            source.width() / image.width() * target.width(),
            source.height() / image.height() * target.height(),
        )

    def _calculate_content_rect(self) -> QRectF:
        combined = QRectF()
        for key, image in self.assets.character_sprites.items():
            source = self.assets.character_bounds.get(key, QRectF())
            mapped = self._mapped_bounds(image, source)
            if not mapped.isEmpty():
                combined = combined.united(mapped)

        if combined.isNull():
            combined = QRectF(80, 260, 420, 390)
        return combined.united(self.mode_button_rect()).adjusted(-8, -8, 8, 8)

    @staticmethod
    def mode_button_rect() -> QRectF:
        return QRectF(366, 270 + CHARACTER_Y_OFFSET, 142, 142)

    def render(self, painter: QPainter, state: GlossaRenderState) -> None:
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.setPen(Qt.NoPen)
        t = pulse = 1.
        if state.mode == "takeover" and not state.reduced_motion:
            if state.previous_mode != state.mode:
                raw = state.transition_raw_progress
                t = max(0., min(1., state.transition_progress if raw is None else raw))
            pulse = state.astra_resonance

        layers = 0 < t < 1 or 0 < pulse < 1
        if layers:
            self.sovereign.paint_backdrop(painter, t, pulse, state.astra_xhigh)
        if t < 1 and not self.character_sprite_for(state.mode, state.visual_state).isNull():
            self._draw_arrival(painter, state, t)
        else:
            painter.save()
            painter.translate(0, CHARACTER_Y_OFFSET)
            self.draw_character(painter, state)
            painter.restore()
        if layers:
            self.sovereign.paint_foreground(painter, t, pulse, state.astra_xhigh)
        self.draw_mode_button(painter, state)

    def _draw_arrival(self, painter: QPainter, state: GlossaRenderState, t: float) -> None:
        if t < .26:
            retreat = smooth(unit(t, 0, .26))
            old = self.character_sprite_for(state.previous_mode, state.previous_visual_state)
            painter.save()
            painter.translate(0, CHARACTER_Y_OFFSET)
            self.draw_character_sprite(painter, old, 1 - retreat, state.phase, state.breath,
                                       1 - .04 * retreat, 0.)
            frost = .10 * math.sin(math.pi * retreat) * (1 - retreat)
            if frost > 0 and not old.isNull():
                self.draw_character_sprite(painter, self.sovereign.silhouette(old), frost,
                                           state.phase, state.breath, 1 - .04 * retreat, 0.)
            painter.restore()
        elif t > .40:
            sprite = self.character_sprite_for(state.mode, state.visual_state)
            u = unit(t, .40, .68)
            settle = 1 - (1 - u) ** 3
            offset = -18 * (1 - settle) + 1.7 * math.sin(math.pi * unit(u, .45, 1)) ** 2
            bounds = self._sprite_target(state.breath, .96 + .04 * settle, offset)
            bounds.translate(0, CHARACTER_Y_OFFSET)
            painter.save()
            self._breathe(painter, bounds, state.phase)
            self.sovereign.paint_reveal(painter, sprite, bounds, t)
            painter.restore()

    def render_strategy(self) -> RenderStrategy:
        if self.assets.has_any_character_sprite():
            return "glossa_sprites"
        return "branded_fallback"

    def character_sprite_for(self, mode: str, state: str) -> QImage:
        normalized_mode = normalize_mode(mode)
        normalized_state = "thinking" if state == "thinking" else "normal"
        candidates = (
            (normalized_mode, normalized_state),
            (normalized_mode, "normal"),
            ("normal", normalized_state),
            ("normal", "normal"),
            ("serious", "normal"),
        )
        for key in candidates:
            image = self.assets.character_sprites.get(key, QImage())
            if not image.isNull():
                return image
        for image in self.assets.character_sprites.values():
            if not image.isNull():
                return image
        return QImage()

    def draw_character(self, painter: QPainter, state: GlossaRenderState) -> None:
        current = self.character_sprite_for(state.mode, state.visual_state)
        if current.isNull():
            self.draw_branded_fallback(painter, state)
            return

        previous = self.character_sprite_for(state.previous_mode, state.previous_visual_state)
        changed = (state.previous_mode, state.previous_visual_state) != (
            state.mode,
            state.visual_state,
        )
        entering = state.mode == "takeover" and state.previous_mode != state.mode
        if state.transition_progress < 1.0 and changed and not entering and not previous.isNull() and not state.reduced_motion:
            progress = state.transition_progress
            self.draw_character_sprite(
                painter,
                previous,
                1.0 - progress,
                state.phase,
                state.breath,
                1.0 - 0.018 * progress,
                -2.0 * progress,
            )
            self.draw_character_sprite(
                painter,
                current,
                progress,
                state.phase,
                state.breath,
                0.972 + 0.028 * progress,
                5.0 * (1.0 - progress),
            )
            return
        self.draw_character_sprite(
            painter,
            current,
            1.0,
            0 if state.reduced_motion else state.phase,
            0 if state.reduced_motion else state.breath,
            1.0,
            0.0,
        )

    @staticmethod
    def draw_character_sprite(
        painter: QPainter,
        sprite: QImage,
        opacity: float,
        phase: float,
        breath: float,
        scale: float,
        y_offset: float,
    ) -> None:
        if sprite.isNull() or opacity <= 0.0:
            return
        bounds = GlossaRenderer._sprite_target(breath, scale, y_offset)
        painter.save()
        painter.setOpacity(max(0.0, min(1.0, opacity)))
        GlossaRenderer._breathe(painter, bounds, phase)
        painter.drawImage(bounds, sprite)
        painter.restore()

    @staticmethod
    def _sprite_target(breath: float, scale: float, y_offset: float) -> QRectF:
        size = CHARACTER_FRAME.width() * scale
        bounds = QRectF(0, 0, size, size)
        bounds.moveCenter(CHARACTER_FRAME.center() + QPointF(0., breath * .45 + y_offset))
        return bounds

    @staticmethod
    def _breathe(painter: QPainter, bounds: QRectF, phase: float) -> None:
        anchor = QPointF(bounds.center().x(), bounds.bottom() - 18)
        painter.translate(anchor)
        painter.rotate(math.sin(phase * 1.25) * 0.16)
        painter.scale(
            1.0 + math.sin(phase * 1.7) * 0.0025,
            1.0 + math.sin(phase * 1.7) * 0.0035,
        )
        painter.translate(-anchor)

    @staticmethod
    def draw_branded_fallback(painter: QPainter, state: GlossaRenderState) -> None:
        """Remain visibly Glossa-branded if all character files are unavailable."""

        center = QPointF(226.0, 324.0 + state.breath)
        glow = QRadialGradient(center, 176)
        glow.setColorAt(0.0, QColor(255, 222, 166, 112))
        glow.setColorAt(0.68, QColor(255, 136, 55, 42))
        glow.setColorAt(1.0, QColor(255, 90, 20, 0))
        painter.setBrush(glow)
        painter.drawEllipse(QRectF(center.x() - 176, center.y() - 176, 352, 352))

        card = QRectF(center.x() - 126, center.y() - 114, 252, 228)
        card_path = QPainterPath()
        card_path.addRoundedRect(card, 34, 34)
        card_gradient = QLinearGradient(card.topLeft(), card.bottomRight())
        card_gradient.setColorAt(0.0, QColor(54, 39, 37, 240))
        card_gradient.setColorAt(1.0, QColor(24, 20, 25, 246))
        painter.fillPath(card_path, card_gradient)
        painter.setPen(QPen(QColor(255, 178, 92, 210), 3))
        painter.drawPath(card_path)

        painter.setPen(QColor(255, 224, 188))
        painter.setFont(QFont("Microsoft YaHei", 30, QFont.Bold))
        painter.drawText(card.adjusted(12, 34, -12, -72), Qt.AlignCenter, "Glossa")
        painter.setPen(QColor(239, 195, 151, 220))
        painter.setFont(QFont("Microsoft YaHei", 12))
        painter.drawText(card.adjusted(16, 116, -16, -24), Qt.AlignCenter, "角色资源等待加载")
        painter.setPen(Qt.NoPen)

    def draw_mode_button(self, painter: QPainter, state: GlossaRenderState) -> None:
        self.maple.paint(painter, self.mode_button_rect(), state)
