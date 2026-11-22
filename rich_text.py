"""Markdown and LaTeX rendering for Glossa's speech bubble and history cards.

Models answer in Markdown and write formulas as TeX (``$...$``, ``$$...$$``,
``\\(...\\)``, ``\\[...\\]``).  This module turns such an answer into a
``QTextDocument``:

* fenced and inline code are protected first, so ``$`` inside code stays text;
* every formula becomes a placeholder, the rest goes through Qt's own
  GitHub-flavoured Markdown importer (raw HTML disabled);
* placeholders are replaced by formula images rendered with ziamath (pure
  Python, ships its own math font) and rasterised through QtSvg at 2x;
* inline formulas are padded so their baseline sits on the text baseline.

Rendering is best effort: if ziamath is missing or a formula is not supported,
the formula's TeX source is shown in a code style instead, so no text is lost.
Images are named by ``data:`` URIs, so the same document can be exported with
``toHtml()`` into a ``QLabel``.
"""

from __future__ import annotations

import base64
import re
from collections import OrderedDict
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Iterable
from uuid import uuid4

from markdown_it import MarkdownIt
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRectF, Qt, QUrl
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QImage,
    QPainter,
    QPen,
    QTextBlock,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextFormat,
    QTextFrameFormat,
    QTextImageFormat,
    QTextTable,
)

from app_logging import get_logger

LOGGER = get_logger(__name__)

# Characters whose presence means the text may need Markdown or TeX handling.
# Ordinary chat sentences skip the whole pipeline and stay plain text.
_RICH_HINT = re.compile(
    r"[*_`#|>$~\\]|\[[^\]]*\]\(|^(?: {4}|\t)\s*\S|^\s*(?:[-+]\s|\d{1,3}[.)]\s|-{3,}\s*$|={3,}\s*$)",
    re.MULTILINE,
)
_MARKDOWN_BLOCKS = MarkdownIt("commonmark", {"html": False}).disable("inline")
_INLINE_CODE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", re.DOTALL)
_DISPLAY_DOLLAR = re.compile(r"(?<!\\)\$\$(.+?)(?<!\\)\$\$", re.DOTALL)
_DISPLAY_BRACKET = re.compile(r"\\\[(.+?)\\\]", re.DOTALL)
_INLINE_PAREN = re.compile(r"\\\((.+?)\\\)", re.DOTALL)
# Pandoc's rule: no space just inside the dollars, and the closing dollar is not
# followed by a digit, so "$5 and $10" stays money.
_INLINE_DOLLAR = re.compile(r"(?<![\\$])\$(?=[^\s$])((?:\\.|[^$\\\n])+?)(?<=[^\s\\])\$(?![\d$])")
_TOKEN = re.compile(r"GLS(MATH|CODE|BLOCK)(\d+)END")
_CJK = re.compile(r"[⺀-鿿가-힯豈-﫿＀-￯　-〿]")
_TEXT_COMMANDS = ("text", "textrm", "textbf", "mathrm", "mbox", "textnormal", "mathbf")

MATH_SCALE = 1.1          # formula size relative to the surrounding text size
RASTER_SCALE_MIN = 2.0    # render at least 2x so formulas stay crisp on HiDPI
CODE_FAMILIES = ["Consolas", "Cascadia Mono", "Microsoft YaHei", "monospace"]
PROSE_FAMILIES = [
    "Palatino Linotype",
    "Book Antiqua",
    "Georgia",
    "Constantia",
    "Noto Serif SC",
    "Noto Serif CJK SC",
    "Songti SC",
    "STSong",
    "KaiTi",
    "FangSong",
    "SimSun",
    "Microsoft YaHei",
    "serif",
]


@dataclass(frozen=True)
class RichTextStyle:
    """How one surface wants rich text to look."""

    pixel_size: int
    color: str
    accent: str = "#b14b23"
    code_background: str = "#33b14b23"
    rule_color: str = "#66b14b23"
    center: bool = False          # keep simple answers centred (the bubble)
    max_image_width: float = 380.0
    font_family: str = "Palatino Linotype"
    font_families: tuple[str, ...] = tuple(PROSE_FAMILIES)


@dataclass
class _MathSpan:
    tex: str
    display: bool
    source: str


@dataclass
class _Prepared:
    markdown: str
    math: list[_MathSpan] = field(default_factory=list)
    code: list[str] = field(default_factory=list)


class CodeCopyLinks:
    """Only links generated for this answer view can write its code to the clipboard."""

    def __init__(self):
        self.marker = "GlossaCopy" + uuid4().hex + "X"
        self.prefix = "glossa-copy:/" + self.marker + "/"
        self.blocks: list[str] = []

    def activate(self, link: str | QUrl) -> bool:
        href = link.toString() if isinstance(link, QUrl) else link
        if not href.startswith(self.prefix):
            return False
        index = href[len(self.prefix):]
        if not index.isascii() or not index.isdigit() or len(index) > 9 or int(index) >= len(self.blocks):
            return False
        text = self.blocks[int(index)]
        if not text:
            return False
        QGuiApplication.clipboard().setText(text)
        return True


def looks_rich(text: str) -> bool:
    return bool(text) and bool(_RICH_HINT.search(text))


# --------------------------------------------------------------------------
# Source preparation: protect code, lift formulas out, keep line breaks.


def _protect_code(text: str, stash: list[str], code: list[str], marker: str = "") -> str:
    lines = text.split("\n")
    out: list[str] = []
    next_line = 0
    may_have_code = any(hint in text for hint in ("```", "~~~", "    ", "\t"))
    tokens = _MARKDOWN_BLOCKS.parse(text) if may_have_code else ()
    for token in tokens:
        if token.type not in ("fence", "code_block"):
            continue
        start, end = token.map
        out.extend(lines[next_line:start])
        block = lines[start:end]
        contents = token.content
        if token.type == "fence":
            # Exclude the separator before the closing fence. In a stream, the
            # last received newline is still part of the unfinished code.
            line_count = contents.count("\n") + int(bool(contents) and not contents.endswith("\n"))
            if end - start == line_count + 2:
                contents = contents.removesuffix("\n")
            if marker:
                prefix = block[0][:block[0].index(token.markup)]
                continuation = re.sub(r"[^>\s]", " ", prefix)
                block.insert(1, continuation + marker + str(len(code)))
        else:
            contents = contents.removesuffix("\n")
            if marker:
                # Keep a list bullet on the header and indent its continuation.
                first = contents.partition("\n")[0]
                if first and block[0].endswith(first):
                    prefix = block[0].removesuffix(first)
                else:
                    prefix = re.match(r"[> \t]*", block[0])[0]
                continuation = re.sub(r"[^>\s]", " ", prefix)
                block[0] = continuation + block[0][len(prefix):]
                block.insert(0, prefix + marker + str(len(code)))
        code.append(contents)
        stash.append("\n".join(block))
        out.append(f"GLSBLOCK{len(stash) - 1}END")
        next_line = end
    out.extend(lines[next_line:])
    protected = "\n".join(out)

    def inline(match: re.Match[str]) -> str:
        stash.append(match.group(0))
        return f"GLSCODE{len(stash) - 1}END"

    return _INLINE_CODE.sub(inline, protected)


def _lift_math(text: str, spans: list[_MathSpan]) -> str:
    def lifter(display: bool):
        def replace(match: re.Match[str]) -> str:
            tex = match.group(1).strip()
            if not tex:
                return match.group(0)
            spans.append(_MathSpan(tex=tex, display=display, source=match.group(0)))
            return f"GLSMATH{len(spans) - 1}END"

        return replace

    text = _DISPLAY_DOLLAR.sub(lifter(True), text)
    text = _DISPLAY_BRACKET.sub(lifter(True), text)
    text = _INLINE_PAREN.sub(lifter(False), text)
    return _INLINE_DOLLAR.sub(lifter(False), text)


_TABLE_DELIMITER = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")


def _is_table_delimiter(line: str) -> bool:
    return "-" in line and "|" in line and bool(_TABLE_DELIMITER.match(line))


def _separate_tables(text: str) -> str:
    """Give every pipe table blank lines around it.

    Models often write a table straight under a sentence.  Qt's Markdown parser
    (md4c) does not let a table interrupt a paragraph, so the rows ended up as
    one run of text with literal pipes; a sentence straight after the table
    would likewise be swallowed as an extra row.
    """
    lines = text.split("\n")
    out: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if "|" in line and index + 1 < len(lines) and _is_table_delimiter(lines[index + 1]):
            if out and out[-1].strip():
                out.append("")
            while index < len(lines) and "|" in lines[index] and lines[index].strip():
                out.append(lines[index])
                index += 1
            if index < len(lines) and lines[index].strip():
                out.append("")
            continue
        out.append(line)
        index += 1
    return "\n".join(out)


def _hard_breaks(text: str) -> str:
    """Chat answers mean every newline; CommonMark would fold single ones."""
    lines = text.split("\n")
    for index in range(len(lines) - 1):
        line = lines[index]
        if not line.strip() or not lines[index + 1].strip():
            continue
        if line.startswith("GLSBLOCK") or lines[index + 1].lstrip().startswith("GLSBLOCK"):
            continue
        if "|" in line and "|" in lines[index + 1]:
            continue  # table rows
        lines[index] = line.rstrip() + "  "
    return "\n".join(lines)


def _restore_code(text: str, stash: list[str]) -> str:
    def restore(match: re.Match[str]) -> str:
        kind, number = match.group(1), int(match.group(2))
        if kind in ("CODE", "BLOCK") and number < len(stash):
            return stash[number]
        return match.group(0)

    return _TOKEN.sub(restore, text)


def prepare(text: str, *, code_marker: str = "") -> _Prepared:
    stash: list[str] = []
    spans: list[_MathSpan] = []
    code: list[str] = []
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    working = _protect_code(normalized, stash, code, code_marker)
    working = _lift_math(working, spans)
    working = _separate_tables(working)
    working = _hard_breaks(working)
    working = _restore_code(working, stash)
    return _Prepared(markdown=working, math=spans, code=code)


# --------------------------------------------------------------------------
# Formula rendering.

_ziamath = None
_ziamath_failed = False


def _load_ziamath():
    global _ziamath, _ziamath_failed
    if _ziamath is not None or _ziamath_failed:
        return _ziamath
    try:
        import ziamath  # noqa: PLC0415 - optional, imported on first formula

        ziamath.config.svg2 = False  # QtSvg understands SVG 1.1 <use xlink:href>
        _ziamath = ziamath
    except Exception as exc:  # pragma: no cover - depends on the environment
        _ziamath_failed = True
        LOGGER.warning("rich_text_math_unavailable error=%s", exc.__class__.__name__)
    return _ziamath


def math_rendering_available() -> bool:
    if _load_ziamath() is None:
        return False
    try:
        from PySide6.QtSvg import QSvgRenderer  # noqa: F401, PLC0415
    except ImportError:
        return False
    return True


@dataclass(frozen=True)
class _MathImage:
    image: QImage
    width: float      # logical (device-independent) size
    height: float
    ascent: float     # logical distance from the top of the image to the baseline


_IMAGE_CACHE: "OrderedDict[tuple, _MathImage | None]" = OrderedDict()
_IMAGE_CACHE_LIMIT = 256
_VIEWBOX = re.compile(r'viewBox="([-\d.]+) ([-\d.]+) ([-\d.]+) ([-\d.]+)"')


def _png_uri(image: QImage) -> str:
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    buffer.close()
    return "data:image/png;base64," + base64.b64encode(bytes(data)).decode("ascii")


def _render_formula(tex: str, *, display: bool, size: float, color: str, scale: float) -> _MathImage | None:
    key = (tex, display, round(size, 2), color, round(scale, 2))
    if key in _IMAGE_CACHE:
        _IMAGE_CACHE.move_to_end(key)
        return _IMAGE_CACHE[key]

    result: _MathImage | None = None
    ziamath = _load_ziamath()
    if ziamath is not None:
        try:
            from PySide6.QtSvg import QSvgRenderer  # noqa: PLC0415

            svg = ziamath.Latex(tex, size=size, color=color, inline=not display).svg()
            match = _VIEWBOX.search(svg)
            renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
            if match and renderer.isValid():
                _, min_y, width, height = (float(value) for value in match.groups())
                pixel_width = max(1, int(round(width * scale)))
                pixel_height = max(1, int(round(height * scale)))
                image = QImage(pixel_width, pixel_height, QImage.Format.Format_ARGB32_Premultiplied)
                image.fill(Qt.GlobalColor.transparent)
                painter = QPainter(image)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                renderer.render(painter, QRectF(0, 0, pixel_width, pixel_height))
                painter.end()
                result = _MathImage(
                    image=image,
                    width=width,
                    height=height,
                    ascent=-min_y,
                )
        except Exception as exc:
            LOGGER.info("rich_text_formula_failed error=%s", exc.__class__.__name__)
            result = None

    _IMAGE_CACHE[key] = result
    if len(_IMAGE_CACHE) > _IMAGE_CACHE_LIMIT:
        _IMAGE_CACHE.popitem(last=False)
    return result


def _split_cjk(tex: str) -> list[tuple[str, str]] | None:
    """Split top-level Chinese text out of a formula.

    The bundled math font has no CJK glyphs.  ``\\text{总和} = x`` therefore
    becomes [("text", "总和"), ("math", "= x")], rendered as real text plus a
    formula.  Chinese nested inside a structure (a fraction, an environment)
    cannot be split and returns None.
    """
    if not _CJK.search(tex):
        return [("math", tex)]
    pieces: list[tuple[str, str]] = []
    math_buffer: list[str] = []
    depth = 0
    env_depth = 0
    index = 0

    def flush_math():
        chunk = "".join(math_buffer).strip()
        if chunk:
            pieces.append(("math", chunk))
        math_buffer.clear()

    while index < len(tex):
        char = tex[index]
        if char == "\\":
            command = re.match(r"\\([A-Za-z]+)", tex[index:])
            if command:
                name = command.group(1)
                end = index + len(command.group(0))
                if name == "begin":
                    env_depth += 1
                elif name == "end":
                    env_depth = max(0, env_depth - 1)
                if (
                    name in _TEXT_COMMANDS
                    and depth == 0
                    and env_depth == 0
                    and end < len(tex)
                    and tex[end] == "{"
                ):
                    level = 0
                    close = end
                    while close < len(tex):
                        if tex[close] == "{":
                            level += 1
                        elif tex[close] == "}":
                            level -= 1
                            if level == 0:
                                break
                        close += 1
                    argument = tex[end + 1 : close]
                    if _CJK.search(argument):
                        flush_math()
                        pieces.append(("text", argument))
                        index = close + 1
                        continue
                math_buffer.append(tex[index:end])
                index = end
                continue
            math_buffer.append(tex[index : index + 2])
            index += 2
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth = max(0, depth - 1)
        if _CJK.match(char):
            if depth or env_depth:
                return None
            flush_math()
            run = re.match(f"(?:{_CJK.pattern}|\\s)+", tex[index:])
            pieces.append(("text", run.group(0).strip()))
            index += len(run.group(0))
            continue
        math_buffer.append(char)
        index += 1
    flush_math()
    return pieces


# --------------------------------------------------------------------------
# Document building.


def _set_pixel_size(fmt: QTextCharFormat, pixel_size: float) -> None:
    fmt.setProperty(QTextFormat.Property.FontPixelSize, int(round(pixel_size)))


def _restyle_fragments(document: QTextDocument, block: QTextBlock, pixel_size: float, *, bold: bool = False,
                       families: list[str] | None = None) -> None:
    """Give every text fragment of a block an absolute size.

    Qt's Markdown importer sizes headings with a relative FontSizeAdjustment,
    which overrides an explicit pixel size; it has to be removed per fragment
    (formula images in the block are left alone).
    """
    spans = []
    iterator = block.begin()
    while not iterator.atEnd():
        fragment = iterator.fragment()
        iterator += 1
        if fragment.isValid() and not fragment.charFormat().isImageFormat():
            spans.append((fragment.position(), fragment.length(), fragment.charFormat()))
    for position, length, fmt in spans:
        fmt.clearProperty(QTextFormat.Property.FontSizeAdjustment)
        _set_pixel_size(fmt, pixel_size)
        if bold:
            fmt.setFontWeight(QFont.Weight.Bold)
        if families:
            fmt.setFontFamilies(families)
        cursor = QTextCursor(document)
        cursor.setPosition(position)
        cursor.setPosition(position + length, QTextCursor.MoveMode.KeepAnchor)
        cursor.setCharFormat(fmt)


def _iter_blocks(document: QTextDocument) -> Iterable[QTextBlock]:
    block = document.begin()
    while block.isValid():
        yield block
        block = block.next()


def _iter_tables(frame) -> Iterable[QTextTable]:
    for child in frame.childFrames():
        if isinstance(child, QTextTable):
            yield child
        yield from _iter_tables(child)


def _is_code_block(block: QTextBlock) -> bool:
    fmt = block.blockFormat()
    return fmt.hasProperty(QTextFormat.Property.BlockCodeLanguage) or fmt.hasProperty(
        QTextFormat.Property.BlockCodeFence
    ) or fmt.nonBreakableLines()


@lru_cache(maxsize=12)
def copy_icon(color: str) -> QImage:
    """Two sheets, with padding for a 24-pixel click target at any display scale."""
    image = QImage(72, 72, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    painter.scale(3, 3)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(QPen(QColor(color), 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    painter.drawLine(6, 14, 6, 5)
    painter.drawLine(6, 5, 14, 5)
    painter.drawRoundedRect(QRectF(9, 8, 10, 12), 1.5, 1.5)
    painter.end()
    return image


@lru_cache(maxsize=12)
def _copy_icon_uri(color: str) -> str:
    return _png_uri(copy_icon(color))


def _add_copy_icons(document: QTextDocument, links: CodeCopyLinks, source_blocks: list[str], style: RichTextStyle) -> None:
    # Markers identify adjacent blocks, including two with the same language.
    # Keep source text separately because the Qt importer expands literal tabs.
    headers = []
    links.blocks = source_blocks
    for block in _iter_blocks(document):
        marker = block.text().strip()
        if not marker.startswith(links.marker):
            continue
        index = marker[len(links.marker):]
        if index.isascii() and index.isdigit() and len(index) < 10 and int(index) < len(source_blocks):
            headers.append((block, int(index)))
    if not headers:
        return
    uri = _copy_icon_uri(style.accent)
    document.addResource(QTextDocument.ImageResource, QUrl(uri), copy_icon(style.accent))
    for block, index in reversed(headers):
        cursor = QTextCursor(block)
        cursor.setPosition(block.position() + block.length() - 1, QTextCursor.KeepAnchor)
        cursor.removeSelectedText()
        fmt = cursor.blockFormat()
        fmt.setAlignment(Qt.AlignRight | Qt.AlignAbsolute)
        fmt.setRightMargin(fmt.rightMargin() + 3)
        fmt.setBottomMargin(0)
        fmt.setTopMargin(3)
        cursor.setBlockFormat(fmt)
        icon = QTextImageFormat()
        icon.setName(uri)
        icon.setWidth(24)
        icon.setHeight(24)
        icon.setProperty(QTextFormat.ImageAltText, "复制整段代码")
        if source_blocks[index]:
            icon.setToolTip("复制整段代码")
            icon.setAnchor(True)
            icon.setAnchorHref(links.prefix + str(index))
        cursor.insertImage(icon)


def _insert_formula(
    cursor: QTextCursor,
    span: _MathSpan,
    style: RichTextStyle,
    base_format: QTextCharFormat,
    metrics: QFontMetrics,
    scale: float,
) -> None:
    pieces = _split_cjk(span.tex)
    rendered: list[tuple[str, object]] = []
    if pieces is not None:
        for kind, value in pieces:
            if kind == "text":
                rendered.append(("text", value))
                continue
            image = _render_formula(
                value,
                display=span.display,
                size=style.pixel_size * MATH_SCALE,
                color=style.color,
                scale=scale,
            )
            if image is None:
                rendered = []
                break
            rendered.append(("image", image))
    if not rendered:
        code = QTextCharFormat(base_format)
        code.setFontFamilies(CODE_FAMILIES)
        code.setBackground(QBrush(QColor(style.code_background)))
        cursor.insertText(span.source, code)
        return

    half_x = metrics.xHeight() / 2.0
    max_width = style.max_image_width
    table = cursor.currentTable()
    if table is not None and table.columns() > 1:
        # A formula cannot wrap; inside a table it must leave room for the other
        # columns or the whole table runs past the frame.
        max_width = min(max_width, max_width / table.columns() * 1.25)
    for position, (kind, value) in enumerate(rendered):
        if kind == "text":
            # Thin spaces keep Chinese from touching the formula images around it.
            before = "\u2009" if position > 0 else ""
            after = "\u2009" if position + 1 < len(rendered) else ""
            cursor.insertText(f"{before}{value}{after}", base_format)
            continue
        image: _MathImage = value  # type: ignore[assignment]
        canvas, uri, width, total_height = _placed_image(image, half_x, max_width, scale)
        cursor.document().addResource(QTextDocument.ResourceType.ImageResource, QUrl(uri), canvas)
        image_format = QTextImageFormat()
        image_format.setName(uri)
        image_format.setWidth(width)
        image_format.setHeight(total_height)
        image_format.setVerticalAlignment(QTextCharFormat.VerticalAlignment.AlignMiddle)
        cursor.insertImage(image_format)


_PLACED_CACHE: "OrderedDict[tuple, tuple[QImage, str, float, float]]" = OrderedDict()


def clear_render_caches() -> None:
    """Remove private formula text and rendered images on session exit."""
    _IMAGE_CACHE.clear()
    _PLACED_CACHE.clear()


def _placed_image(image: _MathImage, half_x: float, max_width: float, scale: float) -> tuple[QImage, str, float, float]:
    """Pad a formula for baseline alignment and encode it; cached because a
    streaming answer re-renders the same formulas on every new token."""
    key = (image.image.cacheKey(), round(half_x, 2), round(max_width, 1), round(scale, 2))
    cached = _PLACED_CACHE.get(key)
    if cached is not None and cached[0] is not None:
        _PLACED_CACHE.move_to_end(key)
        return cached
    ratio = min(1.0, max_width / image.width) if image.width > 0 else 1.0
    width = image.width * ratio
    ascent = image.ascent * ratio
    descent = (image.height - image.ascent) * ratio
    # Qt centres an AlignMiddle object half an x-height above the baseline.
    # Pad the image so the formula's own baseline lands on the text baseline.
    pad_top = max(0.0, descent + half_x - ascent)
    pad_bottom = max(0.0, ascent - half_x - descent)
    total_height = image.height * ratio + pad_top + pad_bottom
    canvas = QImage(
        max(1, int(round(width * scale))),
        max(1, int(round(total_height * scale))),
        QImage.Format.Format_ARGB32_Premultiplied,
    )
    canvas.fill(Qt.GlobalColor.transparent)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    painter.drawImage(
        QRectF(0, pad_top * scale, width * scale, image.height * ratio * scale),
        image.image,
    )
    painter.end()
    result = (canvas, _png_uri(canvas), width, total_height)
    _PLACED_CACHE[key] = result
    if len(_PLACED_CACHE) > _IMAGE_CACHE_LIMIT:
        _PLACED_CACHE.popitem(last=False)
    return result


def _replace_math(document: QTextDocument, prepared: _Prepared, style: RichTextStyle, scale: float) -> set[int]:
    """Swap placeholders for formulas; return block numbers holding only display math."""
    display_blocks: set[int] = set()
    prose_families = list(style.font_families) if style.font_families else [style.font_family]
    base_font = QFont(style.font_family)
    base_font.setFamilies(prose_families)
    base_font.setPixelSize(style.pixel_size)
    metrics = QFontMetrics(base_font)
    for number, span in enumerate(prepared.math):
        token = f"GLSMATH{number}END"
        cursor = document.find(token)
        if cursor.isNull():
            continue
        block = cursor.block()
        alone = block.text().strip() == token
        base_format = cursor.charFormat()
        base_format.setFontFamilies(prose_families)
        cursor.removeSelectedText()
        if span.display and not alone:
            # Give an in-paragraph display formula its own visual line.
            if cursor.positionInBlock() > 0:
                cursor.insertText(" ", base_format)
        _insert_formula(cursor, span, style, base_format, metrics, scale)
        if span.display and not alone and cursor.positionInBlock() < len(cursor.block().text()):
            cursor.insertText(" ", base_format)
        if span.display and alone:
            display_blocks.add(cursor.block().blockNumber())
    return display_blocks


def _style_document(document: QTextDocument, style: RichTextStyle, display_blocks: set[int]) -> None:
    accent = QColor(style.accent)
    prose_families = list(style.font_families) if style.font_families else [style.font_family]
    # Lists, code and quotes read badly when centred; tables are centred as a
    # whole and do not force the surrounding paragraphs to the left.
    code_blocks = {block.blockNumber() for block in _iter_blocks(document) if _is_code_block(block)}
    table_blocks: set[int] = set()
    for table in _iter_tables(document.rootFrame()):
        cursor = table.firstCursorPosition()
        last = table.lastCursorPosition().block().blockNumber()
        number = cursor.block().blockNumber()
        table_blocks.update(range(number, last + 1))
    structured = bool(code_blocks)
    for block in _iter_blocks(document):
        fmt = block.blockFormat()
        if block.textList() is not None:
            structured = True
        if fmt.hasProperty(QTextFormat.Property.BlockQuoteLevel) and fmt.intProperty(
            QTextFormat.Property.BlockQuoteLevel
        ):
            structured = True

    cursor = QTextCursor(document)
    for block in _iter_blocks(document):
        block_format = block.blockFormat()
        cursor.setPosition(block.position())
        cursor.setPosition(block.position() + max(0, block.length() - 1), QTextCursor.MoveMode.KeepAnchor)

        heading = block_format.headingLevel()
        quote_level = block_format.intProperty(QTextFormat.Property.BlockQuoteLevel)
        if heading:
            _restyle_fragments(
                document,
                block,
                style.pixel_size + {1: 4, 2: 2}.get(heading, 1),
                bold=True,
                families=prose_families,
            )
            block_format.setTopMargin(4)
            block_format.setBottomMargin(2)
        elif block.blockNumber() in code_blocks:
            _restyle_fragments(document, block, max(10, style.pixel_size - 2), families=CODE_FAMILIES)
            block_format.setBackground(QBrush(QColor(style.code_background)))
            # Wrap long code lines instead of letting them run past the frame.
            block_format.setNonBreakableLines(False)
        if quote_level:
            block_format.setLeftMargin(12 * quote_level)
            muted = QColor(style.color)
            muted.setAlphaF(0.72)
            char = QTextCharFormat()
            char.setForeground(QBrush(muted))
            cursor.mergeCharFormat(char)
        in_table = block.blockNumber() in table_blocks
        if block.blockNumber() in display_blocks:
            block_format.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            block_format.setTopMargin(3)
            block_format.setBottomMargin(3)
        elif not in_table and (structured or not style.center):
            block_format.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignAbsolute)
        if structured and style.center and not in_table:
            # The bubble frame has ornaments in its corners; left-aligned text
            # keeps a little distance from them.
            block_format.setLeftMargin(block_format.leftMargin() + 10)
            block_format.setRightMargin(block_format.rightMargin() + 6)
        cursor.setBlockFormat(block_format)

        # Inline code, links, and vintage prose spans.
        iterator = block.begin()
        while not iterator.atEnd():
            fragment = iterator.fragment()
            iterator += 1
            if not fragment.isValid():
                continue
            fragment_format = fragment.charFormat()
            if fragment_format.isImageFormat():
                continue
            change = QTextCharFormat()
            if fragment_format.isAnchor():
                change.setForeground(QBrush(accent))
                change.setFontUnderline(True)
                change.setFontFamilies(CODE_FAMILIES if fragment_format.fontFixedPitch() else prose_families)
                if not heading:
                    _set_pixel_size(change, style.pixel_size)
            elif fragment_format.fontFixedPitch() and block.blockNumber() not in code_blocks:
                change.setFontFamilies(CODE_FAMILIES)
                change.setBackground(QBrush(QColor(style.code_background)))
            elif block.blockNumber() not in code_blocks:
                change.setFontFamilies(prose_families)
                if not heading:
                    _set_pixel_size(change, style.pixel_size)
            else:
                continue
            span_cursor = QTextCursor(document)
            span_cursor.setPosition(fragment.position())
            span_cursor.setPosition(fragment.position() + fragment.length(), QTextCursor.MoveMode.KeepAnchor)
            span_cursor.mergeCharFormat(change)

    for table in _iter_tables(document.rootFrame()):
        table_format = table.format()
        table_format.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        table_format.setBorder(1)
        table_format.setBorderBrush(QBrush(QColor(style.rule_color)))
        table_format.setBorderStyle(QTextFrameFormat.BorderStyle.BorderStyle_Solid)
        table_format.setCellSpacing(0)
        table_format.setCellPadding(4)
        if hasattr(table_format, "setBorderCollapse"):
            table_format.setBorderCollapse(True)
        table.setFormat(table_format)



def render_into(document: QTextDocument, text: str, style: RichTextStyle, *, scale: float = RASTER_SCALE_MIN,
                copy_links: CodeCopyLinks | None = None) -> bool:
    """Render ``text`` into ``document``.  Returns False when it stayed plain."""
    text = text or ""
    prose_families = list(style.font_families) if style.font_families else [style.font_family]
    default_font = document.defaultFont()
    default_font.setFamilies(prose_families)
    default_font.setPixelSize(style.pixel_size)
    document.setDefaultFont(default_font)
    if not looks_rich(text):
        if copy_links is not None:
            copy_links.blocks.clear()
        document.setPlainText(text)
        return False
    prepared = prepare(text, code_marker=copy_links.marker if copy_links else "")
    features = (
        QTextDocument.MarkdownFeature.MarkdownDialectGitHub
        | QTextDocument.MarkdownFeature.MarkdownNoHTML
    )
    document.setIndentWidth(max(14, style.pixel_size + 4))
    document.setMarkdown(prepared.markdown, features)
    display_blocks = _replace_math(document, prepared, style, max(RASTER_SCALE_MIN, scale))
    _style_document(document, style, display_blocks)
    if copy_links is not None:
        _add_copy_icons(document, copy_links, prepared.code, style)
    return True


def render_html(text: str, style: RichTextStyle, *, scale: float = RASTER_SCALE_MIN,
                copy_links: CodeCopyLinks | None = None) -> str:
    """Rich HTML for a QLabel.  Formula images travel inside data: URIs."""
    document = QTextDocument()
    prose_families = list(style.font_families) if style.font_families else [style.font_family]
    font = QFont(style.font_family)
    font.setFamilies(prose_families)
    font.setPixelSize(style.pixel_size)
    document.setDefaultFont(font)
    render_into(document, text, style, scale=scale, copy_links=copy_links)
    return document.toHtml()
