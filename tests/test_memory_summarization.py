from __future__ import annotations

import unittest
from unittest.mock import patch

import main


class MemorySummarizationLoggingTests(unittest.TestCase):
    def test_failure_is_logged_without_message_content_and_pending_is_kept(self):
        pending = [
            {"role": "user" if index % 2 == 0 else "assistant", "content": "SUPER_SECRET_CONTENT"}
            for index in range(main.SUMMARY_BATCH_MESSAGES)
        ]
        main._summarize_in_flight.set()

        with (
            patch.object(main.memory_store, "load_pending", return_value=pending),
            patch.object(main.model_router, "plain_chat", side_effect=RuntimeError("provider failed")),
            patch.object(main.memory_store, "consume_pending") as consume,
            self.assertLogs("glossa.main", level="ERROR") as captured,
        ):
            main._run_summarization()

        consume.assert_not_called()
        self.assertFalse(main._summarize_in_flight.is_set())
        joined = "\n".join(captured.output)
        self.assertIn("memory_summary_failed", joined)
        self.assertIn(f"pending_messages={len(pending)}", joined)
        self.assertNotIn("SUPER_SECRET_CONTENT", joined)


if __name__ == "__main__":
    unittest.main()
