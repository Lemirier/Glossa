from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

import glossa_desktop
from glossa_desktop import format_attachment_notice


def result(*items, context_truncated: bool = False) -> dict:
    return {
        "reply": "看完了。",
        "attachment_results": list(items),
        "attachment_context_truncated": context_truncated,
    }


def entry(
    name: str,
    *,
    chars: int = 100,
    truncated: bool = False,
    redacted: bool = False,
) -> dict:
    return {
        "index": 0,
        "name": name,
        "kind": "docx",
        "size_bytes": 4096,
        "encoding": "docx",
        "chars_injected": chars,
        "truncated": truncated,
        "sensitive_content_omitted": redacted,
    }


class AttachmentNoticeTests(unittest.TestCase):
    def test_no_attachments_produces_no_notice(self):
        self.assertEqual(format_attachment_notice({"reply": "你好"}), "")
        self.assertEqual(format_attachment_notice(result()), "")

    def test_malformed_payload_is_ignored(self):
        self.assertEqual(format_attachment_notice({"attachment_results": "nope"}), "")
        self.assertEqual(format_attachment_notice({"attachment_results": [1, "x"]}), "")

    def test_single_clean_attachment_reports_ingested_size(self):
        notice = format_attachment_notice(result(entry("draft.docx", chars=12431)))

        self.assertIn("draft.docx", notice)
        self.assertIn("12,431", notice)
        self.assertNotIn("截断", notice)
        self.assertNotIn("打码", notice)

    def test_truncation_is_surfaced(self):
        notice = format_attachment_notice(
            result(entry("long.pdf", chars=24000, truncated=True))
        )

        self.assertIn("内容已截断", notice)

    def test_redaction_is_surfaced(self):
        notice = format_attachment_notice(
            result(entry("config.yaml", chars=800, redacted=True))
        )

        self.assertIn("敏感值已打码", notice)

    def test_multiple_attachments_aggregate_counts(self):
        notice = format_attachment_notice(
            result(
                entry("a.pdf", chars=1000, truncated=True),
                entry("b.docx", chars=2000, truncated=True),
                entry("c.xlsx", chars=3000, redacted=True),
            )
        )

        self.assertIn("3 个附件", notice)
        self.assertIn("6,000", notice)
        self.assertIn("2 个被截断", notice)
        self.assertIn("1 个含打码内容", notice)

    def test_two_attachments_are_still_named(self):
        notice = format_attachment_notice(
            result(entry("a.pdf"), entry("b.docx"))
        )

        self.assertIn("a.pdf", notice)
        self.assertIn("b.docx", notice)

    def test_overall_context_budget_overflow_is_surfaced(self):
        notice = format_attachment_notice(
            result(entry("a.pdf", chars=24000), context_truncated=True)
        )

        self.assertIn("总量超出单轮上下文预算", notice)


class AttachmentNoticeReachesBubbleTests(unittest.TestCase):
    """The formatter is useless if apply_reply drops it, which is the bug class
    this whole change exists to fix."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        with (
            patch.object(glossa_desktop.GlossaWindow, "refresh_mode_async"),
            patch.object(glossa_desktop.GlossaWindow, "refresh_vision_mode_async"),
            patch.object(glossa_desktop.GlossaWindow, "refresh_health_async"),
            patch.object(glossa_desktop.GlobalHotkey, "enable", return_value=False),
        ):
            self.window = glossa_desktop.GlossaWindow()
        self.window.frame_timer.stop()
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.hide)

    def test_truncation_and_redaction_appear_in_status_not_reply(self):
        self.window.busy = True
        self.window.apply_reply(
            {
                "reply": "这份文档讲的是季度预算。",
                "ok": True,
                "attachment_results": [
                    entry("budget.xlsx", chars=24000, truncated=True, redacted=True)
                ],
                "_delivery": "completed",
            }
        )

        self.assertEqual(self.window.bubble_text, "这份文档讲的是季度预算。")
        evidence = self.window.conversation.status_strip.evidence
        self.assertEqual(len(evidence), 1)
        self.assertIn("budget.xlsx", evidence[0]["label"])
        self.assertTrue(evidence[0]["truncated"])
        self.assertTrue(evidence[0]["sensitive_content_omitted"])

    def test_reply_without_attachments_is_unchanged(self):
        self.window.busy = True
        self.window.apply_reply({"reply": "你好。", "ok": True, "_delivery": "completed"})

        self.assertEqual(self.window.bubble_text, "你好。")


if __name__ == "__main__":
    unittest.main()
