"""The Gate of Causality and the Astra crown, in logical window coordinates."""

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush, QColor, QImage, QLinearGradient, QPainter, QPainterPath,
    QPen, QPolygonF, QRadialGradient,
)


def unit(value, start, end):
    return max(0., min(1., (value - start) / (end - start)))


def smooth(u):
    return u * u * (3 - 2 * u)


def out_expo(u):
    return 1 - 2 ** (-10 * u) if u < 1 else 1.


def tint(color, alpha=255):
    value = QColor(color)
    value.setAlpha(round(max(0, min(255, alpha))))
    return value


def pen(color, width, alpha=255):
    return QPen(tint(color, alpha), width, Qt.SolidLine, Qt.RoundCap, Qt.MiterJoin)


class GateGeometry:
    """A common registration for the aperture, the cut, the reveal and the crown."""

    def __init__(self, visible, button, sprite, source_bounds):
        self.visible = visible
        self.button = button
        self.center = visible.center()
        w, h = visible.width(), visible.height()
        self.foot = visible.bottom()
        # Register to the red ink of the original tilted crown. Staff, face and
        # chest decorations lie outside this strip. Untextured fallback assets
        # still have a sensible registration from their alpha bounds.
        self.halo = visible.topLeft() + QPointF(.57 * w, .06 * h)
        self.halo_radius = w * .29
        self.halo_angle = 13.
        if not sprite.isNull() and not source_bounds.isEmpty():
            self._measure_crown(sprite, source_bounds)
        self.shoulder = QPointF(self.halo.x(), visible.top() + h * .53)
        self.anchor = QPointF(self.halo.x(), visible.top() + h * .35)
        top = max(24., visible.top() - 130.)
        bottom = min(655., self.foot + 17.)
        tilt = math.tan(math.radians(4))
        self.slit_top = QPointF(self.anchor.x() + (top - self.anchor.y()) * tilt, top)
        self.slit_bottom = QPointF(self.anchor.x() + (bottom - self.anchor.y()) * tilt, bottom)

    def _measure_crown(self, sprite, bounds):
        region = QRectF(bounds.x() + bounds.width() * .18, bounds.y(),
                        bounds.width() * .80, bounds.height() * .145).toAlignedRect()
        sample = sprite.copy(region).scaledToWidth(100, Qt.SmoothTransformation)
        points = []
        for y in range(sample.height()):
            for x in range(sample.width()):
                color = sample.pixelColor(x, y)
                if color.alpha() > 105 and color.red() - max(color.green(), color.blue()) > 26:
                    points.append((x + .5, y + .5))
        if len(points) < 10:
            return
        sx = region.width() / sample.width() * self.visible.width() / bounds.width()
        sy = region.height() / sample.height() * self.visible.height() / bounds.height()
        mean_x = sum(x for x, y in points) / len(points)
        mean_y = sum(y for x, y in points) / len(points)
        variance = sum((x - mean_x) ** 2 for x, y in points)
        extent = max(x for x, y in points) - min(x for x, y in points)
        if extent * sx < self.visible.width() * .25 or not variance:
            return
        middle = (min(x for x, y in points) + max(x for x, y in points)) * .5
        slope = sum((x - mean_x) * (y - mean_y) for x, y in points) / variance
        self.halo = self.visible.topLeft() + QPointF(
            (region.x() - bounds.x()) * self.visible.width() / bounds.width() + middle * sx,
            (region.y() - bounds.y()) * self.visible.height() / bounds.height()
            + (mean_y + slope * (middle - mean_x)) * sy,
        )
        self.halo_radius = extent * sx * .50
        self.halo_angle = math.degrees(math.atan2(slope * sy, sx))

    def gate_path(self, opening, vertical_reach=1.):
        center = self.anchor
        half = self.visible.width() * .39 * opening
        side = QPointF(half, -half * math.tan(math.radians(4)))
        path = QPainterPath(center + (self.slit_top - center) * vertical_reach)
        path.lineTo(center + side)
        path.lineTo(center + (self.slit_bottom - center) * vertical_reach)
        path.lineTo(center - side)
        path.closeSubpath()
        return path


class SovereignEffects:
    """Transient QPainter layers. Idle frames never allocate or composite a layer."""

    def __init__(self, visible, button, sprite, source_bounds):
        self.geometry = GateGeometry(visible, button, sprite, source_bounds)
        self._layer = QImage()
        self._silhouettes = {}
        self._edge_ramps = []
        # One fully clear outer pixel, then a smooth rise to full opacity at 18.
        for rect, a, b in (
            (QRectF(0, 0, 18, 660), QPointF(0, 0), QPointF(18, 0)),
            (QRectF(502, 0, 18, 660), QPointF(520, 0), QPointF(502, 0)),
            (QRectF(0, 0, 520, 18), QPointF(0, 0), QPointF(0, 18)),
            (QRectF(0, 642, 520, 18), QPointF(0, 660), QPointF(0, 642)),
        ):
            ramp = QLinearGradient(a, b)
            for at in (0., 1/18, .25, .5, .75, 1.):
                ramp.setColorAt(at, tint("#FFFFFF", 255 * smooth(unit(at, 1/18, 1))))
            self._edge_ramps.append((rect, QBrush(ramp)))

    def _surface(self, painter):
        ratio = painter.device().devicePixelRatioF()
        image = self._layer
        if image.isNull() or image.devicePixelRatio() != ratio:
            image = QImage(math.ceil(520 * ratio), math.ceil(660 * ratio),
                           QImage.Format_ARGB32_Premultiplied)
            image.setDevicePixelRatio(ratio)
            self._layer = image
        image.fill(Qt.transparent)
        return image

    def _paint_layer(self, painter, t, resonance, xhigh, foreground, pet_rise):
        gate = 0 < t < 1
        pulse = 0 < resonance < 1
        if not (gate or pulse):
            return
        image = self._surface(painter)
        with QPainter(image) as layer:
            layer.setRenderHint(QPainter.Antialiasing)
            if foreground:
                if gate:
                    if pet_rise:
                        paint_gate_front(layer, self.geometry, t, pet_rise)
                    else:
                        paint_gate_front(layer, self.geometry, t)
                if pulse:
                    paint_resonance_front(layer, self.geometry, resonance, xhigh, pet_rise)
            else:
                if gate:
                    paint_gate_back(layer, self.geometry, t)
                if pulse:
                    layer.save()
                    layer.translate(0., pet_rise)
                    paint_resonance_back(layer, self.geometry, resonance)
                    layer.restore()
            self._feather_edges(layer)
        painter.drawImage(QPointF(), image)

    def _feather_edges(self, layer):
        layer.setCompositionMode(QPainter.CompositionMode_DestinationIn)
        for rect, ramp in self._edge_ramps:
            layer.fillRect(rect, ramp)

    def paint_departure(self, painter, t, *, foreground):
        active = 0. < t < .46 if foreground else .34 < t < 1.
        if not active:
            return
        image = self._surface(painter)
        with QPainter(image) as layer:
            layer.setRenderHint(QPainter.Antialiasing)
            if foreground:
                _fold_frost(layer, self.geometry, unit(t, 0., .46))
            else:
                _maple_ripple(layer, self.geometry, unit(t, .34, 1.))
            self._feather_edges(layer)
        painter.drawImage(QPointF(), image)

    def paint_backdrop(self, painter, t, resonance=1., xhigh=False, pet_rise=0.):
        self._paint_layer(painter, t, resonance, xhigh, foreground=False, pet_rise=pet_rise)

    def paint_foreground(self, painter, t, resonance=1., xhigh=False, pet_rise=0.):
        self._paint_layer(painter, t, resonance, xhigh, foreground=True, pet_rise=pet_rise)

    def silhouette(self, sprite):
        key = sprite.cacheKey()
        if key not in self._silhouettes:
            image = sprite.convertToFormat(QImage.Format_ARGB32_Premultiplied)
            with QPainter(image) as p:
                p.setCompositionMode(QPainter.CompositionMode_SourceIn)
                ice = QLinearGradient(0, 0, image.width() * .35, image.height())
                ice.setColorAt(0, QColor("#F6FAFF"))
                ice.setColorAt(.53, QColor("#E3EFFA"))
                ice.setColorAt(1, QColor("#FFE6EA"))
                p.fillRect(image.rect(), ice)
            self._silhouettes[key] = image
        return self._silhouettes[key]

    @staticmethod
    def _ice_wash(layer, target, amount):
        """Tint visible pigment while preserving even the finest translucent edges."""
        if amount <= 0:
            return
        ice = QLinearGradient(target.topLeft(),
                              QPointF(target.left() + target.width() * .35, target.bottom()))
        ice.setColorAt(0., QColor("#F6FAFF"))
        ice.setColorAt(.53, QColor("#E3EFFA"))
        ice.setColorAt(1., QColor("#FFE6EA"))
        layer.save()
        layer.setCompositionMode(QPainter.CompositionMode_SourceAtop)
        layer.setOpacity(min(1., amount))
        layer.fillRect(QRectF(0, 0, 520, 660), ice)
        layer.restore()

    def paint_frosted(self, painter, target, draw_subject, amount):
        """Draw the current moving subject once, with a transient frost wash."""
        if amount <= 0:
            draw_subject(painter, target)
            return
        image = self._surface(painter)
        with QPainter(image) as layer:
            layer.setRenderHints(painter.renderHints())
            layer.save()
            draw_subject(layer, target)
            layer.restore()
            self._ice_wash(layer, target, amount)
        painter.drawImage(QPointF(), image)

    def paint_reveal(self, painter, sprite, target, t, draw_subject=None):
        """Sweep a feathered diamond horizontally through a static or moving cel."""
        u = unit(t, .40, .68)
        if u == 0:
            return
        if draw_subject is None:
            def draw_subject(layer, bounds):
                layer.drawImage(bounds, sprite)
        if u == 1:
            draw_subject(painter, target)
            return
        # The first half opens an aperture about the width of the face. The
        # last half releases staff, hem and feet without a final alpha jump.
        opening = .98 * smooth(u) + 2.17 * u ** 4
        if self.geometry.visible.width() * opening < .05:
            return
        reach = 1.04 + .92 * smooth(u)
        path = self.geometry.gate_path(opening, reach)
        feather = min(9., self.geometry.visible.width() * opening * .11)
        image = self._surface(painter)
        with QPainter(image) as layer:
            layer.setRenderHint(QPainter.Antialiasing)
            layer.setRenderHint(QPainter.SmoothPixmapTransform)
            layer.save()
            draw_subject(layer, target)
            layer.restore()
            if t < .56:
                light = smooth(unit(t, .40, .46)) * (1 - smooth(unit(t, .46, .56)))
                self._ice_wash(layer, target, .55 * light)
            # Mask the complete moving cel after drawing. Its own scanline or
            # prop clips can then never replace the aperture of the gate.
            outside = QPainterPath()
            outside.addRect(QRectF(0, 0, 520, 660))
            layer.setCompositionMode(QPainter.CompositionMode_Clear)
            layer.fillPath(outside.subtracted(path), Qt.white)
            # A diamond is the intersection of four half-planes. Soften each
            # plane in its inward normal direction, only along its narrow edge.
            layer.setCompositionMode(QPainter.CompositionMode_DestinationIn)
            layer.setPen(Qt.NoPen)
            for index in range(4):
                a, b = path.elementAt(index), path.elementAt(index + 1)
                start, end = QPointF(a.x, a.y), QPointF(b.x, b.y)
                side = end - start
                tangent = side / math.hypot(side.x(), side.y())
                inward = QPointF(-tangent.y(), tangent.x()) * feather
                fade = QLinearGradient(start, start + inward)
                fade.setColorAt(0., Qt.transparent)
                fade.setColorAt(1., Qt.white)
                start -= tangent * feather
                end += tangent * feather
                layer.setBrush(fade)
                layer.drawPolygon(QPolygonF((start, end, end + inward, start + inward)))
        painter.drawImage(QPointF(), image)


# Engraved at a nominal radius of 100. All five vector plates are shared by
# every frame; the painter supplies the expansion and counterrotation.
def _orbit_plates():
    ticks, needles, fragments, butterfly, facets = (QPainterPath() for _ in range(5))
    for index in range(60):
        angle = math.tau * index / 60
        radial = QPointF(math.sin(angle), -math.cos(angle))
        tangent = QPointF(-radial.y(), radial.x())
        length = 4.8 if index % 5 == 0 else 2.2
        ticks.moveTo(radial * (99 - length))
        ticks.lineTo(radial * 99)
        if index % 15 == 0:
            needles.moveTo(radial * 106)
            needles.lineTo(radial * 99 + tangent * 1.65)
            needles.lineTo(radial * 93)
            needles.lineTo(radial * 99 - tangent * 1.65)
            needles.closeSubpath()
    arc = QRectF(-86, -86, 172, 172)
    for start in (26, 206):
        fragments.arcMoveTo(arc, start)
        fragments.arcTo(arc, start, 91)
        end = math.radians(start + 91)
        radial = QPointF(math.cos(end), -math.sin(end))
        tangent = QPointF(radial.y(), -radial.x())
        corner = radial * 86 + tangent * 5 - radial * 3
        fragments.lineTo(corner)
        fragments.lineTo(corner + tangent * 8)
        facets.moveTo(corner + tangent * 1.5)
        facets.lineTo(corner + tangent * 6)
    # Each wing folds back to the centre like an engraving in polished glass.
    for side in (-1, 1):
        for height, reach in ((-29, 64), (24, 43)):
            butterfly.moveTo(side * 2, 0)
            butterfly.cubicTo(side * 15, height * .12, side * 43, height * .99,
                              side * reach, height)
            butterfly.lineTo(side * (reach * .68), height * .22)
            butterfly.lineTo(side * 2, 0)
    butterfly.moveTo(0, -6)
    butterfly.lineTo(4, 0)
    butterfly.lineTo(0, 7)
    butterfly.lineTo(-4, 0)
    butterfly.closeSubpath()
    return ticks, needles, fragments, butterfly, facets


_ORBIT_TICKS, _ORBIT_NEEDLES, _ORBIT_ARCS, _BUTTERFLY_EYE, _ARC_FACETS = _orbit_plates()
_GATE_FILAMENTS = ((-.20, .16, .63), (.07, .22, .83), (.26, .32, .69))


def _orbit_center(g):
    return g.halo * .46 + g.shoulder * .54


def _shade_plate():
    # The vignette has no moving spatial detail. Bake its alpha falloff once
    # so a high-DPI display only composites it at the current exposure.
    plate = QImage(256, 256, QImage.Format_ARGB32_Premultiplied)
    dark = QRadialGradient(QPointF(128, 128), 128)
    for at, alpha in ((0, 135), (.38, 112), (.74, 38), (1, 0)):
        dark.setColorAt(at, tint("#10141F", alpha))
    with QPainter(plate) as p:
        p.setCompositionMode(QPainter.CompositionMode_Source)
        p.fillRect(plate.rect(), dark)
    return plate


_SHADE = _shade_plate()


def _draw_orbits(p, g, t):
    age = unit(t, .28, .88)
    light = smooth(unit(t, .28, .39)) * (1 - smooth(unit(t, .68, .88)))
    radius = g.visible.width() * (.27 + .36 * out_expo(unit(t, .28, .49)))
    p.save()
    p.translate(_orbit_center(g))
    p.scale(radius / 100, radius / 100)
    p.setBrush(Qt.NoBrush)
    p.setPen(pen("#CFE2F7", .65, 158 * light))
    p.drawEllipse(QPointF(), 100, 100)
    p.save()
    p.rotate(-11 + 24 * age)
    p.setPen(pen("#CFE2F7", .79, 180 * light))
    p.drawPath(_ORBIT_TICKS)
    p.fillPath(_ORBIT_NEEDLES, tint("#E6384B", 204 * light))
    p.restore()
    p.setPen(pen("#9AB0CA", .51, 81 * light))
    p.drawEllipse(QPointF(), 92, 92)
    p.save()
    p.rotate(13 - 35 * age)
    p.setPen(pen("#E6384B", .92, 153 * light))
    p.drawPath(_ORBIT_ARCS)
    p.setPen(pen("#FFE6EA", .66, 179 * light))
    p.drawPath(_ARC_FACETS)
    p.restore()
    p.setPen(pen("#CFE2F7", .65, 99 * light))
    p.drawPath(_BUTTERFLY_EYE)
    p.restore()


def _draw_gate_cavity(p, g, t):
    opening = out_expo(unit(t, .26, .46)) * (1 - smooth(unit(t, .62, .84)))
    light = smooth(unit(t, .26, .30)) * (1 - smooth(unit(t, .79, .86)))
    outer = g.gate_path(opening)
    top, bottom = g.slit_top, g.slit_bottom
    height = bottom.y() - top.y()
    p.save()
    p.setOpacity(p.opacity() * light)
    # Increase only the thin engraved edges in Act II. Leave the dark cavity
    # and the surrounding veil at their original exposure.
    cut = 1. - smooth(unit(t, .38, .44))
    edge_gain = 1. + .33 * cut
    if opening > .008:
        cavity = QLinearGradient(top, bottom)
        cavity.setColorAt(0, tint("#0B0E18", 244))
        cavity.setColorAt(.55, tint("#121622", 239))
        cavity.setColorAt(1, tint("#191F32", 248))
        p.fillPath(outer, cavity)
        p.save()
        p.setClipPath(outer, Qt.IntersectClip)
        for offset, start, end in _GATE_FILAMENTS:
            a = top + (bottom - top) * start + QPointF(offset * g.visible.width() * opening, 0)
            b = a + QPointF(-2, (end - start) * height)
            glint = QLinearGradient(a, b)
            glint.setColorAt(0, tint("#8FA2BC", 0))
            glint.setColorAt(.42, tint("#CFE2F7", 67))
            glint.setColorAt(1, tint("#8FA2BC", 0))
            thread = QPen()
            thread.setWidthF(.62)
            thread.setBrush(glint)
            p.setPen(thread)
            p.drawLine(a, b)
        p.restore()
        p.setBrush(Qt.NoBrush)
        p.setPen(pen("#CFE2F7", 3.1, 40 * edge_gain))
        p.drawPath(outer)
        p.setPen(pen("#F4F9FF", 1.08 * edge_gain, 231 + 22 * cut))
        p.drawPath(outer)
        p.setPen(pen("#D62C3F", .88 * edge_gain, 188 + 16 * cut))
        p.drawPath(g.gate_path(opening * .959))
    else:
        p.setPen(pen("#FFE6EA", .84 * edge_gain, 212))
        p.drawLine(top, bottom)
    axis = (bottom - top) / max(1., math.hypot(bottom.x() - top.x(), height))
    p.setPen(pen("#F6FAFF", .73 * edge_gain, 171))
    p.drawLine(top - axis * 11, top + axis * 5)
    p.drawLine(bottom - axis * 5, bottom + axis * 9)
    p.restore()


def _frost_ripple(p, g, t):
    u = unit(t, .28, .54)
    spread = 1 - (1 - u) ** 2
    light = smooth(unit(u, 0, .18)) * (1 - smooth(unit(u, .54, 1)))
    center = g.shoulder + QPointF(18 * spread, (g.button.center().y() - g.shoulder.y()) * spread)
    radius = 12 + (g.button.center().x() - center.x() + 23) * spread
    p.save()
    p.translate(center)
    p.rotate(-4)
    glint = QLinearGradient(-radius, 0, radius, 0)
    glint.setColorAt(0, tint("#9AB0CA", 0))
    glint.setColorAt(.38, tint("#CFE2F7", 51 * light))
    glint.setColorAt(.82, tint("#F6FAFF", 127 * light))
    glint.setColorAt(1, tint("#CFE2F7", 80 * light))
    stroke = QPen()
    stroke.setWidthF(.85)
    stroke.setBrush(glint)
    p.setBrush(Qt.NoBrush)
    p.setPen(stroke)
    p.drawEllipse(QPointF(), radius, radius * .205)
    p.restore()


def paint_gate_back(p, g, t):
    if not 0 < t < 1:
        return
    shade = smooth(unit(t, 0, .24)) * (1 - smooth(unit(t, .68, 1)))
    radius = max(g.visible.width() * .98, g.visible.height() * .55)
    p.save()
    rect = QRectF(0, 0, radius * 2, radius * 2.38)
    rect.moveCenter(g.center * .55 + _orbit_center(g) * .45)
    p.setOpacity(p.opacity() * shade)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    p.drawImage(rect, _SHADE)
    p.restore()
    if .28 < t < .88:
        _draw_orbits(p, g, t)
    if .26 < t < .86:
        _draw_gate_cavity(p, g, t)
    if .28 < t < .54:
        _frost_ripple(p, g, t)


def paint_resonance_back(p, g, r):
    if not 0 < r < 1:
        return
    light = smooth(unit(r, 0, .14)) * (1 - smooth(unit(r, .28, .94)))
    if light <= 0:
        return
    radius = g.visible.width() * (.44 + .14 * out_expo(r))
    p.save()
    p.translate(_orbit_center(g))
    p.scale(radius / 100, radius / 100)
    p.rotate(-11 + 12 * r)
    p.setBrush(Qt.NoBrush)
    p.setPen(pen("#C42436", .86, 146 * light))
    p.drawEllipse(QPointF(), 100, 100)
    p.setPen(pen("#FFE6EA", .65, 138 * light))
    p.drawPath(_ORBIT_TICKS)
    p.restore()


# The eight loom stations are fixed in window space relative to the visible sprite.
# Each tuple sets the rail end, its two transverse bows and the weight of the filament.
_LOOM = (
    (-.94, -.68,  44, -19, 1.18), (-.80, -.35, -42,  13,  .88),
    (-1.02,  .10,  58, -15, 1.04), (-.70,  .49, -49,  17,  .88),
    ( .79, -.73, -46,  18,  .92), (1.10, -.32,  63, -22, 1.24),
    ( .98,  .17, -47,  14,  .94), ( .71,  .49,  44, -16, 1.10),
)

# Kind, side, birth/death, height relative to shoulder, throw, lift,
# settling distance, length in logical pixels, opening angle, free rotation.
_CRYSTAL_FALL = (
    ("quill", -1, .340, .912, -.20, .64, .34, .21, 21, -42, -37),
    ("glass",  1, .347, .866, -.24, .53, .24, .14, 13,  24,  67),
    ("spark", -1, .366, .782,  .02, .58, .20, .18,  4, -10,  32),
    ("quill",  1, .378, .944, -.27, .62, .35, .22, 24,  49,  34),
    ("glass", -1, .392, .850, -.04, .51, .27, .25, 14, -27, -71),
    ("spark",  1, .414, .827, -.34, .36, .22, .12,  4,   7, -30),
    ("quill", -1, .429, .928,  .07, .53, .23, .25, 16, -54, -33),
    ("glass",  1, .443, .908, -.01, .62, .21, .20, 16,  31,  54),
    ("spark", -1, .452, .854, -.27, .37, .31, .15,  5, -13,  24),
    ("quill",  1, .461, .960,  .16, .46, .25, .29, 18,  55,  31),
    ("glass", -1, .475, .896, -.30, .42, .30, .19, 11, -33, -61),
    ("spark",  1, .491, .877,  .11, .70, .18, .16,  4,   5, -28),
    ("quill", -1, .505, .948, -.31, .45, .24, .18, 13, -24, -46),
    ("glass",  1, .522, .938, -.15, .34, .29, .24, 10,  55,  59),
    ("spark", -1, .538, .931,  .21, .60, .19, .23,  4, -16,  32),
    ("spark",  1, .552, .951, -.08, .44, .32, .18,  5,  11, -29),
)


def _front_star(p, pos, xray, yray, opacity, rotation=0.0):
    """A cut of light with planar tips and a four-sided, enamelled centre."""
    if opacity <= 0 or min(xray, yray) < .1:
        return
    p.save()
    p.translate(pos)
    p.rotate(rotation)
    waist = max(.40, min(2.15, min(xray, yray) * .135))
    poly = QPolygonF([QPointF(-xray, 0), QPointF(-waist, -waist),
                      QPointF(0, -yray), QPointF(waist, -waist),
                      QPointF(xray, 0), QPointF(waist, waist),
                      QPointF(0, yray), QPointF(-waist, waist)])
    p.setPen(pen("#C42436", .63, 190 * opacity))
    p.setBrush(tint("#FFE6EA", 248 * opacity))
    p.drawPolygon(poly)
    p.setPen(Qt.NoPen)
    p.setBrush(tint("#F6FAFF", 255 * opacity))
    radius = waist * 1.25
    p.drawPolygon(QPolygonF([QPointF(0, -radius * 1.8), QPointF(radius, 0),
                             QPointF(0, radius * 1.8), QPointF(-radius, 0)]))
    p.restore()


def _front_filament(p, path, start, end, width, opacity):
    if opacity <= .001:
        return
    edge = QLinearGradient(start, end)
    edge.setColorAt(0, tint("#C42436", 0))
    edge.setColorAt(.12, tint("#C42436", 27 * opacity))
    edge.setColorAt(.38, tint("#C42436", 142 * opacity))
    edge.setColorAt(.78, tint("#E6384B", 214 * opacity))
    edge.setColorAt(1, tint("#FFE6EA", 245 * opacity))
    p.setBrush(Qt.NoBrush)
    sheen = QLinearGradient(start, end)
    sheen.setColorAt(0., tint("#C42436", 0))
    sheen.setColorAt(.26, tint("#C42436", 7 * opacity))
    sheen.setColorAt(.85, tint("#E6384B", 26 * opacity))
    sheen.setColorAt(1., tint("#FFE6EA", 8 * opacity))
    p.setPen(QPen(QBrush(sheen), 3., Qt.SolidLine, Qt.RoundCap))
    p.drawPath(path)
    p.setPen(QPen(QBrush(edge), width, Qt.SolidLine, Qt.RoundCap))
    p.drawPath(path)


def _front_loom(p, g, t):
    u = unit(t, 0, .24)
    strength = smooth(unit(t, 0, .052)) * (1 - smooth(unit(t, .231, .261)))
    tautness = smooth(u)
    target = g.anchor
    width, height = g.visible.width(), g.visible.height()
    for x, y, front_bow, rear_bow, weight in _LOOM:
        reach = QPointF(target.x() + width * x, g.center.y() + height * y)
        direction = target - reach
        length = math.hypot(direction.x(), direction.y())
        normal = QPointF(-direction.y(), direction.x()) / max(1, length)
        bow = 1 - tautness
        start = reach + direction * (.76 * u ** 2.3)
        end = target - direction * (.17 * (1 - u) ** 2)
        span = end - start
        path = QPainterPath(start)
        path.cubicTo(start + span * .30 + normal * front_bow * bow,
                     start + span * .74 + normal * rear_bow * bow, end)
        _front_filament(p, path, start, end, weight, strength)
    _front_star(p, target, 1.1 + 5 * u ** 3, 1.7 + 7 * u ** 3,
                strength * u ** 2, -4)


def _front_slash(p, g, t):
    cut = out_expo(unit(t, .24, .271))
    decay = 1 - smooth(unit(t, .268, .30))
    tip = g.slit_top + (g.slit_bottom - g.slit_top) * cut
    beam = QLinearGradient(g.slit_top, g.slit_bottom)
    beam.setColorAt(0, tint("#CFE2F7", 0))
    beam.setColorAt(.12, tint("#CFE2F7", 148 * decay))
    beam.setColorAt(.49, tint("#F6FAFF", 255 * decay))
    beam.setColorAt(.82, tint("#FFE6EA", 220 * decay))
    beam.setColorAt(1, tint("#C42436", 28 * decay))
    p.setPen(pen("#E6384B", 3.0, 61 * decay))
    p.drawLine(g.slit_top, tip)
    p.setPen(QPen(QBrush(beam), 1.60, Qt.SolidLine, Qt.FlatCap))
    p.drawLine(g.slit_top, tip)
    # A 32 ms shutter over the 1.42 s score, independent of the longer blade.
    pulse = unit(t, .254, .262) * (1 - smooth(unit(t, .267, .277)))
    if pulse:
        _front_star(p, g.anchor, (g.visible.width() * .38) * pulse,
                    (g.visible.height() * .14) * pulse, pulse, -4)


def _front_feather(p, kind, length, opacity, *, rose=False):
    if kind == "spark":
        _front_star(p, QPointF(), length * .68, length, opacity * .88)
        return
    p.save()
    p.scale(length, length)
    blade = QPainterPath(QPointF(0, -.59))
    if kind == "quill":
        blade.cubicTo(.13, -.28, .19, -.13, .16, .04)
        blade.lineTo(.06, .005)
        blade.lineTo(.125, .13)
        blade.lineTo(.045, .115)
        blade.quadTo(.06, .30, -.06, .50)
        blade.quadTo(-.235, .10, 0, -.59)
        p.setPen(pen("#B04A60" if rose else "#9AB0CA", .55 / length, 185 * opacity))
        p.setBrush(tint("#E7BCC8" if rose else "#CFE2F7", 210 * opacity))
        p.drawPath(blade)
        facet = QPainterPath(QPointF(0, -.59))
        facet.quadTo(-.20, .02, -.06, .50)
        facet.quadTo(-.04, -.12, 0, -.59)
        p.fillPath(facet, tint("#F6FAFF", 235 * opacity))
        p.setPen(pen("#F6FAFF", .70 / length, 220 * opacity))
        p.drawLine(QPointF(0, -.48), QPointF(-.06, .46))
    else:
        blade.lineTo(.18, -.06)
        blade.lineTo(-.02, .47)
        blade.lineTo(-.17, .01)
        blade.closeSubpath()
        p.setPen(pen("#8FA2BC", .58 / length, 185 * opacity))
        p.setBrush(tint("#121622", 240 * opacity))
        p.drawPath(blade)
        p.setPen(Qt.NoPen)
        p.setBrush(tint("#2B3346", 235 * opacity))
        p.drawPolygon(QPolygonF([QPointF(0, -.59), QPointF(.18, -.06), QPointF(-.02, .47)]))
        p.setPen(pen("#E6384B", .72 / length, 210 * opacity))
        p.drawLine(QPointF(0, -.59), QPointF(.18, -.06))
    p.restore()


def _front_crystals(p, g, t):
    w, h = g.visible.width(), g.visible.height()
    for kind, side, birth, death, level, reach, loft, fall, size, angle, spin in _CRYSTAL_FALL:
        if not birth < t < death:
            continue
        u = unit(t, birth, death)
        travel = 1 - (1 - u) ** 2
        x = g.center.x() + side * w * (.23 + reach * travel)
        y = g.shoulder.y() + h * (level - loft * math.sin(u * math.pi * .86) + fall * u * u)
        visibility = smooth(unit(u, 0, .125)) * (1 - smooth(unit(u, .58, 1)))
        p.save()
        p.translate(x, y)
        p.rotate(angle + spin * smooth(u))
        _front_feather(p, kind, size, visibility)
        p.restore()


# Initial stations around the silhouette, in fractions of its visible width and height.
_RETURN_FEATHERS = ((-.56, -.28), (.40, -.41), (.66, -.16), (-.31, -.48),
                    (-.64, .06), (.54, .22), (-.43, .36), (.23, .44), (-.05, .51))


def _fold_frost(p, g, u):
    close = smooth(u)
    light = smooth(unit(u, 0., .20)) * (1. - smooth(unit(u, .73, 1.)))
    # As the two long facets meet, the upper and lower tips fold in too.
    path = g.gate_path(.74 * (1. - close), .66 * (1. - close))
    p.setBrush(Qt.NoBrush)
    p.setPen(pen("#DCECF9", .78, 174 * light))
    p.drawPath(path)
    p.setPen(pen("#FCFDFF", .65, 222 * light))
    p.drawPath(path.trimmed(.13 + .22 * close, .36 + .16 * close))
    for index, (dx, dy) in enumerate(_RETURN_FEATHERS):
        travel = smooth(unit(u, .026 * (index % 3), 1. - .018 * (index % 4)))
        drift = math.sin(math.pi * travel)
        offset = QPointF(dx * g.visible.width(), dy * g.visible.height())
        site = g.anchor + (1. - travel) * offset + QPointF(-dy * 28, dx * 17) * drift
        size = (10. + 2. * (index % 4)) * (1. - .55 * travel)
        p.save()
        p.translate(site)
        p.rotate(math.degrees(math.atan2(-offset.x(), offset.y())) + (18. if dx > 0 else -18.) * drift)
        _front_feather(p, "quill", size, light, rose=index % 3 == 0)
        p.restore()


def _maple_ripple(p, g, u):
    # The warm reflection opens towards the thawing side of the wreath.
    base = QPointF(g.center.x(), g.shoulder.y() + g.visible.height() * .15)
    reach = g.button.center().x() - base.x()
    p.save()
    p.translate(base)
    p.rotate(-7.)
    p.setBrush(Qt.NoBrush)
    for delay, weight in ((0., 1.), (.18, .54)):
        wave = unit(u, delay, 1.)
        if not 0. < wave < 1.:
            continue
        radius = reach * (.12 + .86 * (1. - (1. - wave) ** 2))
        depth = radius * .20
        light = smooth(unit(wave, 0., .22)) * (1. - smooth(unit(wave, .45, 1.))) * weight
        gold = QLinearGradient(-radius, 0., radius, 0.)
        gold.setColorAt(0., tint("#D29252", 0))
        gold.setColorAt(.32, tint("#D99A58", 70 * light))
        gold.setColorAt(.78, tint("#F5CC87", 158 * light))
        gold.setColorAt(.95, tint("#FFE8B4", 190 * light))
        gold.setColorAt(1., tint("#F1BC76", 75 * light))
        p.setPen(QPen(QBrush(gold), .94, Qt.SolidLine, Qt.RoundCap))
        p.drawEllipse(QRectF(-radius, -depth, 2. * radius, 2. * depth))
    p.restore()


def _front_ribbon(p, rx, ry, start, sweep, opacity):
    """Faceted crescent with tapered ends; its bright edge catches the last turn."""
    outer = []
    inner = []
    ridge = QPainterPath()
    for i in range(25):
        u = i / 24
        a = math.radians(start + sweep * u)
        dx, dy = math.cos(a), math.sin(a)
        width = (math.sin(math.pi * u) ** .66) * 2.15
        tip = QPointF(rx * dx, ry * dy)
        outer.append(tip)
        inner.append(QPointF((rx - width) * dx, (ry - width) * dy))
        if i == 2:
            ridge.moveTo(tip)
        elif 2 < i < 17:
            ridge.lineTo(tip)
    p.setPen(pen("#C42436", .82, 224 * opacity))
    p.setBrush(tint("#E6384B", 224 * opacity))
    p.drawPolygon(QPolygonF(outer + inner[::-1]))
    p.setBrush(Qt.NoBrush)
    p.setPen(pen("#FFE6EA", .69, 205 * opacity))
    p.drawPath(ridge)
    return outer[-1]


def _front_crown(p, g, spin, distance, strength, pet_rise=0.):
    if strength <= .001:
        return
    p.save()
    p.translate(g.halo + QPointF(0, pet_rise - distance * 10))
    p.rotate(g.halo_angle)
    rx = g.halo_radius * (1 + distance * .32)
    ry = g.visible.height() * (.023 + distance * .016)
    tip = _front_ribbon(p, rx, ry, 195 + spin, 118, strength)
    _front_ribbon(p, rx, ry, 1 - spin, 105, strength * .90)
    _front_star(p, tip, 4.8, 6.8, strength, -g.halo_angle)
    p.restore()


def paint_gate_front(p, g, t, pet_rise=0.):
    if not 0 < t < .96:
        return
    p.save()
    if t < .261:
        _front_loom(p, g, t)
    if .24 < t < .30:
        _front_slash(p, g, t)
    if .34 < t:
        _front_crystals(p, g, t)
    if .52 < t < .82:
        settle = 1 - (1 - unit(t, .52, .82)) ** 3
        strength = smooth(unit(t, .52, .586)) * (1 - smooth(unit(t, .73, .82)))
        _front_crown(p, g, 65 * (1 - settle), 1 - settle, strength, pet_rise)
    p.restore()


def paint_resonance_front(p, g, r, xhigh, pet_rise=0.):
    if not 0 < r < 1:
        return
    p.save()
    w = g.visible.width()
    b = g.button
    shoulder = g.shoulder
    for index, (dx, dy, lag) in enumerate(((.24, .018, .0), (.07, -.019, .10), (.025, .07, .065))):
        u = unit(r, lag, .84 + lag)
        if not 0 < u < 1:
            continue
        start = QPointF(b.center().x() + (index - 1) * 19, b.bottom() + 20 + 4 * index)
        target = (g.halo if index < 2 else shoulder) + QPointF(w * dx, g.visible.height() * dy + pet_rise)
        first = QPointF(start.x() - 74 - 12 * index, start.y() - 6)
        last = QPointF(target.x() + w * (.50 + .09 * index), target.y() + 16 + 22 * index)
        spline = QPainterPath(start)
        spline.cubicTo(first, last, target)
        head = 1 - (1 - unit(u, 0, .73)) ** 2
        tail = smooth(unit(u, .24, 1))
        segment = spline.trimmed(tail, head)
        if segment.isEmpty():
            continue
        tip = segment.currentPosition()
        envelope = smooth(unit(u, 0, .18)) * (1 - smooth(unit(u, .69, 1)))
        _front_filament(p, segment, segment.pointAtPercent(0), tip, .93, envelope * .84)
    glow = smooth(unit(r, .28, .54)) * (1 - smooth(unit(r, .58, .93)))
    _front_crown(p, g, 17 * (1 - smooth(r)), .16 * (1 - r), glow * .87, pet_rise)
    if xhigh:
        for dx, dy, lag in ((-.23, -.054, .00), (.20, .031, .05), (.285, -.018, .10), (-.11, .037, .14)):
            glow = smooth(unit(r, .33 + lag, .47 + lag)) * (1 - smooth(unit(r, .50 + lag, .78 + lag)))
            site = g.halo + QPointF(w * dx, g.visible.height() * dy + pet_rise)
            _front_star(p, site, 3.4 * glow, 5.3 * glow, glow)
    p.restore()
