"""The three discrete scales beneath Glossa's maple ring."""

from __future__ import annotations

import math

from PySide6.QtCore import QEasingCurve, QEvent, QPointF, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QSlider, QToolTip

from chat_modes import EFFORT_LABELS, MODE_EFFORTS, MODE_LABELS
from glossa_motion import animations_enabled


def pen(color, width=1.0):
    return QPen(QColor(color), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)


def polygon(*points):
    return QPolygonF([QPointF(x, y) for x, y in points])


class EffortSlider(QSlider):
    """Native keyboard and accessibility slider, with a painted discrete scale."""

    INSET = 18

    def __init__(self, parent):
        super().__init__(Qt.Horizontal, parent)
        self.mode = "normal"
        self.carbon = False
        self.progress = 1.0
        self.origin = 0.0
        self.target = 0
        self.setPageStep(1)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setAccessibleName("思考强度")
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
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

    def _x(self, value):
        return self.INSET + (self.width() - 2 * self.INSET) * value / max(1, self.maximum())

    def _index_at(self, x):
        fraction = (x - self.INSET) / max(1, self.width() - 2 * self.INSET)
        return max(0, min(self.maximum(), math.floor(fraction * self.maximum() + .5)))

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
            levels = MODE_EFFORTS[self.mode]
            label = EFFORT_LABELS[levels[index]]
            action = "当前挡位" if index == self.value() else "点击选择"
            QToolTip.showText(event.globalPos(), f"{MODE_LABELS[self.mode]} · {label}（{index+1}/{len(levels)}）\n{action}，下次发送生效", self)
            return True
        return super().event(event)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        # Windows layered windows pass fully transparent pixels to the desktop.
        p.fillRect(self.rect(), QColor(0, 0, 0, 1))
        p.translate(0, self.height() / 2)
        if self.mode == "casual":
            self._branch(p)
        elif self.mode == "serious":
            self._lenses(p)
        else:
            self._ruler(p)
        if self.hasFocus() and self.window().testAttribute(Qt.WA_KeyboardFocusChange):
            p.setBrush(Qt.NoBrush)
            p.setPen(pen("#5a565c" if self.carbon else "#754e36", 1.5))
            p.drawRoundedRect(QRectF(1, -self.height()/2+1, self.width()-2, self.height()-2), 8, 8)
        p.end()

    def _branch(self, p):
        w = self.width()
        bark, paper, vein = ("#626c72", "#f1f3f1", "#acb7ba") if self.carbon else ("#74543c", "#fff3d9", "#c3a779")
        # A tapered slip follows the twig and keeps the seeds legible on a wallpaper.
        slip = QPainterPath(QPointF(2, 4))
        slip.cubicTo(9, -13, 44, -16, w*.52, -14)
        slip.cubicTo(w*.75, -13, w-15, -19, w-2, -6)
        slip.cubicTo(w-8, 8, w*.76, 14, w*.49, 13)
        slip.cubicTo(39, 13, 14, 18, 2, 4)
        p.setPen(pen(vein))
        p.setBrush(QColor(paper))
        p.drawPath(slip)
        twig = QPainterPath(QPointF(8, 5))
        twig.cubicTo(48, 6, w*.68, 5, w-8, -3)
        p.setPen(pen(bark, 1.6))
        p.setBrush(Qt.NoBrush)
        p.drawPath(twig)
        for i in range(self.maximum()+1):
            u = i / self.maximum()
            x, y = self._x(i), 5 - 6*u*u
            selected = i == self.value()
            p.save()
            p.translate(x, y)
            if selected:
                p.rotate(-11 * (1-self.progress))
            wing = QPainterPath(QPointF(0, 0))
            wing.cubicTo(-2, -4, -1, -10, 12, -14)
            wing.cubicTo(12, -7, 8, -1, 1, 0)
            p.setPen(pen(bark if selected else vein))
            amber = "#a77a49" if self.carbon else "#d38b37"
            p.setBrush(QColor(amber if selected else paper))
            p.drawPath(wing)
            p.drawLine(QPointF(1, -1), QPointF(8.7, -9.7))
            p.setBrush(QColor(bark if selected else paper))
            p.drawEllipse(QPointF(0, 0), 2.6 if selected else 2.1, 2.5 if selected else 2)
            if selected:
                p.setPen(Qt.NoPen)
                p.drawPolygon(polygon((-3.2, 7), (0, 3.4), (3.2, 7)))
            p.restore()

    def _ruler(self, p):
        w = self.width()
        paper, ink, edge, clip, index = (
            ("#e6eaec", "#535f69", "#99a4ae", "#c0c9cd", "#5c4856") if self.carbon
            else ("#f7ead0", "#70553c", "#b69b72", "#ddba7a", "#9c4030"))
        p.setPen(pen(edge))
        p.setBrush(QColor(paper))
        p.drawPolygon(polygon((3,-11), (w-10,-11), (w-3,-5), (w-3,11), (9,11), (3,6)))
        p.drawLine(QPointF(7, 8.5), QPointF(w-7, 8.5))
        p.setPen(pen(ink, 1.1))
        for i in range(self.maximum()+1):
            x = self._x(i)
            p.drawLine(QPointF(x, -9), QPointF(x, 1.8))
            p.drawPoint(QPointF(x, 5))
            if i < self.maximum():
                mid = (x + self._x(i+1)) / 2
                p.drawLine(QPointF(mid, -9), QPointF(mid, -5))
        x = self._x(self.origin + (self.target-self.origin)*self.progress)
        p.translate(x, 0)
        p.setPen(pen(ink))
        p.setBrush(QColor(clip))
        p.drawPolygon(polygon((-5.5,-13.5), (5.5,-13.5), (5.5,-7), (2.5,-3.5),
                              (2.5,8), (0,12), (-2.5,8), (-2.5,-3.5), (-5.5,-7)))
        p.setPen(pen(paper))
        p.drawLine(QPointF(-3.8,-11), QPointF(3.8,-11))
        p.setPen(pen(index, 1.7))
        p.drawLine(QPointF(0,-6.5), QPointF(0,8.6))
        p.translate(-x, 0)

    def _lenses(self, p):
        w = self.width()
        metal, recessed, brass, trim, amber, light = (
            ("#30373f", "#1d2329", "#acb6bd", "#737e89", "#c2a476", "#fff1cf") if self.carbon
            else ("#40302a", "#2a211f", "#dbb77e", "#967550", "#edaf53", "#fff0bb"))
        p.setPen(pen(trim, 1.1))
        p.setBrush(QColor(metal))
        p.drawPolygon(polygon((2,-3), (10,-12), (w-10,-12), (w-2,-3), (w-2,3),
                              (w-10,12), (10,12), (2,3)))
        p.setPen(pen(trim, .9))
        for y in (-3, 3):
            p.drawLine(QPointF(self._x(0), y), QPointF(self._x(self.maximum()), y))
        for i in range(self.maximum()+1):
            x = self._x(i)
            selected = i == self.value()
            p.setBrush(QColor(recessed))
            p.setPen(pen(brass if selected else trim, 1.3))
            p.drawEllipse(QPointF(x, 0), 9, 9)
            p.save()
            p.translate(x, 0)
            if selected:
                p.rotate(26 * (1-self.progress))
                p.setPen(pen(brass, 1.6))
                p.drawArc(QRectF(-11.5,-11.5,23,23), 28*16, 60*16)
                p.drawArc(QRectF(-11.5,-11.5,23,23), 208*16, 60*16)
            p.setPen(pen(light if selected else trim, .8))
            p.setBrush(QColor(amber if selected else metal))
            p.drawPolygon(polygon((-5.8,0), (-2.9,-5), (2.9,-5), (5.8,0), (2.9,5), (-2.9,5)))
            if selected:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(light))
                p.drawPolygon(polygon((-5.4,0), (-2.8,-4.7), (2.8,-4.7), (-.9,0)))
            p.restore()
