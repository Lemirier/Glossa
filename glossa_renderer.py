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


BASE_DIR = Path(__file__).resolve().parent
GLOSSA_ASSET_DIR = BASE_DIR / "assets" / "glossa"
GLOSSA_NORMAL_IDLE_PATH = GLOSSA_ASSET_DIR / "glossa_normal_idle.png"
GLOSSA_NORMAL_THINKING_PATH = GLOSSA_ASSET_DIR / "glossa_normal_thinking.png"
GLOSSA_SERIOUS_IDLE_PATH = GLOSSA_ASSET_DIR / "glossa_serious_idle.png"
GLOSSA_SERIOUS_THINKING_PATH = GLOSSA_ASSET_DIR / "glossa_serious_thinking.png"
GLOSSA_FIRE_SPIRIT_PATH = GLOSSA_ASSET_DIR / "glossa_fire_spirit.png"
GLOSSA_SPEECH_BUBBLE_PATH = GLOSSA_ASSET_DIR / "glossa_speech_bubble.png"
CHARACTER_Y_OFFSET = 140.0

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
    fire_spirit: QImage = field(default_factory=QImage)
    fire_spirit_bounds: QRectF = field(default_factory=QRectF)

    @classmethod
    def load(cls, base_dir: Path = BASE_DIR) -> "GlossaAssets":
        asset_dir = base_dir / "assets" / "glossa"
        sprite_paths = {
            ("normal", "normal"): asset_dir / "glossa_normal_idle.png",
            ("normal", "thinking"): asset_dir / "glossa_normal_thinking.png",
            ("serious", "normal"): asset_dir / "glossa_serious_idle.png",
            ("serious", "thinking"): asset_dir / "glossa_serious_thinking.png",
        }
        original_sprites = {key: _load_image(path) for key, path in sprite_paths.items()}
        sprites = {
            key: image.flipped(Qt.Horizontal) if not image.isNull() else image
            for key, image in original_sprites.items()
        }
        character_bounds: dict[tuple[str, str], QRectF] = {}
        for key, path in sprite_paths.items():
            bounds = _load_alpha_bounds(path)
            image = original_sprites[key]
            if not bounds.isNull() and not image.isNull():
                bounds = QRectF(
                    image.width() - bounds.right(),
                    bounds.top(),
                    bounds.width(),
                    bounds.height(),
                )
            character_bounds[key] = bounds
        fire_path = asset_dir / "glossa_fire_spirit.png"
        return cls(
            character_sprites=sprites,
            character_bounds=character_bounds,
            fire_spirit=_load_image(fire_path),
            fire_spirit_bounds=_load_alpha_bounds(fire_path),
        )

    def has_any_character_sprite(self) -> bool:
        return any(not image.isNull() for image in self.character_sprites.values())

    def has_complete_character_set(self) -> bool:
        required = {
            ("normal", "normal"),
            ("normal", "thinking"),
            ("serious", "normal"),
            ("serious", "thinking"),
        }
        return all(not self.character_sprites.get(key, QImage()).isNull() for key in required)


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


class GlossaRenderer:
    """Paint the Glossa girl and her fire spirit without owning a QWidget."""

    def __init__(self, assets: GlossaAssets):
        self.assets = assets
        self._content_rect = self._calculate_content_rect()

    def content_rect(self) -> QRectF:
        """Stable visible bounds used to anchor chrome to Glossa, not her window."""

        return QRectF(self._content_rect)

    def _calculate_content_rect(self) -> QRectF:
        combined = QRectF()
        target = QRectF(0, 0, 390.0, 390.0)
        target.moveCenter(QPointF(226.0, 327.0))
        target.translate(0, CHARACTER_Y_OFFSET)
        for key, image in self.assets.character_sprites.items():
            source = self.assets.character_bounds.get(key, QRectF())
            if image.isNull() or source.isNull() or image.width() <= 0 or image.height() <= 0:
                continue
            mapped = QRectF(
                target.left() + source.left() / image.width() * target.width(),
                target.top() + source.top() / image.height() * target.height(),
                source.width() / image.width() * target.width(),
                source.height() / image.height() * target.height(),
            )
            combined = mapped if combined.isNull() else combined.united(mapped)

        fire = self.assets.fire_spirit
        fire_source = self.assets.fire_spirit_bounds
        if not fire.isNull() and not fire_source.isNull() and fire.width() > 0 and fire.height() > 0:
            # Reserve the largest hover/generation scale so the glow never gets
            # mistaken for free panel space.
            fire_bounds = self.mode_button_rect()
            fire_bounds = QRectF(0, 0, fire_bounds.width() * 1.11, fire_bounds.height() * 1.11)
            fire_bounds.moveCenter(self.mode_button_rect().center())
            fitted = self.fit_image_rect(fire, fire_bounds)
            mapped_fire = QRectF(
                fitted.left() + fire_source.left() / fire.width() * fitted.width(),
                fitted.top() + fire_source.top() / fire.height() * fitted.height(),
                fire_source.width() / fire.width() * fitted.width(),
                fire_source.height() / fire.height() * fitted.height(),
            )
            combined = mapped_fire if combined.isNull() else combined.united(mapped_fire)

        if combined.isNull():
            combined = QRectF(80, 260, 420, 390)
        return combined.adjusted(-8, -8, 8, 8)

    @staticmethod
    def mode_button_rect() -> QRectF:
        return QRectF(366, 270 + CHARACTER_Y_OFFSET, 142, 142)

    def render(self, painter: QPainter, state: GlossaRenderState) -> None:
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.setPen(Qt.NoPen)
        painter.save()
        painter.translate(0, CHARACTER_Y_OFFSET)
        self.draw_character(painter, state)
        painter.restore()
        self.draw_mode_button(painter, state)

    def render_strategy(self) -> RenderStrategy:
        if self.assets.has_any_character_sprite():
            return "glossa_sprites"
        return "branded_fallback"

    def character_sprite_for(self, mode: str, state: str) -> QImage:
        normalized_mode = "serious" if mode == "serious" else "normal"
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
        if state.transition_progress < 1.0 and changed and not previous.isNull():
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
            state.phase,
            state.breath,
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
        size = 390.0 * scale
        bounds = QRectF(0, 0, size, size)
        bounds.moveCenter(QPointF(226.0, 327.0 + breath * 0.45 + y_offset))
        painter.save()
        painter.setOpacity(max(0.0, min(1.0, opacity)))
        anchor = QPointF(bounds.center().x(), bounds.bottom() - 18)
        painter.translate(anchor)
        painter.rotate(math.sin(phase * 1.25) * 0.16)
        painter.scale(
            1.0 + math.sin(phase * 1.7) * 0.0025,
            1.0 + math.sin(phase * 1.7) * 0.0035,
        )
        painter.translate(-anchor)
        painter.drawImage(bounds, sprite)
        painter.restore()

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
        if not self.assets.fire_spirit.isNull():
            self.draw_fire_spirit_button(painter, state)
            return
        self.draw_fallback_fire_spirit(painter, state)

    def draw_fire_spirit_button(self, painter: QPainter, state: GlossaRenderState) -> None:
        signal = state.companion_signal if state.companion_signal in {
            "generating",
            "unavailable",
            "unread",
            "mode",
        } else "mode"
        active = state.mode == "serious" and signal == "mode"
        rect = self.mode_button_rect()
        if signal == "generating":
            pulse = (math.sin(state.phase * 15.5) + 1.0) / 2.0
        elif signal == "unread":
            pulse = (math.sin(state.phase * 2.35) + 1.0) / 2.0
        elif active:
            pulse = (math.sin(state.phase * 4.8) + 1.0) / 2.0
        else:
            pulse = 0.0
        hover_scale = 0.06 if state.companion_hover else 0.0
        signal_scale = 0.075 * pulse if signal == "generating" else 0.035 * pulse
        scale = 1.0 + hover_scale + signal_scale
        bounds = QRectF(0, 0, rect.width() * scale, rect.height() * scale)
        lift = -5.0 * pulse if signal == "generating" else (-3.5 * pulse if active else 0.0)
        bounds.moveCenter(rect.center() + QPointF(0, lift))
        image_rect = self.fit_image_rect(self.assets.fire_spirit, bounds)

        painter.save()
        painter.setPen(Qt.NoPen)
        if signal == "generating":
            glow_alpha = 116 + int(105 * pulse)
            inner_color = QColor(255, 225, 116, glow_alpha)
            outer_color = QColor(255, 82, 24, max(22, glow_alpha // 2))
        elif signal == "unread":
            glow_alpha = 58 + int(82 * pulse)
            inner_color = QColor(255, 200, 92, glow_alpha)
            outer_color = QColor(255, 91, 24, max(18, glow_alpha // 2))
        elif signal == "unavailable":
            glow_alpha = 18
            inner_color = QColor(142, 137, 132, glow_alpha)
            outer_color = QColor(96, 92, 89, 8)
        elif active:
            glow_alpha = 86 + int(72 * pulse)
            inner_color = QColor(255, 190, 76, glow_alpha)
            outer_color = QColor(255, 91, 24, max(18, glow_alpha // 2))
        else:
            glow_alpha = 22
            inner_color = QColor(255, 190, 76, glow_alpha)
            outer_color = QColor(255, 91, 24, 18)
        if state.companion_hover:
            glow_alpha += 34
        glow = QRadialGradient(bounds.center(), bounds.width() * 0.62)
        inner_color.setAlpha(min(255, glow_alpha))
        glow.setColorAt(0.0, inner_color)
        glow.setColorAt(0.48, outer_color)
        glow.setColorAt(1.0, QColor(255, 58, 12, 0))
        painter.setBrush(glow)
        painter.drawEllipse(bounds.adjusted(6, 4, -6, -4))
        if signal == "unavailable":
            opacity = 0.35 if not state.companion_hover else 0.5
        elif signal == "generating":
            opacity = 0.82 + 0.18 * pulse
        elif signal == "unread":
            opacity = 0.64 + 0.30 * pulse
        else:
            opacity = 0.98 if active else (0.86 if state.companion_hover else 0.64)
        painter.setOpacity(opacity)
        painter.drawImage(image_rect, self.assets.fire_spirit)
        if signal == "unavailable":
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
            painter.fillRect(image_rect, QColor(108, 105, 102, 185))
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        painter.setOpacity(1.0)
        if state.mode_switching and signal == "mode":
            painter.setPen(QPen(QColor(255, 213, 126, 210), 2.2, Qt.SolidLine, Qt.RoundCap))
            painter.drawArc(
                bounds.adjusted(5, 5, -5, -5),
                int((state.phase * 220) % 360) * 16,
                120 * 16,
            )
        painter.restore()

    def draw_fallback_fire_spirit(self, painter: QPainter, state: GlossaRenderState) -> None:
        signal = state.companion_signal if state.companion_signal in {
            "generating",
            "unavailable",
            "unread",
            "mode",
        } else "mode"
        active = state.mode == "serious" and signal == "mode"
        rect = self.mode_button_rect().adjusted(26, 16, -26, -16)
        speed = 15.5 if signal == "generating" else (2.35 if signal == "unread" else 5.0)
        pulse = (math.sin(state.phase * speed) + 1.0) / 2.0 if active or signal in {"generating", "unread"} else 0.0
        if state.companion_hover:
            rect.adjust(-4, -4, 4, 4)

        flame = QPainterPath()
        flame.moveTo(rect.center().x(), rect.top())
        flame.cubicTo(rect.right() + 8, rect.top() + 28, rect.right(), rect.bottom() - 8, rect.center().x(), rect.bottom())
        flame.cubicTo(rect.left(), rect.bottom() - 8, rect.left() - 8, rect.top() + 32, rect.center().x(), rect.top())
        gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
        if signal == "unavailable":
            gradient.setColorAt(0.0, QColor(173, 169, 165, 170))
            gradient.setColorAt(0.46, QColor(112, 108, 105, 160))
            gradient.setColorAt(1.0, QColor(78, 76, 74, 150))
        else:
            gradient.setColorAt(0.0, QColor(255, 236, 135, 245))
            gradient.setColorAt(0.46, QColor(255, 147, 48, 240))
            gradient.setColorAt(1.0, QColor(234, 68, 22, 235))
        painter.save()
        painter.setOpacity(0.96 if active else 0.72 + pulse * 0.08)
        painter.fillPath(flame, gradient)
        painter.setPen(QPen(QColor(114, 45, 24, 210), 2.2, Qt.SolidLine, Qt.RoundCap))
        eye_y = rect.center().y() + 8
        painter.drawPoint(QPointF(rect.center().x() - 12, eye_y))
        painter.drawPoint(QPointF(rect.center().x() + 12, eye_y))
        painter.drawArc(QRectF(rect.center().x() - 9, eye_y + 4, 18, 11), 200 * 16, 140 * 16)
        painter.restore()

    @staticmethod
    def fit_image_rect(image: QImage, bounds: QRectF) -> QRectF:
        if image.isNull() or image.width() <= 0 or image.height() <= 0:
            return QRectF(bounds)
        image_ratio = image.width() / image.height()
        bounds_ratio = bounds.width() / bounds.height()
        if image_ratio > bounds_ratio:
            width = bounds.width()
            height = width / image_ratio
        else:
            height = bounds.height()
            width = height * image_ratio
        result = QRectF(0, 0, width, height)
        result.moveCenter(bounds.center())
        return result
