from __future__ import annotations

import math
import random
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSettings, QSignalBlocker, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QAbstractTextDocumentLayout,
    QColor,
    QCursor,
    QDesktopServices,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDropEvent,
    QFont,
    QFontMetrics,
    QImage,
    QKeyEvent,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
    QTextCursor,
    QTextDocument,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QBoxLayout,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QTextBrowser,
    QTextEdit,
    QToolTip,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from attachments import ClipboardImage
from chat_modes import DEFAULT_EFFORT, MODE_EFFORTS, MODE_LABELS, normalize_mode
from data_paths import resolve_data_dir
from glossa_effort import EffortSlider, TAKEOVER_PRESETS
from glossa_motion import animations_enabled
from glossa_paint import build_gear_path
from glossa_theme import (
    evidence_color,
    get_palette,
    parse_qcolor,
    qss,
    rich_text_style,
)
from rich_text import CodeCopyLinks, RichTextStyle, looks_rich, prepare, render_html, render_into


# Glossa's answers in the history page use the same Markdown/TeX rendering as
# the speech bubble, styled for the warm parchment focus panel.
HISTORY_RICH_STYLE: RichTextStyle = rich_text_style(
    "daylight",
    pixel_size=12,
    center=False,
    max_image_width=380.0,
)
# Parameter count inside an Ollama model name: "qwen3:32b" -> 32, "...:27b-q3_K" -> 27,
# "qwen2.5:1.5b" -> 1.5.  The lookbehind stops a match from starting inside a
# number ("27b" is never read as "7b", "3.8" never as "8"); the lookahead rejects
# words that merely start with b after a digit.
_MODEL_SIZE_PATTERN = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*b(?![a-z])", re.IGNORECASE)


def model_size_label(model_name: str) -> str:
    match = _MODEL_SIZE_PATTERN.search(model_name or "")
    return f"{match.group(1)}B" if match else ""


class ReasoningControl(QFrame):
    preset_changed = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("reasoningControl")
        self.settings = QSettings(str(resolve_data_dir() / "desktop.ini"), QSettings.IniFormat)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.slider = EffortSlider(self)
        layout.addWidget(self.slider)
        self.setFocusProxy(self.slider)
        self.set_mode("normal")
        self.slider.valueChanged.connect(self._changed)

    def set_mode(self, mode):
        self.mode = normalize_mode(mode)
        size = (174, 46) if self.mode == "takeover" else (158, 40)
        self.setFixedSize(*size)
        levels = MODE_EFFORTS[self.mode]
        default = DEFAULT_EFFORT[self.mode]
        value = self.settings.value("effort/" + self.mode, default)
        index = levels.index(value if value in levels else default)
        count = len(levels)
        if self.mode == "takeover":
            variant = self.settings.value("takeover/model_variant", "sol")
            preset = (variant, levels[index])
            index = TAKEOVER_PRESETS.index(preset) if preset in TAKEOVER_PRESETS else 0
            count = len(TAKEOVER_PRESETS)
        with QSignalBlocker(self.slider):
            self.slider.setRange(0, count - 1)
            self.slider.setValue(index)
        self.slider.sync_mode(self.mode)
        self._update_description()

    @property
    def effort(self):
        if self.mode == "takeover":
            return TAKEOVER_PRESETS[self.slider.value()][1]
        return MODE_EFFORTS[self.mode][self.slider.value()]

    @property
    def model_variant(self):
        return TAKEOVER_PRESETS[self.slider.value()][0] if self.mode == "takeover" else None

    def _changed(self):
        if self.mode == "takeover":
            self.settings.setValue("takeover/model_variant", self.model_variant)
        self.settings.setValue("effort/" + self.mode, self.effort)
        self.settings.sync()
        self._update_description()
        self.preset_changed.emit()

    def _update_description(self):
        labels = [self.slider.stop_label(i) for i in range(self.slider.maximum() + 1)]
        position = self.slider.value() + 1
        self.slider.setAccessibleName("模型与思考强度" if self.mode == "takeover" else "思考强度")
        self.slider.setToolTip(f"{MODE_LABELS[self.mode]} · {labels[position - 1]}（{position}/{len(labels)}）")
        self.slider.setAccessibleDescription(
            f"{self.slider.toolTip()}。从左到右为{'、'.join(labels)}。"
            "使用左右方向键调节，下次发送生效。")

    def apply_material(self, material):
        self.slider.carbon = material == "carbon"
        self.slider.update()


class BookmarkChipButton(QPushButton):
    """Quiet borderless single-line file/source button (no distracting colored bars)."""

    def __init__(self, text: str, parent: QWidget | None = None, *, kind: str = ""):
        super().__init__(text, parent)
        self._ribbon_color = QColor(evidence_color(kind))
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)


class AttachIconButton(QPushButton):
    """Quiet frosted hairline attachment plus button."""

    def __init__(self, text: str = "＋", parent: QWidget | None = None):
        super().__init__(text, parent)
        self._material = "daylight"
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_material(self, material: str) -> None:
        self._material = material or "daylight"
        self.update()

    def paintEvent(self, _event) -> None:
        p = get_palette(self._material)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(2.0, 2.0, -2.0, -2.0)
        hovered = self.underMouse() and self.isEnabled()

        if hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            wash = (
                QColor(255, 255, 255, 150)
                if self._material == "sovereign"
                else (QColor(255, 255, 255, 115) if self._material == "carbon" else QColor(255, 248, 232, 128))
            )
            painter.setBrush(wash)
            painter.drawEllipse(rect)

        cx, cy = rect.center().x(), rect.center().y()
        fg = parse_qcolor(p.ink if hovered else p.ink_muted)
        if not self.isEnabled():
            fg.setAlpha(96)
        painter.setPen(QPen(fg, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        arm = 4.8
        painter.drawLine(QPointF(cx - arm, cy), QPointF(cx + arm, cy))
        painter.drawLine(QPointF(cx, cy - arm), QPointF(cx, cy + arm))
        painter.end()


class StrataButton(QPushButton):
    def __init__(self, parent):
        super().__init__(parent)
        self._material = "daylight"
        self.setObjectName("strataButton")
        self.setAccessibleName("Strata 高速处理")
        self.setToolTip("启动 Strata 高速处理")
        self.setCheckable(True)
        self.setFixedSize(26, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hide()

    def set_material(self, material: str) -> None:
        self._material = material or "daylight"
        self.update()

    def paintEvent(self, _event) -> None:
        p = get_palette(self._material)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(0.5, 0.5)
        active = self.isChecked()
        painter.setPen(QPen(parse_qcolor(p.brass if self.hasFocus() else p.ink_muted), 1)
                       if self.hasFocus() or self.underMouse() else Qt.PenStyle.NoPen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(1, 1, 23, 23), 7, 7)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(parse_qcolor("#ab6b19" if active else p.ink_muted))
        painter.drawPolygon(QPolygonF([QPointF(x, y) for x, y in
                            ((15, 3.5), (6, 14), (11.5, 14), (10, 21.5), (19, 10.5), (13.5, 10.5))]))


class ClockHandSendButton(QPushButton):
    """Quiet ink-charcoal chronometer send circle with champagne rim and watch-hand arrow."""

    def __init__(self, text: str = "↑", parent: QWidget | None = None):
        super().__init__(text, parent)
        self._material = "daylight"
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_material(self, material: str) -> None:
        self._material = material or "daylight"
        self.update()

    def paintEvent(self, _event) -> None:
        p = get_palette(self._material)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        enabled = self.isEnabled()
        hovered = self.underMouse() and enabled
        carbon = self._material == "carbon"
        sovereign = self._material == "sovereign"

        if enabled:
            if sovereign:
                base_col = QColor("#10131A" if hovered else "#1A1E28")
                ring_col = QColor("#DF384A" if hovered else "#C02535")
                arrow_col = QColor("#F7FAFD")
            else:
                base_col = parse_qcolor(p.ember_hover if hovered else p.ember)
                ring_col = parse_qcolor(p.brass_light if hovered else p.brass)
                ring_col.setAlpha(225 if hovered else 190)
                arrow_col = parse_qcolor(p.on_ember)
        elif sovereign:
            base_col = QColor(210, 219, 230, 255)
            ring_col = QColor(122, 136, 156, 218)
            arrow_col = QColor(62, 72, 88, 215)
        elif carbon:
            base_col = QColor(198, 210, 222, 255)
            ring_col = QColor(138, 156, 174, 210)
            arrow_col = QColor(78, 92, 108, 210)
        else:
            base_col = QColor(218, 203, 183, 255)
            ring_col = QColor(168, 138, 102, 208)
            arrow_col = QColor(102, 80, 60, 215)

        painter.setPen(QPen(ring_col, 1.25 if (sovereign and enabled) else 1.15))
        painter.setBrush(base_col)
        painter.drawEllipse(rect)

        cx, cy = rect.center().x(), rect.center().y()
        painter.setPen(QPen(arrow_col, 1.65, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawLine(QPointF(cx, cy + 4.8), QPointF(cx, cy - 4.2))
        spade = QPolygonF([
            QPointF(cx, cy - 5.4),
            QPointF(cx + 3.4, cy - 0.8),
            QPointF(cx, cy - 1.9),
            QPointF(cx - 3.4, cy - 0.8),
        ])
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(arrow_col)
        painter.drawPolygon(spade)
        painter.end()


class LedgerPillButton(QPushButton):
    """Quiet borderless ghost text action (low visual weight until hovered)."""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self._material = "daylight"
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_material(self, material: str) -> None:
        self._material = material or "daylight"
        self.update()

    def sizeHint(self) -> QSize:
        font = self.font()
        font.setPixelSize(11)
        fm = QFontMetrics(font)
        w = fm.horizontalAdvance(self.text()) + 14
        return QSize(max(44, w), 22)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, _event) -> None:
        p = get_palette(self._material)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.6, 0.6, -0.6, -0.6)
        enabled = self.isEnabled()
        hovered = self.underMouse() and enabled

        if hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            wash = (
                QColor(255, 255, 255, 152)
                if self._material == "sovereign"
                else (QColor(255, 255, 255, 118) if self._material == "carbon" else QColor(255, 248, 232, 132))
            )
            painter.setBrush(wash)
            painter.drawRoundedRect(rect, 6.0, 6.0)

        fg = parse_qcolor(p.ink if hovered else p.ink_muted)
        if not enabled:
            fg.setAlpha(105)
        painter.setPen(fg)
        font = self.font()
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.Normal)
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.text())
        painter.end()


class PaperPlaneButton(QPushButton):
    """Quiet frosted glass droplet to jump back to the latest line."""

    def __init__(self, parent):
        super().__init__(parent)
        self._material = "daylight"
        self.setAccessibleName("回到最新")
        self.setToolTip("回到最新")
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAutoDefault(False)
        self.setFixedSize(30, 20)

    def set_material(self, material):
        self._material = material
        self.update()

    def paintEvent(self, _event):
        palette = get_palette(self._material)
        carbon = self._material == "carbon"
        sovereign = self._material == "sovereign"
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(0, 0, 0, 1))
        lit = self.underMouse() or self.hasFocus()
        if self.isDown():
            p.translate(0, 1)

        pill = QRectF(2.0, 1.5, self.width() - 4.0, self.height() - 3.0)
        fill = (
            QColor(243, 246, 251, 255)
            if sovereign
            else (QColor(232, 238, 244, 255) if carbon else QColor(246, 236, 218, 255))
        )
        if lit:
            fill = fill.lighter(103)
        rim = (
            (QColor(184, 37, 52, 235) if lit else QColor(90, 104, 126, 225))
            if sovereign
            else (QColor(136, 154, 172, 225) if carbon else QColor(178, 144, 102, 225))
        )
        p.setBrush(fill)
        p.setPen(QPen(rim, 1.0))
        p.drawRoundedRect(pill, 8.5, 8.5)

        cx, cy = pill.center().x(), pill.center().y()
        fg = parse_qcolor(palette.ink if lit else palette.ink_muted)
        p.setPen(QPen(fg, 1.35, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawLine(QPointF(cx, cy - 3.4), QPointF(cx, cy + 3.2))
        p.drawLine(QPointF(cx - 2.8, cy + 0.6), QPointF(cx, cy + 3.4))
        p.drawLine(QPointF(cx + 2.8, cy + 0.6), QPointF(cx, cy + 3.4))
        p.end()


class AnswerGearButton(LedgerPillButton):
    """Pure precision brass gear collapse button: collapses bubble, then collapses dialog."""

    def __init__(self, parent):
        super().__init__("收起气泡", parent)
        self.collapsed = False
        self._gear_open = build_gear_path(0.0, 0.0, 10, 9.6, 7.4, r_hub=3.6)
        self._gear_mini = build_gear_path(0.0, 0.0, 10, 7.8, 6.0, r_hub=2.9)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setToolTip("收起气泡")
        self.setAccessibleName("收起气泡")

    def set_collapsed(self, collapsed):
        if self.collapsed == collapsed:
            return
        self.collapsed = collapsed
        label = "收起对话框" if collapsed else "收起气泡"
        self.setText(label)
        self.setAccessibleName(label)
        self.setToolTip(label)
        self.updateGeometry()
        self.update()

    def sizeHint(self):
        return QSize(24, 22) if self.collapsed else QSize(28, 26)

    def paintEvent(self, event):
        carbon = self._material == "carbon"
        sovereign = self._material == "sovereign"
        lit = self.underMouse() or self.hasFocus()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(0, 0, 0, 1))

        cx = self.width() / 2.0
        cy = self.height() / 2.0 + (0.8 if self.isDown() else 0.0)
        halo_r = 9.5 if self.collapsed else 11.4

        # Solid opaque glazed porcelain halo disk
        if sovereign:
            halo_fill = QColor(248, 250, 254, 255) if lit else QColor(242, 246, 251, 255)
            halo_rim = QColor(184, 37, 52, 238) if lit else QColor(88, 100, 122, 232)
        elif carbon:
            halo_fill = QColor(238, 244, 250, 255) if lit else QColor(230, 237, 244, 255)
            halo_rim = QColor(136, 154, 172, 232)
        else:
            halo_fill = QColor(251, 243, 229, 255) if lit else QColor(245, 234, 216, 255)
            halo_rim = QColor(178, 144, 102, 235)
        p.setBrush(halo_fill)
        p.setPen(QPen(halo_rim, 1.0))
        p.drawEllipse(QPointF(cx, cy), halo_r, halo_r)

        if sovereign:
            hi = QColor("#E4ECF6")
            mid = QColor("#7E8FA8")
            lo = QColor("#2D3444")
        else:
            hi = QColor("#CFD9E3" if carbon else "#E5C68E")
            mid = QColor("#97A8B8" if carbon else "#BA9154")
            lo = QColor("#6C7E90" if carbon else "#825E31")
        if lit:
            hi = hi.lighter(108)
            mid = mid.lighter(106)

        p.save()
        p.translate(cx, cy)
        p.rotate(36.0 if lit else (18.0 if self.collapsed else 0.0))
        grad = QLinearGradient(-9.0, -9.0, 9.0, 9.0)
        grad.setColorAt(0.0, hi)
        grad.setColorAt(0.55, mid)
        grad.setColorAt(1.0, lo)
        p.setBrush(grad)
        p.setPen(QPen(lo.darker(114), 0.65, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(self._gear_mini if self.collapsed else self._gear_open)

        hub_r = 1.4 if self.collapsed else 1.65
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#B82534" if sovereign else ("#3E4A56" if carbon else "#3B2E26")))
        p.drawEllipse(QPointF(0.0, 0.0), hub_r, hub_r)
        p.restore()
        p.end()


class ExpandStarButton(LedgerPillButton):
    """Pure geometric faceted 8-point astrolabe star: expands collapsed bubble, then opens full reader."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__("展开全文", parent)
        self.expand_bubble_mode = False
        self.setFocusPolicy(Qt.StrongFocus)
        self.setToolTip("展开全文")
        self.setAccessibleName("展开全文")

    def set_expand_bubble_mode(self, expand_bubble: bool) -> None:
        target = bool(expand_bubble)
        if self.expand_bubble_mode == target:
            return
        self.expand_bubble_mode = target
        label = "展开气泡" if target else "展开全文"
        self.setText(label)
        self.setAccessibleName(label)
        self.setToolTip(label)
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(24, 22)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, _event) -> None:
        carbon = self._material == "carbon"
        sovereign = self._material == "sovereign"
        enabled = self.isEnabled()
        lit = enabled and (self.underMouse() or self.hasFocus())
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.fillRect(self.rect(), QColor(0, 0, 0, 1))
        if not enabled:
            p.setOpacity(0.45)

        cx = self.width() / 2.0
        cy = self.height() / 2.0 + (0.7 if self.isDown() else 0.0)

        if lit:
            p.setPen(Qt.NoPen)
            halo = (
                QColor(250, 253, 255, 220)
                if sovereign
                else (QColor(246, 250, 254, 195) if carbon else QColor(253, 247, 236, 210))
            )
            p.setBrush(halo)
            p.drawEllipse(QPointF(cx, cy), 10.2, 10.2)

        p.save()
        p.translate(cx, cy)
        if lit:
            p.scale(1.06, 1.06)

        if sovereign:
            ring_col = QColor("#B82534")
            diag_col = QColor("#4C586E")
            facet_hi = QColor("#F4F8FD")
            facet_lo = QColor("#3A4458")
            outline = QColor("#171B24")
            core_fill = QColor("#FFF7F8")
            core_outline = QColor("#B82534")
        else:
            ring_col = QColor("#7E92A6" if carbon else "#AA8450")
            diag_col = QColor("#8296AA" if carbon else "#9D7744")
            facet_hi = QColor("#E4EDF5" if carbon else "#EED39C")
            facet_lo = QColor("#788EA4" if carbon else "#9E743D")
            outline = QColor("#445566" if carbon else "#594027")
            core_fill = QColor("#EEF3F8" if carbon else "#F7EFE1")
            core_outline = outline
        if lit:
            ring_col = ring_col.lighter(112)
            diag_col = diag_col.lighter(110)
            facet_hi = facet_hi.lighter(107)
            facet_lo = facet_lo.lighter(108)
            outline = outline.darker(112)

        # 1. Delicate celestial orbital ring (pierced by cardinal star tips)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(ring_col, 0.72))
        p.drawEllipse(QPointF(0.0, 0.0), 5.8, 5.8)

        # 2. Secondary 4-point diagonal star (45°, 135°, 225°, 315°) kissing the inner orbit
        r_diag = 5.55
        r_dw = 1.22
        diag_path = QPainterPath()
        for k in range(4):
            a_tip = math.radians(45.0 + k * 90.0)
            a_w1 = math.radians(k * 90.0)
            a_w2 = math.radians((k + 1) * 90.0)
            pt_w1 = QPointF(r_dw * math.cos(a_w1), r_dw * math.sin(a_w1))
            pt_tip = QPointF(r_diag * math.cos(a_tip), r_diag * math.sin(a_tip))
            pt_w2 = QPointF(r_dw * math.cos(a_w2), r_dw * math.sin(a_w2))
            if k == 0:
                diag_path.moveTo(pt_w1)
            diag_path.lineTo(pt_tip)
            diag_path.lineTo(pt_w2)
        diag_path.closeSubpath()
        p.setPen(Qt.NoPen)
        p.setBrush(diag_col)
        p.drawPath(diag_path)

        # 3. Primary 4-point faceted compass star (cardinal axes, split lit/shadow facets)
        r_out = 9.0
        r_w = 2.05
        center = QPointF(0.0, 0.0)
        star_outline = QPainterPath()
        for k in range(4):
            a_tip = math.radians(-90.0 + k * 90.0)
            a_prev = a_tip - math.radians(45.0)
            a_next = a_tip + math.radians(45.0)
            pt_tip = QPointF(r_out * math.cos(a_tip), r_out * math.sin(a_tip))
            pt_prev = QPointF(r_w * math.cos(a_prev), r_w * math.sin(a_prev))
            pt_next = QPointF(r_w * math.cos(a_next), r_w * math.sin(a_next))

            # Left half-facet (sunlit champagne gold)
            p.setPen(Qt.NoPen)
            p.setBrush(facet_hi)
            p.drawPolygon(QPolygonF([center, pt_prev, pt_tip]))
            # Right half-facet (antique shadowed bronze)
            p.setBrush(facet_lo)
            p.drawPolygon(QPolygonF([center, pt_tip, pt_next]))

            if k == 0:
                star_outline.moveTo(pt_prev)
            star_outline.lineTo(pt_tip)
            star_outline.lineTo(pt_next)
        star_outline.closeSubpath()

        # Laser-crisp geometric hairline contour with mitered needle-sharp vertices
        star_pen = QPen(outline, 0.52, Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin)
        star_pen.setMiterLimit(6.0)
        p.setBrush(Qt.NoBrush)
        p.setPen(star_pen)
        p.drawPath(star_outline)

        # 4. Central hollow diamond jewel
        r_c = 1.48
        diamond = QPolygonF([
            QPointF(0.0, -r_c),
            QPointF(r_c, 0.0),
            QPointF(0.0, r_c),
            QPointF(-r_c, 0.0),
        ])
        core_pen = QPen(core_outline, 0.62 if sovereign else 0.55, Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin)
        core_pen.setMiterLimit(4.0)
        p.setBrush(core_fill)
        p.setPen(core_pen)
        p.drawPolygon(diamond)

        p.restore()
        p.end()


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _lerp_rgb(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(round(_lerp(c1[0], c2[0], t))),
        int(round(_lerp(c1[1], c2[1], t))),
        int(round(_lerp(c1[2], c2[2], t))),
    )


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    if edge1 <= edge0:
        return 1.0 if x >= edge1 else 0.0
    t = max(0.0, min(1.0, (x - edge0) / (edge1 - edge0)))
    return t * t * (3.0 - 2.0 * t)


@dataclass(frozen=True, slots=True)
class SolarLightState:
    """Instantaneous diurnal light-and-shadow geometry for the generating dialog deck."""

    sun_x: float          # 0.0 (left/dawn) .. 1.0 (right/sunset)
    altitude: float       # 0.0 (horizon) .. 1.0 (noon zenith)
    slant: float          # positive = leaning right (morning), negative = leaning left (afternoon)
    day_strength: float   # 1.0 in daylight, smoothly 0.0 at deepest twilight
    dusk_strength: float  # 0.0 at noon, peaks smoothly during twilight dusk
    light_rgb: tuple[int, int, int]
    glow_rgb: tuple[int, int, int]
    shadow_rgb: tuple[int, int, int]
    veil_rgb: tuple[int, int, int]


def compute_solar_state(phase: float, *, carbon: bool = False, sovereign: bool = False) -> SolarLightState:
    """Map continuous cycle phase [0, 1) to C1-continuous sky atmosphere (or Sovereign Rime-Causality sweep)."""
    p = float(phase) % 1.0
    day_end = 0.76

    if sovereign:
        # Serene Sovereign Prismatic Rime Refraction -> Zenith Clarity -> Crimson-Frost Convergence -> Obsidian Calm
        dawn_l, dawn_g, dawn_s = (255, 255, 255), (218, 235, 255), (42, 50, 70)
        noon_l, noon_g, noon_s = (255, 255, 255), (236, 245, 255), (56, 66, 86)
        gold_l, gold_g, gold_s = (255, 246, 248), (236, 186, 198), (44, 38, 58)
        dusk_l, dusk_g, dusk_s = (242, 246, 255), (196, 168, 184), (28, 34, 50)
        veil_rgb = (24, 29, 44)
        twi_l, twi_g = (244, 248, 255), (192, 206, 226)
    elif carbon:
        dawn_l, dawn_g, dawn_s = (242, 249, 255), (186, 212, 240), (76, 94, 118)
        noon_l, noon_g, noon_s = (255, 255, 255), (222, 238, 252), (104, 118, 134)
        gold_l, gold_g, gold_s = (228, 239, 252), (160, 192, 226), (56, 72, 96)
        dusk_l, dusk_g, dusk_s = (206, 224, 244), (138, 168, 204), (42, 56, 78)
        veil_rgb = (44, 58, 78)
        twi_l, twi_g = (222, 236, 250), (168, 194, 222)
    else:
        # Expressive, painterly Dawn (rose-apricot) -> Noon (pure ivory) -> Golden Hour (honey-amber) -> Twilight (velvet plum)
        dawn_l, dawn_g, dawn_s = (255, 226, 198), (246, 186, 148), (118, 78, 86)
        noon_l, noon_g, noon_s = (255, 253, 244), (255, 242, 206), (130, 106, 80)
        gold_l, gold_g, gold_s = (255, 214, 142), (238, 156, 78), (90, 50, 68)
        dusk_l, dusk_g, dusk_s = (244, 174, 122), (210, 120, 88), (64, 38, 62)
        veil_rgb = (66, 40, 66)
        twi_l, twi_g = (242, 234, 222), (198, 178, 162)

    if p < day_end:
        u = p / day_end
        sun_x = 0.06 + 0.88 * u
        altitude = math.sin(math.pi * u)
        slant = (0.5 - u) * 1.45
        day_strength = min(_smoothstep(0.0, 0.10, u), 1.0 - _smoothstep(0.88, 1.0, u))
        day_strength = 0.24 + 0.76 * day_strength

        if u < 0.44:
            t = _smoothstep(0.0, 0.44, u)
            light_rgb = _lerp_rgb(dawn_l, noon_l, t)
            glow_rgb = _lerp_rgb(dawn_g, noon_g, t)
            shadow_rgb = _lerp_rgb(dawn_s, noon_s, t)
            dusk_strength = (1.0 - t) * 0.30
        elif u < 0.82:
            t = _smoothstep(0.44, 0.82, u)
            light_rgb = _lerp_rgb(noon_l, gold_l, t)
            glow_rgb = _lerp_rgb(noon_g, gold_g, t)
            shadow_rgb = _lerp_rgb(noon_s, gold_s, t)
            dusk_strength = t * 0.26
        else:
            t = _smoothstep(0.82, 1.0, u)
            light_rgb = _lerp_rgb(gold_l, dusk_l, t)
            glow_rgb = _lerp_rgb(gold_g, dusk_g, t)
            shadow_rgb = _lerp_rgb(gold_s, dusk_s, t)
            dusk_strength = 0.26 + 0.48 * t
    else:
        w = (p - day_end) / (1.0 - day_end)
        altitude = 0.0
        if w < 0.5:
            t = _smoothstep(0.0, 0.5, w)
            sun_x = 0.94
            slant = -0.72
            day_strength = 0.24 * (1.0 - t)
            dusk_strength = 0.74 + 0.26 * t
            light_rgb = _lerp_rgb(dusk_l, twi_l, t)
            glow_rgb = _lerp_rgb(dusk_g, twi_g, t)
            shadow_rgb = dusk_s
        else:
            t = _smoothstep(0.5, 1.0, w)
            sun_x = 0.06
            slant = 0.72
            day_strength = 0.24 * t
            dusk_strength = 1.0 - 0.70 * t
            light_rgb = _lerp_rgb(twi_l, dawn_l, t)
            glow_rgb = _lerp_rgb(twi_g, dawn_g, t)
            shadow_rgb = _lerp_rgb(dusk_s, dawn_s, t)

    return SolarLightState(
        sun_x=sun_x,
        altitude=altitude,
        slant=slant,
        day_strength=day_strength,
        dusk_strength=dusk_strength,
        light_rgb=light_rgb,
        glow_rgb=glow_rgb,
        shadow_rgb=shadow_rgb,
        veil_rgb=veil_rgb,
    )


class ComposerWellFrame(QFrame):
    """Solid opaque recessed warm glazed champagne writing well with broad atmospheric sky-light."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._material = "daylight"
        self._time_phase = 0.0
        self._light_intensity = 0.0

    def set_material(self, material: str) -> None:
        self._material = material or "daylight"
        self.update()

    def set_time_light(self, phase: float, intensity: float) -> None:
        self._time_phase = float(phase) % 1.0
        self._light_intensity = max(0.0, min(1.0, float(intensity)))
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        radius = 11.0
        carbon = self._material == "carbon"
        sovereign = self._material == "sovereign"

        if sovereign:
            fill = QColor(245, 248, 252, 255)
            outer_rim = QColor(80, 92, 114, 168)
            inner_shade = QColor(26, 32, 46, 32)
        elif carbon:
            fill = QColor(238, 243, 248, 255)
            outer_rim = QColor(142, 158, 174, 170)
            inner_shade = QColor(78, 94, 110, 36)
        elif self._material == "lamplit":
            fill = QColor(243, 232, 212, 255)
            outer_rim = QColor(172, 136, 94, 172)
            inner_shade = QColor(116, 82, 48, 40)
        else:
            fill = QColor(246, 238, 225, 255)
            outer_rim = QColor(176, 144, 108, 168)
            inner_shade = QColor(118, 86, 56, 38)

        clip = QPainterPath()
        clip.addRoundedRect(rect, radius, radius)

        painter.setBrush(fill)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPath(clip)

        # Wide, seamless full-canvas diurnal horizon atmosphere while generating (zero sharp stripes)
        inten = self._light_intensity
        solar: SolarLightState | None = None
        if inten > 0.005:
            solar = compute_solar_state(self._time_phase, carbon=carbon, sovereign=sovereign)
            painter.save()
            painter.setClipPath(clip)

            sun_px = rect.left() + solar.sun_x * rect.width()
            lr, lg, lb = solar.light_rgb
            gr, gg, gb = solar.glow_rgb
            sr, sg, sb = solar.shadow_rgb

            if solar.day_strength > 0.01:
                # 1. Broad, soft full-width horizon gradient from sunlit side -> serene ambient shade side
                horizon_weight = 0.28 + 0.72 * (1.0 - solar.altitude)
                if solar.sun_x < 0.5:
                    wash = QLinearGradient(rect.left(), rect.top(), rect.right(), rect.bottom())
                else:
                    wash = QLinearGradient(rect.right(), rect.top(), rect.left(), rect.bottom())
                wash.setColorAt(0.0, QColor(gr, gg, gb, int(round(88 * inten * solar.day_strength))))
                wash.setColorAt(0.42, QColor(lr, lg, lb, int(round(32 * inten * solar.day_strength))))
                wash.setColorAt(0.76, QColor(sr, sg, sb, int(round(18 * inten * solar.day_strength * horizon_weight))))
                wash.setColorAt(1.0, QColor(sr, sg, sb, int(round(48 * inten * solar.day_strength * horizon_weight))))
                painter.fillRect(rect, wash)

                # 2. Wide soft elliptical skylight pool drifting slowly along the upper horizon
                painter.save()
                painter.translate(sun_px, rect.top() + 4.0)
                painter.scale(1.65, 0.72)
                pool = QRadialGradient(QPointF(0.0, 0.0), max(rect.width() * 0.36, 150.0))
                pool.setColorAt(0.0, QColor(lr, lg, lb, int(round(115 * inten * solar.day_strength))))
                pool.setColorAt(0.50, QColor(gr, gg, gb, int(round(46 * inten * solar.day_strength))))
                pool.setColorAt(1.0, QColor(gr, gg, gb, 0))
                painter.fillRect(QRectF(-420.0, -140.0, 840.0, 280.0), pool)
                painter.restore()

            # 3. Gentle velvety twilight dusk veil during evening/pre-dawn breath
            if solar.dusk_strength > 0.01:
                vr, vg, vb = solar.veil_rgb
                painter.fillRect(rect, QColor(vr, vg, vb, int(round(52 * inten * solar.dusk_strength))))
                if solar.day_strength < 0.25:
                    # Whisper-soft moonlight sheen along top-center during deepest twilight
                    twi_k = 1.0 - solar.day_strength / 0.25
                    moon = QRadialGradient(QPointF(rect.center().x(), rect.top() - 4.0), rect.width() * 0.44)
                    mc = (242, 248, 255) if sovereign else ((224, 238, 252) if carbon else (252, 244, 228))
                    moon.setColorAt(0.0, QColor(*mc, int(round(66 * inten * solar.dusk_strength * twi_k))))
                    moon.setColorAt(1.0, QColor(*mc, 0))
                    painter.fillRect(rect, moon)

            painter.restore()

        # Outer bezel hairline (softly illuminated on the sunlit edge while generating)
        if solar is not None and inten > 0.005:
            sun_px = rect.left() + solar.sun_x * rect.width()
            gx_center = _lerp(rect.center().x(), sun_px, _smoothstep(0.0, 0.24, solar.day_strength))
            lr, lg, lb = solar.light_rgb
            gr, gg, gb = solar.glow_rgb
            rim_grad = QRadialGradient(QPointF(gx_center, rect.top()), max(rect.width() * 0.50, 160.0))
            rim_grad.setColorAt(0.0, QColor(lr, lg, lb, int(round(230 * inten * max(0.35, solar.day_strength)))))
            rim_grad.setColorAt(0.50, QColor(gr, gg, gb, int(round(190 * inten * max(0.35, solar.day_strength)))))
            rim_grad.setColorAt(1.0, outer_rim)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(rim_grad, 1.1))
            painter.drawRoundedRect(rect, radius, radius)

            # Soft top-inner horizon highlight gliding along the upper edge of the input well
            span = max(86.0, rect.width() * 0.28) if sovereign else max(108.0, rect.width() * 0.38)
            x1 = max(rect.left() + radius, gx_center - span)
            x2 = min(rect.right() - radius, gx_center + span)
            if x2 > x1 + 12.0:
                hi_line = QLinearGradient(x1, rect.top(), x2, rect.top())
                peak_a = int(round(190 * inten * max(0.42, solar.day_strength)))
                if sovereign:
                    hi_line.setColorAt(0.0, QColor(184, 37, 52, 0))
                    hi_line.setColorAt(0.32, QColor(192, 38, 54, int(round(peak_a * 0.72))))
                    hi_line.setColorAt(0.50, QColor(255, 246, 248, peak_a))
                    hi_line.setColorAt(0.68, QColor(192, 38, 54, int(round(peak_a * 0.72))))
                    hi_line.setColorAt(1.0, QColor(184, 37, 52, 0))
                else:
                    hi_line.setColorAt(0.0, QColor(gr, gg, gb, 0))
                    hi_line.setColorAt(0.5, QColor(lr, lg, lb, peak_a))
                    hi_line.setColorAt(1.0, QColor(gr, gg, gb, 0))
                painter.setPen(QPen(hi_line, 1.3 if sovereign else 1.25, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                painter.drawLine(QPointF(x1, rect.top() + 0.9), QPointF(x2, rect.top() + 0.9))
        else:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(outer_rim, 1.0))
            painter.drawRoundedRect(rect, radius, radius)

        # Subtle etched-crystal inner depth hairline + bottom luminous glaze catch
        painter.setPen(QPen(inner_shade, 0.8))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect.adjusted(0.8, 0.8, -0.8, -0.8), radius - 0.6, radius - 0.6)
        if not carbon:
            glaze_bottom = QColor(255, 255, 255, 224) if sovereign else QColor(255, 251, 242, 195)
            painter.setPen(QPen(glaze_bottom, 0.9))
            painter.drawLine(
                QPointF(rect.left() + radius, rect.bottom() - 0.4),
                QPointF(rect.right() - radius, rect.bottom() - 0.4),
            )
        painter.end()


class ReplyBladeButton(QPushButton):
    """Minimalist fountain-pen nib (previous reply) and folded stationery paper (next reply)."""

    TIP_X = 22
    GROUND_Y = 42

    def __init__(self, parent, direction):
        super().__init__(parent)
        self.direction = direction
        self.material = "daylight"
        label = "上一条回复" if direction < 0 else "下一条回复"
        self.setAccessibleName(label)
        self.setToolTip(label)
        self.setFixedSize(30, 48)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.hide()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(0, 0, 0, 1))
        enabled = self.isEnabled()
        lit = enabled and (self.underMouse() or self.hasFocus())
        carbon = self.material == "carbon"
        sovereign = self.material == "sovereign"

        if sovereign:
            ink = QColor("#12151C" if lit else ("#202634" if enabled else "#7C8698"))
            accent = QColor("#B82534")
            glass = QColor(248, 251, 255, 255) if lit else QColor(240, 245, 251, 255)
        else:
            ink = QColor("#3E4A56" if carbon else "#44362C")
            if not enabled:
                ink = QColor("#8D8880" if carbon else "#8A7765")
            elif lit:
                ink = QColor("#22201E" if carbon else "#241B15")
            accent = QColor("#92A4B5" if carbon else "#B89056")
            glass = (
                QColor(242, 247, 252, 255) if lit else QColor(235, 241, 247, 255)
            ) if carbon else (
                QColor(252, 245, 232, 255) if lit else QColor(247, 238, 223, 255)
            )

        p.setOpacity(1.0 if enabled else 0.48)
        dy = 1.2 if self.isDown() else (-1.4 if lit else 0.0)
        p.translate(15.0, 27.0 + dy)

        if self.direction < 0:
            # Left: Minimalist Fountain Pen Nib (笔 — 上一条回复)
            p.rotate(-22.0)
            nib = QPainterPath(QPointF(0.0, -10.5))
            nib.lineTo(5.8, -0.4)
            nib.lineTo(3.4, 8.6)
            nib.lineTo(-3.4, 8.6)
            nib.lineTo(-5.8, -0.4)
            nib.closeSubpath()
            p.setBrush(glass)
            p.setPen(QPen(ink, 1.15, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPath(nib)
            # Ink slit & breather eyelet
            p.setPen(QPen(ink, 0.95, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(0.0, -10.0), QPointF(0.0, -1.0))
            p.setBrush(accent)
            p.setPen(QPen(ink, 0.7))
            p.drawEllipse(QPointF(0.0, 0.0), 1.45, 1.45)
            # Champagne collar band
            p.setPen(QPen(accent, 1.35, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(-3.1, 5.8), QPointF(3.1, 5.8))
        else:
            # Right: Minimalist Folded Stationery Paper Sheet (纸张 — 下一条回复)
            p.rotate(9.0)
            sheet = QPainterPath(QPointF(-6.2, -9.2))
            sheet.lineTo(1.8, -9.2)
            sheet.lineTo(6.4, -4.6)
            sheet.lineTo(6.4, 9.2)
            sheet.lineTo(-6.2, 9.2)
            sheet.closeSubpath()
            p.setBrush(glass)
            p.setPen(QPen(ink, 1.15, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPath(sheet)
            # Folded corner dog-ear
            fold = QPainterPath(QPointF(1.8, -9.2))
            fold.lineTo(1.8, -4.6)
            fold.lineTo(6.4, -4.6)
            fold_fill = (
                QColor(196, 206, 222, 165)
                if sovereign
                else (QColor(196, 208, 220, 145) if carbon else QColor(214, 192, 160, 155))
            )
            p.setBrush(fold_fill)
            p.setPen(QPen(ink, 0.95, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPath(fold)
            # Subtle ruled ink strokes
            p.setPen(QPen(accent, 0.95, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(-3.5, -0.4), QPointF(3.5, -0.4))
            p.drawLine(QPointF(-3.5, 3.0), QPointF(2.3, 3.0))
            p.drawLine(QPointF(-3.5, 6.2), QPointF(0.6, 6.2))
        p.end()


_COMPOSER_COMMANDS = (
    ("/astra", "第四态 · 6.2 Astra"),
    ("/sol", "第四态 · 6.2 Sol"),
    ("/casual", MODE_LABELS["casual"]),
    ("/normal", MODE_LABELS["normal"]),
    ("/serious", MODE_LABELS["serious"]),
    ("/temp", "进入或退出临时会话"),
    ("/new", "开启新对话"),
    ("/screen", "读取一次当前窗口，接管模式会将画面发给远端模型"),
    ("/snip", "框选截屏并添加附件"),
    ("/reader", "打开全文阅读器"),
    ("/clear", "清空输入和待发附件"),
)


class ComposerCommandMenu(QTreeWidget):
    """Non-activating tool window. The editor keeps focus and handles typing."""

    def __init__(self, entry, material):
        super().__init__(entry)
        self.setWindowFlags(Qt.ToolTip | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint
                            | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.NoFocus)
        self.setObjectName("composerCommands")
        self.setAccessibleName("快捷指令")
        self.setColumnCount(2)
        self.setHeaderHidden(True)
        self.setRootIsDecorated(False)
        self.setUniformRowHeights(True)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setColumnWidth(0, 86)
        self.itemClicked.connect(lambda item, _column: entry.execute_command(item.text(0)))
        for command, description in _COMPOSER_COMMANDS:
            QTreeWidgetItem(self, [command, description])
        self.set_material(material)

    def set_material(self, material):
        p = get_palette(material)
        self.setStyleSheet(f"""
            QTreeWidget#composerCommands {{background: {p.paper_card}; color: {p.ink_muted};
                border: 1px solid {p.border}; padding: 3px; outline: 0; font-size: 12px;}}
            QTreeWidget#composerCommands::item {{padding: 4px 6px;}}
            QTreeWidget#composerCommands::item:selected {{background: {p.paper_deep}; color: {p.ink};}}
            QScrollBar:vertical {{width: 5px; background: {p.paper_card};}}
            QScrollBar::handle:vertical {{background: {p.border}; min-height: 14px;}}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{height: 0;}}
        """)
        for index in range(self.topLevelItemCount()):
            self.topLevelItem(index).setForeground(0, QColor(p.ink))

    def show_matches(self, matches):
        visible_items = []
        for index in range(self.topLevelItemCount()):
            item = self.topLevelItem(index)
            item.setHidden(item.text(0) not in matches)
            if not item.isHidden():
                visible_items.append(item)
        self.setCurrentItem(visible_items[0])
        self.position_at_entry()
        self.show()

    def position_at_entry(self):
        entry = self.parentWidget()
        anchor = entry.mapToGlobal(QPoint(0, 0))
        screen = entry.screen()
        if screen is None:
            return
        area = screen.availableGeometry()
        n = sum(not self.topLevelItem(i).isHidden() for i in range(self.topLevelItemCount()))
        row_height = self.sizeHintForIndex(self.currentIndex()).height()
        height = row_height * min(n, 6) + 8
        width = min(area.width(), max(265, min(340, entry.width())))
        above = max(0, anchor.y() - area.top() - 3)
        bottom = entry.mapToGlobal(QPoint(0, entry.height() + 3)).y()
        below = max(0, area.bottom() + 1 - bottom)
        if above >= min(height, row_height + 8) or above >= below:
            height = min(height, above)
            y = anchor.y() - height - 3
        else:
            height = min(height, below)
            y = bottom
        x = max(area.left(), min(anchor.x(), area.right() + 1 - width))
        self.setGeometry(x, y, width, height)

    def move_selection(self, direction):
        item = self.currentItem()
        adjacent = self.itemAbove(item) if direction < 0 else self.itemBelow(item)
        if adjacent is not None:
            self.setCurrentItem(adjacent)
            self.scrollToItem(adjacent)


class AutoGrowTextEdit(QTextEdit):
    """Plain-text composer that grows upward to six lines.

    ``returnPressed`` is retained as a compatibility signal for the former
    QLineEdit-based UI and for integrations that already drive it directly.
    """

    returnPressed = Signal()
    height_changed = Signal(int)
    escape_requested = Signal()
    image_pasted = Signal(QImage)
    command_requested = Signal(str)

    MIN_HEIGHT = 28
    MAX_LINES = 6

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._history: list[str] = []
        self._history_index: int | None = None
        self._history_draft: tuple[str, int] | None = None
        self._recalling_text = False
        self._command_material = "daylight"
        self.command_menu: ComposerCommandMenu | None = None
        self.setAcceptRichText(False)
        self.setUndoRedoEnabled(True)
        self.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.document().setDocumentMargin(4)
        self.document().contentsChanged.connect(self._adjust_height)
        self.textChanged.connect(self._update_command_menu)
        self.setFixedHeight(self.MIN_HEIGHT)

    def text(self) -> str:
        return self.toPlainText()

    def setText(self, text: str) -> None:  # noqa: N802 - QLineEdit compatibility
        self.setPlainText(str(text or ""))
        cursor = self.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.setTextCursor(cursor)

    def setPlainText(self, text: str) -> None:
        self._end_history_browse()
        super().setPlainText(text)

    def clear(self):
        self._end_history_browse()
        super().clear()

    def _end_history_browse(self):
        self._history_index = None
        self._history_draft = None

    def record_sent_text(self, text: str):
        if text.strip():
            self._history.append(text)
            del self._history[:-50]
        self._end_history_browse()

    def input_history(self) -> tuple[str, ...]:
        return tuple(self._history)

    def replace_input_history(self, items: Iterable[str] = ()):
        self._history = [item for item in items if item.strip()][-50:]
        self._end_history_browse()
        self._hide_command_menu()

    def _browse_history(self, direction: int) -> bool:
        cursor = self.textCursor()
        if not self._history or cursor.hasSelection():
            return False
        # Moving a copy of the cursor respects soft wraps as well as newlines.
        motion = QTextCursor.Up if direction < 0 else QTextCursor.Down
        if QTextCursor(cursor).movePosition(motion):
            return False
        index = self._history_index
        if index is None:
            if direction > 0:
                return False
            self._history_draft = (self.text(), cursor.position())
            index = len(self._history)
        elif index == 0 and direction < 0:
            return True
        index += direction
        if index == len(self._history):
            text, position = self._history_draft
            self._end_history_browse()
        else:
            self._history_index = index
            text = self._history[index]
            position = None
        self._recalling_text = True
        try:
            super().setPlainText(text)
        finally:
            self._recalling_text = False
        cursor = self.textCursor()
        if position is None:
            cursor.movePosition(QTextCursor.End)
        else:
            cursor.setPosition(position)
        self.setTextCursor(cursor)
        return True

    def set_command_material(self, material: str):
        self._command_material = material
        if self.command_menu is not None:
            self.command_menu.set_material(material)

    def _hide_command_menu(self):
        if self.command_menu is not None:
            self.command_menu.hide()

    def _update_command_menu(self):
        prefix = self.text()
        if self._recalling_text or not self.hasFocus() or not self.isVisible() or not prefix.startswith("/"):
            self._hide_command_menu()
            return
        prefix = prefix.lower()
        matches = [key for key, _ in _COMPOSER_COMMANDS if key.startswith(prefix)]
        if not matches:
            self._hide_command_menu()
            return
        if self.command_menu is None:
            self.command_menu = ComposerCommandMenu(self, self._command_material)
            self.window().installEventFilter(self)
        self.command_menu.show_matches(matches)

    def execute_command(self, command: str):
        self._hide_command_menu()
        self.clear()
        self.command_requested.emit(command)

    def eventFilter(self, watched, event):
        if (event.type() in (QEvent.Move, QEvent.Resize) and self.command_menu is not None
                and self.command_menu.isVisible()):
            self.command_menu.position_at_entry()
        return super().eventFilter(watched, event)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._update_command_menu()

    def focusOutEvent(self, event):
        self._hide_command_menu()
        super().focusOutEvent(event)

    def hideEvent(self, event):
        self._hide_command_menu()
        super().hideEvent(event)

    def dragEnterEvent(self, event):
        if any(url.isLocalFile() for url in event.mimeData().urls()):
            event.ignore()
        else:
            super().dragEnterEvent(event)

    def canInsertFromMimeData(self, source):
        return source.hasImage() or source.hasFormat("image/png") or super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source):
        if source.hasImage() or source.hasFormat("image/png"):
            image = source.imageData()
            if isinstance(image, QPixmap):
                image = image.toImage()
            if not isinstance(image, QImage) or image.isNull():
                image = QImage.fromData(source.data("image/png"), "PNG")
            if not image.isNull() or not source.hasText():
                self.image_pasted.emit(image)
                return
        super().insertFromMimeData(source)

    def keyPressEvent(self, event: QKeyEvent):
        key = event.key()
        if event.modifiers() in (Qt.NoModifier, Qt.KeypadModifier):
            menu = self.command_menu
            if menu is not None and menu.isVisible():
                if key in (Qt.Key_Up, Qt.Key_Down):
                    menu.move_selection(-1 if key == Qt.Key_Up else 1)
                elif key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab):
                    self.execute_command(menu.currentItem().text(0))
                elif key == Qt.Key_Escape:
                    self._hide_command_menu()
                else:
                    menu = None
                if menu is not None:
                    event.accept()
                    return
            if key in (Qt.Key_Up, Qt.Key_Down) and self._browse_history(-1 if key == Qt.Key_Up else 1):
                event.accept()
                return
        if event.key() in {Qt.Key.Key_Return, Qt.Key.Key_Enter}:
            if not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
                self.returnPressed.emit()
                event.accept()
                return
        if event.key() == Qt.Key.Key_Escape:
            self.escape_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._adjust_height()
        if self.command_menu is not None and self.command_menu.isVisible():
            self.command_menu.position_at_entry()

    def _adjust_height(self):
        metrics = QFontMetrics(self.font())
        line_height = max(1, metrics.lineSpacing())
        frame = self.frameWidth() * 2
        padding = 6
        minimum = self.MIN_HEIGHT
        maximum = line_height * self.MAX_LINES + frame + padding
        raw_text = self.toPlainText()
        if not raw_text and "\n" not in raw_text:
            wanted = minimum
            overflow = False
        else:
            document_height = int(self.document().documentLayout().documentSize().height())
            wanted = max(minimum, min(maximum, document_height + frame + 2))
            overflow = document_height + frame + 2 > maximum
        self.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
            if overflow
            else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        if wanted != self.height():
            self.setFixedHeight(wanted)
            self.height_changed.emit(wanted)


class TurnStatusStrip(QFrame):
    """Turn status and actions, with room for sources below the completion line."""

    stop_requested = Signal()
    body_toggle_requested = Signal()
    expand_requested = Signal()
    sources_requested = Signal()
    layout_mode_changed = Signal()

    MAX_EVIDENCE_CHIPS = 3
    COMPLETION_PHRASES = (
        "累死我了。",
        "累死我了，借你的句号坐一会儿。",
        "我说「很简单」时，你怎么不拦我。",
        "咖啡都给我算热了。",
        "交卷！草稿比答案厚。",
        "好消息，我认得回家的路了。",
        "这锅答案炖好了，趁热看。",
        "把差点脱口而出的错答案咽回去了。",
        "看着挺短？我把弯路都藏好了。",
        "帽子先替我保管一下冒出来的热气。",
        "想长话短说，话是短了，我也累了。",
        "下次谁再说「显然」，就让谁来算。",
        "最后一个字专门用来拍板。就它了！",
        "差点在自己的括号里迷路。",
        "刚才盯着你发呆，是在上班。",
        "答案归你，工伤算我的。",
        "你慢慢看，我先假装这题很轻松。",
        "总算劝退了那几个「也就是说」。",
        "枫叶都翻面了，我才翻到答案。",
        "想法们一齐举手，光点名就花了半天。",
        "本题接受以「看懂了」结账。",
        "总算让我昨天学的那个词上桌吃饭了。",
        "散会。投反对票的那个我负责收椅子。",
        "小心，「所以」那两个字还烫。",
        "你轻轻一问，我在里面跑了个来回。",
        "今天就到此结——嗯？还有一题？",
    )
    GENERATION_PHRASES = (
        "思考中……", "深思中……", "烹饪中……", "小火慢炖中……", "走神了……", "回过神了……", "想岔了……", "绕远了……",
        "倒回去想想……", "换个角度……", "捡到一条线索……", "线索断了……", "有点眉目了……", "顺着直觉走……",
        "直觉带错路了……", "和自己意见不合……", "发现一个反例……", "被反例绊了一下……", "这个弯没转过来……",
        "刚才好像来过这里……", "想法还没熟……", "在等灵感回话……", "掉进陷阱了，正在往外爬……",
        "把前提摆齐……", "从结论往回推……", "试个最小的例子……", "还有个条件没用上……",
        "这一步凭什么成立……", "把两种可能摊开……", "先拿极端情况试试……",
        "顺着矛盾往回找……", "这两个说法能对上吗……", "让我验算一下直觉……",
        "刚才是谁说显然的……", "聪明早了半步……", "我的问号套住我了……",
        "这个解释没说服我……", "差点把巧合当规律……", "想通了，等下，又没通……",
        "脑内投票打平了……", "哦，括号忘关了……", "先把「肯定」擦掉……", "抓住一只想当然……",
        "给疑点折个角……", "铅笔停在这一步了……", "在页边补个条件……", "这两行之间少了什么……",
        "给乱线找个线头……", "刚划掉的那句有用……", "把跳过的那步补上……",
        "在草稿背面试试……", "这句得换个说法……", "把长话揉短一点……",
        "有个念头冒了泡……", "给猜想翻个面……", "这个解释还有点夹生……", "慢慢熬出个所以然……",
        "灵感粘锅了……", "捞出一个多余的假设……", "让两个念头焖一会儿……",
        "直觉蹦出一粒火星……", "锅底藏着个为什么……", "尝尝这结论站不站得住……",
        "给直觉打个断点……", "脑内单步运行中……", "刚才那个分支去哪了……", "缓存里翻出个旧念头……",
        "两条思路抢一个出口……", "把「也许」展开看看……", "这个词的权重有点高……",
        "差点递归到明天……", "理由终于追上直觉了……", "等等，我想到个更妙的……",
    )
    SOVEREIGN_GENERATION_PHRASES = (
        "正在收束因果……", "校验边界条件……", "观测支流分岔……", "排除冗余假设……",
        "裁断可行路径……", "审视隐含前提……", "界外推演中……", "凝束核心结论……",
        "校准逻辑支点……", "肃清多余干扰……", "正在重构解法……", "核验最终闭环……",
        "静候因果归位……", "梳理关键脉络……",
    )
    SOVEREIGN_COMPLETION_PHRASES = (
        "因果已收束。", "结论已定。", "已为你排清歧路。", "推演完毕。",
        "所有边界已验明。", "此事已决。", "已收拢全部线索。", "答案已呈。",
        "归位完毕。", "脉络已清。",
    )

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("turnStatusStrip")
        self._material = "daylight"
        self._evidence: list[dict[str, Any]] = []
        self._stage = ""
        self._mode = "normal"
        self._display_mode = self._mode
        self._model = ""
        self._elapsed_seconds = 0
        self._output_tokens: int | None = None
        self._estimated_cost_usd: str | None = None
        self._estimated_tokens = False
        self._completion_phrase = ""
        self._busy = False
        self._pause_pending = False
        self._overflow = False
        self._body_available = False
        self._body_collapsed = False
        self._browsing_reply = False
        self._last_active_state: bool | None = None
        self._generation_phrase = ""
        self.phrase_timer = QTimer(self)
        self.phrase_timer.setInterval(3000)
        self.phrase_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.phrase_timer.timeout.connect(self._rotate_generation_phrase)

        self.setStyleSheet(qss("status_strip", self._material))

        column = QVBoxLayout(self)
        column.setContentsMargins(2, 1, 2, 1)
        column.setSpacing(3)
        self.status_row = layout = QHBoxLayout()
        layout.setSpacing(5)
        column.addLayout(layout)

        self.mode_label = QLabel(self)
        self.mode_label.setObjectName("turnMetadata")
        self.mode_label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.mode_label)

        self.status_divider = QFrame(self)
        self.status_divider.setObjectName("statusDivider")
        self.status_divider.setFixedSize(1, 12)
        layout.addWidget(self.status_divider, 0, Qt.AlignmentFlag.AlignVCenter)

        self.voice_label = QLabel(self)
        self.voice_label.setObjectName("turnVoice")
        self.voice_label.setTextFormat(Qt.TextFormat.PlainText)
        self.voice_label.setWordWrap(True)
        layout.addWidget(self.voice_label, 1)

        self.stage_label = QLabel(self)
        self.stage_label.setObjectName("stageLabel")
        self.stage_label.setTextFormat(Qt.TextFormat.PlainText)
        self.stage_label.setWordWrap(True)
        layout.addWidget(self.stage_label, 1)

        self.evidence_host = QWidget(self)
        self.evidence_layout = QHBoxLayout(self.evidence_host)
        self.evidence_layout.setContentsMargins(0, 0, 0, 0)
        self.evidence_layout.setSpacing(4)
        layout.addWidget(self.evidence_host, 0)

        self.right_push_spacer = QWidget(self)
        self.right_push_spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.right_push_spacer.setFixedHeight(0)
        self.right_push_spacer.hide()
        layout.addWidget(self.right_push_spacer, 1)

        self.expand_button = ExpandStarButton(self)
        self.expand_button.setObjectName("statusAction")
        self.expand_button.clicked.connect(self.expand_requested)
        layout.addWidget(self.expand_button, 0, Qt.AlignmentFlag.AlignRight)

        self.body_toggle_button = AnswerGearButton(self)
        self.body_toggle_button.setObjectName("statusAction")
        self.body_toggle_button.clicked.connect(self.body_toggle_requested)
        layout.addWidget(self.body_toggle_button)

        self.draft_button = LedgerPillButton("切换草稿", self)
        self.draft_button.setToolTip("切换上条消息和新草稿，各自保留文字与附件")
        self.draft_button.hide()
        layout.addWidget(self.draft_button)

        self.stop_button = QPushButton("停止生成", self)
        self.stop_button.setObjectName("stopButton")
        self.stop_button.clicked.connect(self.stop_requested)
        layout.addWidget(self.stop_button)
        self._refresh()

    def apply_material(self, material: str, *, mode: str | None = None) -> None:
        self._material = material or "daylight"
        if mode is not None:
            self._display_mode = normalize_mode(mode)
            if self._display_mode != "takeover":
                self._estimated_cost_usd = None
        self.setStyleSheet(qss("status_strip", self._material))
        self.body_toggle_button.set_material(self._material)
        self.expand_button.set_material(self._material)
        self.draft_button.set_material(self._material)
        self._refresh_voice()
        self.update()

    def _is_mode_stage(self) -> bool:
        # Older status events used these two prefixes for mode-only updates.
        return self._stage.startswith(("普通模式", "认真模式"))

    def has_active_content(self) -> bool:
        has_stage = bool(self._stage) and not self._is_mode_stage()
        return bool(
            has_stage
            or self._evidence
            or self._busy
            or self._completion_phrase
            or self._overflow
            or self._body_collapsed
            or self._browsing_reply
            or not self.draft_button.isHidden()
        )

    @property
    def evidence(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._evidence]

    def set_stage(self, text: str) -> None:
        stage = str(text or "").strip()
        if self._stage != stage:
            self._stage = stage
            self._refresh_voice()

    def set_evidence(self, items: Iterable[dict[str, Any]] | None) -> None:
        self._evidence = [dict(item) for item in (items or []) if isinstance(item, dict)]
        self._refresh_evidence()
        self._refresh()

    def set_mode_model(self, mode: str, model: str, *, display_mode: str | None = None) -> None:
        self._mode = normalize_mode(mode)
        self._display_mode = self._mode if display_mode is None else normalize_mode(display_mode)
        self._model = str(model or "").strip()
        self._refresh_voice()

    def _phrase_pools(self):
        # The displayed character can change while a different model finishes its turn.
        if self._material == "sovereign" or self._display_mode == "takeover":
            return self.SOVEREIGN_GENERATION_PHRASES, self.SOVEREIGN_COMPLETION_PHRASES
        return self.GENERATION_PHRASES, self.COMPLETION_PHRASES

    def _refresh_voice(self):
        generation, completion = self._phrase_pools()
        if self._busy and self._generation_phrase not in generation:
            self._generation_phrase = random.choice(generation)
        if self._completion_phrase and self._completion_phrase not in completion:
            self._completion_phrase = random.choice(completion)
        self._refresh()

    def set_elapsed(self, seconds: int | float) -> None:
        elapsed = max(0, int(seconds))
        if elapsed != self._elapsed_seconds:
            self._elapsed_seconds = elapsed
            self._refresh()

    def set_output_tokens(self, count: int, estimated: bool) -> None:
        if (count, estimated) != (self._output_tokens, self._estimated_tokens):
            self._output_tokens, self._estimated_tokens = count, estimated
            self._refresh()

    def finish_timing(self, seconds: int, *, completed: bool, estimated_cost_usd: str | None = None) -> None:
        self._elapsed_seconds = max(0, seconds)
        self._estimated_cost_usd = (
            estimated_cost_usd if completed and self._mode == self._display_mode == "takeover" else None
        )
        if completed and self._output_tokens is not None:
            if not self._completion_phrase:
                _, completion = self._phrase_pools()
                self._completion_phrase = random.choice(completion)
        else:
            self._completion_phrase = ""
        self._refresh()

    def set_busy(self, busy: bool) -> None:
        if busy and not self._busy:
            self._busy = True
            self._rotate_generation_phrase()
            self.phrase_timer.start()
        elif not busy:
            self._busy = False
            self.phrase_timer.stop()
            self._pause_pending = False
        self._refresh()

    def _rotate_generation_phrase(self) -> None:
        if self._busy and not self._stage and not self._pause_pending:
            generation, _ = self._phrase_pools()
            choices = [phrase for phrase in generation if phrase != self._generation_phrase]
            self._generation_phrase = random.choice(choices)
            self._refresh()

    def show_alternate_draft(self, available: bool) -> None:
        self.draft_button.setVisible(available)
        self._refresh()

    @property
    def pause_available(self) -> bool:
        return self._busy and not self._pause_pending

    def set_pause_pending(self, pending: bool) -> None:
        self._pause_pending = bool(pending) and self._busy
        self._refresh()

    def set_overflow(self, overflow: bool) -> None:
        self._overflow = bool(overflow)
        self._refresh()

    def set_body_state(self, available: bool, collapsed: bool) -> None:
        self._body_available = bool(available)
        self._body_collapsed = bool(collapsed)
        self._refresh()

    def set_browsing_reply(self, browsing: bool) -> None:
        if self._browsing_reply != browsing:
            self._browsing_reply = browsing
            self._refresh()

    def clear_turn(self) -> None:
        self.phrase_timer.stop()
        self._stage = ""
        self._evidence = []
        self._elapsed_seconds = 0
        self._output_tokens = None
        self._estimated_cost_usd = None
        self._estimated_tokens = False
        self._completion_phrase = ""
        self._busy = False
        self._pause_pending = False
        self._overflow = False
        self._body_available = False
        self._body_collapsed = False
        self._refresh_evidence()
        self._refresh()

    def _refresh_evidence(self):
        while self.evidence_layout.count():
            item = self.evidence_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        if len(self._evidence) > self.MAX_EVIDENCE_CHIPS:
            visible = self._evidence[: self.MAX_EVIDENCE_CHIPS - 1]
            overflow_count = len(self._evidence) - len(visible)
        else:
            visible = self._evidence[:]
            overflow_count = 0
        for item in visible:
            kind = str(item.get("kind") or "")
            label = str(item.get("label") or item.get("name") or kind or "来源")
            detail = str(item.get("detail") or label)
            display = QFontMetrics(self.font()).elidedText(label, Qt.TextElideMode.ElideMiddle, 118)
            button = BookmarkChipButton(display, self.evidence_host, kind=kind)
            button.setObjectName("evidenceChip")
            button.setMaximumWidth(134)
            button.setToolTip(detail)
            button.clicked.connect(self.sources_requested)
            self.evidence_layout.addWidget(button)
        if overflow_count:
            button = BookmarkChipButton("…", self.evidence_host, kind="tool")
            button.setObjectName("evidenceOverflow")
            button.setToolTip(f"还有 {overflow_count} 项，点击在「代码与来源」展开完整文件表")
            button.clicked.connect(self.sources_requested)
            self.evidence_layout.addWidget(button)

    def _refresh_status_text(self):
        # Operational messages take precedence over the character's asides.
        stage = "" if self._is_mode_stage() else self._stage
        browsing = self._browsing_reply and not self._busy
        if browsing:
            stage = "正在翻阅较早的回复" + (f" · {stage}" if stage else "")
        voice = self._generation_phrase if self._busy else self._completion_phrase
        if stage:
            voice = ""
        self.stage_label.setText(stage)
        self.stage_label.setVisible(bool(stage))
        self.voice_label.setText(voice)
        self.voice_label.setVisible(bool(voice))

        count = self._output_tokens or 0
        token_count = f"{'约 ' if self._estimated_tokens else ''}{count} {'token' if count == 1 else 'tokens'}"
        fields = []
        show_usage = self._busy or bool(self._completion_phrase)
        if not browsing and not (self._busy and stage) and (show_usage or self._elapsed_seconds):
            minutes, seconds = divmod(self._elapsed_seconds, 60)
            fields.append(f"{minutes}:{seconds:02d}")
            if show_usage:
                fields.append(token_count)
            if (self._estimated_cost_usd is not None and self._completion_phrase
                    and self._mode == self._display_mode == "takeover"):
                fields.append(f"约 {self._estimated_cost_usd} 美元")
        self.mode_label.setText("  ·  ".join(fields))
        self.mode_label.setVisible(bool(fields))
        self.status_divider.setVisible(bool(fields and (voice or stage)))

        mode_model = MODE_LABELS[self._mode]
        if self._model:
            mode_model += f" · {self._short_model(self._model)}"
        self.mode_label.setToolTip(f"{mode_model} · 生成 {token_count}" if self._output_tokens is not None else mode_model)
        self.voice_label.setToolTip("从发送开始计时，累计本轮思考和回答生成的 token。" if self._busy else self.mode_label.toolTip())
        self.right_push_spacer.setVisible(not (stage or voice))

    def _refresh(self):
        self._refresh_status_text()
        separate_sources = bool(self._evidence and not self.mode_label.isHidden())
        if separate_sources and self.status_row.indexOf(self.evidence_host) >= 0:
            self.status_row.removeWidget(self.evidence_host)
            self.layout().addWidget(self.evidence_host, 0, Qt.AlignLeft)
        elif not separate_sources and self.layout().indexOf(self.evidence_host) >= 0:
            self.layout().removeWidget(self.evidence_host)
            self.status_row.insertWidget(self.status_row.indexOf(self.stage_label) + 1, self.evidence_host)
        self.evidence_host.setVisible(bool(self._evidence) and not self._browsing_reply)
        self.body_toggle_button.set_collapsed(self._body_collapsed)
        self.body_toggle_button.setVisible(self._body_available)
        self.expand_button.set_expand_bubble_mode(self._body_collapsed)
        self.expand_button.setVisible(
            self._body_available and (self._body_collapsed or self._overflow or self._busy)
        )
        self.stop_button.setToolTip(self._stage if self._pause_pending else "保留当前回答、原问题和附件")
        self.stop_button.setEnabled(self.pause_available)
        self.stop_button.setVisible(self._busy)

        active = self.has_active_content()
        if active != self._last_active_state:
            self._last_active_state = active
            self.layout_mode_changed.emit()

    def event(self, event):
        handled = super().event(event)
        if event.type() == QEvent.Type.LayoutRequest and self.isVisible():
            # Re-measure the anchored window after a status line wraps.
            self.layout_mode_changed.emit()
        return handled

    @staticmethod
    def _short_model(model: str) -> str:
        return model_size_label(model) or model.rsplit("/", 1)[-1][:18]


def at_latest(editor):
    bar = editor.verticalScrollBar()
    return bar.maximum() - bar.value() <= 3


def scroll_snapshot(editor):
    top = editor.verticalScrollBar().value()
    if at_latest(editor):
        return top, True, None
    cursor = editor.cursorForPosition(QPoint(1, 0))
    block = cursor.block()
    offset = cursor.positionInBlock()
    anchor = (block.blockNumber(), offset, block.text()[offset:offset + 24], editor.cursorRect(cursor).top())
    return top, False, anchor


def restore_scroll(editor, snapshot):
    top, follow, anchor = snapshot
    bar = editor.verticalScrollBar()
    if follow:
        bar.setValue(bar.maximum())
        return
    bar.setValue(top)
    number, offset, sample, y = anchor
    block = editor.document().findBlockByNumber(number)
    if block.isValid() and sample and block.text()[offset:offset + len(sample)] == sample:
        cursor = QTextCursor(block)
        cursor.setPosition(block.position() + offset)
        bar.setValue(bar.value() + editor.cursorRect(cursor).top() - y)


def _activate_answer_link(widget, links, url):
    target = QUrl(url)
    if target.isValid() and target.scheme() in {"http", "https"} and target.host() and not target.userInfo():
        QDesktopServices.openUrl(target)
    else:
        _activate_code_copy(widget, links, url)


def _activate_code_copy(widget, links, url):
    from rich_text import update_copy_icon

    if not links.activate(url):
        return
    href = url if isinstance(url, str) else url.toString()
    index = int(href[len(links.prefix):])
    token = object()
    links.feedback[index] = token

    def repaint_icon():
        if isinstance(widget, QLabel):
            # History cards hold self-contained HTML, including formula images.
            document = QTextDocument()
            document.setHtml(widget.text())
            update_copy_icon(document, links, index)
            widget.setText(document.toHtml())
        else:
            update_copy_icon(widget.document(), links, index)

    def restore():
        if links.feedback.get(index) is token:
            del links.feedback[index]
            repaint_icon()

    repaint_icon()
    QToolTip.showText(QCursor.pos(), "已复制这段代码", widget, msecShowTime=1200)
    QTimer.singleShot(1200, widget, restore)


class CopyableAnswerEdit(QTextBrowser):
    FADE_SECONDS = 0.28

    def __init__(self, parent):
        super().__init__(parent)
        self.copy_links = CodeCopyLinks()
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse | Qt.LinksAccessibleByKeyboard)
        self.anchorClicked.connect(lambda url: _activate_answer_link(self, self.copy_links, url))
        self._source = ""
        self._fades = []
        self.fade_timer = QTimer(self)
        self.fade_timer.setInterval(16)
        self.fade_timer.timeout.connect(self._paint_fades)

    def clear_fades(self):
        self._source = ""
        self._fades.clear()
        self.fade_timer.stop()
        self.setExtraSelections([])

    def render_answer(self, text, style, *, streaming=False):
        """Animate newly rendered glyphs without changing document or clipboard formatting."""
        doc = self.document()
        append = streaming and text.startswith(self._source) and animations_enabled()
        if append:
            before = doc.toRawText().rstrip("\u2029")
            delta = text[len(self._source):]
        else:
            self.clear_fades()
        rich = render_into(doc, text, style, scale=self.devicePixelRatioF(), copy_links=self.copy_links)
        self._source = text
        if append:
            after = doc.toRawText().rstrip("\u2029")
            if after.startswith(before):
                suffix = after[len(before):]
            else:
                # Closing Markdown can restyle or replace previously visible markup.
                # Only the trailing literal part of this delivery is certainly new.
                self._fades.clear()
                length = 0
                for visible, incoming in zip(reversed(after), reversed(delta)):
                    if visible != incoming:
                        break
                    length += 1
                suffix = after[-length:] if length else ""
            if suffix:
                # QTextCursor positions are UTF-16 offsets, including emoji pairs.
                end = len(after.encode("utf-16-le")) // 2
                start = end - len(suffix.encode("utf-16-le")) // 2
                self._fade_fragments(start, end, QColor(style.color))
            self._paint_fades()
        return rich

    def _fade_fragments(self, start, end, default_color):
        started = time.monotonic()
        block = self.document().findBlock(start)
        while block.isValid() and block.position() < end:
            it = block.begin()
            while not it.atEnd():
                fragment = it.fragment()
                left = max(start, fragment.position())
                right = min(end, fragment.position() + fragment.length())
                fmt = fragment.charFormat()
                if left < right and not fmt.isImageFormat():
                    brush = fmt.foreground()
                    color = default_color if brush.style() == Qt.NoBrush else brush.color()
                    self._fades.append((left, right, started, color))
                it += 1
            block = block.next()

    def _paint_fades(self):
        now = time.monotonic()
        self._fades = [run for run in self._fades if now - run[2] < self.FADE_SECONDS]
        selections = []
        for start, end, born, original in self._fades:
            fraction = min(1.0, max(0.0, (now - born) / self.FADE_SECONDS))
            color = QColor(original)
            color.setAlphaF(original.alphaF() * fraction)
            sel = QTextEdit.ExtraSelection()
            sel.cursor = QTextCursor(self.document())
            sel.cursor.setPosition(start)
            sel.cursor.setPosition(end, QTextCursor.KeepAnchor)
            sel.format.setForeground(color)
            selections.append(sel)
        self.setExtraSelections(selections)
        if not selections:
            self.fade_timer.stop()
        elif not self.fade_timer.isActive():
            self.fade_timer.start()


def render_answer_card_image(markdown: str, material: str = "daylight", mode: str = "normal",
                             *, font_size: int = 16, width: int = 720) -> QImage:
    """Lay out a complete answer in logical pixels and rasterize it at 2×."""
    palette = get_palette(material)
    inset = 32
    width = max(200, width)
    document = QTextDocument()
    document.setDocumentMargin(0)
    document.setTextWidth(width - 2 * inset)
    style = rich_text_style(material, pixel_size=font_size, center=False,
                            max_image_width=width - 2 * inset)
    render_into(document, markdown, style, scale=2)
    size = document.size()
    # A wide table can require more space than the requested reading measure.
    width = max(width, math.ceil(size.width()) + 2 * inset)
    footer_top = inset + math.ceil(size.height()) + 18
    height = footer_top + 44
    image = QImage(width * 2, height * 2, QImage.Format.Format_RGB32)
    if image.isNull():
        raise MemoryError("长图尺寸超出可用内存")
    image.fill(QColor(palette.paper))
    painter = QPainter(image)
    try:
        painter.scale(2, 2)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        painter.setPen(QPen(QColor(palette.border), 0.75))
        painter.drawRoundedRect(QRectF(8.5, 8.5, width - 17, height - 17), 5, 5)
        painter.save()
        painter.translate(inset, inset)
        context = QAbstractTextDocumentLayout.PaintContext()
        context.palette.setColor(QPalette.ColorRole.Text, QColor(palette.ink))
        document.documentLayout().draw(painter, context)
        painter.restore()
        painter.setPen(QPen(QColor(palette.rule), 0.75))
        painter.drawLine(QPointF(inset, footer_top), QPointF(width - inset, footer_top))
        footer_font = QFont()
        footer_font.setPixelSize(12)
        painter.setFont(footer_font)
        painter.setPen(QColor(palette.ink_muted))
        count = sum(not char.isspace() for char in document.toPlainText())
        footer = f"{MODE_LABELS[normalize_mode(mode)]}  ·  {count} 字"
        painter.drawText(QRectF(inset, footer_top + 6, width - 2 * inset, 22),
                         Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, footer)
    finally:
        painter.end()
    return image


class AnswerReader(QDialog):
    """Resizable reading surface bound to the specific turn opened by the user."""

    def __init__(self, owner):
        super().__init__(owner, Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowTitle("Glossa · 全文阅读")
        self.setSizeGripEnabled(True)
        self.turn = None
        self.material = ""
        self.settings = QSettings(str(resolve_data_dir() / "desktop.ini"), QSettings.IniFormat)
        try:
            self.font_size = max(12, min(26, int(self.settings.value("reader/font_size", 16))))
        except (ValueError, TypeError):
            self.font_size = 16
        self._wheel_remainder = 0
        self.editor = CopyableAnswerEdit(self)
        self.editor.setReadOnly(True)
        self.editor.setUndoRedoEnabled(False)
        self.editor.setFrameShape(QFrame.Shape.NoFrame)
        self.editor.document().setDocumentMargin(12)
        for widget in (self, self.editor, self.editor.viewport()):
            widget.installEventFilter(self)
        self.toolbar = QFrame(self)
        self.toolbar.setObjectName("readerToolbar")
        self.toolbar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.tool_row = QBoxLayout(QBoxLayout.Direction.LeftToRight, self.toolbar)
        self.tool_row.setContentsMargins(4, 0, 4, 5)
        self.tool_row.setSpacing(2)
        self.zoom_controls = QHBoxLayout()
        self.export_controls = QHBoxLayout()
        for controls in (self.zoom_controls, self.export_controls):
            controls.setSpacing(2)
            self.tool_row.addLayout(controls)

        def button(controls, text, tip, action):
            control = QPushButton(text, self.toolbar)
            control.setAutoDefault(False)
            control.setCursor(Qt.CursorShape.PointingHandCursor)
            control.setToolTip(tip)
            control.setAccessibleName(tip)
            control.clicked.connect(action)
            controls.addWidget(control)
            return control

        self.smaller = button(self.zoom_controls, "A-", "缩小字号 (Ctrl+-)", lambda: self.set_font_size(self.font_size - 1))
        self.size_label = QLabel(self.toolbar)
        self.size_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.zoom_controls.addWidget(self.size_label)
        self.larger = button(self.zoom_controls, "A+", "放大字号 (Ctrl+=)", lambda: self.set_font_size(self.font_size + 1))
        self.zoom_controls.addStretch()
        self.export_controls.addStretch()
        self.copy_markdown_button = button(self.export_controls, "复制 Markdown", "复制原始 Markdown", self.copy_markdown)
        self.export_md_button = button(self.export_controls, "导出 .md", "保存 Markdown 文件", lambda: self._export("md"))
        self.export_png_button = button(self.export_controls, "导出长图", "保存 2× PNG 长图", lambda: self._export("png"))
        self._sync_font_controls()
        self.latest = PaperPlaneButton(self)
        bar = self.editor.verticalScrollBar()
        self.latest.clicked.connect(lambda: bar.setValue(bar.maximum()))
        bar.valueChanged.connect(self._update_latest)
        bar.rangeChanged.connect(self._update_latest)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, self.latest.height())
        layout.addWidget(self.toolbar)
        layout.addWidget(self.editor, 1)
        self.latest.hide()
        self._sized = False
        self.set_material("daylight")

    def _sync_font_controls(self):
        self.size_label.setText(f"{self.font_size} px")
        self.smaller.setEnabled(self.font_size > 12)
        self.larger.setEnabled(self.font_size < 26)

    def set_font_size(self, value):
        value = max(12, min(26, value))
        if self.font_size != value:
            self.font_size = value
            self._sync_font_controls()
            self.settings.setValue("reader/font_size", value)
            self.settings.sync()
            if self.turn is not None:
                self.refresh(self.turn)

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind in (QEvent.Type.KeyPress, QEvent.Type.Wheel) and event.modifiers() & Qt.ControlModifier:
            if event.modifiers() & (Qt.AltModifier | Qt.MetaModifier):
                return super().eventFilter(watched, event)
            if kind == QEvent.Type.Wheel:
                # High-resolution wheels deliver fractions of a 120-unit notch.
                self._wheel_remainder += event.angleDelta().y() or event.pixelDelta().y() * 3
                steps = math.trunc(self._wheel_remainder / 120)
                self._wheel_remainder -= steps * 120
                self.set_font_size(self.font_size + steps)
            elif event.key() in (Qt.Key_Equal, Qt.Key_Plus):
                self.set_font_size(self.font_size + 1)
            elif event.key() == Qt.Key_Minus:
                self.set_font_size(self.font_size - 1)
            elif event.key() == Qt.Key_0:
                self.set_font_size(16)
            else:
                return super().eventFilter(watched, event)
            event.accept()
            return True
        return super().eventFilter(watched, event)

    def copy_markdown(self):
        if self.turn is not None and self.turn.body:
            QApplication.clipboard().setText(self.turn.body)
            button = self.copy_markdown_button
            QToolTip.showText(button.mapToGlobal(button.rect().center()), "已复制 Markdown", button, msecShowTime=1200)

    def _export(self, extension):
        from PySide6.QtCore import QIODevice, QSaveFile

        turn = self.turn
        if turn is None or not turn.body:
            return
        markdown, material, mode, font_size = turn.body, self.material, turn.mode, self.font_size
        file_filter = "Markdown (*.md)" if extension == "md" else "PNG (*.png)"
        dialog = QFileDialog(self, "导出回答", f"Glossa 回答.{extension}", file_filter)
        dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
        dialog.setDefaultSuffix(extension)
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted or self.turn is not turn:
                return
            path = dialog.selectedFiles()[0]
        finally:
            dialog.deleteLater()
        output = QSaveFile(path)
        try:
            if not output.open(QIODevice.OpenModeFlag.WriteOnly):
                raise OSError(output.errorString())
            if extension == "md":
                data = markdown.encode("utf-8")
                if output.write(data) != len(data):
                    raise OSError(output.errorString())
            else:
                card = render_answer_card_image(markdown, material, mode, font_size=font_size)
                if not card.save(output, "PNG"):
                    raise OSError(output.errorString())
            if not output.commit():
                raise OSError(output.errorString())
        except (OSError, MemoryError, OverflowError) as error:
            output.cancelWriting()
            QToolTip.showText(self.toolbar.mapToGlobal(self.toolbar.rect().center()),
                              f"导出失败：{error}", self.toolbar)

    def _update_latest(self, *_):
        self.latest.setVisible(not at_latest(self.editor))

    def set_material(self, material, *, refresh=True):
        if self.material == material:
            return
        self.material = material
        self.latest.set_material(material)
        palette = get_palette(material)
        self.setStyleSheet(f"""
            QDialog, QTextEdit {{ background: {palette.paper}; color: {palette.ink}; }}
            QFrame#readerToolbar {{ background: {palette.paper}; border-bottom: 1px solid {palette.rule}; }}
            #readerToolbar QLabel, #readerToolbar QPushButton {{
                background: {palette.paper}; color: {palette.ink_muted}; font-size: 12px;
            }}
            #readerToolbar QPushButton {{ border: 1px solid {palette.paper}; padding: 4px 6px; border-radius: 3px; }}
            #readerToolbar QPushButton:hover {{ background: {palette.paper_card}; color: {palette.ink}; }}
            #readerToolbar QPushButton:focus {{ border-color: {palette.border}; }}
            #readerToolbar QPushButton:pressed {{ background: {palette.paper_deep}; }}
            #readerToolbar QPushButton:disabled {{ color: {palette.border}; }}
            QToolTip {{ background-color: {palette.paper_card}; color: {palette.ink}; border: 1px solid {palette.rule}; }}
        """)
        self.setWindowTitle("Glossa · 全文阅读" + (" · 临时会话" if material == "carbon" else ""))
        if refresh and self.turn is not None:
            self.refresh(self.turn)

    def open_turn(self, turn, material, area):
        changed = self.turn is not turn
        self.turn = turn
        self.set_material(material, refresh=False)
        if area is not None and not self._sized:
            self.resize(min(940, int(area.width() * .78)), min(840, int(area.height() * .82)))
            self.move(area.center() - self.rect().center())
            self._sized = True
        self.show()
        self.refresh(turn)
        if changed:
            self.editor.verticalScrollBar().setValue(0)
        self.raise_()
        self.activateWindow()

    def refresh(self, turn, *, streaming=False):
        if self.turn is not turn or not self.isVisible():
            return
        position = scroll_snapshot(self.editor)
        style = rich_text_style(self.material, pixel_size=self.font_size, center=False,
                                max_image_width=max(80, self.editor.viewport().width() - 32))
        for button in (self.copy_markdown_button, self.export_md_button, self.export_png_button):
            button.setEnabled(bool(turn.body))
        self.editor.render_answer(turn.body, style, streaming=streaming)
        restore_scroll(self.editor, position)
        self._update_latest()

    def clear_turn(self):
        self.hide()
        self.turn = None
        self.editor.clear_fades()
        self.editor.copy_links.blocks.clear()
        previous = self.editor.document()
        owned = previous.parent() is self.editor
        document = QTextDocument(self.editor)
        document.setDocumentMargin(12)
        self.editor.setDocument(document)
        if owned:
            previous.deleteLater()

    def event(self, event):
        handled = super().event(event)
        if event.type() == QEvent.Type.DevicePixelRatioChange and getattr(self, "turn", None) is not None:
            self.refresh(self.turn)
        return handled

    def resizeEvent(self, event):
        super().resizeEvent(event)
        tool_width = self.width() - self.layout().contentsMargins().left() - self.layout().contentsMargins().right()
        controls_width = self.zoom_controls.sizeHint().width() + self.export_controls.sizeHint().width() + 10
        self.tool_row.setDirection(QBoxLayout.Direction.TopToBottom if tool_width < controls_width
                                   else QBoxLayout.Direction.LeftToRight)
        self.toolbar.setMinimumWidth(max(self.zoom_controls.minimumSize().width(),
                                         self.export_controls.minimumSize().width()) + 8)
        self.latest.move(round(self.width() * .75 - self.latest.width() / 2),
                         self.height() - self.latest.height())
        if self.turn is not None:
            self.refresh(self.turn)


class ConversationChrome(QWidget):
    """Frameless conversation surface anchored to Glossa's free side."""

    attach_requested = Signal()
    send_requested = Signal()
    stop_requested = Signal()
    body_toggle_requested = Signal()
    expand_requested = Signal()
    sources_requested = Signal()
    escape_requested = Signal()
    geometry_changed = Signal()
    files_dropped = Signal(object)
    temporary_requested = Signal()

    DEFAULT_WIDTH = 500

    def __init__(self, owner: QWidget, bubble: QWidget):
        super().__init__(
            owner,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setObjectName("conversationChrome")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setAcceptDrops(True)
        self.setFixedWidth(self.DEFAULT_WIDTH)

        self._material = "daylight"
        self._drag_hover = False
        self._busy = False
        self._time_phase = 0.04
        self._light_intensity = 0.0
        self._last_light_tick = time.monotonic()
        self.bubble = bubble
        self.bubble.setParent(self)
        self.bubble.setProperty("managedByLayout", True)

        outer = QVBoxLayout(self)
        # The desktop anchor owns the native window geometry. Letting Qt also
        # enforce a changing minimum height can strand a Windows layered window
        # on its last presented frame when the status wraps or the bubble grows.
        outer.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        outer.setContentsMargins(16, 6, 11, 9)
        outer.setSpacing(5)
        outer.addStretch(1)
        outer.addWidget(self.bubble, 0, Qt.AlignmentFlag.AlignHCenter)

        self._temporary_mode = False
        self._session_switching = False

        self.session_bar = QFrame(self)
        self.session_bar.setObjectName("sessionBar")
        self.session_bar.setProperty("temporary", "false")
        self.session_bar.setStyleSheet(qss("session_bar", self._material))
        session_layout = QHBoxLayout(self.session_bar)
        session_layout.setContentsMargins(2, 1, 0, 1)
        session_layout.setSpacing(6)
        self.session_label = QLabel("临时会话 · 不保存记录与日志", self.session_bar)
        session_layout.addWidget(self.session_label, 1)
        self.session_button = LedgerPillButton("退出临时会话", self.session_bar)
        self.session_button.clicked.connect(self.temporary_requested)
        self.session_button.setToolTip("退出后清空本次记录和日志，恢复普通会话。")
        session_layout.addWidget(self.session_button)

        self.status_strip = TurnStatusStrip(self)
        self.status_strip.body_toggle_button.setParent(self.bubble)
        self.status_strip.stop_requested.connect(self.stop_requested)
        self.status_strip.body_toggle_requested.connect(self.body_toggle_requested)
        self.status_strip.expand_requested.connect(self.expand_requested)
        self.status_strip.sources_requested.connect(self.sources_requested)
        self.status_strip.layout_mode_changed.connect(self._sync_header_visibility)

        self.attachment_bar = QFrame(self)
        self.attachment_bar.setObjectName("attachmentBar")
        self.attachment_bar.setStyleSheet(qss("attachment_bar", self._material))
        self.attachment_layout = QHBoxLayout(self.attachment_bar)
        self.attachment_layout.setContentsMargins(2, 2, 2, 2)
        self.attachment_layout.setSpacing(5)
        self.attachment_bar.hide()
        outer.addWidget(self.attachment_bar)
        outer.addWidget(self.status_strip)
        outer.addWidget(self.session_bar)

        self.composer = ComposerWellFrame(self)
        self.composer.setObjectName("composerFrame")
        self.composer.setStyleSheet(qss("composer", self._material))
        entry_row = QHBoxLayout(self.composer)
        entry_row.setContentsMargins(6, 5, 6, 5)
        entry_row.setSpacing(7)

        self.strata_button = StrataButton(self.composer)
        entry_row.addWidget(self.strata_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.attachment_button = AttachIconButton("＋", self.composer)
        self.attachment_button.setObjectName("attachmentButton")
        self.attachment_button.setFixedSize(30, 30)
        self.attachment_button.setToolTip("添加附件，也可拖入文件或在输入框按 Ctrl+V 粘贴截图")
        self.attachment_button.clicked.connect(self.attach_requested)
        entry_row.addWidget(self.attachment_button, 0, Qt.AlignmentFlag.AlignVCenter)

        self.entry = AutoGrowTextEdit(self.composer)
        self.entry.setObjectName("composerEntry")
        self.entry.setAccessibleName("消息输入框")
        entry_font = self.font()
        entry_font.setPointSize(10)
        self.entry.setFont(entry_font)
        self.entry.returnPressed.connect(self.send_requested)
        self.entry.escape_requested.connect(self.escape_requested)
        self.entry.height_changed.connect(lambda _height: self._content_geometry_changed())
        entry_row.addWidget(self.entry, 1, Qt.AlignmentFlag.AlignVCenter)

        self.send_button = ClockHandSendButton("↑", self.composer)
        self.send_button.setObjectName("sendButton")
        self.send_button.setFixedSize(32, 32)
        self.send_button.setToolTip("发送；Shift+Enter 换行")
        self.send_button.clicked.connect(self.send_requested)
        entry_row.addWidget(self.send_button, 0, Qt.AlignmentFlag.AlignVCenter)
        outer.addWidget(self.composer)

        self.bubble.hide()
        self.session_bar.hide()
        self.status_strip.hide()
        self.composer.hide()

    def _sync_header_visibility(self) -> None:
        if not self.composer.isHidden():
            self.status_strip.setVisible(self.status_strip.has_active_content())
            self._content_geometry_changed()

    def apply_material(self, material: str, *, mode: str | None = None) -> None:
        self._material = material or "daylight"
        self.session_bar.setStyleSheet(qss("session_bar", self._material))
        self.session_button.set_material(self._material)
        self.status_strip.apply_material(self._material, mode=mode)
        self.attachment_bar.setStyleSheet(qss("attachment_bar", self._material))
        self.composer.setStyleSheet(qss("composer", self._material))
        self.composer.set_material(self._material)
        self.entry.set_command_material(self._material)
        self.strata_button.set_material(self._material)
        self.attachment_button.set_material(self._material)
        self.send_button.set_material(self._material)
        set_mat = getattr(self.bubble, "set_material", None)
        if callable(set_mat):
            set_mat(self._material)
        self.update()

    def set_body_visible(self, visible: bool) -> None:
        target = bool(visible)
        button = self.status_strip.body_toggle_button
        if target:
            if button.parentWidget() is not self.bubble:
                button.setParent(self.bubble)
            button.adjustSize()
            button.move(self.bubble.width() - button.width() - 16, 2)
            button.show()
            button.raise_()
        elif self.status_strip._body_collapsed and self.status_strip._body_available:
            if button.parentWidget() is not self.status_strip:
                insert_at = self.status_strip.status_row.indexOf(self.status_strip.expand_button) + 1
                if insert_at <= 0:
                    insert_at = self.status_strip.status_row.count()
                self.status_strip.status_row.insertWidget(insert_at, button)
            button.show()
        changed = (not self.bubble.isHidden()) != target
        if changed:
            self.bubble.setVisible(target)
        if target or changed:
            self._content_geometry_changed()

    def show_conversation_controls(self) -> None:
        self.session_bar.setVisible(self._temporary_mode)
        self.status_strip.setVisible(self.status_strip.has_active_content())
        self.composer.show()
        self.attachment_bar.setVisible(self.attachment_layout.count() > 0)
        self._content_geometry_changed()
        self.update()

    def hide_all(self) -> None:
        self.hide()

    def focus_entry(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()
        self.entry.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def set_busy(self, busy: bool) -> None:
        was_busy = self._busy
        self._busy = bool(busy)
        if self._busy and not was_busy and self._light_intensity <= 0.01:
            # Start each generation cycle poetically at Dawn
            self._time_phase = 0.04
            self._last_light_tick = time.monotonic()
        if not animations_enabled():
            self._light_intensity = 1.0 if self._busy else 0.0
            if self._busy:
                self._time_phase = 0.58
            self.composer.set_time_light(self._time_phase, self._light_intensity)
        enabled = not self._session_switching
        self.entry.setEnabled(enabled)
        self.strata_button.setEnabled(enabled and not busy)
        self.attachment_button.setEnabled(enabled)
        self.send_button.setEnabled(enabled and not busy and bool(self.entry.text().strip() or self.attachment_layout.count()))
        self.status_strip.set_busy(busy)
        self.session_button.setEnabled(not self._session_switching and (self._temporary_mode or not busy))
        self.update()

    def tick_time_light(self, now: float, *, busy: bool = False) -> None:
        """Advance diurnal solar light-and-shadow animation on the dialog deck while generating."""
        dt = max(0.001, min(0.05, float(now) - self._last_light_tick))
        self._last_light_tick = float(now)
        target_busy = bool(busy)
        dirty = False

        if self._busy != target_busy:
            if target_busy and self._light_intensity <= 0.01:
                self._time_phase = 0.04
            self._busy = target_busy
            dirty = True

        if not animations_enabled():
            target_intensity = 1.0 if self._busy else 0.0
            if abs(self._light_intensity - target_intensity) > 1e-4:
                self._light_intensity = target_intensity
                if self._busy:
                    self._time_phase = 0.58
                self.composer.set_time_light(self._time_phase, self._light_intensity)
                dirty = True
            if dirty and self.isVisible():
                self.update()
            return

        if self._busy:
            if self._light_intensity < 1.0:
                self._light_intensity = min(1.0, self._light_intensity + dt * 2.2)
            # One full Dawn -> Noon -> Sunset -> Twilight solar day every ~9.1 seconds
            self._time_phase = (self._time_phase + dt * 0.11) % 1.0
            dirty = True
        elif self._light_intensity > 0.0:
            self._light_intensity = max(0.0, self._light_intensity - dt * 1.8)
            self._time_phase = (self._time_phase + dt * 0.055) % 1.0
            dirty = True

        if dirty:
            self.composer.set_time_light(self._time_phase, self._light_intensity)
            if self.isVisible():
                self.update()

    def set_temporary_mode(self, active: bool, switching: bool = False) -> None:
        self._temporary_mode = bool(active)
        self._session_switching = bool(switching)
        self.session_bar.setProperty("temporary", "true" if active else "false")
        style = self.session_bar.style()
        style.unpolish(self.session_bar)
        style.polish(self.session_bar)
        self.session_bar.setVisible(active and not self.composer.isHidden())
        self.session_button.setText("正在退出…" if switching else "退出临时会话")
        self.session_button.setEnabled(not switching)
        self._content_geometry_changed()
        self.update()

    def _content_geometry_changed(self):
        self.layout().activate()
        self.geometry_changed.emit()

    def hasHeightForWidth(self) -> bool:
        # The anchor already measures the wrapped column at its assigned width.
        # A second native height negotiation can reject the anchored rectangle.
        return False

    def event(self, event):
        handled = super().event(event)
        if event.type() == QEvent.Type.LayoutRequest and self.isVisible():
            # QLabel wrapping can change after a token count or phrase update.
            self.geometry_changed.emit()
        elif event.type() == QEvent.Type.DevicePixelRatioChange and hasattr(self, "bubble") and self.bubble.rich:
            self.bubble.set_text(self.bubble._raw_text)
        return handled

    def dragEnterEvent(self, event: QDragEnterEvent):
        local_files = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if local_files and not self._session_switching:
            self._drag_hover = True
            self.update()
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent):
        self._drag_hover = False
        self.update()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent):
        self._drag_hover = False
        self.update()
        local_files = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if self._session_switching or not local_files:
            event.ignore()
            return
        self.files_dropped.emit(local_files)
        event.acceptProposedAction()

    def _deck_rect(self) -> QRectF | None:
        controls = [
            w for w in (self.session_bar, self.status_strip, self.attachment_bar, self.composer)
            if not w.isHidden()
        ]
        if not controls:
            return None
        top = min(w.geometry().top() for w in controls)
        bottom = max(w.geometry().bottom() for w in controls)
        return QRectF(4.0, float(top - 5), float(self.width() - 8), float(bottom - top + 12))

    def paintEvent(self, event):
        super().paintEvent(event)
        deck = self._deck_rect()
        if deck is None:
            return
        p = get_palette(self._material)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # L0: Soft crystal drop shadow
        sovereign = p.name == "sovereign"
        for idx, (dy, spread, alpha) in enumerate(((5.5, 3.8, 18), (2.6, 1.6, 22), (1.0, 0.6, 26))):
            s_rect = deck.adjusted(-spread, dy - spread * 0.35, spread, dy + spread)
            painter.setPen(Qt.PenStyle.NoPen)
            if sovereign:
                shadow_col = QColor(14, 18, 28, alpha + 5)
            elif p.name == "carbon":
                shadow_col = QColor(28, 38, 50, max(9, alpha - 4))
            else:
                shadow_col = QColor(34, 16, 24, alpha)
            painter.setBrush(shadow_col)
            painter.drawRoundedRect(s_rect, 15.0 + idx, 15.0 + idx)

        # L1: Unified Opaque Glazed Porcelain Deck
        clip = QPainterPath()
        clip.addRoundedRect(deck, 14.0, 14.0)
        painter.save()
        painter.setClipPath(clip)

        grad = QLinearGradient(deck.topLeft(), deck.bottomRight())
        if sovereign:
            grad.setColorAt(0.0, QColor(237, 241, 247, 255))
            grad.setColorAt(0.54, QColor(227, 233, 242, 255))
            grad.setColorAt(1.0, QColor(213, 221, 232, 255))
        elif p.name == "carbon":
            grad.setColorAt(0.0, QColor(227, 234, 241, 255))
            grad.setColorAt(1.0, QColor(210, 220, 230, 255))
        elif p.name == "lamplit":
            grad.setColorAt(0.0, QColor(237, 221, 195, 255))
            grad.setColorAt(1.0, QColor(218, 196, 166, 255))
        else:
            grad.setColorAt(0.0, QColor(239, 226, 208, 255))
            grad.setColorAt(1.0, QColor(223, 207, 188, 255))
        painter.fillPath(clip, grad)

        # Subtle diagonal crystal-glaze reflection
        sheen = QLinearGradient(deck.topLeft(), QPointF(deck.left() + deck.width() * 0.74, deck.bottom()))
        if sovereign:
            sheen.setColorAt(0.0, QColor(255, 255, 255, 118))
            sheen.setColorAt(0.28, QColor(230, 242, 255, 34))
            sheen.setColorAt(0.46, QColor(255, 255, 255, 0))
            sheen.setColorAt(0.66, QColor(22, 28, 42, 12))
            sheen.setColorAt(0.78, QColor(246, 250, 255, 48))
            sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
        elif p.name == "carbon":
            sheen.setColorAt(0.0, QColor(255, 255, 255, 92))
            sheen.setColorAt(0.28, QColor(255, 255, 255, 24))
            sheen.setColorAt(0.46, QColor(255, 255, 255, 0))
            sheen.setColorAt(0.76, QColor(255, 255, 255, 34))
            sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
        else:
            sheen.setColorAt(0.0, QColor(255, 250, 238, 98))
            sheen.setColorAt(0.28, QColor(255, 248, 232, 28))
            sheen.setColorAt(0.46, QColor(255, 248, 232, 0))
            sheen.setColorAt(0.66, QColor(80, 52, 36, 10))
            sheen.setColorAt(0.78, QColor(255, 250, 240, 42))
            sheen.setColorAt(1.0, QColor(255, 250, 240, 0))
        painter.fillPath(clip, sheen)

        # Time-passing full-canvas atmospheric horizon sky-light while Glossa is generating (zero vertical stripes!)
        inten = self._light_intensity
        solar: SolarLightState | None = None
        if inten > 0.005:
            carbon = p.name == "carbon"
            solar = compute_solar_state(self._time_phase, carbon=carbon, sovereign=sovereign)
            sun_px = deck.left() + solar.sun_x * deck.width()
            lr, lg, lb = solar.light_rgb
            gr, gg, gb = solar.glow_rgb
            sr, sg, sb = solar.shadow_rgb

            if solar.day_strength > 0.01:
                # 1. Smooth full-canvas directional sky-to-shadow wash across the entire porcelain deck
                horizon_weight = 0.25 + 0.75 * (1.0 - solar.altitude)
                if solar.sun_x < 0.5:
                    sky_wash = QLinearGradient(deck.left(), deck.top(), deck.right(), deck.bottom())
                else:
                    sky_wash = QLinearGradient(deck.right(), deck.top(), deck.left(), deck.bottom())
                sky_wash.setColorAt(0.0, QColor(gr, gg, gb, int(round(108 * inten * solar.day_strength))))
                sky_wash.setColorAt(0.38, QColor(lr, lg, lb, int(round(44 * inten * solar.day_strength))))
                sky_wash.setColorAt(0.72, QColor(sr, sg, sb, int(round(28 * inten * solar.day_strength * horizon_weight))))
                sky_wash.setColorAt(1.0, QColor(sr, sg, sb, int(round(86 * inten * solar.day_strength * horizon_weight))))
                painter.fillPath(clip, sky_wash)

                # 2. Wide, ultra-soft elliptical horizon dome bloom (glides gently left -> zenith -> right)
                painter.save()
                sun_y = deck.top() - 6.0 + (1.0 - solar.altitude) * 18.0
                painter.translate(sun_px, sun_y)
                painter.scale(1.65, 0.78)
                bloom = QRadialGradient(QPointF(0.0, 0.0), max(deck.width() * 0.42, 190.0))
                bloom.setColorAt(0.0, QColor(lr, lg, lb, int(round(145 * inten * solar.day_strength))))
                bloom.setColorAt(0.46, QColor(gr, gg, gb, int(round(68 * inten * solar.day_strength))))
                bloom.setColorAt(1.0, QColor(gr, gg, gb, 0))
                painter.fillRect(QRectF(-500.0, -240.0, 1000.0, 480.0), bloom)
                painter.restore()

            # 3. Velvety twilight dusk veil as evening settles before dawn returns smoothly on the left
            if solar.dusk_strength > 0.01:
                vr, vg, vb = solar.veil_rgb
                painter.fillPath(clip, QColor(vr, vg, vb, int(round(66 * inten * solar.dusk_strength))))
                if solar.day_strength < 0.25:
                    # Soft champagne-silver moonbeam resting along the upper-center arc during deepest twilight
                    twi_k = 1.0 - solar.day_strength / 0.25
                    painter.save()
                    painter.translate(deck.center().x(), deck.top() - 4.0)
                    painter.scale(1.8, 0.72)
                    star_glow = QRadialGradient(QPointF(0.0, 0.0), deck.width() * 0.34)
                    sc = (242, 248, 255) if sovereign else ((224, 238, 252) if carbon else (252, 244, 228))
                    twi_a = int(round(92 * inten * solar.dusk_strength * twi_k))
                    star_glow.setColorAt(0.0, QColor(*sc, twi_a))
                    star_glow.setColorAt(0.55, QColor(*sc, int(round(twi_a * 0.35))))
                    star_glow.setColorAt(1.0, QColor(*sc, 0))
                    painter.fillRect(QRectF(-400.0, -180.0, 800.0, 360.0), star_glow)
                    painter.restore()

        # Subtle divider in a temporary session with active status
        if (
            not self.session_bar.isHidden()
            and not self.status_strip.isHidden()
            and self.status_strip.has_active_content()
        ):
            div_y = float(self.session_bar.geometry().bottom() + 2)
            rule_col = QColor(142, 158, 174, 110) if p.name == "carbon" else QColor(166, 136, 98, 96)
            painter.setPen(QPen(rule_col, 0.9, Qt.PenStyle.DashLine if p.name == "carbon" else Qt.PenStyle.SolidLine))
            painter.drawLine(QPointF(deck.left() + 12.0, div_y), QPointF(deck.right() - 12.0, div_y))

        painter.restore()

        # L2: Glazed bevel rim (catches moving sun or sovereign crimson causality thread while generating)
        if p.name == "carbon":
            border_pen = QPen(QColor(130, 148, 166, 224), 1.25, Qt.PenStyle.DashLine)
            border_pen.setDashPattern([5.0, 3.0])
        elif solar is not None and inten > 0.005:
            sun_px = deck.left() + solar.sun_x * deck.width()
            gx_center = _lerp(deck.center().x(), sun_px, _smoothstep(0.0, 0.24, solar.day_strength))
            lr, lg, lb = solar.light_rgb
            gr, gg, gb = solar.glow_rgb
            if sovereign:
                # Keep outer bevel architectural platinum-to-obsidian (never flooding sides red)
                rim_grad = QRadialGradient(QPointF(gx_center, deck.top()), max(deck.width() * 0.36, 150.0))
                rim_grad.setColorAt(0.0, QColor(255, 250, 251, 250))
                rim_grad.setColorAt(0.24, QColor(194, 48, 64, 210))
                rim_grad.setColorAt(0.58, QColor(142, 156, 178, 242))
                rim_grad.setColorAt(1.0, QColor(42, 48, 62, 248))
            else:
                rim_grad = QRadialGradient(QPointF(gx_center, deck.top()), max(deck.width() * 0.66, 240.0))
                rim_grad.setColorAt(0.0, QColor(lr, lg, lb, 248))
                rim_grad.setColorAt(0.46, QColor(gr, gg, gb, 238))
                rim_grad.setColorAt(1.0, QColor(126, 94, 68, 242))
            border_pen = QPen(rim_grad, 1.32 if sovereign else 1.35)
        elif sovereign:
            rim_grad = QLinearGradient(deck.topLeft(), deck.bottomRight())
            rim_grad.setColorAt(0.0, QColor(252, 254, 255, 248))
            rim_grad.setColorAt(0.36, QColor(144, 158, 178, 240))
            rim_grad.setColorAt(0.80, QColor(50, 58, 74, 244))
            rim_grad.setColorAt(1.0, QColor(30, 35, 46, 248))
            border_pen = QPen(rim_grad, 1.3)
        else:
            rim_grad = QLinearGradient(deck.topLeft(), deck.bottomRight())
            rim_grad.setColorAt(0.0, QColor(255, 247, 230, 242))
            rim_grad.setColorAt(0.40, QColor(194, 160, 118, 236))
            rim_grad.setColorAt(1.0, QColor(126, 94, 68, 238))
            border_pen = QPen(rim_grad, 1.25)
        painter.setPen(border_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(deck, 14.0, 14.0)

        # Top-edge delicate highlight (travels smoothly while generating; subtle crimson seal bar in sovereign idle)
        if solar is not None and inten > 0.005:
            sun_px = deck.left() + solar.sun_x * deck.width()
            gx_center = _lerp(deck.center().x(), sun_px, _smoothstep(0.0, 0.24, solar.day_strength))
            lr, lg, lb = solar.light_rgb
            gr, gg, gb = solar.glow_rgb
            span = max(92.0, deck.width() * 0.28) if sovereign else max(120.0, deck.width() * 0.38)
            x1 = max(deck.left() + 14.0, gx_center - span)
            x2 = min(deck.right() - 14.0, gx_center + span)
            if x2 > x1 + 8.0:
                glint = QLinearGradient(x1, deck.top(), x2, deck.top())
                peak = int(round(248 * inten * max(0.42, solar.day_strength)))
                if sovereign:
                    glint.setColorAt(0.0, QColor(196, 38, 54, 0))
                    glint.setColorAt(0.28, QColor(196, 38, 54, int(round(peak * 0.88))))
                    glint.setColorAt(0.50, QColor(255, 248, 249, peak))
                    glint.setColorAt(0.72, QColor(196, 38, 54, int(round(peak * 0.88))))
                    glint.setColorAt(1.0, QColor(196, 38, 54, 0))
                else:
                    glint.setColorAt(0.0, QColor(gr, gg, gb, 0))
                    glint.setColorAt(0.5, QColor(lr, lg, lb, peak))
                    glint.setColorAt(1.0, QColor(gr, gg, gb, 0))
                painter.setPen(QPen(glint, 1.65 if sovereign else 1.55, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                painter.drawLine(QPointF(x1, deck.top() + 0.8), QPointF(x2, deck.top() + 0.8))
        elif sovereign:
            # Quiet 24px surgical crimson arbiter seal + pure frost-white upper glint
            seal_x1 = deck.left() + 18.0
            seal_x2 = min(deck.right() - 36.0, seal_x1 + 24.0)
            seal_grad = QLinearGradient(seal_x1, deck.top(), seal_x2, deck.top())
            seal_grad.setColorAt(0.0, QColor(158, 30, 44, 195))
            seal_grad.setColorAt(0.5, QColor(206, 42, 60, 240))
            seal_grad.setColorAt(1.0, QColor(158, 30, 44, 0))
            painter.setPen(QPen(seal_grad, 1.75, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(QPointF(seal_x1, deck.top() + 0.75), QPointF(seal_x2, deck.top() + 0.75))

            deck_glint = QLinearGradient(seal_x2 + 4.0, deck.top(), deck.right() - 16.0, deck.top())
            deck_glint.setColorAt(0.0, QColor(255, 255, 255, 0))
            deck_glint.setColorAt(0.30, QColor(255, 255, 255, 232))
            deck_glint.setColorAt(0.78, QColor(226, 238, 252, 134))
            deck_glint.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.setPen(QPen(deck_glint, 1.25))
            painter.drawLine(
                QPointF(seal_x2 + 4.0, deck.top() + 0.7),
                QPointF(deck.right() - 16.0, deck.top() + 0.7),
            )
        elif p.name != "carbon":
            deck_glint = QLinearGradient(deck.left() + 16.0, deck.top(), deck.right() - 16.0, deck.top())
            deck_glint.setColorAt(0.0, QColor(255, 251, 240, 0))
            deck_glint.setColorAt(0.32, QColor(255, 251, 240, 212))
            deck_glint.setColorAt(0.75, QColor(254, 245, 226, 122))
            deck_glint.setColorAt(1.0, QColor(255, 251, 240, 0))
            painter.setPen(QPen(deck_glint, 1.2))
            painter.drawLine(
                QPointF(deck.left() + 16.0, deck.top() + 0.7),
                QPointF(deck.right() - 16.0, deck.top() + 0.7),
            )

        # Drag-and-drop highlight overlay
        if self._drag_hover:
            pen = QPen(parse_qcolor(p.margin if sovereign else p.brass), 1.6, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(QColor(244, 248, 254, 185) if sovereign else QColor(252, 244, 228, 175))
            painter.drawRoundedRect(deck.adjusted(2, 2, -2, -2), 13.0, 13.0)
        painter.end()

    def keyPressEvent(self, event: QKeyEvent):
        if event.key() == Qt.Key.Key_Escape:
            self.escape_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class GlossaFocusPanel(QWidget):
    """Frameless frosted-glass focus surface for history, code & sources (file table), and memory."""

    escape_requested = Signal()
    clear_history_requested = Signal()
    clear_sources_requested = Signal()
    memory_refresh_requested = Signal()
    memory_save_requested = Signal(str)
    memory_clear_requested = Signal()
    core_memory_refresh_requested = Signal()
    core_memory_save_requested = Signal(str)
    detach_workspace_requested = Signal()
    redock_workspace_requested = Signal()
    replay_workspace_requested = Signal(object)
    history_more_requested = Signal()
    sources_more_requested = Signal()
    attachment_remove_requested = Signal(object)

    TAB_ORDER = ("history", "code", "memory", "core_memory")
    DEFAULT_WIDTH = 390
    HISTORY_PAGE_SIZE = 30
    SOURCE_PAGE_SIZE = 40
    HISTORY_TEXT_PREVIEW_CHARS = 1800
    SOURCE_TEXT_PREVIEW_CHARS = 1200
    TAB_LABELS = {
        "history": "历史",
        "code": "代码与来源",
        "memory": "记忆",
        "core_memory": "核心",
        "sources": "代码与来源",
    }

    def __init__(self, owner: QWidget):
        super().__init__(
            owner,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setObjectName("focusPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self._material = "daylight"
        self._active_tab_key = "history"
        self._attached_files: list[Path | ClipboardImage] = []
        self._history_turns: list[dict[str, Any]] = []
        self._source_turns: list[dict[str, Any]] = []
        # Compatibility alias for older integrations that inspected the loaded
        # history.  It intentionally contains only pages fetched so far.
        self._turns = self._history_turns
        self._workspace_detached = False
        self._history_dirty = True
        self._sources_dirty = True
        self._history_has_more = False
        self._sources_have_more = False
        self._history_remaining = 0
        self._sources_remaining = 0
        self._legacy_history_pending: list[dict[str, Any]] = []
        self._legacy_source_pending: list[dict[str, Any]] = []
        self._pin_history_to_bottom = True
        self._pin_sources_to_bottom = True
        self._last_history_relayout_width = 0
        self._last_sources_relayout_width = 0

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.card = QFrame(self)
        self.card.setObjectName("focusCard")
        self.card.setStyleSheet(self._style_sheet())
        outer.addWidget(self.card)

        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(14, 12, 14, 13)
        card_layout.setSpacing(9)

        tabs = QHBoxLayout()
        tabs.setSpacing(12)
        self.tab_buttons: dict[str, QPushButton] = {}
        for name in self.TAB_ORDER:
            button = QPushButton(self.TAB_LABELS[name], self.card)
            button.setObjectName("focusTab")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, selected=name: self.set_active_tab(selected))
            self.tab_buttons[name] = button
            tabs.addWidget(button)
        tabs.addStretch(1)
        self.tab_buttons["sources"] = self.tab_buttons["code"]
        card_layout.addLayout(tabs)

        self.stack = QStackedWidget(self.card)
        self.pages: dict[str, QWidget] = {}
        self.pages["history"] = self._build_history_page()
        self.pages["code"] = self._build_code_and_sources_page()
        self.pages["memory"] = self._build_memory_page()
        self.pages["core_memory"] = self._build_core_memory_page()
        self.pages["sources"] = self.pages["code"]
        for name in self.TAB_ORDER:
            self.stack.addWidget(self.pages[name])
        card_layout.addWidget(self.stack, 1)
        self.set_active_tab("history")

    def apply_material(self, material: str) -> None:
        global HISTORY_RICH_STYLE
        self._material = material or "daylight"
        HISTORY_RICH_STYLE = rich_text_style(
            self._material,
            pixel_size=12,
            center=False,
            max_image_width=380.0,
        )
        self.card.setStyleSheet(self._style_sheet())

    def _style_sheet(self) -> str:
        return qss("focus_panel", self._material)

    def _build_history_page(self) -> QWidget:
        page = QWidget(self.stack)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        header = QHBoxLayout()
        hint = QLabel("最近的交谈保存在本地；附件和来源正文不会写入这里。", page)
        hint.setObjectName("pageHint")
        hint.setWordWrap(True)
        header.addWidget(hint, 1)
        self.history_more_button = QPushButton("加载更早", page)
        self.history_more_button.setObjectName("panelAction")
        self.history_more_button.clicked.connect(self._request_more_history)
        self.history_more_button.hide()
        header.addWidget(self.history_more_button)
        clear = QPushButton("清空历史", page)
        clear.setObjectName("panelAction")
        clear.clicked.connect(self.clear_history_requested)
        header.addWidget(clear)
        layout.addLayout(header)

        self.history_search_edit = QLineEdit(page)
        self.history_search_edit.setObjectName("historySearchEdit")
        self.history_search_edit.setPlaceholderText("筛选已加载的历史内容…")
        self.history_search_edit.setClearButtonEnabled(True)
        self.history_search_edit.textChanged.connect(self._filter_history_items)
        layout.addWidget(self.history_search_edit)

        self.history_list = QListWidget(page)
        self.history_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.history_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.history_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.history_list.verticalScrollBar().actionTriggered.connect(self._on_history_user_scrolled)
        layout.addWidget(self.history_list, 1)
        return page

    def _on_history_user_scrolled(self, _action: int) -> None:
        bar = self.history_list.verticalScrollBar()
        self._pin_history_to_bottom = bar.value() >= max(0, bar.maximum() - 12)

    def _on_sources_user_scrolled(self, _action: int) -> None:
        bar = self.sources_list.verticalScrollBar()
        self._pin_sources_to_bottom = bar.value() >= max(0, bar.maximum() - 12)

    def _filter_history_items(self, query: str) -> None:
        needle = (query or "").strip().casefold()
        for idx in range(self.history_list.count()):
            item = self.history_list.item(idx)
            card = self.history_list.itemWidget(item)
            if card is None or not needle:
                item.setHidden(False)
                continue
            texts = [
                str(label.property("sourceText") or label.text() or "")
                for label in card.findChildren(QLabel)
            ]
            matched = any(needle in t.casefold() for t in texts)
            item.setHidden(not matched)

    def _build_code_and_sources_page(self) -> QWidget:
        """Unified '代码与来源' page combining the expandable file table, sources list, and code workspace."""
        page = QWidget(self.stack)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # 1. Expandable attached file table (shown cleanly when files are attached)
        self.attached_files_section = QWidget(page)
        files_col = QVBoxLayout(self.attached_files_section)
        files_col.setContentsMargins(0, 0, 0, 0)
        files_col.setSpacing(4)
        self.attached_files_header = QLabel("本轮文件表", self.attached_files_section)
        self.attached_files_header.setObjectName("fileTableTitle")
        files_col.addWidget(self.attached_files_header)
        self.attached_files_host = QWidget(self.attached_files_section)
        self.attached_files_layout = QVBoxLayout(self.attached_files_host)
        self.attached_files_layout.setContentsMargins(0, 0, 0, 0)
        self.attached_files_layout.setSpacing(0)
        files_col.addWidget(self.attached_files_host)
        self.attached_files_section.hide()
        layout.addWidget(self.attached_files_section)

        # 2. Sources list section
        src_header = QHBoxLayout()
        src_hint = QLabel("来源与文件路径", page)
        src_hint.setObjectName("fileTableTitle")
        src_header.addWidget(src_hint, 1)
        self.sources_more_button = QPushButton("加载更早", page)
        self.sources_more_button.setObjectName("panelAction")
        self.sources_more_button.clicked.connect(self._request_more_sources)
        self.sources_more_button.hide()
        src_header.addWidget(self.sources_more_button)
        clear_src = QPushButton("清空", page)
        clear_src.setObjectName("panelAction")
        clear_src.setToolTip("清除路径和网址")
        clear_src.clicked.connect(self.clear_sources_requested)
        src_header.addWidget(clear_src)
        layout.addLayout(src_header)

        self.sources_list = QListWidget(page)
        self.sources_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.sources_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.sources_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sources_list.verticalScrollBar().actionTriggered.connect(self._on_sources_user_scrolled)
        layout.addWidget(self.sources_list, 1)

        # 3. Embedded code workspace section
        code_header = QHBoxLayout()
        self.workspace_state_label = QLabel("代码视图", page)
        self.workspace_state_label.setObjectName("fileTableTitle")
        code_header.addWidget(self.workspace_state_label, 1)
        self.workspace_detach_button = QPushButton("独立窗口", page)
        self.workspace_detach_button.setObjectName("panelAction")
        self.workspace_detach_button.clicked.connect(self._toggle_workspace_detached)
        code_header.addWidget(self.workspace_detach_button)
        layout.addLayout(code_header)

        self.workspace_host = QWidget(page)
        self.workspace_host_layout = QVBoxLayout(self.workspace_host)
        self.workspace_host_layout.setContentsMargins(0, 0, 0, 0)
        self.workspace_host_layout.setSpacing(0)
        self.workspace_detached_label = QLabel("代码已在独立窗口打开。", self.workspace_host)
        self.workspace_detached_label.setObjectName("workspaceDetached")
        self.workspace_detached_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.workspace_detached_label.hide()
        self.workspace_host_layout.addWidget(self.workspace_detached_label, 1)
        layout.addWidget(self.workspace_host, 1)
        return page

    def set_attached_files(self, paths: Iterable[Path | ClipboardImage]) -> None:
        self._attached_files = list(paths)
        while self.attached_files_layout.count():
            item = self.attached_files_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        if not self._attached_files:
            self.attached_files_section.hide()
            return
        self.attached_files_header.setText(f"本轮文件表 ({len(self._attached_files)})")
        for path in self._attached_files:
            row = QFrame(self.attached_files_host)
            row.setObjectName("fileRow")
            r_layout = QHBoxLayout(row)
            r_layout.setContentsMargins(2, 5, 2, 5)
            r_layout.setSpacing(8)
            name_lbl = QLabel(path.name, row)
            name_lbl.setObjectName("fileRowName")
            name_lbl.setToolTip(str(path))
            r_layout.addWidget(name_lbl, 1)
            meta = "附件"
            try:
                size = len(path.png) if isinstance(path, ClipboardImage) else path.stat().st_size
                if size < 1024:
                    meta = f"{size}B"
                elif size < 1024 * 1024:
                    meta = f"{size / 1024:.1f}KB"
                else:
                    meta = f"{size / (1024 * 1024):.1f}MB"
            except OSError:
                pass
            meta_lbl = QLabel(meta, row)
            meta_lbl.setObjectName("fileRowMeta")
            r_layout.addWidget(meta_lbl)
            rm_btn = QPushButton("×", row)
            rm_btn.setObjectName("panelAction")
            rm_btn.setFixedWidth(22)
            rm_btn.setToolTip(f"移除 {path.name}")
            rm_btn.clicked.connect(lambda _checked=False, target=path: self.attachment_remove_requested.emit(target))
            r_layout.addWidget(rm_btn)
            self.attached_files_layout.addWidget(row)
        self.attached_files_section.show()

    def _build_memory_page(self) -> QWidget:
        page = QWidget(self.stack)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        hint = QLabel("这是每一轮都会注入提示词的长期记忆，可直接修正。", page)
        hint.setObjectName("pageHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.memory_editor = QTextEdit(page)
        self.memory_editor.setObjectName("memoryEditor")
        self.memory_editor.setAcceptRichText(False)
        self.memory_editor.setPlaceholderText("还没有长期记忆。")
        layout.addWidget(self.memory_editor, 1)
        footer = QHBoxLayout()
        self.memory_status = QLabel("尚未读取", page)
        self.memory_status.setObjectName("memoryStatus")
        footer.addWidget(self.memory_status, 1)
        refresh = QPushButton("刷新", page)
        refresh.setObjectName("panelAction")
        refresh.clicked.connect(self.memory_refresh_requested)
        footer.addWidget(refresh)
        clear = QPushButton("清空", page)
        clear.setObjectName("panelAction")
        clear.clicked.connect(self.memory_clear_requested)
        footer.addWidget(clear)
        save = QPushButton("保存", page)
        save.setObjectName("panelAction")
        save.clicked.connect(lambda: self.memory_save_requested.emit(self.memory_editor.toPlainText()))
        footer.addWidget(save)
        layout.addLayout(footer)
        return page

    def _build_core_memory_page(self) -> QWidget:
        page = QWidget(self.stack)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        self.core_memory_scope = "local"
        self.core_memory_hint = QLabel("本地 Glossa 的核心记忆。", page)
        self.core_memory_hint.setObjectName("pageHint")
        self.core_memory_hint.setWordWrap(True)
        layout.addWidget(self.core_memory_hint)
        self.core_memory_editor = QTextEdit(page)
        self.core_memory_editor.setObjectName("coreMemoryEditor")
        self.core_memory_editor.setAcceptRichText(False)
        self.core_memory_editor.setPlaceholderText("还没有核心记忆。")
        layout.addWidget(self.core_memory_editor, 1)
        footer = QHBoxLayout()
        self.core_memory_status = QLabel("尚未读取", page)
        self.core_memory_status.setObjectName("coreMemoryStatus")
        footer.addWidget(self.core_memory_status, 1)
        refresh = QPushButton("刷新", page)
        refresh.setObjectName("panelAction")
        refresh.clicked.connect(self.core_memory_refresh_requested)
        footer.addWidget(refresh)
        save = QPushButton("保存", page)
        save.setObjectName("panelAction")
        self.core_memory_save_button = save
        save.clicked.connect(
            lambda: self.core_memory_save_requested.emit(self.core_memory_editor.toPlainText())
        )
        footer.addWidget(save)
        layout.addLayout(footer)
        return page

    def set_active_tab(self, name: str) -> None:
        selected = name if name in self.pages else "history"
        self._active_tab_key = selected
        self.stack.setCurrentWidget(self.pages[selected])
        active_visual = "code" if selected in {"code", "sources"} else selected
        for key in self.TAB_ORDER:
            button = self.tab_buttons[key]
            button.setProperty("active", "true" if key == active_visual else "false")
            style = button.style()
            style.unpolish(button)
            style.polish(button)
        if selected == "history" and self._history_dirty:
            self._rebuild_history()
        elif selected in {"code", "sources"} and self._sources_dirty:
            self._rebuild_sources()
        if selected == "memory":
            self.memory_refresh_requested.emit()
        elif selected == "core_memory":
            self.core_memory_refresh_requested.emit()

    def active_tab(self) -> str:
        return self._active_tab_key

    def set_turns(self, turns: Iterable[dict[str, Any]]) -> None:
        """Compatibility helper for callers that already hold a finite list."""

        normalized = [dict(turn) for turn in turns if isinstance(turn, dict)]
        source_turns = [turn for turn in normalized if turn.get("evidence")]
        history_start = max(0, len(normalized) - self.HISTORY_PAGE_SIZE)
        source_start = max(0, len(source_turns) - self.SOURCE_PAGE_SIZE)
        self._legacy_history_pending = normalized[:history_start]
        self._legacy_source_pending = source_turns[:source_start]
        self.set_history_page(
            normalized[history_start:],
            reset=True,
            has_more=bool(self._legacy_history_pending),
            remaining=len(self._legacy_history_pending),
        )
        self.set_source_page(
            source_turns[source_start:],
            reset=True,
            has_more=bool(self._legacy_source_pending),
            remaining=len(self._legacy_source_pending),
        )

    def set_history_page(
        self,
        turns: Iterable[dict[str, Any]],
        *,
        reset: bool,
        has_more: bool,
        remaining: int = 0,
    ) -> None:
        page = [dict(turn) for turn in turns if isinstance(turn, dict)]
        if reset:
            self._history_turns = page
            self._turns = self._history_turns
            self.history_list.clear()
            self._pin_history_to_bottom = True
            self._history_dirty = self.active_tab() != "history"
            if not self._history_dirty:
                self._append_history_cards(page)
                self._scroll_list_to_bottom(self.history_list)
        else:
            self._history_turns = page + self._history_turns
            self._turns = self._history_turns
            self._pin_history_to_bottom = False
            if self.active_tab() == "history" and not self._history_dirty:
                self._prepend_history_cards(page)
                self.history_list.scrollToTop()
            else:
                self._history_dirty = True
        self._history_has_more = bool(has_more)
        self._history_remaining = max(0, int(remaining))
        self._refresh_history_more_button()
        if hasattr(self, "history_search_edit") and self.history_search_edit.text():
            self._filter_history_items(self.history_search_edit.text())

    def set_source_page(
        self,
        turns: Iterable[dict[str, Any]],
        *,
        reset: bool,
        has_more: bool,
        remaining: int = 0,
    ) -> None:
        page = [dict(turn) for turn in turns if isinstance(turn, dict) and turn.get("evidence")]
        if reset:
            self._source_turns = page
            self.sources_list.clear()
            self._pin_sources_to_bottom = True
            self._sources_dirty = self.active_tab() not in {"code", "sources"}
            if not self._sources_dirty:
                self._append_source_cards(page)
                self._scroll_list_to_bottom(self.sources_list)
        else:
            self._source_turns = page + self._source_turns
            self._pin_sources_to_bottom = False
            if self.active_tab() in {"code", "sources"} and not self._sources_dirty:
                self._prepend_source_cards(page)
                self.sources_list.scrollToTop()
            else:
                self._sources_dirty = True
        self._sources_have_more = bool(has_more)
        self._sources_remaining = max(0, int(remaining))
        self._refresh_sources_more_button()

    def set_memory(self, summary: str, status: str = "已读取") -> None:
        self.memory_editor.setPlainText(str(summary or ""))
        self.memory_status.setText(status)

    def set_memory_status(self, status: str) -> None:
        self.memory_status.setText(str(status or ""))

    def set_core_memory(self, content: str, status: str = "已读取") -> None:
        self.core_memory_editor.setPlainText(str(content or ""))
        self.core_memory_editor.setReadOnly(False)
        self.core_memory_save_button.setEnabled(True)
        self.core_memory_status.setText(status)

    def select_core_memory_scope(self, scope: str) -> None:
        if self.core_memory_scope == scope:
            return
        self.core_memory_scope = scope
        self.core_memory_hint.setText(
            f"{MODE_LABELS['takeover']}专属记忆，由 Sol 和 Astra 共用。" if scope == "takeover" else "本地 Glossa 的核心记忆。"
        )
        self.core_memory_editor.clear()
        self.core_memory_editor.setReadOnly(True)
        self.core_memory_save_button.setEnabled(False)

    def set_core_memory_status(self, status: str) -> None:
        self.core_memory_status.setText(str(status or ""))

    def attach_workspace(self, workspace: QWidget) -> None:
        if self._workspace_detached:
            return
        workspace.setParent(self.workspace_host)
        workspace.setWindowFlags(Qt.WindowType.Widget)
        if self.workspace_host_layout.indexOf(workspace) < 0:
            self.workspace_host_layout.addWidget(workspace, 1)
        self.workspace_detached_label.hide()
        workspace.show()

    def set_workspace_detached(self, detached: bool) -> None:
        self._workspace_detached = bool(detached)
        self.workspace_detach_button.setText("放回面板" if detached else "独立窗口")
        self.workspace_state_label.setText(
            "代码已在独立窗口打开；关闭窗口或按 Esc 会放回这里。"
            if detached
            else "同一份代码视图，可在这里查看或撕成独立窗口。"
        )
        self.workspace_detached_label.setVisible(detached)

    def _toggle_workspace_detached(self):
        if self._workspace_detached:
            self.redock_workspace_requested.emit()
        else:
            self.detach_workspace_requested.emit()

    def _rebuild_history(self):
        self.history_list.clear()
        self._pin_history_to_bottom = True
        self._append_history_cards(self._history_turns)
        self._history_dirty = False
        self._refresh_history_more_button()
        self._scroll_list_to_bottom(self.history_list)
        if hasattr(self, "history_search_edit") and self.history_search_edit.text():
            self._filter_history_items(self.history_search_edit.text())

    def _append_history_cards(self, turns: Iterable[dict[str, Any]]) -> None:
        for turn in turns:
            self._insert_history_item(turn, "user")
            self._insert_history_item(turn, "assistant")

    def _prepend_history_cards(self, turns: Iterable[dict[str, Any]]) -> None:
        for turn in reversed(list(turns)):
            self._insert_history_item(turn, "assistant", index=0)
            self._insert_history_item(turn, "user", index=0)

    def _target_card_width(self, list_widget: QListWidget) -> int:
        vp_w = list_widget.viewport().width()
        if self.width() >= 280 and vp_w >= 200:
            return max(180, vp_w - 10)
        panel_w = self.width() if self.width() >= 280 else self.DEFAULT_WIDTH
        return max(180, panel_w - 48)

    def _sync_card_item_size(
        self,
        list_widget: QListWidget,
        item: QListWidgetItem,
        card: QWidget,
        *,
        min_height: int = 82,
    ) -> None:
        card_width = self._target_card_width(list_widget)
        margins = card.layout().contentsMargins() if card.layout() is not None else None
        h_margin = (margins.left() + margins.right()) if margins is not None else 22
        inner_width = max(140, card_width - h_margin - 6)
        for label in card.findChildren(QLabel):
            if not label.wordWrap():
                continue
            h_for_w = label.heightForWidth(inner_width)
            if label.textFormat() == Qt.TextFormat.RichText:
                doc = QTextDocument()
                doc.setDefaultFont(label.font())
                doc.setDocumentMargin(max(0, label.margin()))
                doc.setHtml(label.text())
                doc.setTextWidth(inner_width)
                doc_h = int(math.ceil(doc.size().height()))
                label.setMinimumHeight(max(20, h_for_w, doc_h) + 4)
            else:
                label.setMinimumHeight(max(18, h_for_w) + 2)
        if card.layout() is not None:
            card.layout().activate()
            layout_h = card.layout().totalHeightForWidth(card_width)
        else:
            layout_h = 0
        card_h = max(card.sizeHint().height(), layout_h)
        # Add 10px for QListWidget::item vertical padding (3px top + 3px bottom) and border breathing room
        item.setSizeHint(QSize(0, max(min_height, card_h + 10)))

    def _relayout_list_items(self, list_widget: QListWidget, *, min_height: int = 82) -> None:
        for idx in range(list_widget.count()):
            item = list_widget.item(idx)
            card = list_widget.itemWidget(item)
            if item is not None and card is not None:
                self._sync_card_item_size(list_widget, item, card, min_height=min_height)
        list_widget.doItemsLayout()
        list_widget.updateGeometries()

    def _scroll_list_to_bottom(self, list_widget: QListWidget) -> None:
        if list_widget.count() == 0:
            return
        list_widget.doItemsLayout()
        list_widget.updateGeometries()
        list_widget.scrollToBottom()
        bar = list_widget.verticalScrollBar()
        bar.setValue(bar.maximum())

        def _deferred():
            if list_widget.count() == 0:
                return
            is_history = list_widget is self.history_list
            if (is_history and not self._pin_history_to_bottom) or (
                not is_history and not self._pin_sources_to_bottom
            ):
                return
            list_widget.doItemsLayout()
            list_widget.updateGeometries()
            list_widget.scrollToBottom()
            b = list_widget.verticalScrollBar()
            b.setValue(b.maximum())

        QTimer.singleShot(0, _deferred)

    def ensure_latest_visible(self) -> None:
        """Relayout cards for the settled viewport width and keep the bottom card fully in view."""
        if self.history_list.count():
            self._relayout_list_items(self.history_list, min_height=82)
            self._last_history_relayout_width = self._target_card_width(self.history_list)
            if self._pin_history_to_bottom:
                self._scroll_list_to_bottom(self.history_list)
        if self.sources_list.count():
            self._relayout_list_items(self.sources_list, min_height=70)
            self._last_sources_relayout_width = self._target_card_width(self.sources_list)
            if self._pin_sources_to_bottom:
                self._scroll_list_to_bottom(self.sources_list)

    def _insert_history_item(
        self,
        turn: dict[str, Any],
        role: str,
        *,
        index: int | None = None,
    ) -> None:
        item = QListWidgetItem()
        card = self._turn_card(turn, role)
        self._sync_card_item_size(self.history_list, item, card, min_height=82)
        if index is None:
            self.history_list.addItem(item)
        else:
            self.history_list.insertItem(index, item)
        self.history_list.setItemWidget(item, card)
        card._history_item = item

    def _request_more_history(self):
        if self._legacy_history_pending:
            start = max(0, len(self._legacy_history_pending) - self.HISTORY_PAGE_SIZE)
            page = self._legacy_history_pending[start:]
            self._legacy_history_pending = self._legacy_history_pending[:start]
            self.set_history_page(
                page,
                reset=False,
                has_more=bool(self._legacy_history_pending),
                remaining=len(self._legacy_history_pending),
            )
            return
        self.history_more_requested.emit()

    def _refresh_history_more_button(self) -> None:
        text = f"加载更早（{self._history_remaining}）" if self._history_remaining else "加载更早"
        self.history_more_button.setText(text)
        self.history_more_button.setVisible(self._history_has_more)

    def _turn_card(self, turn: dict[str, Any], role: str) -> QWidget:
        card = QFrame(self.history_list)
        card.setObjectName("turnCard")
        card.setProperty("role", role)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(11, 9, 11, 9)
        layout.setSpacing(5)
        is_assistant = role == "assistant"
        role_label = QLabel("Glossa" if is_assistant else "你", card)
        role_label.setObjectName("turnRole")
        layout.addWidget(role_label)
        timestamp = self._display_timestamp(str(turn.get("timestamp") or ""))
        if is_assistant:
            mode = MODE_LABELS[normalize_mode(turn.get("mode"))]
            model = str(turn.get("model") or "")
            latency = max(0, int(turn.get("latency_ms") or 0)) / 1000
            meta_text = f"{timestamp} · {mode} · {model or '未知模型'} · {latency:.1f}s"
        else:
            meta_text = timestamp
        meta = QLabel(meta_text, card)
        meta.setObjectName("turnMeta")
        meta.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(meta)
        evidence = turn.get("evidence")
        evidence_items = [item for item in evidence if isinstance(item, dict)] if isinstance(evidence, list) else []
        badges: list[str] = []
        truncation = turn.get("truncated") if isinstance(turn.get("truncated"), dict) else {}
        if is_assistant:
            non_attachment = [item for item in evidence_items if item.get("kind") != "attachment"]
            if any(item.get("truncated") for item in non_attachment):
                badges.append("回答或来源截断")
            if truncation.get("assistant_text") or turn.get("record_truncated"):
                badges.append("历史记录已裁剪")
        else:
            attachments = [item for item in evidence_items if item.get("kind") == "attachment"]
            if attachments:
                badges.append(f"附件 {len(attachments)}")
            if any(item.get("truncated") for item in attachments):
                badges.append("附件截断")
            if any(item.get("sensitive_content_omitted") for item in attachments):
                badges.append("敏感值打码")
            if truncation.get("user_text"):
                badges.append("历史记录已裁剪")
        if badges:
            badge_label = QLabel(" · ".join(badges), card)
            badge_label.setObjectName("turnMeta")
            layout.addWidget(badge_label)
        text = str(turn.get("assistant_text" if is_assistant else "user_text") or "")
        body, preview, full = self._add_turn_text(layout, card, text, rich=is_assistant)

        if preview != full:
            expand_button = QPushButton("展开全文", card)
            expand_button.setObjectName("cardAction")
            expanded = {"value": False}

            def toggle_full_text():
                expanded["value"] = not expanded["value"]
                self._set_turn_body(body, full if expanded["value"] else preview, rich=is_assistant)
                expand_button.setText("收起全文" if expanded["value"] else "展开全文")
                list_item = getattr(card, "_history_item", None)
                if isinstance(list_item, QListWidgetItem):
                    self._sync_card_item_size(self.history_list, list_item, card, min_height=100)
                    self.history_list.doItemsLayout()
                    self.history_list.updateGeometries()

            expand_button.clicked.connect(toggle_full_text)
            layout.addWidget(expand_button, 0, Qt.AlignmentFlag.AlignRight)

        workspace = turn.get("workspace")
        if is_assistant and isinstance(workspace, dict) and workspace.get("kind") == "code" and workspace.get("content"):
            row = QHBoxLayout()
            warning = []
            if workspace.get("content_truncated"):
                warning.append("代码记录已截断")
            privacy = turn.get("privacy")
            if isinstance(privacy, dict) and privacy.get("sensitive_text_redacted"):
                warning.append("敏感值已打码")
            if warning:
                label = QLabel(" · ".join(warning), card)
                label.setObjectName("turnMeta")
                row.addWidget(label)
            row.addStretch(1)
            button = QPushButton("推回工作区", card)
            button.setObjectName("cardAction")
            button.clicked.connect(
                lambda _checked=False, payload=dict(workspace): self.replay_workspace_requested.emit(payload)
            )
            row.addWidget(button)
            layout.addLayout(row)
        return card

    @classmethod
    def _add_turn_text(
        cls,
        layout: QVBoxLayout,
        card: QWidget,
        text: str,
        *,
        rich: bool = False,
    ) -> tuple[QLabel, str, str]:
        full = text or "（空）"
        if len(full) > cls.HISTORY_TEXT_PREVIEW_CHARS:
            preview = full[: cls.HISTORY_TEXT_PREVIEW_CHARS].rstrip() + "\n…（正文过长，已折叠）"
        else:
            preview = full
        body = QLabel(card)
        body.setObjectName("turnText")
        body.setWordWrap(True)
        body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        if rich:
            body.copy_links = CodeCopyLinks()
            body.full_source = full
            body.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse | Qt.LinksAccessibleByKeyboard)

            def copy_from_history(url):
                if url.startswith(body.copy_links.prefix) and body.copy_preview:
                    # Resolve a clipped block from the stored answer on demand.
                    body.copy_links.blocks = prepare(body.full_source).code
                    body.copy_preview = False
                _activate_answer_link(body, body.copy_links, url)

            body.linkActivated.connect(copy_from_history)
            body.setFont(HISTORY_RICH_STYLE.prose_font())
        cls._set_turn_body(body, preview, rich=rich)
        layout.addWidget(body)
        return body, preview, full

    @staticmethod
    def _set_turn_body(body: QLabel, text: str, *, rich: bool) -> None:
        """Show a history text; Glossa's Markdown/TeX answers are rendered."""
        body.setProperty("sourceText", text)
        if rich and looks_rich(text):
            body.copy_preview = text != body.full_source
            body.setTextFormat(Qt.TextFormat.RichText)
            body.setText(render_html(text, HISTORY_RICH_STYLE, scale=body.devicePixelRatioF(), copy_links=body.copy_links))
        else:
            body.setTextFormat(Qt.TextFormat.PlainText)
            body.setText(text)

    def _rebuild_sources(self):
        self.sources_list.clear()
        self._pin_sources_to_bottom = True
        self._append_source_cards(self._source_turns)
        self._sources_dirty = False
        self._refresh_sources_more_button()
        self._scroll_list_to_bottom(self.sources_list)

    def _append_source_cards(self, turns: Iterable[dict[str, Any]]) -> None:
        for turn in turns:
            self._insert_source_item(turn)

    def _prepend_source_cards(self, turns: Iterable[dict[str, Any]]) -> None:
        for turn in reversed(list(turns)):
            self._insert_source_item(turn, index=0)

    def _insert_source_item(self, turn: dict[str, Any], *, index: int | None = None) -> None:
        evidence = turn.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            return
        item = QListWidgetItem()
        card = QFrame(self.sources_list)
        card.setObjectName("sourceCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(9, 8, 9, 8)
        layout.setSpacing(5)
        timestamp = self._display_timestamp(str(turn.get("timestamp") or ""))
        heading = QLabel(f"{timestamp} · {len(evidence)} 项来源", card)
        heading.setObjectName("turnMeta")
        layout.addWidget(heading)
        for source in evidence:
            if not isinstance(source, dict):
                continue
            description = self._source_description(source)
            if len(description) > self.SOURCE_TEXT_PREVIEW_CHARS:
                description = (
                    description[: self.SOURCE_TEXT_PREVIEW_CHARS].rstrip()
                    + "\n…（来源元数据过长，已折叠）"
                )
            label = QLabel(description, card)
            label.setObjectName("sourceText")
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(label)
        self._sync_card_item_size(self.sources_list, item, card, min_height=70)
        if index is None:
            self.sources_list.addItem(item)
        else:
            self.sources_list.insertItem(index, item)
        self.sources_list.setItemWidget(item, card)

    def _request_more_sources(self):
        if self._legacy_source_pending:
            start = max(0, len(self._legacy_source_pending) - self.SOURCE_PAGE_SIZE)
            page = self._legacy_source_pending[start:]
            self._legacy_source_pending = self._legacy_source_pending[:start]
            self.set_source_page(
                page,
                reset=False,
                has_more=bool(self._legacy_source_pending),
                remaining=len(self._legacy_source_pending),
            )
            return
        self.sources_more_requested.emit()

    def _refresh_sources_more_button(self) -> None:
        text = f"加载更早（{self._sources_remaining}）" if self._sources_remaining else "加载更早"
        self.sources_more_button.setText(text)
        self.sources_more_button.setVisible(self._sources_have_more)

    @staticmethod
    def _source_description(source: dict[str, Any]) -> str:
        kind = str(source.get("kind") or source.get("tool") or "来源")
        label = str(source.get("label") or source.get("name") or source.get("title") or kind)
        location = str(source.get("path") or source.get("url") or "")
        if not location:
            raw_locations = source.get("urls") or source.get("paths")
            if isinstance(raw_locations, list):
                location = "\n".join(str(value) for value in raw_locations[:5] if value)
        facts: list[str] = []
        if source.get("chars_injected") is not None:
            facts.append(f"读入 {int(source.get('chars_injected') or 0):,} 字")
        if source.get("result_count") is not None:
            facts.append(f"{int(source.get('result_count') or 0)} 条结果")
        if source.get("truncated"):
            facts.append("已截断")
        if source.get("sensitive_content_omitted"):
            facts.append("敏感值已打码")
        suffix = " · ".join(facts)
        lines = [label]
        if location:
            lines.append(location)
        if suffix:
            lines.append(suffix)
        return "\n".join(lines)

    @staticmethod
    def _display_timestamp(value: str) -> str:
        try:
            parsed = datetime.fromisoformat(value)
        except (TypeError, ValueError):
            return value[:19] or "未知时间"
        return parsed.astimezone().strftime("%m-%d %H:%M")

    def showEvent(self, event):
        super().showEvent(event)
        if self.width() >= 280 and self.height() >= 180:
            QTimer.singleShot(0, self.ensure_latest_visible)

    def event(self, event):
        handled = super().event(event)
        if event.type() == QEvent.Type.DevicePixelRatioChange and hasattr(self, "history_list"):
            for body in self.history_list.findChildren(QLabel, "turnText"):
                if body.textFormat() == Qt.TextFormat.RichText:
                    self._set_turn_body(body, body.property("sourceText"), rich=True)
        return handled

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.width() < 280 or self.height() < 180:
            return
        target_hist_w = self._target_card_width(self.history_list)
        if self.history_list.count() and abs(target_hist_w - self._last_history_relayout_width) > 2:
            self._relayout_list_items(self.history_list, min_height=82)
            self._last_history_relayout_width = target_hist_w
        if self._pin_history_to_bottom and self.history_list.count():
            self._scroll_list_to_bottom(self.history_list)

        target_src_w = self._target_card_width(self.sources_list)
        if self.sources_list.count() and abs(target_src_w - self._last_sources_relayout_width) > 2:
            self._relayout_list_items(self.sources_list, min_height=70)
            self._last_sources_relayout_width = target_src_w
        if self._pin_sources_to_bottom and self.sources_list.count():
            self._scroll_list_to_bottom(self.sources_list)

    def keyPressEvent(self, event: QKeyEvent):
        if event.key() == Qt.Key.Key_Escape:
            self.escape_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)
