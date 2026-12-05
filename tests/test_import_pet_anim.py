import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from PIL import Image, ImageDraw

from tools.import_pet_anim import main


class ImportPetAnimationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.anim = self.root / "anim"
        self.clip = self.anim / "normal" / "thinking"

    def run_import(self, source, *args):
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            return main([str(source), "--mode", "normal", "--clip", "thinking",
                         "--output-root", str(self.anim), *args])

    def test_folder_uses_shared_registration_numeric_order_and_manifest(self):
        frames = self.root / "source"
        frames.mkdir()
        for number, x in ((10, 12), (2, 2)):
            image = Image.new("RGBA", (20, 12))
            ImageDraw.Draw(image).rectangle((x, 4, x + 3, 7), fill=(250, 50, 10, 255))
            image.save(frames / f"pose{number}.png")
        self.run_import(frames, "--fps", "10", "--source-fps", "5", "--crop", "2", "2", "16", "8",
                        "--scale", "0.9", "--offset-y", "-2", "--no-flip-horizontal")
        paths = sorted(self.clip.glob("*.png"))
        self.assertEqual(len(paths), 4)
        self.assertEqual(paths[0].read_bytes(), paths[1].read_bytes())
        with Image.open(paths[0]) as first, Image.open(paths[2]) as later:
            self.assertEqual(first.size, (1254, 1254))
            self.assertGreater(first.getpixel((100, 610))[3], 225)
            self.assertEqual(later.getpixel((100, 610))[3], 0)
            self.assertEqual(first.getpixel((900, 610))[3], 0)
            self.assertGreater(later.getpixel((900, 610))[3], 225)
            self.assertEqual(first.getpixel((100, 5))[3], 0)
        self.assertEqual(json.loads((self.clip / "manifest.json").read_text()),
                         dict(fps=10.0, loop=True, flip_horizontal=False, scale=.9, offset_y=-2.))

    def test_variable_gif_holds_and_failed_reimport(self):
        gif = self.root / "hold.gif"
        images = [Image.new("RGB", (8, 8), c) for c in ("red", "green", "blue")]
        images[0].save(gif, save_all=True, append_images=images[1:], duration=[100, 300, 100])
        self.run_import(gif, "--fps", "10")
        frames = sorted(self.clip.glob("*.png"))
        self.assertEqual(len(frames), 5)
        self.assertEqual(frames[1].read_bytes(), frames[3].read_bytes())
        self.assertNotEqual(frames[1].read_bytes(), frames[-1].read_bytes())
        old = frames[-1].read_bytes()
        for options in ((), ("--replace", "--crop", "0", "0", "100", "100")):
            with self.assertRaises(SystemExit):
                self.run_import(gif, *options)
            self.assertEqual(frames[-1].read_bytes(), old)
        self.run_import(gif, "--replace", "--fps", "2")
        self.assertEqual(len(list(self.clip.glob("*.png"))), 1)
        self.assertEqual(list(self.clip.parent.iterdir()), [self.clip])

    def test_short_video(self):
        try:
            import cv2
            import numpy as np
        except ImportError:
            self.skipTest("OpenCV is optional for video import")
        movie = self.root / "hold.avi"
        writer = cv2.VideoWriter(str(movie), cv2.VideoWriter_fourcc(*"MJPG"), 4, (24, 16))
        if not writer.isOpened():
            self.skipTest("MJPEG encoder unavailable")
        try:
            for bgr in ((0, 0, 240), (0, 240, 0), (240, 0, 0), (200, 200, 200)):
                writer.write(np.full((16, 24, 3), bgr, dtype=np.uint8))
        finally:
            writer.release()
        self.run_import(movie, "--fps", "2")
        frames = sorted(self.clip.glob("*.png"))
        self.assertEqual(len(frames), 2)
        with Image.open(frames[0]) as first, Image.open(frames[1]) as second:
            self.assertGreater(first.getpixel((627, 627))[0], 220)
            self.assertGreater(second.getpixel((627, 627))[2], 220)


if __name__ == "__main__":
    unittest.main()
