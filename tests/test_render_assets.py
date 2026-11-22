from __future__ import annotations

import os
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

import glossa_desktop
from glossa_renderer import (
    GLOSSA_FIRE_SPIRIT_PATH,
    GLOSSA_NORMAL_IDLE_PATH,
    GLOSSA_NORMAL_THINKING_PATH,
    GLOSSA_SERIOUS_IDLE_PATH,
    GLOSSA_SERIOUS_THINKING_PATH,
    GLOSSA_SPEECH_BUBBLE_PATH,
    GlossaAssets,
    GlossaRenderer,
    GlossaRenderState,
)


class RenderAssetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_runtime_assets_exist_and_decode(self):
        paths = [
            GLOSSA_NORMAL_IDLE_PATH,
            GLOSSA_NORMAL_THINKING_PATH,
            GLOSSA_SERIOUS_IDLE_PATH,
            GLOSSA_SERIOUS_THINKING_PATH,
            GLOSSA_FIRE_SPIRIT_PATH,
            GLOSSA_SPEECH_BUBBLE_PATH,
            glossa_desktop.SPEECH_FRAME_PATH,
            glossa_desktop.ICON_PATH,
        ]
        for path in paths:
            with self.subTest(path=path.name):
                self.assertTrue(path.is_file())
                if path.suffix.lower() == ".png":
                    self.assertFalse(QImage(str(path)).isNull())

    @staticmethod
    def opaque_image(color: str = "#f39a42") -> QImage:
        image = QImage(96, 96, QImage.Format_ARGB32_Premultiplied)
        image.fill(QColor(color))
        return image

    @classmethod
    def character_images(cls) -> dict[tuple[str, str], QImage]:
        return {
            ("casual", "normal"): cls.opaque_image("#eee1c2"),
            ("casual", "thinking"): cls.opaque_image("#d7c5aa"),
            ("normal", "normal"): cls.opaque_image("#f1b36c"),
            ("normal", "thinking"): cls.opaque_image("#eda04d"),
            ("serious", "normal"): cls.opaque_image("#bb765b"),
            ("serious", "thinking"): cls.opaque_image("#d95d37"),
        }

    @staticmethod
    def render_offscreen(renderer: GlossaRenderer, state: GlossaRenderState | None = None) -> QImage:
        image = QImage(520, 660, QImage.Format_ARGB32_Premultiplied)
        image.fill(QColor(0, 0, 0, 0))
        painter = QPainter(image)
        renderer.render(painter, state or GlossaRenderState())
        painter.end()
        return image

    @staticmethod
    def has_visible_pixels(image: QImage) -> bool:
        return any(
            image.pixelColor(x, y).alpha() > 0
            for y in range(0, image.height(), 16)
            for x in range(0, image.width(), 16)
        )

    def test_renderer_uses_glossa_sprites_or_branded_fallback_only(self):
        with_sprites = GlossaRenderer(GlossaAssets(character_sprites=self.character_images()))
        without_sprites = GlossaRenderer(GlossaAssets())
        self.assertEqual(with_sprites.render_strategy(), "glossa_sprites")
        self.assertEqual(without_sprites.render_strategy(), "branded_fallback")

    def test_partial_character_set_falls_back_to_available_glossa_sprite(self):
        only_sprite = self.opaque_image()
        assets = GlossaAssets(character_sprites={("normal", "normal"): only_sprite})
        renderer = GlossaRenderer(assets)

        selected = renderer.character_sprite_for("serious", "thinking")

        self.assertFalse(selected.isNull())
        self.assertEqual(renderer.render_strategy(), "glossa_sprites")
        self.assertFalse(assets.has_complete_character_set())

    def test_all_states_and_safe_fallback_render_offscreen(self):
        sprite_renderer = GlossaRenderer(
            GlossaAssets(
                character_sprites=self.character_images(),
            )
        )
        for mode in ("casual", "normal", "serious"):
            for visual_state in ("normal", "thinking"):
                with self.subTest(mode=mode, visual_state=visual_state):
                    image = self.render_offscreen(
                        sprite_renderer,
                        GlossaRenderState(mode=mode, visual_state=visual_state),
                    )
                    self.assertTrue(self.has_visible_pixels(image))

        fallback = self.render_offscreen(GlossaRenderer(GlossaAssets()))
        self.assertTrue(self.has_visible_pixels(fallback))

    def test_runtime_glossa_assets_are_complete_and_selected(self):
        assets = GlossaAssets.load(glossa_desktop.BASE_DIR)
        renderer = GlossaRenderer(assets)

        self.assertTrue(assets.has_complete_character_set())
        selected = []
        for mode in ("casual", "normal", "serious"):
            for state in ("normal", "thinking"):
                image = renderer.character_sprite_for(mode, state)
                self.assertEqual(image, assets.character_sprites[(mode, state)])
                self.assertFalse(any(image == other for other in selected), (mode, state))
                selected.append(image)
        self.assertEqual(renderer.render_strategy(), "glossa_sprites")
        self.assertTrue(self.has_visible_pixels(self.render_offscreen(renderer)))

    def test_widget_composes_renderer_with_frozen_state_snapshot(self):
        with (
            patch.object(glossa_desktop.GlossaWindow, "refresh_mode_async"),
            patch.object(glossa_desktop.GlossaWindow, "refresh_vision_mode_async"),
            patch.object(glossa_desktop.GlossaWindow, "move_to_default_position"),
        ):
            widget = glossa_desktop.GlossaWindow()

        self.assertIsInstance(widget.renderer, GlossaRenderer)
        state = widget._render_state(widget.start_time)
        self.assertIsInstance(state, GlossaRenderState)
        with self.assertRaises(FrozenInstanceError):
            state.mode = "serious"
        self.assertFalse(any(value is widget for value in vars(widget.renderer).values()))
        widget.hide()
        widget.deleteLater()

    def test_character_drawing_remains_outside_window_class(self):
        for name in (
            "draw_character",
            "draw_mode_button",
            "draw_fire_spirit_button",
            "draw_branded_fallback",
            "draw_bubble",
        ):
            self.assertFalse(hasattr(glossa_desktop.GlossaWindow, name), name)

    def test_only_current_identity_assets_and_previews_remain(self):
        base = Path(glossa_desktop.BASE_DIR)
        root_previews = [*base.glob("glossa_*preview*"), *base.glob("glossa_anim_*.png")]
        preview_names = {path.name for path in (base / "docs" / "previews").glob("glossa_*.png")}
        asset_names = {
            path.name.casefold()
            for path in (base / "assets").rglob("*")
            if path.is_file()
        }

        self.assertEqual(root_previews, [])
        self.assertEqual(
            preview_names,
            {"glossa_character_states_preview.png", "glossa_speech_bubble_preview.png"},
        )
        retired_fragments = ("c" + "at", "hu" + "tao")
        self.assertTrue(
            all(
                all(fragment not in name for fragment in retired_fragments)
                for name in asset_names
            )
        )


if __name__ == "__main__":
    unittest.main()
