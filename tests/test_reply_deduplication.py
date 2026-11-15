from __future__ import annotations

import unittest

from main import (
    clean_reply,
    collapse_trailing_repetition,
    dedupe_repeated_sentences,
    find_trailing_repeat_cut,
)


class ReplyDeduplicationTests(unittest.TestCase):
    def test_far_apart_repeated_sentence_keeps_the_rest_of_the_answer(self):
        text = (
            "具体结果如下。第一部分说明原因和影响。"
            "具体结果如下。第二部分给出修复和验证。"
        )
        self.assertEqual(dedupe_repeated_sentences(text), text)

    def test_adjacent_meaningful_sentence_stutter_truncates_at_second_copy(self):
        text = (
            "先说明背景。需要立即修复这个问题。"
            "需要立即修复这个问题。这里是不应继续展示的循环尾巴。"
        )
        self.assertEqual(
            dedupe_repeated_sentences(text),
            "先说明背景。需要立即修复这个问题。",
        )

    def test_intervening_sentence_prevents_false_adjacent_match(self):
        text = "需要立即修复这个问题。嗯。需要立即修复这个问题。随后继续解释。"
        self.assertEqual(dedupe_repeated_sentences(text), text)

    def test_trailing_loop_with_prefix_keeps_one_meaningful_unit(self):
        text = "结论：" + ("可以安全重试。" * 4)
        self.assertEqual(collapse_trailing_repetition(text), "结论：可以安全重试。")

    def test_loop_starting_at_zero_collapses_instead_of_returning_original(self):
        text = "甲乙丙" * 5
        self.assertEqual(find_trailing_repeat_cut(text), 0)
        self.assertEqual(collapse_trailing_repetition(text), "甲乙丙")

    def test_non_repeating_tail_is_unchanged(self):
        text = "第一步检查配置，第二步启动服务，第三步验证返回值。"
        self.assertEqual(collapse_trailing_repetition(text), text)
        self.assertEqual(clean_reply(text), text)


if __name__ == "__main__":
    unittest.main()
