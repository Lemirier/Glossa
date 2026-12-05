import json
from pathlib import Path
import tempfile
import unittest

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QImage, QPainter

from glossa_pet_motion import PetMotion, PetPlayback, PetTimeline


class PetClipHandoffTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.motion = PetMotion(self.root, QRectF(461, 510, 46, 46))
        self.frame = QRectF(100, 120, 150, 150)
        self.static = self.plate(Qt.GlobalColor.blue)

    @staticmethod
    def plate(color):
        image = QImage(24, 24, QImage.Format_ARGB32_Premultiplied)
        image.fill(0)
        with QPainter(image) as p:
            p.fillRect(4, 4, 9, 14, color)
        return image

    def clip(self, stage, scale, offset, colors):
        directory = self.root / "casual" / stage
        directory.mkdir(parents=True)
        (directory / "manifest.json").write_text(json.dumps({
            "fps": 4, "scale": scale, "offset_y": offset, "flip_horizontal": False,
        }))
        for index, color in enumerate(colors):
            self.assertTrue(self.plate(color).save(str(directory / f"{index}.png")))

    def render(self, playback, sprite_for=None):
        image = QImage(520, 660, QImage.Format_ARGB32_Premultiplied)
        image.fill(0)
        with QPainter(image) as p:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            self.motion.paint(p, "casual", "thinking", playback, 1.2, 0., self.frame,
                              sprite_for or (lambda mode, pose: self.static))
        return image

    def test_procedural_enter_uses_live_source_and_first_destination_cels(self):
        self.clip("idle", .75, -18, (Qt.GlobalColor.yellow, Qt.GlobalColor.red))
        self.clip("thinking", 1.45, 37, (Qt.GlobalColor.green, Qt.GlobalColor.cyan))
        timeline = PetTimeline("normal", 0.)
        source = self.render(timeline.sample(.32))
        timeline.request("thinking", .32, "casual", self.motion.duration, False)
        self.assertEqual(self.render(timeline.sample(.32)), source)
        # With both steady clips present the entire gesture can use their art.
        def unexpected_default(mode, pose):
            self.fail(f"Unexpected static {mode}/{pose} on a mixed-track gesture")
        self.render(timeline.sample(.61), unexpected_default)
        duration = self.motion.duration("casual", "enter_thinking")
        target = self.render(PetPlayback("thinking", 0.))
        self.assertEqual(self.render(timeline.sample(.32 + duration - 1e-7)), target)

    def test_reversing_a_partial_exit_resumes_the_original_authored_frame(self):
        self.clip("thinking", .82, 11, (Qt.GlobalColor.green, Qt.GlobalColor.red))
        timeline = PetTimeline("thinking", 5.)
        source = self.render(timeline.sample(5.32))
        timeline.request("normal", 5.32, "casual", self.motion.duration, False)
        self.assertEqual(self.render(timeline.sample(5.32)), source)
        interrupted = self.render(timeline.sample(5.54))
        timeline.request("thinking", 5.54, "casual", self.motion.duration, False)
        self.assertEqual(self.render(timeline.sample(5.54)), interrupted)
        returned = timeline.sample(5.76)
        self.assertEqual(returned.stage, "thinking")
        self.assertAlmostEqual(returned.elapsed, .32)
        self.assertEqual(self.render(returned), source)
        self.assertNotEqual(self.render(timeline.sample(6.)), source)
