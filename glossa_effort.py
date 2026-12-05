"""Three poetic floating-object effort scales (Maple · Moon/Time · Stars) beneath Glossa's maple ring."""

from __future__ import annotations

import math

from PySide6.QtCore import QEasingCurve, QEvent, QPointF, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import QSizePolicy, QSlider, QToolTip

from chat_modes import EFFORT_LABELS, MODE_EFFORTS, MODE_LABELS, TAKEOVER_EFFORTS, TAKEOVER_VARIANTS
from glossa_motion import animations_enabled


TAKEOVER_PRESETS = tuple((variant, effort) for variant in TAKEOVER_VARIANTS for effort in TAKEOVER_EFFORTS)
VARIANT_LABELS = {"sol": "6.2 Sol", "astra": "6.2 Astra"}


def pen(color, width: float = 1.0) -> QPen:
    return QPen(QColor(color), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)


def _build_maple_leaf_path(scale: float = 1.0) -> QPainterPath:
    """Build an authentic 5-lobed palmate autumn maple leaf (momiji) centered near (0, 0)."""
    # Lobe tips (angle_deg from -90°=up, length) interleaved with deep sinuses
    lobes = (
        (-102.0, 5.2),
        (-48.0, 8.8),
        (0.0, 11.2),
        (48.0, 8.8),
        (102.0, 5.2),
    )
    sinuses = (
        (-74.0, 3.0),
        (-24.0, 4.1),
        (24.0, 4.1),
        (74.0, 3.0),
    )
    base_y = 3.8 * scale

    def pt(deg: float, rad: float) -> QPointF:
        a = math.radians(deg - 90.0)
        return QPointF(rad * scale * math.cos(a), base_y + rad * scale * math.sin(a))

    path = QPainterPath()
    path.moveTo(QPointF(0.0, base_y + 0.6 * scale))
    for idx, (ang, length) in enumerate(lobes):
        tip = pt(ang, length)
        # Gentle organic lobe taper shoulders
        left_sh = pt(ang - 13.0, length * 0.64)
        right_sh = pt(ang + 13.0, length * 0.64)
        if idx == 0:
            path.quadTo(pt(ang - 22.0, length * 0.42), tip)
        else:
            path.quadTo(left_sh, tip)
        if idx < len(sinuses):
            s_ang, s_len = sinuses[idx]
            path.quadTo(right_sh, pt(s_ang, s_len))
        else:
            path.quadTo(pt(ang + 22.0, length * 0.42), QPointF(0.0, base_y + 0.6 * scale))
    path.closeSubpath()
    return path


def _draw_faceted_star(
    p: QPainter,
    cx: float,
    cy: float,
    r_outer: float,
    r_waist: float,
    hi_col: QColor,
    lo_col: QColor,
    outline_col: QColor,
    *,
    rot_deg: float = 0.0,
) -> None:
    """Draw a crisp 4-point two-tone faceted celestial star with needle-sharp vertices."""
    p.save()
    p.translate(cx, cy)
    if rot_deg:
        p.rotate(rot_deg)
    center = QPointF(0.0, 0.0)
    outline = QPainterPath()
    for k in range(4):
        a_tip = math.radians(-90.0 + k * 90.0)
        a_prev = a_tip - math.radians(45.0)
        a_next = a_tip + math.radians(45.0)
        pt_tip = QPointF(r_outer * math.cos(a_tip), r_outer * math.sin(a_tip))
        pt_prev = QPointF(r_waist * math.cos(a_prev), r_waist * math.sin(a_prev))
        pt_next = QPointF(r_waist * math.cos(a_next), r_waist * math.sin(a_next))
        p.setPen(Qt.NoPen)
        p.setBrush(hi_col)
        p.drawPolygon(QPolygonF([center, pt_prev, pt_tip]))
        p.setBrush(lo_col)
        p.drawPolygon(QPolygonF([center, pt_tip, pt_next]))
        if k == 0:
            outline.moveTo(pt_prev)
        outline.lineTo(pt_tip)
        outline.lineTo(pt_next)
    outline.closeSubpath()
    star_pen = QPen(outline_col, 0.55, Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin)
    star_pen.setMiterLimit(6.0)
    p.setBrush(Qt.NoBrush)
    p.setPen(star_pen)
    p.drawPath(outline)
    p.restore()


def _lunar_lit_path(cx: float, cy: float, r: float, fraction: float) -> QPainterPath:
    """Build exact astronomical waxing lunar phase shape inside circle (cx, cy, r)."""
    f = max(0.0, min(1.0, fraction))
    full = QPainterPath()
    full.addEllipse(QPointF(cx, cy), r, r)
    if f >= 0.98:
        return full

    # Right semicircle (waxing lit limb)
    right_half = QPainterPath()
    right_half.addRect(QRectF(cx, cy - r - 1.0, r + 1.0, (r + 1.0) * 2.0))
    semi = full.intersected(right_half)

    if f <= 0.05:
        # Ultra-delicate new-moon rim sliver along the right edge
        inner = QPainterPath()
        inner.addEllipse(QPointF(cx - r * 0.24, cy), r * 0.96, r * 0.98)
        return semi.subtracted(inner)

    if abs(f - 0.5) < 0.03:
        return semi

    if f < 0.5:
        # Waxing crescent: right semicircle minus central terminator ellipse
        rx = max(0.25, (1.0 - 2.0 * f) * r)
        term = QPainterPath()
        term.addEllipse(QPointF(cx, cy), rx, r + 0.5)
        return semi.subtracted(term)

    # Waxing gibbous: right semicircle united with central terminator ellipse
    rx = max(0.25, (2.0 * f - 1.0) * r)
    term = QPainterPath()
    term.addEllipse(QPointF(cx, cy), rx, r)
    return semi.united(term).intersected(full)


class EffortSlider(QSlider):
    """Native keyboard and accessibility slider rendered as pure floating poetic objects."""

    INSET = 18

    def __init__(self, parent):
        super().__init__(Qt.Horizontal, parent)
        self.mode = "normal"
        self.carbon = False
        self.progress = 1.0
        self.origin = 0.0
        self.target = 0
        self._maple_paths = (
            _build_maple_leaf_path(0.84),
            _build_maple_leaf_path(0.98),
            _build_maple_leaf_path(1.12),
        )
        self.setPageStep(1)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setAccessibleName("思考强度")
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)
        self.motion = QVariantAnimation(self)
        self.motion.setStartValue(0.0)
        self.motion.setEndValue(1.0)
        self.motion.setDuration(155)
        self.motion.setEasingCurve(QEasingCurve.OutCubic)
        self.motion.valueChanged.connect(self._advance)
        self.valueChanged.connect(self._select)

    def _advance(self, progress):
        self.progress = progress
        self.update()

    def sync_mode(self, mode):
        self.motion.stop()
        self.mode = mode
        self.origin = self.target = self.value()
        self._advance(1.0)

    def _select(self, value):
        position = self.origin + (self.target - self.origin) * self.progress
        self.motion.stop()
        self.origin, self.target = position, value
        if self.isVisible() and animations_enabled():
            self._advance(0.0)
            self.motion.start()
        else:
            self._advance(1.0)

    def hideEvent(self, event):
        self.motion.stop()
        self._advance(1.0)
        super().hideEvent(event)

    def _x(self, value: float) -> float:
        return self.INSET + (self.width() - 2 * self.INSET) * value / max(1, self.maximum())

    def _current_pos(self) -> float:
        return self.origin + (self.target - self.origin) * self.progress

    def _index_at(self, x: float) -> int:
        fraction = (x - self.INSET) / max(1, self.width() - 2 * self.INSET)
        return max(0, min(self.maximum(), math.floor(fraction * self.maximum() + 0.5)))

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return super().mousePressEvent(event)
        self.setFocus(Qt.MouseFocusReason)
        self.setSliderDown(True)
        self.setSliderPosition(self._index_at(event.position().x()))
        event.accept()

    def mouseMoveEvent(self, event):
        if not self.isSliderDown():
            return super().mouseMoveEvent(event)
        self.setSliderPosition(self._index_at(event.position().x()))
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton or not self.isSliderDown():
            return super().mouseReleaseEvent(event)
        self.setSliderPosition(self._index_at(event.position().x()))
        self.setSliderDown(False)
        event.accept()

    def event(self, event):
        if event.type() == QEvent.ToolTip:
            index = self._index_at(event.pos().x())
            label = self.stop_label(index)
            action = "当前挡位" if index == self.value() else "点击选择"
            QToolTip.showText(
                event.globalPos(),
                f"{MODE_LABELS[self.mode]} · {label}（{index + 1}/{self.maximum() + 1}）\n{action}，下次发送生效",
                self,
            )
            return True
        if event.type() in (QEvent.HoverEnter, QEvent.HoverLeave):
            self.update()
        return super().event(event)

    def stop_label(self, index: int) -> str:
        if self.mode == "takeover":
            variant, effort = TAKEOVER_PRESETS[index]
            return f"{VARIANT_LABELS[variant]} · {EFFORT_LABELS[effort]}"
        return EFFORT_LABELS[MODE_EFFORTS[self.mode][index]]

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        # Windows layered windows pass fully transparent pixels to the desktop.
        p.fillRect(self.rect(), QColor(0, 0, 0, 1))
        p.translate(0.0, self.height() / 2.0)
        if self.mode == "takeover":
            self._frost_presets(p)
        elif self.mode == "casual":
            self._maple_breeze(p)
        elif self.mode == "serious":
            self._star_constellation(p)
        else:
            self._lunar_time_phases(p)
        if self.hasFocus() and self.window().testAttribute(Qt.WA_KeyboardFocusChange):
            p.setBrush(Qt.NoBrush)
            focus_col = "#8ca4bc" if self.carbon else ("#c83a4a" if self.mode == "takeover" else "#d8b06c")
            p.setPen(pen(focus_col, 1.15))
            p.drawRoundedRect(
                QRectF(1.0, -self.height() / 2.0 + 1.0, self.width() - 2.0, self.height() - 2.0),
                12.0,
                12.0,
            )
        p.end()

    # ------------------------------------------------------------------
    # Mode 4: takeover (第四态 · 6 档: Sol 3 + Astra 3) — 双翼圣契 (Sovereign Frost & Crimson Star Altar)
    # ------------------------------------------------------------------
    def _frost_presets(self, p: QPainter) -> None:
        """Floating twin-wing sovereign selector: SOL frost prisms (left) & ASTRA crimson stars (right)."""
        c = self.carbon
        hovered = self.underMouse()
        val = self.value()
        astra_active = val >= 3
        sol_active = not astra_active

        x0, x2 = self._x(0), self._x(2)
        x3, x5 = self._x(3), self._x(5)
        mid_x = (x2 + x3) / 2.0
        sol_cx = self._x(1)
        astra_cx = self._x(4)
        row_y = -0.3

        def draw_crisp_text(rect: QRectF, text: str, color: QColor, size_px: float, *, bold: bool = False, spacing: float = 0.0) -> None:
            f = QFont("Microsoft YaHei")
            f.setPixelSize(int(round(size_px)))
            f.setWeight(QFont.DemiBold if bold else QFont.Normal)
            if spacing:
                f.setLetterSpacing(QFont.AbsoluteSpacing, spacing)
            p.setFont(f)
            # Soft dark shadow halo so open-air text stays crystal-clear over dark bark or bright glare
            p.setPen(QColor(10, 12, 18, 220))
            p.drawText(rect.translated(0.0, 1.0), Qt.AlignCenter, text)
            p.drawText(rect.translated(0.6, 0.4), Qt.AlignCenter, text)
            p.setPen(color)
            p.drawText(rect, Qt.AlignCenter, text)

        # 1. Whisper-fine sovereign horizon thread spanning both wings (broken cleanly at the central oculus)
        line_col = (168, 194, 220) if c else (184, 198, 218)
        for seg_a, seg_b in ((x0 - 8.0, mid_x - 5.5), (mid_x + 5.5, x5 + 8.0)):
            h_grad = QLinearGradient(seg_a, row_y, seg_b, row_y)
            if seg_a < mid_x:
                h_grad.setColorAt(0.0, QColor(*line_col, 0))
                h_grad.setColorAt(0.25, QColor(*line_col, 115))
                h_grad.setColorAt(1.0, QColor(*line_col, 138))
            else:
                h_grad.setColorAt(0.0, QColor(*line_col, 138))
                h_grad.setColorAt(0.75, QColor(*line_col, 115))
                h_grad.setColorAt(1.0, QColor(*line_col, 0))
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(h_grad, 0.78, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(seg_a, row_y), QPointF(seg_b, row_y))

        # 2. Active causality / rime light filament along the currently engaged wing
        cur_pos = max(0.0, min(5.0, self._current_pos()))
        cur_x = self._x(cur_pos)
        if cur_pos < 2.5:
            # Frost-silver rime filament across Sol wing
            if cur_x > x0 + 0.5:
                p.setPen(QPen(QColor(178, 216, 250, 74), 2.4, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(QPointF(x0, row_y), QPointF(cur_x, row_y))
                f_grad = QLinearGradient(x0, row_y, cur_x, row_y)
                f_grad.setColorAt(0.0, QColor("#9EC6EA"))
                f_grad.setColorAt(1.0, QColor("#FFFFFF"))
                p.setPen(QPen(f_grad, 1.05, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(QPointF(x0, row_y), QPointF(cur_x, row_y))
        else:
            # Sovereign crimson causality filament radiating from central oculus across Astra wing
            beam_start = mid_x + 4.5
            if cur_x > beam_start + 0.5:
                glow_col = QColor(170, 206, 240, 78) if c else QColor(214, 48, 66, 92)
                p.setPen(QPen(glow_col, 2.6, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(QPointF(beam_start, row_y), QPointF(cur_x, row_y))
                f_grad = QLinearGradient(beam_start, row_y, cur_x, row_y)
                if c:
                    f_grad.setColorAt(0.0, QColor("#9EC0E2"))
                    f_grad.setColorAt(1.0, QColor("#FFFFFF"))
                else:
                    f_grad.setColorAt(0.0, QColor("#B82534"))
                    f_grad.setColorAt(0.65, QColor("#EB4E5E"))
                    f_grad.setColorAt(1.0, QColor("#FFF4F6"))
                p.setPen(QPen(f_grad, 1.1, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(QPointF(beam_start, row_y), QPointF(cur_x, row_y))

        # 3. Central Sovereign Diamond Oculus dividing Sol & Astra
        p.save()
        p.translate(mid_x, row_y)
        # Subtle vertical axis ticks above & below central diamond
        axis_col = QColor(172, 190, 212, 115) if c else QColor(196, 208, 224, 120)
        p.setPen(QPen(axis_col, 0.72, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(0.0, -14.5), QPointF(0.0, -6.2))
        p.drawLine(QPointF(0.0, 6.2), QPointF(0.0, 12.5))
        oculus = QPolygonF([
            QPointF(0.0, -4.8),
            QPointF(2.7, 0.0),
            QPointF(0.0, 4.8),
            QPointF(-2.7, 0.0),
        ])
        p.setBrush(QColor(22, 26, 36, 220))
        o_rim = QColor("#C8DCF2" if c else ("#E03C4E" if astra_active else "#C2D2E4"))
        p.setPen(QPen(o_rim, 0.85, Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin))
        p.drawPolygon(oculus)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#E8F4FF" if (c or sol_active) else "#FF6272"))
        p.drawEllipse(QPointF(0.0, 0.0), 1.15, 1.15)
        p.restore()

        # 4. Floating Wing Headers: SOL (left, frost-platinum) & ASTRA (right, crowned by Chaos's fractured crimson halo)
        sol_lbl_col = QColor("#F4F8FD") if sol_active else QColor("#9BB0C6")
        draw_crisp_text(QRectF(sol_cx - 32.0, -23.0, 64.0, 12.5), "SOL", sol_lbl_col, 9.0, bold=sol_active, spacing=1.5)
        # Tiny frost-silver wing underline bar when Sol is active
        if sol_active:
            u_grad = QLinearGradient(sol_cx - 14.0, -10.8, sol_cx + 14.0, -10.8)
            u_grad.setColorAt(0.0, QColor(224, 240, 255, 0))
            u_grad.setColorAt(0.5, QColor(232, 244, 255, 195))
            u_grad.setColorAt(1.0, QColor(224, 240, 255, 0))
            p.setPen(QPen(u_grad, 0.9, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(sol_cx - 14.0, -10.8), QPointF(sol_cx + 14.0, -10.8))

        # Chaos's delicate fractured crimson crown arc arching above ASTRA
        crown_col = QColor("#A6C4E2" if c else ("#E03547" if astra_active else "#A64B58"))
        crown_col.setAlpha(235 if astra_active else 135)
        crown_rect = QRectF(astra_cx - 21.0, -22.6, 42.0, 10.5)
        p.setBrush(Qt.NoBrush)
        if astra_active and not c:
            p.setPen(QPen(QColor(224, 52, 70, 88), 2.4, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(crown_rect, 28 * 16, 54 * 16)
            p.drawArc(crown_rect, 98 * 16, 54 * 16)
        p.setPen(QPen(crown_col, 1.05 if astra_active else 0.8, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(crown_rect, 28 * 16, 54 * 16)
        p.drawArc(crown_rect, 98 * 16, 54 * 16)
        # Tiny crown fracture crystal pip at apex of Astra halo
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#FFFFFF" if (astra_active and not c) else crown_col))
        p.drawPolygon(QPolygonF([
            QPointF(astra_cx, -23.2),
            QPointF(astra_cx + 1.4, -21.8),
            QPointF(astra_cx, -20.4),
            QPointF(astra_cx - 1.4, -21.8),
        ]))

        astra_lbl_col = QColor("#FFFFFF") if astra_active else QColor("#A4B0C2")
        draw_crisp_text(QRectF(astra_cx - 34.0, -21.9, 68.0, 12.5), "ASTRA", astra_lbl_col, 9.0, bold=astra_active, spacing=1.6)

        # 5. Gliding luminous aura behind the active stop
        aura_r = 13.5 if hovered else 12.0
        aura = QRadialGradient(QPointF(cur_x, row_y), aura_r)
        if c or cur_pos < 2.5:
            aura.setColorAt(0.0, QColor(232, 245, 255, 175))
            aura.setColorAt(0.50, QColor(138, 182, 224, 62))
            aura.setColorAt(1.0, QColor(138, 182, 224, 0))
        else:
            aura.setColorAt(0.0, QColor(255, 230, 234, 185))
            aura.setColorAt(0.46, QColor(204, 38, 56, 86))
            aura.setColorAt(1.0, QColor(204, 38, 56, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(aura)
        p.drawEllipse(QPointF(cur_x, row_y), aura_r, aura_r)

        # 6. Draw all 6 stops: Left 0..2 = Sol Frost Prisms, Right 3..5 = Astra Sovereign Crimson Stars
        for index, (variant, effort) in enumerate(TAKEOVER_PRESETS):
            sx = self._x(index)
            offset = index % 3
            is_astra = variant == "astra"
            selected = index == val
            wing_engaged = (is_astra and astra_active) or (not is_astra and sol_active)
            awakened = wing_engaged and index <= val

            p.save()
            p.translate(sx, row_y)
            if selected:
                if hovered:
                    p.scale(1.08, 1.08)
                p.rotate(18.0 * (1.0 - self.progress))

            if not is_astra:
                # SOL Wing: Faceted Frost-Ice Crystal Diamonds (escalating from crystal -> ringed prism -> 6-point rime star)
                rx = (3.7, 4.3, 4.8)[offset]
                ry = (5.0, 5.9, 6.6)[offset]

                # Soft shadow for dark bark contrast
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(10, 14, 22, 115))
                p.drawEllipse(QPointF(0.6, 1.4), rx + 1.2, ry * 0.88)

                if offset >= 1:
                    ring_r = 6.2 if offset == 1 else 7.2
                    rc = QColor("#D6E8FA" if awakened else "#869CB6")
                    rc.setAlpha(205 if selected else (145 if awakened else 95))
                    p.setBrush(Qt.NoBrush)
                    p.setPen(QPen(rc, 0.78))
                    p.drawEllipse(QPointF(0.0, 0.0), ring_r, ring_r)
                if offset == 2:
                    # Delicate diagonal rime needles on Sol 极高
                    nc = QColor("#EBF5FF" if awakened else "#8FA4BC")
                    nc.setAlpha(220 if awakened else 110)
                    p.setPen(QPen(nc, 0.85, Qt.SolidLine, Qt.RoundCap))
                    for ang_deg in (45.0, 135.0, 225.0, 315.0):
                        ar = math.radians(ang_deg)
                        p.drawLine(
                            QPointF(3.6 * math.cos(ar), 3.6 * math.sin(ar)),
                            QPointF(7.6 * math.cos(ar), 7.6 * math.sin(ar)),
                        )

                left_half = QPolygonF([QPointF(0.0, -ry), QPointF(-rx, 0.0), QPointF(0.0, ry)])
                right_half = QPolygonF([QPointF(0.0, -ry), QPointF(rx, 0.0), QPointF(0.0, ry)])
                outline = QPolygonF([QPointF(0.0, -ry), QPointF(rx, 0.0), QPointF(0.0, ry), QPointF(-rx, 0.0)])

                if awakened:
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor("#F8FBFF"))
                    p.drawPolygon(left_half)
                    p.setBrush(QColor("#92B6DC"))
                    p.drawPolygon(right_half)
                    out_pen = QPen(QColor("#1E2838"), 0.72, Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin)
                    out_pen.setMiterLimit(5.0)
                    p.setBrush(Qt.NoBrush)
                    p.setPen(out_pen)
                    p.drawPolygon(outline)
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor("#FFFFFF"))
                    p.drawEllipse(QPointF(0.0, 0.0), 1.35 if selected else 1.05, 1.35 if selected else 1.05)
                else:
                    p.setBrush(QColor(22, 28, 40, 162))
                    out_pen = QPen(QColor("#96AEC8"), 0.85, Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin)
                    out_pen.setMiterLimit(5.0)
                    p.setPen(out_pen)
                    p.drawPolygon(outline)
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor("#C2D6EC"))
                    p.drawEllipse(QPointF(0.0, 0.0), 0.95, 0.95)
            else:
                # ASTRA Wing: Escalating Sovereign Obsidian-Crimson Stars (elevated Arbiter symbolism)
                r_main = (6.1, 7.2, 8.6)[offset]
                r_waist = (1.75, 1.95, 2.2)[offset]

                # Dark shadow backing
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(12, 8, 14, 120))
                p.drawEllipse(QPointF(0.6, 1.4), r_main * 0.75, r_main * 0.75)

                if offset >= 1:
                    ring_r = 5.1 if offset == 1 else 6.1
                    r_col = QColor("#C4D8EE" if c else ("#DF384A" if awakened else "#985C68"))
                    r_col.setAlpha(220 if selected else (175 if awakened else 115))
                    p.setBrush(Qt.NoBrush)
                    p.setPen(QPen(r_col, 0.85 if selected else 0.72))
                    p.drawEllipse(QPointF(0.0, 0.0), ring_r, ring_r)

                if offset == 2:
                    # Fractured sovereign crimson outer halo ring + 4 frost-white satellite sparks on Astra 极高
                    outer_r = 8.9
                    arc_col = QColor("#D4E6FA" if c else ("#E63D4F" if awakened else "#985E6A"))
                    arc_col.setAlpha(215 if selected else (155 if awakened else 95))
                    p.setBrush(Qt.NoBrush)
                    p.setPen(QPen(arc_col, 0.82, Qt.SolidLine, Qt.RoundCap))
                    arc_rect = QRectF(-outer_r, -outer_r, outer_r * 2.0, outer_r * 2.0)
                    for start_deg in (18, 108, 198, 288):
                        p.drawArc(arc_rect, start_deg * 16, 52 * 16)
                    if awakened:
                        p.setPen(Qt.NoPen)
                        p.setBrush(QColor("#FFF6F7" if not c else "#FFFFFF"))
                        for a_deg in (45.0, 135.0, 225.0, 315.0):
                            ar = math.radians(a_deg)
                            p.drawEllipse(QPointF(outer_r * math.cos(ar), outer_r * math.sin(ar)), 0.95, 0.95)

                if awakened:
                    if offset >= 1:
                        r_diag = 4.9 if offset == 1 else 6.0
                        _draw_faceted_star(
                            p,
                            0.0,
                            0.0,
                            r_diag,
                            1.25,
                            QColor("#DCEBFA" if c else "#F2C6CC"),
                            QColor("#6E88A4" if c else "#981D2B"),
                            QColor("#24303E" if c else "#26121A"),
                            rot_deg=45.0,
                        )
                    _draw_faceted_star(
                        p,
                        0.0,
                        0.0,
                        r_main,
                        r_waist,
                        QColor("#F8FBFF" if c else "#FFF6F8"),
                        QColor("#82A0C0" if c else "#C8283A"),
                        QColor("#1E2836" if c else "#1A141E"),
                    )
                    # Luminous white-ruby star core
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor("#FFFFFF"))
                    p.drawEllipse(QPointF(0.0, 0.0), 1.45 if selected else 1.15, 1.45 if selected else 1.15)
                else:
                    # Quiet resting obsidian-crimson star waiting to be summoned
                    outline = QPainterPath()
                    for k in range(4):
                        a_tip = math.radians(-90.0 + k * 90.0)
                        a_prev = a_tip - math.radians(45.0)
                        a_next = a_tip + math.radians(45.0)
                        pt_tip = QPointF(r_main * 0.92 * math.cos(a_tip), r_main * 0.92 * math.sin(a_tip))
                        pt_prev = QPointF(r_waist * 0.92 * math.cos(a_prev), r_waist * 0.92 * math.sin(a_prev))
                        pt_next = QPointF(r_waist * 0.92 * math.cos(a_next), r_waist * 0.92 * math.sin(a_next))
                        if k == 0:
                            outline.moveTo(pt_prev)
                        outline.lineTo(pt_tip)
                        outline.lineTo(pt_next)
                    outline.closeSubpath()
                    p.setBrush(QColor(24, 20, 30, 170))
                    star_pen = QPen(
                        QColor("#92AAC4" if c else ("#CF6B78" if astra_active else "#A48D9A")),
                        0.88,
                        Qt.SolidLine,
                        Qt.FlatCap,
                        Qt.MiterJoin,
                    )
                    star_pen.setMiterLimit(6.0)
                    p.setPen(star_pen)
                    p.drawPath(outline)
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor("#B6CBE2" if c else "#D65A68"))
                    p.drawEllipse(QPointF(0.0, 0.0), 1.0, 1.0)

            p.restore()

            # 7. Crisp micro effort label ("中 / 高 / 极高") beneath every stop + active pip
            lbl_col = (
                QColor("#FFFFFF")
                if selected
                else (QColor("#CDD8E6") if wing_engaged else QColor("#8D9EB4"))
            )
            draw_crisp_text(
                QRectF(sx - 13.0, 10.6, 26.0, 11.5),
                EFFORT_LABELS[effort],
                lbl_col,
                9.0,
                bold=selected,
            )
            if selected:
                p.setPen(Qt.NoPen)
                pip_col = QColor("#E4F2FF") if (c or not is_astra) else QColor("#E83C4E")
                p.setBrush(pip_col)
                p.drawRoundedRect(QRectF(sx - 4.5, 21.5, 9.0, 1.45), 0.72, 0.72)

    # ------------------------------------------------------------------
    # Mode 1: casual (闲的没事 · 3 档) — 风落三枫 (Drifting Autumn Maple Leaves in Breeze)
    # ------------------------------------------------------------------
    def _maple_breeze(self, p: QPainter) -> None:
        c = self.carbon
        hovered = self.underMouse()
        x0, x1, x2 = self._x(0), self._x(1), self._x(2)
        ys = (2.8, -2.6, 1.4)
        tilts = (-18.0, 6.0, 19.0)
        pts = [QPointF(x0, ys[0]), QPointF(x1, ys[1]), QPointF(x2, ys[2])]

        # Whisper-delicate floating golden wind filament weaving gently past the 3 leaves
        breeze = QPainterPath(QPointF(x0 - 11.0, ys[0] + 4.5))
        breeze.cubicTo(x0 + 18.0, ys[0] - 8.5, x1 - 22.0, ys[1] + 9.0, x1, ys[1] + 2.0)
        breeze.cubicTo(x1 + 24.0, ys[1] - 6.5, x2 - 18.0, ys[2] + 8.5, x2 + 12.0, ys[2] - 4.0)
        w_grad = QLinearGradient(x0 - 12.0, 0.0, x2 + 12.0, 0.0)
        w_col = (196, 218, 238) if c else (244, 206, 138)
        w_grad.setColorAt(0.0, QColor(*w_col, 0))
        w_grad.setColorAt(0.18, QColor(*w_col, 110))
        w_grad.setColorAt(0.55, QColor(*w_col, 145))
        w_grad.setColorAt(0.84, QColor(*w_col, 105))
        w_grad.setColorAt(1.0, QColor(*w_col, 0))
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(w_grad, 1.0, Qt.SolidLine, Qt.RoundCap))
        p.drawPath(breeze)

        # Tiny drifting sunlit wind motes
        mote_col = QColor(216, 234, 250, 155) if c else QColor(255, 224, 156, 165)
        p.setPen(Qt.NoPen)
        p.setBrush(mote_col)
        for mx, my, mr in ((47.0, 6.5, 1.15), (61.0, -7.2, 0.9), (104.0, 7.0, 1.0), (118.0, -6.5, 1.2)):
            p.drawEllipse(QPointF(mx, my), mr, mr)

        # Glowing breeze-light drifting smoothly to the currently selected leaf
        cur_pos = self._current_pos()
        cur_x = self._x(cur_pos)
        u_cur = max(0.0, min(1.0, (cur_x - x0) / max(1.0, x2 - x0)))
        cur_y = ys[0] * (1.0 - u_cur) ** 2 + 2.0 * (ys[1] - 1.5) * u_cur * (1.0 - u_cur) + ys[2] * u_cur ** 2
        aura = QRadialGradient(QPointF(cur_x, cur_y), 17.5 if hovered else 15.5)
        if c:
            aura.setColorAt(0.0, QColor(200, 228, 255, 135))
            aura.setColorAt(0.55, QColor(126, 166, 206, 48))
            aura.setColorAt(1.0, QColor(126, 166, 206, 0))
        else:
            aura.setColorAt(0.0, QColor(255, 202, 112, 145))
            aura.setColorAt(0.55, QColor(224, 112, 54, 48))
            aura.setColorAt(1.0, QColor(224, 112, 54, 0))
        p.setBrush(aura)
        p.drawEllipse(QPointF(cur_x, cur_y), 17.5, 16.5)

        # 3 botanical autumn maple leaves — golden honey -> sunset vermilion -> deep crimson maple matching Glossa's ring
        palettes = (
            (("#eaf4ff", "#9cb8d4", "#d6e8fa"), ("#f7d98c", "#d9893c", "#fff0c8")),
            (("#dcecff", "#769ec4", "#eaf4ff"), ("#f8ac54", "#cf4b2a", "#ffe2a8")),
            (("#cce4ff", "#527da8", "#ffffff"), ("#ff9c54", "#c42624", "#ffe2a2")),
        )

        for i in range(3):
            pt = pts[i]
            awakened = i <= self.value()
            selected = i == self.value()
            leaf_path = self._maple_paths[i]
            scale = (0.84, 0.98, 1.12)[i]

            p.save()
            lift = -1.6 if selected else 0.0
            p.translate(pt.x(), pt.y() + lift)
            flutter = -15.0 * (1.0 - self.progress) if selected else 0.0
            p.rotate(tilts[i] + flutter)
            if selected and hovered:
                p.scale(1.07, 1.07)

            # Soft floating drop shadow so each leaf reads cleanly against dark bark
            p.save()
            p.translate(0.8, 1.8)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(16, 8, 12, 95))
            p.drawPath(leaf_path)
            p.restore()

            hi_hex, lo_hex, vein_hex = palettes[i][0 if c else 1]
            # Graceful curved stem (petiole)
            stem = QPainterPath(QPointF(0.0, 3.6 * scale))
            stem.quadTo(-1.4 * scale, 7.0 * scale, -3.0 * scale, 8.6 * scale)
            stem_col = QColor(vein_hex if awakened else ("#8da0b4" if c else "#b08f68"))
            stem_col.setAlpha(215 if awakened else 125)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(stem_col, 0.95, Qt.SolidLine, Qt.RoundCap))
            p.drawPath(stem)

            if awakened:
                l_grad = QRadialGradient(QPointF(0.0, -2.0 * scale), 12.0 * scale)
                l_grad.setColorAt(0.0, QColor(hi_hex))
                l_grad.setColorAt(0.72, QColor(lo_hex))
                l_grad.setColorAt(1.0, QColor(lo_hex).darker(122))
                p.setBrush(l_grad)
                rim_col = QColor("#f4f9ff" if c else "#ffecc4") if selected else QColor(vein_hex)
                rim_col.setAlpha(235 if selected else 170)
                p.setPen(QPen(rim_col, 0.95 if selected else 0.72, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                p.drawPath(leaf_path)

                # Fine luminous palmate veins radiating into all 5 lobes
                v_col = QColor(vein_hex)
                v_col.setAlpha(185 if selected else 135)
                p.setPen(QPen(v_col, 0.65, Qt.SolidLine, Qt.RoundCap))
                base = QPointF(0.0, 3.4 * scale)
                for ang, vlen in ((-102.0, 3.8), (-48.0, 6.4), (0.0, 8.2), (48.0, 6.4), (102.0, 3.8)):
                    a = math.radians(ang - 90.0)
                    p.drawLine(base, QPointF(vlen * scale * math.cos(a), 3.4 * scale + vlen * scale * math.sin(a)))
            else:
                # Quiet resting skeleton leaf silhouette (translucent dark-warm tint + crisp gold vein outline)
                p.setBrush(QColor(34, 44, 58, 125) if c else QColor(44, 24, 26, 130))
                out_col = QColor("#8ea4ba" if c else "#caa676")
                out_col.setAlpha(175)
                p.setPen(QPen(out_col, 0.85, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                p.drawPath(leaf_path)
                out_col.setAlpha(105)
                p.setPen(QPen(out_col, 0.55, Qt.SolidLine, Qt.RoundCap))
                base = QPointF(0.0, 3.4 * scale)
                for ang, vlen in ((-48.0, 5.4), (0.0, 7.0), (48.0, 5.4)):
                    a = math.radians(ang - 90.0)
                    p.drawLine(base, QPointF(vlen * scale * math.cos(a), 3.4 * scale + vlen * scale * math.sin(a)))

            # Tiny glowing spark above the selected leaf
            if selected:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("#ffffff" if c else "#fff6dc"))
                p.drawEllipse(QPointF(0.0, 2.2 * scale), 1.35, 1.35)
            p.restore()

    # ------------------------------------------------------------------
    # Mode 2: normal (默认 · 6 档) — 月相六刻 (Six Waxing Phases of Moon & Time)
    # ------------------------------------------------------------------
    def _lunar_time_phases(self, p: QPainter) -> None:
        c = self.carbon
        hovered = self.underMouse()
        count = self.maximum() + 1
        x0, x_last = self._x(0), self._x(self.maximum())

        def orbit_y(x_val: float) -> float:
            u = (x_val - x0) / max(1.0, x_last - x0)
            return 2.6 - 4.4 * math.sin(math.pi * max(0.0, min(1.0, u)))

        # Gossamer celestial stardust arc (whisper-fine astronomical trajectory thread)
        arc = QPainterPath(QPointF(x0 - 6.0, orbit_y(x0) + 1.0))
        for s in range(1, 32):
            xx = x0 + (x_last - x0) * (s / 31.0)
            arc.lineTo(QPointF(xx, orbit_y(xx)))
        arc_grad = QLinearGradient(x0 - 8.0, 0.0, x_last + 8.0, 0.0)
        a_col = (176, 202, 228) if c else (238, 206, 146)
        arc_grad.setColorAt(0.0, QColor(*a_col, 0))
        arc_grad.setColorAt(0.15, QColor(*a_col, 82))
        arc_grad.setColorAt(0.5, QColor(*a_col, 118))
        arc_grad.setColorAt(0.85, QColor(*a_col, 82))
        arc_grad.setColorAt(1.0, QColor(*a_col, 0))
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(arc_grad, 0.68, Qt.SolidLine, Qt.RoundCap))
        p.drawPath(arc)

        # Delicate illuminated light filament up to the active celestial phase
        cur_pos = self._current_pos()
        cur_x = self._x(cur_pos)
        cur_y = orbit_y(cur_x)
        if cur_x > x0 + 0.5:
            lit_arc = QPainterPath(QPointF(x0, orbit_y(x0)))
            n_seg = max(2, int(round(28 * (cur_x - x0) / max(1.0, x_last - x0))))
            for s in range(1, n_seg + 1):
                xx = x0 + (cur_x - x0) * (s / n_seg)
                lit_arc.lineTo(QPointF(xx, orbit_y(xx)))
            lit_grad = QLinearGradient(x0, 0.0, cur_x, 0.0)
            if c:
                lit_grad.setColorAt(0.0, QColor(156, 188, 220, 100))
                lit_grad.setColorAt(1.0, QColor(238, 248, 255, 205))
            else:
                lit_grad.setColorAt(0.0, QColor(222, 178, 106, 100))
                lit_grad.setColorAt(1.0, QColor(255, 236, 182, 215))
            p.setPen(QPen(lit_grad, 1.0, Qt.SolidLine, Qt.RoundCap))
            p.drawPath(lit_arc)

        # Gliding luminous aura & fine tilted orbital ring around the selected time phase
        p.save()
        p.translate(cur_x, cur_y)
        halo = QRadialGradient(QPointF(0.0, 0.0), 14.5 if hovered else 13.0)
        if c:
            halo.setColorAt(0.0, QColor(226, 242, 255, 165))
            halo.setColorAt(0.52, QColor(136, 176, 214, 58))
            halo.setColorAt(1.0, QColor(136, 176, 214, 0))
        else:
            halo.setColorAt(0.0, QColor(255, 232, 168, 175))
            halo.setColorAt(0.52, QColor(232, 168, 84, 58))
            halo.setColorAt(1.0, QColor(232, 168, 84, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(halo)
        p.drawEllipse(QPointF(0.0, 0.0), 14.5, 14.5)

        # Delicate tilted celestial ring orbiting the active phase
        p.rotate(-22.0 + 18.0 * (1.0 - self.progress))
        ring_col = QColor("#e6f2ff" if c else "#f8dfa6")
        ring_col.setAlpha(215)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(ring_col, 0.9))
        p.drawEllipse(QPointF(0.0, 0.0), 10.6, 5.2)
        # Tiny orbiting satellite star bead on the ring
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#ffffff" if c else "#fff8e4"))
        p.drawEllipse(QPointF(10.6, 0.0), 1.35, 1.35)
        p.restore()

        # 6 waxing astronomical phases: New Rim -> Crescent -> Half -> Gibbous -> Full Moon -> Radiant Sun-Moon
        fractions = (0.04, 0.24, 0.50, 0.76, 1.0, 1.0)
        radii = (5.0, 5.4, 5.8, 6.2, 6.6, 6.9)

        for i in range(count):
            sx = self._x(i)
            sy = orbit_y(sx)
            r = radii[min(i, len(radii) - 1)]
            frac = fractions[min(i, len(fractions) - 1)]
            awakened = i <= self.value()
            selected = i == self.value()

            # Soft drop shadow behind orb
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(14, 8, 14, 105))
            p.drawEllipse(QPointF(sx + 0.6, sy + 1.4), r + 0.6, r + 0.6)

            # Radiant solar-corona rays on the 6th phase (xhigh — 曜阳满辉)
            if i == count - 1:
                ray_col = QColor("#dcecff" if c else "#f7d588")
                ray_col.setAlpha(225 if awakened else 95)
                for k in range(8):
                    ang = math.radians(k * 45.0)
                    r_in = r + 1.2
                    r_out = r + (4.5 if k % 2 == 0 else 2.9)
                    p.setPen(QPen(ray_col, 1.0 if k % 2 == 0 else 0.75, Qt.SolidLine, Qt.RoundCap))
                    p.drawLine(
                        QPointF(sx + r_in * math.cos(ang), sy + r_in * math.sin(ang)),
                        QPointF(sx + r_out * math.cos(ang), sy + r_out * math.sin(ang)),
                    )

            # Dark unlit hemisphere base (ethereal translucent night-glass when unawakened)
            if awakened:
                dark_orb = QColor(28, 36, 48, 232) if c else QColor(36, 23, 28, 235)
            else:
                dark_orb = QColor(24, 34, 48, 145) if c else QColor(34, 20, 26, 150)
            p.setPen(Qt.NoPen)
            p.setBrush(dark_orb)
            p.drawEllipse(QPointF(sx, sy), r, r)

            # Astronomical waxing lit portion
            lit_path = _lunar_lit_path(sx, sy, r - 0.35, frac)
            if awakened:
                orb_grad = QRadialGradient(QPointF(sx + r * 0.25, sy - r * 0.25), r * 1.65)
                if c:
                    orb_grad.setColorAt(0.0, QColor("#ffffff"))
                    orb_grad.setColorAt(0.55, QColor("#d4e6f8"))
                    orb_grad.setColorAt(1.0, QColor("#8eaac6"))
                else:
                    orb_grad.setColorAt(0.0, QColor("#fffaf0"))
                    orb_grad.setColorAt(0.55, QColor("#f5dca4"))
                    orb_grad.setColorAt(1.0, QColor("#cf9b54"))
                p.setBrush(orb_grad)
                p.drawPath(lit_path)
            else:
                # Whisper-faint moonlight sheen inside unawakened orbs (ethereal hollow night-glass, never muddy!)
                sheen = QRadialGradient(QPointF(sx + r * 0.22, sy - r * 0.22), r * 1.4)
                sc = (176, 202, 228) if c else (238, 206, 152)
                sheen.setColorAt(0.0, QColor(*sc, 64))
                sheen.setColorAt(1.0, QColor(*sc, 14))
                p.setBrush(sheen)
                p.drawPath(lit_path)

            # Fine glowing bezel rim around each celestial sphere
            bezel = QColor("#f2f8ff" if c else "#ffefc8") if selected else (
                QColor("#a8c0d8" if c else "#dbb678") if awakened else QColor("#8aa2bc" if c else "#cfa872")
            )
            bezel.setAlpha(245 if selected else (210 if awakened else 165))
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(bezel, 1.15 if selected else 0.88))
            p.drawEllipse(QPointF(sx, sy), r, r)

    # ------------------------------------------------------------------
    # Mode 3: serious (认真思考 · 3 档) — 星穹三宿 (Three-Star Geometric Constellation)
    # ------------------------------------------------------------------
    def _star_constellation(self, p: QPainter) -> None:
        c = self.carbon
        hovered = self.underMouse()
        x0, x1, x2 = self._x(0), self._x(1), self._x(2)
        pts = [QPointF(x0, 2.5), QPointF(x1, -3.2), QPointF(x2, 1.5)]

        # Subtle background twilight stardust motes floating in open air
        dust_col = QColor(204, 226, 248, 145) if c else QColor(252, 226, 168, 155)
        p.setPen(Qt.NoPen)
        p.setBrush(dust_col)
        for dx, dy, dr in (
            (37.0, -9.5, 1.0),
            (52.0, 8.2, 1.25),
            (65.0, -11.0, 0.85),
            (98.0, 9.0, 1.05),
            (113.0, -9.8, 1.25),
            (126.0, 8.5, 0.9),
        ):
            p.drawEllipse(QPointF(dx, dy), dr, dr)

        # Unlit constellation chart guide threads (whisper-fine dashed star-map segments)
        guide_col = QColor(148, 174, 200, 110) if c else QColor(214, 178, 118, 115)
        guide_pen = QPen(guide_col, 0.85, Qt.DotLine, Qt.RoundCap)
        p.setPen(guide_pen)
        p.drawLine(pts[0], pts[1])
        p.drawLine(pts[1], pts[2])

        # Ignited golden starlight constellation filaments growing smoothly up to _current_pos()
        cur_pos = max(0.0, min(2.0, self._current_pos()))

        def draw_starlight_segment(p_a: QPointF, p_b: QPointF, frac: float) -> None:
            if frac <= 0.005:
                return
            end = QPointF(p_a.x() + (p_b.x() - p_a.x()) * frac, p_a.y() + (p_b.y() - p_a.y()) * frac)
            # Whisper-soft celestial starlight halo
            p.setPen(QPen(QColor(186, 216, 246, 62) if c else QColor(248, 198, 108, 68), 2.3, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(p_a, end)
            # Hairline star-chart filament
            beam = QLinearGradient(p_a, end)
            if c:
                beam.setColorAt(0.0, QColor("#b8d4f0"))
                beam.setColorAt(1.0, QColor("#ffffff"))
            else:
                beam.setColorAt(0.0, QColor("#dfab58"))
                beam.setColorAt(1.0, QColor("#fff4d2"))
            p.setPen(QPen(beam, 0.92, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(p_a, end)

        draw_starlight_segment(pts[0], pts[1], min(1.0, cur_pos))
        if cur_pos > 1.0:
            draw_starlight_segment(pts[1], pts[2], min(1.0, cur_pos - 1.0))

        # 3 Geometric Stars escalating in cosmic splendor:
        #   Star 0 (low): 4-point faceted diamond star
        #   Star 1 (medium): 8-point compound star + celestial orbital ring
        #   Star 2 (xhigh): 12-ray celestial astrolabe supernova + double concentric rings + 4 sparks
        for i in range(3):
            pt = pts[i]
            awakened = i <= self.value()
            selected = i == self.value()
            r_main = (7.4, 9.2, 11.4)[i]
            r_waist = (2.05, 2.35, 2.65)[i]

            p.save()
            p.translate(pt.x(), pt.y())
            if selected:
                p.rotate(22.5 * (1.0 - self.progress))
                if hovered:
                    p.scale(1.07, 1.07)

            # Radiant cosmic halo behind awakened / selected stars
            if awakened:
                halo_r = r_main + (6.5 if selected else 3.5)
                halo = QRadialGradient(QPointF(0.0, 0.0), halo_r)
                if c:
                    halo.setColorAt(0.0, QColor(232, 245, 255, 195 if selected else 125))
                    halo.setColorAt(0.45, QColor(138, 178, 218, 82 if selected else 42))
                    halo.setColorAt(1.0, QColor(138, 178, 218, 0))
                else:
                    halo.setColorAt(0.0, QColor(255, 232, 166, 210 if selected else 135))
                    halo.setColorAt(0.45, QColor(236, 162, 68, 92 if selected else 46))
                    halo.setColorAt(1.0, QColor(236, 162, 68, 0))
                p.setPen(Qt.NoPen)
                p.setBrush(halo)
                p.drawEllipse(QPointF(0.0, 0.0), halo_r, halo_r)

            # Concentric celestial orbital rings for Star 1 & Star 2
            if i >= 1:
                ring_r = 6.2 if i == 1 else 7.6
                ring_col = QColor("#d8e8f8" if c else "#f2cf88") if awakened else QColor("#7c92a8" if c else "#a8875a")
                ring_col.setAlpha(215 if selected else (165 if awakened else 110))
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(ring_col, 0.85 if selected else 0.72))
                p.drawEllipse(QPointF(0.0, 0.0), ring_r, ring_r)
            if i == 2:
                # Outer fine broken astrolabe arc + 4 satellite sparks for xhigh supernova
                outer_r = 10.6
                arc_col = QColor("#e6f2ff" if c else "#fae0a2") if awakened else QColor("#74889c" if c else "#9a7b52")
                arc_col.setAlpha(185 if selected else (130 if awakened else 80))
                p.setPen(QPen(arc_col, 0.72, Qt.SolidLine, Qt.RoundCap))
                arc_rect = QRectF(-outer_r, -outer_r, outer_r * 2.0, outer_r * 2.0)
                for start_deg in (18, 108, 198, 288):
                    p.drawArc(arc_rect, start_deg * 16, 54 * 16)
                if awakened:
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor("#ffffff" if c else "#fff5d4"))
                    for a_deg in (45.0, 135.0, 225.0, 315.0):
                        ar = math.radians(a_deg)
                        p.drawEllipse(QPointF(10.6 * math.cos(ar), 10.6 * math.sin(ar)), 1.05, 1.05)

            if awakened:
                # Diagonal secondary rays for Star 1 & Star 2
                if i >= 1:
                    r_diag = 5.8 if i == 1 else 7.2
                    _draw_faceted_star(
                        p,
                        0.0,
                        0.0,
                        r_diag,
                        1.45,
                        QColor("#d4e4f4" if c else "#f2cc80"),
                        QColor("#7892ac" if c else "#b57a34"),
                        QColor("#36485a" if c else "#4c321a"),
                        rot_deg=45.0,
                    )
                # Primary cardinal faceted star
                _draw_faceted_star(
                    p,
                    0.0,
                    0.0,
                    r_main,
                    r_waist,
                    QColor("#f6fbff" if c else "#fff4d2"),
                    QColor("#8aa6c4" if c else "#d89840"),
                    QColor("#2c3c4c" if c else "#4b3018"),
                )
                # Luminous pinpoint crystal core
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("#ffffff" if c else "#fffdf4"))
                p.drawEllipse(QPointF(0.0, 0.0), 1.55 if selected else 1.2, 1.55 if selected else 1.2)
            else:
                # Quiet hollow golden star outline waiting to be ignited
                outline = QPainterPath()
                for k in range(4):
                    a_tip = math.radians(-90.0 + k * 90.0)
                    a_prev = a_tip - math.radians(45.0)
                    a_next = a_tip + math.radians(45.0)
                    pt_tip = QPointF(r_main * 0.92 * math.cos(a_tip), r_main * 0.92 * math.sin(a_tip))
                    pt_prev = QPointF(r_waist * 0.92 * math.cos(a_prev), r_waist * 0.92 * math.sin(a_prev))
                    pt_next = QPointF(r_waist * 0.92 * math.cos(a_next), r_waist * 0.92 * math.sin(a_next))
                    if k == 0:
                        outline.moveTo(pt_prev)
                    outline.lineTo(pt_tip)
                    outline.lineTo(pt_next)
                outline.closeSubpath()
                p.setBrush(QColor(24, 32, 44, 145) if c else QColor(34, 20, 26, 150))
                star_pen = QPen(QColor("#8aa2ba" if c else "#cca672"), 0.9, Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin)
                star_pen.setMiterLimit(6.0)
                p.setPen(star_pen)
                p.drawPath(outline)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("#b8cce0" if c else "#e4c288"))
                p.drawEllipse(QPointF(0.0, 0.0), 1.1, 1.1)

            p.restore()
