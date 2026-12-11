from __future__ import annotations

import base64
import json
import math
import os
import re
import sys
import threading
import time
import uuid
from contextvars import copy_context
from collections import deque
from pathlib import Path

import requests
from app_logging import configure_logging, get_logger
from api_auth import api_headers
from attachments import (
    MAX_ATTACHMENTS,
    SUPPORTED_FILE_DIALOG_FILTER,
    AttachmentBatchError,
    AttachmentPolicyError,
    ClipboardImage,
    inspect_attachment_sources,
)
from PySide6.QtCore import QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal, QUrl
from PySide6.QtGui import (
    QColor,
    QCursor,
    QDesktopServices,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QIcon,
    QImage,
    QPainter,
    QPixmap,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextDocument,
    QTextOption,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QComboBox,
    QInputDialog,
    QMessageBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QToolTip,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from chat_modes import MODE_LABELS, next_mode, normalize_mode
from glossa_pet_motion import DragSway, OutputBeat, PetTimeline
from glossa_renderer import (
    BASE_DIR,
    GlossaAssets,
    GlossaRenderer,
    GlossaRenderState,
)
from glossa_frontend import (
    AnswerReader, ConversationChrome, CopyableAnswerEdit, GlossaFocusPanel, PaperPlaneButton, ReasoningControl, ReplyBladeButton,
    at_latest, model_size_label, restore_scroll, scroll_snapshot,
)
from glossa_motion import DampedSpring, animations_enabled
from glossa_effort import TAKEOVER_PRESETS, VARIANT_LABELS
from glossa_maple import CYCLE_END
from glossa_paint import LedgerSheetPainter
from glossa_sound import play_sound
from glossa_snipper import ScreenSnipperOverlay, image_to_clipboard
from glossa_voice import ReplyVoiceButton
from glossa_theme import (
    get_palette,
    qss,
    resolve_material,
    rich_text_style,
)
from glossa_ui_state import DesktopTurn, OverlayAnchor, UiState
from global_hotkey import GlobalHotkey, HotkeyState
from identity import API_BASE_URL, DISPLAY_NAME, SHUTDOWN_EVENT_NAME, WINDOW_TITLE
from rich_text import CODE_FAMILIES, PROSE_FAMILIES, RichTextStyle, clear_render_caches, copy_icon
from temporary_session import private_logs, privacy_active
from designated_workspace import (
    change_extra_folder,
    clear_designated_workspace,
    designated_workspace_status,
    set_designated_workspace,
)
from turn_store import TurnStore
from reply_history import ReplyHistory

configure_logging("desktop")
LOGGER = get_logger(__name__)


API_URL = f"{API_BASE_URL}/chat"
API_STREAM_URL = f"{API_BASE_URL}/chat/stream"
CANCEL_URL = f"{API_BASE_URL}/chat/cancel"
MODE_URL = f"{API_BASE_URL}/mode"
VISION_MODE_URL = f"{API_BASE_URL}/vision_mode"
HEALTH_URL = f"{API_BASE_URL}/health"
MEMORY_URL = f"{API_BASE_URL}/memory"
CORE_MEMORY_URL = f"{API_BASE_URL}/core-memory"
SESSION_URL = f"{API_BASE_URL}/session"
# (connect timeout, read timeout). Connecting to the local API still fails fast,
# but an established generation stream has no read deadline.  The user owns the
# lifetime of a long-thinking request through the stop control.
REQUEST_TIMEOUT = (8, None)
ELAPSED_STATUS_INTERVAL_MS = 250
HEALTH_POLL_INTERVAL_MS = 60_000
MODE_REQUEST_TIMEOUT = 8
TAKEOVER_ENTRY_SECONDS = 1.42
TAKEOVER_EXIT_SECONDS = 0.62
ASTRA_RESONANCE_SECONDS = 0.52
PET_PAT_SECONDS = 0.48
ICON_PATH = BASE_DIR / "glossa_desktop_icon.ico"
SPEECH_FRAME_PATH = BASE_DIR / "assets" / "glossa_speech_frame.png"
def signal_full_shutdown() -> None:
    if os.environ.get("GLOSSA_DISABLE_GLOBAL_SHUTDOWN_SIGNAL", "").strip().casefold() in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return
    if sys.platform != "win32":
        return

    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        kernel32.OpenEventW.argtypes = [ctypes.c_uint, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.OpenEventW.restype = ctypes.c_void_p
        kernel32.SetEvent.argtypes = [ctypes.c_void_p]
        kernel32.SetEvent.restype = ctypes.c_bool
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_bool
        handle = kernel32.OpenEventW(0x0002, False, SHUTDOWN_EVENT_NAME)
        if not handle:
            return
        try:
            kernel32.SetEvent(handle)
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        LOGGER.exception("shutdown_signal_failed")


class ReplyBridge(QObject):
    strata_result = Signal(str, bool)
    release_result = Signal(str)
    session_result = Signal(object)
    finished = Signal(object)
    progress = Signal(object)
    mode_changed = Signal(str, str, str, str, bool, str)
    mode_result = Signal(object)
    vision_mode_changed = Signal(bool, bool, str)
    vision_mode_result = Signal(object)
    health_changed = Signal(bool, str)
    memory_loaded = Signal(object)
    memory_saved = Signal(object)
    core_memory_loaded = Signal(object)
    core_memory_saved = Signal(object)


class BubbleTextEdit(CopyableAnswerEdit):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.scroll_enabled = False

    def wheelEvent(self, event):
        if not self.scroll_enabled:
            self.verticalScrollBar().setValue(0)
            event.accept()
            return
        super().wheelEvent(event)


class GlossaBubble(QWidget):
    BUBBLE_WIDTH = 500
    MIN_BUBBLE_WIDTH = 320
    MAX_LINES = 14
    DEFAULT_MAX_PANEL_HEIGHT = 430
    FRAME_WIDTH_STEPS = (340.0, 385.0, 430.0, 468.0, 500.0)
    FRAME_PAD_LEFT = 0.09
    FRAME_PAD_RIGHT = 0.13
    FRAME_PAD_TOP = 0.21
    FRAME_PAD_BOTTOM = 0.22
    FRAME_MIN_SQUASH = 0.72
    PADDING_LEFT = 44
    PADDING_RIGHT = 32
    PADDING_TOP = 30
    PADDING_BOTTOM = 34
    ANCHOR_BOTTOM = 292
    TEXT_COLOR = "#2c1e16"
    RICH_STYLE = RichTextStyle(
        pixel_size=16,
        color=TEXT_COLOR,
        accent="#b85018",
        code_background="#22c85a1e",
        rule_color="#73b85018",
        center=False,
        max_image_width=360.0,
    )

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        self.setFixedWidth(self.BUBBLE_WIDTH)
        self.use_classic_skin = os.environ.get("GLOSSA_UI_SKIN", "").strip().casefold() == "classic"
        self.frame_image = self._load_frame_image() if self.use_classic_skin else QImage()
        self.ledger_painter = LedgerSheetPainter()
        self.material = "daylight"
        self.side = "left"
        self.unread = False
        self.gear_phase = 0.0
        self.pendulum_spring = DampedSpring(stiffness=180.0, damping=12.0)
        self._last_ornament_tick = time.monotonic()
        self._raw_text = ""
        self.real_text_height = 0.0
        self.visible_text_height = 0.0
        self.overflow = False
        self.rich = False
        self.maximum_panel_height = self.DEFAULT_MAX_PANEL_HEIGHT

        self.text_edit = BubbleTextEdit(self)
        self.text_edit.setReadOnly(True)
        self.text_edit.setAcceptRichText(False)
        self.text_edit.setFrameStyle(0)
        self.text_edit.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.text_edit.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.text_edit.setLineWrapMode(QTextEdit.WidgetWidth)
        self.text_edit.document().setDocumentMargin(0)
        text_option = self.text_edit.document().defaultTextOption()
        text_option.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        text_option.setAlignment(Qt.AlignLeft)
        self.text_edit.document().setDefaultTextOption(text_option)
        self.text_edit.setFont(self.RICH_STYLE.prose_font())
        self.text_edit.setStyleSheet(qss("bubble_text", self.material))

        self.latest_button = PaperPlaneButton(self)
        bar = self.text_edit.verticalScrollBar()
        self.latest_button.clicked.connect(lambda: bar.setValue(bar.maximum()))
        bar.valueChanged.connect(self._update_latest)
        bar.rangeChanged.connect(self._update_latest)
        self.latest_button.hide()
        self.previous_reply_button = ReplyBladeButton(self, -1)
        self.next_reply_button = ReplyBladeButton(self, 1)
        self.voice_button = ReplyVoiceButton(self)
        self.voice_button.clicked.connect(self._toggle_voice)

    def _toggle_voice(self):
        text = self._raw_text
        if self.rich:
            doc = QTextDocument()
            doc.setMarkdown(text)
            text = doc.toPlainText()
        self.voice_button.toggle(text)

    def _update_latest(self, *_):
        self.latest_button.setVisible(self.overflow and not at_latest(self.text_edit))

    @staticmethod
    def _should_center(text: str) -> bool:
        stripped = (text or "").strip()
        return bool(stripped) and "\n" not in stripped and len(stripped) <= 24

    def set_material(self, material: str) -> None:
        normalized = material or "daylight"
        if normalized == self.material:
            return
        self.material = normalized
        self.latest_button.set_material(normalized)
        self.voice_button.material = normalized
        self.voice_button.update()
        for blade in (self.previous_reply_button, self.next_reply_button):
            blade.material = normalized
            blade.update()
        self.text_edit.setStyleSheet(qss("bubble_text", self.material))
        if self._raw_text:
            self.set_text(self._raw_text, follow_tail=False)
        else:
            self.update()

    def set_side(self, side: str) -> None:
        normalized = "right" if side == "right" else "left"
        if normalized == self.side:
            return
        self.side = normalized
        self.adjust_height()
        self.update()

    def tail_tip_point(self) -> QPointF:
        return self.ledger_painter.tail_tip_point(self.rect(), self.side)

    def impulse_pendulum(self, velocity_delta: float) -> None:
        self.pendulum_spring.impulse(velocity_delta)
        self.update()

    def tick_ornaments(self, now: float, *, unread: bool = False) -> None:
        dt = max(0.001, min(0.05, now - self._last_ornament_tick))
        self._last_ornament_tick = now
        dirty = False
        if self.unread != unread:
            self.unread = unread
            dirty = True
        if unread:
            self.gear_phase = (self.gear_phase + dt * 0.025) % 1.0
            dirty = True
        if not self.pendulum_spring.settled:
            self.pendulum_spring.step(dt)
            dirty = True
        if dirty and self.isVisible():
            self.update()

    def _load_frame_image(self) -> QImage:
        """Load the frame artwork and strip its baked-in mockup backdrop."""
        if not SPEECH_FRAME_PATH.exists():
            return QImage()
        source = QImage(str(SPEECH_FRAME_PATH))
        if source.isNull():
            return QImage()
        if source.width() > 1100:
            source = source.scaledToWidth(1100, Qt.SmoothTransformation)
        image = source.convertToFormat(QImage.Format_RGBA8888)

        width = image.width()
        height = image.height()
        stride = image.bytesPerLine()
        pixels = image.bits()

        def channels(x: int, y: int) -> tuple[int, int, int, int, int]:
            offset = y * stride + x * 4
            return offset, pixels[offset], pixels[offset + 1], pixels[offset + 2], pixels[offset + 3]

        def looks_like_backdrop(red: int, green: int, blue: int, alpha: int) -> bool:
            if alpha < 24:
                return True
            low = min(red, green, blue)
            high = max(red, green, blue)
            return low >= 180 and high - low <= 8

        visited = bytearray(width * height)
        pending: deque[tuple[int, int]] = deque()

        def try_erase(x: int, y: int):
            index = y * width + x
            if visited[index]:
                return
            visited[index] = 1
            offset, red, green, blue, alpha = channels(x, y)
            if not looks_like_backdrop(red, green, blue, alpha):
                return
            pixels[offset + 3] = 0
            pending.append((x, y))

        for x in range(width):
            try_erase(x, 0)
            try_erase(x, height - 1)
        for y in range(1, height - 1):
            try_erase(0, y)
            try_erase(width - 1, y)

        while pending:
            x, y = pending.popleft()
            if x > 0:
                try_erase(x - 1, y)
            if x + 1 < width:
                try_erase(x + 1, y)
            if y > 0:
                try_erase(x, y - 1)
            if y + 1 < height:
                try_erase(x, y + 1)

        for y in range(height):
            row = y * stride
            for x in range(width):
                offset = row + x * 4
                alpha = pixels[offset + 3]
                if alpha == 0:
                    continue
                red, green, blue = pixels[offset], pixels[offset + 1], pixels[offset + 2]
                low = min(red, green, blue)
                if low >= 185 and max(red, green, blue) - low <= 50:
                    pixels[offset] = 255
                    pixels[offset + 1] = 243
                    pixels[offset + 2] = 230
                    pixels[offset + 3] = 92

        left, top = width, height
        right, bottom = -1, -1
        for y in range(height):
            row = y * stride
            for x in range(width):
                if pixels[row + x * 4 + 3] > 8:
                    if x < left:
                        left = x
                    if x > right:
                        right = x
                    if y < top:
                        top = y
                    if y > bottom:
                        bottom = y

        if right <= left or bottom <= top:
            return image
        return image.copy(left, top, right - left + 1, bottom - top + 1)

    def set_maximum_panel_height(self, height: int):
        height = max(150, int(height))
        if height != self.maximum_panel_height:
            position = scroll_snapshot(self.text_edit)
            self.maximum_panel_height = height
            self.adjust_height()
            restore_scroll(self.text_edit, position)

    def set_text(self, text: str, *, follow_tail: bool = False):
        normalized = str(text or "")
        if normalized != self._raw_text:
            self.voice_button.stop()
        self._raw_text = normalized
        position = scroll_snapshot(self.text_edit)
        center = self._should_center(self._raw_text)
        style = rich_text_style(
            self.material,
            pixel_size=16,
            center=center,
            max_image_width=360.0,
        )
        self.RICH_STYLE = style
        self.rich = self.text_edit.render_answer(self._raw_text, style, streaming=follow_tail)

        self.adjust_height()
        restore_scroll(self.text_edit, position)
        self._update_latest()
        self.update()

    def _classic_rim_y(self, x: int) -> int:
        # The two ends of the illustrated frame have different contours.
        # Locate the painted rim, ignoring the translucent mockup backdrop.
        frame = self.frame_image
        source_x = round(x * frame.width() / self.width())
        rim_y = next((y for y in range(frame.height() - 1, -1, -1)
                      if frame.pixelColor(source_x, y).alpha() >= 128), frame.height() - 1)
        native_height = self.width() * frame.height() / frame.width()
        # Tall replies stretch only the middle strip, leaving the bottom
        # artwork at its native aspect ratio (see paintEvent).
        scale_height = native_height if self.height() > native_height * 1.12 else self.height()
        return min(self.height() - 6, round(self.height() - (frame.height() - rim_y) *
                                            scale_height / frame.height()) - 1)

    def adjust_height(self):
        font_metrics = QFontMetrics(self.text_edit.font())
        line_height = float(font_metrics.lineSpacing() + 1)
        has_frame = self.use_classic_skin and not self.frame_image.isNull()

        document = self.text_edit.document()
        max_lines_height = min(
            line_height * self.MAX_LINES,
            max(line_height, self.maximum_panel_height * 0.68),
        )

        if has_frame:
            aspect = self.frame_image.height() / self.frame_image.width()
            text_frac = 1.0 - self.FRAME_PAD_LEFT - self.FRAME_PAD_RIGHT
            interior_frac = 1.0 - self.FRAME_PAD_TOP - self.FRAME_PAD_BOTTOM

            def metrics_at_width(width: float) -> tuple[int, float, bool]:
                usable = max(60.0, width * text_frac) - 8
                document.setTextWidth(usable)
                size = document.documentLayout().documentSize()
                text_height = max(line_height, float(size.height()))
                fits = float(size.width()) <= usable + 1.0
                return max(1, math.ceil(text_height / line_height)), text_height, fits

            frame_width = self.FRAME_WIDTH_STEPS[-1]
            for index, candidate_width in enumerate(self.FRAME_WIDTH_STEPS, 1):
                candidate_lines, _, fits = metrics_at_width(candidate_width)
                frame_width = candidate_width
                if candidate_lines <= index and fits:
                    break
            text_width = max(60, int(round(frame_width * text_frac)))
            document.setTextWidth(text_width - 8)
            self.real_text_height = max(line_height, float(document.documentLayout().documentSize().height()))

            native_height = max(120.0, frame_width * aspect)
            available_text_height = min(max_lines_height, self.real_text_height)
            wanted_height = (available_text_height + line_height * 0.35) / max(0.35, interior_frac)
            frame_height = max(
                native_height * self.FRAME_MIN_SQUASH,
                min(float(self.maximum_panel_height), wanted_height),
            )

            bubble_width = int(round(frame_width))
            bubble_height = int(round(frame_height))
            pad_left = int(round(bubble_width * self.FRAME_PAD_LEFT))
            pad_top = int(round(bubble_height * self.FRAME_PAD_TOP))
            available_text_height = min(
                max_lines_height,
                max(line_height, bubble_height * interior_frac),
            )
        else:
            pad_left = self.PADDING_LEFT + (8 if self.side == "right" else 0)
            pad_right = self.PADDING_RIGHT + (8 if self.side == "left" else 0)
            pad_top = self.PADDING_TOP
            pad_bottom = self.PADDING_BOTTOM

            char_len = len(self._raw_text.strip())
            if char_len <= 18 and "\n" not in self._raw_text:
                target_w = 340
            elif char_len <= 48 and self._raw_text.count("\n") <= 1:
                target_w = 400
            elif char_len <= 110:
                target_w = 456
            else:
                target_w = self.BUBBLE_WIDTH

            bubble_width = max(self.MIN_BUBBLE_WIDTH, min(self.BUBBLE_WIDTH, target_w))
            text_width = max(80, bubble_width - pad_left - pad_right)
            document.setTextWidth(text_width - 6)
            doc_size = document.documentLayout().documentSize()
            if float(doc_size.width()) > text_width - 4 and bubble_width < self.BUBBLE_WIDTH:
                bubble_width = self.BUBBLE_WIDTH
                text_width = max(80, bubble_width - pad_left - pad_right)
                document.setTextWidth(text_width - 6)
                doc_size = document.documentLayout().documentSize()

            self.real_text_height = max(line_height, float(doc_size.height()))
            available_text_height = min(max_lines_height, self.maximum_panel_height - pad_top - pad_bottom)
            bubble_height = min(
                self.maximum_panel_height,
                max(
                    96,
                    int(math.ceil(min(self.real_text_height, available_text_height) + pad_top + pad_bottom)),
                ),
            )

        self.visible_text_height = min(self.real_text_height, available_text_height)
        self.overflow = self.real_text_height > available_text_height + 0.5

        self.setFixedSize(bubble_width, bubble_height)

        self.text_edit.setGeometry(
            pad_left,
            pad_top,
            text_width,
            int(math.ceil(self.visible_text_height)) + 2,
        )
        self.text_edit.setVerticalScrollBarPolicy(
            Qt.ScrollBarAsNeeded if self.overflow else Qt.ScrollBarAlwaysOff
        )
        if has_frame:
            sheet = QRectF(self.rect()).adjusted(6, 0, -6, 0)
        else:
            sheet = self.ledger_painter.sheet_rect(self.rect(), self.side)
        left, right = self.previous_reply_button, self.next_reply_button
        # Root each blade just past the rounded corner. Keep the whole click
        # target in the gutter even on the narrowest classic frame.
        left_x = round(sheet.left()) + 14 - left.TIP_X
        right_x = round(sheet.right()) - 14 - (right.width() - right.TIP_X)
        left_x = max(0, min(left_x, pad_left - left.width()))
        right_x = min(bubble_width - right.width(), max(right_x, pad_left + text_width))
        plane = self.latest_button
        plane_center = round(sheet.left() + .75 * sheet.width())
        left_ground = right_ground = plane_ground = round(sheet.bottom())
        if has_frame:
            left_ground = self._classic_rim_y(left_x + left.TIP_X)
            right_ground = self._classic_rim_y(right_x + right.width() - right.TIP_X)
            plane_ground = self._classic_rim_y(plane_center)
        left.move(left_x, left_ground - left.GROUND_Y)
        right.move(right_x, right_ground - right.GROUND_Y)
        plane_top = max(self.text_edit.geometry().bottom() + 1, plane_ground - plane.height() // 2 - 4)
        plane.move(plane_center - plane.width() // 2, min(plane_top, bubble_height - plane.height()))
        voice = self.voice_button
        voice_top = max(self.text_edit.geometry().bottom() + 1, right_ground - voice.height() + 2)
        voice.move(right.x() - voice.width() - 3, min(voice_top, bubble_height - voice.height()))
        self.text_edit.scroll_enabled = self.overflow
        if not self.overflow:
            self.text_edit.verticalScrollBar().setValue(0)
        if not self.property("managedByLayout") and self.parentWidget() is not None:
            self.move((self.parentWidget().width() - self.width()) // 2, self.ANCHOR_BOTTOM - self.height())

    def show_bubble(self, text: str, *, follow_tail: bool = False):
        self.set_text(text, follow_tail=follow_tail)
        self.show()
        self.raise_()

    def hide_bubble(self):
        self.hide()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.setPen(Qt.NoPen)

        if self.use_classic_skin and not self.frame_image.isNull():
            native_height = self.width() * self.frame_image.height() / self.frame_image.width()
            if self.height() <= native_height * 1.12:
                painter.drawImage(QRectF(0, 0, self.width(), self.height()), self.frame_image)
            else:
                source_height = self.frame_image.height()
                source_width = self.frame_image.width()
                source_top = max(1, int(source_height * 0.42))
                source_bottom = max(1, int(source_height * 0.35))
                source_middle = max(1, source_height - source_top - source_bottom)
                target_top = max(1, int(native_height * 0.42))
                target_bottom = max(1, int(native_height * 0.35))
                target_middle = max(1, self.height() - target_top - target_bottom)
                painter.drawImage(
                    QRectF(0, 0, self.width(), target_top),
                    self.frame_image,
                    QRectF(0, 0, source_width, source_top),
                )
                painter.drawImage(
                    QRectF(0, target_top, self.width(), target_middle),
                    self.frame_image,
                    QRectF(0, source_top, source_width, source_middle),
                )
                painter.drawImage(
                    QRectF(0, target_top + target_middle, self.width(), target_bottom),
                    self.frame_image,
                    QRectF(0, source_top + source_middle, source_width, source_bottom),
                )
        else:
            self.draw_glass_panel(painter)

    def draw_glass_panel(self, painter: QPainter):
        """Procedural Quiet Frosted Crystal sheet painter."""
        self.ledger_painter.paint(
            painter,
            self.rect(),
            material=self.material,
            side=self.side,
            pendulum_angle=self.pendulum_spring.value,
            unread=self.unread,
            gear_phase=self.gear_phase,
        )

    def wheelEvent(self, event):
        if self.overflow:
            delta = event.pixelDelta().y() or event.angleDelta().y()
            if delta:
                bar = self.text_edit.verticalScrollBar()
                step = max(1, QFontMetrics(self.text_edit.font()).lineSpacing())
                bar.setValue(bar.value() - int(math.copysign(step, delta)))
                event.accept()
                return
        super().wheelEvent(event)


class CodeSyntaxHighlighter(QSyntaxHighlighter):
    """Lightweight Ember Ledger syntax highlighter for GlossaWorkspace."""

    _KEYWORDS = (
        r"\b(def|class|return|if|elif|else|for|while|try|except|finally|with|as|import|from|"
        r"pass|break|continue|lambda|yield|async|await|True|False|None|function|const|let|var|"
        r"export|default|interface|type|struct|impl|fn|pub|use|match|SELECT|FROM|WHERE|INSERT|"
        r"UPDATE|DELETE|JOIN|GROUP|BY|ORDER|LIMIT)\b"
    )

    def __init__(self, document):
        super().__init__(document)
        self._rules: list[tuple[re.Pattern[str], QTextCharFormat]] = []

        kw_fmt = QTextCharFormat()
        kw_fmt.setForeground(QColor("#3A4F66"))
        kw_fmt.setFontWeight(QFont.Weight.DemiBold)
        self._rules.append((re.compile(self._KEYWORDS), kw_fmt))

        num_fmt = QTextCharFormat()
        num_fmt.setForeground(QColor("#8F6434"))
        self._rules.append((re.compile(r"\b\d+(?:\.\d+)?\b"), num_fmt))

        func_fmt = QTextCharFormat()
        func_fmt.setForeground(QColor("#2B4660"))
        func_fmt.setFontWeight(QFont.Weight.DemiBold)
        self._rules.append((re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*(?=\s*\()"), func_fmt))

        str_fmt = QTextCharFormat()
        str_fmt.setForeground(QColor("#48705D"))
        self._rules.append((re.compile(r"('([^'\\]|\\.)*'|\"([^\"\\]|\\.)*\")"), str_fmt))

        comment_fmt = QTextCharFormat()
        comment_fmt.setForeground(QColor("#8C847A"))
        comment_fmt.setFontItalic(True)
        self._rules.append((re.compile(r"(#.*$|//.*$)"), comment_fmt))

    def highlightBlock(self, text: str) -> None:
        for pattern, fmt in self._rules:
            for match in pattern.finditer(text):
                start, end = match.span()
                self.setFormat(start, end - start, fmt)


class GlossaWorkspace(QWidget):
    """Reusable, read-only surface for code generated by Glossa."""

    DEFAULT_WIDTH = 680
    DEFAULT_HEIGHT = 460
    LANGUAGE_LABELS = {
        "bash": "Shell",
        "c": "C",
        "cpp": "C++",
        "csharp": "C#",
        "css": "CSS",
        "html": "HTML",
        "java": "Java",
        "javascript": "JavaScript",
        "js": "JavaScript",
        "json": "JSON",
        "jsx": "JSX",
        "markdown": "Markdown",
        "md": "Markdown",
        "powershell": "PowerShell",
        "python": "Python",
        "py": "Python",
        "rust": "Rust",
        "shell": "Shell",
        "sql": "SQL",
        "text": "纯文本",
        "tsx": "TSX",
        "typescript": "TypeScript",
        "ts": "TypeScript",
        "xml": "XML",
        "yaml": "YAML",
        "yml": "YAML",
    }

    def __init__(self, owner: QWidget | None = None):
        super().__init__(
            owner,
            Qt.Tool | Qt.WindowCloseButtonHint,
        )
        self.owner = owner
        self.current_title = ""
        self.current_language = ""
        self.setObjectName("workspaceWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setWindowTitle("Glossa · 代码工作区")
        self.setWindowModality(Qt.NonModal)
        self.setAttribute(Qt.WA_QuitOnClose, False)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setMinimumSize(300, 240)
        self.resize(self.DEFAULT_WIDTH, self.DEFAULT_HEIGHT)
        if ICON_PATH.exists():
            self.setWindowIcon(QIcon(str(ICON_PATH)))

        self._material = "daylight"
        self.setStyleSheet(qss("workspace", self._material))

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 17, 18, 16)
        outer.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(12)
        heading = QVBoxLayout()
        heading.setSpacing(2)
        self.eyebrow_label = QLabel("GLOSSA  /  WORKSPACE", self)
        self.eyebrow_label.setObjectName("workspaceEyebrow")
        self.title_label = QLabel("代码工作区", self)
        self.title_label.setObjectName("workspaceTitle")
        self.title_label.setTextFormat(Qt.TextFormat.PlainText)
        heading.addWidget(self.eyebrow_label)
        heading.addWidget(self.title_label)
        header.addLayout(heading)
        header.addStretch(1)

        self.language_label = QLabel("等待内容", self)
        self.language_label.setObjectName("languageBadge")
        self.language_label.setTextFormat(Qt.TextFormat.PlainText)
        header.addWidget(self.language_label, 0, Qt.AlignVCenter)
        self.copy_button = QPushButton(self)
        self.copy_button.setObjectName("copyButton")
        self.copy_button.setFixedSize(30, 30)
        self.copy_button.setIconSize(QSize(24, 24))
        self.copy_button.setIcon(QIcon(QPixmap.fromImage(copy_icon(get_palette(self._material).leather))))
        self.copy_button.setToolTip("复制整段代码")
        self.copy_button.setAccessibleName("复制整段代码")
        self.copy_button.clicked.connect(self.copy_content)
        self.copy_button.setEnabled(False)
        header.addWidget(self.copy_button, 0, Qt.AlignVCenter)
        outer.addLayout(header)

        self.editor = QPlainTextEdit(self)
        self.editor.setObjectName("workspaceEditor")
        self.editor.setReadOnly(True)
        self.editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.editor.setPlaceholderText("Glossa 生成的代码会出现在这里。")
        code_font = QFont()
        code_font.setFamilies(CODE_FAMILIES)
        code_font.setStyleHint(QFont.StyleHint.Monospace)
        code_font.setFixedPitch(True)
        code_font.setPixelSize(14)
        self.editor.setFont(code_font)
        self.editor.setTabStopDistance(QFontMetrics(code_font).horizontalAdvance(" ") * 4)
        self.highlighter = CodeSyntaxHighlighter(self.editor.document())
        outer.addWidget(self.editor, 1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.status_label = QLabel("等待 Glossa 输出", self)
        self.status_label.setObjectName("workspaceStatus")
        footer.addWidget(self.status_label)
        footer.addStretch(1)

        self.status_timer = QTimer(self)
        self.status_timer.setSingleShot(True)
        self.status_timer.timeout.connect(self.restore_status)

        clear_button = QPushButton("清空", self)
        clear_button.setObjectName("clearButton")
        clear_button.clicked.connect(self.clear_content)
        footer.addWidget(clear_button)

        hide_button = QPushButton("收起", self)
        hide_button.clicked.connect(self.collapse_workspace)
        footer.addWidget(hide_button)

        outer.addLayout(footer)

    def apply_material(self, material: str) -> None:
        self._material = material or "daylight"
        self.setStyleSheet(qss("workspace", self._material))
        self.copy_button.setIcon(QIcon(QPixmap.fromImage(copy_icon(get_palette(self._material).leather))))

    def has_content(self) -> bool:
        return bool(self.editor.toPlainText())

    def set_workspace(self, workspace: dict):
        if not isinstance(workspace, dict):
            return
        if workspace.get("kind") != "code":
            return

        content = str(workspace.get("content") or "")
        if not content.strip():
            return

        self.current_title = str(workspace.get("title") or "代码草稿").strip() or "代码草稿"
        self.current_language = str(workspace.get("language") or "text").strip().lower() or "text"
        self.title_label.setText(self.current_title)
        self.language_label.setText(self.language_display_name(self.current_language))
        self.editor.setPlainText(content)
        self.copy_button.setEnabled(True)
        self.editor.verticalScrollBar().setValue(0)
        self.editor.horizontalScrollBar().setValue(0)
        self.restore_status()
        self.show_workspace(activate=False)

    def clear_content(self):
        self.status_timer.stop()
        self.current_title = ""
        self.current_language = ""
        self.editor.clear()
        self.copy_button.setEnabled(False)
        self.title_label.setText("代码工作区")
        self.language_label.setText("等待内容")
        self.status_label.setText("工作区已清空")

    def copy_content(self):
        content = self.editor.toPlainText()
        if not content:
            self.status_label.setText("还没有可复制的内容")
            self.status_timer.start(1500)
            return
        QApplication.clipboard().setText(content)
        self.status_label.setText("已复制到剪贴板")
        self.status_timer.start(1500)

    def restore_status(self):
        content = self.editor.toPlainText()
        if not content:
            self.status_label.setText("等待 Glossa 输出")
            return
        line_count = content.count("\n") + 1
        self.status_label.setText(f"{line_count} 行 · 只读 · 不会执行")

    def language_display_name(self, language: str) -> str:
        normalized = (language or "text").strip().lower()
        return self.LANGUAGE_LABELS.get(normalized, normalized.upper() or "纯文本")

    def show_workspace(self, activate: bool = True):
        if self.owner is not None and not getattr(self.owner, "workspace_detached", False):
            show_focus = getattr(self.owner, "show_focus", None)
            if callable(show_focus):
                show_focus("code")
                return
        if self.should_reposition(activate):
            self.move_near_owner()
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        if activate:
            self.raise_()
            self.activateWindow()
            self.editor.setFocus(Qt.OtherFocusReason)

    def should_reposition(self, activate: bool) -> bool:
        if not self.isVisible():
            return True
        if not activate or self.owner is None or self.isMaximized():
            return False
        owner_screen = QGuiApplication.screenAt(self.owner.frameGeometry().center())
        workspace_screen = QGuiApplication.screenAt(self.frameGeometry().center())
        return owner_screen is not None and owner_screen is not workspace_screen

    def move_near_owner(self):
        screen = None
        if self.owner is not None:
            screen = QGuiApplication.screenAt(self.owner.frameGeometry().center())
        screen = screen or QGuiApplication.primaryScreen()
        if screen is None:
            return

        area = screen.availableGeometry()
        frame_width = max(0, self.frameGeometry().width() - self.width())
        frame_height = max(0, self.frameGeometry().height() - self.height())
        max_width = max(self.minimumWidth(), area.width() - frame_width - 16)
        max_height = max(self.minimumHeight(), area.height() - frame_height - 16)
        self.resize(min(self.width(), max_width), min(self.height(), max_height))
        frame_width = self.frameGeometry().width()
        frame_height = self.frameGeometry().height()

        if self.owner is None:
            x = area.center().x() - frame_width // 2
            y = area.center().y() - frame_height // 2
        else:
            owner_geometry = self.owner.frameGeometry()
            left_x = owner_geometry.left() - frame_width - 22
            right_x = owner_geometry.right() + 22
            x = left_x if left_x >= area.left() else right_x
            y = owner_geometry.bottom() - frame_height

        x = max(area.left() + 8, min(x, area.right() - frame_width + 1 - 8))
        y = max(area.top() + 8, min(y, area.bottom() - frame_height + 1 - 8))
        self.move(x, y)

    def keep_on_available_screen(self):
        if not self.isWindow() or self.isMaximized():
            return
        frame = self.frameGeometry()
        screen = QGuiApplication.screenAt(frame.center())
        if screen is None and self.owner is not None:
            nearest = getattr(self.owner, "_nearest_screen", None)
            if callable(nearest):
                screen = nearest(frame.center())
        screen = screen or QGuiApplication.primaryScreen()
        if screen is None:
            return

        area = screen.availableGeometry().adjusted(8, 8, -8, -8)
        if area.isEmpty():
            area = screen.availableGeometry()
        if frame.width() > area.width() or frame.height() > area.height():
            decoration_width = max(0, frame.width() - self.width())
            decoration_height = max(0, frame.height() - self.height())
            self.resize(
                max(self.minimumWidth(), area.width() - decoration_width),
                max(self.minimumHeight(), area.height() - decoration_height),
            )
            frame = self.frameGeometry()

        left = max(area.left(), min(frame.left(), area.right() - frame.width() + 1))
        top = max(area.top(), min(frame.top(), area.bottom() - frame.height() + 1))
        delta = QPoint(left - frame.left(), top - frame.top())
        if not delta.isNull():
            self.move(self.pos() + delta)

    def closeEvent(self, event):
        if self.owner is not None and getattr(self.owner, "workspace_detached", False):
            redock = getattr(self.owner, "redock_code_workspace", None)
            if callable(redock):
                event.ignore()
                redock()
                return
        event.ignore()
        self.hide()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.collapse_workspace()
            event.accept()
            return
        super().keyPressEvent(event)

    def collapse_workspace(self):
        if self.owner is not None and getattr(self.owner, "workspace_detached", False):
            redock = getattr(self.owner, "redock_code_workspace", None)
            if callable(redock):
                redock()
                return
        step_back = getattr(self.owner, "step_back_ui", None) if self.owner is not None else None
        if callable(step_back):
            step_back()
        else:
            self.hide()


def pick_control_window(parent):
    from window_control import windows, select_window
    items = windows()
    if not items:
        QMessageBox.information(parent, "选择应用窗口", "当前没有可操作的普通应用窗口。")
        return None
    labels = [f"{i + 1}. {item[2]}" for i, item in enumerate(items)]
    label, ok = QInputDialog.getItem(parent, "选择应用窗口", "允许 Glossa 点击客户区、向普通文本框输入", labels, 0, False)
    if not ok:
        return None
    hwnd, pid, _ = items[labels.index(label)]
    try:
        return select_window(hwnd, pid)
    except (OSError, RuntimeError, ValueError) as exc:
        QMessageBox.information(parent, "窗口不可用", str(exc))
        return None


class DesignatedWorkspaceDialog(QDialog):
    """Ask for one folder Glossa may both read and modify."""

    def __init__(self, owner: "GlossaWindow"):
        super().__init__(owner)
        self.notice = ""
        self.setWindowTitle("工作区与窗口权限")
        self.setModal(True)
        self.setMinimumWidth(460)
        mat = owner.current_material() if hasattr(owner, "current_material") else "daylight"
        self.setStyleSheet(qss("designated_dialog", mat))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        hint = QLabel(
            "相对路径保存在主工作区。Glossa 也可以通过完整路径读写你添加的其他文件夹。",
            self,
        )
        hint.setObjectName("hintLabel")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.path_edit = QLineEdit(self)
        self.path_edit.setPlaceholderText(r"例如 D:\Projects\Demo")
        status = designated_workspace_status()
        if status.get("path"):
            self.path_edit.setText(str(status["path"]))
        layout.addWidget(self.path_edit)
        self.extra_paths = QComboBox(self)
        self.extra_paths.addItems(status.get("additional_paths", []))
        layout.addWidget(self.extra_paths)
        extra_row = QHBoxLayout()
        for label, handler in (("添加文件夹", self.add_folder), ("移除所选文件夹", self.remove_folder),
                               ("选择窗口", self.assign_window), ("撤销窗口授权", self.release_window)):
            button = QPushButton(label, self)
            button.clicked.connect(handler)
            extra_row.addWidget(button)
        layout.addLayout(extra_row)

        self.error_label = QLabel("", self)
        self.error_label.setObjectName("errorLabel")
        self.error_label.setWordWrap(True)
        layout.addWidget(self.error_label)
        if status.get("path") and not status.get("available") and status.get("message"):
            self.error_label.setText(str(status["message"]))

        buttons = QHBoxLayout()
        browse = QPushButton("浏览…", self)
        browse.clicked.connect(self.browse)
        confirm = QPushButton("确定", self)
        confirm.clicked.connect(self.confirm)
        clear = QPushButton("清除常用目录", self)
        clear.clicked.connect(self.clear_assignment)
        cancel = QPushButton("关闭", self)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(browse)
        buttons.addStretch(1)
        buttons.addWidget(clear)
        buttons.addWidget(cancel)
        buttons.addWidget(confirm)
        layout.addLayout(buttons)

    def refresh_folders(self, result):
        if not result.get("ok"):
            self.error_label.setText(result.get("message", "目录设置失败。"))
            return
        self.path_edit.setText(result["path"])
        self.extra_paths.clear()
        self.extra_paths.addItems(result["additional_paths"])
        self.error_label.setText("目录权限已更新。")

    def add_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "添加可读写文件夹")
        if folder:
            self.refresh_folders(change_extra_folder(folder))

    def remove_folder(self):
        if path := self.extra_paths.currentText():
            self.refresh_folders(change_extra_folder(path, remove=True))

    def assign_window(self):
        from computer_permissions import set_manual_window
        if choice := pick_control_window(self):
            set_manual_window(choice)
            self.error_label.setText(f"已授权 {choice['exe']} 窗口，直到撤销、窗口关闭或桌宠重启。")

    def release_window(self):
        from computer_permissions import set_manual_window
        set_manual_window(None)
        self.error_label.setText("窗口授权已撤销。")

    def browse(self):
        current = self.path_edit.text().strip()
        start = current if current and Path(current).is_dir() else str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "选择工作区文件夹", start)
        if chosen:
            self.path_edit.setText(chosen)
            self.error_label.setText("")

    def confirm(self):
        result = set_designated_workspace(self.path_edit.text())
        if not result.get("ok"):
            self.error_label.setText(str(result.get("message") or "没有设置成功。"))
            return
        self.notice = str(result.get("message") or "已指定工作区。")
        if self.isVisible():
            self.accept()

    def clear_assignment(self):
        result = clear_designated_workspace()
        if not result.get("ok"):
            self.error_label.setText(str(result.get("message") or "没有取消成功。"))
            return
        self.path_edit.clear()
        self.notice = str(result.get("message") or "已取消指定工作区。")
        if self.isVisible():
            self.accept()


class GlossaContextPanel(QWidget):
    """Small popup panel shown on right-click, replacing the plain OS context menu."""

    PANEL_WIDTH = 224

    def __init__(self, owner: "GlossaWindow"):
        super().__init__(owner, Qt.Popup | Qt.FramelessWindowHint)
        self.owner = owner
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_DeleteOnClose, True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self.card = QWidget(self)
        self.card.setObjectName("panelCard")
        mat = owner.current_material() if hasattr(owner, "current_material") else "daylight"
        self.card.setStyleSheet(qss("context_panel", mat))
        outer.addWidget(self.card)

        layout = QVBoxLayout(self.card)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(2)

        self.status_label = QLabel(self.card)
        self.status_label.setObjectName("statusLabel")
        layout.addWidget(self.status_label)
        layout.addWidget(self._separator())

        self.dialog_btn = QPushButton(self.card)
        self.dialog_btn.clicked.connect(self._trigger(owner.toggle_conversation_dialog))
        layout.addWidget(self.dialog_btn)

        demo_btn = QPushButton("演示生成", self.card)
        demo_btn.clicked.connect(self._trigger(owner.play_maple_demo))
        layout.addWidget(demo_btn)

        self.audio_btn = QPushButton(self.card)
        self.audio_btn.clicked.connect(self._trigger(owner.toggle_desktop_audio))
        layout.addWidget(self.audio_btn)

        focus_btn = QPushButton("历史与来源", self.card)
        focus_btn.clicked.connect(self._trigger(lambda: owner.show_focus("history")))
        layout.addWidget(focus_btn)

        console_btn = QPushButton("打开管理控制台", self.card)
        console_btn.clicked.connect(self._trigger(lambda: QDesktopServices.openUrl(QUrl(f"{API_BASE_URL}/console"))))
        layout.addWidget(console_btn)

        workspace_btn = QPushButton("代码工作区", self.card)
        workspace_btn.clicked.connect(self._trigger(owner.show_code_workspace))
        layout.addWidget(workspace_btn)

        self.designated_btn = QPushButton(self.card)
        self.designated_btn.clicked.connect(self._trigger(owner.choose_designated_workspace))
        layout.addWidget(self.designated_btn)

        new_chat_btn = QPushButton("另开一则对话", self.card)
        new_chat_btn.clicked.connect(self._trigger(owner.reset_chat))
        layout.addWidget(new_chat_btn)

        self.temporary_btn = QPushButton("进入临时会话", self.card)
        self.temporary_btn.clicked.connect(self._trigger(owner.toggle_temporary_chat))
        layout.addWidget(self.temporary_btn)

        attach_btn = QPushButton("上传附件…", self.card)
        attach_btn.clicked.connect(self._trigger(owner.choose_attachments))
        layout.addWidget(attach_btn)

        snip_btn = QPushButton("框选截屏", self.card)
        snip_btn.clicked.connect(self._trigger(owner.start_screen_snip))
        layout.addWidget(snip_btn)

        self.release_btn = QPushButton("立即释放显存", self.card)
        self.release_btn.clicked.connect(self._trigger(owner.release_vram))
        layout.addWidget(self.release_btn)

        layout.addWidget(self._separator())

        exit_btn = QPushButton("退出", self.card)
        exit_btn.setObjectName("exitButton")
        exit_btn.clicked.connect(self._trigger(owner.close))
        layout.addWidget(exit_btn)

        self.setFixedWidth(self.PANEL_WIDTH)
        self.refresh()

    def _separator(self) -> QFrame:
        line = QFrame(self.card)
        line.setObjectName("panelSeparator")
        line.setFrameShape(QFrame.HLine)
        return line

    def _trigger(self, callback):
        def handler(_checked: bool = False):
            self.close()
            callback()

        return handler

    def refresh(self):
        status = self.owner.mode_status_label()
        if self.owner.backend_available is False:
            status += " · 核心不可用"
        if self.owner.hotkey_state == HotkeyState.CONFLICT:
            status += " · Ctrl+Alt+G 被占用"
        self.status_label.setText(status)
        self.release_btn.setEnabled(not self.owner.busy)
        self.audio_btn.setText("关闭桌面音效" if self.owner.audio_enabled else "开启桌面音效")
        self.dialog_btn.setText("展开对话框" if self.owner.ui_state == UiState.SILENT else "收起对话框")
        designated = designated_workspace_status()
        assigned = bool(designated.get("path"))
        self.designated_btn.setText("更改指定工作区" if assigned else "指定工作区")
        self.designated_btn.setToolTip(
            str(designated.get("path") or "输入一个文件夹，Glossa 可以在里面读取和修改")
        )
        self.temporary_btn.setText("退出临时会话" if self.owner.temporary_mode else "进入临时会话")
        self.temporary_btn.setEnabled(not self.owner.session_switching and (self.owner.temporary_mode or not self.owner.busy))


ATTACHMENT_NOTICE_NAMED_LIMIT = 2


def format_attachment_notice(data: dict) -> str:
    """Summarize attachment ingestion for logs and compatibility integrations.

    The backend already reports, per attachment, how many characters reached the
    model and whether the content was truncated or redacted.  Without surfacing
    it, a document that was silently halved at the context limit reads exactly
    like a complete one, and a conclusion drawn from half a file looks like a
    conclusion drawn from all of it.  The desktop now renders this information
    as evidence chips in the status strip; this formatter remains a stable plain
    text representation for non-GUI callers.
    """

    results = data.get("attachment_results")
    if not isinstance(results, list):
        return ""
    items = [item for item in results if isinstance(item, dict)]
    if not items:
        return ""

    truncated = [item for item in items if item.get("truncated")]
    redacted = [item for item in items if item.get("sensitive_content_omitted")]
    total_chars = sum(int(item.get("chars_injected") or 0) for item in items)
    single = len(items) == 1

    if len(items) <= ATTACHMENT_NOTICE_NAMED_LIMIT:
        head = "、".join(str(item.get("name") or "附件") for item in items)
    else:
        head = f"{len(items)} 个附件"

    parts = [f"已读取 {total_chars:,} 字"]
    if truncated:
        parts.append("内容已截断" if single else f"{len(truncated)} 个被截断")
    if redacted:
        parts.append("敏感值已打码" if single else f"{len(redacted)} 个含打码内容")
    if data.get("attachment_context_truncated"):
        parts.append("总量超出单轮上下文预算")

    return f"附件：{head} · " + " · ".join(parts)


def turn_property(field):
    """Keep the legacy window attributes backed by the current turn."""
    return property(lambda window: getattr(window.turn, field),
                    lambda window, value: setattr(window.turn, field, value))


class GlossaWindow(QWidget):
    busy = turn_property("busy")
    active_request_id = turn_property("request_id")
    active_request_started_at = turn_property("started_at")
    inflight_draft = turn_property("draft")
    stream_partial_text = turn_property("body")
    stream_status_text = turn_property("stage")
    bubble_text = display_text = turn_property("body")

    def __init__(self):
        super().__init__()
        self.setWindowTitle(WINDOW_TITLE)
        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
            | Qt.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAcceptDrops(True)
        self.setFixedSize(520, 660)
        self.setMouseTracking(True)
        if ICON_PATH.exists():
            self.setWindowIcon(QIcon(str(ICON_PATH)))
        self.renderer = GlossaRenderer(GlossaAssets.load(BASE_DIR))
        self.reasoning_control = ReasoningControl(self)
        self.audio_enabled = self.reasoning_control.settings.value("audio/enabled", True, type=bool)
        self.reasoning_control.preset_changed.connect(self._preset_changed)
        self._position_reasoning_control()
        self.emotion = "idle"
        self.mode = "normal"
        self.previous_mode = "normal"
        self.current_model_name = ""
        self.normal_model_name = ""
        self.mode_models = {}
        self.takeover_models = {}
        self.serious_model_name = ""
        self.mode_switching = False
        self.vision_mode = False
        self.companion_hover = False
        self.visual_state = "normal"
        self.previous_visual_state = "normal"
        self.start_time = time.monotonic()
        self.pet_clock = PetTimeline(self.visual_state, self.start_time)
        self.previous_pet_clock = None
        self.pet_output = OutputBeat()
        self.previous_pet_output = 0.
        self.maple_started = -math.inf
        self.maple_quivered = -math.inf
        self.astra_resonance_started = -math.inf
        self._takeover_preset = None
        self.transition_started = self.start_time
        self.transition_duration = 0.32
        self.turn = DesktopTurn()
        self.reply_history = ReplyHistory()
        self.answer_collapsed = False
        self.bubble = GlossaBubble(self)
        self.bubble.previous_reply_button.clicked.connect(lambda: self.browse_reply(-1))
        self.bubble.next_reply_button.clicked.connect(lambda: self.browse_reply(1))
        self.bubble.hide_bubble()
        self.dragging = False
        self.drag_offset = QPoint()
        self.last_global_pos = QPoint()
        self._press_global = QPoint()
        self._pressed_pet = False
        self._drag_moved = False
        self._drag_sway = DragSway()
        self._pat_started = -math.inf
        self.velocity = QPointF(0, 0)
        self.ui_state = UiState.SILENT
        self.overlay_anchor = OverlayAnchor()
        self.overlay_side: str | None = None
        self.overlay_animations: list[dict[str, object]] = []
        self.backend_available: bool | None = None
        self.health_message = ""
        self.hotkey_state = HotkeyState.STARTING
        self.unread_message = ""
        self.last_turn_evidence: list[dict[str, object]] = []
        self.last_reply_data: dict[str, object] = {}
        self.temporary_mode = False
        self.temporary_session_id = None
        self.active_conversation_id = None
        self.active_conversation_title = ""
        self.session_switching = False
        self._chat_generation = 0
        self._normal_ui_snapshot = None
        self.workspace_detached = False
        self.shutting_down = False
        self._generation_lock = threading.Lock()
        self._async_generations = {"mode": 0, "vision": 0, "memory": 0, "core_memory": 0}
        self._workers_lock = threading.Lock()
        self._workers: set[threading.Thread] = set()
        self._active_response_lock = threading.Lock()
        self._active_responses = set()

        self.bridge = ReplyBridge()
        self.bridge.finished.connect(self.apply_reply)
        self.bridge.session_result.connect(self.apply_session_result)
        self.bridge.progress.connect(self.apply_stream_event)
        self.bridge.mode_changed.connect(self.apply_mode_change)
        self.bridge.mode_result.connect(self.apply_mode_result)
        self.bridge.release_result.connect(self._show_release_result)
        self.bridge.vision_mode_changed.connect(self.apply_vision_mode_change)
        self.bridge.vision_mode_result.connect(self.apply_vision_mode_result)
        self.bridge.health_changed.connect(self.apply_health_change)
        self.bridge.memory_loaded.connect(self.apply_memory_result)
        self.bridge.memory_saved.connect(self.apply_memory_result)
        self.bridge.core_memory_loaded.connect(self.apply_core_memory_result)
        self.bridge.core_memory_saved.connect(self.apply_core_memory_result)

        self.conversation = ConversationChrome(self, self.bubble)
        self._strata_request = ""
        self.bridge.strata_result.connect(self._strata_prepared)
        self.conversation.strata_button.toggled.connect(self._toggle_strata)
        self.conversation.attach_requested.connect(self.choose_attachments)
        self.conversation.send_requested.connect(self.send_message)
        self.conversation.status_strip.draft_button.clicked.connect(self.swap_composer_draft)
        self.conversation.stop_requested.connect(self.stop_active_request)
        self.conversation.body_toggle_requested.connect(self.toggle_answer_body)
        self.reader = AnswerReader(self)
        self.conversation.expand_requested.connect(self.handle_expand_request)
        self.conversation.sources_requested.connect(lambda: self.show_focus("sources"))
        self.conversation.escape_requested.connect(self.step_back_ui)
        self.conversation.geometry_changed.connect(self.reposition_overlays)
        self.conversation.files_dropped.connect(self.add_attachment_paths)
        self.conversation.temporary_requested.connect(self.toggle_temporary_chat)

        # Compatibility aliases used by older local integrations and tests.
        self.entry = self.conversation.entry
        self.entry.image_pasted.connect(self.add_pasted_image)
        self.entry.command_requested.connect(self.execute_composer_command)
        self.attachment_btn = self.conversation.attachment_button
        self.send_btn = self.conversation.send_button
        self.attachment_bar = self.conversation.attachment_bar
        self.attachment_layout = self.conversation.attachment_layout
        self.entry.textChanged.connect(self.refresh_send_button)

        self.focus_panel = GlossaFocusPanel(self)
        self.focus_panel.escape_requested.connect(self.step_back_ui)
        self.focus_panel.clear_history_requested.connect(self.clear_turn_history)
        self.focus_panel.clear_sources_requested.connect(self.clear_source_locations)
        self.focus_panel.memory_refresh_requested.connect(self.refresh_memory_async)
        self.focus_panel.memory_save_requested.connect(self.save_memory_async)
        self.focus_panel.memory_clear_requested.connect(self.clear_memory_async)
        self.focus_panel.core_memory_refresh_requested.connect(self.refresh_core_memory_async)
        self.focus_panel.core_memory_save_requested.connect(self.save_core_memory_async)
        self.focus_panel.detach_workspace_requested.connect(self.detach_code_workspace)
        self.focus_panel.redock_workspace_requested.connect(self.redock_code_workspace)
        self.focus_panel.replay_workspace_requested.connect(self.replay_workspace)
        self.focus_panel.history_more_requested.connect(self.load_older_history)
        self.focus_panel.sources_more_requested.connect(self.load_older_sources)
        self.focus_panel.attachment_remove_requested.connect(self.remove_attachment)

        self.code_workspace = GlossaWorkspace(self)
        self.focus_panel.attach_workspace(self.code_workspace)
        self.turn_store = TurnStore()
        self.history_page_cursor: str | None = None
        self.source_page_cursor: str | None = None
        self.attachment_paths: list[Path | ClipboardImage] = []
        self._screenshot_number = 0
        self._snipper: ScreenSnipperOverlay | None = None
        self.alternate_draft: dict | None = None
        self.sync_material()
        self.refresh_send_button()

        self.frame_timer = QTimer(self)
        self.frame_timer.timeout.connect(self.tick)
        self.frame_timer.start(16)

        self.elapsed_timer = QTimer(self)
        self.elapsed_timer.timeout.connect(self.update_elapsed_status)
        self.elapsed_timer.start(ELAPSED_STATUS_INTERVAL_MS)

        self.health_timer = QTimer(self)
        self.health_timer.timeout.connect(self.refresh_health_async)
        self.health_timer.start(HEALTH_POLL_INTERVAL_MS)
        from computer_permissions import set_manual_window
        set_manual_window(None)
        self.permission_timer = QTimer(self)
        self.permission_timer.timeout.connect(self.check_permission_requests)
        self.permission_timer.start(750)

        self.global_hotkey = GlobalHotkey(parent=self)
        self.global_hotkey.activated.connect(self.handle_global_hotkey)
        self.global_hotkey.status_changed.connect(self.handle_hotkey_status)
        self.global_hotkey.bind_to_application_shutdown()
        self.global_hotkey.enable()

        self.move_to_default_position()
        self.install_screen_watchers()
        self.set_ui_state(UiState.SILENT, animate=False)
        self.update_mode_tooltip()
        self.refresh_mode_async()
        self.refresh_vision_mode_async()
        self.refresh_health_async()

    def current_material(self) -> str:
        return resolve_material(self.mode, self.temporary_mode)

    def sync_material(self) -> None:
        mat = self.current_material()
        self.reasoning_control.apply_material(mat)
        if hasattr(self, "conversation"):
            self.conversation.apply_material(mat, mode=self.mode)
        if hasattr(self, "focus_panel"):
            self.focus_panel.apply_material(mat)
        if hasattr(self, "code_workspace"):
            self.code_workspace.apply_material(mat)
        if hasattr(self, "bubble"):
            self.bubble.set_material(mat)
        if hasattr(self, "reader"):
            self.reader.set_material(mat)

    def move_to_default_position(self):
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            self.move(900, 500)
            return
        area = screen.availableGeometry()
        self.move(area.right() - self.width() - 80, area.bottom() - self.height() - 80)

    @staticmethod
    def _nearest_screen(point: QPoint):
        screens = QGuiApplication.screens()
        if not screens:
            return QGuiApplication.primaryScreen()

        def distance(screen) -> int:
            area = screen.availableGeometry()
            dx = max(area.left() - point.x(), 0, point.x() - area.right())
            dy = max(area.top() - point.y(), 0, point.y() - area.bottom())
            return dx * dx + dy * dy

        return min(screens, key=distance)

    def keep_role_on_available_screen(self):
        local = self.renderer.content_rect().toAlignedRect().intersected(self.rect())
        if local.isNull():
            local = self.rect()
        role = local.translated(self.frameGeometry().topLeft())
        screen = QGuiApplication.screenAt(role.center()) or self._nearest_screen(role.center())
        if screen is None:
            return
        area = screen.availableGeometry().adjusted(8, 8, -8, -8)
        if area.isEmpty():
            area = screen.availableGeometry()

        minimum_x = area.left() - local.left()
        maximum_x = area.right() - local.right()
        minimum_y = area.top() - local.top()
        maximum_y = area.bottom() - local.bottom()
        x = self.x()
        y = self.y()
        if minimum_x <= maximum_x:
            x = max(minimum_x, min(x, maximum_x))
        else:
            x = area.center().x() - local.center().x()
        if minimum_y <= maximum_y:
            y = max(minimum_y, min(y, maximum_y))
        else:
            y = area.center().y() - local.center().y()
        if QPoint(x, y) != self.pos():
            self.move(x, y)

    def install_screen_watchers(self):
        app = QGuiApplication.instance()
        if app is None:
            return
        self._watched_screen_ids: set[int] = set()
        try:
            app.screenAdded.connect(self._watch_screen)
            app.screenRemoved.connect(self._screen_geometry_changed)
        except (AttributeError, RuntimeError):
            pass
        for screen in app.screens():
            self._watch_screen(screen)

    def _watch_screen(self, screen):
        identity = id(screen)
        if identity in getattr(self, "_watched_screen_ids", set()):
            return
        try:
            screen.availableGeometryChanged.connect(self._screen_geometry_changed)
            screen.geometryChanged.connect(self._screen_geometry_changed)
            self._watched_screen_ids.add(identity)
        except (AttributeError, RuntimeError):
            return

    def _screen_geometry_changed(self, *_args):
        self.keep_role_on_available_screen()
        if self.workspace_detached:
            self.code_workspace.keep_on_available_screen()
        self.reposition_overlays(recompute_side=True)

    def set_ui_state(self, state: UiState | str, *, animate: bool = True):
        try:
            target = state if isinstance(state, UiState) else UiState(str(state))
        except ValueError:
            target = UiState.SILENT
        previous = self.ui_state
        self.ui_state = target

        if target == UiState.SILENT:
            self.conversation.entry.clearFocus()
            self._hide_overlay(self.focus_panel, animate=animate)
            self._hide_overlay(self.conversation, animate=animate)
            self.update()
            return

        self.conversation.show_conversation_controls()
        if target == UiState.CONVERSATION:
            self._hide_overlay(self.focus_panel, animate=animate and previous == UiState.FOCUS)
            if self.unread_message:
                self.answer_collapsed = False
                self.set_bubble(self.unread_message)
                self.unread_message = ""
        else:
            self.refresh_focus_turns()
        self._sync_answer_body_visibility()

        self.reposition_overlays(recompute_side=self.overlay_side is None)
        layout = self._current_overlay_layout()
        if layout is None:
            return
        self._show_overlay(
            self.conversation,
            layout.conversation,
            animate=animate and not self.conversation.isVisible(),
        )
        if target == UiState.FOCUS and layout.focus is not None:
            self._show_overlay(
                self.focus_panel,
                layout.focus,
                animate=animate and not self.focus_panel.isVisible(),
            )
        self.update()

    def open_answer_reader(self):
        self.reader.open_turn(self.reply_history.view or self.turn, self.current_material(), self._screen_area())

    def handle_expand_request(self):
        """Step-up expand (star button): expand collapsed bubble first; if already open, open full reader."""
        if (
            self.ui_state == UiState.CONVERSATION
            and self.answer_collapsed
            and (self.reply_history.view or self.turn.body)
        ):
            self.answer_collapsed = False
            self._sync_answer_body_visibility()
            self.update()
            return
        self.open_answer_reader()

    def browse_reply(self, direction):
        if not self.reply_history.step(direction, self.turn.body):
            return
        viewed = self.reply_history.view or self.turn
        self.bubble.set_text(viewed.body)
        self.bubble.text_edit.verticalScrollBar().setValue(0)
        if self.reader.isVisible():
            self.reader.turn = viewed
            self.reader.refresh(viewed)
            self.reader.editor.verticalScrollBar().setValue(0)
        self._sync_answer_body_visibility()

    def show_focus(self, tab: str = "history"):
        self.focus_panel.set_active_tab(tab)
        self.set_ui_state(UiState.FOCUS)
        if tab == "code" and not self.workspace_detached:
            self.focus_panel.attach_workspace(self.code_workspace)

    def step_back_ui(self):
        if self.ui_state == UiState.FOCUS:
            self.set_ui_state(UiState.CONVERSATION)
        elif self.ui_state == UiState.CONVERSATION:
            self.set_ui_state(UiState.SILENT)

    def toggle_answer_body(self):
        """Step-down collapse (gear button): collapse bubble first; if already collapsed, collapse dialog."""

        if self.ui_state != UiState.CONVERSATION:
            return
        if self.answer_collapsed or not (self.reply_history.view or self.turn.body):
            self.set_ui_state(UiState.SILENT)
            return
        self.answer_collapsed = True
        self._sync_answer_body_visibility()
        self.update()

    def _sync_answer_body_visibility(self):
        if not hasattr(self, "conversation"):
            return
        if self.ui_state == UiState.SILENT and any(
            animation.get("widget") is self.conversation and not animation.get("showing")
            for animation in self.overlay_animations
        ):
            # Keep the complete column intact while its 140 ms parent-window
            # collapse animation is running. Incoming stream deltas may update
            # the hidden text, but must not snap the bubble away mid-animation.
            return
        browsing = self.reply_history.view is not None
        available = (browsing or bool(self.turn.body)) and self.ui_state == UiState.CONVERSATION
        self.bubble.voice_button.setVisible(available and not self.answer_collapsed and (browsing or not self.busy))
        for blade in (self.bubble.previous_reply_button, self.bubble.next_reply_button):
            blade.setEnabled(self.reply_history.can_step(blade.direction, self.turn.body))
            blade.setVisible(available and not self.answer_collapsed)
        self.conversation.status_strip.set_browsing_reply(browsing)
        self.conversation.status_strip.set_body_state(available, self.answer_collapsed)
        self.conversation.status_strip.set_overflow(self.bubble.overflow)
        # Update every status-row control before the single layout pass caused
        # by changing/reflowing the body, so the bottom anchor is calculated
        # from the final size hint rather than an intermediate one.
        self.conversation.set_body_visible(available and not self.answer_collapsed)

    def _screen_area(self):
        screen = QGuiApplication.screenAt(self.role_anchor_geometry().center()) or QGuiApplication.primaryScreen()
        return screen.availableGeometry() if screen is not None else None

    def role_anchor_geometry(self) -> QRect:
        local = self.renderer.content_rect().toAlignedRect()
        local = local.intersected(self.rect())
        return local.translated(self.frameGeometry().topLeft())

    def _current_overlay_layout(self):
        area = self._screen_area()
        if area is None:
            return None
        self.bubble.set_maximum_panel_height(max(160, int(area.height() * 0.40)))
        column = self.conversation.layout()
        column.activate()
        conversation_height = max(
            86,
            column.totalHeightForWidth(ConversationChrome.DEFAULT_WIDTH),
            column.totalMinimumSize().height(),
        )
        focus_width = 390 if self.ui_state == UiState.FOCUS else 0
        selected = self.overlay_anchor.place(
            self.role_anchor_geometry(),
            area,
            conversation_width=ConversationChrome.DEFAULT_WIDTH,
            conversation_height=conversation_height,
            focus_width=focus_width,
            side=self.overlay_side,
        )
        self.overlay_side = selected.side
        self.bubble.set_side(selected.side)
        return selected

    def reposition_overlays(self, recompute_side: bool = False):
        if not hasattr(self, "conversation"):
            return
        area = self._screen_area()
        if area is None:
            return
        if recompute_side or self.overlay_side not in {"left", "right"}:
            self.overlay_side = self.overlay_anchor.choose_side(
                self.role_anchor_geometry(),
                area,
                conversation_width=ConversationChrome.DEFAULT_WIDTH,
                focus_width=390 if self.ui_state == UiState.FOCUS else 0,
                preferred=self.overlay_side,
            )
        layout = self._current_overlay_layout()
        if layout is None:
            return
        self._set_overlay_target(self.conversation, layout.conversation)
        if self.ui_state == UiState.FOCUS and layout.focus is not None:
            self._set_overlay_target(self.focus_panel, layout.focus)

    def _set_overlay_target(self, widget: QWidget, target: QRect):
        for animation in self.overlay_animations:
            if animation.get("widget") is widget:
                if animation.get("showing"):
                    animation["end"] = QRect(target)
                else:
                    animation["end"] = self.overlay_anchor.collapsed_geometry(
                        target,
                        self.role_anchor_geometry(),
                        self.overlay_side or "left",
                    )
                return
        if widget.isVisible():
            widget.setGeometry(target)

    def _show_overlay(self, widget: QWidget, target: QRect, *, animate: bool):
        if not animate:
            self._cancel_overlay_animation(widget)
            widget.setWindowOpacity(1.0)
            widget.setGeometry(target)
            widget.show()
            widget.raise_()
            if hasattr(widget, "ensure_latest_visible"):
                widget.ensure_latest_visible()
            return
        start = self.overlay_anchor.collapsed_geometry(target, self.role_anchor_geometry(), self.overlay_side or "left")
        widget.setWindowOpacity(0.0)
        widget.setGeometry(start)
        widget.show()
        widget.raise_()
        self._begin_overlay_animation(widget, start, target, showing=True)

    def _hide_overlay(self, widget: QWidget, *, animate: bool):
        if not widget.isVisible():
            return
        if not animate:
            self._cancel_overlay_animation(widget)
            widget.hide()
            widget.setWindowOpacity(1.0)
            return
        start = widget.geometry()
        end = self.overlay_anchor.collapsed_geometry(start, self.role_anchor_geometry(), self.overlay_side or "left")
        self._begin_overlay_animation(widget, start, end, showing=False)

    def _begin_overlay_animation(
        self,
        widget: QWidget,
        start: QRect,
        end: QRect,
        *,
        showing: bool,
    ):
        self._cancel_overlay_animation(widget)
        self.overlay_animations.append(
            {
                "widget": widget,
                "start": QRect(start),
                "end": QRect(end),
                "started": time.monotonic(),
                "duration": 0.14,
                "showing": showing,
            }
        )

    def _cancel_overlay_animation(self, widget: QWidget):
        self.overlay_animations = [
            animation for animation in self.overlay_animations if animation.get("widget") is not widget
        ]

    def _tick_overlay_animations(self, now: float):
        remaining: list[dict[str, object]] = []
        for animation in self.overlay_animations:
            widget = animation.get("widget")
            start = animation.get("start")
            end = animation.get("end")
            if not isinstance(widget, QWidget) or not isinstance(start, QRect) or not isinstance(end, QRect):
                continue
            duration = max(0.001, float(animation.get("duration") or 0.14))
            raw = max(0.0, min(1.0, (now - float(animation.get("started") or now)) / duration))
            progress = raw * raw * (3.0 - 2.0 * raw)

            def mix(a: int, b: int) -> int:
                return int(round(a + (b - a) * progress))

            widget.setGeometry(
                mix(start.x(), end.x()),
                mix(start.y(), end.y()),
                max(1, mix(start.width(), end.width())),
                max(1, mix(start.height(), end.height())),
            )
            showing = bool(animation.get("showing"))
            widget.setWindowOpacity(progress if showing else 1.0 - progress)
            if raw >= 1.0:
                if showing:
                    widget.setWindowOpacity(1.0)
                    widget.setGeometry(end)
                    if hasattr(widget, "ensure_latest_visible"):
                        widget.ensure_latest_visible()
                else:
                    widget.hide()
                    widget.setWindowOpacity(1.0)
                continue
            remaining.append(animation)
        self.overlay_animations = remaining

    def _next_async_generation(self, channel: str) -> int:
        with self._generation_lock:
            generation = self._async_generations.get(channel, 0) + 1
            self._async_generations[channel] = generation
            return generation

    def _is_current_generation(self, channel: str, generation: object) -> bool:
        try:
            expected = int(generation)
        except (TypeError, ValueError):
            return False
        with self._generation_lock:
            return not self.shutting_down and self._async_generations.get(channel) == expected

    def _invalidate_async_generations(self):
        with self._generation_lock:
            for channel in tuple(self._async_generations):
                self._async_generations[channel] += 1

    def _start_worker(self, target, *, name: str) -> threading.Thread:
        context = copy_context()
        muted = self.temporary_mode or self.session_switching or privacy_active()
        def runner():
            try:
                def invoke():
                    with private_logs(muted):
                        try:
                            target()
                        except Exception:
                            if not muted:
                                raise
                            # Keep late private worker failures out of the
                            # threading excepthook after ordinary logs resume.
                context.run(invoke)
            finally:
                with self._workers_lock:
                    self._workers.discard(threading.current_thread())

        thread = threading.Thread(target=runner, daemon=True, name=name)
        with self._workers_lock:
            self._workers.add(thread)
        thread.start()
        return thread

    def _register_active_response(self, response) -> bool:
        with self._active_response_lock:
            if self.shutting_down:
                should_close = True
            else:
                self._active_responses.add(response)
                should_close = False
        if should_close:
            try:
                response.close()
            except Exception:
                pass
            return False
        return True

    def _release_active_response(self, response) -> None:
        with self._active_response_lock:
            self._active_responses.discard(response)

    def _close_active_response(self) -> None:
        with self._active_response_lock:
            responses, self._active_responses = self._active_responses, set()
        for response in responses:
            try:
                response.close()
            except Exception:
                LOGGER.exception("chat_response_close_failed")

    def _join_workers(self, timeout: float = 0.75) -> None:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._workers_lock:
            workers = list(self._workers)
        for worker in workers:
            if worker is threading.current_thread() or not worker.is_alive():
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            worker.join(remaining)
        with self._workers_lock:
            remaining_workers = sum(1 for worker in self._workers if worker.is_alive())
        if remaining_workers:
            LOGGER.warning("desktop_workers_still_running count=%s", remaining_workers)

    def apply_mode_result(self, result: object):
        payload = result if isinstance(result, dict) else {}
        if not self._is_current_generation("mode", payload.get("generation")):
            return
        self.mode_models.update(payload.get("models") or {})
        self.takeover_models.update(payload.get("model_variants") or {})
        target = payload.get("selected")
        selected_preset = payload.get("selected_preset")
        if target and (target != self.mode or (
            selected_preset and selected_preset != self._preset_payload()
        )):
            self._post_mode_preference(self.mode)
            return
        if target and not payload.get("ok"):
            self.mode_switching = False
            self.update_mode_tooltip()
            self.conversation.status_strip.set_stage(str(payload.get("message") or "模式设置同步失败"))
            return
        self.apply_mode_change(
            str(payload.get("mode") or "normal"),
            str(payload.get("current_model") or ""),
            str(payload.get("normal_model") or ""),
            str(payload.get("serious_model") or ""),
            bool(payload.get("ok")),
            str(payload.get("message") or ""),
        )

    def apply_vision_mode_result(self, result: object):
        payload = result if isinstance(result, dict) else {}
        if not self._is_current_generation("vision", payload.get("generation")):
            return
        self.apply_vision_mode_change(
            bool(payload.get("enabled")),
            bool(payload.get("ok")),
            str(payload.get("message") or ""),
        )

    def handle_global_hotkey(self):
        if self.shutting_down:
            return
        self.show_input()
        self.raise_()

    def handle_hotkey_status(self, status: object):
        state = getattr(status, "state", None)
        if isinstance(state, HotkeyState):
            self.hotkey_state = state
        if state == HotkeyState.CONFLICT:
            LOGGER.warning("global_hotkey_unavailable reason=conflict")
        elif state == HotkeyState.FAILED:
            LOGGER.warning("global_hotkey_unavailable reason=failed")

    def refresh_health_async(self):
        chat_generation = self._chat_generation
        def worker():
            try:
                response = requests.get(
                    HEALTH_URL,
                    headers=api_headers(),
                    timeout=MODE_REQUEST_TIMEOUT,
                )
                response.raise_for_status()
                payload = response.json()
                healthy = payload.get("status") == "ok"
                session = payload.get("session")
                if isinstance(session, dict):
                    self.bridge.session_result.emit({"ok": True, **session, "_expected_chat_generation": chat_generation})
                message = "" if healthy else "Glossa 核心或 Ollama 当前不可用"
            except Exception as exc:
                LOGGER.warning("health_refresh_failed error=%s", exc.__class__.__name__)
                healthy = False
                message = "Glossa 本地核心没有响应"
            self.bridge.health_changed.emit(healthy, message)

        self._start_worker(worker, name="glossa-health-refresh")

    def apply_health_change(self, healthy: bool, message: str):
        if self.shutting_down:
            return
        self.backend_available = bool(healthy)
        self.health_message = str(message or "")
        self.update()

    def refresh_memory_async(self):
        if self.temporary_mode or self.session_switching:
            self.focus_panel.set_memory("", "临时会话不使用或保存长期记忆")
            return
        generation = self._next_async_generation("memory")
        self.focus_panel.set_memory_status("正在读取…")

        def worker():
            try:
                response = requests.get(MEMORY_URL, headers=api_headers(), timeout=MODE_REQUEST_TIMEOUT)
                response.raise_for_status()
                payload = response.json()
                result = {
                    "ok": True,
                    "summary": str(payload.get("summary") or ""),
                    "message": "已读取长期记忆",
                    "generation": generation,
                }
            except Exception as exc:
                LOGGER.warning("memory_read_failed error=%s", exc.__class__.__name__)
                result = {
                    "ok": False,
                    "message": "长期记忆暂时读不到",
                    "generation": generation,
                }
            self.bridge.memory_loaded.emit(result)

        self._start_worker(worker, name="glossa-memory-read")

    def save_memory_async(self, summary: str):
        if self.temporary_mode or self.session_switching:
            self.focus_panel.set_memory_status("临时会话不保存长期记忆")
            return
        generation = self._next_async_generation("memory")
        self.focus_panel.set_memory_status("正在保存…")

        def worker():
            try:
                response = requests.put(
                    MEMORY_URL,
                    json={"summary": str(summary or "")},
                    headers=api_headers(),
                    timeout=MODE_REQUEST_TIMEOUT,
                )
                response.raise_for_status()
                payload = response.json()
                result = {
                    "ok": True,
                    "summary": str(payload.get("summary") or ""),
                    "message": "长期记忆已保存" if summary.strip() else "长期记忆已清空",
                    "generation": generation,
                }
            except Exception as exc:
                LOGGER.warning("memory_save_failed error=%s", exc.__class__.__name__)
                result = {
                    "ok": False,
                    "message": "长期记忆没有保存成功",
                    "generation": generation,
                }
            self.bridge.memory_saved.emit(result)

        self._start_worker(worker, name="glossa-memory-save")

    def clear_memory_async(self):
        if self.temporary_mode or self.session_switching:
            self.focus_panel.set_memory_status("临时会话不修改普通会话的记忆")
            return
        generation = self._next_async_generation("memory")
        self.focus_panel.set_memory_status("正在清空…")

        def worker():
            try:
                response = requests.delete(
                    MEMORY_URL,
                    headers=api_headers(),
                    timeout=MODE_REQUEST_TIMEOUT,
                )
                response.raise_for_status()
                result = {
                    "ok": True,
                    "summary": "",
                    "message": "长期记忆和待总结内容已清空",
                    "generation": generation,
                }
            except Exception as exc:
                LOGGER.warning("memory_clear_failed error=%s", exc.__class__.__name__)
                result = {
                    "ok": False,
                    "message": "长期记忆没有清空成功",
                    "generation": generation,
                }
            self.bridge.memory_saved.emit(result)

        self._start_worker(worker, name="glossa-memory-clear")

    def apply_memory_result(self, result: object):
        payload = result if isinstance(result, dict) else {}
        if self.shutting_down:
            return
        generation = payload.get("generation")
        if generation is not None and not self._is_current_generation("memory", generation):
            return
        if payload.get("ok"):
            self.focus_panel.set_memory(
                str(payload.get("summary") or ""),
                str(payload.get("message") or "已完成"),
            )
        else:
            self.focus_panel.set_memory_status(str(payload.get("message") or "操作失败"))

    def refresh_core_memory_async(self):
        if self.temporary_mode or self.session_switching:
            self.focus_panel.set_core_memory("", "临时会话不使用或保存核心记忆")
            return
        generation = self._next_async_generation("core_memory")
        scope = "takeover" if self.mode == "takeover" else "local"
        self.focus_panel.select_core_memory_scope(scope)
        self.focus_panel.set_core_memory_status("正在读取…")

        def worker():
            try:
                response = requests.get(
                    CORE_MEMORY_URL,
                    params={"scope": scope},
                    headers=api_headers(),
                    timeout=MODE_REQUEST_TIMEOUT,
                )
                response.raise_for_status()
                payload = response.json()
                result = {
                    "ok": True,
                    "content": str(payload.get("content") or ""),
                    "message": "已读取核心记忆",
                    "generation": generation,
                }
            except Exception as exc:
                LOGGER.warning("core_memory_read_failed error=%s", exc.__class__.__name__)
                result = {
                    "ok": False,
                    "message": "核心记忆暂时读不到",
                    "generation": generation,
                }
            self.bridge.core_memory_loaded.emit(result)

        self._start_worker(worker, name="glossa-core-memory-read")

    def save_core_memory_async(self, content: str):
        if self.temporary_mode or self.session_switching:
            self.focus_panel.set_core_memory_status("临时会话不保存核心记忆")
            return
        generation = self._next_async_generation("core_memory")
        scope = self.focus_panel.core_memory_scope
        self.focus_panel.set_core_memory_status("正在保存…")

        def worker():
            try:
                response = requests.put(
                    CORE_MEMORY_URL,
                    params={"scope": scope},
                    json={"content": str(content or "")},
                    headers=api_headers(),
                    timeout=MODE_REQUEST_TIMEOUT,
                )
                response.raise_for_status()
                payload = response.json()
                result = {
                    "ok": True,
                    "content": str(payload.get("content") or ""),
                    "message": "核心记忆已保存" if content.strip() else "核心记忆已清空",
                    "generation": generation,
                }
            except Exception as exc:
                LOGGER.warning("core_memory_save_failed error=%s", exc.__class__.__name__)
                result = {
                    "ok": False,
                    "message": "核心记忆没有保存成功",
                    "generation": generation,
                }
            self.bridge.core_memory_saved.emit(result)

        self._start_worker(worker, name="glossa-core-memory-save")

    def apply_core_memory_result(self, result: object):
        payload = result if isinstance(result, dict) else {}
        if self.shutting_down:
            return
        generation = payload.get("generation")
        if generation is not None and not self._is_current_generation("core_memory", generation):
            return
        if payload.get("ok"):
            self.focus_panel.set_core_memory(
                str(payload.get("content") or ""),
                str(payload.get("message") or "已完成"),
            )
        else:
            self.focus_panel.set_core_memory_status(str(payload.get("message") or "操作失败"))

    def refresh_focus_turns(self):
        history_page = self.turn_store.list_turn_page(
            limit=self.focus_panel.HISTORY_PAGE_SIZE,
        )
        self.history_page_cursor = history_page.get("next_cursor")
        self.focus_panel.set_history_page(
            history_page.get("turns") or [],
            reset=True,
            has_more=bool(history_page.get("has_more")),
            remaining=int(history_page.get("remaining") or 0),
        )

        source_page = self.turn_store.list_turn_page(
            limit=self.focus_panel.SOURCE_PAGE_SIZE,
            evidence_only=True,
        )
        self.source_page_cursor = source_page.get("next_cursor")
        self.focus_panel.set_source_page(
            source_page.get("turns") or [],
            reset=True,
            has_more=bool(source_page.get("has_more")),
            remaining=int(source_page.get("remaining") or 0),
        )

    def load_older_history(self):
        cursor = self.history_page_cursor
        if not cursor:
            return
        page = self.turn_store.list_turn_page(
            limit=self.focus_panel.HISTORY_PAGE_SIZE,
            before=cursor,
        )
        if page.get("cursor_valid") is False:
            self.refresh_focus_turns()
            return
        self.history_page_cursor = page.get("next_cursor")
        self.focus_panel.set_history_page(
            page.get("turns") or [],
            reset=False,
            has_more=bool(page.get("has_more")),
            remaining=int(page.get("remaining") or 0),
        )

    def load_older_sources(self):
        cursor = self.source_page_cursor
        if not cursor:
            return
        page = self.turn_store.list_turn_page(
            limit=self.focus_panel.SOURCE_PAGE_SIZE,
            before=cursor,
            evidence_only=True,
        )
        if page.get("cursor_valid") is False:
            self.refresh_focus_turns()
            return
        self.source_page_cursor = page.get("next_cursor")
        self.focus_panel.set_source_page(
            page.get("turns") or [],
            reset=False,
            has_more=bool(page.get("has_more")),
            remaining=int(page.get("remaining") or 0),
        )

    def clear_turn_history(self):
        self.turn_store.clear()
        if self.reply_history.view is not None:
            self.reader.clear_turn()
        self.reply_history = ReplyHistory()
        self.set_bubble(self.turn.body)
        self.refresh_focus_turns()
        self.conversation.status_strip.set_stage("本地历史已清空")

    def clear_source_locations(self):
        changed = self.turn_store.clear_locations()
        self.refresh_focus_turns()
        self.conversation.status_strip.set_stage(f"已清除 {changed} 轮的路径和网址")

    def replay_workspace(self, workspace: object):
        if not isinstance(workspace, dict):
            return
        self.code_workspace.set_workspace(workspace)
        self.show_focus("code")

    def detach_code_workspace(self):
        if self.workspace_detached:
            return
        self.workspace_detached = True
        self.focus_panel.workspace_host_layout.removeWidget(self.code_workspace)
        self.code_workspace.hide()
        self.code_workspace.setParent(self)
        self.code_workspace.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.code_workspace.setMinimumSize(520, 340)
        self.code_workspace.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)
        self.code_workspace.resize(GlossaWorkspace.DEFAULT_WIDTH, GlossaWorkspace.DEFAULT_HEIGHT)
        self.focus_panel.set_workspace_detached(True)
        self.code_workspace.show_workspace()

    def redock_code_workspace(self):
        if not self.workspace_detached:
            self.focus_panel.attach_workspace(self.code_workspace)
            return
        self.workspace_detached = False
        self.code_workspace.hide()
        self.code_workspace.setMinimumSize(300, 240)
        self.focus_panel.set_workspace_detached(False)
        self.focus_panel.attach_workspace(self.code_workspace)
        if self.ui_state == UiState.FOCUS and self.focus_panel.active_tab() == "code":
            self.code_workspace.show()

    def _companion_signal(self) -> str:
        if self.busy:
            return "generating"
        if self.backend_available is False:
            return "unavailable"
        if self.unread_message:
            return "unread"
        return "mode"

    def update_elapsed_status(self):
        if self.busy and self.active_request_started_at is not None:
            elapsed = max(0, int(time.monotonic() - self.active_request_started_at))
            self.conversation.status_strip.set_elapsed(elapsed)

    def tick(self):
        now = time.monotonic()
        self._tick_overlay_animations(now)
        self.bubble.tick_ornaments(now, unread=bool(self.unread_message))
        self.conversation.tick_time_light(now, busy=self.busy)

        if not self.dragging:
            speed = math.hypot(self.velocity.x(), self.velocity.y())
            if speed > 0.5:
                self.move(self.x() + int(self.velocity.x()), self.y() + int(self.velocity.y()))
                self.velocity *= 0.86
            else:
                inertia_finished = speed > 0.0
                self.velocity = QPointF(0, 0)
                if inertia_finished:
                    self.keep_role_on_available_screen()
                    self.reposition_overlays(recompute_side=True)

        self.update()

    def _render_state(self, now: float) -> GlossaRenderState:
        phase = now - self.start_time
        raw_progress = 1.0
        if now < self.transition_started + self.transition_duration:
            raw_progress = max(0.0, (now - self.transition_started) / self.transition_duration)
        transition_progress = raw_progress * raw_progress * (3 - 2 * raw_progress)
        reduced_motion = not animations_enabled()
        playback = self.pet_clock.sample(now)
        previous_pet = (self.previous_pet_clock.sample(now)
                        if raw_progress < 1. and self.previous_pet_clock is not None else None)
        resonance = 1.0
        if not reduced_motion and now < self.astra_resonance_started + ASTRA_RESONANCE_SECONDS:
            resonance = max(0.0, (now - self.astra_resonance_started) / ASTRA_RESONANCE_SECONDS)
        pat_age = now - self._pat_started
        sway = QPointF() if reduced_motion else self._drag_sway.value(now)
        return GlossaRenderState(
            phase=phase,
            breath=math.sin(phase * 2.0) * 1.0,
            mode=self.mode,
            previous_mode=self.previous_mode,
            mode_switching=self.mode_switching,
            companion_hover=self.companion_hover,
            companion_signal=self._companion_signal(),
            maple_age=now - self.maple_started,
            maple_quiver=now - self.maple_quivered,
            reduced_motion=reduced_motion,
            visual_state=self.visual_state,
            previous_visual_state=self.previous_visual_state,
            transition_progress=transition_progress,
            transition_raw_progress=raw_progress,
            astra_resonance=resonance,
            astra_xhigh=self._takeover_preset == ("astra", "xhigh"),
            pet_stage=playback.stage,
            pet_elapsed=playback.elapsed,
            pet_clip=playback.clip,
            pet_origin_elapsed=playback.origin_elapsed,
            pet_output=self.pet_output.value(now),
            previous_pet=previous_pet,
            previous_pet_output=self.previous_pet_output,
            drag_lean=sway.x(),
            drag_vertical=sway.y(),
            pat_progress=pat_age / PET_PAT_SECONDS if not reduced_motion and 0. <= pat_age < PET_PAT_SECONDS else 1.,
        )

    def paintEvent(self, event):
        painter = QPainter(self)
        # Windows passes clicks through zero-alpha pixels in a layered window.
        # Give the whole target a single alpha unit, including its empty centre.
        painter.fillPath(self.renderer.mode_hit_area, QColor(0, 0, 0, 1))
        self.renderer.render(painter, self._render_state(time.monotonic()))

    def play_maple_demo(self):
        now = time.monotonic()
        if now - self.maple_started >= CYCLE_END:
            self.maple_started = now
            self.update()

    def toggle_desktop_audio(self):
        self.audio_enabled = not self.audio_enabled
        settings = self.reasoning_control.settings
        settings.setValue("audio/enabled", self.audio_enabled)
        settings.sync()

    def _on_maple(self, position: QPointF) -> bool:
        return self.renderer.mode_hit_area.contains(position)

    def moveEvent(self, event):
        super().moveEvent(event)
        if hasattr(self, "conversation"):
            QTimer.singleShot(0, self.reposition_overlays)

    def dragEnterEvent(self, event):
        if self.session_switching or not event.mimeData().hasUrls():
            event.ignore()
            return
        local_files = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if local_files:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        if self.session_switching:
            event.ignore()
            return
        local_files = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if not local_files:
            event.ignore()
            return
        self.add_attachment_paths(local_files)
        event.acceptProposedAction()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            now = time.monotonic()
            self._pat_started = -math.inf
            self._pressed_pet = False
            self._drag_moved = False
            if self._on_maple(event.position()):
                # The mode button used to return before clearing drag inertia.
                # After a previous fling, Glossa therefore kept moving while
                # the user tried to reach her, which felt like cursor repulsion.
                self.dragging = False
                self.velocity = QPointF(0, 0)
                self._drag_sway.release(now)
                self.toggle_serious_mode()
                event.accept()
                return
            self.dragging = True
            self.velocity = QPointF(0, 0)
            self.drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self.last_global_pos = event.globalPosition().toPoint()
            self._press_global = self.last_global_pos
            state = self._render_state(now)
            self._pressed_pet = not state.reduced_motion and self.renderer.pet_hit_test(event.position(), state)
            self._drag_sway.begin(now)
            self.setCursor(QCursor(Qt.ClosedHandCursor))
            event.accept()

    def mouseMoveEvent(self, event):
        hover = self._on_maple(event.position())
        if hover != self.companion_hover:
            self.companion_hover = hover
            self.update_mode_tooltip()
            self.update()

        left_button_held = bool(event.buttons() & Qt.LeftButton)
        if self.dragging and not left_button_held:
            # Mouse release can be lost when another top-level overlay gains
            # focus. Never let later no-button moves keep towing the window.
            self.dragging = False
            self._pressed_pet = False
            self._drag_sway.release(time.monotonic())
            self.velocity = QPointF(0, 0)
            self.keep_role_on_available_screen()
            self.reposition_overlays(recompute_side=True)

        if self.dragging and left_button_held:
            global_pos = event.globalPosition().toPoint()
            if not self._drag_moved:
                if (global_pos - self._press_global).manhattanLength() < QApplication.startDragDistance():
                    event.accept()
                    return
                self._drag_moved = True
            self.move(global_pos - self.drag_offset)
            delta = global_pos - self.last_global_pos
            self.velocity = QPointF(delta.x(), delta.y())
            self._drag_sway.move(delta, time.monotonic())
            if abs(delta.x()) > 1:
                self.bubble.impulse_pendulum(-delta.x() * 3.5)
            self.last_global_pos = global_pos
            event.accept()
        elif self.companion_hover:
            self.setCursor(QCursor(Qt.PointingHandCursor))
        else:
            self.setCursor(QCursor(Qt.ArrowCursor))

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            now = time.monotonic()
            distance = (event.globalPosition().toPoint() - self._press_global).manhattanLength()
            if (self.dragging and self._pressed_pet and not self._drag_moved
                    and distance < QApplication.startDragDistance()
                    and self.renderer.pet_hit_test(event.position(), self._render_state(now))):
                # The frame clock starts the gesture once Qt's double-click window closes.
                self._pat_started = now + QApplication.doubleClickInterval() / 1000.
            self._pressed_pet = False
            self._drag_sway.release(now)
            self.dragging = False
            # Stop exactly where the user releases Glossa.  Carrying the last
            # drag delta into tick() makes the window keep sliding away from
            # the cursor and feels like the character is repelling it.
            self.velocity = QPointF(0, 0)
            self.keep_role_on_available_screen()
            self.reposition_overlays(recompute_side=True)
            if self._on_maple(event.position()):
                self.setCursor(QCursor(Qt.PointingHandCursor))
            else:
                self.setCursor(QCursor(Qt.ArrowCursor))
            event.accept()

    def leaveEvent(self, event):
        # A window leave may arrive without a final move outside the foliage.
        if self.companion_hover:
            self.companion_hover = False
            self.update_mode_tooltip()
            self.update()
        if not self.dragging:
            self.setCursor(QCursor(Qt.ArrowCursor))
        super().leaveEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._pressed_pet = False
            self._pat_started = -math.inf
            if self._on_maple(event.position()):
                event.accept()
                return
            self.show_input()
            event.accept()

    def contextMenuEvent(self, event):
        panel = GlossaContextPanel(self)
        panel.adjustSize()
        panel.move(self.panel_popup_position(event.globalPos(), panel))
        panel.show()

    def panel_popup_position(self, global_pos: QPoint, panel: "GlossaContextPanel") -> QPoint:
        x = global_pos.x()
        y = global_pos.y()
        screen = QGuiApplication.screenAt(global_pos) or QGuiApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            x = max(area.left() + 6, min(x, area.right() - panel.width() - 6))
            y = max(area.top() + 6, min(y, area.bottom() - panel.height() - 6))
        return QPoint(x, y)

    def closeEvent(self, event):
        if self.shutting_down:
            event.accept()
            return
        self.shutting_down = True
        self._cancel_screen_snip()
        self.bubble.voice_button.stop(wait=True)
        if self.temporary_mode:
            self._chat_generation += 1
            self._clear_temporary_ui()
            self._normal_ui_snapshot = None
        self._invalidate_async_generations()
        for timer in (
            self.frame_timer,
            self.elapsed_timer,
            self.health_timer,
        ):
            timer.stop()
        if self.busy:
            self.stop_active_request()
        self._close_active_response()
        try:
            self.global_hotkey.close()
        except Exception:
            LOGGER.exception("global_hotkey_close_failed")
        self._join_workers()
        self.overlay_animations.clear()
        self.reader.clear_turn()
        self.conversation.hide()
        self.focus_panel.hide()
        self.code_workspace.hide()
        event.accept()
        signal_full_shutdown()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.step_back_ui()
            event.accept()
        else:
            super().keyPressEvent(event)

    def refresh_mode_async(self):
        generation = self._next_async_generation("mode")
        fallback = (
            self.mode,
            self.current_model_name,
            self.normal_model_name,
            self.serious_model_name,
        )

        def worker():
            try:
                response = requests.get(
                    MODE_URL,
                    headers=api_headers(),
                    timeout=MODE_REQUEST_TIMEOUT,
                )
                response.raise_for_status()
                data = response.json()
                mode, current_model, normal_model, serious_model = self.parse_mode_payload(data)
                result = {
                    "generation": generation,
                    "mode": mode,
                    "current_model": current_model,
                    "model_variants": data.get("model_variants") or {},
                    "models": {k: v.get("model_name", "") for k,v in data.get("available_modes", {}).items()},
                    "normal_model": normal_model,
                    "serious_model": serious_model,
                    "ok": True,
                    "message": "",
                }
            except Exception as exc:
                LOGGER.warning("mode_refresh_failed error=%s", exc.__class__.__name__)
                result = {
                    "generation": generation,
                    "mode": fallback[0],
                    "current_model": fallback[1],
                    "normal_model": fallback[2],
                    "serious_model": fallback[3],
                    "ok": False,
                    "message": "",
                }
            self.bridge.mode_result.emit(result)

        self._start_worker(worker, name="glossa-mode-refresh")

    def refresh_vision_mode_async(self):
        generation = self._next_async_generation("vision")

        def worker():
            try:
                response = requests.get(
                    VISION_MODE_URL,
                    headers=api_headers(),
                    timeout=MODE_REQUEST_TIMEOUT,
                )
                response.raise_for_status()
                data = response.json()
                enabled = bool(data.get("vision_mode", False))
                self.bridge.vision_mode_result.emit(
                    {
                        "generation": generation,
                        "enabled": enabled,
                        "ok": True,
                        "message": "",
                    }
                )
            except Exception as exc:
                LOGGER.warning("vision_mode_refresh_failed error=%s", exc.__class__.__name__)

        self._start_worker(worker, name="glossa-vision-refresh")

    def toggle_vision_mode(self):
        if self.busy:
            self.conversation.status_strip.set_stage("这一轮结束后才能切换识图模式")
            return

        target = not self.vision_mode
        generation = self._next_async_generation("vision")

        def worker():
            try:
                response = requests.post(
                    VISION_MODE_URL,
                    json={"enabled": target},
                    headers=api_headers(),
                    timeout=MODE_REQUEST_TIMEOUT,
                )
                response.raise_for_status()
                data = response.json()
                enabled = bool(data.get("vision_mode", target))
                message = (
                    "识图模式开了，之后每句话我都会先看一眼你的屏幕再回答。"
                    if enabled
                    else "识图模式关了，我恢复自己判断要不要看屏幕。"
                )
                self.bridge.vision_mode_result.emit(
                    {
                        "generation": generation,
                        "enabled": enabled,
                        "ok": True,
                        "message": message,
                    }
                )
            except Exception as exc:
                LOGGER.warning("vision_mode_toggle_failed error=%s", exc.__class__.__name__)
                self.bridge.vision_mode_result.emit(
                    {
                        "generation": generation,
                        "enabled": not target,
                        "ok": False,
                        "message": "识图开关没有切换成功，本地核心没有回应。",
                    }
                )

        self._start_worker(worker, name="glossa-vision-toggle")

    def apply_vision_mode_change(self, enabled: bool, ok: bool, message: str):
        if self.shutting_down:
            return
        if ok:
            self.vision_mode = enabled
        if message:
            self.set_ui_state(UiState.CONVERSATION)
            self.conversation.status_strip.set_stage(message)
        self.update()

    def toggle_serious_mode(self):
        self._select_chat_mode(next_mode(self.mode))

    def _select_chat_mode(self, target_mode: str, variant: str | None = None):
        if self.session_switching or (target_mode == self.mode and variant == self.reasoning_control.model_variant):
            return
        if target_mode != self.mode:
            self.set_mode_visual(target_mode)
            play_sound("sovereign_enter" if target_mode == "takeover" else "maple_switch", enabled=self.audio_enabled)
            self.maple_quivered = time.monotonic()
        if variant and variant != self.reasoning_control.model_variant:
            # The slider persists the choice and submits the final preset once.
            index = TAKEOVER_PRESETS.index((variant, self.reasoning_control.effort))
            self.reasoning_control.slider.setValue(index)
            return
        self.current_model_name = self._selected_takeover_model() if target_mode == "takeover" else self.mode_models.get(target_mode, "")
        self.update_mode_tooltip()
        if not self.mode_switching:
            self._post_mode_preference(target_mode)

    def execute_composer_command(self, command: str):
        if self.session_switching:
            return
        if command in ("/astra", "/sol"):
            self._select_chat_mode("takeover", command[1:])
        elif command in ("/casual", "/normal", "/serious"):
            self._select_chat_mode(command[1:])
        elif command == "/temp":
            self.toggle_temporary_chat()
        elif command == "/new":
            self.reset_chat()
        elif command == "/reader":
            self.open_answer_reader()
        elif command == "/screen":
            self.entry.setText("/screen ")
            self.entry.setFocus()
        elif command == "/snip":
            self.start_screen_snip()
        elif command == "/clear":
            self._load_composer_draft({})

    def _selected_takeover_model(self):
        variant = self.reasoning_control.model_variant
        return self.takeover_models.get(variant) or VARIANT_LABELS[variant]

    def _preset_payload(self):
        if self.mode == "takeover":
            return {"model_variant": self.reasoning_control.model_variant,
                    "reasoning_effort": self.reasoning_control.effort}
        return {}

    def _preset_changed(self):
        if self.mode != "takeover":
            return
        variant, effort = self.reasoning_control.model_variant, self.reasoning_control.effort
        previous = self._takeover_preset
        self._takeover_preset = (variant, effort)
        if previous and previous[0] != "astra" and variant == "astra":
            play_sound("astra_resonance", enabled=self.audio_enabled)
        if variant != "astra":
            self.astra_resonance_started = -math.inf
        elif (previous and previous != self._takeover_preset
              and (previous[0] == "sol" or effort == "xhigh") and animations_enabled()):
            self.astra_resonance_started = time.monotonic()
        self.current_model_name = self._selected_takeover_model()
        self.update_mode_tooltip()
        if not self.turn.busy and not self.turn.finished:
            self.conversation.status_strip.set_mode_model(self.mode, self.current_model_name)
        if not self.mode_switching:
            self._post_mode_preference(self.mode)

    def _position_reasoning_control(self):
        ring = self.renderer.mode_button_rect()
        width = self.reasoning_control.width()
        left = min(round(ring.center().x() - width / 2), self.width() - width - 2)
        self.reasoning_control.move(left, round(ring.bottom() + 14))

    def _post_mode_preference(self, target_mode):
        generation = self._next_async_generation("mode")
        preset = self._preset_payload() if target_mode == "takeover" else {}
        fallback = (
            self.mode,
            self.current_model_name,
            self.normal_model_name,
            self.serious_model_name,
        )
        self.mode_switching = True
        self.update()

        def worker():
            try:
                response = requests.post(
                    MODE_URL,
                    json={"mode": target_mode, **preset},
                    headers=api_headers(),
                    timeout=MODE_REQUEST_TIMEOUT,
                )
                response.raise_for_status()
                data = response.json()
                mode, current_model, normal_model, serious_model = self.parse_mode_payload(data)
                result = {
                    "generation": generation,
                    "mode": mode,
                    "current_model": current_model,
                    "normal_model": normal_model,
                    "serious_model": serious_model,
                    "model_variants": data.get("model_variants") or {},
                    "models": {k: v.get("model_name", "") for k,v in data.get("available_modes", {}).items()},
                    "ok": True,
                    "message": "",
                }
            except Exception as exc:
                LOGGER.warning("serious_mode_toggle_failed error=%s", exc.__class__.__name__)
                result = {
                    "generation": generation,
                    "mode": fallback[0],
                    "current_model": fallback[1],
                    "normal_model": fallback[2],
                    "serious_model": fallback[3],
                    "ok": False,
                    "message": "模式偏好同步失败，下次发送将使用当前选择。",
                }
            result["selected"] = target_mode
            result["selected_preset"] = preset
            self.bridge.mode_result.emit(result)

        self._start_worker(worker, name="glossa-mode-toggle")

    def parse_mode_payload(self, data: dict) -> tuple[str, str, str, str]:
        mode = normalize_mode(data.get("mode"))
        current_model = data.get("used_model") or data.get("current_model") or ""
        available = data.get("available_modes") or {}
        normal_info = available.get("normal") or {}
        serious_info = available.get("serious") or {}
        normal_model = normal_info.get("model_name") or (current_model if mode == "normal" else self.normal_model_name)
        serious_model = serious_info.get("model_name") or (current_model if mode == "serious" else self.serious_model_name)
        return mode, current_model, normal_model, serious_model

    def apply_mode_change(
        self,
        mode: str,
        current_model: str,
        normal_model: str,
        serious_model: str,
        ok: bool,
        message: str,
    ):
        if self.shutting_down:
            return
        switched_by_user = self.mode_switching and mode != self.mode
        self.mode_switching = False
        if not ok:
            if message:
                self.set_ui_state(UiState.CONVERSATION)
                self.conversation.status_strip.set_stage(message)
            self.update()
            return

        self.set_mode_visual(mode)
        self.current_model_name = self._selected_takeover_model() if mode == "takeover" else current_model
        self.normal_model_name = normal_model
        self.serious_model_name = serious_model
        if not self.turn.busy and not self.turn.finished:
            self.conversation.status_strip.set_mode_model(self.mode, self.current_model_name)
        self.update_mode_tooltip()

        if switched_by_user:
            self.maple_quivered = time.monotonic()
        self.update()

    @staticmethod
    def model_size(model_name: str, fallback: str = "") -> str:
        return model_size_label(model_name) or fallback

    def mode_label_text(self) -> str:
        label = MODE_LABELS[self.mode]
        if self.mode == "takeover":
            slider = self.reasoning_control.slider
            return f"{label} · {slider.stop_label(slider.value())}"
        model = {"normal": self.normal_model_name, "serious": self.serious_model_name}.get(self.mode)
        size = self.model_size(model or self.current_model_name)
        return f"{label} · {size}" if size else label

    def mode_status_label(self) -> str:
        return self.mode_label_text()

    def update_mode_tooltip(self):
        self.setToolTip(("下一轮：" if self.busy else "") + self.mode_label_text() if self.companion_hover else "")

    def release_vram(self):
        if self.busy:
            return
        def worker():
            try:
                response = requests.post(f"{API_BASE_URL}/runtime/release", headers=api_headers(), timeout=55)
                message = response.json()["message"]
            except (requests.RequestException, ValueError, KeyError):
                message = "未能确认显存释放状态。"
            self.bridge.release_result.emit(message)
        self._start_worker(worker, name="glossa-release-vram")

    def _show_release_result(self, message):
        if not self.shutting_down:
            QToolTip.showText(QCursor.pos(), message, self)

    def show_input(self):
        self.set_ui_state(UiState.CONVERSATION)
        self.entry.setEnabled(not self.session_switching)
        self.attachment_btn.setEnabled(not self.session_switching)
        self.refresh_attachment_bar()
        self.refresh_send_button()
        self.conversation.focus_entry()

    def toggle_conversation_dialog(self):
        """Hide or restore the side conversation without discarding its draft."""

        if self.ui_state == UiState.SILENT:
            self.show_input()
        else:
            self.set_ui_state(UiState.SILENT)

    def choose_attachments(self):
        if self.session_switching:
            return
        selected, _ = QFileDialog.getOpenFileNames(
            self,
            "选择要发给 Glossa 的附件",
            str(Path.home()),
            SUPPORTED_FILE_DIALOG_FILTER,
        )
        if selected:
            self.add_attachment_paths(selected)

    def add_pasted_image(self, image: QImage):
        if self.session_switching:
            return
        if len(self.attachment_paths) >= MAX_ATTACHMENTS:
            self.show_attachment_error(AttachmentPolicyError("too_many_attachments", name="截图"))
            return
        try:
            shot = image_to_clipboard(image, self._screenshot_number + 1)
        except AttachmentPolicyError as error:
            self.show_attachment_error(error)
            return
        self.add_clipboard_image(shot)

    def add_clipboard_image(self, shot: ClipboardImage):
        if self.session_switching or self.shutting_down:
            return
        self._screenshot_number += 1
        if shot.number != self._screenshot_number:
            shot = ClipboardImage(self._screenshot_number, shot.png)
        self.add_attachment_paths([shot])

    def start_screen_snip(self):
        if self.shutting_down or self.session_switching or self._snipper is not None:
            return
        if len(self.attachment_paths) >= MAX_ATTACHMENTS:
            self.show_attachment_error(AttachmentPolicyError("too_many_attachments", name="截图"))
            return
        overlay = ScreenSnipperOverlay(self._screenshot_number + 1, self.current_material(), self)
        self._snipper = overlay
        overlay.captured.connect(self.add_clipboard_image)
        overlay.failed.connect(self.show_attachment_error)
        overlay.finished.connect(self._snip_finished)
        # Allow the command/menu surface to leave the desktop before freezing it.
        QTimer.singleShot(80, overlay, overlay.start)

    def _snip_finished(self):
        if self._snipper is not None:
            self._snipper.deleteLater()
            self._snipper = None

    def _cancel_screen_snip(self):
        if self._snipper is not None:
            self._snipper.cancel()

    def show_attachment_error(self, error: AttachmentPolicyError):
        if self.busy:
            QToolTip.showText(self.attachment_btn.mapToGlobal(self.attachment_btn.rect().bottomLeft()), error.user_message, self.attachment_btn)
        else:
            self.conversation.status_strip.set_stage(error.user_message)
        self.emotion = "annoyed"

    def add_attachment_paths(self, raw_paths: list[str | ClipboardImage] | tuple[str, ...]):
        if self.session_switching:
            return
        current = list(self.attachment_paths)
        errors = []
        added = 0
        for raw_path in raw_paths:
            try:
                sources = inspect_attachment_sources([*current, raw_path])
            except AttachmentBatchError as exc:
                errors.extend(exc.errors)
                continue
            updated = [source.path for source in sources]
            if len(updated) > len(current):
                added += 1
            current = updated

        self.attachment_paths = current
        self.show_input()
        self.refresh_attachment_bar()
        if errors:
            self.show_attachment_error(errors[0])
        elif added and not self.busy:
            self.conversation.status_strip.set_stage(f"已添加 {added} 个附件")
            self.emotion = "happy"

    def remove_attachment(self, target: Path | ClipboardImage):
        self.attachment_paths = [path for path in self.attachment_paths if path != target]
        self.refresh_attachment_bar()
        self.refresh_send_button()

    def refresh_attachment_bar(self):
        while self.attachment_layout.count():
            item = self.attachment_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

        count = len(self.attachment_paths)
        if hasattr(self, "focus_panel"):
            self.focus_panel.set_attached_files(self.attachment_paths)
        if count:
            # Strict single-line file bar: show filenames that fit comfortably on one row,
            # appending a plain "…" button on the right to expand the full file table in "代码与来源".
            max_row_width = 412
            ellipsis_reserve = 30
            metrics = QFontMetrics(QFont("Microsoft YaHei", 9))
            used = 0
            shown = 0
            for index, path in enumerate(self.attachment_paths):
                remaining_after = count - index - 1
                label = metrics.elidedText(path.name, Qt.ElideMiddle, 128)
                text = f"{label} ×"
                needed = metrics.horizontalAdvance(text) + 14
                budget = max_row_width - (ellipsis_reserve if remaining_after > 0 else 0)
                if shown > 0 and used + needed > budget:
                    break
                chip = QPushButton(text, self.attachment_bar)
                chip.setFixedHeight(22)
                chip.setCursor(Qt.PointingHandCursor)
                chip.setToolTip(f"{path.name}\n{path}")
                chip.clicked.connect(lambda _checked=False, selected=path: self.remove_attachment(selected))
                self.attachment_layout.addWidget(chip)
                used += needed + 5
                shown += 1

            self.attachment_layout.addStretch(1)
            if shown < count:
                more = QPushButton("…", self.attachment_bar)
                more.setObjectName("attachmentOverflowButton")
                more.setFixedHeight(22)
                more.setCursor(Qt.PointingHandCursor)
                more.setToolTip(f"共 {count} 个文件，点击在「代码与来源」展开文件表")
                more.clicked.connect(lambda: self.show_focus("sources"))
                self.attachment_layout.addWidget(more)
        self.attachment_bar.setVisible(bool(count) and self.ui_state != UiState.SILENT)
        self.conversation._content_geometry_changed()

    def refresh_send_button(self):
        ready = bool(self.entry.text().strip() or self.attachment_paths)
        self.send_btn.setEnabled(ready and not self.busy and not self.session_switching)

    def show_code_workspace(self):
        if self.workspace_detached:
            self.code_workspace.show_workspace()
            return
        self.show_focus("code")

    def choose_designated_workspace(self):
        dialog = DesignatedWorkspaceDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.notice:
            return
        if self.ui_state == UiState.SILENT and not self.turn.busy and not self.turn.body:
            self.set_bubble(dialog.notice)
        else:
            self.conversation.status_strip.set_stage(dialog.notice)

    def check_permission_requests(self):
        from computer_permissions import answer_request, pending_request, request_active
        if self.shutting_down or QApplication.activeModalWidget():
            return
        request = pending_request()
        if not request:
            return
        self.permission_timer.stop()
        try:
            folder = request["capability"] == "folder"
            action = "读写你选择的文件夹" if folder else "点击你选择的窗口、向普通文本框输入"
            box = QMessageBox(self)
            box.setWindowTitle("Glossa 申请本轮权限")
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.setText(f"本轮允许 Glossa {action}？\n\n你的任务\n{request['task']}\n\n"
                        f"模型申请的目标\n{request['target']}\n\n模型给出的理由\n{request['reason']}")
            allow = box.addButton("选择文件夹并允许" if folder else "选择窗口并允许", QMessageBox.ButtonRole.AcceptRole)
            deny = box.addButton("拒绝", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(deny)
            box.setEscapeButton(deny)
            expiry = QTimer(box)
            expiry.timeout.connect(lambda: None if request_active(request["id"]) else box.reject())
            expiry.start(500)
            box.exec()
            expiry.stop()
            choice = None
            if box.clickedButton() is allow:
                choice = (QFileDialog.getExistingDirectory(self, "仅本轮允许读写此文件夹")
                          if folder else pick_control_window(self))
            answer_request(request["id"], choice)
        finally:
            self.permission_timer.start()

    def hide_input(self):
        self.set_ui_state(UiState.SILENT)
        self.setFocus(Qt.MouseFocusReason)

    def toggle_temporary_chat(self):
        if self.session_switching:
            return
        if not self.temporary_mode and (self.busy or self.mode_switching):
            self.conversation.status_strip.set_stage("请等待当前回复完成，再进入临时会话")
            return
        self.session_switching = True
        self.show_input()
        self.conversation.set_temporary_mode(self.temporary_mode, switching=True)
        self.entry.setEnabled(False)
        self.attachment_btn.setEnabled(False)
        self.send_btn.setEnabled(False)
        if self.temporary_mode:
            self._chat_generation += 1
            self._invalidate_async_generations()
            self._clear_temporary_ui()
        self._request_session_change("exit" if self.temporary_mode else "enter")

    def _request_session_change(self, action: str):
        if self.shutting_down:
            return
        generation = self._next_async_generation("session")

        def worker():
            with private_logs():
                try:
                    endpoint = "/exit" if action == "exit" else "/temporary"
                    response = requests.post(SESSION_URL + endpoint, headers=api_headers(), timeout=MODE_REQUEST_TIMEOUT)
                    data = response.json()
                    if not isinstance(data, dict):
                        raise ValueError("invalid_session_response")
                except Exception:
                    data = {"ok": False, "message": "未能确认会话切换。请检查本地核心后重试；临时内容不会保存。"}
                data.update(_session_action=action, generation=generation)
                if not self.shutting_down:
                    self.bridge.session_result.emit(data)

        self._start_worker(worker, name="glossa-session-change")

    def _clear_temporary_ui(self):
        self._cancel_screen_snip()
        self.entry.replace_input_history()
        self.reader.clear_turn()
        self.turn = DesktopTurn()
        self.reply_history = ReplyHistory()
        self._set_alternate_draft(None)
        self.answer_collapsed = False
        if self.turn_store.memory_only:
            self.turn_store.clear()
        self.entry.clear()
        self.attachment_paths.clear()
        self.refresh_attachment_bar()
        self.set_bubble("")
        self.last_reply_data = {}
        self.last_turn_evidence = []
        self.unread_message = ""
        self.conversation.set_busy(False)
        self.conversation.status_strip.clear_turn()
        self.focus_panel.set_turns([])
        self.focus_panel.memory_editor.clear()
        self.focus_panel.core_memory_editor.clear()
        self.code_workspace.clear_content()
        self.history_page_cursor = None
        self.source_page_cursor = None
        clear_render_caches()

    def _activate_temporary_ui(self, session_id: str):
        if not self.temporary_mode:
            self._normal_ui_snapshot = {
                "turn_store": self.turn_store, "bubble": self.bubble_text,
                "reply_history": self.reply_history,
                "draft": self.entry.text(), "attachments": list(self.attachment_paths),
                "input_history": self.entry.input_history(),
                "alternate_draft": self.alternate_draft,
                "last_reply": self.last_reply_data, "evidence": self.last_turn_evidence,
                "unread": self.unread_message, "mode": self.mode, "model": self.current_model_name,
                "vision": self.vision_mode,
                "memory_editor": self.focus_panel.memory_editor.toPlainText(),
                "core_editor": self.focus_panel.core_memory_editor.toPlainText(),
                "workspace": {"kind": "code", "title": self.code_workspace.current_title,
                              "language": self.code_workspace.current_language, "content": self.code_workspace.editor.toPlainText()},
                "workspace_visible": self.code_workspace.isVisible(),
            }
        self._chat_generation += 1
        self._invalidate_async_generations()
        self.turn_store = TurnStore(memory_only=True)
        self.temporary_mode = True
        self.temporary_session_id = session_id
        self.conversation.setWindowTitle("临时会话")
        self.sync_material()
        self._clear_temporary_ui()
        for name in ("memory", "core_memory"):
            self.focus_panel.pages[name].setEnabled(False)
        self.focus_panel.hide()
        self.code_workspace.hide()
        self.show_input()
        self.conversation.status_strip.set_stage("本次对话只在内存中保留；退出后清空，恢复普通会话")

    def _restore_normal_ui(self):
        self._chat_generation += 1
        self._invalidate_async_generations()
        self._clear_temporary_ui()
        normal = self._normal_ui_snapshot or {}
        self.turn_store = normal.get("turn_store") or TurnStore()
        self.reply_history = normal.get("reply_history") or ReplyHistory()
        self.temporary_mode = False
        self.temporary_session_id = None
        self.conversation.setWindowTitle(self.active_conversation_title or "Glossa")
        self._normal_ui_snapshot = None
        self.sync_material()
        for name in ("memory", "core_memory"):
            self.focus_panel.pages[name].setEnabled(True)
        self.entry.setText(str(normal.get("draft") or ""))
        self.entry.replace_input_history(normal.get("input_history", ()))
        self.attachment_paths = list(normal.get("attachments") or [])
        self._set_alternate_draft(normal.get("alternate_draft"))
        self.refresh_attachment_bar()
        self.set_bubble(str(normal.get("bubble") or ""))
        self.last_reply_data = dict(normal.get("last_reply") or {})
        self.last_turn_evidence = list(normal.get("evidence") or [])
        self.unread_message = str(normal.get("unread") or "")
        self.conversation.status_strip.set_evidence(self.last_turn_evidence)
        self.focus_panel.memory_editor.setPlainText(str(normal.get("memory_editor") or ""))
        self.focus_panel.core_memory_editor.setPlainText(str(normal.get("core_editor") or ""))
        self.set_mode_visual(str(normal.get("mode") or self.mode))
        self.current_model_name = str(normal.get("model") or self.current_model_name)
        self.vision_mode = bool(normal.get("vision", self.vision_mode))
        self.code_workspace.set_workspace(normal.get("workspace") or {})
        if not normal.get("workspace_visible"):
            self.code_workspace.hide()
        self.refresh_focus_turns()
        self.conversation.status_strip.set_stage("临时会话已退出，本次内容已清除")

    def apply_session_result(self, result: object):
        if self.shutting_down or not isinstance(result, dict):
            return
        action = str(result.get("_session_action") or "status")
        if result.get("_expected_chat_generation") is not None and result["_expected_chat_generation"] != self._chat_generation:
            return
        if action == "status" and (self.session_switching or self.busy):
            return
        if result.get("generation") is not None and not self._is_current_generation("session", result["generation"]):
            return
        if result.get("ending") and action == "exit":
            self.conversation.status_strip.set_stage("正在停止生成并清空临时会话…")
            QTimer.singleShot(700, lambda: self._request_session_change("exit"))
            return
        if not result.get("ok", True):
            self.session_switching = False
            self.conversation.set_temporary_mode(self.temporary_mode)
            self.conversation.set_busy(self.busy)
            self.conversation.status_strip.set_stage(str(result.get("message") or "切换未完成，请重试"))
            self.refresh_send_button()
            return
        active = bool(result.get("temporary"))
        if active and result.get("session_id") != self.temporary_session_id:
            self._activate_temporary_ui(str(result["session_id"]))
        elif not active and self.temporary_mode:
            self._restore_normal_ui()
        self.session_switching = False
        self.conversation.set_temporary_mode(active)
        if not active:
            self.update_conversation_identity(result)
        self.conversation.set_busy(self.busy)
        self.refresh_send_button()
        self.update_mode_tooltip()

    def reset_chat(self):
        if self.busy:
            self.conversation.status_strip.set_stage("先停止生成或等这一轮结束，再另开对话")
            return
        if not self.session_switching:
            self.send_payload({"message": "重置对话", "reset": True}, draft=self._take_composer_draft())

    def update_conversation_identity(self, data: dict, *, receiving_reply=False):
        cid = data.get("conversation_id")
        if cid:
            entering = str(cid) != self.active_conversation_id
            switched = self.active_conversation_id is not None and cid != self.active_conversation_id
            self.active_conversation_id = str(cid)
            self.active_conversation_title = str(data.get("conversation_title") or self.active_conversation_title or "未命名对话")
            if switched:
                self._cancel_screen_snip()
                self.entry.replace_input_history()
                self._set_alternate_draft(None)
                self.reader.clear_turn()
                self.reply_history = ReplyHistory()
                self.set_bubble("")
                self.last_reply_data = {}
                self.last_turn_evidence = []
                self.unread_message = ""
                self.conversation.status_strip.clear_turn()
                self.code_workspace.clear_content()
            if entering and not self.temporary_mode:
                self.reply_history.bind_archive(self.turn_store.data_dir, str(cid), str(data.get("request_id") or ""))
                if not receiving_reply and not self.turn.body and not self.busy:
                    archived = self.reply_history.restore_latest()
                    if archived:
                        self.set_bubble(archived)
        if not self.temporary_mode and self.active_conversation_id:
            self.conversation.setWindowTitle(self.active_conversation_title)

    def send_message(self):
        if self.busy or self.session_switching:
            return
        original = self.entry.text()
        text = original.strip()
        selected_paths = list(self.attachment_paths)
        if not text and not selected_paths:
            return

        payload = {"message": text}
        if text in {"/reset", "重置", "清空对话"}:
            payload = {"message": "重置对话", "reset": True}
            selected_paths = []
        elif selected_paths:
            payload["attachments"] = [
                {"screenshot_number": item.number, "png_base64": base64.b64encode(item.png).decode("ascii")}
                if isinstance(item, ClipboardImage) else {"path": str(item)}
                for item in selected_paths
            ]

        if not payload.get("reset"):
            self.entry.record_sent_text(original)
        self.send_payload(payload, draft=self._take_composer_draft())

    def _composer_draft(self) -> dict:
        return {"message": self.entry.text(), "attachments": tuple(self.attachment_paths)}

    def _load_composer_draft(self, draft: dict) -> None:
        self.entry.setText(str(draft.get("message") or ""))
        self.attachment_paths = [item if isinstance(item, ClipboardImage) else Path(item)
                                 for item in draft.get("attachments") or ()]
        self.refresh_attachment_bar()
        self.refresh_send_button()

    def _set_alternate_draft(self, draft: dict | None) -> None:
        self.alternate_draft = draft
        self.conversation.status_strip.show_alternate_draft(draft is not None)

    def _take_composer_draft(self) -> dict:
        draft = self._composer_draft()
        # Sending one of two drafts leaves the other one in the editor.
        self._load_composer_draft(self.alternate_draft or {})
        self._set_alternate_draft(None)
        return draft

    def swap_composer_draft(self) -> None:
        if not self.alternate_draft or self.busy or self.session_switching:
            return
        current = self._composer_draft()
        saved = self.alternate_draft
        self._set_alternate_draft(current if current["message"] or current["attachments"] else None)
        self._load_composer_draft(saved)
        self.conversation.focus_entry()

    def restore_inflight_draft(self, draft):
        if not isinstance(draft, dict) or not (draft.get("message") or draft.get("attachments")):
            return
        if self.entry.text() or self.attachment_paths:
            self._set_alternate_draft(draft)
        else:
            self._load_composer_draft(draft)
        if self.ui_state == UiState.SILENT:
            self.show_input()
        else:
            self.conversation.show_conversation_controls()
            self.conversation.focus_entry()
        self.refresh_attachment_bar()

    def send_payload(self, payload: dict, draft: dict[str, object] | None = None):
        if self.busy or self.session_switching:
            return
        request_id = uuid.uuid4().hex
        payload = dict(payload)
        payload.update(mode=self.mode, reasoning_effort=self.reasoning_control.effort)
        if self.mode == "takeover":
            payload["model_variant"] = self.reasoning_control.model_variant
        if self.mode == "serious" and self.conversation.strata_button.isChecked():
            payload["strata"] = True
        sent_model = self.current_model_name
        self._chat_generation += 1
        chat_generation = self._chat_generation
        private_delivery = self.temporary_mode
        if private_delivery:
            payload["session_id"] = self.temporary_session_id
        payload["request_id"] = request_id
        self.reply_history.begin_turn()
        self.turn = DesktopTurn(request_id=request_id, started_at=time.monotonic(), busy=True,
                                mode=self.mode, model=sent_model,
                                draft={**(draft or {}), "request_id": request_id, "reset": bool(payload.get("reset"))})
        self.play_maple_demo()
        self.last_turn_evidence = []
        self.emotion = "thinking"
        self.set_visual_state("thinking")
        self.answer_collapsed = False
        self.conversation.status_strip.clear_turn()
        self.conversation.status_strip.set_mode_model(self.mode, self.current_model_name)
        self.conversation.set_busy(True)
        self.conversation.status_strip.set_stage("正在准备本轮请求…")
        self.set_bubble("")
        self.refresh_send_button()
        def worker():
            response = None
            try:
                response = requests.post(
                    API_STREAM_URL,
                    params={"token_progress": "true"},
                    json=payload,
                    headers=api_headers(),
                    stream=True,
                    timeout=REQUEST_TIMEOUT,
                )
                if not self._register_active_response(response):
                    raise RuntimeError("desktop_shutting_down")
                response.raise_for_status()
                final_result: dict | None = None
                for raw_line in response.iter_lines(decode_unicode=False):
                    if not raw_line:
                        continue
                    if isinstance(raw_line, bytes):
                        line = raw_line.decode("utf-8")
                    else:
                        line = str(raw_line)
                    event = json.loads(line)
                    if not isinstance(event, dict):
                        continue
                    event_type = str(event.get("type") or "")
                    if event_type == "result":
                        candidate = event.get("result")
                        if isinstance(candidate, dict):
                            final_result = candidate
                    elif event_type in {"status", "text_delta", "reset", "token_usage"}:
                        event.setdefault("request_id", request_id)
                        self.bridge.progress.emit(event)
                if final_result is None:
                    raise ValueError("stream ended without a result event")
                data = final_result
                data.setdefault("request_id", request_id)
                data["_delivery"] = "completed"
            except requests.exceptions.ConnectionError:
                LOGGER.warning("chat_request_failed error=connection")
                data = {
                    "ok": False,
                    "reply": "Glossa 的本地核心还没启动。双击桌面 Glossa 再试。",
                    "emotion": "annoyed",
                    "action": "twitch",
                    "intensity": 0.8,
                    "duration_ms": 1400,
                    "mode": payload["mode"],
                    "used_model": sent_model,
                    "workspace": {},
                    "request_id": request_id,
                    "_delivery": "connection_failed",
                }
            except requests.exceptions.Timeout:
                LOGGER.warning("chat_request_failed error=timeout")
                data = {
                    "ok": False,
                    "reply": "Glossa 的本地核心连接超时，请确认它仍在运行。",
                    "emotion": "sleepy",
                    "action": "sleep",
                    "intensity": 0.4,
                    "duration_ms": 1600,
                    "mode": payload["mode"],
                    "used_model": sent_model,
                    "workspace": {},
                    "request_id": request_id,
                    "_delivery": "connection_timeout",
                }
            except Exception as exc:
                LOGGER.exception("chat_request_failed error=%s", exc.__class__.__name__)
                data = {
                    "ok": False,
                    "reply": f"连接出了点问题：{exc.__class__.__name__}",
                    "emotion": "annoyed",
                    "action": "twitch",
                    "intensity": 0.8,
                    "duration_ms": 1400,
                    "mode": payload["mode"],
                    "used_model": sent_model,
                    "workspace": {},
                    "request_id": request_id,
                    "_delivery": "protocol_failed",
                }
            finally:
                if response is not None:
                    self._release_active_response(response)
                    try:
                        response.close()
                    except Exception:
                        pass

            if not self.shutting_down:
                data["_chat_generation"] = chat_generation
                data["_private_delivery"] = private_delivery
                self.bridge.finished.emit(data)

        self._start_worker(worker, name="glossa-chat-request")

    def stop_active_request(self):
        if not self.turn.request_stop():
            return
        request_id = self.turn.request_id
        self.turn.stage = "正在停止生成…"
        self.conversation.status_strip.set_stage(self.turn.stage)
        self.conversation.status_strip.set_pause_pending(True)

        def worker():
            try:
                response = requests.post(
                    CANCEL_URL,
                    json={"request_id": request_id, "allow_early": True},
                    headers=api_headers(),
                    timeout=MODE_REQUEST_TIMEOUT,
                )
                response.raise_for_status()
                payload = response.json()
                if payload.get("cancelled"):
                    self.bridge.progress.emit({"type": "status", "phase": "cancel_confirmed",
                                               "request_id": request_id})
                else:
                    too_late = bool(payload.get("too_late"))
                    status = str(payload.get("status") or "")
                    if too_late:
                        phase = "cancel_too_late"
                        message = "本轮写入已提交" if status == "committed" else "正在保存回复…"
                    elif status == "not_active":
                        phase = "cancel_too_late"
                        message = "本轮已结束，正在接收结果…"
                    else:
                        phase = "cancel_failed"
                        message = "未能停止生成，可以重试"
                    self.bridge.progress.emit(
                        {
                            "type": "status",
                            "phase": phase,
                            "message": message,
                            "request_id": request_id,
                        }
                    )
            except Exception as exc:
                LOGGER.warning("chat_cancel_failed error=%s", exc.__class__.__name__)
                self.bridge.progress.emit(
                    {
                        "type": "status",
                        "phase": "cancel_failed",
                        "message": "未能停止生成，可以重试",
                        "request_id": request_id,
                    }
                )

        self._start_worker(worker, name="glossa-chat-cancel")

    def apply_stream_event(self, event: object):
        if self.shutting_down or not self.busy or not isinstance(event, dict):
            return
        event_request_id = str(event.get("request_id") or "")
        if event_request_id and event_request_id != str(self.active_request_id or ""):
            return
        event_type = str(event.get("type") or "")
        if event_type == "token_usage":
            count = event.get("output_tokens")
            if type(count) is int and count >= 0:
                self.conversation.status_strip.set_output_tokens(count, event.get("estimated") is True)
            return
        if self.turn.stop_pending and event_type == "status" and not str(event.get("phase")).startswith("cancel"):
            return
        if event_type == "reset":
            self.pet_output.set(0., time.monotonic())
            self.stream_partial_text = ""
            self.set_bubble("")
            if not self.turn.stop_pending:
                self.turn.stage = ""
                self.conversation.status_strip.set_stage(self.turn.stage)
            return
        if event_type == "text_delta":
            delta = str(event.get("delta") or "")
            if not delta:
                return
            self.pet_output.set(1., time.monotonic())
            if not self.turn.stop_pending:
                self.turn.stage = ""
                self.conversation.status_strip.set_stage("")
            self.set_bubble(self.turn.body + delta, follow_tail=True)
            return
        if event_type != "status":
            return

        phase = str(event.get("phase") or "")
        message = str(event.get("message") or "").strip()
        if phase == "cancel_confirmed":
            self.apply_reply({"request_id": event_request_id, "error": "request_cancelled",
                              "latency_ms": int(1000 * (time.monotonic() - self.turn.started_at))
                              if self.turn.started_at is not None else 0})
            return
        if phase == "quality_retry":
            attempt = int(event.get("attempt") or 2)
            total = int(event.get("max_attempts") or 2)
            message = f"完整性检查未通过，重试 {attempt}/{total}"
        elif phase == "fallback" and not message:
            message = "切换模型…"
        elif phase == "tool_analysis" and not message:
            message = "正在结合屏幕/文件内容分析…"
        elif phase == "attachment_loading" and not message:
            message = "正在安全读取附件…"
        elif phase == "attachment_ready" and not message:
            message = "正在结合附件内容回答…"
        elif phase == "generating":
            self.turn.stage = ""
            self.conversation.status_strip.set_stage("")
            return
        elif phase == "attempt_started":
            message = "正在准备本轮请求…"
        if message:
            self.stream_status_text = message
            self.conversation.status_strip.set_stage(message)
        if phase == "cancel_failed":
            self.turn.stop_pending = False
            self.conversation.status_strip.set_pause_pending(False)

    def build_turn_evidence(self, data: dict) -> list[dict[str, object]]:
        evidence: list[dict[str, object]] = []
        for citation in data.get("web_citations") or []:
            if isinstance(citation, dict) and citation.get("url"):
                title = str(citation.get("title") or citation["url"])
                evidence.append({"kind": "web_search", "title": title, "url": citation["url"],
                                 "label": title, "detail": citation["url"]})
        steps = data.get("tool_steps")
        if isinstance(steps, list):
            # Step one is represented by the legacy top-level tool metadata.
            # Pass only flat metadata to prevent recursive/nested tool traces.
            for step in steps[1:5]:
                if not isinstance(step, dict):
                    continue
                if not step.get("ok", True):
                    evidence.append({"kind": "tool", "label": "读取未完成", "detail": str(step.get("error") or "调用失败、被拦截或重复调用已停止")})
                    continue
                metadata = {key: value for key, value in step.items() if key != "tool_steps"}
                evidence.extend(self.build_turn_evidence(metadata))
        attachments = data.get("attachment_results")
        if isinstance(attachments, list):
            for raw in attachments:
                if not isinstance(raw, dict):
                    continue
                name = str(raw.get("name") or "附件")
                chars = max(0, int(raw.get("chars_injected") or 0))
                facts = [f"实际读入 {chars:,} 字"]
                if raw.get("truncated"):
                    facts.append("已截断")
                if raw.get("sensitive_content_omitted"):
                    facts.append("敏感值已打码")
                evidence.append(
                    {
                        "kind": "attachment",
                        "name": name,
                        "label": f"{name} · {chars:,} 字",
                        "detail": " · ".join(facts),
                        "chars_injected": chars,
                        "truncated": bool(raw.get("truncated")),
                        "sensitive_content_omitted": bool(raw.get("sensitive_content_omitted")),
                    }
                )

        if data.get("screen_context_triggered"):
            title = str(data.get("screen_context_window_title") or "当前屏幕")
            application = str(data.get("screen_context_application") or "")
            detail = {"native": "窗口画面", "description": "视觉描述", "ocr_only": "仅 OCR 文字",
                      "unavailable": "未取得可用画面"}.get(data.get("screen_context_vision_mode"), "读取屏幕")
            if data.get("screen_context_vision_mode") in {"native", "description"}:
                detail += f" · {data.get('screen_context_vision_engine') or '视觉模型'}"
            if application:
                detail += f" · {application}"
            if data.get("screen_context_sensitive_omitted"):
                detail += " · OCR 敏感文本已打码"
            evidence.append(
                {
                    "kind": "screen",
                    "window_title": title,
                    "application": application,
                    "label": f"屏幕 · {title}",
                    "detail": detail,
                    "sensitive_content_omitted": bool(data.get("screen_context_sensitive_omitted")),
                    "captured_at": data.get("screen_context_timestamp"),
                }
            )

        tool = str(data.get("tool") or "")
        if tool == "web_search":
            results = data.get("results")
            rows = [row for row in results if isinstance(row, dict)] if isinstance(results, list) else []
            urls = [str(row.get("url") or "") for row in rows if row.get("url")]
            count = len(rows)
            evidence.append(
                {
                    "kind": "web_search",
                    "query": str(data.get("query") or ""),
                    "label": f"联网 · {count} 条",
                    "detail": f"搜索：{data.get('query') or '未命名检索'}",
                    "result_count": count,
                    "urls": urls,
                    "fetched_at": data.get("fetched_at"),
                }
            )
        elif tool == "web_fetch" or data.get("url"):
            url = str(data.get("url") or "")
            title = str(data.get("title") or "网页")
            evidence.append(
                {
                    "kind": "web_fetch",
                    "title": title,
                    "url": url,
                    "label": f"网页 · {title}",
                    "detail": url or title,
                    "truncated": bool(data.get("file_truncated")),
                    "fetched_at": data.get("fetched_at"),
                }
            )
        elif data.get("path"):
            path = str(data.get("path") or "")
            evidence.append(
                {
                    "kind": "file",
                    "path": path,
                    "label": f"文件 · {Path(path).name or path}",
                    "detail": path,
                    "truncated": bool(data.get("file_truncated")),
                    "encoding": data.get("file_encoding"),
                }
            )

        if data.get("truncated"):
            evidence.append(
                {
                    "kind": "response",
                    "label": "回答已截断",
                    "detail": "模型达到本轮输出上限，已保留生成到的正文。",
                    "truncated": True,
                }
            )
        return evidence

    def persist_turn_record(
        self,
        data: dict,
        *,
        reply: str,
        workspace: dict | None,
        evidence: list[dict[str, object]],
        draft: dict,
    ):
        if (data.get("temporary") or data.get("_private_delivery")) and not self.turn_store.memory_only:
            return
        user_text = str(draft.get("message") or "").strip()
        if not user_text and draft.get("attachments"):
            user_text = "（仅发送附件）"
        try:
            self.turn_store.append_turn(
                request_id=str(data.get("request_id") or draft.get("request_id") or ""),
                user_text=user_text,
                assistant_text=reply,
                mode=str(data.get("mode") or self.turn.mode),
                model=str(data.get("used_model") or self.turn.model),
                latency_ms=data.get("latency_ms") or 0,
                workspace=workspace or {},
                evidence=evidence,
            )
        except Exception as exc:
            LOGGER.warning("turn_ledger_write_failed error=%s", exc.__class__.__name__)

    def apply_reply(self, result: object):
        if self.shutting_down:
            return
        data = dict(result) if isinstance(result, dict) else {}
        if data.get("_chat_generation") is not None and data["_chat_generation"] != self._chat_generation:
            return
        if (data.get("temporary") or data.get("_private_delivery")) and not self.temporary_mode:
            return
        if data.get("session_id") and data["session_id"] != self.temporary_session_id:
            return
        request_id = data.get("request_id")
        if request_id and (self.turn.request_id and self.turn.request_id != request_id
                           or self.turn.finished and not self.turn.busy):
            return
        if "_chat_generation" in data and not self.turn.busy:
            return
        draft = self.turn.draft or {}
        delivery = str(data.pop("_delivery", "completed"))
        reset_requested = bool(draft.get("reset"))
        error = str(data.get("error") or "")
        cancelled = error == "request_cancelled"
        restored_draft = self.turn.finish(data, delivery)
        reply = self.turn.body
        new_conversation = bool(data.get("ok") and data.get("new_conversation"))
        if data.get("ok") and (new_conversation or reset_requested):
            self.entry.replace_input_history()
        if new_conversation:
            self.update_conversation_identity(data, receiving_reply=True)
            self.code_workspace.clear_content()
        elif not self.temporary_mode and data.get("conversation_id"):
            self.update_conversation_identity(data, receiving_reply=True)
        emotion = str(data.get("emotion") or "idle")
        mode = str(data.get("mode") or self.turn.mode)
        used_model = str(data.get("used_model") or self.turn.model)
        workspace = data.get("workspace")
        workspace_payload = workspace if isinstance(workspace, dict) else {}
        evidence = self.build_turn_evidence(data)
        self.last_turn_evidence = evidence
        self.last_reply_data = dict(data)
        if reply and not (reset_requested or new_conversation) and (data.get("ok") or cancelled):
            self.reply_history.remember(str(request_id or draft.get("request_id") or uuid.uuid4().hex), reply)

        self.conversation.set_busy(False)
        self.conversation.status_strip.set_pause_pending(False)
        self.conversation.status_strip.set_evidence(evidence)
        self.conversation.status_strip.set_mode_model(mode, used_model, display_mode=self.mode)
        latency_seconds = max(0, int(data.get("latency_ms") or 0)) / 1000
        completed = (bool(data.get("ok")) and delivery == "completed" and not error
                     and not reset_requested and not new_conversation)
        self.conversation.status_strip.finish_timing(
            round(latency_seconds), completed=completed, estimated_cost_usd=data.get("estimated_cost_usd")
        )
        if completed and data.get("reply"):
            play_sound("reply_done", enabled=self.audio_enabled)
        self.set_bubble(reply, follow_tail=bool(request_id and data.get("ok") and not reset_requested and not new_conversation))
        if cancelled:
            self.conversation.status_strip.set_stage("已停止生成 · 本轮未写入记忆")
        else:
            if delivery == "completed" and not error:
                self.conversation.status_strip.set_stage("已另开对话 · 原对话已保留" if new_conversation else "")
            elif error == "attachment_validation_failed":
                self.conversation.status_strip.set_stage("附件未读取，本轮没有发送给模型")
            else:
                self.conversation.status_strip.set_stage("本轮没有完整完成")
        self.conversation.status_strip.set_overflow(self.bubble.overflow)
        if isinstance(workspace, dict) and (not reset_requested or data.get("ok")):
            self.code_workspace.set_workspace(workspace)
        self.update_mode_tooltip()
        self.emotion = emotion
        self.set_visual_state("normal")
        if delivery == "completed" and not cancelled and error != "attachment_validation_failed" and data.get("source") != "reset" and not reset_requested:
            self.persist_turn_record(
                data,
                reply=reply,
                workspace=workspace_payload,
                evidence=evidence,
                draft=draft,
            )
            if self.ui_state == UiState.FOCUS:
                self.refresh_focus_turns()
        if self.ui_state == UiState.SILENT and not cancelled:
            self.unread_message = reply
        if restored_draft is not None:
            self.restore_inflight_draft(restored_draft)
        self.refresh_send_button()

    def _toggle_strata(self, enabled):
        token = "strata-" + uuid.uuid4().hex if enabled else self._strata_request
        self._strata_request = token if enabled else ""
        button = self.conversation.strata_button
        button.setToolTip("正在启动 Strata，可继续输入或发送" if enabled else "启动 Strata 高速处理")
        if not token:
            return
        def worker():
            try:
                response = requests.post(f"{API_BASE_URL}/runtime/strata", headers=api_headers(),
                                         json={"enabled": enabled, "request_id": token}, timeout=(5, 300))
                ready = response.ok and response.json().get("ok") is True
            except (requests.RequestException, ValueError):
                ready = False
            if enabled:
                self.bridge.strata_result.emit(token, ready)
        self._start_worker(worker, name="glossa-strata-switch")

    def _strata_prepared(self, token, ready):
        if self._strata_request != token:
            return
        button = self.conversation.strata_button
        if ready:
            button.setToolTip("Strata 高速处理已开启，点击恢复默认引擎")
        else:
            self._strata_request = ""
            button.setChecked(False)
            button.setToolTip("Strata 启动失败，点击重试")
            if not self.busy:
                self.conversation.status_strip.set_stage("Strata 启动失败，当前使用第三档默认引擎")

    def set_mode_visual(self, mode: str):
        normalized = normalize_mode(mode)
        self.conversation.strata_button.setVisible(normalized == "serious")
        if normalized != "serious":
            self.conversation.strata_button.setChecked(False)
        if normalized == self.mode:
            self.sync_material()
            return
        self.previous_mode = self.mode
        self._pat_started = -math.inf
        self._pressed_pet = False
        self.previous_visual_state = self.visual_state
        now = time.monotonic()
        self.previous_pet_clock = self.pet_clock
        self.previous_pet_output = self.pet_output.value(now)
        self.pet_clock = PetTimeline(self.visual_state, now)
        self.mode = normalized
        self.reasoning_control.set_mode(normalized)
        # set_mode restores the saved selection with its signals blocked.
        self._takeover_preset = (
            (self.reasoning_control.model_variant, self.reasoning_control.effort)
            if normalized == "takeover" else None
        )
        self.astra_resonance_started = -math.inf
        self._position_reasoning_control()
        panel = self.focus_panel
        if (panel.isVisible() and panel.active_tab() == "core_memory"
                and not self.temporary_mode and not self.session_switching
                and not panel.core_memory_editor.document().isModified()
                and (normalized == "takeover" or self.previous_mode == "takeover")):
            self.refresh_core_memory_async()
        if normalized == "takeover":
            self.current_model_name = self._selected_takeover_model()
        self.transition_duration = 0.32
        if normalized == "takeover":
            self.transition_duration = TAKEOVER_ENTRY_SECONDS
        elif self.previous_mode == "takeover":
            self.transition_duration = TAKEOVER_EXIT_SECONDS
        self.transition_started = now
        self.sync_material()
        self.update()

    def set_visual_state(self, state: str):
        if state == self.visual_state:
            return
        now = time.monotonic()
        # Request gestures and mode entrances have independent playheads.
        if now >= self.transition_started + self.transition_duration:
            self.previous_mode = self.mode
            self.previous_visual_state = self.visual_state
        self.pet_clock.request(state, now, self.mode, self.renderer.pet.duration,
                               reduced_motion=not animations_enabled())
        self.pet_output.set(0., now)
        self.visual_state = state
        self.update()

    def set_bubble(self, text: str, *, follow_tail: bool = False):
        normalized = str(text or "")
        self.turn.body = normalized
        self.reader.refresh(self.turn, streaming=follow_tail)
        if normalized and self.reply_history.follow_when_ready:
            self.reply_history.follow_live()
        if self.reply_history.view is None:
            self.bubble.set_text(normalized, follow_tail=follow_tail)
        elif self.bubble._raw_text != self.reply_history.view.body:
            self.bubble.set_text(self.reply_history.view.body)
            self.bubble.text_edit.verticalScrollBar().setValue(0)
        self._sync_answer_body_visibility()
        self.update()


def render_preview(path: Path) -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    widget = GlossaWindow()
    image = QImage(widget.size(), QImage.Format_ARGB32_Premultiplied)
    image.fill(QColor(0, 0, 0, 0))
    painter = QPainter(image)
    widget.render(painter, QPoint(0, 0))
    painter.end()
    image.save(str(path))
    app.quit()
    return 0


def main() -> int:
    app = QApplication(sys.argv)
    font = app.font()
    font.setFamilies(PROSE_FAMILIES)
    app.setFont(font)
    app.setQuitOnLastWindowClosed(True)
    app.setApplicationName(DISPLAY_NAME)

    if len(sys.argv) == 3 and sys.argv[1] == "--render-preview":
        return render_preview(Path(sys.argv[2]))

    if os.name == "nt":
        from screen_windows import register_desktop_process

        marker = register_desktop_process()
    else:
        marker = None
    try:
        window = GlossaWindow()
        window.show()
        return app.exec()
    finally:
        if marker is not None:
            marker.Close()


if __name__ == "__main__":
    raise SystemExit(main())
