"""On-demand local speech for the desktop reply bubble."""
import os
from pathlib import Path

from PySide6.QtCore import QPointF, QProcess, QProcessEnvironment, QRectF, Qt, QTemporaryDir
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QPushButton, QToolTip

from glossa_theme import get_palette


ROOT = Path(__file__).resolve().parent


class ReplyVoiceButton(QPushButton):
    def __init__(self, parent):
        super().__init__(parent)
        self.material = "daylight"
        self.process = QProcess(self)
        self.process.setStandardOutputFile(QProcess.nullDevice())
        self.process.setStandardErrorFile(QProcess.nullDevice())
        self.process.finished.connect(self._finished)
        self.process.errorOccurred.connect(self._process_error)
        self.scratch = None
        self.cancelled = False
        self.setFixedSize(22, 20)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAutoDefault(False)
        self._set_label("胡桃 · 朗读中文回复")
        self.hide()

    def _set_label(self, label):
        self.setAccessibleName(label)
        self.setToolTip(label)
        self.update()

    def _show_error(self, message):
        self._set_label(message)
        QToolTip.showText(self.mapToGlobal(self.rect().center()), message, self)

    def toggle(self, text):
        if self.scratch is not None:
            self.stop()
            return
        if not text.strip():
            return
        bundle = ROOT / "data/runtime/hoyotts"
        trained = bundle.parent / "m5-voice"
        files = ("config.json", "G_78000.pth", "bert/pytorch_model.bin")
        if (trained / "enabled").is_file():
            bundle = trained
            files = ("model/model.safetensors", "codec/model.safetensors", "m5_glossa_engine.py")
        applio = Path(os.environ.get("APPLIO_HOME", r"C:\Applio\ApplioV3.6.4"))
        python = Path(os.environ.get("GLOSSA_VOICE_PYTHON", applio / "env/python.exe"))
        if not python.is_file() or not all((bundle / name).is_file() for name in files):
            self._show_error("找不到本机的胡桃语音模型或语音运行环境")
            return
        if not any("\u4e00" <= c <= "\u9fa5" or c.isdecimal() for c in text):
            self._show_error("胡桃中配需要中文或数字才能朗读")
            return
        self.scratch = QTemporaryDir()
        if not self.scratch.isValid():
            self.scratch = None
            self._show_error("无法创建朗读临时目录")
            return
        scratch = self.scratch.path()
        env = QProcessEnvironment.systemEnvironment()
        for key in ("TMP", "TEMP", "TMPDIR"):
            env.insert(key, scratch)
        env.insert("PYTHONUTF8", "1")
        # Leave the GPU available to Glossa's resident language model.
        env.insert("CUDA_VISIBLE_DEVICES", "-1")
        self.process.setProcessEnvironment(env)
        self.cancelled = False
        self._set_label("停止朗读")
        self.process.start(str(python), ["-u", str(ROOT / "tools/read_reply.py"), str(bundle), scratch])
        self.process.write(text.encode("utf-8"))
        self.process.closeWriteChannel()

    def stop(self, *, wait=False):
        if self.process.state() != QProcess.NotRunning:
            self.cancelled = True
            self.process.kill()
            if wait:
                self.process.waitForFinished(3000)

    def _process_error(self, error):
        if error == QProcess.FailedToStart:
            self._finished(1, QProcess.CrashExit)

    def _finished(self, code, status):
        if self.scratch is None:
            return
        self.scratch.remove()
        self.scratch = None
        if not self.cancelled and (code or status == QProcess.CrashExit):
            self._show_error("朗读失败，请检查本机语音模型和音频输出，然后重试")
        else:
            self._set_label("胡桃 · 朗读中文回复")

    def hideEvent(self, event):
        self.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        palette = get_palette(self.material)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        # A non-zero alpha keeps the full click target on a Windows layered window.
        painter.fillRect(self.rect(), QColor(0, 0, 0, 1))
        ink = QColor(palette.ink if self.underMouse() or self.hasFocus() else palette.ink_muted)
        if self.hasFocus() or self.underMouse():
            tint = QColor(ink)
            tint.setAlpha(30)
            painter.setPen(Qt.NoPen)
            painter.setBrush(tint)
            painter.drawRoundedRect(QRectF(1, 1, 20, 18), 5, 5)
        painter.setPen(QPen(ink, 1.35, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        if self.scratch is not None:
            painter.setBrush(ink)
            painter.drawRoundedRect(QRectF(7.5, 6.5, 7, 7), 1, 1)
        else:
            painter.setBrush(Qt.NoBrush)
            painter.drawPolygon(QPolygonF([QPointF(4, 8), QPointF(7, 8), QPointF(11, 5),
                                           QPointF(11, 15), QPointF(7, 12), QPointF(4, 12)]))
            painter.drawArc(QRectF(9, 6, 6, 8), -60 * 16, 120 * 16)
            painter.drawArc(QRectF(7, 3.5, 11, 13), -52 * 16, 104 * 16)
        painter.end()

