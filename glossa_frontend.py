from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any, Iterable

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDropEvent,
    QFont,
    QFontMetrics,
    QKeyEvent,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
    QTextDocument,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from glossa_theme import (
    evidence_color,
    get_palette,
    parse_qcolor,
    qss,
    rich_text_style,
)
from rich_text import PROSE_FAMILIES, RichTextStyle, looks_rich, render_html


MANUAL_PAUSE_DELAY_SECONDS = 30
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


class IncenseStopButton(QPushButton):
    """Stop button with a burning-incense progress ring during the 30s manual pause window."""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self._progress: float = 0.0
        self._counting_down: bool = False

    def set_incense_progress(self, progress: float, counting_down: bool) -> None:
        self._progress = max(0.0, min(1.0, float(progress)))
        self._counting_down = bool(counting_down)
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if not self._counting_down or self._progress <= 0.0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        # Subtle ember progress bar along the bottom edge of the pill
        bar_width = max(4.0, rect.width() * self._progress)
        bar_rect = QRectF(rect.left() + 4.0, rect.bottom() - 2.6, min(rect.width() - 8.0, bar_width), 2.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(217, 110, 43, 195))
        painter.drawRoundedRect(bar_rect, 1.0, 1.0)
        painter.end()


class BookmarkChipButton(QPushButton):
    """Evidence chip with a colored bookmark ribbon edge corresponding to its source kind."""

    def __init__(self, text: str, parent: QWidget | None = None, *, kind: str = ""):
        super().__init__(text, parent)
        self._ribbon_color = QColor(evidence_color(kind))

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        ribbon = QRectF(2.0, 4.0, 3.0, max(6.0, self.height() - 8.0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._ribbon_color)
        painter.drawRoundedRect(ribbon, 1.5, 1.5)
        painter.end()


class AttachIconButton(QPushButton):
    """Stationery brass/parchment button with a crisp vector attachment/plus icon."""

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
        rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        hovered = self.underMouse() and self.isEnabled()

        bg = parse_qcolor(p.ember_soft if hovered else p.paper_deep)
        border = parse_qcolor(p.ember if hovered else p.border)
        if not self.isEnabled():
            bg.setAlpha(130)
            border.setAlpha(120)

        painter.setBrush(bg)
        painter.setPen(QPen(border, 1.15))
        painter.drawRoundedRect(rect, 9.0, 9.0)

        # Draw crisp vector plus & corner brass accent
        cx, cy = rect.center().x(), rect.center().y()
        fg = parse_qcolor(p.ember if hovered else p.ink_muted)
        if not self.isEnabled():
            fg.setAlpha(110)
        pen = QPen(fg, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        arm = 5.2
        painter.drawLine(QPointF(cx - arm, cy), QPointF(cx + arm, cy))
        painter.drawLine(QPointF(cx, cy - arm), QPointF(cx, cy + arm))
        painter.end()


class WaxSealSendButton(QPushButton):
    """Cinnabar/ember wax-seal send button with a brass inner ring and vector arrow."""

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

        if enabled:
            base_col = parse_qcolor(p.ember if hovered else (p.plum if p.name != "carbon" else p.ember))
            ring_col = parse_qcolor(p.brass_light if hovered else p.brass)
            arrow_col = parse_qcolor(p.on_ember)
        else:
            base_col = parse_qcolor(p.paper_raised)
            ring_col = parse_qcolor(p.border)
            arrow_col = parse_qcolor(p.ink_muted)
            arrow_col.setAlpha(145)

        painter.setPen(QPen(ring_col, 1.3))
        painter.setBrush(base_col)
        painter.drawEllipse(rect)

        inner = rect.adjusted(2.8, 2.8, -2.8, -2.8)
        inner_pen = QPen(ring_col, 0.75, Qt.PenStyle.DotLine if not enabled else Qt.PenStyle.SolidLine)
        inner_col = QColor(ring_col)
        inner_col.setAlpha(130 if enabled else 80)
        inner_pen.setColor(inner_col)
        painter.setPen(inner_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(inner)

        cx, cy = rect.center().x(), rect.center().y()
        arrow_pen = QPen(arrow_col, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(arrow_pen)
        painter.drawLine(QPointF(cx, cy + 5.2), QPointF(cx, cy - 5.0))
        painter.drawLine(QPointF(cx - 4.3, cy - 0.8), QPointF(cx, cy - 5.2))
        painter.drawLine(QPointF(cx + 4.3, cy - 0.8), QPointF(cx, cy - 5.2))
        painter.end()


class LedgerPillLabel(QLabel):
    """Antialiased capsule badge label for mode and elapsed timer."""

    def __init__(self, parent: QWidget | None = None, *, role: str = "mode"):
        super().__init__(parent)
        self._material = "daylight"
        self._role = role
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def set_material(self, material: str) -> None:
        self._material = material or "daylight"
        self.update()

    def sizeHint(self) -> QSize:
        font = QFont("Microsoft YaHei")
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.DemiBold)
        fm = QFontMetrics(font)
        return QSize(max(54, fm.horizontalAdvance(self.text()) + 20), 22)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, _event) -> None:
        p = get_palette(self._material)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.8, 0.8, -0.8, -0.8)
        radius = min(10.5, rect.height() * 0.48)

        if self._role == "mode" and p.name == "lamplit":
            bg = parse_qcolor(p.plum)
            border = parse_qcolor(p.brass)
            fg = parse_qcolor(p.on_ember)
        elif self._role == "mode":
            bg = parse_qcolor(p.ember_soft)
            border = parse_qcolor(p.border)
            fg = parse_qcolor(p.ink)
        else:
            bg = parse_qcolor(p.paper_card)
            border = parse_qcolor(p.rule)
            fg = parse_qcolor(p.ink_muted)

        painter.setBrush(bg)
        painter.setPen(QPen(border, 1.0))
        painter.drawRoundedRect(rect, radius, radius)

        painter.setPen(fg)
        font = QFont("Microsoft YaHei")
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.text())
        painter.end()


class LedgerPillButton(QPushButton):
    """Antialiased capsule action button for session and status strip controls."""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self._material = "daylight"
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_material(self, material: str) -> None:
        self._material = material or "daylight"
        self.update()

    def sizeHint(self) -> QSize:
        font = QFont("Microsoft YaHei")
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.DemiBold)
        fm = QFontMetrics(font)
        w = fm.horizontalAdvance(self.text()) + 22
        return QSize(max(60, w), 22)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, _event) -> None:
        p = get_palette(self._material)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.8, 0.8, -0.8, -0.8)
        radius = min(10.5, rect.height() * 0.48)
        enabled = self.isEnabled()
        hovered = self.underMouse() and enabled

        bg = parse_qcolor(p.ember_soft if hovered else p.paper_card)
        border = parse_qcolor(p.ember if hovered else p.border)
        fg = parse_qcolor(p.ink if hovered else p.ink_muted)
        if not enabled:
            bg.setAlpha(130)
            border.setAlpha(110)
            fg.setAlpha(115)

        pen = QPen(border, 1.05, Qt.PenStyle.DashLine if p.name == "carbon" else Qt.PenStyle.SolidLine)
        painter.setBrush(bg)
        painter.setPen(pen)
        painter.drawRoundedRect(rect, radius, radius)

        painter.setPen(fg)
        font = QFont("Microsoft YaHei")
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.text())
        painter.end()


class ComposerWellFrame(QFrame):
    """Inlaid parchment writing well with a clean antialiased border and bottom ember accent."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._material = "daylight"

    def set_material(self, material: str) -> None:
        self._material = material or "daylight"
        self.update()

    def paintEvent(self, _event) -> None:
        p = get_palette(self._material)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        radius = 11.5

        clip = QPainterPath()
        clip.addRoundedRect(rect, radius, radius)
        painter.save()
        painter.setClipPath(clip)
        painter.fillPath(clip, parse_qcolor(p.paper_card))

        # Smooth bottom ember accent bar inside the rounded rect
        ember_col = parse_qcolor(p.ember)
        ember_col.setAlpha(175 if p.name != "carbon" else 110)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(ember_col)
        painter.drawRect(QRectF(rect.left() + 10.0, rect.bottom() - 2.0, rect.width() - 20.0, 2.0))
        painter.restore()

        border_col = parse_qcolor(p.border)
        painter.setPen(QPen(border_col, 1.1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, radius, radius)
        painter.end()


class AutoGrowTextEdit(QTextEdit):
    """Plain-text composer that grows upward to six lines.

    ``returnPressed`` is retained as a compatibility signal for the former
    QLineEdit-based UI and for integrations that already drive it directly.
    """

    returnPressed = Signal()
    height_changed = Signal(int)
    escape_requested = Signal()

    MIN_HEIGHT = 28
    MAX_LINES = 6

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAcceptRichText(False)
        self.setUndoRedoEnabled(True)
        self.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.document().setDocumentMargin(4)
        self.document().contentsChanged.connect(self._adjust_height)
        self.setFixedHeight(self.MIN_HEIGHT)

    def text(self) -> str:
        return self.toPlainText()

    def setText(self, text: str) -> None:  # noqa: N802 - QLineEdit compatibility
        self.setPlainText(str(text or ""))
        cursor = self.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.setTextCursor(cursor)

    def keyPressEvent(self, event: QKeyEvent):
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
    """One-row status/evidence surface; answer prose never enters this widget."""

    stop_requested = Signal()
    body_toggle_requested = Signal()
    expand_requested = Signal()
    sources_requested = Signal()
    layout_mode_changed = Signal()

    MAX_EVIDENCE_CHIPS = 3

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("turnStatusStrip")
        self._material = "daylight"
        self._evidence: list[dict[str, Any]] = []
        self._stage = ""
        self._mode = "普通"
        self._model = ""
        self._elapsed_seconds = 0
        self._busy = False
        self._pause_pending = False
        self._overflow = False
        self._body_available = False
        self._body_collapsed = False
        self._last_active_state: bool | None = None

        self.setStyleSheet(qss("status_strip", self._material))

        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 1, 2, 1)
        layout.setSpacing(5)

        self.stage_label = QLabel(self)
        self.stage_label.setObjectName("stageLabel")
        self.stage_label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.stage_label, 1)

        self.evidence_host = QWidget(self)
        self.evidence_layout = QHBoxLayout(self.evidence_host)
        self.evidence_layout.setContentsMargins(0, 0, 0, 0)
        self.evidence_layout.setSpacing(4)
        layout.addWidget(self.evidence_host, 0)

        self.mode_label = LedgerPillLabel(self, role="mode")
        self.mode_label.setObjectName("modeLabel")
        layout.addWidget(self.mode_label)

        self.elapsed_label = LedgerPillLabel(self, role="elapsed")
        self.elapsed_label.setObjectName("elapsedLabel")
        layout.addWidget(self.elapsed_label)

        self.body_toggle_button = LedgerPillButton("收起回答", self)
        self.body_toggle_button.setObjectName("statusAction")
        self.body_toggle_button.clicked.connect(self.body_toggle_requested)
        layout.addWidget(self.body_toggle_button)

        self.expand_button = LedgerPillButton("展开全文", self)
        self.expand_button.setObjectName("statusAction")
        self.expand_button.clicked.connect(self.expand_requested)
        layout.addWidget(self.expand_button)

        self.stop_button = IncenseStopButton("暂停思考", self)
        self.stop_button.setObjectName("stopButton")
        self.stop_button.clicked.connect(self.stop_requested)
        layout.addWidget(self.stop_button)
        self._refresh()

    def apply_material(self, material: str) -> None:
        self._material = material or "daylight"
        self.setStyleSheet(qss("status_strip", self._material))
        self.mode_label.set_material(self._material)
        self.elapsed_label.set_material(self._material)
        self.body_toggle_button.set_material(self._material)
        self.expand_button.set_material(self._material)
        self.update()

    def has_active_content(self) -> bool:
        has_stage = bool(self._stage) and not (
            self._stage.startswith("普通模式") or self._stage.startswith("认真模式")
        )
        return bool(
            has_stage
            or self._evidence
            or self._busy
            or self._elapsed_seconds > 0
            or self._body_available
        )

    @property
    def evidence(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._evidence]

    def set_stage(self, text: str) -> None:
        self._stage = str(text or "").strip()
        self._refresh()

    def set_evidence(self, items: Iterable[dict[str, Any]] | None) -> None:
        self._evidence = [dict(item) for item in (items or []) if isinstance(item, dict)]
        self._refresh_evidence()
        self._refresh()

    def set_mode_model(self, mode: str, model: str) -> None:
        self._mode = "认真" if mode == "serious" else "普通"
        self._model = str(model or "").strip()
        self._refresh()

    def set_elapsed(self, seconds: int | float) -> None:
        self._elapsed_seconds = max(0, int(seconds))
        self._refresh()

    def set_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        if not self._busy:
            self._pause_pending = False
        self._refresh()

    @property
    def pause_available(self) -> bool:
        return (
            self._busy
            and self._elapsed_seconds >= MANUAL_PAUSE_DELAY_SECONDS
            and not self._pause_pending
        )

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

    def clear_turn(self) -> None:
        self._stage = ""
        self._evidence = []
        self._elapsed_seconds = 0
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
            display = QFontMetrics(self.font()).elidedText(label, Qt.TextElideMode.ElideMiddle, 122)
            button = BookmarkChipButton(display, self.evidence_host, kind=kind)
            button.setObjectName("evidenceChip")
            button.setMaximumWidth(138)
            button.setToolTip(detail)
            button.clicked.connect(self.sources_requested)
            self.evidence_layout.addWidget(button)
        if overflow_count:
            button = BookmarkChipButton(f"+{overflow_count}", self.evidence_host, kind="tool")
            button.setObjectName("evidenceChip")
            button.setToolTip("打开本轮全部来源")
            button.clicked.connect(self.sources_requested)
            self.evidence_layout.addWidget(button)

    def _refresh(self):
        has_stage = bool(self._stage)
        is_redundant_mode_stage = has_stage and (
            self._stage.startswith("普通模式") or self._stage.startswith("认真模式")
        )
        self.stage_label.setText(self._stage)
        self.stage_label.setVisible(has_stage and not is_redundant_mode_stage)
        self.evidence_host.setVisible(bool(self._evidence))

        mode_model = self._mode
        if self._model:
            mode_model += f" · {self._short_model(self._model)}"
        self.mode_label.setText(mode_model)

        minutes, seconds = divmod(self._elapsed_seconds, 60)
        self.elapsed_label.setText(f"{minutes}:{seconds:02d}")
        self.elapsed_label.setVisible(self._busy or self._elapsed_seconds > 0)
        self.body_toggle_button.setText("展开回答" if self._body_collapsed else "收起回答")
        self.body_toggle_button.setToolTip(
            "展开回答气泡"
            if self._body_collapsed
            else "收起回答气泡；状态和输入框会保留"
        )
        self.body_toggle_button.setVisible(self._body_available)
        self.expand_button.setVisible(
            self._overflow and self._body_available and not self._body_collapsed
        )
        if self._pause_pending:
            self.stop_button.setText("正在暂停…")
            self.stop_button.setToolTip("暂停信号已送达，正在等待本轮结束")
            self.stop_button.set_incense_progress(1.0, False)
        elif self._busy and self._elapsed_seconds < MANUAL_PAUSE_DELAY_SECONDS:
            remaining = MANUAL_PAUSE_DELAY_SECONDS - self._elapsed_seconds
            self.stop_button.setText(f"{remaining} 秒后可暂停")
            self.stop_button.setToolTip(
                "本轮等待时间没有上限；思考满 30 秒后可手动暂停"
            )
            self.stop_button.set_incense_progress(
                self._elapsed_seconds / float(MANUAL_PAUSE_DELAY_SECONDS),
                True,
            )
        else:
            self.stop_button.setText("暂停思考")
            self.stop_button.setToolTip(
                "暂停本轮思考；已显示内容会保留，原问题和附件会恢复"
            )
            self.stop_button.set_incense_progress(1.0, False)
        self.stop_button.setEnabled(self.pause_available)
        self.stop_button.setVisible(self._busy)

        active = self.has_active_content()
        if active != self._last_active_state:
            self._last_active_state = active
            self.layout_mode_changed.emit()

    @staticmethod
    def _short_model(model: str) -> str:
        return model_size_label(model) or model.rsplit("/", 1)[-1][:18]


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
        self.bubble = bubble
        self.bubble.setParent(self)
        self.bubble.setProperty("managedByLayout", True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 6, 11, 9)
        outer.setSpacing(5)
        outer.addStretch(1)
        outer.addWidget(self.bubble, 0, Qt.AlignmentFlag.AlignHCenter)

        self._temporary_mode = False
        self._session_switching = False

        self.header_grid = QGridLayout()
        self.header_grid.setContentsMargins(2, 3, 2, 1)
        self.header_grid.setHorizontalSpacing(6)
        self.header_grid.setVerticalSpacing(4)

        self.session_bar = QFrame(self)
        self.session_bar.setObjectName("sessionBar")
        self.session_bar.setProperty("temporary", "false")
        self.session_bar.setStyleSheet(qss("session_bar", self._material))
        session_layout = QHBoxLayout(self.session_bar)
        session_layout.setContentsMargins(2, 1, 0, 1)
        session_layout.setSpacing(6)
        self.session_label = QLabel("普通会话", self.session_bar)
        session_layout.addWidget(self.session_label, 1)
        self.session_button = LedgerPillButton("进入临时会话", self.session_bar)
        self.session_button.clicked.connect(self.temporary_requested)
        self.session_button.setToolTip("开启独立的临时聊天；退出后清空本次记录和日志，恢复普通会话。")
        session_layout.addWidget(self.session_button)

        self.status_strip = TurnStatusStrip(self)
        self.status_strip.stop_requested.connect(self.stop_requested)
        self.status_strip.body_toggle_requested.connect(self.body_toggle_requested)
        self.status_strip.expand_requested.connect(self.expand_requested)
        self.status_strip.sources_requested.connect(self.sources_requested)
        self.status_strip.layout_mode_changed.connect(self._sync_header_bands)

        self._sync_header_bands()
        outer.addLayout(self.header_grid)

        self.attachment_bar = QFrame(self)
        self.attachment_bar.setObjectName("attachmentBar")
        self.attachment_bar.setStyleSheet(qss("attachment_bar", self._material))
        self.attachment_layout = QHBoxLayout(self.attachment_bar)
        self.attachment_layout.setContentsMargins(2, 2, 2, 2)
        self.attachment_layout.setSpacing(5)
        self.attachment_bar.hide()
        outer.addWidget(self.attachment_bar)

        self.composer = ComposerWellFrame(self)
        self.composer.setObjectName("composerFrame")
        self.composer.setStyleSheet(qss("composer", self._material))
        composer_layout = QHBoxLayout(self.composer)
        composer_layout.setContentsMargins(6, 5, 6, 5)
        composer_layout.setSpacing(7)

        self.attachment_button = AttachIconButton("＋", self.composer)
        self.attachment_button.setObjectName("attachmentButton")
        self.attachment_button.setFixedSize(30, 30)
        self.attachment_button.setToolTip("上传附件（也可以把文件拖到这里）")
        self.attachment_button.clicked.connect(self.attach_requested)
        composer_layout.addWidget(self.attachment_button, 0, Qt.AlignmentFlag.AlignVCenter)

        self.entry = AutoGrowTextEdit(self.composer)
        self.entry.setObjectName("composerEntry")
        self.entry.setPlaceholderText("对 Glossa 说点什么，或只发送附件")
        self.entry.setFont(QFont("Microsoft YaHei", 10))
        self.entry.returnPressed.connect(self.send_requested)
        self.entry.escape_requested.connect(self.escape_requested)
        self.entry.height_changed.connect(lambda _height: self._content_geometry_changed())
        composer_layout.addWidget(self.entry, 1, Qt.AlignmentFlag.AlignVCenter)

        self.send_button = WaxSealSendButton("↑", self.composer)
        self.send_button.setObjectName("sendButton")
        self.send_button.setFixedSize(32, 32)
        self.send_button.setToolTip("发送；Shift+Enter 换行")
        self.send_button.clicked.connect(self.send_requested)
        composer_layout.addWidget(self.send_button, 0, Qt.AlignmentFlag.AlignVCenter)
        outer.addWidget(self.composer)

        self.bubble.hide()
        self.session_bar.hide()
        self.status_strip.hide()
        self.composer.hide()

    def _sync_header_bands(self) -> None:
        self.header_grid.removeWidget(self.session_bar)
        self.header_grid.removeWidget(self.status_strip)
        if self.status_strip.has_active_content():
            self.header_grid.addWidget(self.session_bar, 0, 0, 1, 2)
            self.header_grid.addWidget(self.status_strip, 1, 0, 1, 2)
            self.header_grid.setColumnStretch(0, 1)
            self.header_grid.setColumnStretch(1, 0)
        else:
            self.header_grid.addWidget(self.session_bar, 0, 0, 1, 1)
            self.header_grid.addWidget(self.status_strip, 0, 1, 1, 1)
            self.header_grid.setColumnStretch(0, 1)
            self.header_grid.setColumnStretch(1, 0)
        if self.isVisible():
            self._content_geometry_changed()
            self.update()

    def apply_material(self, material: str) -> None:
        self._material = material or "daylight"
        self.session_bar.setStyleSheet(qss("session_bar", self._material))
        self.session_button.set_material(self._material)
        self.status_strip.apply_material(self._material)
        self.attachment_bar.setStyleSheet(qss("attachment_bar", self._material))
        self.composer.setStyleSheet(qss("composer", self._material))
        self.composer.set_material(self._material)
        self.attachment_button.set_material(self._material)
        self.send_button.set_material(self._material)
        set_mat = getattr(self.bubble, "set_material", None)
        if callable(set_mat):
            set_mat(self._material)
        self.update()

    def set_body_visible(self, visible: bool) -> None:
        target = bool(visible)
        changed = (not self.bubble.isHidden()) != target
        if changed:
            self.bubble.setVisible(target)
        if target or changed:
            self._content_geometry_changed()

    def show_conversation_controls(self) -> None:
        self.session_bar.show()
        self.status_strip.show()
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
        enabled = not busy and not self._session_switching
        self.entry.setEnabled(enabled)
        self.attachment_button.setEnabled(enabled)
        self.send_button.setEnabled(enabled and bool(self.entry.text().strip()))
        self.status_strip.set_busy(busy)
        self.session_button.setEnabled(not self._session_switching and (self._temporary_mode or not busy))
        self.update()

    def set_temporary_mode(self, active: bool, switching: bool = False) -> None:
        self._temporary_mode = bool(active)
        self._session_switching = bool(switching)
        self.session_bar.setProperty("temporary", "true" if active else "false")
        style = self.session_bar.style()
        style.unpolish(self.session_bar)
        style.polish(self.session_bar)
        self.session_label.setText("临时会话 · 不保存记录与日志" if active else "普通会话")
        self.session_button.setText(("正在退出…" if active else "正在进入…") if switching else ("退出临时会话" if active else "进入临时会话"))
        self.session_button.setEnabled(not switching)
        self.entry.setPlaceholderText("临时聊天：退出后清空本次内容" if active else "对 Glossa 说点什么，或只发送附件")
        self._content_geometry_changed()
        self.update()

    def _content_geometry_changed(self):
        self.layout().activate()
        self.adjustSize()
        self.setFixedWidth(self.DEFAULT_WIDTH)
        self.geometry_changed.emit()

    def dragEnterEvent(self, event: QDragEnterEvent):
        local_files = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if local_files:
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
        if not local_files:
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

        # L0: Soft warm ambient shadow under the unified ledger deck
        for idx, (dy, spread, alpha) in enumerate(((3.0, 2.5, 16), (2.0, 1.2, 22), (1.0, 0.4, 28))):
            s_rect = deck.adjusted(-spread, dy - spread * 0.4, spread, dy + spread)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(44, 24, 12, alpha))
            painter.drawRoundedRect(s_rect, 15.0 + idx, 15.0 + idx)

        # L1: Unified Ledger Deck Surface
        clip = QPainterPath()
        clip.addRoundedRect(deck, 14.0, 14.0)
        painter.save()
        painter.setClipPath(clip)

        grad = QLinearGradient(deck.topLeft(), deck.bottomLeft())
        top_col = parse_qcolor(p.paper)
        bot_col = parse_qcolor(p.paper_deep)
        if p.name == "carbon":
            top_col.setAlpha(232)
            bot_col.setAlpha(224)
        grad.setColorAt(0.0, top_col)
        grad.setColorAt(1.0, bot_col)
        painter.fillPath(clip, grad)

        if p.name == "lamplit":
            glow = QRadialGradient(QPointF(deck.right() - 40.0, deck.top() + 24.0), deck.width() * 0.55)
            c0 = parse_qcolor(p.ember_glow)
            c0.setAlpha(46)
            c1 = parse_qcolor(p.ember_glow)
            c1.setAlpha(0)
            glow.setColorAt(0.0, c0)
            glow.setColorAt(1.0, c1)
            painter.fillPath(clip, glow)

        # L2: Left dark leather binding spine + brass stitch ticks
        spine_w = 5.5
        spine_rect = QRectF(deck.left(), deck.top(), spine_w, deck.height())
        painter.fillRect(spine_rect, parse_qcolor(p.leather))

        brass_line = parse_qcolor(p.brass)
        brass_line.setAlpha(155)
        painter.setPen(QPen(brass_line, 1.0))
        painter.drawLine(
            QPointF(deck.left() + spine_w + 1.2, deck.top() + 6.0),
            QPointF(deck.left() + spine_w + 1.2, deck.bottom() - 6.0),
        )

        # Brass stitch ticks along the leather spine
        stitch_pen = QPen(parse_qcolor(p.brass_light), 1.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        painter.setPen(stitch_pen)
        for frac in (0.22, 0.50, 0.78):
            sy = deck.top() + deck.height() * frac
            painter.drawLine(QPointF(deck.left() + 1.4, sy - 3.0), QPointF(deck.left() + 1.4, sy + 3.0))

        # Horizontal hairline rule between session header and status strip when on 2 rows
        if (
            not self.session_bar.isHidden()
            and not self.status_strip.isHidden()
            and self.status_strip.has_active_content()
        ):
            div_y = float(self.session_bar.geometry().bottom() + 2)
            rule_col = parse_qcolor(p.rule)
            painter.setPen(QPen(rule_col, 1.0, Qt.PenStyle.DashLine if p.name == "carbon" else Qt.PenStyle.SolidLine))
            painter.drawLine(QPointF(deck.left() + 14.0, div_y), QPointF(deck.right() - 12.0, div_y))

        painter.restore()

        # L3: Crisp antialiased outer border
        border_pen = QPen(
            parse_qcolor(p.border),
            1.2,
            Qt.PenStyle.DashLine if p.name == "carbon" else Qt.PenStyle.SolidLine,
        )
        painter.setPen(border_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(deck, 14.0, 14.0)

        # Drag-and-drop highlight overlay
        if self._drag_hover:
            pen = QPen(QColor(196, 81, 45, 220), 2.0, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(QColor(250, 245, 238, 120))
            painter.drawRoundedRect(deck.adjusted(2, 2, -2, -2), 13.0, 13.0)
        painter.end()

    def keyPressEvent(self, event: QKeyEvent):
        if event.key() == Qt.Key.Key_Escape:
            self.escape_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class GlossaFocusPanel(QWidget):
    """Frameless focus surface for history, code, memory and evidence."""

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

    TAB_ORDER = ("history", "code", "memory", "core_memory", "sources")
    DEFAULT_WIDTH = 390
    HISTORY_PAGE_SIZE = 30
    SOURCE_PAGE_SIZE = 40
    HISTORY_TEXT_PREVIEW_CHARS = 1800
    SOURCE_TEXT_PREVIEW_CHARS = 1200
    TAB_LABELS = {
        "history": "历史",
        "code": "代码",
        "memory": "记忆",
        "core_memory": "核心",
        "sources": "来源",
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
        card_layout.setContentsMargins(13, 12, 13, 13)
        card_layout.setSpacing(9)

        tabs = QHBoxLayout()
        tabs.setSpacing(5)
        self.tab_buttons: dict[str, QPushButton] = {}
        for name in self.TAB_ORDER:
            button = QPushButton(self.TAB_LABELS[name], self.card)
            button.setObjectName("focusTab")
            button.clicked.connect(lambda _checked=False, selected=name: self.set_active_tab(selected))
            self.tab_buttons[name] = button
            tabs.addWidget(button)
        card_layout.addLayout(tabs)

        self.stack = QStackedWidget(self.card)
        self.pages: dict[str, QWidget] = {}
        self.pages["history"] = self._build_history_page()
        self.pages["code"] = self._build_code_page()
        self.pages["memory"] = self._build_memory_page()
        self.pages["core_memory"] = self._build_core_memory_page()
        self.pages["sources"] = self._build_sources_page()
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

    def _build_code_page(self) -> QWidget:
        page = QWidget(self.stack)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        header = QHBoxLayout()
        self.workspace_state_label = QLabel("同一份代码视图，可在这里查看或撕成独立窗口。", page)
        self.workspace_state_label.setObjectName("pageHint")
        self.workspace_state_label.setWordWrap(True)
        header.addWidget(self.workspace_state_label, 1)
        self.workspace_detach_button = QPushButton("独立窗口", page)
        self.workspace_detach_button.setObjectName("panelAction")
        self.workspace_detach_button.clicked.connect(self._toggle_workspace_detached)
        header.addWidget(self.workspace_detach_button)
        layout.addLayout(header)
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
        hint = QLabel("这是 Glossa 稳定的核心自我认识，不会被对话自动总结覆盖。", page)
        hint.setObjectName("pageHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)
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
        save.clicked.connect(
            lambda: self.core_memory_save_requested.emit(self.core_memory_editor.toPlainText())
        )
        footer.addWidget(save)
        layout.addLayout(footer)
        return page

    def _build_sources_page(self) -> QWidget:
        page = QWidget(self.stack)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        header = QHBoxLayout()
        hint = QLabel("只记录来源元数据；附件、屏幕、网页和文件正文不会落盘。", page)
        hint.setObjectName("pageHint")
        hint.setWordWrap(True)
        header.addWidget(hint, 1)
        self.sources_more_button = QPushButton("加载更早", page)
        self.sources_more_button.setObjectName("panelAction")
        self.sources_more_button.clicked.connect(self._request_more_sources)
        self.sources_more_button.hide()
        header.addWidget(self.sources_more_button)
        clear = QPushButton("清除路径和网址", page)
        clear.setObjectName("panelAction")
        clear.clicked.connect(self.clear_sources_requested)
        header.addWidget(clear)
        layout.addLayout(header)
        self.sources_list = QListWidget(page)
        self.sources_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.sources_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.sources_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sources_list.verticalScrollBar().actionTriggered.connect(self._on_sources_user_scrolled)
        layout.addWidget(self.sources_list, 1)
        return page

    def set_active_tab(self, name: str) -> None:
        selected = name if name in self.pages else "history"
        self.stack.setCurrentWidget(self.pages[selected])
        for key, button in self.tab_buttons.items():
            button.setProperty("active", "true" if key == selected else "false")
            style = button.style()
            style.unpolish(button)
            style.polish(button)
        if selected == "history" and self._history_dirty:
            self._rebuild_history()
        elif selected == "sources" and self._sources_dirty:
            self._rebuild_sources()
        if selected == "memory":
            self.memory_refresh_requested.emit()
        elif selected == "core_memory":
            self.core_memory_refresh_requested.emit()

    def active_tab(self) -> str:
        current = self.stack.currentWidget()
        return next((name for name, page in self.pages.items() if page is current), "history")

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
            self._sources_dirty = self.active_tab() != "sources"
            if not self._sources_dirty:
                self._append_source_cards(page)
                self._scroll_list_to_bottom(self.sources_list)
        else:
            self._source_turns = page + self._source_turns
            self._pin_sources_to_bottom = False
            if self.active_tab() == "sources" and not self._sources_dirty:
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
        self.core_memory_status.setText(status)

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
            mode = "认真" if turn.get("mode") == "serious" else "普通"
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
            prose_font = QFont(PROSE_FAMILIES[0])
            prose_font.setFamilies(list(PROSE_FAMILIES))
            prose_font.setPixelSize(12)
            body.setFont(prose_font)
        cls._set_turn_body(body, preview, rich=rich)
        layout.addWidget(body)
        return body, preview, full

    @staticmethod
    def _set_turn_body(body: QLabel, text: str, *, rich: bool) -> None:
        """Show a history text; Glossa's Markdown/TeX answers are rendered."""
        body.setProperty("sourceText", text)
        if rich and looks_rich(text):
            body.setTextFormat(Qt.TextFormat.RichText)
            body.setText(render_html(text, HISTORY_RICH_STYLE, scale=body.devicePixelRatioF()))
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
