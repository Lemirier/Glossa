from __future__ import annotations

import math
from datetime import datetime
from pathlib import Path
from PySide6 import QtCore, QtGui

from glossa_theme import Palette, get_palette


ROOT_DIR = Path(__file__).resolve().parent
PAPER_GRAIN_PATH = ROOT_DIR / "assets" / "ui" / "paper_grain.png"


def build_gear_path(
    cx: float,
    cy: float,
    teeth: int,
    r_outer: float,
    r_root: float,
    *,
    tooth_frac: float = 0.45,
    spokes: int = 0,
    r_hub: float = 0.0,
    r_rim_in: float = 0.0,
    spoke_gap_deg: float = 18.0,
) -> QtGui.QPainterPath:
    """Build a crisp watchmaking spur gear QPainterPath (with optional spoked cutouts)."""
    path = QtGui.QPainterPath()
    path.setFillRule(QtCore.Qt.FillRule.OddEvenFill)
    step = math.tau / max(4, teeth)
    first = True
    for i in range(teeth):
        a0 = i * step
        pts = (
            (a0, r_root),
            (a0 + step * (0.5 - tooth_frac / 2.0) * 0.85, r_root),
            (a0 + step * (0.5 - tooth_frac / 2.0) * 1.15, r_outer),
            (a0 + step * (0.5 + tooth_frac / 2.0) * 0.94, r_outer),
            (a0 + step * (0.5 + tooth_frac / 2.0) * 1.06, r_root),
        )
        for ang, r in pts:
            px = cx + r * math.cos(ang)
            py = cy + r * math.sin(ang)
            if first:
                path.moveTo(px, py)
                first = False
            else:
                path.lineTo(px, py)
    path.closeSubpath()

    if spokes > 0 and r_rim_in > r_hub > 0:
        span_deg = 360.0 / spokes
        half_gap = spoke_gap_deg / 2.0
        out_rect = QtCore.QRectF(cx - r_rim_in, cy - r_rim_in, r_rim_in * 2, r_rim_in * 2)
        in_rect = QtCore.QRectF(cx - r_hub, cy - r_hub, r_hub * 2, r_hub * 2)
        for i in range(spokes):
            start_deg = i * span_deg + half_gap
            sweep_deg = max(4.0, span_deg - spoke_gap_deg)
            rad1 = math.radians(start_deg)
            rad2 = math.radians(start_deg + sweep_deg)
            cut = QtGui.QPainterPath()
            cut.moveTo(cx + r_rim_in * math.cos(rad1), cy - r_rim_in * math.sin(rad1))
            cut.arcTo(out_rect, start_deg, sweep_deg)
            cut.lineTo(cx + r_hub * math.cos(rad2), cy - r_hub * math.sin(rad2))
            cut.arcTo(in_rect, start_deg + sweep_deg, -sweep_deg)
            cut.closeSubpath()
            path.addPath(cut)
    elif r_hub > 0:
        path.addEllipse(QtCore.QPointF(cx, cy), r_hub, r_hub)

    return path


class LedgerSheetPainter:
    """Procedural vector painter for Glossa's Quiet Frosted Crystal ('白昼珐琅·晶釉玻璃') bubble."""

    MARGIN_LEFT = 14
    MARGIN_RIGHT = 14
    MARGIN_TOP = 18
    MARGIN_BOTTOM = 16

    def __init__(self) -> None:
        self._grain_pixmap: QtGui.QPixmap | None = None
        if PAPER_GRAIN_PATH.exists():
            pm = QtGui.QPixmap(str(PAPER_GRAIN_PATH))
            if not pm.isNull():
                self._grain_pixmap = pm
        # Precompute precision horology gear geometry once around (0, 0)
        self._main_gear = build_gear_path(
            0.0, 0.0, 24, 48.0, 42.6, spokes=5, r_hub=14.5, r_rim_in=35.5, spoke_gap_deg=18.0
        )
        self._pinion_gear = build_gear_path(
            0.0, 0.0, 14, 27.5, 22.8, spokes=4, r_hub=7.8, r_rim_in=17.8, spoke_gap_deg=24.0
        )

    def sheet_rect(self, widget_rect: QtCore.QRect, side: str = "left") -> QtCore.QRectF:
        left_pad = self.MARGIN_LEFT + (8 if side == "right" else 0)
        right_pad = self.MARGIN_RIGHT + (8 if side == "left" else 0)
        return QtCore.QRectF(
            widget_rect.left() + left_pad,
            widget_rect.top() + self.MARGIN_TOP,
            max(120.0, widget_rect.width() - left_pad - right_pad),
            max(64.0, widget_rect.height() - self.MARGIN_TOP - self.MARGIN_BOTTOM),
        )

    def tail_tip_point(self, widget_rect: QtCore.QRect, side: str = "left") -> QtCore.QPointF:
        sheet = self.sheet_rect(widget_rect, side)
        tip_y = min(sheet.bottom() - 18.0, sheet.top() + max(34.0, sheet.height() * 0.66))
        if side == "right":
            return QtCore.QPointF(sheet.left() - 9.0, tip_y)
        return QtCore.QPointF(sheet.right() + 9.0, tip_y)

    def build_border_path(self, sheet: QtCore.QRectF) -> QtGui.QPainterPath:
        r = 14.0
        path = QtGui.QPainterPath()
        path.addRoundedRect(sheet, r, r)
        return path

    def paint(
        self,
        painter: QtGui.QPainter,
        widget_rect: QtCore.QRect,
        *,
        material: str = "daylight",
        side: str = "left",
        pendulum_angle: float = 0.0,
        unread: bool = False,
        gear_phase: float = 0.0,
    ) -> None:
        palette = get_palette(material)
        sheet = self.sheet_rect(widget_rect, side)
        border_path = self.build_border_path(sheet)

        painter.save()
        painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
        painter.setRenderHint(QtGui.QPainter.SmoothPixmapTransform, True)

        # L0: Soft airy crystal shadow
        self._paint_shadow(painter, sheet, palette, material)

        # L1: Petite knurled watch-crown speech anchor pointing toward Glossa
        self._paint_tail(painter, sheet, widget_rect, side, palette, material)

        # L2: Frosted sapphire-crystal base + diagonal light sheen + recessed clockwork watermark
        self._paint_paper_base(
            painter, sheet, border_path, palette, material,
            gear_phase=gear_phase, unread=unread,
        )

        # L3: Luminous crystal refraction bevel + hairline inner frame
        self._paint_border(painter, sheet, border_path, palette, material)

        # L4: Swinging brass pocket-watch pendulum (driven by pendulum_spring)
        # (Generation time-light lives exclusively on the lower dialog deck for visual unity.)
        self._paint_pendulum(painter, sheet, material, pendulum_angle)

        painter.restore()

    def _paint_shadow(
        self,
        painter: QtGui.QPainter,
        sheet: QtCore.QRectF,
        palette: Palette,
        material: str,
    ) -> None:
        for i, (dy, spread, alpha) in enumerate(((7.5, 5.5, 20), (3.2, 2.2, 26), (1.0, 0.6, 28))):
            shadow_rect = sheet.adjusted(-spread, dy - spread * 0.35, spread, dy + spread)
            if material == "sovereign":
                color = QtGui.QColor(14, 18, 28, alpha + 6)
            elif material == "lamplit" and i == 0:
                color = QtGui.QColor(68, 36, 18, 26)
            elif material == "carbon":
                color = QtGui.QColor(28, 38, 50, max(10, alpha - 5))
            else:
                color = QtGui.QColor(34, 16, 24, alpha)
            painter.setPen(QtCore.Qt.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(shadow_rect, 16.0, 16.0)

    def _paint_tail(
        self,
        painter: QtGui.QPainter,
        sheet: QtCore.QRectF,
        widget_rect: QtCore.QRect,
        side: str,
        palette: Palette,
        material: str,
    ) -> None:
        """Draw a refined speech anchor pointing gently toward Glossa (or Chaos in sovereign mode)."""
        tip = self.tail_tip_point(widget_rect, side)
        if material == "sovereign":
            crown_h = 28.0
            crown_w = 8.5
            cy = tip.y()
            half_h = crown_h / 2.0
            sign = -1.0 if side == "right" else 1.0
            base_x = sheet.left() + 1.0 if side == "right" else sheet.right() - 1.0
            outer_x = base_x + sign * (crown_w - 1.5)
            apex_x = base_x + sign * (crown_w + 1.2)

            spear = QtGui.QPainterPath()
            spear.moveTo(base_x, cy - half_h)
            spear.lineTo(outer_x, cy - half_h + 4.5)
            spear.lineTo(apex_x, cy)
            spear.lineTo(outer_x, cy + half_h - 4.5)
            spear.lineTo(base_x, cy + half_h)
            spear.closeSubpath()

            grad = QtGui.QLinearGradient(base_x, cy - half_h, base_x, cy + half_h)
            grad.setColorAt(0.0, QtGui.QColor(248, 251, 255, 255))
            grad.setColorAt(0.48, QtGui.QColor(178, 192, 210, 255))
            grad.setColorAt(1.0, QtGui.QColor(82, 92, 112, 255))

            painter.save()
            painter.setBrush(grad)
            painter.setPen(QtGui.QPen(QtGui.QColor(246, 250, 255, 236), 0.9))
            painter.drawPath(spear)

            # Fine obsidian engraving shoulders + surgical crimson causality inlay core
            painter.setPen(QtGui.QPen(QtGui.QColor(24, 28, 38, 145), 0.78))
            for dy in (-5.0, 5.0):
                painter.drawLine(
                    QtCore.QPointF(base_x + sign * 1.4, cy + dy),
                    QtCore.QPointF(outer_x - sign * 0.8, cy + dy),
                )
            painter.setPen(QtGui.QPen(QtGui.QColor(216, 42, 60, 245), 1.45, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
            painter.drawLine(
                QtCore.QPointF(base_x + sign * 1.4, cy),
                QtCore.QPointF(apex_x - sign * 1.4, cy),
            )
            painter.setPen(QtCore.Qt.NoPen)
            painter.setBrush(QtGui.QColor(255, 238, 240, 235))
            painter.drawEllipse(QtCore.QPointF(apex_x - sign * 2.2, cy), 0.95, 0.95)
            painter.restore()
            return

        crown_h = 26.0
        crown_w = 8.0
        top_y = tip.y() - crown_h / 2.0
        if side == "right":
            rect = QtCore.QRectF(sheet.left() - crown_w + 1.0, top_y, crown_w, crown_h)
        else:
            rect = QtCore.QRectF(sheet.right() - 1.0, top_y, crown_w, crown_h)

        grad = QtGui.QLinearGradient(rect.topLeft(), rect.bottomLeft())
        if material == "carbon":
            grad.setColorAt(0.0, QtGui.QColor(218, 226, 234, 255))
            grad.setColorAt(0.52, QtGui.QColor(168, 182, 196, 255))
            grad.setColorAt(1.0, QtGui.QColor(126, 140, 154, 255))
            rim = QtGui.QColor(134, 150, 166, 230)
        else:
            grad.setColorAt(0.0, QtGui.QColor(238, 216, 176, 255))
            grad.setColorAt(0.52, QtGui.QColor(188, 152, 102, 255))
            grad.setColorAt(1.0, QtGui.QColor(136, 104, 68, 255))
            rim = QtGui.QColor(250, 236, 208, 220)

        painter.save()
        painter.setBrush(grad)
        painter.setPen(QtGui.QPen(rim, 0.9))
        painter.drawRoundedRect(rect, 3.2, 3.2)

        # Fine horizontal knurling grooves
        painter.setPen(QtGui.QPen(QtGui.QColor(56, 38, 24, 96), 0.9))
        for k in range(1, 5):
            gy = rect.top() + crown_h * (k / 5.0)
            painter.drawLine(QtCore.QPointF(rect.left() + 1.6, gy), QtCore.QPointF(rect.right() - 1.6, gy))
        painter.restore()

    def _paint_paper_base(
        self,
        painter: QtGui.QPainter,
        sheet: QtCore.QRectF,
        border_path: QtGui.QPainterPath,
        palette: Palette,
        material: str,
        *,
        gear_phase: float = 0.0,
        unread: bool = False,
    ) -> None:
        painter.save()
        painter.setClipPath(border_path)

        # Solid opaque porcelain crystal glaze (zero wallpaper bleed-through)
        grad = QtGui.QLinearGradient(sheet.topLeft(), sheet.bottomRight())
        if material == "sovereign":
            grad.setColorAt(0.0, QtGui.QColor(242, 245, 250, 255))
            grad.setColorAt(0.52, QtGui.QColor(229, 235, 243, 255))
            grad.setColorAt(1.0, QtGui.QColor(213, 221, 232, 255))
        elif material == "carbon":
            grad.setColorAt(0.0, QtGui.QColor(232, 238, 244, 255))
            grad.setColorAt(0.54, QtGui.QColor(220, 228, 236, 255))
            grad.setColorAt(1.0, QtGui.QColor(210, 219, 229, 255))
        elif material == "lamplit":
            grad.setColorAt(0.0, QtGui.QColor(243, 228, 202, 255))
            grad.setColorAt(0.54, QtGui.QColor(231, 212, 184, 255))
            grad.setColorAt(1.0, QtGui.QColor(218, 196, 166, 255))
        else:
            grad.setColorAt(0.0, QtGui.QColor(246, 236, 220, 255))
            grad.setColorAt(0.52, QtGui.QColor(235, 222, 204, 255))
            grad.setColorAt(1.0, QtGui.QColor(223, 207, 190, 255))
        painter.fillRect(sheet, grad)

        if material == "sovereign":
            # Prismatic rime crystal glow at top-left + subtle obsidian anchor weight at bottom-right
            rime = QtGui.QRadialGradient(
                QtCore.QPointF(sheet.left() + sheet.width() * 0.16, sheet.top() + sheet.height() * 0.08),
                max(sheet.width(), sheet.height()) * 0.74,
            )
            rime.setColorAt(0.0, QtGui.QColor(255, 255, 255, 108))
            rime.setColorAt(0.45, QtGui.QColor(222, 236, 252, 34))
            rime.setColorAt(1.0, QtGui.QColor(216, 230, 246, 0))
            painter.fillRect(sheet, rime)

            obsidian_anchor = QtGui.QRadialGradient(
                QtCore.QPointF(sheet.right() - 18.0, sheet.bottom() - 12.0),
                max(sheet.width(), sheet.height()) * 0.52,
            )
            obsidian_anchor.setColorAt(0.0, QtGui.QColor(24, 30, 44, 22))
            obsidian_anchor.setColorAt(0.60, QtGui.QColor(28, 36, 52, 8))
            obsidian_anchor.setColorAt(1.0, QtGui.QColor(28, 36, 52, 0))
            painter.fillRect(sheet, obsidian_anchor)
        elif material == "lamplit":
            glow = QtGui.QRadialGradient(
                QtCore.QPointF(sheet.right() - 40.0, sheet.bottom() - 18.0),
                max(sheet.width(), sheet.height()) * 0.72,
            )
            glow.setColorAt(0.0, QtGui.QColor(234, 190, 118, 42))
            glow.setColorAt(0.6, QtGui.QColor(222, 178, 112, 16))
            glow.setColorAt(1.0, QtGui.QColor(180, 140, 84, 0))
            painter.fillRect(sheet, glow)
        elif material == "daylight":
            # Soft golden forest sunbeam grazing top-left of crystal glaze
            sun = QtGui.QRadialGradient(
                QtCore.QPointF(sheet.left() + sheet.width() * 0.16, sheet.top() + sheet.height() * 0.10),
                max(sheet.width(), sheet.height()) * 0.72,
            )
            sun.setColorAt(0.0, QtGui.QColor(255, 250, 238, 86))
            sun.setColorAt(0.50, QtGui.QColor(252, 240, 216, 28))
            sun.setColorAt(1.0, QtGui.QColor(246, 230, 204, 0))
            painter.fillRect(sheet, sun)

        # Soft silky frosted micro-texture
        if self._grain_pixmap is not None:
            grain_op = 0.075 if material == "sovereign" else (0.09 if material == "carbon" else 0.12)
            painter.setOpacity(grain_op)
            painter.drawTiledPixmap(sheet.toRect(), self._grain_pixmap)
            painter.setOpacity(1.0)

        # Diagonal glazed crystal specular sheen + airy porcelain-crystal reflection band
        sheen = QtGui.QLinearGradient(
            sheet.topLeft(),
            QtCore.QPointF(sheet.left() + sheet.width() * 0.80, sheet.top() + sheet.height() * 0.92),
        )
        if material == "sovereign":
            sheen.setColorAt(0.0, QtGui.QColor(255, 255, 255, 132))
            sheen.setColorAt(0.20, QtGui.QColor(232, 243, 255, 42))
            sheen.setColorAt(0.36, QtGui.QColor(255, 255, 255, 0))
            sheen.setColorAt(0.62, QtGui.QColor(24, 30, 44, 14))
            sheen.setColorAt(0.75, QtGui.QColor(246, 250, 255, 62))
            sheen.setColorAt(0.89, QtGui.QColor(255, 255, 255, 0))
        elif material == "carbon":
            sheen.setColorAt(0.0, QtGui.QColor(255, 255, 255, 112))
            sheen.setColorAt(0.22, QtGui.QColor(255, 255, 255, 36))
            sheen.setColorAt(0.38, QtGui.QColor(255, 255, 255, 0))
            sheen.setColorAt(0.62, QtGui.QColor(52, 66, 80, 12))
            sheen.setColorAt(0.75, QtGui.QColor(255, 255, 255, 48))
            sheen.setColorAt(0.89, QtGui.QColor(255, 255, 255, 0))
        else:
            sheen.setColorAt(0.0, QtGui.QColor(255, 251, 242, 118))
            sheen.setColorAt(0.20, QtGui.QColor(255, 248, 234, 42))
            sheen.setColorAt(0.36, QtGui.QColor(255, 248, 234, 0))
            sheen.setColorAt(0.62, QtGui.QColor(82, 54, 38, 13))
            sheen.setColorAt(0.75, QtGui.QColor(255, 250, 240, 56))
            sheen.setColorAt(0.89, QtGui.QColor(255, 250, 240, 0))
        painter.fillRect(sheet, sheen)

        # Whisper-faint recessed watermark (Gate of Causality for sovereign; watch gears for others)
        if material == "sovereign":
            self._paint_sovereign_watermark(painter, sheet, gear_phase=gear_phase, unread=unread)
        else:
            self._paint_clockwork_watermark(painter, sheet, material, gear_phase=gear_phase, unread=unread)

        if material == "carbon":
            painter.save()
            painter.translate(sheet.center())
            painter.rotate(-13.0)
            wm_font = QtGui.QFont("Microsoft YaHei", 12, QtGui.QFont.DemiBold)
            painter.setFont(wm_font)
            painter.setPen(QtGui.QColor(74, 88, 104, 30))
            painter.drawText(QtCore.QRectF(-140.0, -22.0, 280.0, 44.0), QtCore.Qt.AlignCenter, "临时 · 不留档")
            painter.restore()

        painter.restore()

    def _paint_clockwork_watermark(
        self,
        painter: QtGui.QPainter,
        sheet: QtCore.QRectF,
        material: str,
        *,
        gear_phase: float = 0.0,
        unread: bool = False,
    ) -> None:
        """Paint low-contrast translucent brass gears & live clock hands beneath the watch glass."""
        cx = sheet.right() - 44.0
        cy = sheet.top() + 42.0
        carbon = material == "carbon"

        brass_hi = QtGui.QColor("#C6D2DE" if carbon else "#D6B274")
        brass_lo = QtGui.QColor("#7E90A2" if carbon else "#96703C")
        tick_col = QtGui.QColor("#8092A4" if carbon else "#94744A")
        hand_col = QtGui.QColor("#3E4E5E" if carbon else "#3D2E25")
        sec_col = QtGui.QColor("#7B8FA2" if carbon else "#AD8348")

        painter.save()
        painter.setOpacity(0.21 if not unread else 0.26)

        # Fine chapter ring + 60 ticks
        painter.setBrush(QtCore.Qt.NoBrush)
        painter.setPen(QtGui.QPen(tick_col, 0.75))
        painter.drawEllipse(QtCore.QPointF(cx, cy), 56.0, 56.0)
        for i in range(60):
            ang = math.radians(i * 6.0 - 90.0)
            r_in = 60.5 - (5.8 if i % 15 == 0 else (3.4 if i % 5 == 0 else 1.8))
            painter.setPen(QtGui.QPen(tick_col, 0.9 if i % 15 == 0 else 0.5))
            painter.drawLine(
                QtCore.QPointF(cx + r_in * math.cos(ang), cy + r_in * math.sin(ang)),
                QtCore.QPointF(cx + 60.5 * math.cos(ang), cy + 60.5 * math.sin(ang)),
            )

        # Interlocking pinion gear (bottom-left of main wheel, exact pitch contact)
        p_ang = math.radians(146.0)
        px = cx + 69.5 * math.cos(p_ang)
        py = cy + 69.5 * math.sin(p_ang)
        g_grad = QtGui.QLinearGradient(-45.0, -45.0, 45.0, 45.0)
        g_grad.setColorAt(0.0, brass_hi)
        g_grad.setColorAt(1.0, brass_lo)

        painter.save()
        painter.translate(px, py)
        painter.rotate(-(gear_phase * 360.0) * (24.0 / 14.0))
        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(g_grad)
        painter.drawPath(self._pinion_gear)
        painter.restore()

        # Hero 24-tooth spoked champagne wheel
        painter.save()
        painter.translate(cx, cy)
        painter.rotate(gear_phase * 360.0)
        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(g_grad)
        painter.drawPath(self._main_gear)
        painter.restore()

        # Live clock hands synced to current local time with soft offset drop shadow
        now = datetime.now()
        s_deg = now.second * 6.0
        m_deg = now.minute * 6.0 + now.second * 0.1
        h_deg = (now.hour % 12) * 30.0 + now.minute * 0.5

        for shadow_pass in (True, False):
            dx, dy = (2.2, 3.2) if shadow_pass else (0.0, 0.0)
            for deg, length, tail_len, width, col in (
                (h_deg, 25.0, 0.0, 2.2, hand_col),
                (m_deg, 38.0, 0.0, 1.45, hand_col),
                (s_deg, 44.0, 10.0, 0.85, sec_col),
            ):
                rad = math.radians(deg - 90.0)
                c = QtGui.QColor(42, 26, 18, 74) if shadow_pass else col
                painter.setPen(QtGui.QPen(c, width, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
                painter.drawLine(
                    QtCore.QPointF(cx + dx - tail_len * math.cos(rad), cy + dy - tail_len * math.sin(rad)),
                    QtCore.QPointF(cx + dx + length * math.cos(rad), cy + dy + length * math.sin(rad)),
                )

        # Center arbor cap
        painter.setBrush(QtGui.QColor("#F7EFE1" if not carbon else "#F4F7FA"))
        painter.setPen(QtGui.QPen(brass_lo, 1.25))
        painter.drawEllipse(QtCore.QPointF(cx, cy), 4.0, 4.0)
        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(QtGui.QColor("#9E4338" if unread else "#42342C"))
        painter.drawEllipse(QtCore.QPointF(cx, cy), 1.6, 1.6)
        painter.restore()

    def _paint_sovereign_watermark(
        self,
        painter: QtGui.QPainter,
        sheet: QtCore.QRectF,
        *,
        gear_phase: float = 0.0,
        unread: bool = False,
    ) -> None:
        """Paint Chaos's recessed Gate of Causality rings, fractured crimson halo, and live obsidian hands."""
        cx = sheet.right() - 46.0
        cy = sheet.top() + 44.0

        slate_hi = QtGui.QColor("#7889A2")
        slate_lo = QtGui.QColor("#384356")
        obsidian = QtGui.QColor("#1A202C")
        crimson = QtGui.QColor("#B82534")

        painter.save()
        painter.setOpacity(0.23 if not unread else 0.28)

        # 1. Outer Gate of Causality degree ring (60 fine ticks + elongated cardinal needles)
        painter.setBrush(QtCore.Qt.NoBrush)
        painter.setPen(QtGui.QPen(slate_hi, 0.78))
        painter.drawEllipse(QtCore.QPointF(cx, cy), 57.5, 57.5)
        for i in range(60):
            ang = math.radians(i * 6.0 - 90.0)
            r_in = 61.5 - (6.6 if i % 15 == 0 else (3.6 if i % 5 == 0 else 1.8))
            col = crimson if i % 15 == 0 else slate_hi
            painter.setPen(QtGui.QPen(col, 0.95 if i % 15 == 0 else 0.5))
            painter.drawLine(
                QtCore.QPointF(cx + r_in * math.cos(ang), cy + r_in * math.sin(ang)),
                QtCore.QPointF(cx + 61.5 * math.cos(ang), cy + 61.5 * math.sin(ang)),
            )

        # 2. Inner concentric astrolabe rings rotating slowly with unread phase
        painter.save()
        painter.translate(cx, cy)
        painter.rotate(gear_phase * 360.0)
        painter.setPen(QtGui.QPen(slate_lo, 0.85))
        painter.drawEllipse(QtCore.QPointF(0.0, 0.0), 43.0, 43.0)

        # Segmented causality orbital ring (r = 28)
        seg_rect = QtCore.QRectF(-28.0, -28.0, 56.0, 56.0)
        painter.setPen(QtGui.QPen(slate_lo, 1.05, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
        for start_deg in (12, 102, 192, 282):
            painter.drawArc(seg_rect, start_deg * 16, 66 * 16)

        # Subtle 4-point faceted compass star inside the gate
        star = QtGui.QPainterPath()
        for k in range(4):
            a_tip = math.radians(-90.0 + k * 90.0)
            a_prev = a_tip - math.radians(45.0)
            a_next = a_tip + math.radians(45.0)
            pt_tip = QtCore.QPointF(34.0 * math.cos(a_tip), 34.0 * math.sin(a_tip))
            pt_prev = QtCore.QPointF(5.5 * math.cos(a_prev), 5.5 * math.sin(a_prev))
            pt_next = QtCore.QPointF(5.5 * math.cos(a_next), 5.5 * math.sin(a_next))
            if k == 0:
                star.moveTo(pt_prev)
            star.lineTo(pt_tip)
            star.lineTo(pt_next)
        star.closeSubpath()
        star_grad = QtGui.QLinearGradient(-34.0, -34.0, 34.0, 34.0)
        star_grad.setColorAt(0.0, QtGui.QColor(152, 168, 190, 150))
        star_grad.setColorAt(1.0, QtGui.QColor(52, 62, 80, 175))
        painter.setBrush(star_grad)
        painter.setPen(QtGui.QPen(slate_lo, 0.65))
        painter.drawPath(star)

        # Delicate 4-wing geometric butterfly oculus echoing Chaos's crimson iris seal
        painter.setPen(QtGui.QPen(crimson, 0.85))
        painter.setBrush(QtGui.QColor(184, 37, 52, 48))
        for ang_deg, w_len, w_span in ((-42.0, 21.0, 18.0), (-138.0, 21.0, 18.0), (36.0, 14.5, 16.0), (144.0, 14.5, 16.0)):
            a0 = math.radians(ang_deg)
            a1 = math.radians(ang_deg - w_span)
            a2 = math.radians(ang_deg + w_span)
            wing = QtGui.QPainterPath(QtCore.QPointF(0.0, 0.0))
            wing.quadTo(
                QtCore.QPointF(w_len * 0.72 * math.cos(a1), w_len * 0.72 * math.sin(a1)),
                QtCore.QPointF(w_len * math.cos(a0), w_len * math.sin(a0)),
            )
            wing.quadTo(
                QtCore.QPointF(w_len * 0.72 * math.cos(a2), w_len * 0.72 * math.sin(a2)),
                QtCore.QPointF(0.0, 0.0),
            )
            painter.drawPath(wing)
        painter.restore()

        # 3. Chaos's signature fractured crimson halo arc across upper-right
        halo_r = 49.5
        halo_rect = QtCore.QRectF(cx - halo_r, cy - halo_r, halo_r * 2.0, halo_r * 2.0)
        for pen_w, col in ((3.4, QtGui.QColor(200, 42, 58, 72)), (1.55, crimson)):
            painter.setBrush(QtCore.Qt.NoBrush)
            painter.setPen(QtGui.QPen(col, pen_w, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
            painter.drawArc(halo_rect, 18 * 16, 48 * 16)
            painter.drawArc(halo_rect, 78 * 16, 56 * 16)
        # Angular crystalline fracture kink between the two crimson halo arcs
        k_a1, k_mid, k_a2 = math.radians(-68.0), math.radians(-73.0), math.radians(-78.0)
        kink = QtGui.QPainterPath(QtCore.QPointF(cx + halo_r * math.cos(k_a1), cy + halo_r * math.sin(k_a1)))
        kink.lineTo(QtCore.QPointF(cx + (halo_r + 5.0) * math.cos(k_mid), cy + (halo_r + 5.0) * math.sin(k_mid)))
        kink.lineTo(QtCore.QPointF(cx + halo_r * math.cos(k_a2), cy + halo_r * math.sin(k_a2)))
        painter.setPen(QtGui.QPen(crimson, 1.35, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.MiterJoin))
        painter.drawPath(kink)

        # 4. Live sovereign obsidian clock hands + surgical crimson second hand
        now = datetime.now()
        s_deg = now.second * 6.0
        m_deg = now.minute * 6.0 + now.second * 0.1
        h_deg = (now.hour % 12) * 30.0 + now.minute * 0.5

        for shadow_pass in (True, False):
            dx, dy = (2.0, 3.0) if shadow_pass else (0.0, 0.0)
            for deg, length, tail_len, width, col in (
                (h_deg, 24.5, 0.0, 2.2, obsidian),
                (m_deg, 38.0, 0.0, 1.45, obsidian),
                (s_deg, 45.0, 11.0, 0.95, crimson),
            ):
                rad = math.radians(deg - 90.0)
                c = QtGui.QColor(18, 22, 34, 72) if shadow_pass else col
                painter.setPen(QtGui.QPen(c, width, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
                painter.drawLine(
                    QtCore.QPointF(cx + dx - tail_len * math.cos(rad), cy + dy - tail_len * math.sin(rad)),
                    QtCore.QPointF(cx + dx + length * math.cos(rad), cy + dy + length * math.sin(rad)),
                )

        # Frost-alabaster & ruby center oculus
        painter.setBrush(QtGui.QColor("#F4F7FB"))
        painter.setPen(QtGui.QPen(obsidian, 1.25))
        painter.drawEllipse(QtCore.QPointF(cx, cy), 4.0, 4.0)
        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(crimson)
        painter.drawEllipse(QtCore.QPointF(cx, cy), 1.8, 1.8)
        painter.restore()

    def _paint_border(
        self,
        painter: QtGui.QPainter,
        sheet: QtCore.QRectF,
        border_path: QtGui.QPainterPath,
        palette: Palette,
        material: str,
    ) -> None:
        # Outer glazed bevel
        if material == "sovereign":
            edge_grad = QtGui.QLinearGradient(sheet.topLeft(), sheet.bottomRight())
            edge_grad.setColorAt(0.0, QtGui.QColor(252, 254, 255, 250))
            edge_grad.setColorAt(0.34, QtGui.QColor(148, 162, 182, 240))
            edge_grad.setColorAt(0.78, QtGui.QColor(52, 60, 76, 244))
            edge_grad.setColorAt(1.0, QtGui.QColor(30, 35, 46, 248))
            outer_pen = QtGui.QPen(QtGui.QBrush(edge_grad), 1.35)
        elif material == "carbon":
            outer_pen = QtGui.QPen(QtGui.QColor(130, 148, 166, 224), 1.3)
            outer_pen.setStyle(QtCore.Qt.DashLine)
            outer_pen.setDashPattern([5.0, 3.0])
        else:
            edge_grad = QtGui.QLinearGradient(sheet.topLeft(), sheet.bottomRight())
            edge_grad.setColorAt(0.0, QtGui.QColor(255, 247, 230, 245))
            edge_grad.setColorAt(0.36, QtGui.QColor(194, 160, 118, 238))
            edge_grad.setColorAt(1.0, QtGui.QColor(126, 94, 68, 242))
            outer_pen = QtGui.QPen(QtGui.QBrush(edge_grad), 1.3)

        painter.setBrush(QtCore.Qt.NoBrush)
        painter.setPen(outer_pen)
        painter.drawPath(border_path)

        # Top-edge specular glint (+ surgical sovereign crimson arbiter seal bar on top-left)
        if material == "sovereign":
            seal_x1 = sheet.left() + 26.0
            seal_x2 = min(sheet.right() - 48.0, seal_x1 + 28.0)
            if seal_x2 > seal_x1 + 6.0:
                seal_grad = QtGui.QLinearGradient(seal_x1, sheet.top(), seal_x2, sheet.top())
                seal_grad.setColorAt(0.0, QtGui.QColor(158, 30, 44, 210))
                seal_grad.setColorAt(0.5, QtGui.QColor(210, 44, 62, 245))
                seal_grad.setColorAt(1.0, QtGui.QColor(158, 30, 44, 0))
                painter.setPen(QtGui.QPen(QtGui.QBrush(seal_grad), 1.85, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
                painter.drawLine(
                    QtCore.QPointF(seal_x1, sheet.top() + 0.8),
                    QtCore.QPointF(seal_x2, sheet.top() + 0.8),
                )

            glint_x1 = max(sheet.left() + 18.0, seal_x2 + 4.0)
            glint_x2 = sheet.right() - 28.0
            if glint_x2 > glint_x1 + 12.0:
                glint_grad = QtGui.QLinearGradient(glint_x1, sheet.top(), glint_x2, sheet.top())
                glint_grad.setColorAt(0.0, QtGui.QColor(255, 255, 255, 0))
                glint_grad.setColorAt(0.28, QtGui.QColor(255, 255, 255, 240))
                glint_grad.setColorAt(0.76, QtGui.QColor(226, 238, 252, 148))
                glint_grad.setColorAt(1.0, QtGui.QColor(255, 255, 255, 0))
                painter.setPen(QtGui.QPen(QtGui.QBrush(glint_grad), 1.35))
                painter.drawLine(
                    QtCore.QPointF(glint_x1, sheet.top() + 0.8),
                    QtCore.QPointF(glint_x2, sheet.top() + 0.8),
                )

            # Crisp architectural octagonal-chamfered inner frost-slate hairline
            inner = sheet.adjusted(4.5, 4.5, -4.5, -4.5)
            ch = 7.5
            chamfer = QtGui.QPainterPath()
            chamfer.moveTo(inner.left() + ch, inner.top())
            chamfer.lineTo(inner.right() - ch, inner.top())
            chamfer.lineTo(inner.right(), inner.top() + ch)
            chamfer.lineTo(inner.right(), inner.bottom() - ch)
            chamfer.lineTo(inner.right() - ch, inner.bottom())
            chamfer.lineTo(inner.left() + ch, inner.bottom())
            chamfer.lineTo(inner.left(), inner.bottom() - ch)
            chamfer.lineTo(inner.left(), inner.top() + ch)
            chamfer.closeSubpath()
            painter.setPen(QtGui.QPen(QtGui.QColor(92, 106, 128, 76), 0.85))
            painter.drawPath(chamfer)
            return

        if material != "carbon":
            glint_grad = QtGui.QLinearGradient(sheet.left() + 18.0, sheet.top(), sheet.right() - 28.0, sheet.top())
            glint_grad.setColorAt(0.0, QtGui.QColor(255, 251, 240, 0))
            glint_grad.setColorAt(0.30, QtGui.QColor(255, 251, 240, 228))
            glint_grad.setColorAt(0.72, QtGui.QColor(254, 245, 226, 138))
            glint_grad.setColorAt(1.0, QtGui.QColor(255, 251, 240, 0))
            painter.setPen(QtGui.QPen(QtGui.QBrush(glint_grad), 1.35))
            painter.drawLine(
                QtCore.QPointF(sheet.left() + 18.0, sheet.top() + 0.8),
                QtCore.QPointF(sheet.right() - 28.0, sheet.top() + 0.8),
            )

        # Delicate inner glass rim hairline
        inner = sheet.adjusted(4.0, 4.0, -4.0, -4.0)
        inner_col = QtGui.QColor(130, 148, 166, 82) if material == "carbon" else QtGui.QColor(162, 130, 94, 78)
        painter.setPen(QtGui.QPen(inner_col, 0.85))
        painter.drawRoundedRect(inner, 10.5, 10.5)

    def _paint_pendulum(
        self,
        painter: QtGui.QPainter,
        sheet: QtCore.QRectF,
        material: str,
        pendulum_angle: float,
    ) -> None:
        """Slender swinging ornament suspended from the top-left glass rim."""
        if material == "sovereign":
            painter.save()
            painter.translate(sheet.left() + 15.0, sheet.top() + 2.0)
            painter.rotate(max(-26.0, min(26.0, pendulum_angle)))

            # Platinum-obsidian eyelet & slender suspension filament
            painter.setPen(QtGui.QPen(QtGui.QColor("#525E72"), 1.05, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
            painter.setBrush(QtGui.QColor(244, 247, 252, 255))
            painter.drawEllipse(QtCore.QPointF(0.0, 0.0), 2.0, 2.0)
            painter.drawLine(QtCore.QPointF(0.0, 2.0), QtCore.QPointF(0.0, 13.5))

            # Faceted crimson-crystal & frost-silver lance drop
            left_facet = QtGui.QPolygonF([
                QtCore.QPointF(0.0, 12.2),
                QtCore.QPointF(-3.4, 17.6),
                QtCore.QPointF(-2.4, 23.2),
                QtCore.QPointF(0.0, 29.6),
            ])
            right_facet = QtGui.QPolygonF([
                QtCore.QPointF(0.0, 12.2),
                QtCore.QPointF(3.4, 17.6),
                QtCore.QPointF(2.4, 23.2),
                QtCore.QPointF(0.0, 29.6),
            ])
            l_grad = QtGui.QLinearGradient(-3.5, 12.0, 0.0, 29.5)
            l_grad.setColorAt(0.0, QtGui.QColor("#F4F8FD"))
            l_grad.setColorAt(0.45, QtGui.QColor("#D83B4C"))
            l_grad.setColorAt(1.0, QtGui.QColor("#9E1C2A"))

            r_grad = QtGui.QLinearGradient(0.0, 12.0, 3.5, 29.5)
            r_grad.setColorAt(0.0, QtGui.QColor("#B82434"))
            r_grad.setColorAt(0.55, QtGui.QColor("#781622"))
            r_grad.setColorAt(1.0, QtGui.QColor("#231D28"))

            painter.setPen(QtCore.Qt.NoPen)
            painter.setBrush(l_grad)
            painter.drawPolygon(left_facet)
            painter.setBrush(r_grad)
            painter.drawPolygon(right_facet)

            outline = QtGui.QPainterPath()
            outline.moveTo(0.0, 12.2)
            outline.lineTo(3.4, 17.6)
            outline.lineTo(2.4, 23.2)
            outline.lineTo(0.0, 29.6)
            outline.lineTo(-2.4, 23.2)
            outline.lineTo(-3.4, 17.6)
            outline.closeSubpath()
            painter.setBrush(QtCore.Qt.NoBrush)
            painter.setPen(QtGui.QPen(QtGui.QColor("#2C3342"), 0.78, QtCore.Qt.SolidLine, QtCore.Qt.FlatCap, QtCore.Qt.MiterJoin))
            painter.drawPath(outline)

            # Luminous crystalline star core inside the ruby lance
            painter.setPen(QtCore.Qt.NoPen)
            painter.setBrush(QtGui.QColor("#FFF5F6"))
            painter.drawEllipse(QtCore.QPointF(0.0, 18.8), 1.35, 1.35)
            painter.restore()
            return

        carbon = material == "carbon"
        stem_col = QtGui.QColor("#8C9EAE" if carbon else "#B48E58")
        bob_hi = QtGui.QColor("#E3EAF0" if carbon else "#E5C892")
        bob_lo = QtGui.QColor("#8294A6" if carbon else "#946E3C")
        core_col = QtGui.QColor("#4B5B6B" if carbon else "#3E3028")

        painter.save()
        painter.translate(sheet.left() + 15.0, sheet.top() + 2.0)
        painter.rotate(max(-26.0, min(26.0, pendulum_angle)))

        # Anchor eyelet & slender stem
        painter.setPen(QtGui.QPen(stem_col, 1.05, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
        painter.setBrush(QtGui.QColor(246, 236, 220, 255) if not carbon else QtGui.QColor(238, 243, 248, 255))
        painter.drawEllipse(QtCore.QPointF(0.0, 0.0), 2.0, 2.0)
        painter.drawLine(QtCore.QPointF(0.0, 2.0), QtCore.QPointF(0.0, 15.5))

        # Faceted diamond brass pendulum bob
        bob = QtGui.QPainterPath()
        bob.moveTo(0.0, 14.5)
        bob.lineTo(4.4, 20.5)
        bob.lineTo(0.0, 27.5)
        bob.lineTo(-4.4, 20.5)
        bob.closeSubpath()
        grad = QtGui.QLinearGradient(-4.0, 15.0, 4.0, 27.0)
        grad.setColorAt(0.0, bob_hi)
        grad.setColorAt(1.0, bob_lo)
        painter.setBrush(grad)
        painter.setPen(QtGui.QPen(bob_lo.darker(115), 0.8))
        painter.drawPath(bob)

        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(core_col)
        painter.drawEllipse(QtCore.QPointF(0.0, 20.8), 1.6, 1.6)
        painter.restore()
