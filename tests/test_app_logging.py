from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app_logging import configure_logging, get_logger, rotate_log_file


class AppLoggingTests(unittest.TestCase):
    def test_oversized_log_rotates_before_open(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            log_path = Path(raw_dir) / "glossa.log"
            log_path.write_text("0123456789", encoding="utf-8")

            rotated = rotate_log_file(log_path, max_bytes=5, backup_count=3)

            self.assertTrue(rotated)
            self.assertFalse(log_path.exists())
            self.assertEqual(
                log_path.with_name("glossa.log.1").read_text(encoding="utf-8"),
                "0123456789",
            )

    def test_file_logger_writes_component_and_message(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            log_path = Path(raw_dir) / "glossa.log"
            try:
                logger = configure_logging(
                    "test-component",
                    log_path=log_path,
                    stream_only=False,
                    force=True,
                )
                get_logger("unit").warning("safe_diagnostic count=%d", 3)
                for handler in logger.handlers:
                    handler.flush()

                content = log_path.read_text(encoding="utf-8")
                self.assertIn("logging_initialized component=test-component", content)
                self.assertIn("glossa.unit | safe_diagnostic count=3", content)
            finally:
                configure_logging("tests", force=True)


if __name__ == "__main__":
    unittest.main()
