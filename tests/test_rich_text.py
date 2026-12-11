from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QUrl
from PySide6.QtGui import QFont, QFontDatabase, QImage, QPainter, QTextDocument, QTextFormat
from PySide6.QtWidgets import QApplication, QLabel

import rich_text
from rich_text import RichTextStyle, looks_rich, prepare, render_html, render_into

STYLE = RichTextStyle(pixel_size=16, color="#3b2a22", center=True)


def image_names(document: QTextDocument) -> list[str]:
    names: list[str] = []
    block = document.begin()
    while block.isValid():
        iterator = block.begin()
        while not iterator.atEnd():
            fragment = iterator.fragment()
            iterator += 1
            fmt = fragment.charFormat()
            if fmt.isImageFormat():
                names.append(fmt.toImageFormat().name())
        block = block.next()
    return names


class MathExtractionTests(unittest.TestCase):
    def test_inline_and_display_formulas_are_lifted(self):
        prepared = prepare("由 $a_{n+1}-a_n=2n$ 得\n$$a_n = n^2-n+1$$\n以及 \\(x\\) 和 \\[y\\]")
        self.assertEqual(
            [(span.tex, span.display) for span in prepared.math],
            [("a_n = n^2-n+1", True), ("y", True), ("x", False), ("a_{n+1}-a_n=2n", False)],
        )
        self.assertNotIn("$", prepared.markdown)

    def test_money_and_code_are_not_formulas(self):
        prepared = prepare("价格 $5 到 $10，代码 `echo $HOME $PATH` 以及\n```bash\necho $a$b\n```")
        self.assertEqual(prepared.math, [])
        self.assertIn("`echo $HOME $PATH`", prepared.markdown)
        self.assertIn("echo $a$b", prepared.markdown)

    def test_single_newlines_become_hard_breaks_outside_code(self):
        prepared = prepare("第一行\n第二行\n\n```\na\nb\n```")
        self.assertIn("第一行  \n第二行", prepared.markdown)
        self.assertIn("```\na\nb\n```", prepared.markdown)

    def test_nested_and_indented_code_keep_literal_source(self):
        text = "> - ~~~~py\n>   \tprint('$x$')  \n>   ~~~~\n\n    \t$x$\n    end"
        prepared = prepare(text)
        self.assertEqual(prepared.code, ["\tprint('$x$')  ", "\t$x$\nend"])
        self.assertEqual(prepared.math, [])

    def test_unclosed_display_formula_stays_text_while_streaming(self):
        prepared = prepare("于是 $$a_n = \\sum_{k")
        self.assertEqual(prepared.math, [])

    def test_plain_sentences_skip_the_rich_pipeline(self):
        self.assertFalse(looks_rich("你好呀，今天想聊点什么？"))
        self.assertTrue(looks_rich("答案是 $x$"))
        self.assertTrue(looks_rich("1. 第一步"))
        self.assertTrue(looks_rich("**重点**"))

    def test_top_level_chinese_is_split_out_of_formulas(self):
        self.assertEqual(
            rich_text._split_cjk(r"\text{通项} = n^2"),
            [("text", "通项"), ("math", "= n^2")],
        )
        self.assertEqual(rich_text._split_cjk("x+1"), [("math", "x+1")])
        fraction = r"\frac{\text{总数}}{2}"
        self.assertEqual(rich_text._split_cjk(fraction), [("math", fraction)])


class RenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_material_ink_reaches_code_and_language_headers(self):
        from glossa_theme import get_palette, rich_text_style

        for material in ("daylight", "lamplit", "carbon", "sovereign"):
            with self.subTest(material=material):
                style = rich_text_style(material)
                palette = style.syntax
                links = rich_text.CodeCopyLinks()
                source = "def run():\n    return '😀' + 42   # 说明"
                document = QTextDocument()
                render_into(document, "~~~PYTHON\n" + source + "\n~~~", style, copy_links=links)
                self.assertEqual(links.blocks, [source])
                header = document.begin().begin().fragment()
                self.assertEqual(header.text().strip(), "python")
                self.assertEqual(header.charFormat().foreground().color().name(), get_palette(material).ink_muted)
                self.assertTrue(document.begin().blockFormat().alignment() & rich_text.Qt.AlignRight)
                for token, color in [
                    ("def", palette.keyword), ("run", palette.function), ("'😀'", palette.string),
                    ("42", palette.number), ("# 说明", palette.comment),
                ]:
                    self.assertEqual(document.find(token).charFormat().foreground().color().name(), color)
                self.assertEqual(len({palette.keyword, palette.function, palette.string,
                                      palette.number, palette.comment}), 5)
        self.assertEqual(rich_text_style("sovereign").syntax, rich_text.SyntaxPalette(
            "#a82032", "#284a7a", "#286860", "#6c3f7a", "#65748a"))
        self.assertNotEqual(rich_text_style("daylight").syntax, rich_text_style("carbon").syntax)

    def test_supported_fences_and_aliases_including_noninteractive_export(self):
        from glossa_theme import rich_text_style

        style = rich_text_style("sovereign")
        samples = [
            ("python py", "class Sample:", "Sample", "function"),
            ("js javascript typescript ts", "const x = \x60abc\x60", "\x60abc\x60", "string"),
            ("json", '{"item": true}', '"item"', "function"),
            ("bash sh shell", "echo '#abc' # real", "# real", "comment"),
            ("powershell ps1", "Write-Host 42", "Write-Host", "function"),
            ("c cpp", 'const char* s = "//";', '"//"', "string"),
            ("rust", "fn sample() {}", "fn", "keyword"),
            ("go", "func sample() {}", "sample", "function"),
            ("sql", "sElEcT id FROM users", "sElEcT", "keyword"),
            ("html xml", '<tag attr="a">文本</tag>', "attr", "function"),
            ("css", ".item { color: #2a3344; }", "#2a3344", "number"),
            ("yaml yml", "max-count: 15 # bound", "max-count", "function"),
        ]
        for aliases, source, token, kind in samples:
            for alias in aliases.split():
                with self.subTest(language=alias):
                    document = QTextDocument()
                    render_into(document, f"~~~{alias}\n{source}\n~~~", style)
                    self.assertEqual(document.begin().text(), alias)
                    self.assertEqual(document.begin().next().text(), source)
                    self.assertEqual(image_names(document), [])
                    self.assertEqual(document.find(token).charFormat().foreground().color().name(),
                                     getattr(style.syntax, kind))
        document = QTextDocument()
        render_into(document, "~~~unknown\ndef sample():\n~~~", style)
        self.assertEqual(document.find("def").charFormat().foreground().style(), rich_text.Qt.NoBrush)

    def test_lexer_reuses_complete_lines_and_resets_states_at_fences(self):
        from glossa_theme import rich_text_style

        rich_text.clear_render_caches()
        self.addCleanup(rich_text.clear_render_caches)
        style = rich_text_style("carbon")
        text = "~~~js\n/* open\ncontinues\n~~~\n~~~js\nconst v = 1\nconsole.log(v)"
        document = QTextDocument()
        render_into(document, text, style)
        self.assertEqual(document.find("continues").charFormat().foreground().color().name(), style.syntax.comment)
        self.assertEqual(document.find("const").charFormat().foreground().color().name(), style.syntax.keyword)
        cached = rich_text._cached_lex_line.cache_info().hits
        render_into(document, text + ";\n~~~", style)
        self.assertGreaterEqual(rich_text._cached_lex_line.cache_info().hits - cached, 3)
        rich_text.clear_render_caches()
        self.assertEqual(rich_text._cached_lex_line.cache_info().currsize, 0)

    def test_code_copy_checkmark_is_local_and_last_click_controls_restore(self):
        from glossa_frontend import CopyableAnswerEdit
        from glossa_theme import rich_text_style

        editor = CopyableAnswerEdit(None)
        text = "~~~py\nfirst()\n~~~\n~~~py\nsecond()\n~~~"
        style = rich_text_style("lamplit")
        editor.render_answer(text, style)
        original = image_names(editor.document())
        callbacks = []

        def single_shot(delay, owner, callback):
            self.assertIs(owner, editor)
            self.assertEqual(delay, 1200)
            callbacks.append(callback)

        with patch("glossa_frontend.QTimer.singleShot", side_effect=single_shot):
            href = QUrl(editor.copy_links.prefix + "1")
            editor.anchorClicked.emit(href)
            self.assertEqual(self.app.clipboard().text(), "second()")
            copied = image_names(editor.document())
            self.assertEqual(copied[0], original[0])
            self.assertNotEqual(copied[1], original[1])
            editor.anchorClicked.emit(href)
        editor.render_answer(text + "\n\nnext", style, streaming=True)
        callbacks[0]()
        self.assertEqual(image_names(editor.document()), copied)
        callbacks[1]()
        self.assertEqual(image_names(editor.document()), original)
        editor.close()

    def test_history_html_swaps_only_the_activated_icon(self):
        from glossa_frontend import _activate_code_copy
        from glossa_theme import rich_text_style

        links = rich_text.CodeCopyLinks()
        label = QLabel()
        label.setText(render_html("~~~js\na()\n~~~\n~~~py\nb()\n~~~", rich_text_style("carbon"),
                                  copy_links=links))
        with patch("glossa_frontend.QTimer.singleShot") as timer:
            _activate_code_copy(label, links, links.prefix + "1")
        self.assertEqual(self.app.clipboard().text(), "b()")
        self.assertEqual(label.text().count('alt="✓"'), 1)
        self.assertEqual(label.text().count('alt="复制整段代码"'), 1)
        timer.call_args.args[-1]()
        self.assertEqual(label.text().count('alt="复制整段代码"'), 2)

    def test_answer_links_open_web_citations_only(self):
        from glossa_frontend import _activate_answer_link
        links = rich_text.CodeCopyLinks()
        label = QLabel()
        with patch("glossa_frontend.QDesktopServices.openUrl") as launch:
            for url in ("file:///C:/private", "javascript:alert(1)", "https://example.org/source"):
                _activate_answer_link(label, links, QUrl(url))
            launch.assert_called_once_with(QUrl("https://example.org/source"))

    def test_formulas_become_images_when_the_renderer_is_available(self):
        if not rich_text.math_rendering_available():
            self.skipTest("ziamath is not installed")
        document = QTextDocument()
        self.assertTrue(render_into(document, "答案 $a_{20}=381$\n\n$$\\sum_{k=1}^{n} k$$", STYLE))
        names = image_names(document)
        self.assertEqual(len(names), 2)
        self.assertTrue(all(name.startswith("data:image/png;base64,") for name in names))
        self.assertNotIn("$", document.toPlainText())

    def test_katex_svg_renders_extensible_accent_with_qt(self):
        rich_text.clear_render_caches()
        self.addCleanup(rich_text.clear_render_caches)
        with patch.object(rich_text, "_load_ziamath", return_value=None):
            formula = rich_text._render_formula(r"\bar X", display=False, size=80,
                                                color="#111111", families=("serif",))
        self.assertIsNotNone(formula)
        image = QImage(round(formula.width), round(formula.height), QImage.Format_ARGB32)
        image.fill(0)
        painter = QPainter(image)
        formula.renderer.render(painter)
        painter.end()
        # The horizontal bar occupies its own row above the italic X.
        self.assertTrue(any(sum(image.pixelColor(x, y).alpha() > 64 for x in range(image.width()))
                            > image.width() / 2 for y in range(image.height() // 5)))

    def test_missing_renderer_falls_back_to_tex_source(self):
        document = QTextDocument()
        with patch.object(rich_text, "_render_formula", return_value=None):
            render_into(document, "答案 $a_{20}=381$", STYLE)
        self.assertEqual(image_names(document), [])
        self.assertIn("$a_{20}=381$", document.toPlainText())

    def test_subscript_raster_tracks_display_density_without_changing_layout(self):
        if not rich_text.math_rendering_available():
            self.skipTest("ziamath is not installed")
        logical_sizes = []
        document = QTextDocument()
        for scale in (1.0, 1.25, 1.5, 2.0):
            with self.subTest(scale=scale):
                render_into(document, r"$E_{0.3}(X)$", STYLE, scale=scale)
                fmt = document.begin().begin().fragment().charFormat().toImageFormat()
                image = document.resource(QTextDocument.ResourceType.ImageResource, QUrl(fmt.name()))
                self.assertEqual(image.width(), round(fmt.width() * scale))
                self.assertEqual(image.height(), round(fmt.height() * scale))
                logical_sizes.append((fmt.width(), fmt.height()))
        self.assertEqual(len(set(logical_sizes)), 1)

    def test_chinese_conditions_render_inside_cases(self):
        if not rich_text.math_rendering_available():
            self.skipTest("ziamath is not installed")
        if not QFontDatabase.families(QFontDatabase.WritingSystem.SimplifiedChinese):
            # Qt's offscreen Windows plugin starts with an empty font database.
            path = Path(os.environ.get("WINDIR", "")) / "Fonts" / "simsun.ttc"
            font_id = QFontDatabase.addApplicationFont(str(path))
            if font_id < 0:
                self.skipTest("requires a Chinese font")
            self.addCleanup(QFontDatabase.removeApplicationFont, font_id)
        self.addCleanup(rich_text.clear_render_caches)
        source = r"""\[
p_X(x)=
\begin{cases}
\tfrac12, & x=0\ \text{或}\ x=1,\\
0, & \text{其他}.
\end{cases}
\]"""
        document = QTextDocument()
        render_into(document, source, STYLE)
        names = image_names(document)
        self.assertEqual(len(names), 1)
        self.assertTrue(names[0].startswith("data:image/png;base64,"))
        self.assertNotIn(r"\begin{cases}", document.toPlainText())
        self.assertIn(names[0], render_html(source, STYLE))
        # Missing glyph boxes would look identical after changing a label.
        for label, replacement in [("或", "且"), ("其他", "其余")]:
            with self.subTest(label=label):
                render_into(document, source.replace(label, replacement), STYLE)
                alternate = image_names(document)
                self.assertEqual(len(alternate), 1)
                self.assertNotEqual(alternate[0], names[0])

    def test_markdown_structure_is_rendered_and_lists_go_left(self):
        document = QTextDocument()
        render_into(document, "## 标题\n\n- 第一项\n- 第二项\n\n**加粗**", STYLE)
        text = document.toPlainText()
        self.assertNotIn("##", text)
        self.assertNotIn("**", text)
        heading = document.begin()
        self.assertEqual(heading.blockFormat().headingLevel(), 2)
        list_block = heading.next()
        self.assertIsNotNone(list_block.textList())
        self.assertTrue(list_block.blockFormat().alignment() & rich_text.Qt.AlignmentFlag.AlignLeft)

    def test_simple_rich_answer_keeps_bubble_centring(self):
        document = QTextDocument()
        render_into(document, "结果是 **381**。", STYLE)
        block = document.begin()
        self.assertFalse(block.blockFormat().hasProperty(QTextFormat.Property.BlockAlignment))

    def test_table_written_straight_under_a_sentence_still_renders(self):
        document = QTextDocument()
        render_into(
            document,
            "**仍开放：2 个**\n| 难题 | 状态 |\n|------|------|\n| P vs NP | 开放 |\n所以答案是 1 个。",
            STYLE,
        )
        self.assertEqual(len(list(rich_text._iter_tables(document.rootFrame()))), 1)
        self.assertNotIn("|", document.toPlainText())
        self.assertIn("所以答案是 1 个。", document.toPlainText())

    def test_raw_html_is_not_interpreted(self):
        document = QTextDocument()
        render_into(document, "**注意** <b>不是标签</b>", STYLE)
        self.assertIn("<b>不是标签</b>", document.toPlainText())

    def test_plain_text_path_matches_previous_behaviour(self):
        document = QTextDocument()
        self.assertFalse(render_into(document, "第一段\n第二段", STYLE))
        self.assertEqual(document.toPlainText(), "第一段\n第二段")

    def test_label_html_carries_images_inline(self):
        if not rich_text.math_rendering_available():
            self.skipTest("ziamath is not installed")
        html = render_html("由 $x^2$ 可知", RichTextStyle(pixel_size=11, color="#f6ebe0"))
        self.assertIn("data:image/png;base64,", html)
        label = QLabel()
        label.setText(html)
        self.assertGreater(label.sizeHint().height(), 0)

    def test_vintage_prose_font_distinguished_from_code_font(self):
        document = QTextDocument()
        render_into(
            document,
            "English prose 与中文正文使用复古衬线，而 `const x = 1` 与代码块保持等宽：\n\n```python\ndef run():\n    return 42\n```",
            STYLE,
        )
        prose_fams = []
        inline_code_fams = []
        block_code_fams = []
        for block in rich_text._iter_blocks(document):
            is_code_blk = rich_text._is_code_block(block)
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                it += 1
                if not frag.isValid():
                    continue
                fams = list(frag.charFormat().fontFamilies() or [])
                txt = frag.text()
                if is_code_blk and "def run" in txt:
                    block_code_fams = fams
                elif frag.charFormat().fontFixedPitch() and "const x = 1" in txt:
                    inline_code_fams = fams
                elif "English prose" in txt:
                    prose_fams = fams
        self.assertEqual(prose_fams, ["Palatino Linotype", "Noto Serif SC", "Noto Sans SC", "Georgia", "serif"])
        self.assertEqual(document.defaultFont().weight(), QFont.Weight.Normal)
        self.assertEqual(rich_text.CODE_FAMILIES, ["JetBrains Mono", "Ubuntu Sans Mono", "Consolas", "monospace"])
        self.assertEqual(inline_code_fams, rich_text.CODE_FAMILIES)
        self.assertEqual(block_code_fams, rich_text.CODE_FAMILIES)


if __name__ == "__main__":
    unittest.main()
