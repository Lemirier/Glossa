from __future__ import annotations

import unittest

from model_router import REJECTION_SAMPLE_CHARS, _rejection_sample


class RejectionSampleTests(unittest.TestCase):
    def test_empty_text_produces_empty_sample(self):
        self.assertEqual(_rejection_sample(""), "")
        self.assertEqual(_rejection_sample("   \n  "), "")

    def test_whitespace_is_collapsed_to_one_line(self):
        sample = _rejection_sample("我正在\n\n认真思考\t这个问题")

        self.assertEqual(sample, "我正在 认真思考 这个问题")
        self.assertNotIn("\n", sample)

    def test_sample_is_capped(self):
        sample = _rejection_sample("啊" * 1000)

        self.assertEqual(len(sample), REJECTION_SAMPLE_CHARS)

    def test_secrets_echoed_by_the_model_are_redacted(self):
        sample = _rejection_sample("好的，密码是 hunter2ffff，我这就去处理")

        self.assertNotIn("hunter2ffff", sample)

    def test_ordinary_filler_survives_intact_for_diagnosis(self):
        text = "让我先想一下这个问题。"

        self.assertEqual(_rejection_sample(text), text)


if __name__ == "__main__":
    unittest.main()
