from __future__ import annotations

import json
import os
import tempfile
import unittest
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

import glossa_desktop
import glossa_pet_motion as pet_motion
from glossa_pet_motion import PetClips
from glossa_renderer import (
    CHARACTER_FRAME,
    CHARACTER_SPRITE_FILES,
    CHARACTER_Y_OFFSET,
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

    def test_act_two_has_brighter_hairline_edges_on_a_dark_desktop(self):
        from glossa_sovereign_fx import _draw_gate_cavity, _front_slash

        geometry = GlossaRenderer(self.assets).sovereign.geometry
        # Measure only the upper blade and paired rims, clear of the central
        # star and the crown. Pre-refinement integrated luma: 26570 and 83998.
        for paint, t, original in ((_front_slash, .262, 26570), (_draw_gate_cavity, .36, 83998)):
            with self.subTest(paint=paint.__name__):
                image = QImage(520, 660, QImage.Format_ARGB32_Premultiplied)
                image.fill(QColor("#10141f"))
                with QPainter(image) as painter:
                    painter.setRenderHint(QPainter.Antialiasing)
                    paint(painter, geometry, t)
                light = 0.
                red_pixels = 0
                for y in range(208, 336):
                    for x in range(80, 380):
                        c = image.pixelColor(x, y)
                        light += (.2126 * max(0, c.red() - 16) + .7152 * max(0, c.green() - 20)
                                  + .0722 * max(0, c.blue() - 31))
                        red_pixels += c.red() > max(90, 2 * c.green())
                self.assertGreater(light / original, 1.29)
                self.assertLess(light / original, 1.36)
                self.assertLess(red_pixels, .01 * 128 * 300)

    def test_frost_folds_in_and_warm_ripples_follow_the_local_form(self):
        renderer = GlossaRenderer(self.assets)
        blank = QImage(520, 660, QImage.Format_ARGB32_Premultiplied)
        blank.fill(0)

        def layer(t, front):
            frame = blank.copy()
            with QPainter(frame) as painter:
                renderer.sovereign.paint_departure(painter, t, foreground=front)
            return frame

        from glossa_sovereign_fx import _front_feather
        with patch("glossa_sovereign_fx._front_feather", wraps=_front_feather) as feathers:
            cold = layer(.16, True)
        self.assertEqual(feathers.call_count, 9)
        self.assert_transparent_edges(cold)
        self.assertNotEqual(cold, blank)
        self.assertEqual(cold, layer(.16, True))
        contracted = layer(.34, True)
        self.assertEqual(contracted.copy(0, 0, 520, 350), blank.copy(0, 0, 520, 350))
        self.assertNotEqual(cold.copy(0, 0, 520, 350), blank.copy(0, 0, 520, 350))
        self.assertNotEqual(contracted, blank)
        self.assertEqual(layer(0., True), blank)
        self.assertEqual(layer(.46, True), blank)
        self.assertEqual(layer(.34, False), blank)
        warm = layer(.64, False)
        self.assertNotEqual(warm, blank)
        self.assert_transparent_edges(warm)
        self.assertTrue(any(
            c.alpha() > 50 and c.red() > c.green() > c.blue()
            for y in range(420, 570)
            for x in range(200, 455)
            for c in (warm.pixelColor(x, y),)
        ))
        self.assertEqual(layer(1., False), blank)

    def test_departure_exact_endpoints_local_forms_and_reduced_motion(self):
        renderer = GlossaRenderer(self.assets)
        prior = GlossaRenderState(mode="takeover", previous_mode="takeover", phase=.7)
        for target in ("casual", "normal", "serious"):
            with self.subTest(target=target):
                state = replace(prior, mode=target)
                local = replace(state, previous_mode=target)
                expected = self.render_offscreen(renderer, local)
                self.assertEqual(self.render_offscreen(renderer, replace(state, transition_progress=0.)),
                                 self.render_offscreen(renderer, prior))
                self.assertEqual(self.render_offscreen(renderer, state), expected)
                still = self.render_offscreen(renderer, replace(local, reduced_motion=True))
                for t in (.18, .40, .72):
                    moving = replace(state, transition_raw_progress=t, transition_progress=t*t*(3-2*t))
                    frame = self.render_offscreen(renderer, moving)
                    self.assertNotEqual(frame, expected)
                    self.assert_transparent_edges(frame)
                    self.assertEqual(self.render_offscreen(renderer, replace(moving, reduced_motion=True)), still)

    def test_pet_hit_test_uses_visible_pose_and_excludes_gate_and_mode_button(self):
        image = QImage(96, 96, QImage.Format_ARGB32_Premultiplied)
        image.fill(0)
        with QPainter(image) as painter:
            painter.fillRect(29, 23, 38, 47, QColor("white"))
        renderer = GlossaRenderer(GlossaAssets(character_sprites={("normal", "normal"): image}))
        state = GlossaRenderState(reduced_motion=True)
        middle = QPointF(227, 464)
        self.assertTrue(renderer.pet_hit_test(middle, state))
        self.assertFalse(renderer.pet_hit_test(QPointF(70, 464), state))
        self.assertFalse(renderer.pet_hit_test(renderer.mode_button_rect().center(), state))
        gate = replace(state, mode="takeover", reduced_motion=False, transition_raw_progress=.32)
        self.assertFalse(renderer.pet_hit_test(middle, gate))
        self.assertTrue(renderer.pet_hit_test(middle, replace(gate, reduced_motion=True)))

        # A registered animation plate may move the body away from its static portrait.
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        clip = base / "normal" / "idle"
        clip.mkdir(parents=True)
        (clip / "manifest.json").write_text('{"offset_y": 110}', encoding="utf-8")
        self.assertTrue(image.save(str(clip / "1.png")))
        animated = GlossaRenderer(replace(renderer.assets, animation_root=base))
        shifted = replace(state, reduced_motion=False)
        self.assertFalse(animated.pet_hit_test(QPointF(227, 405), shifted))
        self.assertTrue(animated.pet_hit_test(QPointF(227, 597), shifted))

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
                self.assertAlmostEqual(widget.transition_duration, .62)
                self.assertAlmostEqual(widget._render_state(clock() + .31).transition_raw_progress, .5)
                widget.set_mode_visual("takeover")
                self.assertEqual(widget._render_state(clock() + .26).astra_resonance, 1.)

    def test_four_modes_animate_each_stage_inside_the_pet_area(self):
        renderer = GlossaRenderer(self.assets)
        button = renderer.mode_button_rect().toAlignedRect()
        empty = QImage(button.size(), QImage.Format_ARGB32_Premultiplied)
        empty.fill(0)
        # Draw the character and effects alone so the moving companion cannot pass a motion test.
        with patch.object(renderer, "draw_mode_button"):
            for mode in ("casual", "normal", "serious", "takeover"):
                seen = []
                for stage, pose, times in (
                    ("idle", "normal", (.33, 1.76)),
                    ("enter_thinking", "thinking", (.11, .31)),
                    ("thinking", "thinking", (.51, 2.37)),
                    ("exit_thinking", "normal", (.10, .29)),
                ):
                    for t in times:
                        with self.subTest(mode=mode, stage=stage, time=t):
                            state = GlossaRenderState(mode=mode, previous_mode=mode, visual_state=pose,
                                                      pet_stage=stage, pet_elapsed=t, phase=t + 2.)
                            image = self.render_offscreen(renderer, state)
                            self.assertTrue(self.has_visible_pixels(image))
                            self.assertNotIn(image, seen)
                            self.assert_transparent_edges(image)
                            self.assertEqual(image.copy(button), empty)
                            seen.append(image)
                            if stage == "thinking":
                                output = self.render_offscreen(renderer, replace(state, pet_output=1.))
                                self.assertNotEqual(output, image)

    def test_reduced_motion_snaps_to_the_requested_static_sprite(self):
        renderer = GlossaRenderer(self.assets)
        for mode in ("casual", "normal", "serious", "takeover"):
            for pose, stages in (("normal", ("idle", "exit_thinking")),
                                 ("thinking", ("enter_thinking", "thinking"))):
                settled = GlossaRenderState(mode=mode, previous_mode=mode, visual_state=pose,
                                            reduced_motion=True)
                reference = self.render_offscreen(renderer, settled)
                # Compare with the original painted pose, independently of either animation track.
                original = QImage(reference.size(), reference.format())
                original.fill(0)
                with QPainter(original) as painter:
                    painter.setRenderHint(QPainter.SmoothPixmapTransform)
                    painter.drawImage(CHARACTER_FRAME.translated(0, CHARACTER_Y_OFFSET),
                                      self.assets.character_sprites[mode, pose])
                self.assertEqual(reference.copy(0, 0, 350, 660), original.copy(0, 0, 350, 660))
                for stage in stages:
                    with self.subTest(mode=mode, stage=stage):
                        for t in (.01, .24, 4.2):
                            frame = self.render_offscreen(renderer, replace(
                                settled, pet_stage=stage, pet_elapsed=t, phase=t, breath=3., pet_output=1.,
                            ))
                            self.assertEqual(frame, reference)

    def test_pet_clips_numeric_order_orientation_manifest_and_missing_frames(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        first = self.opaque_image("#ff0000")
        with QPainter(first) as painter:
            painter.fillRect(0, 0, 48, 96, QColor("#0000ff"))
        last = self.opaque_image("#00ff00")
        for mode in ("casual", "normal", "serious", "takeover"):
            folder = root / mode / "thinking"
            folder.mkdir(parents=True)
            self.assertTrue(first.save(str(folder / "2.png")))
            self.assertTrue(last.save(str(folder / "10.webp"), quality=100))
        metadata = {"fps": 4, "loop": False, "flip_horizontal": True, "scale": .8, "offset_y": 7.}
        target = root / "takeover" / "enter_thinking"
        target.mkdir()
        (target / "manifest.json").write_text(json.dumps(metadata), encoding="utf-8")
        self.assertTrue(first.save(str(target / "1.png")))
        self.assertTrue(last.save(str(target / "2.png")))
        broken = root / "takeover" / "idle"
        broken.mkdir()
        (broken / "1.png").write_bytes(b"invalid frame")

        clips = PetClips(root)
        for mode in ("casual", "normal", "serious", "takeover"):
            with self.subTest(mode=mode):
                duration = clips.duration(mode, "thinking")
                self.assertGreater(duration, 0.)
                image, _, _ = clips.frame(mode, "thinking", 0.)
                self.assertEqual(image.pixelColor(4, 30), QColor("blue" if mode == "takeover" else "red"))
                later, _, _ = clips.frame(mode, "thinking", duration * .75)
                self.assertGreater(later.pixelColor(4, 30).green(), 240)
                self.assertEqual(clips.frame(mode, "thinking", duration + .001)[0], image)
        self.assertAlmostEqual(clips.duration("takeover", "enter_thinking"), .5)
        image, scale, offset = clips.frame("takeover", "enter_thinking", 0.)
        self.assertEqual((image.pixelColor(4, 30), scale, offset), (QColor("red"), .8, 7.))
        self.assertEqual(clips.frame("takeover", "enter_thinking", 3.)[0].pixelColor(4, 30), QColor("#00ff00"))
        self.assertIsNone(clips.frame("takeover", "idle", 0.))
        self.assertIsNone(clips.frame("takeover", "exit_thinking", 0.))

    def test_loading_an_animation_directory_overrides_only_its_clip(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        root = base / "assets" / "glossa"
        folder = root / "anim" / "normal" / "thinking"
        folder.mkdir(parents=True)
        for (mode, pose), image in self.character_images().items():
            self.assertTrue(image.save(str(root / CHARACTER_SPRITE_FILES[mode, pose])))
        plate = self.opaque_image("#03ea71")
        self.assertTrue(plate.save(str(folder / "0001.png")))
        assets = GlossaAssets.load(base)
        renderer = GlossaRenderer(assets)
        baseline = GlossaRenderer(replace(assets, animation_root=None))
        state = GlossaRenderState(visual_state="thinking", pet_stage="thinking", pet_elapsed=.43)
        frame = self.render_offscreen(renderer, state)
        self.assertEqual(frame.pixelColor(226, 467), plate.pixelColor(0, 0))
        # Missing clips keep their full procedural path, including the artwork and effects.
        state = replace(state, visual_state="normal", pet_stage="idle")
        with self.subTest(stage="idle"):
            self.assertEqual(self.render_offscreen(renderer, state), self.render_offscreen(baseline, state))
        state = replace(state, visual_state="thinking", pet_stage="thinking", reduced_motion=True)
        self.assertEqual(self.render_offscreen(renderer, state), self.render_offscreen(baseline, state))

    def test_oversized_authored_plate_feathers_window_edges_and_preserves_the_control(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        folder = root / "casual" / "idle"
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_text('{"scale": 4}', encoding="utf-8")
        self.assertTrue(self.opaque_image().save(str(folder / "1.png")))
        renderer = GlossaRenderer(replace(self.assets, animation_root=root))
        state = GlossaRenderState(mode="casual", previous_mode="casual", pet_stage="idle")
        button = renderer.mode_button_rect().toAlignedRect()
        with patch.object(renderer, "draw_mode_button"):
            for dpr in (1, 2):
                with self.subTest(dpr=dpr):
                    plate = QImage(520 * dpr, 660 * dpr, QImage.Format_ARGB32_Premultiplied)
                    plate.setDevicePixelRatio(dpr)
                    plate.fill(0)
                    with QPainter(plate) as painter:
                        renderer.render(painter, state)
                    self.assert_transparent_edges(plate)
                    for at in (lambda d: (d, 200), lambda d: (519-d, 200),
                               lambda d: (200, d), lambda d: (200, 659-d)):
                        levels = [plate.pixelColor(x*dpr, y*dpr).alpha()
                                  for x, y in map(at, (0, 4, 8, 12, 16))]
                        self.assertEqual((levels[0], levels[-1]), (0, 255))
                        self.assertTrue(all(a < b for a, b in zip(levels, levels[1:])), levels)
                    empty = plate.copy(button.x()*dpr, button.y()*dpr, button.width()*dpr, button.height()*dpr)
                    expected = empty.copy()
                    expected.fill(0)
                    self.assertEqual(empty, expected)

    def test_widget_pet_clock_uses_mode_or_clip_duration_and_handles_a_short_reply(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        anim = directory / "anim"
        # These intentionally differ from the procedural timings in both directions.
        for clip, count in (("enter_thinking", 3), ("exit_thinking", 8)):
            folder = anim / "normal" / clip
            folder.mkdir(parents=True)
            (folder / "manifest.json").write_text('{"fps": 10}', encoding="utf-8")
            for index in range(count):
                self.assertTrue(self.opaque_image().save(str(folder / f"{index:04}.png")))
        with (
            patch("glossa_frontend.resolve_data_dir", return_value=directory),
            patch.object(glossa_desktop, "TurnStore", return_value=glossa_desktop.TurnStore(directory)),
            patch.object(GlossaAssets, "load", return_value=replace(self.assets, animation_root=anim)),
            patch.object(glossa_desktop.GlossaWindow, "_start_worker"),
            patch.object(glossa_desktop.GlobalHotkey, "enable", return_value=False),
            patch.object(glossa_desktop, "animations_enabled", return_value=True),
        ):
            widget = glossa_desktop.GlossaWindow()
            self.addCleanup(widget.deleteLater)
            for timer in (widget.frame_timer, widget.health_timer, widget.elapsed_timer):
                timer.stop()
            with patch("glossa_desktop.time.monotonic", return_value=widget.start_time + 3.) as clock:
                for mode, duration in (("normal", .30), ("casual", .56), ("serious", .60), ("takeover", .68)):
                    with self.subTest(mode=mode):
                        widget.set_mode_visual(mode)
                        clock.return_value += 2.
                        widget.set_visual_state("thinking")
                        self.assertEqual(widget._render_state(clock() + duration - .01).pet_stage, "enter_thinking")
                        clock.return_value += duration + .01
                        self.assertEqual(widget._render_state(clock()).pet_stage, "thinking")
                        widget.set_visual_state("normal")
                        self.assertEqual(widget._render_state(clock() + .10).pet_stage, "exit_thinking")
                        if mode == "normal":
                            self.assertEqual(widget._render_state(clock() + .79).pet_stage, "exit_thinking")
                        clock.return_value += .81 if mode == "normal" else .53
                        self.assertEqual(widget._render_state(clock()).pet_stage, "idle")
                # Interrupt during the visible aperture. At one timestamp each command must
                # preserve both the gate's playhead and every pixel currently on the stage.
                widget.set_mode_visual("serious")
                clock.return_value += 1.
                widget.set_mode_visual("takeover")
                gate_start = clock()
                with patch.object(widget.renderer, "draw_mode_button"):
                    for dt, goal in ((.71, "thinking"), (.16, "normal"), (.08, "thinking")):
                        clock.return_value += dt
                        before = self.render_offscreen(widget.renderer, widget._render_state(clock()))
                        widget.set_visual_state(goal)
                        state = widget._render_state(clock())
                        self.assertAlmostEqual(state.transition_raw_progress, (clock() - gate_start) / 1.42)
                        self.assertEqual(self.render_offscreen(widget.renderer, state), before)
                self.assertEqual(widget._render_state(clock() + 2.).pet_stage, "thinking")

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

    def test_sovereign_lid_handoff_is_continuous_at_point_four(self):
        idle = self.opaque_image("#000000")
        thinking = self.opaque_image("#ffffff")
        frame = QRectF(15, 15, 120, 120)
        def sample(mix):
            pose = replace(pet_motion.pose_at_rest("takeover", "normal"), mix=mix)
            result = QImage(150, 150, QImage.Format_ARGB32_Premultiplied)
            result.fill(0)
            with QPainter(result) as p:
                images = (idle, thinking) if mix < .5 else (thinking, idle)
                pet_motion.paint_pose_sprite(p, images[0], frame, pose, images[1])
            return result.pixelColor(81, 61)
        colors = [sample(t) for t in (.399, .4, .42, .46, .49, .52)]
        self.assertEqual(colors[0], colors[1])
        levels = [color.red() for color in colors[1:]]
        self.assertEqual((levels[0], levels[-1]), (0, 255))
        self.assertTrue(all(a < b for a, b in zip(levels, levels[1:])), levels)
        self.assertTrue(all(color.alpha() == 255 for color in colors))

    def test_local_sleeves_change_at_the_velocity_peak_with_registered_feet(self):
        for mode, enter, leave in (("casual", .335, .34), ("normal", .425, .38)):
            for stage, peak in (("enter_thinking", enter), ("exit_thinking", leave)):
                with self.subTest(mode=mode, stage=stage):
                    poses = [pet_motion.pose_motion(mode, stage, peak + dt, 1.)
                             for dt in (-.018, 0., .018)]
                    wrist = [p.wrist_mix for p in poses]
                    self.assertEqual((wrist[0], wrist[2]), (0., 1.) if stage == "enter_thinking" else (1., 0.))
                    self.assertAlmostEqual(wrist[1], .5)
                    for pose in poses:
                        one = pet_motion.pose_point(CHARACTER_FRAME, pose, .5, .90, "normal")
                        two = pet_motion.pose_point(CHARACTER_FRAME, pose, .5, .90, "thinking")
                        self.assertEqual(one, two)

    def test_blink_cycles_and_after_mirroring_registration_on_both_poses(self):
        # Independent bounds are on the source canvas after the desktop mirror.
        regions = {"casual": ((432, 327, 124, 151), (573, 343, 157, 161)),
                   "normal": ((408, 347, 145, 139), (568, 366, 168, 144)),
                   "serious": ((417, 400, 141, 127), (563, 400, 169, 131)),
                   "takeover": ((568, 421, 190, 108),)}
        for mode, boxes in regions.items():
            period = pet_motion._BLINK_PERIOD[mode]
            duration = .26 if mode == "takeover" else .15
            lower, upper = (6.8, 9.2) if mode == "takeover" else (4., 6.)
            self.assertTrue(lower <= period <= upper)
            phase = period - .55 * duration
            self.assertEqual(pet_motion._blink_amount(mode, phase), 1.)
            self.assertEqual(pet_motion._blink_amount(mode, period - duration - .001), 0.)
            self.assertEqual(pet_motion._blink_amount(mode, period + .001), 0.)
            for sprite in ("normal", "thinking"):
                with self.subTest(mode=mode, sprite=sprite):
                    original = self.assets.character_sprites[mode, sprite]
                    cache = {}
                    blink = pet_motion._blink_sprite(original, mode, sprite, phase, cache)
                    self.assertEqual(blink, pet_motion._blink_sprite(original, mode, sprite, phase + period, cache))
                    restored = blink.copy()
                    with QPainter(restored) as painter:
                        painter.setCompositionMode(QPainter.CompositionMode_Source)
                        for bounds in boxes:
                            rect = QRectF(*bounds)
                            self.assertNotEqual(blink.copy(*bounds), original.copy(*bounds))
                            painter.drawImage(rect, original, rect)
                    self.assertEqual(restored, original)
                    if mode == "takeover" and sprite == "thinking":
                        # The already half-shut red eye keeps its painted black lash.
                        diff = max(abs(blink.pixelColor(x, y).red() - original.pixelColor(x, y).red())
                                   for x in range(594, 735, 2) for y in range(458, 513, 2))
                        self.assertTrue(0 < diff < 45, diff)

    def test_blink_obeys_authored_and_reduced_motion_precedence(self):
        render = GlossaRenderer(self.assets)
        state = GlossaRenderState(mode="casual", previous_mode="casual", pet_stage="idle",
                                  phase=pet_motion._BLINK_PERIOD["casual"] - .08)
        cel = self.opaque_image(), 1., 0.
        with patch("glossa_pet_motion._blink_sprite", side_effect=AssertionError("unexpected procedural blink")):
            self.render_offscreen(render, replace(state, reduced_motion=True))
            with patch.object(render.pet.clips, "frame", return_value=cel):
                self.render_offscreen(render, state)
            def only_idle(_mode, stage, _elapsed):
                return cel if stage == "idle" else None
            with patch.object(render.pet.clips, "frame", side_effect=only_idle):
                self.render_offscreen(render, replace(state, pet_stage="enter_thinking", pet_elapsed=.28))

    def test_drag_and_pat_render_on_the_pet_and_settle_exactly(self):
        from PIL import Image

        renderer = GlossaRenderer(self.assets)
        frame = CHARACTER_FRAME.translated(0, CHARACTER_Y_OFFSET)
        button = renderer.mode_button_rect().toAlignedRect()
        with patch.object(renderer, "draw_mode_button"):
            for mode in ("casual", "normal", "serious", "takeover"):
                with self.subTest(mode=mode):
                    base = GlossaRenderState(mode=mode, previous_mode=mode, phase=.61)
                    before = self.render_offscreen(renderer, base)
                    left = self.render_offscreen(renderer, replace(base, drag_lean=-.9))
                    right = self.render_offscreen(renderer, replace(base, drag_lean=.9))
                    down = self.render_offscreen(renderer, replace(base, drag_vertical=1.))
                    up = self.render_offscreen(renderer, replace(base, drag_vertical=-1.))
                    down_top = Image.fromqimage(down).getbbox()[1]
                    up_top = Image.fromqimage(up).getbbox()[1]
                    self.assertGreater((up_top - down_top) if mode == "takeover" else (down_top - up_top), 0)
                    pat = self.render_offscreen(renderer, replace(base, pat_progress=.31))
                    self.assertNotEqual(left.copy(frame.toAlignedRect()), right.copy(frame.toAlignedRect()))
                    self.assertNotEqual(pat, before)
                    with patch("glossa_pet_motion._pat_glints"):
                        body_only = self.render_offscreen(renderer, replace(base, pat_progress=.31))
                    self.assertNotEqual(pat, body_only)
                    self.assertNotEqual(body_only, before)
                    self.assertEqual(before, self.render_offscreen(renderer, replace(base, pat_progress=0.)))
                    for image in (left, right, down, up, pat):
                        self.assertEqual(image.copy(button), before.copy(button))
                    still = replace(base, reduced_motion=True)
                    self.assertEqual(self.render_offscreen(renderer, still), self.render_offscreen(
                        renderer, replace(still, pat_progress=.31, drag_lean=.9, drag_vertical=.9)))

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
