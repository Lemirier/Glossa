"""Import a pet clip on one fixed, transparent 1254 px registration canvas.

Example (run from the project root):
  python tools/import_pet_anim.py poses/ --mode casual --clip thinking --source-fps 24 --fps 12

Use --no-flip-horizontal for art already facing its final screen direction.
Scale and offset-y are playback adjustments in the manifest. The crop is in
original source pixels and is shared by every frame, preserving the foot anchor.
"""

import argparse
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

from PIL import Image, ImageOps, ImageSequence


CANVAS = 1254
ANIM_ROOT = Path(__file__).resolve().parents[1] / "assets" / "glossa" / "anim"
STILL_FORMATS = {".png", ".webp", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}


def _number_order(path):
    return [int(part) if part.isdigit() else part
            for part in re.split(r"(\d+)", path.name.casefold())]


def _folder_frames(folder, fps):
    files = sorted((p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in STILL_FORMATS),
                   key=_number_order)
    for path in files:
        with Image.open(path) as image:
            yield ImageOps.exif_transpose(image).convert("RGBA"), 1 / fps


def _gif_frames(path):
    with Image.open(path) as gif:
        # Pillow applies the GIF disposal method and palette before conversion.
        for frame in ImageSequence.Iterator(gif):
            image = frame.convert("RGBA")
            duration = frame.info.get("duration") or 100
            yield image, Fraction(duration, 1000)


def _opencv_frames(path):
    try:
        import cv2
    except ImportError as exc:
        raise ValueError("Video import needs ffmpeg on PATH (or --ffmpeg PATH).") from exc

    capture = cv2.VideoCapture(str(path))
    try:
        if not capture.isOpened():
            raise ValueError(f"Could not open video: {path}")
        fps = capture.get(cv2.CAP_PROP_FPS)
        if not math.isfinite(fps) or fps <= 0:
            raise ValueError("No source frame rate; use --ffmpeg PATH to decode video timestamps.")
        step = 1 / Fraction(str(fps)).limit_denominator(100000)
        prior = None
        previous_time = Fraction(0)
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            if prior is not None:
                ms = capture.get(cv2.CAP_PROP_POS_MSEC)
                current_time = Fraction(str(ms)) / 1000 if math.isfinite(ms) else previous_time
                if current_time <= previous_time:
                    current_time = previous_time + step
                yield prior, current_time - previous_time
                previous_time = current_time
            else:
                ms = capture.get(cv2.CAP_PROP_POS_MSEC)
                previous_time = Fraction(str(ms)) / 1000 if math.isfinite(ms) else Fraction(0)
            channels = frame.shape[2] if frame.ndim == 3 else 1
            colors = {1: cv2.COLOR_GRAY2RGBA, 3: cv2.COLOR_BGR2RGBA, 4: cv2.COLOR_BGRA2RGBA}
            prior = Image.fromarray(cv2.cvtColor(frame, colors[channels]))
        if prior is not None:
            yield prior, step
    finally:
        capture.release()


def _frames(source, args, work):
    fps = Fraction(str(args.fps))
    if source.is_dir():
        return _folder_frames(source, Fraction(str(args.source_fps or args.fps)))
    if not source.is_file():
        raise ValueError(f"Input does not exist: {source}")
    if source.suffix.lower() in (".gif", ".webp"):
        return _gif_frames(source)
    ffmpeg = args.ffmpeg or shutil.which("ffmpeg")
    if not ffmpeg:
        return _opencv_frames(source)
    extracted = work / "decoded"
    extracted.mkdir()
    subprocess.run([str(ffmpeg), "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(source),
                    "-map", "0:v:0", "-an", "-vf", f"fps={fps}", "-pix_fmt", "rgba",
                    str(extracted / "%08d.png")], check=True)
    return _folder_frames(extracted, fps)


def _registered_frame(image, crop):
    if crop:
        x, y, w, h = crop
        if min(x, y) < 0 or min(w, h) < 1 or x + w > image.width or y + h > image.height:
            raise ValueError(f"Crop {tuple(crop)} is outside source canvas {image.size}.")
        image = image.crop((x, y, x + w, y + h))
    if image.size == (CANVAS, CANVAS):
        return image
    scale = CANVAS / max(image.size)
    size = tuple(max(1, round(dim * scale)) for dim in image.size)
    image = image.resize(size, Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (CANVAS, CANVAS))
    canvas.paste(image, ((CANVAS - image.width) // 2, (CANVAS - image.height) // 2))
    return canvas


def _write_frames(frames, target, fps, crop):
    # Sample the pose held at each output presentation time, including a short
    # last hold. Exact arithmetic keeps long 24->12 clips on the original cadence.
    step = 1 / Fraction(str(fps))
    end = Fraction(0)
    count = 0
    original_size = None
    for image, duration in frames:
        if original_size is None:
            original_size = image.size
        if image.size != original_size:
            raise ValueError("Source frame sizes differ. Register frames on a common source canvas first.")
        end += duration
        first = None
        while count * step < end:
            path = target / f"{count + 1:05d}.png"
            if first is None:
                _registered_frame(image, crop).save(path, compress_level=3)
                first = path
            else:
                shutil.copyfile(first, path)
            count += 1
    if not count:
        raise ValueError("Input contains no decodable frames.")
    return count


def _publish(staged, target, replace):
    if not replace or not target.exists():
        staged.rename(target)
        return
    if not target.is_dir() or target.is_symlink() or any(
        not item.is_file() or not (item.name == "manifest.json" or
                                    re.fullmatch(r"\d+\.(png|webp)", item.name, re.IGNORECASE))
        for item in target.iterdir()
    ):
        raise ValueError(f"Existing clip contains non-imported files: {target}")
    # Keep the recoverable old tree outside the auto-cleaned staging directory
    # until the fully written new clip has taken its place.
    backup = Path(tempfile.mkdtemp(prefix=f".{target.name}-previous-", dir=target.parent))
    old = backup / "clip"
    try:
        target.rename(old)
        try:
            staged.rename(target)
        except OSError:
            old.rename(target)
            raise
        shutil.rmtree(old)
    finally:
        if not old.exists():
            backup.rmdir()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("source", type=Path, help="Video, GIF/WebP, or naturally numbered frame folder")
    p.add_argument("--mode", required=True, choices=("casual", "normal", "serious", "takeover"))
    p.add_argument("--clip", required=True, choices=("idle", "enter_thinking", "thinking", "exit_thinking"))
    p.add_argument("--output-root", type=Path, default=ANIM_ROOT, help="Animation library root")
    p.add_argument("--fps", type=float, default=12, help="Output frame rate (1–120)")
    p.add_argument("--source-fps", type=float, help="Frame folder rate; defaults to output fps")
    p.add_argument("--crop", nargs=4, type=int, metavar=("X", "Y", "W", "H"))
    p.add_argument("--flip-horizontal", action=argparse.BooleanOptionalAction, default=None,
                   help="Flip at playback; defaults to the mode's native sprite orientation")
    p.add_argument("--loop", action=argparse.BooleanOptionalAction, default=None,
                   help="Repeat idle/thinking; transitions always hand off after one play")
    p.add_argument("--scale", type=float, default=1.0, help="Manifest scale (0.1–4)")
    p.add_argument("--offset-y", type=float, default=0, help="Manifest offset in logical pixels (−390…390)")
    p.add_argument("--ffmpeg", type=Path, help="Optional ffmpeg executable for video, preferred for alpha")
    p.add_argument("--replace", action="store_true", help="Replace an existing numbered clip after successful conversion")
    args = p.parse_args(argv)
    if not 1 <= args.fps <= 120 or not 0.1 <= args.scale <= 4 or not -390 <= args.offset_y <= 390:
        p.error("fps, scale or offset-y outside the supported range")
    if args.source_fps is not None and (
        not args.source.is_dir() or not math.isfinite(args.source_fps) or args.source_fps <= 0
    ):
        p.error("--source-fps requires a frame folder and a positive finite frame rate")
    looping = args.clip in ("idle", "thinking")
    if args.loop and not looping:
        p.error("Transition clips play once")
    target = args.output_root.resolve() / args.mode / args.clip
    if args.source.resolve().is_relative_to(target.resolve()):
        p.error("Source must be outside the destination clip")
    if target.exists() and not args.replace:
        p.error(f"Clip already exists: {target} (use --replace to reimport)")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=f".{args.clip}-import-", dir=target.parent) as tmp:
            work = Path(tmp)
            staged = work / "frames"
            staged.mkdir()
            frames = _frames(args.source.resolve(), args, work)
            try:
                count = _write_frames(frames, staged, args.fps, args.crop)
            finally:
                frames.close()
            manifest = dict(fps=args.fps, loop=looping if args.loop is None else args.loop,
                            flip_horizontal=args.mode != "takeover" if args.flip_horizontal is None else args.flip_horizontal,
                            scale=args.scale, offset_y=args.offset_y)
            (staged / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
            _publish(staged, target, args.replace)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        p.exit(1, f"Import failed: {exc}\n")
    print(f"Imported {count} frames at {args.fps:g} fps into {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
