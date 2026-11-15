from __future__ import annotations

import math
from pathlib import Path
from PySide6 import QtCore, QtGui

from glossa_theme import Palette, get_palette, parse_qcolor


ROOT_DIR = Path(__file__).resolve().parent
PAPER_GRAIN_PATH = ROOT_DIR / "assets" / "ui" / "paper_grain.png"


class LedgerSheetPainter:
    """Procedural vector painter for the Ember Ledger ('余烬手账') speech bubble."""

    MARGIN_LEFT = 14
    MARGIN_RIGHT = 14
    MARGIN_TOP = 18
    MARGIN_BOTTOM = 16
    RULED_MARGIN_X = 36

    def __init__(self) -> None:
        self._grain_pixmap: QtGui.QPixmap | None = None
        if PAPER_GRAIN_PATH.exists():
            pm = QtGui.QPixmap(str(PAPER_GRAIN_PATH))
            if not pm.isNull():
                self._grain_pixmap = pm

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
        tip_y = min(sheet.bottom() - 18.0, sheet.top() + max(34.0, sheet.height() * 0.68))
        if side == "right":
            # Bubble sits to the right of Glossa -> tail points left toward Glossa
            return QtCore.QPointF(sheet.left() - 11.0, tip_y)
        # Bubble sits to the left of Glossa -> tail points right toward Glossa
        return QtCore.QPointF(sheet.right() + 11.0, tip_y)

    def build_border_path(self, sheet: QtCore.QRectF) -> QtGui.QPainterPath:
        r = 12.0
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
        scroll_offset: int = 0,
        line_spacing: int = 24,
        text_top_offset: int = 28,
        generating: bool = False,
        spark_phase: float = 0.0,
        tassel_angle: float = 0.0,
        unread_butterfly: bool = False,
        butterfly_phase: float = 0.0,
        has_overflow_below: bool = False,
    ) -> None:
        palette = get_palette(material)
        sheet = self.sheet_rect(widget_rect, side)
        border_path = self.build_border_path(sheet)

        painter.save()
        painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
        painter.setRenderHint(QtGui.QPainter.SmoothPixmapTransform, True)

        # L0: Ambient diffused warm shadow
        self._paint_shadow(painter, sheet, palette, material)

        # L6 (under-fill part): Flame-shaped speech tail
        self._paint_tail(painter, sheet, widget_rect, side, palette, material)

        # L1: Paper base fill + material effects + grain texture
        self._paint_paper_base(painter, sheet, border_path, palette, material)

        # L2: Ruled ledger horizontal lines + left red margin line
        self._paint_ruled_lines(
            painter,
            sheet,
            border_path,
            palette,
            material=material,
            scroll_offset=scroll_offset,
            line_spacing=max(18, line_spacing),
            text_top_offset=text_top_offset,
        )

        # L3: Hand-crafted ember border + inner hairline
        self._paint_border(painter, sheet, border_path, palette, material)

        # L4: Streaming fuse spark along border when generating
        if generating and material != "carbon":
            self._paint_fuse_spark(painter, border_path, spark_phase)

        # L5: Ornaments (top clip + hat emblem, plum tassel, ember butterfly, bottom cloud/overflow)
        self._paint_top_clip(painter, sheet, palette, material)
        self._paint_tassel(painter, sheet, palette, material, tassel_angle)
        self._paint_butterfly(painter, sheet, palette, material, unread_butterfly, butterfly_phase)
        self._paint_bottom_ornament(painter, sheet, palette, material, has_overflow_below)

        painter.restore()

    def _paint_shadow(
        self,
        painter: QtGui.QPainter,
        sheet: QtCore.QRectF,
        palette: Palette,
        material: str,
    ) -> None:
        for i, (dy, spread, alpha) in enumerate(((5.0, 4.0, 26), (2.5, 1.5, 42))):
            shadow_rect = sheet.adjusted(-spread, dy - spread * 0.4, spread, dy + spread)
            if material == "lamplit" and i == 0:
                color = QtGui.QColor(242, 100, 48, 34)
            elif material == "carbon":
                color = QtGui.QColor(35, 44, 54, alpha - 8)
            else:
                color = QtGui.QColor(68, 40, 22, alpha)
            painter.setPen(QtCore.Qt.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(shadow_rect, 14.0, 14.0)

    def _paint_tail(
        self,
        painter: QtGui.QPainter,
        sheet: QtCore.QRectF,
        widget_rect: QtCore.QRect,
        side: str,
        palette: Palette,
        material: str,
    ) -> None:
        tip = self.tail_tip_point(widget_rect, side)
        base_y = tip.y()
        tail = QtGui.QPainterPath()
        if side == "right":
            x0 = sheet.left() + 1.5
            tail.moveTo(x0, base_y - 10.0)
            tail.cubicTo(
                x0 - 5.0,
                base_y - 8.0,
                tip.x() + 2.0,
                tip.y() - 3.0,
                tip.x(),
                tip.y(),
            )
            tail.cubicTo(
                tip.x() + 3.0,
                tip.y() + 5.0,
                x0 - 4.0,
                base_y + 7.0,
                x0,
                base_y + 9.0,
            )
        else:
            x0 = sheet.right() - 1.5
            tail.moveTo(x0, base_y - 10.0)
            tail.cubicTo(
                x0 + 5.0,
                base_y - 8.0,
                tip.x() - 2.0,
                tip.y() - 3.0,
                tip.x(),
                tip.y(),
            )
            tail.cubicTo(
                tip.x() - 3.0,
                tip.y() + 5.0,
                x0 + 4.0,
                base_y + 7.0,
                x0,
                base_y + 9.0,
            )
        tail.closeSubpath()

        base_color = parse_qcolor(palette.base)
        border_color = parse_qcolor(palette.border_strong if material == "lamplit" else palette.border)
        pen = QtGui.QPen(border_color, 1.4)
        if material == "carbon":
            pen.setStyle(QtCore.Qt.DashLine)
        painter.setBrush(base_color)
        painter.setPen(pen)
        painter.drawPath(tail)

    def _paint_paper_base(
        self,
        painter: QtGui.QPainter,
        sheet: QtCore.QRectF,
        border_path: QtGui.QPainterPath,
        palette: Palette,
        material: str,
    ) -> None:
        painter.save()
        painter.setClipPath(border_path)

        # Warm vertical paper gradient
        grad = QtGui.QLinearGradient(sheet.topLeft(), sheet.bottomLeft())
        base_col = parse_qcolor(palette.base)
        elev_col = parse_qcolor(palette.elevated)
        sunken_col = parse_qcolor(palette.sunken)
        grad.setColorAt(0.0, elev_col)
        grad.setColorAt(0.75, base_col)
        grad.setColorAt(1.0, sunken_col)
        painter.fillRect(sheet, grad)

        if material == "lamplit":
            # Radial hearth glow from bottom-right + warm vignette around edges
            glow = QtGui.QRadialGradient(
                QtCore.QPointF(sheet.center().x(), sheet.bottom() - 12.0),
                max(sheet.width(), sheet.height()) * 0.75,
            )
            glow.setColorAt(0.0, QtGui.QColor(242, 100, 48, 36))
            glow.setColorAt(0.55, QtGui.QColor(217, 130, 43, 18))
            glow.setColorAt(1.0, QtGui.QColor(115, 65, 28, 28))
            painter.fillRect(sheet, glow)

        if self._grain_pixmap is not None:
            painter.setOpacity(0.32 if material != "carbon" else 0.18)
            painter.drawTiledPixmap(sheet.toRect(), self._grain_pixmap)
            painter.setOpacity(1.0)

        if material == "carbon":
            # Diagonal carbon-copy watermark
            painter.save()
            painter.translate(sheet.center())
            painter.rotate(-14.0)
            wm_font = QtGui.QFont("Microsoft YaHei", 13, QtGui.QFont.Bold)
            painter.setFont(wm_font)
            painter.setPen(QtGui.QColor(74, 85, 104, 34))
            wm_rect = QtCore.QRectF(-140.0, -24.0, 280.0, 48.0)
            painter.drawText(wm_rect, QtCore.Qt.AlignCenter, "临时 · 不留档")
            painter.restore()

        painter.restore()

    def _paint_ruled_lines(
        self,
        painter: QtGui.QPainter,
        sheet: QtCore.QRectF,
        border_path: QtGui.QPainterPath,
        palette: Palette,
        *,
        material: str,
        scroll_offset: int,
        line_spacing: int,
        text_top_offset: int,
    ) -> None:
        painter.save()
        painter.setClipPath(border_path)

        # Horizontal ruled lines scrolling with the text
        ruled_color = parse_qcolor(palette.ruled)
        painter.setPen(QtGui.QPen(ruled_color, 1.0))

        first_y = sheet.top() + text_top_offset + line_spacing - (scroll_offset % line_spacing)
        y = first_y
        left_x = sheet.left() + 12.0
        right_x = sheet.right() - 12.0
        while y < sheet.bottom() - 12.0:
            if y > sheet.top() + 18.0:
                painter.drawLine(QtCore.QPointF(left_x, y), QtCore.QPointF(right_x, y))
            y += line_spacing

        # Left margin vertical double red/slate line
        margin_x = sheet.left() + 24.0
        if material == "carbon":
            margin_col = QtGui.QColor(100, 116, 139, 55)
        else:
            margin_col = QtGui.QColor(184, 58, 46, 52)
        painter.setPen(QtGui.QPen(margin_col, 1.0))
        painter.drawLine(
            QtCore.QPointF(margin_x, sheet.top() + 10.0),
            QtCore.QPointF(margin_x, sheet.bottom() - 10.0),
        )
        painter.drawLine(
            QtCore.QPointF(margin_x + 2.5, sheet.top() + 10.0),
            QtCore.QPointF(margin_x + 2.5, sheet.bottom() - 10.0),
        )

        painter.restore()

    def _paint_border(
        self,
        painter: QtGui.QPainter,
        sheet: QtCore.QRectF,
        border_path: QtGui.QPainterPath,
        palette: Palette,
        material: str,
    ) -> None:
        # Outer stroke
        if material == "lamplit":
            outer_col = QtGui.QColor(217, 110, 43, 185)
            outer_width = 1.6
        elif material == "carbon":
            outer_col = parse_qcolor(palette.border_strong)
            outer_width = 1.4
        else:
            outer_col = parse_qcolor(palette.border_strong)
            outer_width = 1.4

        pen = QtGui.QPen(outer_col, outer_width)
        if material == "carbon":
            pen.setStyle(QtCore.Qt.DashLine)
            pen.setDashPattern([5.0, 3.0])
        painter.setBrush(QtCore.Qt.NoBrush)
        painter.setPen(pen)
        painter.drawPath(border_path)

        # Inner subtle frame hairline + corner ticks
        inner = sheet.adjusted(3.0, 3.0, -3.0, -3.0)
        inner_col = parse_qcolor(palette.border)
        painter.setPen(QtGui.QPen(inner_col, 0.8))
        painter.drawRoundedRect(inner, 9.5, 9.5)

    def _paint_fuse_spark(
        self,
        painter: QtGui.QPainter,
        border_path: QtGui.QPainterPath,
        spark_phase: float,
    ) -> None:
        t = spark_phase % 1.0
        pt = border_path.pointAtPercent(t)
        trail_t = (t - 0.035) % 1.0
        trail_pt = border_path.pointAtPercent(trail_t)

        painter.save()
        # Trail glow
        trail_pen = QtGui.QPen(QtGui.QColor(242, 100, 48, 150), 2.6, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap)
        painter.setPen(trail_pen)
        painter.drawLine(trail_pt, pt)

        # Spark radial glow
        radial = QtGui.QRadialGradient(pt, 9.0)
        radial.setColorAt(0.0, QtGui.QColor(255, 240, 200, 245))
        radial.setColorAt(0.45, QtGui.QColor(242, 100, 48, 195))
        radial.setColorAt(1.0, QtGui.QColor(242, 100, 48, 0))
        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(radial)
        painter.drawEllipse(pt, 9.0, 9.0)
        painter.restore()

    def _paint_top_clip(
        self,
        painter: QtGui.QPainter,
        sheet: QtCore.QRectF,
        palette: Palette,
        material: str,
    ) -> None:
        cx = sheet.center().x()
        top_y = sheet.top()

        painter.save()
        clip_rect = QtCore.QRectF(cx - 26.0, top_y - 6.0, 52.0, 12.0)
        if material == "carbon":
            clip_fill = QtGui.QColor(100, 116, 139, 220)
            clip_stroke = QtGui.QColor(51, 65, 85, 240)
        else:
            clip_fill = QtGui.QColor(122, 46, 77, 235)  # hatPlum
            clip_stroke = QtGui.QColor(184, 135, 70, 235)  # brass trim

        painter.setBrush(clip_fill)
        painter.setPen(QtGui.QPen(clip_stroke, 1.1))
        painter.drawRoundedRect(clip_rect, 5.0, 5.0)

        # Mini witch hat silhouette in the clip center
        hat = QtGui.QPainterPath()
        hat.moveTo(cx - 7.0, top_y + 2.5)
        hat.lineTo(cx + 7.0, top_y + 2.5)
        hat.lineTo(cx + 3.5, top_y + 1.0)
        hat.lineTo(cx + 1.2, top_y - 4.2)
        hat.lineTo(cx - 2.5, top_y + 1.0)
        hat.closeSubpath()
        painter.setBrush(QtGui.QColor(250, 245, 238, 235))
        painter.setPen(QtCore.Qt.NoPen)
        painter.drawPath(hat)
        painter.restore()

    def _paint_tassel(
        self,
        painter: QtGui.QPainter,
        sheet: QtCore.QRectF,
        palette: Palette,
        material: str,
        tassel_angle: float,
    ) -> None:
        anchor = QtCore.QPointF(sheet.left() + 18.0, sheet.top() + 2.0)
        painter.save()
        painter.translate(anchor)
        painter.rotate(max(-28.0, min(28.0, tassel_angle)))

        cord_color = QtGui.QColor(100, 116, 139, 190) if material == "carbon" else QtGui.QColor(122, 46, 77, 215)
        gold_color = QtGui.QColor(148, 163, 184, 210) if material == "carbon" else QtGui.QColor(217, 130, 43, 225)

        painter.setPen(QtGui.QPen(cord_color, 1.4))
        painter.drawLine(QtCore.QPointF(0.0, 0.0), QtCore.QPointF(0.0, 13.0))

        # Plum blossom knot bead
        painter.setBrush(gold_color)
        painter.setPen(QtGui.QPen(cord_color, 1.0))
        painter.drawEllipse(QtCore.QPointF(0.0, 14.0), 3.2, 3.2)

        # Tassel threads
        painter.setPen(QtGui.QPen(cord_color, 1.1))
        painter.drawLine(QtCore.QPointF(-1.5, 17.0), QtCore.QPointF(-2.5, 24.0))
        painter.drawLine(QtCore.QPointF(0.0, 17.0), QtCore.QPointF(0.0, 25.0))
        painter.drawLine(QtCore.QPointF(1.5, 17.0), QtCore.QPointF(2.5, 24.0))
        painter.restore()

    def _paint_butterfly(
        self,
        painter: QtGui.QPainter,
        sheet: QtCore.QRectF,
        palette: Palette,
        material: str,
        unread: bool,
        phase: float,
    ) -> None:
        if material == "carbon":
            return
        pos = QtCore.QPointF(sheet.right() - 18.0, sheet.top() + 6.0)
        wing_span = 5.5 + (1.8 * math.sin(phase * math.tau) if unread else 0.0)

        painter.save()
        painter.translate(pos)
        painter.rotate(-12.0)

        wing_color = (
            QtGui.QColor(242, 100, 48, 225)
            if unread
            else QtGui.QColor(196, 81, 45, 145)
        )
        painter.setBrush(wing_color)
        painter.setPen(QtGui.QPen(QtGui.QColor(122, 46, 77, 160), 0.8))

        left_wing = QtGui.QPainterPath()
        left_wing.moveTo(0.0, 0.0)
        left_wing.cubicTo(-wing_span, -5.0, -wing_span - 2.0, 2.0, 0.0, 3.5)
        painter.drawPath(left_wing)

        right_wing = QtGui.QPainterPath()
        right_wing.moveTo(0.0, 0.0)
        right_wing.cubicTo(wing_span, -5.0, wing_span + 2.0, 2.0, 0.0, 3.5)
        painter.drawPath(right_wing)
        painter.restore()

    def _paint_bottom_ornament(
        self,
        painter: QtGui.QPainter,
        sheet: QtCore.QRectF,
        palette: Palette,
        material: str,
        has_overflow_below: bool,
    ) -> None:
        painter.save()
        if has_overflow_below:
            pill_rect = QtCore.QRectF(sheet.right() - 62.0, sheet.bottom() - 22.0, 50.0, 17.0)
            painter.setBrush(QtGui.QColor(196, 81, 45, 215))
            painter.setPen(QtCore.Qt.NoPen)
            painter.drawRoundedRect(pill_rect, 8.0, 8.0)
            font = QtGui.QFont("Microsoft YaHei", 8, QtGui.QFont.Bold)
            painter.setFont(font)
            painter.setPen(QtGui.QColor(255, 249, 242))
            painter.drawText(pill_rect, QtCore.Qt.AlignCenter, "翻页 ↓")
        else:
            # Subtle auspicious cloud flourish in bottom-right corner
            c_x = sheet.right() - 24.0
            c_y = sheet.bottom() - 10.0
            cloud = QtGui.QPainterPath()
            cloud.moveTo(c_x - 10.0, c_y)
            cloud.cubicTo(c_x - 6.0, c_y - 4.0, c_x - 1.0, c_y - 4.0, c_x + 2.0, c_y - 1.0)
            cloud.cubicTo(c_x + 5.0, c_y - 3.0, c_x + 9.0, c_y - 2.0, c_x + 10.0, c_y + 1.0)
            painter.setPen(QtGui.QPen(parse_qcolor(palette.border_strong), 1.0))
            painter.setBrush(QtCore.Qt.NoBrush)
            painter.setOpacity(0.45)
            painter.drawPath(cloud)
        painter.restore()
