from __future__ import annotations

import os
import tempfile
import unittest
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

import glossa_desktop
from glossa_renderer import (
    CHARACTER_SPRITE_FILES,
    GLOSSA_ASSET_DIR,
    GLOSSA_SPEECH_BUBBLE_PATH,
    GlossaAssets,
    GlossaRenderer,
    GlossaRenderState,
)


class RenderAssetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.assets = GlossaAssets.load(glossa_desktop.BASE_DIR)

    def test_runtime_assets_exist_and_decode(self):
        paths = [
            *(GLOSSA_ASSET_DIR / name for name in CHARACTER_SPRITE_FILES.values()),
            GLOSSA_ASSET_DIR / "maple_atlas.png",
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
            ("takeover", "normal"): cls.opaque_image("#c2d1db"),
            ("takeover", "thinking"): cls.opaque_image("#8c9da7"),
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
        for mode in ("casual", "normal", "serious", "takeover"):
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
        assets = self.assets
        renderer = GlossaRenderer(assets)

        self.assertTrue(assets.has_complete_character_set())
        selected = []
        for mode in ("casual", "normal", "serious", "takeover"):
            for state in ("normal", "thinking"):
                image = renderer.character_sprite_for(mode, state)
                self.assertEqual(image, assets.character_sprites[(mode, state)])
                self.assertFalse(any(image == other for other in selected), (mode, state))
                selected.append(image)
        self.assertEqual(renderer.render_strategy(), "glossa_sprites")
        self.assertTrue(self.has_visible_pixels(self.render_offscreen(renderer)))

    def test_rime_grows_out_of_maple_and_respects_reduced_motion(self):
        renderer = GlossaRenderer(GlossaAssets(character_sprites=self.character_images()))
        area = renderer.mode_button_rect().toAlignedRect()
        state = GlossaRenderState(mode="takeover", previous_mode="casual")
        def ring_frame(progress, **options):
            return self.render_offscreen(renderer, replace(state, transition_progress=progress, **options)).copy(area)

        maple = self.render_offscreen(renderer, GlossaRenderState(mode="casual")).copy(area)
        self.assertEqual(ring_frame(0), maple)
        mature = ring_frame(1)
        self.assertNotEqual(ring_frame(.5), mature)
        self.assertNotEqual(mature, maple)
        self.assertEqual(ring_frame(0, reduced_motion=True), mature)

    @staticmethod
    def render_sovereign_layers(renderer, t=1.0, resonance=1.0, xhigh=False):
        image = QImage(520, 660, QImage.Format_ARGB32_Premultiplied)
        image.fill(0)
        with QPainter(image) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            renderer.sovereign.paint_backdrop(painter, t, resonance, xhigh)
            renderer.sovereign.paint_foreground(painter, t, resonance, xhigh)
        return image

    def test_gate_keyframes_are_distinct_deterministic_and_edge_safe(self):
        renderer = GlossaRenderer(self.assets)
        blank = QImage(520, 660, QImage.Format_ARGB32_Premultiplied)
        blank.fill(0)
        frames = []
        for t in (.14, .27, .30, .38, .56, .78, .90):
            with self.subTest(t=t):
                frame = self.render_sovereign_layers(renderer, t=t)
                self.assertNotEqual(frame, blank)
                self.assertNotIn(frame, frames)
                self.assert_transparent_edges(frame)
                frames.append(frame)
        self.assertEqual(self.render_sovereign_layers(renderer, t=.14), frames[0])
        for t in (0., 1., 1.5):
            with self.subTest(t=t):
                self.assertEqual(self.render_sovereign_layers(renderer, t=t), blank)

    def assert_transparent_edges(self, image):
        width, height = image.width(), image.height()
        for x, y, w, h in ((0, 0, width, 1), (0, height - 1, width, 1),
                           (0, 0, 1, height), (width - 1, 0, 1, height)):
            empty = QImage(w, h, image.format())
            empty.setDevicePixelRatio(image.devicePixelRatio())
            empty.fill(0)
            self.assertEqual(image.copy(x, y, w, h), empty, f"visible edge at {(x, y, w, h)}")

    def test_edge_feather_preserves_its_logical_width_on_high_dpi(self):
        renderer = GlossaRenderer(self.assets)
        # A solid test plate deliberately reaches each boundary so a hard clip cannot pass.
        def plate(painter, geometry, t):
            painter.fillRect(0, 0, 520, 660, QColor("white"))

        with patch("glossa_sovereign_fx.paint_gate_front", plate):
            for ratio in (1, 2):
                with self.subTest(dpr=ratio):
                    frame = QImage(520 * ratio, 660 * ratio, QImage.Format_ARGB32_Premultiplied)
                    frame.setDevicePixelRatio(ratio)
                    frame.fill(0)
                    with QPainter(frame) as painter:
                        renderer.sovereign.paint_foreground(painter, .5)
                    self.assert_transparent_edges(frame)
                    for at in (lambda d: (d, 200), lambda d: (519 - d, 200),
                               lambda d: (200, d), lambda d: (200, 659 - d)):
                        levels = [frame.pixelColor(x * ratio, y * ratio).alpha()
                                  for x, y in map(at, (0, 4, 9, 14, 18))]
                        self.assertEqual((levels[0], levels[-1]), (0, 255))
                        self.assertTrue(all(a < b for a, b in zip(levels, levels[1:])), levels)

    def test_gate_clock_fallback_and_reduced_motion(self):
        renderer = GlossaRenderer(self.assets)
        entry = GlossaRenderState(mode="takeover", previous_mode="normal", transition_progress=.3)

        def frame(**values):
            return self.render_offscreen(renderer, replace(entry, **values))

        self.assertEqual(frame(), frame(transition_raw_progress=.3))
        self.assertNotEqual(frame(), frame(transition_raw_progress=.56))
        settled = frame(previous_mode="takeover", transition_progress=1., reduced_motion=True)
        for t in (0., .14, .30, .56, .78, 1.):
            with self.subTest(t=t):
                self.assertEqual(frame(transition_raw_progress=t, astra_resonance=.4,
                                       astra_xhigh=True, reduced_motion=True), settled)
        self.assertEqual(frame(transition_progress=0.), self.render_offscreen(renderer, GlossaRenderState()))
        self.assertEqual(frame(transition_progress=1.), frame(previous_mode="takeover", transition_progress=1.))

    def test_gate_reveals_an_opaque_sprite_from_its_middle(self):
        # The flat green sprite exposes the geometry of the reveal independently of the character art.
        current = self.opaque_image("#00ff00")
        prior = QImage(current.size(), current.format())
        prior.fill(0)
        renderer = GlossaRenderer(GlossaAssets(
            character_sprites={("normal", "normal"): prior, ("takeover", "normal"): current},
            character_bounds={("takeover", "normal"): QRectF(current.rect())},
        ))
        entry = GlossaRenderState(mode="takeover", previous_mode="normal")

        def green_width(t, y):
            frame = self.render_offscreen(renderer, replace(entry, transition_progress=t))
            row = [frame.pixelColor(x, y) for x in range(58, 391)]
            return sum(c.green() > max(c.red(), c.blue()) + 40 and c.alpha() > 100 for c in row)

        middle = green_width(.49, 464)
        self.assertGreater(middle, 0)
        self.assertLess(green_width(.49, 320), middle)
        self.assertLess(middle, green_width(.68, 464))

    def test_resonance_layers_integrate_and_clear_at_both_ends(self):
        renderer = GlossaRenderer(self.assets)
        settled = GlossaRenderState(mode="takeover", previous_mode="takeover")
        base = self.render_offscreen(renderer, settled)
        for r in (0., 1., 1.1):
            self.assertEqual(self.render_offscreen(renderer, replace(settled, astra_resonance=r)), base)
        normal = self.render_sovereign_layers(renderer, resonance=.4)
        high = self.render_sovereign_layers(renderer, resonance=.4, xhigh=True)
        self.assertNotEqual(normal, high)
        self.assert_transparent_edges(normal)
        self.assert_transparent_edges(high)
        self.assertNotEqual(self.render_offscreen(renderer, replace(settled, astra_resonance=.4)), base)
        other_mode = GlossaRenderState()
        self.assertEqual(self.render_offscreen(renderer, replace(other_mode, astra_resonance=.4)),
                         self.render_offscreen(renderer, other_mode))

    def test_sovereign_layers_straddle_the_character_in_window_coordinates(self):
        renderer = GlossaRenderer(GlossaAssets(character_sprites=self.character_images()))
        sprite_color = renderer.character_sprite_for("takeover", "normal").pixelColor(10, 10)
        color = QColor("#ff00ff")

        def backdrop(effect, painter, *args, **kwargs):
            painter.fillRect(222, 460, 10, 10, color)

        def foreground(effect, painter, *args, **kwargs):
            painter.fillRect(227, 460, 5, 10, color)

        with (
            patch.object(type(renderer.sovereign), "paint_backdrop", backdrop),
            patch.object(type(renderer.sovereign), "paint_foreground", foreground),
        ):
            frame = self.render_offscreen(renderer, GlossaRenderState(
                mode="takeover", previous_mode="takeover", astra_resonance=.5,
            ))
        self.assertEqual(frame.pixelColor(223, 464), sprite_color)
        self.assertEqual(frame.pixelColor(229, 464), color)

    def test_user_preset_changes_trigger_timed_resonance(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        with (
            patch("glossa_frontend.resolve_data_dir", return_value=Path(directory)),
            patch.object(glossa_desktop, "TurnStore", return_value=glossa_desktop.TurnStore(Path(directory))),
            patch.object(glossa_desktop.GlossaWindow, "_start_worker"),
            patch.object(glossa_desktop.GlossaWindow, "_post_mode_preference"),
            patch.object(glossa_desktop.GlobalHotkey, "enable", return_value=False),
            patch.object(glossa_desktop, "animations_enabled", return_value=True),
        ):
            widget = glossa_desktop.GlossaWindow()
            self.addCleanup(widget.deleteLater)
            widget.frame_timer.stop()
            widget.health_timer.stop()
            widget.elapsed_timer.stop()
            slider = widget.reasoning_control.slider
            with patch("glossa_desktop.time.monotonic", return_value=widget.start_time + 3) as clock:
                widget.set_mode_visual("takeover")
                self.assertAlmostEqual(widget.transition_duration, 1.42)
                # Selecting a new pose mid-entry must not start the gate clock again.
                clock.return_value += .355
                widget.set_visual_state("thinking")
                self.assertAlmostEqual(widget._render_state(clock()).transition_raw_progress, .25)
                clock.return_value += 2
                for stop, pulses, xhigh in ((1, False, False), (3, True, False), (4, False, False),
                                             (5, True, True), (2, False, False), (5, True, True)):
                    with self.subTest(stop=stop):
                        slider.setValue(stop)
                        state = widget._render_state(clock() + .26)
                        self.assertAlmostEqual(state.astra_resonance, .5 if pulses else 1.)
                        if pulses:
                            self.assertEqual(state.astra_xhigh, xhigh)
                        clock.return_value += .55
                        self.assertEqual(widget._render_state(clock()).astra_resonance, 1.)
                widget.set_mode_visual("normal")
                self.assertAlmostEqual(widget.transition_duration, .42)
                widget.set_mode_visual("takeover")
                self.assertEqual(widget._render_state(clock() + .26).astra_resonance, 1.)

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
