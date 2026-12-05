"""Pose choreography, registered prop artwork and optional hand-drawn clips."""
from __future__ import annotations

import json
import math
import re
from collections import OrderedDict
from dataclasses import dataclass, replace
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageMath
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF, QRadialGradient,
    QTransform,
)


_ENTER_SECONDS = {"casual": .56, "normal": .54, "serious": .60, "takeover": .68}
_EXIT_SECONDS = {"casual": .46, "normal": .46, "serious": .42, "takeover": .52}
_ACTIONS = ("enter_thinking", "exit_thinking")


@dataclass(frozen=True, slots=True)
class PetPlayback:
    stage: str
    elapsed: float
    # On interruption the previous gesture runs backwards from its exact playhead.
    clip: str | None = None
    # The loop playhead from which this gesture departed. Also used when reversed.
    origin_elapsed: float = 0.


class PetTimeline:
    """Single-clock choreography. Sampling is pure, including across clip boundaries."""

    def __init__(self, visual_state: str, now: float):
        self.goal = "thinking" if visual_state == "thinking" else "idle"
        self.started = now
        self.action = None
        self.offset = 0.
        self.duration = 0.
        self.direction = 1
        self.origin_elapsed = 0.

    def sample(self, now: float) -> PetPlayback:
        age = max(0., now - self.started)
        if self.action is None:
            return PetPlayback(self.goal, age)
        remaining = self.duration - self.offset if self.direction == 1 else self.offset
        if age + 1e-9 >= remaining:
            resume = self.origin_elapsed if self.direction < 0 else 0.
            return PetPlayback(self.goal, resume + max(0., age - remaining))
        stage = "enter_thinking" if self.goal == "thinking" else "exit_thinking"
        elapsed = self.offset + self.direction * age
        return PetPlayback(stage, elapsed, self.action if self.action != stage else None,
                           self.origin_elapsed)

    def request(self, visual_state, now, mode, duration_for, reduced_motion):
        goal = "thinking" if visual_state == "thinking" else "idle"
        if goal == self.goal:
            return
        before = self.sample(now)
        self.goal, self.started = goal, now
        if reduced_motion:
            self.action = None
        elif before.stage in _ACTIONS:
            self.direction *= -1
            self.offset = before.elapsed
        else:
            self.action = "enter_thinking" if goal == "thinking" else "exit_thinking"
            self.duration = duration_for(mode, self.action)
            self.offset, self.direction = 0., 1
            self.origin_elapsed = before.elapsed


class DragSway:
    """Filter pointer speed and let the portrait settle independently of the window."""

    def __init__(self):
        self.lean = QPointF()
        self.updated = 0.
        self.held = False

    def value(self, now):
        age = max(0., now - self.updated)
        if self.held:
            # Holding the mouse still lets the portrait relax between move events.
            return self.lean * math.exp(-max(0., age - .032) / .085)
        u = min(1., age / .46)
        return self.lean * (1. - u) ** 2 * math.cos(math.pi * min(1., u * 1.85))

    def begin(self, now):
        self.lean = self.value(now)
        self.updated = now
        self.held = True

    def move(self, delta, now):
        dt = max(.001, now - self.updated)
        target = QPointF(math.tanh(delta.x() / (dt * 650.)), math.tanh(delta.y() / (dt * 650.)))
        self.lean += (target - self.lean) * -math.expm1(-dt / .055)
        self.updated = now

    def release(self, now):
        if self.held:
            self.lean = self.value(now)
            self.held = False
            self.updated = now


class OutputBeat:
    """Ease into and out of token delivery, including a retry or a rapid new turn."""

    def __init__(self):
        self.start = self.target = self.started = 0.

    def value(self, now):
        weight = _pet_ease((now - self.started) / .36)
        return self.start + (self.target - self.start) * weight

    def set(self, target, now):
        if target != self.target:
            self.start = self.value(now)
            self.target, self.started = target, now


@dataclass(frozen=True, slots=True)
class PetDrawing:
    stage: str
    u: float
    cel: tuple | None = None
    pose: PetPose | None = None
    idle: tuple | None = None
    thinking: tuple | None = None
    prop_strength: float = 1.
    scale: float = 1.
    offset: float = 0.

    def registered_y(self, frame, fraction):
        rise = self.pose.rise if self.pose is not None else 0.
        return frame.center().y() + self.offset + self.scale * ((fraction - .5) * frame.height() + rise)


class PetMotion:
    """Sample either one authored cel or one procedurally articulated portrait."""

    def __init__(self, root, button):
        self.clips = PetClips(root)
        self.button = QRectF(button)
        self._poses = _PoseSurfaces()
        self._eyelids = {}
        self._surface = QImage()
        self._mask = QImage()

    def prepare_eyelids(self, sprites):
        """Prepare the tiny registered skin patches while the portraits are loaded."""
        for key, image in sprites.items():
            if key in _EYE_RIMS and image.width() == 1254 and image.height() == 1254:
                self._eyelids[key] = _eyelid_cache_entry(image, *key)

    def duration(self, mode, stage):
        fallback = _ENTER_SECONDS if stage == "enter_thinking" else _EXIT_SECONDS
        return self.clips.duration(mode, stage) or fallback[mode]

    def _paint_protected(self, painter, draw):
        """Mask untrusted clip extents at logical window edges and around the control."""
        ratio = painter.device().devicePixelRatioF()
        if self._surface.isNull() or self._surface.devicePixelRatio() != ratio:
            self._surface = QImage(math.ceil(520 * ratio), math.ceil(660 * ratio),
                                   QImage.Format_ARGB32_Premultiplied)
            self._surface.setDevicePixelRatio(ratio)
            self._mask = QImage(self._surface.size(), self._surface.format())
            self._mask.setDevicePixelRatio(ratio)
            self._mask.fill(Qt.white)
            with QPainter(self._mask) as mask:
                mask.setCompositionMode(QPainter.CompositionMode_DestinationIn)
                for a, b, bounds in (
                    ((0, 0), (16, 0), (0, 0, 16, 660)),
                    ((520, 0), (504, 0), (504, 0, 16, 660)),
                    ((0, 0), (0, 16), (0, 0, 520, 16)),
                    ((0, 660), (0, 644), (0, 644, 520, 16)),
                ):
                    ramp = QLinearGradient(QPointF(*a), QPointF(*b))
                    ramp.setColorAt(0.08, Qt.transparent)
                    ramp.setColorAt(1., Qt.white)
                    mask.fillRect(QRectF(*bounds), ramp)
                mask.setCompositionMode(QPainter.CompositionMode_DestinationOut)
                for inset in range(6, 0, -1):
                    mask.fillRect(self.button.adjusted(-inset, -inset, inset, inset),
                                  QColor(255, 255, 255, (7 - inset) * 29))
                mask.fillRect(self.button, Qt.white)
        self._surface.fill(Qt.transparent)
        with QPainter(self._surface) as layer:
            layer.setRenderHints(painter.renderHints())
            draw(layer)
            layer.setCompositionMode(QPainter.CompositionMode_DestinationIn)
            layer.drawImage(QPointF(), self._mask)
        painter.drawImage(QPointF(), self._surface)

    def sample(self, mode, playback, phase, output):
        stage, elapsed = playback.clip or playback.stage, playback.elapsed
        u = 0.
        if stage in _ACTIONS:
            duration = self.duration(mode, stage)
            if elapsed >= duration and playback.clip is None:
                elapsed -= duration
                stage = "thinking" if stage == "enter_thinking" else "idle"
            else:
                u = min(1., max(0., elapsed / duration))
        authored = self.clips.frame(mode, stage, elapsed)
        if authored is not None:
            return PetDrawing(stage, u, cel=authored, scale=authored[1], offset=authored[2])

        pose = pose_motion(mode, stage, u, phase, output)
        idle = thinking = None
        if stage in _ACTIONS:
            entering = stage == "enter_thinking"
            idle = self.clips.frame(mode, "idle", playback.origin_elapsed if entering else 0.)
            thinking = self.clips.frame(mode, "thinking", 0. if entering else playback.origin_elapsed)
        if idle is not None or thinking is not None:
            # Articulate the actual departing and arriving cels. The loop's own
            # drawn pose already supplies its breathing and props at either seam.
            first, last = (idle, thinking) if entering else (thinking, idle)
            strength = (_pet_span(u, 0., .18) if first is not None else 1.)
            strength *= _pet_span(1. - u, 0., .18) if last is not None else 1.
            if strength < .001:
                # Use exactly the loop's sampling path while the displacement
                # is subpixel, so antialiasing also agrees at the splice.
                cel = first if u < .5 else last
                return PetDrawing(stage, u, cel=cel, scale=cel[1], offset=cel[2])
            pose = replace(pose, rise=pose.rise * strength, stretch=pose.stretch * strength,
                           lean=pose.lean * strength, angle=pose.angle * strength, nod=pose.nod * strength)
            idle_scale, idle_offset = idle[1:] if idle is not None else (1., 0.)
            thinking_scale, thinking_offset = thinking[1:] if thinking is not None else (1., 0.)
            scale = idle_scale + pose.mix * (thinking_scale - idle_scale)
            offset = idle_offset + pose.mix * (thinking_offset - idle_offset)
            return PetDrawing(stage, u, pose=pose, idle=idle, thinking=thinking, prop_strength=strength,
                              scale=scale, offset=offset)
        return PetDrawing(stage, u, pose=pose)

    def paint(self, painter, mode, visual, playback, phase, output, frame, sprite_for,
              reduced_motion=False, prop_strength=1., drawing=None, *, drag_lean=0., pat_progress=1.,
              drag_vertical=0.):
        if reduced_motion:
            painter.drawImage(frame, sprite_for(mode, visual))
            return
        drawing = drawing or self.sample(mode, playback, phase, output)
        mixed = drawing.idle is not None or drawing.thinking is not None
        drag = max(-1., min(1., drag_lean))
        vertical = max(-1., min(1., drag_vertical))
        pat = _pet_span(pat_progress, 0., .25) * (1. - _pet_span(pat_progress, .29, 1.))
        sway = pat * math.sin(math.tau * pat_progress)

        def sprite(name):
            cel = drawing.thinking if name == "thinking" else drawing.idle
            if cel is not None:
                return cel[0]
            art = sprite_for(mode, name)
            return art if mixed else _blink_sprite(art, mode, name, phase, self._eyelids)

        def draw(p):
            if drawing.cel is not None:
                art, scale, offset = drawing.cel
                rect = QRectF(0., 0., frame.width() * scale, frame.height() * scale)
                rect.moveCenter(frame.center() + QPointF(0., offset))
                p.drawImage(rect, art)
                return
            pose = drawing.pose
            image = sprite(pose.sprite_state)
            alternate = sprite(pose.alternate_state) if pose.alternate_state else None
            self._draw_pose(p, mode, drawing.stage, drawing.u, phase, output, frame, pose, image,
                            alternate, prop_strength * drawing.prop_strength, mixed)

        def registered(layer):
            layer.save()
            if mode == "takeover":
                layer.translate(-1.4 * drag, -1.2 * (vertical + pat))
            elif drag or vertical or pat:
                pivot = QPointF(frame.center().x(), frame.top() + .89 * frame.height())
                layer.translate(pivot + QPointF(0., 1.5 * vertical - 1.6 * pat))
                layer.rotate(1.5 * drag + .6 * sway)
                layer.translate(-pivot)
            if mixed:
                layer.translate(frame.center() + QPointF(0., drawing.offset))
                layer.scale(drawing.scale, drawing.scale)
                layer.translate(-frame.center())
            draw(layer)
            if pat and prop_strength:
                # Register the little glints to the same plate as the crown.
                if drawing.pose:
                    site = pose_point(frame, drawing.pose, .65, .23)
                else:
                    site = frame.center() + QPointF(.15 * frame.width() * drawing.scale,
                                                    drawing.offset - .27 * frame.height() * drawing.scale)
                _pat_glints(layer, site, mode, pat_progress, pat * prop_strength)
            layer.restore()

        if mixed or drawing.cel is not None:
            self._paint_protected(painter, registered)
        else:
            registered(painter)

    def _draw_pose(self, painter, mode, stage, u, phase, output, frame, pose, image,
                   alternate, prop_strength, protected):
        def map_point(x, y, sprite=None):
            return pose_point(frame, pose, x, y, sprite)

        def props(behind):
            if prop_strength <= 0. or (behind and mode != "takeover"):
                return
            # All registered marks live inside this padded envelope in either pose.
            rect = QRectF(map_point(.10, 0.), map_point(.75, .63)).normalized().adjusted(-8, -8, 8, 8)
            def draw(p):
                p.save()
                p.setOpacity(p.opacity() * prop_strength)
                paint_pet_props(p, mode, stage, u, phase, output, pose, map_point, behind)
                p.restore()
            if protected or (QRectF(16, 16, 488, 628).contains(rect) and not self.button.intersects(rect)):
                draw(painter)
            else:
                self._paint_protected(painter, draw)

        props(True)
        paint_pose_sprite(painter, image, frame, pose, alternate, self._poses)
        props(False)


# Optional hand-drawn clips. No image is decoded until it is actually displayed.
@dataclass(frozen=True, slots=True)
class _PetClip:
    frames: tuple[Path, ...]
    fps: float
    loop: bool
    flip: bool
    scale: float
    offset_y: float

    @property
    def duration(self):
        return len(self.frames) / self.fps


def _manifest_number(settings, key, default, lower, upper):
    value = settings.get(key)
    if type(value) not in (int, float):
        return default
    # Clamp before conversion to handle even oversize integers in a manifest.
    if isinstance(value, float) and not math.isfinite(value):
        return default
    return float(max(lower, min(upper, value)))


class PetClips:
    """Lazy numeric PNG/WebP sequences; missing clips cost one lookup per run."""

    MODES = frozenset(("casual", "normal", "serious", "takeover"))
    CLIPS = frozenset(("idle", "enter_thinking", "thinking", "exit_thinking"))
    _CACHE_BYTES = 64 * 1024 * 1024
    _CACHE_FRAMES = 48

    def __init__(self, root: Path | None):
        self.root = Path(root) if root is not None else None
        self._clips: dict[tuple[str, str], _PetClip | None] = {}
        self._images: OrderedDict[tuple[Path, bool], QImage] = OrderedDict()
        self._image_bytes = 0

    def _discover(self, mode, clip):
        if self.root is None or mode not in self.MODES or clip not in self.CLIPS:
            return None
        folder = self.root / mode / clip
        try:
            numbered = []
            for path in folder.iterdir():
                if path.suffix.casefold() not in (".png", ".webp"):
                    continue
                number = re.search(r"([0-9]+)$", path.stem)
                if number is not None and path.is_file():
                    numbered.append((int(number[1]), path.name.casefold(), path))
            if not numbered:
                return None
            manifest = folder / "manifest.json"
            settings = json.loads(manifest.read_text(encoding="utf-8-sig")) if manifest.is_file() else {}
            if not isinstance(settings, dict):
                return None
        except (OSError, UnicodeError, ValueError, RecursionError):
            return None

        loop = settings.get("loop", True)
        flip = settings.get("flip_horizontal")
        return _PetClip(
            frames=tuple(item[2] for item in sorted(numbered)),
            fps=_manifest_number(settings, "fps", 12., 1., 120.),
            loop=clip in ("idle", "thinking") and loop is not False,
            flip=flip if isinstance(flip, bool) else mode != "takeover",
            scale=_manifest_number(settings, "scale", 1., .1, 4.),
            offset_y=_manifest_number(settings, "offset_y", 0., -390., 390.),
        )

    def _metadata(self, mode, clip):
        key = (mode, clip)
        if key not in self._clips:
            self._clips[key] = self._discover(mode, clip)
        return self._clips[key]

    def duration(self, mode, clip):
        sequence = self._metadata(mode, clip)
        return sequence.duration if sequence is not None else None

    def frame(self, mode, clip, elapsed):
        """Return the sampled image, logical scale and vertical offset, or defer to track A."""
        sequence = self._metadata(mode, clip)
        if sequence is None:
            return None
        age = max(0., elapsed) if math.isfinite(elapsed) else 0.
        n = len(sequence.frames)
        if sequence.loop:
            # The tiny tolerance keeps exact frame boundaries stable when a Qt
            # timestamp is subtracted from a much larger monotonic clock.
            index = int((age % sequence.duration) * sequence.fps + 1e-9) % n
        else:
            index = min(n - 1, int(min(age, sequence.duration) * sequence.fps + 1e-9))
        path = sequence.frames[index]
        key = (path, sequence.flip)
        image = self._images.get(key)
        if image is not None:
            self._images.move_to_end(key)
        else:
            image = QImage(str(path))
            if image.isNull():
                self._clips[(mode, clip)] = None
                return None
            if sequence.flip:
                image = image.flipped(Qt.Horizontal)
            size = image.sizeInBytes()
            if size <= self._CACHE_BYTES:
                while self._images and (self._image_bytes + size > self._CACHE_BYTES
                                        or len(self._images) >= self._CACHE_FRAMES):
                    _, old = self._images.popitem(last=False)
                    self._image_bytes -= old.sizeInBytes()
                self._images[key] = image
                self._image_bytes += size
        return image, sequence.scale, sequence.offset_y


# The mesh is defined in the same after-mirroring image coordinates as the prop anchors.
_BODY_ROWS = (0.0, 0.29, 0.43, 0.55, 0.72, 0.85, 1.0)


def _pet_ease(value):
    f = min(1.0, max(0.0, value))
    return f * f * (3.0 - 2.0 * f)


def _pet_span(value, lo, hi):
    return _pet_ease((value - lo) / (hi - lo))


# Each station is (x, upper lash, lower rim) on the mirrored 1254px plate.
# The two corners pin the swept lashes. Astra's feather-covered eye has no track.
_EYE_RIMS = {
    ("casual", "normal"): (
        ((448,382,382), (461,369,402), (475,350,426), (497,343,430), (511,352,423), (521,381,390)),
        ((596,382,382), (606,374,447), (630,366,456), (649,362,455), (673,389,450), (687,407,446), (708,441,441))),
    ("casual", "thinking"): (
        ((459,400,400), (471,388,425), (489,375,449), (507,379,462), (525,398,461), (535,429,442)),
        ((600,429,429), (611,417,472), (632,410,486), (650,414,488), (674,429,482), (693,446,473), (714,463,463))),
    ("normal", "normal"): (
        ((427,416,416), (444,397,439), (461,370,457), (480,370,465), (499,383,461), (510,408,435)),
        ((586,416,416), (597,399,468), (621,392,483), (641,385,490), (665,413,482), (682,429,472), (704,463,463))),
    ("normal", "thinking"): (
        ((455,398,398), (468,381,428), (483,363,448), (501,368,455), (519,379,452), (534,400,427)),
        ((606,424,424), (616,412,476), (640,403,488), (659,406,491), (681,421,486), (697,442,475), (717,467,467))),
    ("serious", "normal"): (
        ((438,458,458), (455,445,479), (469,430,495), (486,433,507), (506,444,510), (520,469,505), (525,489,498)),
        ((589,465,465), (602,444,486), (617,430,508), (640,433,513), (663,436,506), (683,449,489), (707,467,467))),
    ("serious", "thinking"): (
        ((445,455,455), (461,444,475), (476,426,490), (494,431,504), (512,441,505), (529,461,499), (533,480,489)),
        ((592,454,454), (607,434,483), (621,422,497), (643,423,501), (664,422,497), (686,425,481), (710,446,446))),
    ("takeover", "normal"): (
        ((600,483,483), (616,463,491), (635,452,496), (661,450,496), (685,445,493), (708,444,481), (737,457,457)),),
    ("takeover", "thinking"): (
        ((595,498,498), (612,482,503), (635,478,510), (661,470,509), (686,465,502), (709,461,488), (733,465,465)),),
}
_BLINK_PERIOD = {"casual": 4.65, "normal": 5.15, "serious": 5.75, "takeover": 8.2}


def _blink_amount(mode, phase):
    period = _BLINK_PERIOD[mode]
    duration = .26 if mode == "takeover" else .15
    u = ((phase % period) - (period - duration)) / duration
    return _pet_span(u, 0., .42) * (1. - _pet_span(u, .46, 1.))


# Sampled base skin and lash ink, in the same order as the eye registrations.
_LID_PALETTE = {
    ("casual", "normal"): (("#FCE1D4", "#58433D"), ("#FCE8DD", "#49302B")),
    ("casual", "thinking"): (("#FCE4D8", "#5F433A"), ("#FCE2D5", "#503E37")),
    ("normal", "normal"): (("#FDEEE2", "#593F38"), ("#FDF0E5", "#4E3630")),
    ("normal", "thinking"): (("#FDEFE5", "#43322A"), ("#FDEDE2", "#44302D")),
    ("serious", "normal"): (("#FDF1E8", "#51372F"), ("#FDF1E7", "#5A433C")),
    ("serious", "thinking"): (("#FDEEE0", "#4A3128"), ("#FDEEE3", "#45312B")),
    ("takeover", "normal"): (("#F8E2E2", "#382428"),),
    ("takeover", "thinking"): (("#F8E3E3", "#352B2C"),),
}


def _above(channel, value):
    return channel.point(lambda pixel: 255 if pixel > value else 0)


def _lid_plate(image, mode, rim, skin):
    """Restore skin behind one open eye once, preserving the foreground fringe."""
    xs = [x for x, _, _ in rim]
    ys = [y for _, upper, lower in rim for y in (upper, lower)]
    left, top = min(xs) - 28, min(ys) - 28
    crop = image.copy(left, top, max(xs) - left + 28, max(ys) - top + 28).convertToFormat(QImage.Format_RGBA8888)
    plate = Image.frombuffer("RGBA", (crop.width(), crop.height()), crop.constBits(),
                             "raw", "RGBA", crop.bytesPerLine(), 1).convert("RGB")
    red, green, blue = plate.split()
    upper = [(x - left, y - top) for x, y, _ in rim]
    contour = upper + [(x - left, y - top) for x, _, y in reversed(rim)]
    mask = Image.new("L", plate.size)
    outline = ImageDraw.Draw(mask)
    outline.polygon(contour, fill=255)
    outline.line(contour + [contour[0]], fill=255, width=11, joint="curve")

    # Normalized convolution of exposed skin carries the original blush and
    # shadow through the eye opening without stretching a single row of hair.
    samples = ImageChops.darker(_above(red, 228), _above(green, 167))
    samples = ImageChops.darker(samples, _above(ImageChops.subtract(red, green), 4))
    samples = ImageChops.darker(samples, ImageChops.invert(mask))
    blur = ImageFilter.GaussianBlur(19)
    weights = samples.filter(blur)
    channels = []
    for channel, base in zip((red, green, blue), QColor(skin).getRgb()[:3]):
        pigment = ImageChops.multiply(channel, samples).filter(blur)
        tone = ImageMath.lambda_eval(
            lambda v: (v["pigment"] * 255 + base * 15) / (v["weights"] + 15),
            pigment=pigment, weights=weights,
        )
        channels.append(tone.convert("L"))
    lid = Image.merge("RGB", channels).filter(ImageFilter.GaussianBlur(2))

    if mode != "takeover":
        # A connected matte distinguishes the brown fringe from isolated iris
        # pigment. Keep the occluding fringe only above the rim or at the
        # temple, where the painted lash runs into the hair.
        hair = ImageChops.darker(_above(red, 105), ImageChops.invert(_above(red, 225)))
        hair = ImageChops.darker(hair, _above(ImageChops.subtract(red, green), 12))
        hair = ImageChops.darker(hair, _above(ImageChops.subtract(green, blue), 2))
        ImageDraw.Draw(hair).rectangle((0, 0, hair.width-1, hair.height-1), outline=255)
        ImageDraw.floodfill(hair, (0, 0), 128)
        fringe = hair.point(lambda pixel: 255 if pixel == 128 else 0).filter(ImageFilter.MaxFilter(3))
        edge = Image.new("L", plate.size)
        bounds = ImageDraw.Draw(edge)
        span = max(xs) - min(xs)
        if max(xs) < 570:
            bounds.rectangle((0, 0, min(xs) + .18 * span - left, edge.height), fill=255)
        else:
            bounds.rectangle((max(xs) - .17 * span - left, 0, edge.width, edge.height), fill=255)
        bounds.polygon([(0, 0)] + [(x, y - 2) for x, y in upper] + [(edge.width, 0)], fill=255)
        mask = ImageChops.subtract(mask, ImageChops.multiply(fringe, edge.filter(ImageFilter.GaussianBlur(2))))
    lid.putalpha(mask.filter(ImageFilter.GaussianBlur(1.25)))
    return QPointF(left, top), lid.toqimage()


def _lid_curve(path, points):
    # Catmull-Rom stencils through the measured rims avoid a faceted silhouette.
    for i, (start, stop) in enumerate(zip(points, points[1:])):
        before = points[max(0, i - 1)]
        after = points[min(i + 2, len(points) - 1)]
        path.cubicTo(start + (stop - before) / 6., stop - (after - start) / 6., stop)


def _lid_band(points, return_points):
    path = QPainterPath(points[0])
    _lid_curve(path, points)
    back = return_points[::-1]
    path.lineTo(back[0])
    _lid_curve(path, back)
    path.closeSubpath()
    return path


def _eyelid_cache_entry(image, mode, sprite):
    key = mode, sprite
    eyes = [(rim, _lid_plate(image, mode, rim, skin), QColor(ink))
            for rim, (skin, ink) in zip(_EYE_RIMS[key], _LID_PALETTE[key])]
    return image.cacheKey(), eyes


def _blink_sprite(image, mode, sprite, phase, cache):
    closure = _blink_amount(mode, phase)
    if mode == "takeover" and sprite == "thinking":
        closure *= .075
    if closure < .01 or image.width() != 1254 or image.height() != 1254:
        return image
    key = mode, sprite
    if key not in cache or cache[key][0] != image.cacheKey():
        cache[key] = _eyelid_cache_entry(image, mode, sprite)
    result = image.copy()
    with QPainter(result) as p:
        p.setRenderHint(QPainter.Antialiasing)
        p.setOpacity(_pet_span(closure, 0., .30))
        for rim, (origin, plate), ink in cache[key][1]:
            start, stop = rim[0][0], rim[-1][0]
            upper, lower, lash = [], [], []
            for x, y0, y1 in rim:
                t = (x - start) / (stop - start)
                arc = math.sin(math.pi * t)
                corners = rim[0][1] + t * (rim[-1][1] - rim[0][1])
                closed = corners + (10. if mode == "takeover" else 13.) * arc
                y = y0 + (closed - y0) * closure
                upper.append(QPointF(x, y))
                lower.append(QPointF(x, y1 + (closed - y1) * closure))
                lash.append(QPointF(x, y + arc * (9. - 4.5 * closure)))
            # The original iris shows through the shrinking aperture. An
            # odd-even path also closes it cleanly when both curves coincide.
            lid = QPainterPath()
            # The wider sampled skin margin is only needed to estimate colour.
            lid.addRect(QRectF(origin.x() + 16, origin.y() + 16,
                               plate.width() - 32, plate.height() - 32))
            lid.addPath(_lid_band(upper, lower))
            p.save()
            p.setClipPath(lid)
            p.drawImage(origin, plate)
            p.restore()
            p.fillPath(_lid_band(upper, lash), ink)
    return result


@dataclass(frozen=True, slots=True)
class PetPose:
    mode: str
    mix: float
    rise: float
    stretch: float
    lean: float
    angle: float
    nod: float
    wrist_mix: float | None = None

    @property
    def sprite_state(self):
        return "thinking" if self.mix >= 0.5 else "normal"

    @property
    def alternate_state(self):
        if 0.0 < self.mix < 1.0:
            return "normal" if self.sprite_state == "thinking" else "thinking"
        return None


def pose_at_rest(mode, sprite_state):
    return PetPose(mode, float(sprite_state == "thinking"), 0, 0, 0, 0, 0)


# Values are lift (logical px), body elongation, shoulder displacement (px),
# head angle (degrees) and head dip (px). Both ends join their respective loop.
_ZERO_BEAT = (0, 0, 0, 0, 0)
_ACTION_BEATS = {
    ("casual", "enter_thinking"): (
        (0, _ZERO_BEAT), (.20, (0, -.050, -1.4, -1.1, 1.0)),
        (.47, (-9, .017, 2.1, 1.8, -1.0)), (.74, (0, -.022, -.7, -.8, .8)),
        (.89, (0, .005, .3, .3, 0)), (1, _ZERO_BEAT)),
    ("casual", "exit_thinking"): (
        (0, _ZERO_BEAT), (.20, (0, -.012, -.6, .6, .7)),
        (.48, (0, .040, 1.6, -1.8, -1.3)), (.76, (0, -.010, -.4, .5, .4)),
        (1, _ZERO_BEAT)),
    ("normal", "enter_thinking"): (
        (0, _ZERO_BEAT), (.25, (0, -.004, .5, 2.2, 3)),
        (.60, (0, .004, -.9, -2.5, -.6)), (.82, (0, 0, .2, .35, .2)),
        (1, _ZERO_BEAT)),
    ("normal", "exit_thinking"): (
        (0, _ZERO_BEAT), (.22, (0, -.004, -.7, -1.2, 1.0)),
        (.54, (0, .012, .8, 1.1, -1.2)), (.83, (0, -.003, 0, -.3, .3)),
        (1, _ZERO_BEAT)),
    ("serious", "enter_thinking"): (
        (0, _ZERO_BEAT), (.27, (0, -.007, -2.9, -1.3, 1.6)),
        (.45, (0, -.006, -2.6, -.9, 1.4)), (.69, (0, .007, 1.4, 1.0, -.7)),
        (1, _ZERO_BEAT)),
    ("serious", "exit_thinking"): (
        (0, _ZERO_BEAT), (.24, (0, .003, .4, -.6, -.3)),
        (.55, (0, -.010, -1.1, 1.7, 2.1)), (.82, (0, .002, .2, -.2, -.2)),
        (1, _ZERO_BEAT)),
    ("takeover", "enter_thinking"): (
        (0, _ZERO_BEAT), (.57, (-5, 0, 0, 0, 0)), (1, _ZERO_BEAT)),
    ("takeover", "exit_thinking"): (
        (0, _ZERO_BEAT), (.55, (1.8, 0, 0, 0, 0)), (1, _ZERO_BEAT)),
}


def _pet_beats(points, u):
    for (lo, start), (hi, end) in zip(points, points[1:]):
        if u <= hi:
            w = _pet_span(u, lo, hi)
            return tuple(a + (b - a) * w for a, b in zip(start, end))
    return points[-1][1]


def _pet_loop(mode, thinking, phase, output):
    def wave(period):
        return math.sin(math.tau * phase / period)

    if mode == "takeover":
        return (3.9 * wave(6.8) if thinking else 4.5 * wave(5.7), 0, 0, 0, 0)
    if mode == "casual":
        if thinking:
            rhythm = wave(2.9) + .15 * output * wave(1.45)
            return (0, .005 * wave(2.5), 1.5 * rhythm, 1.4 * rhythm, .3 * wave(1.45))
        return (0, .009 * wave(2.25), 1.65 * wave(3.2), .65 * wave(3.2), 0)
    if mode == "serious":
        if thinking:
            cycle = phase % 4.8
            def check(start):
                t = (cycle - start) / .32
                return math.sin(math.pi * t) ** 2 if 0 < t < 1 else 0.
            checks = check(3.05) + .72 * check(3.56)
            return (0, .002 * wave(4.1), -.45 * wave(4.8),
                    .44 * wave(4.8) + 1.15 * checks, 1.10 * checks + .14 * output * wave(1.3))
        return (0, .0032 * wave(3.8), .26 * wave(4.8), .26 * wave(4.8), 0)
    if thinking:
        rhythm = wave(2.4) + .22 * output * wave(1.2)
        return (0, .004 * wave(3.05), .85 * rhythm, 1.1 * rhythm, .5 * wave(1.2))
    return (0, .006 * wave(3.35), .55 * wave(4.4), .35 * wave(4.4), 0)


def pose_motion(mode, stage, u, phase, output=0.0):
    if stage == "idle" or stage == "thinking":
        return PetPose(mode, float(stage == "thinking"), *_pet_loop(mode, stage == "thinking", phase, output))
    entering = stage == "enter_thinking"
    u = max(0.0, min(1.0, u))
    mix = _pet_span(u, .28, .66)
    if not entering:
        mix = 1.0 - mix
    idle = _pet_loop(mode, False, phase, output)
    thinking = _pet_loop(mode, True, phase, output)
    action = _pet_beats(_ACTION_BEATS[mode, stage], u)
    # Exchange the whole sleeve at maximum jump/nod velocity, halfway between
    # its anticipation and its crest. Enter and return have different beats.
    wrist = None
    if mode in ("casual", "normal"):
        beats = _ACTION_BEATS[mode, stage]
        peak = (beats[1][0] + beats[2][0]) * .5
        half_width = .015 if mode == "casual" else .017
        wrist = _pet_span(u, peak - half_width, peak + half_width)
        if not entering:
            wrist = 1. - wrist
    return PetPose(mode, mix, *(a + (b - a) * mix + k for a, b, k in zip(idle, thinking, action)),
                   wrist_mix=wrist)


# The hat/eye line and outer hand travel different distances between the original
# drawings. Register the two poses around those landmarks while exchanging ink.
_REGISTRATION = {
    # crown, eye line, outer hand offsets (fractions of the 390 px drawing)
    "casual": (-.008, .013, .008, .027, .066, .067),
    "normal": (.026, -.003, .015, -.005, .005, .008),
    "serious": (.005, -.041, .005, -.005, -.023, -.021),
}


def _pet_vertex(frame, pose, x, y, sprite):
    px = frame.x() + x * frame.width()
    py = frame.y() + y * frame.height() + pose.rise
    if pose.mode == "takeover":
        return QPointF(px, py)

    # Lower boots share an immobile plane. Lean increases through the torso
    # and the head rotates around its own neck, independently of breathing.
    free = 1.0 - _pet_span(y, .50, .85)
    neck = 1.0 - _pet_span(y, .40, .72)
    px += pose.lean * free
    py += (y - .85) * frame.height() * pose.stretch * free
    angle = math.radians(pose.angle) * neck
    arm_x, arm_y = (x - .50) * frame.width(), (y - .48) * frame.height()
    c, s = math.cos(angle) - 1.0, math.sin(angle)
    px += c * arm_x - s * arm_y
    py += s * arm_x + c * arm_y + pose.nod * neck
    alignment = pose.mix - float(sprite == "thinking")
    if alignment:
        crown_x, crown_y, dx, dy, hand_x, hand_y = _REGISTRATION[pose.mode]
        crown = 1.0 - _pet_span(y, .16, .32)
        dx += (crown_x - dx) * crown
        dy += (crown_y - dy) * crown
        hand = (1.0 - x) * _pet_span(y, .29, .44) * (1.0 - _pet_span(y, .55, .72))
        px += alignment * (dx * neck + (hand_x - dx) * hand) * frame.width()
        py += alignment * (dy * neck + (hand_y - dy) * hand) * frame.height()
    return QPointF(px, py)


def _pet_strip(frame, pose, lo, hi, sprite):
    return tuple(_pet_vertex(frame, pose, x, y, sprite)
                 for x, y in ((0, lo), (1, lo), (1, hi), (0, hi)))


def _pet_triangle(frame, lo, hi, corners, upper):
    a, b, c, d = corners
    horizontal = (b - a if upper else c - d) / frame.width()
    vertical = (c - b if upper else d - a) / ((hi - lo) * frame.height())
    origin = a - frame.left() * horizontal - (frame.top() + lo * frame.height()) * vertical
    return QTransform(horizontal.x(), horizontal.y(), vertical.x(), vertical.y(),
                      origin.x(), origin.y())


def pose_point(frame, pose, x, y, sprite=None):
    point = QPointF(frame.x() + x * frame.width(), frame.y() + y * frame.height())
    if pose.mode == "takeover":
        return point + QPointF(0, pose.rise)
    for lo, hi in zip(_BODY_ROWS, _BODY_ROWS[1:]):
        if y <= hi:
            corners = _pet_strip(frame, pose, lo, hi, sprite or pose.sprite_state)
            return _pet_triangle(frame, lo, hi, corners, x >= (y - lo) / (hi - lo)).map(point)
    return point + QPointF(0, pose.rise)


def _pet_paint_art(painter, image, frame, pose, sprite):
    if pose.mode == "takeover" or (pose.alternate_state is None and
            not any((pose.stretch, pose.lean, pose.angle, pose.nod))):
        painter.drawImage(frame.translated(0, pose.rise), image)
        return
    for lo, hi in zip(_BODY_ROWS, _BODY_ROWS[1:]):
        vertices = _pet_strip(frame, pose, lo, hi, sprite)
        a, b, c, d = vertices
        band = QRectF(frame.left(), frame.top() + lo * frame.height(),
                      frame.width(), (hi - lo) * frame.height())
        source = QRectF(0, lo * image.height(), image.width(), (hi - lo) * image.height())
        for upper, triangle in ((True, (a, b, c)), (False, (a, c, d))):
            clip = QPainterPath()
            clip.addPolygon(QPolygonF(triangle))
            clip.closeSubpath()
            painter.save()
            painter.setClipPath(clip, Qt.ClipOperation.IntersectClip)
            painter.setWorldTransform(_pet_triangle(frame, lo, hi, vertices, upper), True)
            painter.drawImage(band, image, source)
            painter.restore()


class _PoseSurfaces:
    """Two registered cels and their feather mask, allocated only during a handoff."""
    def __init__(self):
        self.images = ()

    def for_frame(self, bounds, ratio):
        width = math.ceil(bounds.width() * ratio)
        height = math.ceil(bounds.height() * ratio)
        if (not self.images or self.images[0].width() != width
                or self.images[0].height() != height or self.images[0].devicePixelRatio() != ratio):
            self.images = tuple(QImage(width, height, QImage.Format_ARGB32_Premultiplied)
                                for _ in range(3))
            for image in self.images:
                image.setDevicePixelRatio(ratio)
        return self.images


def _pet_handoff(painter, image, alternate, frame, pose, surfaces):
    # Change each articulated group as a unit. The ink in both eyes switches on
    # the same beat, the wrist travels with its prop, and both shoes settle together.
    # Wide spatial feathers at the neck and hips keep outlines connected.
    mix = pose.mix
    head = _pet_span(mix, .40, .52) if pose.mode == "takeover" else float(mix >= .40)
    wrist = pose.wrist_mix if pose.wrist_mix is not None else _pet_span(mix, .445, .497)
    if (mix < .40 and wrist == 0.) or (mix >= .64 and wrist == 1.):
        sprite = "normal" if mix < .40 else "thinking"
        art = image if pose.sprite_state == sprite else alternate
        _pet_paint_art(painter, art, frame, pose, sprite)
        return
    waist = _pet_span(mix, .46, .64)
    feet = _pet_span(mix, .58, .63)
    start = QPointF(frame.left(), frame.top() + pose.rise)
    mask = QLinearGradient(start, start + QPointF(0, frame.height()))
    end_of_face = .44 if pose.mode == "takeover" else .38
    for y, weight in ((0., head), (end_of_face, head), (.49, wrist), (.64, wrist),
                      (.71, waist), (.81, feet), (1., feet)):
        mask.setColorAt(y, QColor(255, 255, 255, round(255 * weight)))

    bounds = frame.adjusted(-18, -18, 18, 18)
    origin = bounds.topLeft()
    normal, thinking, field = surfaces.for_frame(bounds, painter.device().devicePixelRatioF())
    with QPainter(field) as p:
        p.translate(-origin)
        p.setCompositionMode(QPainter.CompositionMode_Source)
        p.fillRect(bounds, mask)
        # The airplane and cup sit beside the chin at eye height. Give the
        # hand and its prop one elliptical timing field on the camera-left side.
        if pose.mode != "takeover":
            x, y = (.30, .44) if pose.mode == "casual" else (.35, .49)
            p.translate(frame.x() + x * frame.width(), frame.y() + y * frame.height() + pose.rise)
            p.scale(.18 * frame.width(), .14 * frame.height())
            for op, weight in ((QPainter.CompositionMode_DestinationOut, 1.),
                               (QPainter.CompositionMode_Plus, wrist)):
                if not weight:
                    continue
                p.setCompositionMode(op)
                radial = QRadialGradient(QPointF(), 1.)
                color = QColor(255, 255, 255, round(255 * weight))
                radial.setColorAt(0., color)
                radial.setColorAt(.58, color)
                radial.setColorAt(1., Qt.transparent)
                p.fillRect(QRectF(-1, -1, 2, 2), radial)
    for sprite, layer, composition in (
            ("normal", normal, QPainter.CompositionMode_DestinationOut),
            ("thinking", thinking, QPainter.CompositionMode_DestinationIn)):
        art = image if pose.sprite_state == sprite else alternate
        layer.fill(Qt.transparent)
        with QPainter(layer) as p:
            p.setRenderHints(painter.renderHints())
            p.translate(-origin)
            _pet_paint_art(p, art, frame, pose, sprite)
            p.setCompositionMode(composition)
            p.drawImage(origin, field)

    # Add the complementary premultiplied contributions. Overpainting with
    # SourceOver here would make the solid cheeks translucent at intermediate weights.
    with QPainter(normal) as p:
        p.setCompositionMode(QPainter.CompositionMode_Plus)
        p.drawImage(QPointF(), thinking)
    painter.drawImage(origin, normal)


def paint_pose_sprite(painter, image, frame, pose, alternate=None, surfaces=None):
    """Draw one continuous, foot-anchored silhouette in logical window coordinates."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    if alternate is None or pose.alternate_state is None:
        _pet_paint_art(painter, image, frame, pose, pose.sprite_state)
    else:
        _pet_handoff(painter, image, alternate, frame, pose, surfaces or _PoseSurfaces())
    painter.restore()


# Registrations are on the 1254px source canvas, after the desktop mirror has
# been applied. Light and pigment sit beside the outlines painted on the cel.
_PROP_ANCHORS = {
    "casual": {"normal": (.211, .375), "thinking": (.303, .451)},
    "normal": {"normal": (.372, .439), "thinking": (.379, .451)},
    "serious": {"normal": (.301, .469), "thinking": (.294, .452)},
    "takeover": {"normal": (.312, .481), "thinking": (.321, .480)},
}


def _prop_ease(t, start, end):
    t = max(0., min(1., (t - start) / (end - start)))
    return t * t * (3 - 2 * t)


def _prop_beat(t, start, crest, release, end):
    return _prop_ease(t, start, crest) * (1 - _prop_ease(t, release, end))


def _prop_color(hex_color, alpha):
    c = QColor(hex_color)
    c.setAlpha(max(0, min(255, round(alpha))))
    return c


def _prop_pen(hex_color, alpha, width):
    return QPen(_prop_color(hex_color, alpha), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)


def _prop_curve(coords):
    path = QPainterPath(QPointF(coords[0], coords[1]))
    path.cubicTo(*coords[2:])
    return path


def _prop_stroke(p, path, color, alpha, width, head=1., tail=0.):
    if alpha < 1 or head <= tail:
        return
    p.setBrush(Qt.NoBrush)
    p.setPen(_prop_pen(color, alpha, width))
    p.drawPath(path if tail == 0. and head == 1. else path.trimmed(tail, head))


def _prop_star(p, x, y, size, color, alpha, *, eight=False):
    if alpha < 1 or size < .15:
        return
    star = QPainterPath()
    arms = 8 if eight else 4
    for i in range(2 * arms):
        angle = -math.pi / 2 + math.pi * i / arms
        radius = (.21 if i % 2 else .65 if eight and i % 4 else 1) * size
        point = QPointF(x + .78 * radius * math.cos(angle), y + radius * math.sin(angle))
        if i == 0:
            star.moveTo(point)
        else:
            star.lineTo(point)
    star.closeSubpath()
    p.fillPath(star, _prop_color(color, alpha))


def _pat_glints(p, site, mode, progress, strength):
    x, y = site.x() + 3. * progress, site.y() - 6. * progress
    if mode == "takeover":
        p.setBrush(Qt.NoBrush)
        p.setPen(_prop_pen("#C77B87", 116 * strength, .67))
        radius = 2. + 4. * progress
        p.drawArc(QRectF(x - radius, y - radius * .4, 2. * radius, .8 * radius), 25 * 16, 219 * 16)
        _prop_star(p, x, y, 2.3 * strength, "#F0F6FF", 190 * strength)
    else:
        _prop_star(p, x, y, 3.5 * strength, "#F4CC82", 218 * strength)
        _prop_star(p, x + 5., y + 4., 1.75 * strength, "#FFF0C6", 196 * strength)


def _paper_prop(p, anchor, stage, u, phase, thought):
    p.translate(anchor)
    cycle = (phase / 3.5) % 1.
    drift = thought * _prop_beat(cycle, .04, .21, .46, .78)
    crease = _prop_curve((-21, -4, -14, -8, -9, 4, -3, 1))
    _prop_stroke(p, crease, "#BA9F83", 126 * drift, .85,
                 _prop_ease(cycle, 0., .36), _prop_ease(cycle, .41, .78))
    _prop_star(p, -12, -8, 2.8, "#E6B782", 197 * drift)
    _prop_star(p, -19, 1, 1.6, "#F5D3A2", 144 * drift)
    if stage not in ("enter_thinking", "exit_thinking"):
        return
    entering = stage == "enter_thinking"
    motion = _prop_beat(u, .13, .33, .64, .92)
    lift = 1 if entering else -1
    main = _prop_curve((-38, 6 * lift, -23, 16 * lift, -11, -10 * lift, 3, -2 * lift))
    echo = _prop_curve((-31, 12 * lift, -24, 14 * lift, -17, 7 * lift, -13, 6 * lift))
    head = _prop_ease(u, .13, .54)
    tail = _prop_ease(u, .53, .94)
    # Fine darker pencil underneath keeps the warm paper glint on light desktops.
    _prop_stroke(p, main, "#BBA38B", 116 * motion, 1.45, head, tail)
    _prop_stroke(p, main, "#F8E5C8", 230 * motion, .84, head, tail)
    _prop_stroke(p, echo, "#DDC6AA", 138 * motion, .73, head, tail)


def _cup_prop(p, anchor, stage, u, phase, output, thought, pose_name, map_point):
    # The lid catches the lower edge of her face. Both wisps curl towards the
    # open, left-hand side, with the paper lip left legible under the steam.
    p.save()
    p.translate(anchor)
    for j, delay in enumerate((0., .54)):
        age = (phase / 2.85 + delay) % 1.
        fade = _prop_beat(age, 0., .18, .50, 1.)
        dx = -3 - 4 * j - 11 * age
        dy = -3 - 21 * age
        wave = 2.2 * math.sin(math.tau * age)
        steam = _prop_curve((dx, dy, dx + 4 + wave, dy - 4, dx - 6 - wave, dy - 7, dx - 6, dy - 12))
        _prop_stroke(p, steam, "#AC9080", (34 - 5 * j) * fade, 1.6)
        _prop_stroke(p, steam, "#FFF0DD", (163 - 32 * j) * fade, .93)
    p.restore()
    # The existing wool scribble in the thinking cel is the last bubble.
    # The procedural coil exists only while that patch of the idle cel is bare.
    wool = map_point(.274, .181)
    p.translate(wool)
    if stage == "enter_thinking":
        for x, y, radius, onset in ((9., 22., 1.25, .04), (5., 13., 2.0, .20)):
            fade = _prop_beat(u, onset, onset + .13, .56, .82)
            p.setPen(_prop_pen("#A08270", 174 * fade, .8))
            p.setBrush(_prop_color("#FFF0DB", 139 * fade))
            p.drawEllipse(QPointF(x, y), radius, radius)
        if pose_name == "normal":
            coil = _prop_curve((-5, 3, -13, -4, 2, -11, 2, -4))
            coil.cubicTo(2, 3, -7, 4, -6, -2)
            _prop_stroke(p, coil, "#967F72", 170 * _prop_ease(u, .23, .43), .92,
                         _prop_ease(u, .22, .42))
    cycle = (phase / 2.5) % 1.
    pulse = (_prop_beat(cycle, .0, .23, .38, .76) + .14 * output) * thought
    echo = _prop_curve((-12, 2, -15, -2, -13, -8, -10, -10))
    _prop_stroke(p, echo, "#A18B7F", 119 * pulse, .8)
    _prop_stroke(p, _prop_curve((-7, -12, -5, -13, -4, -13, -3, -13)),
                 "#B49C88", 118 * pulse, .78)
    if stage == "exit_thinking":
        flare = _prop_beat(u, .06, .25, .40, .83)
        _prop_star(p, -6., -4., 5.4 * flare, "#B38D61", 137 * flare)
        _prop_star(p, -6., -4., 4.25 * flare, "#FFE0A0", 244 * flare)


def _notebook_prop(p, anchor, stage, u, phase, output, thought, register):
    p.save()
    p.translate(anchor)
    if stage == "enter_thinking":
        for j, onset in enumerate((.05, .21)):
            mark = _prop_curve((8 + j, 9 + j * 4, 11, 7 + j * 4,
                                15, 10 + j * 4, 21 - j, 7 + j * 4))
            head = _prop_ease(u, onset, onset + .17)
            strength = _prop_beat(u, onset, onset + .10, .46, .76)
            _prop_stroke(p, mark, "#705747", 200 * strength, 1.2, head)
            _prop_stroke(p, mark, "#F3CE91", 164 * strength, .55, head)
    # A small drafting angle and two checking ticks emerge beside the binding.
    cycle = (phase / 4.7) % 1.
    verify = _prop_beat(cycle, .51, .59, .64, .76) + _prop_beat(cycle, .74, .80, .84, .97)
    aperture = thought * (.47 + .53 * verify)
    p.setBrush(Qt.NoBrush)
    p.setPen(_prop_pen("#B89C74", (140 + 24 * output) * aperture, .84))
    angle = QPainterPath(QPointF(-15, 4))
    angle.lineTo(-13, -3)
    angle.lineTo(-7, -3)
    p.drawPath(angle)
    _prop_stroke(p, _prop_curve((-21, 6, -19, 7, -18, 8, -16, 9)), "#D7B17B", 152 * thought * verify, .72)
    _prop_star(p, -9, -9, 2.1, "#EDD4A2", 121 * aperture)
    p.restore()
    if stage == "exit_thinking":
        # In the thinking cel the pen's ferrule nearly touches the mouth.
        tip = register((.452, .502), (.509, .430))
        p.translate(tip)
        stamp = _prop_beat(u, .04, .20, .34, .67)
        _prop_star(p, 0, -2, 6.5 * stamp, "#C49D64", 197 * stamp, eight=True)
        _prop_star(p, 0, -2, 4.2 * stamp, "#FFEDBB", 249 * stamp)


def _crimson_prop(p, anchor, stage, u, phase, output, thought, map_point, behind):
    if behind:
        age = (phase / 6.7) % 1.
        thread = thought * _prop_beat(age, .02, .14, .26, .49)
        if thread > .005:
            p.translate(anchor)
            wire = _prop_curve((-62, 22, -43, 28, -25, -5, 8, -11))
            _prop_stroke(p, wire, "#A83B48", 85 * thread, .84,
                         _prop_ease(age, .02, .23), _prop_ease(age, .22, .52))
        return
    p.save()
    p.translate(anchor)
    # Red enamel on one arc, light on the opposite rim, with gaps to reveal the feather.
    # Streaming modulates the reflected light, leaving the weightless body on its long beat.
    reflection = output * (.5 + .5 * math.sin(math.tau * phase / 2.6))
    angle = (phase * 13 + 9 * reflection) % 360
    ellipse = QRectF(-14, -4.9, 28, 9.8)
    p.rotate(-17)
    p.setBrush(Qt.NoBrush)
    for offset, span, color, alpha in ((0, 118, "#C42436", 92), (171, 83, "#DCE9F9", 93)):
        p.setPen(_prop_pen(color, (alpha + 26 * reflection) * thought, .82))
        p.drawArc(ellipse, round((angle + offset) * 16), span * 16)
    if stage in ("enter_thinking", "exit_thinking"):
        entering = stage == "enter_thinking"
        powr = _prop_beat(u, .10, .34, .53, .86)
        span = 1 - _prop_ease(u, .12, .81) if entering else _prop_ease(u, .10, .79)
        width = 8 + 14 * span
        for side in (-1, 1):
            wing = _prop_curve((side * 2, 2, side * 4, -6, side * width, -10, side * width, -5))
            wing.quadTo(side * (width - 4), 1, side * 3, 3)
            _prop_stroke(p, wing, "#CA3545", 157 * powr, .88)
            _prop_stroke(p, wing, "#F5F8FF", 209 * powr, .73, .52, .30)
        if not entering:
            _prop_star(p, 1 + width, -5, 4 * powr, "#FFF1ED", 216 * powr)
    p.restore()
    crystal = map_point(.199, .168)
    beat = (.5 + .5 * math.sin(math.tau * phase / 3.7)) ** 2
    flash = _prop_beat(u, .20, .36, .45, .69) if stage == "enter_thinking" else 0.
    _prop_star(p, crystal.x(), crystal.y(), 1.4 + 1.8 * beat + 1.2 * flash,
               "#FFE6EA", (92 * beat + 32 * reflection) * thought + 151 * flash)
    if stage == "enter_thinking":
        # Align with the tilted major axis of the broken halo in the source.
        p.save()
        p.translate(map_point(.468, .078))
        p.rotate(12)
        spread = _prop_ease(u, .10, .81)
        width = 66 + 9 * spread
        radius = 10 + 6 * spread
        rim = QRectF(-width, -radius, 2 * width, 2 * radius)
        p.setBrush(Qt.NoBrush)
        p.setPen(_prop_pen("#F1F8FF", 129 * _prop_beat(u, .11, .27, .48, .85), .92))
        p.drawArc(rim, 22 * 16, 126 * 16)
        p.drawArc(rim, 195 * 16, 98 * 16)
        p.restore()
    # Isolated frost motes trace a very slow rise beyond the hair, always clear of the face.
    quiet = 1 - thought
    for x, y, delay in ((.694, .281, .0), (.715, .555, .26)):
        age = (phase / 7.9 + delay) % 1.
        glint = _prop_beat(age, .03, .18, .24, .44) * quiet
        if glint > .005:
            site = map_point(x, y)
            _prop_star(p, site.x() + 4 * age, site.y() - 12 * age, 2.2,
                       "#CBDDEC", 95 * glint)


def paint_pet_props(p, mode, stage, u, phase, output, pose, map_point, behind=False):
    """Small cel-registered marks; phase is the monotonic desktop clock in seconds."""
    if behind and mode != "takeover":
        return
    if stage == "thinking":
        thought = 1.
    elif stage == "enter_thinking":
        thought = _prop_ease(u, .39, .93)
    elif stage == "exit_thinking":
        thought = 1 - _prop_ease(u, .05, .75)
    else:
        thought = 0.
    def register(idle, thinking):
        if pose.mix <= 0.:
            return map_point(*idle, "normal")
        if pose.mix >= 1.:
            return map_point(*thinking, "thinking")
        start = map_point(*idle, "normal")
        end = map_point(*thinking, "thinking")
        return start + (end - start) * pose.mix

    anchors = _PROP_ANCHORS[mode]
    anchor = register(anchors["normal"], anchors["thinking"])
    p.save()
    if mode == "casual":
        _paper_prop(p, anchor, stage, u, phase, thought)
    elif mode == "normal":
        _cup_prop(p, anchor, stage, u, phase, output, thought, pose.sprite_state, map_point)
    elif mode == "serious":
        _notebook_prop(p, anchor, stage, u, phase, output, thought, register)
    elif mode == "takeover":
        _crimson_prop(p, anchor, stage, u, phase, output, thought, map_point, behind)
    p.restore()

