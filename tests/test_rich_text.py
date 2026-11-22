from __future__ import annotations

import unittest
from unittest.mock import patch

from PySide6.QtGui import QTextDocument, QTextFormat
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
        self.assertIsNone(rich_text._split_cjk(r"\frac{\text{总数}}{2}"))


class RenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_formulas_become_images_when_the_renderer_is_available(self):
        if not rich_text.math_rendering_available():
            self.skipTest("ziamath is not installed")
        document = QTextDocument()
        self.assertTrue(render_into(document, "答案 $a_{20}=381$\n\n$$\\sum_{k=1}^{n} k$$", STYLE))
        names = image_names(document)
        self.assertEqual(len(names), 2)
        self.assertTrue(all(name.startswith("data:image/png;base64,") for name in names))
        self.assertNotIn("$", document.toPlainText())

    def test_missing_renderer_falls_back_to_tex_source(self):
        document = QTextDocument()
        with patch.object(rich_text, "_render_formula", return_value=None):
            render_into(document, "答案 $a_{20}=381$", STYLE)
        self.assertEqual(image_names(document), [])
        self.assertIn("$a_{20}=381$", document.toPlainText())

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
        self.assertEqual(prose_fams[:2], ["Palatino Linotype", "Book Antiqua"])
        self.assertIn("Noto Serif SC", prose_fams)
        self.assertEqual(inline_code_fams, rich_text.CODE_FAMILIES)
        self.assertEqual(block_code_fams, rich_text.CODE_FAMILIES)


if __name__ == "__main__":
    unittest.main()
