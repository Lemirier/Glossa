"""Qt text leaves for ziamath formulas that need system CJK fonts."""

from __future__ import annotations

import re
from xml.etree import ElementTree as ET

from PySide6.QtGui import QFont, QFontDatabase, QFontMetricsF
from ziafont.fonttypes import BBox
from ziamath import Math
from ziamath.nodes import Mnode
from ziamath.tex import tex2mml


class _QtMathText(Mnode, tag="glossa-qt-text"):
    """Give the math layout engine the same text metrics used to paint the SVG."""

    def __init__(self, element, parent, **kwargs):
        super().__init__(element, parent, **kwargs)
        self.hidden = kwargs.get("phantom", False)
        self.text = element.text or ""
        self.qt_font = QFont(element.attrib["font-family"])
        self.qt_font.setPixelSize(max(1, round(self.glyphsize)))
        self.qt_font.setBold(self.style.mathvariant.bold)
        self.qt_font.setItalic(self.style.mathvariant.italic)
        metrics = QFontMetricsF(self.qt_font)
        if not all(metrics.inFontUcs4(ord(char)) for char in self.text if not char.isspace()):
            raise ValueError("No system glyph for math text")
        ink = metrics.tightBoundingRect(self.text)
        self.bbox = BBox(min(0, ink.left()), max(metrics.horizontalAdvance(self.text), ink.right()),
                         -ink.bottom(), -ink.top())

    def draw(self, x, y, svg):
        if not self.hidden:
            super().draw(x, y, svg)
            text = ET.SubElement(svg, "text", {
                "x": str(x), "y": str(y),
                "font-family": self.qt_font.family(),
                "font-size": str(self.qt_font.pixelSize()),
                "font-weight": "bold" if self.qt_font.bold() else "normal",
                "font-style": "italic" if self.qt_font.italic() else "normal",
                "fill": self.style.mathcolor,
                "xml:space": "preserve",
            })
            text.text = self.text
        return x + self.xadvance(), y


def render_svg(tex: str, *, inline: bool, size: float, color: str,
               cjk: re.Pattern[str], families: tuple[str, ...]) -> str:
    mathml = ET.fromstring(tex2mml(tex, inline=inline))
    mathml.set("mathcolor", color)
    available = QFontDatabase.families(QFontDatabase.WritingSystem.SimplifiedChinese)
    family = next((name for name in families if name in available), QFont().family())
    for token in mathml.iter():
        if not len(token) and token.text and cjk.search(token.text):
            token.tag = _QtMathText.mtag
            token.set("font-family", family)
    return Math(mathml, size=size).svg()
