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
from glossa_pet_motion import PetMotion, PetPlayback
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
    animation_root: Path | None = None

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
            animation_root=asset_dir / "anim",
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
    pet_stage: str | None = None
    pet_elapsed: float | None = None
    pet_output: float = 0.
    pet_clip: str | None = None
    pet_origin_elapsed: float = 0.
    previous_pet: PetPlayback | None = None
    previous_pet_output: float = 0.
    drag_lean: float = 0.
    pat_progress: float = 1.
    drag_vertical: float = 0.


class GlossaRenderer:
    """Paint the Glossa girl and her maple branch without owning a QWidget."""

    def __init__(self, assets: GlossaAssets):
        self.assets = assets
        self.maple = MapleCompanion()
        self.pet = PetMotion(assets.animation_root, self.mode_button_rect())
        self.pet.prepare_eyelids(assets.character_sprites)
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
        progress = self._switch_progress(state)
        t = progress if state.mode == "takeover" else 1.
        leaving = state.previous_mode == "takeover" and progress < 1.
        pulse = state.astra_resonance if state.mode == "takeover" and not state.reduced_motion else 1.

        layers = 0 < t < 1 or 0 < pulse < 1
        drawing = None
        pet_rise = 0.
        if layers:
            if t > .40 or 0 < pulse < 1:
                mode, _, play, output = self._pet_playback(state)
                drawing = self.pet.sample(mode, play, state.phase, output)
                frame = self._arrival_frame(t) if .40 < t < 1. else self._sprite_target(1., 0.)
                base = self._sprite_target(1., 0.)
                halo_y = self.sovereign.geometry.halo.y()
                pet_rise = drawing.registered_y(frame, (halo_y - base.top()) / base.height()) - halo_y
            self.sovereign.paint_backdrop(painter, t, pulse, state.astra_xhigh, pet_rise=pet_rise)
        if leaving:
            self.sovereign.paint_departure(painter, progress, foreground=False)
        self._draw_subject(painter, state, progress, drawing)
        if layers:
            self.sovereign.paint_foreground(painter, t, pulse, state.astra_xhigh, pet_rise=pet_rise)
        if leaving:
            self.sovereign.paint_departure(painter, progress, foreground=True)
        self.draw_mode_button(painter, state)

    @staticmethod
    def _switch_progress(state):
        if state.reduced_motion or state.previous_mode == state.mode:
            return 1.
        raw = state.transition_raw_progress
        return unit(state.transition_progress if raw is None else raw, 0., 1.)

    def _draw_subject(self, painter, state, progress, drawing=None, *, props=1.):
        if progress < 1. and not self.character_sprite_for(state.mode, state.visual_state).isNull():
            if state.mode == "takeover":
                self._draw_arrival(painter, state, progress, drawing, props)
                return
            if state.previous_mode == "takeover":
                self._draw_departing_subject(painter, state, progress, props)
                return
        self.draw_character(painter, state, drawing, props=props)

    def pet_hit_test(self, position, state):
        """Sample the currently visible cel, including its pose and gate aperture, on a click."""
        if self.mode_hit_area.contains(QPointF(position)) or not self.assets.has_any_character_sprite():
            return False
        pixel = QImage(1, 1, QImage.Format_ARGB32_Premultiplied)
        pixel.fill(Qt.transparent)
        with QPainter(pixel) as painter:
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(Qt.NoPen)
            painter.translate(-math.floor(position.x()), -math.floor(position.y()))
            self._draw_subject(painter, state, self._switch_progress(state), props=0.)
        return pixel.pixelColor(0, 0).alpha() >= 32

    def _arrival_frame(self, t):
        u = unit(t, .40, .68)
        settle = 1 - (1 - u) ** 3
        offset = -18 * (1 - settle) + 1.7 * math.sin(math.pi * unit(u, .45, 1)) ** 2
        return self._sprite_target(.96 + .04 * settle, offset)

    def _draw_arrival(self, painter, state, t, drawing, props):
        if t < .26:
            retreat = smooth(unit(t, 0, .26))
            old_frame = self._sprite_target(1 - .04 * retreat, 0.)
            painter.save()
            painter.setOpacity(painter.opacity() * (1 - retreat))
            self.sovereign.paint_frosted(
                painter, old_frame,
                lambda p, rect: self._paint_pet(p, state, rect, previous=True, strength=props),
                .10 * math.sin(math.pi * retreat),
            )
            painter.restore()
        elif t > .40:
            sprite = self.character_sprite_for(state.mode, state.visual_state)
            self.sovereign.paint_reveal(
                painter, sprite, self._arrival_frame(t), t,
                lambda p, rect: self._paint_pet(p, state, rect, strength=props * smooth(unit(t, .76, 1.)),
                                                drawing=drawing),
            )

    def _draw_departing_subject(self, painter, state, t, props):
        if t < .46:
            close = smooth(unit(t, 0., .46))
            # Fully open at t=0, this aperture splices exactly to the moving cel.
            target = self._sprite_target(1. - .045 * close, -3. * close)
            painter.save()
            painter.setOpacity(painter.opacity() * (1. - .45 * close))
            self.sovereign.paint_reveal(
                painter, self.character_sprite_for(state.previous_mode, state.previous_visual_state),
                target, .68 - .28 * close,
                lambda p, rect: self._paint_pet(p, state, rect, previous=True, strength=props * (1. - close)),
            )
            painter.restore()
        if t > .34:
            # Recover the warm silhouette promptly as the last cold facet closes.
            elapsed = unit(t, .34, 1.)
            return_light = smooth(1. - (1. - elapsed) ** 1.7)
            target = self._sprite_target(.983 + .017 * return_light, 4. * (1. - return_light))
            painter.save()
            painter.setOpacity(painter.opacity() * return_light)
            self._paint_pet(painter, state, target, strength=props)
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

    def _pet_playback(self, state, previous=False):
        if previous:
            mode, visual = normalize_mode(state.previous_mode), state.previous_visual_state
            playback = state.previous_pet
            output = state.previous_pet_output
        else:
            mode, visual = normalize_mode(state.mode), state.visual_state
            output = state.pet_output
            playback = None
            if state.pet_stage is not None:
                elapsed = state.phase if state.pet_elapsed is None else state.pet_elapsed
                playback = PetPlayback(state.pet_stage, elapsed, state.pet_clip, state.pet_origin_elapsed)
            elif (mode == state.previous_mode and visual != state.previous_visual_state
                  and state.transition_progress < 1.):
                stage = "enter_thinking" if visual == "thinking" else "exit_thinking"
                playback = PetPlayback(stage, state.transition_progress * self.pet.duration(mode, stage))
        if playback is None:
            playback = PetPlayback("thinking" if visual == "thinking" else "idle", state.phase)
        return mode, visual, playback, output

    def _paint_pet(self, painter, state, frame, *, previous=False, strength=1., drawing=None):
        mode, visual, playback, output = self._pet_playback(state, previous)
        self.pet.paint(painter, mode, visual, playback, state.phase, output, frame,
                       self.character_sprite_for, state.reduced_motion, strength, drawing,
                       drag_lean=state.drag_lean, pat_progress=state.pat_progress,
                       drag_vertical=state.drag_vertical)

    def draw_character(self, painter: QPainter, state: GlossaRenderState, drawing=None, *, props=1.) -> None:
        current = self.character_sprite_for(state.mode, state.visual_state)
        if current.isNull():
            painter.save()
            painter.translate(0, CHARACTER_Y_OFFSET)
            self.draw_branded_fallback(painter, state)
            painter.restore()
            return
        switching = state.mode != state.previous_mode and "takeover" not in (state.mode, state.previous_mode)
        if switching and state.transition_progress < 1. and not state.reduced_motion:
            progress = state.transition_progress
            for previous, opacity, scale, offset in (
                (True, 1. - progress, 1. - .018 * progress, -2. * progress),
                (False, progress, .972 + .028 * progress, 5. * (1. - progress)),
            ):
                if opacity > 0.:
                    painter.save()
                    painter.setOpacity(painter.opacity() * opacity)
                    self._paint_pet(painter, state, self._sprite_target(scale, offset),
                                    previous=previous, strength=props)
                    painter.restore()
            return
        self._paint_pet(painter, state, self._sprite_target(1., 0.), drawing=drawing, strength=props)

    @staticmethod
    def _sprite_target(scale: float, y_offset: float) -> QRectF:
        size = CHARACTER_FRAME.width() * scale
        bounds = QRectF(0., 0., size, size)
        bounds.moveCenter(CHARACTER_FRAME.center() + QPointF(0., CHARACTER_Y_OFFSET + y_offset))
        return bounds

    @staticmethod
    def draw_branded_fallback(painter: QPainter, state: GlossaRenderState) -> None:
        """Remain visibly Glossa-branded if all character files are unavailable."""

        center = QPointF(226.0, 324.0 + (0. if state.reduced_motion else state.breath))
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
