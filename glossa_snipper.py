"""Select a region across frozen screens and return an in-memory PNG attachment."""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil

from PySide6.QtCore import QBuffer, QIODevice, QObject, QPoint, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPen, QScreen
from PySide6.QtWidgets import QWidget

from attachments import MAX_IMAGE_PIXELS, AttachmentPolicyError, ClipboardImage
from glossa_theme import get_palette


def image_to_clipboard(image: QImage, number: int) -> ClipboardImage:
    """Encode the original pixels, including alpha for images pasted by the user."""
    if image.width() * image.height() > MAX_IMAGE_PIXELS:
        raise AttachmentPolicyError("image_too_large", name="截图")
    buffer = QBuffer()
    if image.isNull() or not buffer.open(QIODevice.WriteOnly) or not image.save(buffer, "PNG"):
        raise AttachmentPolicyError("read_failed", name="截图")
    return ClipboardImage(number, bytes(buffer.data()))


@dataclass(frozen=True)
class ScreenTile:
    # Geometry in a shared desktop coordinate space. On Windows Qt keeps screen
    # origins in native pixels, even when the screens have different DPI.
    bounds: QRect
    image: QImage


def _crop_layout(tiles, selection):
    bounds = QRect()
    for tile in tiles:
        bounds = bounds.united(tile.bounds)
    rect = selection.normalized().intersected(bounds)
    visible = [tile for tile in tiles if rect.intersects(tile.bounds)]
    density = max((tile.image.width() / tile.bounds.width() for tile in visible), default=1.)
    return rect, visible, density


def crop_selection(tiles: tuple[ScreenTile, ...], selection: QRect) -> QImage:
    """Clip to the virtual desktop, preserving native detail across DPI boundaries."""
    rect, visible, density = _crop_layout(tiles, selection)
    if not visible:
        return QImage()
    width, height = ceil(rect.width() * density), ceil(rect.height() * density)
    if width * height > MAX_IMAGE_PIXELS:
        raise AttachmentPolicyError("image_too_large", name="截图")
    result = QImage(width, height, QImage.Format_RGB32)
    result.fill(Qt.black)  # Empty space between non-rectangular monitor layouts.
    with QPainter(result) as painter:
        painter.scale(density, density)
        painter.translate(-rect.x(), -rect.y())
        for tile in visible:
            painter.drawImage(QRectF(tile.bounds), tile.image, QRectF(tile.image.rect()))
    return result


class ScreenSnipperOverlay(QObject):
    """One opaque native window per monitor, sharing a single desktop selection."""

    captured = Signal(object)
    failed = Signal(object)
    finished = Signal()

    def __init__(self, number: int, material: str, parent=None):
        super().__init__(parent)
        self.number = number
        self.palette = get_palette(material)
        self.tiles: tuple[ScreenTile, ...] = ()
        self.surfaces: list[_ScreenSurface] = []
        self.anchor: QPoint | None = None
        self.pointer: QPoint | None = None
        self.closed = False

    def start(self):
        if self.closed or self.surfaces:
            return
        screens = QGuiApplication.screens()
        tiles = []
        for screen in screens:
            image = screen.grabWindow(0).toImage()
            if image.isNull():
                self.failed.emit(AttachmentPolicyError("read_failed", name="截图"))
                self.cancel()
                return
            image.setDevicePixelRatio(1.)
            bounds = QRect(screen.geometry())
            if QGuiApplication.platformName() == "windows":
                bounds.setSize(image.size())
            tiles.append(ScreenTile(bounds, image))
        if not tiles:
            self.failed.emit(AttachmentPolicyError("read_failed", name="截图"))
            self.cancel()
            return
        self.tiles = tuple(tiles)
        # Freeze every screen before showing the first window.
        for screen, tile in zip(screens, tiles):
            surface = _ScreenSurface(self, screen, tile)
            self.surfaces.append(surface)
            surface.show()
            surface.raise_()
        self.surfaces[0].activateWindow()
        self.surfaces[0].setFocus()
        QGuiApplication.instance().screenRemoved.connect(self.cancel)

    def desktop_point(self, position: QPointF) -> QPoint:
        # Mouse moves still arrive at the window where the drag began. Convert
        # in the destination monitor's scale instead of the grabber's scale.
        for surface in self.surfaces:
            screen_rect = surface.geometry()
            if (screen_rect.x() <= position.x() < screen_rect.x() + screen_rect.width()
                    and screen_rect.y() <= position.y() < screen_rect.y() + screen_rect.height()):
                local = position - screen_rect.topLeft()
                bounds = surface.tile.bounds
                return bounds.topLeft() + QPoint(
                    round(local.x() * bounds.width() / screen_rect.width()),
                    round(local.y() * bounds.height() / screen_rect.height()),
                )
        return position.toPoint()

    def selection(self) -> QRect:
        if self.anchor is None or self.pointer is None or self.anchor == self.pointer:
            return QRect()
        return QRectF(QPointF(self.anchor), QPointF(self.pointer)).normalized().toAlignedRect()

    def drag(self, position: QPointF):
        self.pointer = self.desktop_point(position)
        for surface in self.surfaces:
            surface.update()

    def release(self, position: QPointF):
        if self.anchor is None or self.closed:
            return
        self.drag(position)
        try:
            rect = self.selection()
            if not rect.isEmpty():
                image = crop_selection(self.tiles, rect)
                if not image.isNull():
                    self.captured.emit(image_to_clipboard(image, self.number))
        except AttachmentPolicyError as error:
            self.failed.emit(error)
        finally:
            self.cancel()

    def cancel(self):
        if self.closed:
            return
        self.closed = True
        for surface in self.surfaces:
            surface.hide()
            surface.deleteLater()
        self.surfaces.clear()
        self.tiles = ()
        self.finished.emit()


class _ScreenSurface(QWidget):
    def __init__(self, overlay: ScreenSnipperOverlay, screen: QScreen, tile: ScreenTile):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.NoDropShadowWindowHint)
        self.overlay = overlay
        self.tile = tile
        self.setScreen(screen)
        self.setGeometry(screen.geometry())
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setCursor(Qt.CrossCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName("框选截屏")

    def paintEvent(self, event):
        overlay = self.overlay
        palette = overlay.palette
        with QPainter(self) as painter:
            painter.fillRect(self.rect(), Qt.black)
            painter.drawImage(QRectF(self.rect()), self.tile.image, QRectF(self.tile.image.rect()))
            rect = overlay.selection()
            painter.save()
            bounds = self.tile.bounds
            painter.scale(self.width() / bounds.width(), self.height() / bounds.height())
            painter.translate(-bounds.x(), -bounds.y())
            veil = QColor(palette.ink)
            veil.setAlpha(108)
            painter.fillRect(bounds, veil)
            if rect.intersects(bounds):
                painter.save()
                painter.setClipRect(rect)
                painter.drawImage(QRectF(bounds), self.tile.image, QRectF(self.tile.image.rect()))
                painter.restore()
                painter.setPen(QPen(QColor(palette.paper_card), 1, Qt.SolidLine))
                painter.drawRect(rect.adjusted(0, 0, -1, -1))
            painter.restore()
            if not rect.isEmpty() and overlay.pointer is not None and bounds.contains(overlay.pointer):
                clipped, _, density = _crop_layout(overlay.tiles, rect)
                caption = f"{ceil(clipped.width() * density)} × {ceil(clipped.height() * density)}"
                metrics = painter.fontMetrics()
                width, height = metrics.horizontalAdvance(caption) + 16, metrics.height() + 6
                tip = overlay.pointer - bounds.topLeft()
                x = min(max(0, round(tip.x() * self.width() / bounds.width()) + 12), max(0, self.width() - width))
                y = min(max(0, round(tip.y() * self.height() / bounds.height()) + 14), max(0, self.height() - height))
                badge = QRect(x, y, width, height)
                painter.fillRect(badge, QColor(palette.paper_card))
                painter.setPen(QColor(palette.ink))
                painter.drawText(badge, Qt.AlignCenter, caption)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.overlay.cancel()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event):
        self.overlay.cancel()
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.RightButton:
            self.overlay.cancel()
        elif event.button() == Qt.LeftButton:
            position = event.globalPosition()
            self.overlay.anchor = self.overlay.desktop_point(position)
            self.overlay.drag(position)

    def mouseMoveEvent(self, event):
        if self.overlay.anchor is not None:
            self.overlay.drag(event.globalPosition())

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.overlay.release(event.globalPosition())
