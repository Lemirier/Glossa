"""The desktop companion, drawn in a 180-unit square with a transparent centre."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen

from glossa_rime import RimeWreath


FALL_END = 1.24
CYCLE_END = 4.85
QUIVER_TIME = 0.36
ROOT = QPointF(145, 118)
TIP = QPointF(146, 66)


def eased(value: float) -> float:
    t = min(1.0, max(0.0, value))
    return t * t * (3 - 2 * t)


def ink(color, width, alpha=255):
    color = QColor(color)
    color.setAlpha(alpha)
    return QPen(color, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)


def sprig_path():
    path = QPainterPath(ROOT)
    path.cubicTo(141, 128, 124, 140, 111, 144)
    path.cubicTo(85, 155, 62, 146, 49, 135)
    path.cubicTo(30, 122, 26, 103, 29, 86)
    path.cubicTo(30, 65, 43, 47, 61, 38)
    path.cubicTo(76, 28, 98, 28, 114, 36)
    path.cubicTo(129, 41, 141, 51, TIP.x(), TIP.y())
    path.setCachingEnabled(True)
    return path


def flight_point(t):
    """The nut follows the missing clockwise arc, sharing both branch endpoints."""
    if t <= 0:
        return QPointF(TIP)
    if t >= 1:
        return QPointF(ROOT)
    return TIP * (1 - t) + ROOT * t + QPointF(8.5 * math.sin(math.pi * t), 0)


@dataclass(frozen=True)
class Leaf:
    along: float       # attachment, measured along the main branch from its root
    dx: float          # offset of petiole end from the branch
    dy: float
    angle: float       # direction of the central lobe, clockwise from up
    scale: float
    shade: int


# Paired leaves share a node but face different planes. The fruit side stays open.
LEAVES = (
    Leaf(.105, -4, 6, -137, .43, 2),
    Leaf(.177, -7, -5, -47, .65, 1),
    Leaf(.232, -8, 4, -116, .92, 0),
    Leaf(.232, -5, -1, -65, .52, 2),
    Leaf(.258, -3, 8, 167, .51, 3),
    Leaf(.352, 1, -7, 16, .48, 2),
    Leaf(.392, -9, 0, -77, .84, 1),
    Leaf(.465, 4, -5, 47, .61, 3),
    Leaf(.549, -4, -10, -27, 1.00, 0),
    Leaf(.562, -7, 0, -99, .48, 2),
    Leaf(.650, 4, -6, 21, .59, 2),
    Leaf(.712, 2, 8, 134, .69, 1),
    Leaf(.793, 6, -8, 46, .92, 3),
    Leaf(.793, 5, -4, 92, .51, 0),
    Leaf(.838, 2, 3, 122, .48, 0),
    Leaf(.920, 5, -2, 75, .42, 2),
)

PALETTES = (
    ("#812e37", "#bb4445", "#df6e5a", "#f8ae81"),
    ("#943b37", "#cb5347", "#ec8162", "#fac19a"),
    ("#a34b36", "#d77148", "#ee9b64", "#ffcf8e"),
    ("#933a35", "#d05236", "#f17d49", "#ffb770"),
)


def leaf_image(shade, muted):
    # Draw the paper-thin blade at four times its design size. The asymmetric
    # teeth and folds are shared by idle flutter and unfolding growth.
    colors = ("#76675e", "#9f8b7d", "#baa897", "#ddc8b0") if muted else PALETTES[shade]
    edge, shadow, surface, light = map(QColor, colors)
    image = QImage(46 * 4, 40 * 4, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(4, 4)
    p.translate(23, 32)
    blade = QPainterPath(QPointF(0, 0))
    contour = [
        (-5, -3), (-11, -2), (-10.1, -4.3), (-18.4, -6.6),
        (-13, -8.8), (-15, -11), (-8.4, -10.2), (-10.8, -14.8),
        (-14.6, -21.8), (-8.3, -18.2), (-8.4, -20.4), (-3.1, -13.4),
        (-3.7, -21.8), (-2, -20.5), (.5, -29.5), (3.2, -20.1),
        (4.8, -21.7), (4.0, -13.8), (10.1, -19.8), (10, -17.7),
        (16.4, -21.2), (12.5, -14.3), (13.2, -13.5), (8.2, -9.6),
        (14.2, -10.5), (13.3, -8.7), (19.6, -8), (12.7, -4.9),
        (13.8, -3.6), (5.6, -3.1),
    ]
    for x, y in contour:
        blade.lineTo(x, y)
    blade.closeSubpath()
    wash = QLinearGradient(-9, -25, 6, 0)
    wash.setColorAt(0, light)
    wash.setColorAt(.38, surface)
    wash.setColorAt(1, shadow)
    p.setBrush(wash)
    p.setPen(QPen(edge, .78, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.drawPath(blade)
    p.setPen(Qt.NoPen)
    p.setClipPath(blade)
    for x, y, mid_x, mid_y in ((.5,-29.5,4,-14),(-14.6,-21.8,-7,-10),
                               (16.4,-21.2,8,-9.5),(-18.4,-6.6,-9,-4)):
        facet = QPainterPath(QPointF(0, 0))
        facet.lineTo(x, y)
        facet.lineTo(mid_x, mid_y)
        facet.closeSubpath()
        p.fillPath(facet, QColor(edge.red(), edge.green(), edge.blue(), 52))
    for x, y in ((.5,-27.8),(-13.5,-20),(15,-19.8),(-16.5,-6.7),(17.5,-7.6)):
        vein = QPainterPath(QPointF(0, -.4))
        vein.quadTo(x * .40, y * .55, x, y)
        p.setPen(QPen(QColor(light.red(),light.green(),light.blue(),195), .62))
        p.drawPath(vein)
    p.end()
    return image


class MapleCompanion:
    def __init__(self):
        self.branch = sprig_path()
        self.rime = RimeWreath(self.branch)
        self.length = self.branch.length()
        self.nodes = [self.point(leaf.along) for leaf in LEAVES]
        self.blades = {}
        self.samaras = {}
        atlas = QImage(str(Path(__file__).parent / "assets" / "glossa" / "maple_atlas.png"))
        if atlas.width() == 768 and atlas.height() == 192:
            faded = atlas.copy()
            painter = QPainter(faded)
            painter.setCompositionMode(QPainter.CompositionMode_SourceAtop)
            painter.fillRect(faded.rect(), QColor(136, 127, 117, 184))
            painter.end()
            for muted, source in ((False, atlas), (True, faded)):
                for shade, cell in enumerate((0, 1, 2, 1)):
                    self.blades[(shade, muted)] = source.copy(cell * 192, 0, 192, 192)
                self.samaras[muted] = source.copy(576, 0, 192, 192)
            self.blade_rect = QRectF(-23, -164 * 46 / 192, 46, 46)
        else:
            self.blades = {(shade, muted): leaf_image(shade, muted)
                           for shade in range(len(PALETTES)) for muted in (False, True)}
            self.blade_rect = QRectF(-23, -32, 46, 40)
        self.spine = []
        for index in range(101):
            t = index / 100
            point = self.point(t)
            direction = self.point(min(1, t + .002)) - self.point(max(0, t - .002))
            normal = QPointF(-direction.y(), direction.x()) / math.hypot(direction.x(), direction.y())
            width = .35 + 2.15 * (1 - t) ** .8 + .38 * math.sin(t * 26) ** 8 * (1 - t)
            width *= .15 + .85 * eased(t / .055)
            self.spine.append((point, normal * width))
        self.mature_wood = self.wood_shapes(1)
        self.bark = []
        for t in (.065, .107, .190, .273, .323, .445, .502, .639, .714, .792):
            index = round(t * 100)
            c, n = self.spine[index]
            back, bn = self.spine[index + 2]
            scar = QPainterPath(c - n * .85)
            scar.quadTo(back - bn * .65, back + bn * .32)
            self.bark.append((t+.02, scar))

    def point(self, fraction):
        return self.branch.pointAtPercent(self.branch.percentAtLength(fraction * self.length))

    def wood_shapes(self, fraction):
        # Two tapered ribbons give the wood a lit ridge. Interpolate the last
        # sample so the new tip advances continuously, even at close range.
        index = min(100, int(fraction * 100))
        points = self.spine[:index + 1]
        if index < 100:
            f = fraction * 100 - index
            a, an = points[-1]
            b, bn = self.spine[index + 1]
            points.append((a * (1-f) + b * f, an * (1-f) + bn * f))
        ribbons = []
        for left, right in ((-1, 1), (-.65, .14)):
            path = QPainterPath(points[0][0] + points[0][1] * left)
            for c, n in points[1:]:
                path.lineTo(c + n * left)
            for c, n in reversed(points):
                path.lineTo(c + n * right)
            path.closeSubpath()
            ribbons.append(path)
        return ribbons

    def wood(self, p, growth, phase, thinking, muted, quiver, frost=None):
        if growth <= 0:
            return
        dark, ridge = ("#78695d", "#b7a695") if muted else ("#674536", "#c18c65")
        wood, gleam = self.mature_wood if growth >= 1 else self.wood_shapes(growth)
        p.fillPath(wood, QColor(dark))
        p.fillPath(gleam, QColor(ridge))
        p.setPen(ink("#866650" if not muted else "#918071", .60))
        p.setBrush(Qt.NoBrush)
        for at, scar in self.bark:
            if at < growth:
                p.drawPath(scar)
        wave = (phase / 2.9) % 1.28 - .12
        start, end = max(0, wave - .105), min(growth, wave)
        if thinking and end > start:
            p.setPen(ink("#f1bd76", 1.45))
            p.setBrush(Qt.NoBrush)
            p.drawPath(self.branch.trimmed(start, end))
        for i, (spec, node) in enumerate(zip(LEAVES, self.nodes)):
            opening = eased((growth - spec.along) / .077)
            if opening <= 0:
                continue
            stalk = QPainterPath(node)
            joint = node + QPointF(spec.dx, spec.dy) * opening
            stalk.quadTo(node.x() + spec.dx * .60 * opening, node.y(), joint.x(), joint.y())
            p.setPen(ink(dark, 1.45 * spec.scale))
            p.setBrush(Qt.NoBrush)
            p.drawPath(stalk)
            light = max(0, 1 - abs(spec.along - wave) / .14) if thinking else 0
            breeze = math.sin(phase * 1.48 + i * .72) * 3.3 + math.sin(phase * 2.32 + i) * 1.25
            p.save()
            p.translate(joint)
            p.rotate(spec.angle + breeze + light * 8 + quiver * (5 + i % 3) - 20 * (1-opening))
            size = spec.scale * opening
            p.scale(size * (.50 + .50 * opening), size)
            # Frost briefly picks out the veins of each actual maple leaf.
            # As the front overtakes it, its silhouette gives way to feather ice.
            freeze = 0 if frost is None else eased((frost * 1.2 - spec.along) / .17)
            p.setOpacity(p.opacity() * (1 - freeze))
            p.drawImage(self.blade_rect, self.blades[(spec.shade, muted)])
            if 0 < freeze < 1:
                p.setPen(ink("#e8f5ff", 1.25))
                for x, y in ((0, -29), (-15, -20), (14, -19)):
                    p.drawLine(QPointF(), QPointF(x, y) * min(1, freeze * 2))
            if light > 0:
                p.setPen(QPen(QColor(255, 225, 155, round(215 * light)), 1.05))
                p.drawLine(QPointF(0, -1), QPointF(.45, -25))
            p.restore()
        if growth < .99:
            tip = self.point(growth)
            angle = self.branch.angleAtPercent(self.branch.percentAtLength(growth * self.length))
            p.save()
            p.translate(tip)
            p.rotate(-angle)
            bud = QPainterPath(QPointF(-3, .5))
            bud.quadTo(0, -4.5, 6, -2.5)
            bud.quadTo(3, 1, -3, .5)
            p.fillPath(bud, QColor("#d58959"))
            p.restore()

    def fruit(self, p, position, angle, face, size, muted, gleam):
        if size <= 0:
            return
        p.save()
        p.translate(position)
        p.rotate(angle)
        p.scale(size, size)
        if self.samaras:
            p.scale(face, 1)
            p.drawImage(QRectF(-11, -1, 38.4, 38.4), self.samaras[muted])
            p.restore()
            if gleam > 0:
                p.save()
                p.translate(position)
                p.rotate(angle)
                p.scale(size, size)
                p.setBrush(QColor(255, 233, 172, round(185 * gleam)))
                p.setPen(Qt.NoPen)
                p.drawEllipse(QPointF(0, 6.4), 1.4, 1.8)
                p.restore()
            return
        # The heavy nut pivots under a short stalk. The wing turns edge-on.
        p.setPen(ink("#82603c" if not muted else "#827468", 1.05))
        p.drawLine(QPointF(0, 0), QPointF(.4, 3))
        p.translate(.4, 4.1)
        p.scale(face, 1)
        wing = QPainterPath(QPointF(0, 0))
        wing.cubicTo(1, 5, 9, 11, 7.1, 20.5)
        wing.cubicTo(6.1, 25, 2.3, 25.2, .2, 21.2)
        wing.cubicTo(-2.8, 15.6, -1.6, 5, -1.8, 1)
        wing.closeSubpath()
        wash = QLinearGradient(-2, 3, 7, 21)
        wash.setColorAt(0, QColor("#a8773b" if not muted else "#a48a6d"))
        wash.setColorAt(.45, QColor("#e8b85d" if not muted else "#bba98c"))
        wash.setColorAt(1, QColor("#fff0ae" if not muted else "#dfd2af"))
        p.setPen(ink("#886033" if not muted else "#84735e", .85))
        p.setBrush(wash)
        p.drawPath(wing)
        p.setBrush(Qt.NoBrush)
        p.setPen(ink("#b38b49" if not muted else "#9a886a", .52))
        for x, y in ((1.0,19), (3.7,22.2), (6.2,19.5)):
            vein = QPainterPath(QPointF(-.8, 2))
            vein.quadTo(x - 2.0, 9.5, x, y)
            p.drawPath(vein)
        p.restore()
        p.save()
        p.translate(position)
        p.rotate(angle)
        p.scale(size, size)
        p.setPen(ink("#8b6135" if not muted else "#827465", .85))
        p.setBrush(QColor("#d5a34e" if not muted else "#ae9c83"))
        p.drawEllipse(QRectF(-3.1, 1, 6.5, 7))
        p.setPen(ink("#ffedaa" if not muted else "#ded3b8", 1 + .8 * gleam))
        p.drawLine(QPointF(-1.6, 3.6), QPointF(-.45, 2.6))
        p.restore()

    def paint(self, p, rect, state):
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.translate(rect.topLeft())
        p.scale(rect.width() / 180, rect.height() / 180)
        phase = 0 if state.reduced_motion else state.phase
        age = state.maple_age
        cycling = 0 <= age < CYCLE_END and not state.reduced_motion
        thinking = state.companion_signal == "generating" or state.visual_state == "thinking"
        muted = state.companion_signal == "unavailable" and not cycling
        q = state.maple_quiver / QUIVER_TIME
        quiver = math.sin(q * 2 * math.pi) * (1-q) if 0 <= q < 1 and not state.reduced_motion else 0
        p.translate(ROOT)
        p.rotate(quiver * 2)
        p.translate(-ROOT)
        swing = 12 + 3.5 * math.sin(phase * 1.48 + .4)
        glint = .5 + .5 * math.sin(phase * 2.1) if state.companion_signal == "unread" else 0
        entering = state.mode == "takeover"
        leaving = state.previous_mode == "takeover" and state.transition_progress < 1
        if entering or (leaving and not state.reduced_motion):
            frost = 1.0 if entering else 0.0
            if state.previous_mode != state.mode and not state.reduced_motion:
                frost = state.transition_progress if entering else 1 - state.transition_progress
                if entering:
                    # The frost front reaches the left-hand branches as the
                    # gate's elliptical wave passes through this side of the wreath.
                    raw = state.transition_raw_progress
                    frost = eased(((state.transition_progress if raw is None else raw) - .10) / .72)
            if frost < 1:
                p.setOpacity(1 - eased((frost - .70) / .30))
                self.wood(p, 1, phase, False, muted, quiver, frost=frost)
                p.setOpacity(1 - eased(frost / .55))
                self.fruit(p, TIP, swing, 1, 1, muted, 0)
            p.setOpacity(.62 if muted else 1)
            self.rime.paint(p, frost)
            if frost >= 1:
                # A narrow reflection runs through the stem during generation.
                # Reduced motion and unread replies instead light the tip once.
                if thinking and not state.reduced_motion:
                    head = (phase / 2.8) % 1.18
                    start, end = max(0, head - .14), min(1, head)
                    if start < end:
                        p.setPen(ink(QColor(200, 43, 58, 96), 3.4))
                        p.setBrush(Qt.NoBrush)
                        p.drawPath(self.branch.trimmed(start, end))
                        p.setPen(ink("#ffffff", 2.2))
                        p.drawPath(self.branch.trimmed(start, end))
                if thinking or state.companion_signal == "unread" or state.companion_hover:
                    p.setPen(ink("#7d8fa8", .85))
                    p.setBrush(QColor("#f5f9ff"))
                    p.drawEllipse(TIP, 2.6, 2.6)
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor("#c82b3a"))
                    p.drawEllipse(TIP, 1.15, 1.15)
            p.restore()
            return
        if not cycling:
            self.wood(p, 1, phase, thinking and not state.reduced_motion, muted, quiver)
            if thinking or (state.reduced_motion and 0 <= age < CYCLE_END):
                glint = 1
            self.fruit(p, TIP, swing, 1, 1, muted, glint)
            if state.reduced_motion and (glint > 0 or 0 <= q < 1):
                p.setPen(ink("#e3b55f", 1.8))
                p.setBrush(Qt.NoBrush)
                p.drawPath(self.branch.trimmed(.84, 1))
        else:
            t = min(1, age / FALL_END)
            fall = t * t * (1.45 - .45 * t)
            old = 1 - eased((age - FALL_END - .09) / .62)
            growth = eased((age - FALL_END - .37) / 2.62)
            if old > 0:
                p.setOpacity(old)
                self.wood(p, 1, phase, False, False, quiver)
            p.setOpacity(1)
            if t > 0:
                # A fine, transient trace makes the closure visible at landing.
                trace = QPainterPath(TIP)
                for i in range(1, 25):
                    trace.lineTo(flight_point(fall * i / 24))
                alpha = round(165 * min(1, t * 4) * (1 - eased((age - FALL_END) / .48)))
                p.setPen(QPen(QColor(217, 162, 72, alpha), 1.35, Qt.SolidLine, Qt.RoundCap))
                p.setBrush(Qt.NoBrush)
                p.drawPath(trace)
            grounded = 1 - eased((age - FALL_END - .25) / .63)
            if grounded > 0:
                p.setOpacity(grounded)
                face = math.cos(math.tau * 1.8 * t)
                self.fruit(p, flight_point(fall), swing + 137 * eased(t) + 13 * math.sin(3*math.pi*t),
                           face, 1 - .20 * eased(t), False, .75)
            p.setOpacity(1)
            self.wood(p, growth, phase, False, False, quiver)
            self.fruit(p, TIP, swing, 1, eased((age - 4.21) / .64), False, .55)
        p.restore()

