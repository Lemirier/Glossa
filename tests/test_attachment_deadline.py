from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import attachments
from attachments import AttachmentBatchError, prepare_attachments


class AttachmentDeadlineTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def _document(self, name: str = "slow.pdf") -> Path:
        path = self.root / name
        path.write_bytes(b"%PDF-1.4 not really a pdf, the parser is patched")
        return path

    def test_hanging_parser_is_stopped_instead_of_blocking_forever(self):
        path = self._document()

        def never_returns(*args, **kwargs):
            time.sleep(30)

        with (
            patch.object(attachments, "MAX_EXTRACTION_SECONDS", 0.5),
            patch.object(attachments, "_extract_pdf", side_effect=never_returns),
        ):
            started = time.monotonic()
            with self.assertRaises(AttachmentBatchError) as raised:
                prepare_attachments([str(path)])
            elapsed = time.monotonic() - started

        self.assertEqual([error.code for error in raised.exception.errors], ["extraction_timeout"])
        # The worker is abandoned rather than awaited: the caller must come back
        # well before the 30s sleep would have finished.
        self.assertLess(elapsed, 20)

    def test_cooperative_deadline_stops_a_long_page_loop(self):
        source = attachments.AttachmentSource(
            index=0,
            path=self._document(),
            name="slow.pdf",
            size_bytes=32,
            kind="pdf",
        )
        deadline = attachments._ExtractionDeadline(1.0)
        deadline.expires_at = time.monotonic() - 1.0

        with self.assertRaises(attachments.AttachmentPolicyError) as raised:
            deadline.check(source)

        self.assertEqual(raised.exception.code, "extraction_timeout")

    def test_fast_document_is_unaffected(self):
        path = self._document("quick.pdf")

        with patch.object(
            attachments,
            "_extract_pdf",
            return_value=("第一页正文", "pdf", False),
        ):
            prepared = prepare_attachments([str(path)])

        self.assertEqual(len(prepared), 1)
        self.assertEqual(prepared[0].content, "第一页正文")
        self.assertFalse(prepared[0].truncated)

    def test_images_are_exempt_from_the_document_budget(self):
        path = self.root / "photo.png"
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)

        calls: list[float] = []

        def slow_but_legitimate(*args, **kwargs):
            calls.append(time.monotonic())
            return ("[视觉描述]\n一张图", "vision", False)

        with (
            patch.object(attachments, "MAX_EXTRACTION_SECONDS", 0.01),
            patch.object(attachments, "_extract_image", side_effect=slow_but_legitimate),
        ):
            prepared = prepare_attachments([str(path)])

        self.assertEqual(len(calls), 1)
        self.assertIn("一张图", prepared[0].content)


if __name__ == "__main__":
    unittest.main()
