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
        with (
            patch.object(main.memory_store, "load_pending", return_value=pending),
            patch.object(main.model_router, "plain_chat", side_effect=RuntimeError("provider failed")),
            patch.object(main.memory_store, "commit_summary_for_pending") as commit,
            self.assertLogs("glossa.main", level="ERROR") as captured,
        ):
            self.assertFalse(main._run_summarization())

        commit.assert_not_called()
        joined = "\n".join(captured.output)
        self.assertIn("memory_summary_failed", joined)
        self.assertIn(f"pending_messages={len(pending)}", joined)
        self.assertNotIn("SUPER_SECRET_CONTENT", joined)

    def test_worker_clears_its_inflight_flag_even_when_idle_work_is_skipped(self):
        main._summarize_in_flight.clear()
        with (patch.object(main, "privacy_active", return_value=False),
              patch.object(main.memory_store, "pending_message_count", return_value=main.SUMMARY_BATCH_MESSAGES),
              patch.object(main.threading, "Thread") as thread,
              patch.object(main.idle_memory, "run") as idle_run):
            main.maybe_summarize_async()
            main.maybe_summarize_async()
            thread.assert_called_once()
            self.assertTrue(main._summarize_in_flight.is_set())
            thread.call_args.kwargs["target"]()
            idle_run.assert_called_once()
            self.assertFalse(main._summarize_in_flight.is_set())


if __name__ == "__main__":
    unittest.main()
