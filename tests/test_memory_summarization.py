from __future__ import annotations

import json
import unittest
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import main
from llama_runtime import local_inference
from memory_store import MAX_SUMMARY_CHARS, MemoryStore
from memory_selection import SELECTION_SCHEMA, prepare_memory_batch


class MemoryAttributionTests(unittest.TestCase):
    def test_idle_providers_request_selection_ids_and_return_them_to_the_writer(self):
        batch = prepare_memory_batch([{"role": "assistant", "content": "证明由我给出。"}], "", 12000)
        decision = '{"keep":["N1.1"],"retire":[]}'
        for provider in ("llamacpp", "basalt", "strata", "ollama"):
            cfg = replace(main.model_router.configs["large"], provider=provider)
            reply = ({"message": {"content": decision}} if provider == "ollama" else
                     {"choices": [{"finish_reason": "stop", "message": {"content": decision}}]})
            with (
                self.subTest(provider=provider),
                patch.object(local_inference, "resident", cfg),
                patch.object(local_inference, "use", return_value=nullcontext()),
                patch.object(local_inference, "start", return_value=("local", "test")),
                patch("model_router.local_json", return_value=reply) as post,
            ):
                result = main.model_router.idle_memory_summary(batch.prompt())
                request = post.call_args.args[1]
                schema = (request["format"] if provider == "ollama" else
                          request["response_format"]["json_schema"]["schema"])
                self.assertEqual(schema, SELECTION_SCHEMA)
                self.assertIn(batch.transcript, request["messages"][0]["content"])
                self.assertEqual(batch.merge(result), 'Glossa 原话 "证明由我给出。"')

    def test_proof_and_later_self_reports_keep_their_authors_after_reopen_and_merge(self):
        with TemporaryDirectory() as root:
            store = MemoryStore(Path(root))
            store.set_summary("保留的旧偏好。")
            turns = [
                {"role": "user", "content": "请帮我证这道 softplus 逼近题。"},
                {"role": "assistant", "content": "我用 logistic 网络逼近导数，再从 0 积分构造 softplus 网络。"},
                {"role": "user", "content": "积分这一步我懂了，整题还不会独立做。"},
            ]
            store.append_pending(turns)
            with (patch.object(main, "memory_store", store), patch.object(main, "SUMMARY_BATCH_MESSAGES", 1)):
                self.assertTrue(main._run_summarization(lambda *a, **k: '{"keep":["N1.1","N2.1","N3.1"],"retire":[]}'))
            store = MemoryStore(Path(root))
            followup = {"role": "user", "content": "我昨晚独立证明了那道 softplus 逼近题。"}
            store.append_pending([followup])
            with (patch.object(main, "memory_store", store), patch.object(main, "SUMMARY_BATCH_MESSAGES", 1)):
                self.assertTrue(main._run_summarization(lambda *a, **k: '{"keep":["N1.1"],"retire":[]}'))
                recalled = main.long_term_memory_section()
            for row, speaker in zip([*turns, followup], ["用户原话", "Glossa 原话", "用户原话", "用户原话"]):
                self.assertIn(f'{speaker} "{row["content"]}"', recalled)
            self.assertIn("保留的旧偏好。", recalled)
            self.assertEqual(store.load_pending(), [])

    def test_fabrication_unknown_ids_and_stale_manual_edits_never_consume_evidence(self):
        with TemporaryDirectory() as root:
            store = MemoryStore(Path(root))
            pending = [{"role": "assistant", "content": "我给出了证明。"}]
            store.append_pending(pending)
            with (patch.object(main, "memory_store", store), patch.object(main, "SUMMARY_BATCH_MESSAGES", 1)):
                for invalid in ('她完成了证明。', '{"keep":["N9.1"],"retire":[]}',
                                '{"keep":["N1.1"],"retire":[],"actor":"user"}'):
                    with self.subTest(invalid=invalid), self.assertLogs("glossa.main", level="ERROR"):
                        self.assertFalse(main._run_summarization(lambda *a, **k: invalid))
                        self.assertEqual(store.load_pending(), pending)
                        self.assertEqual(store.get_summary(), "")

                def while_editing(*args, **kwargs):
                    store.set_summary("用户刚刚纠正了旧记忆。")
                    return '{"keep":["N1.1"],"retire":[]}'

                self.assertFalse(main._run_summarization(while_editing))
                self.assertEqual(store.get_summary(), "用户刚刚纠正了旧记忆。")
                self.assertEqual(store.load_pending(), pending)

    def test_empty_selection_advances_queue_without_changing_legacy_text(self):
        for previous in ("", "旧记忆一。旧记忆二。"):
            with self.subTest(previous=previous), TemporaryDirectory() as root:
                store = MemoryStore(Path(root))
                store.set_summary(previous)
                store.append_pending([{"role": "user", "content": "嗯。"}])
                with (patch.object(main, "memory_store", store), patch.object(main, "SUMMARY_BATCH_MESSAGES", 1)):
                    self.assertTrue(main._run_summarization(lambda *a, **k: '{"keep":[],"retire":[]}'))
                self.assertEqual(store.get_summary(), previous)
                self.assertEqual(store.pending_message_count(), 0)

    def test_full_memory_never_splits_a_quoted_statement_or_accepts_hidden_evidence(self):
        rows = [{"role": "user", "content": str(i) + "字" * 230 + "，我还没做完。"} for i in range(10)]
        batch = prepare_memory_batch(rows, "", 12000)
        summary = batch.merge(json.dumps({"keep": list(batch.fresh), "retire": []}))
        self.assertLessEqual(len(summary), MAX_SUMMARY_CHARS)
        self.assertTrue(summary)
        self.assertTrue(all(line in batch.fresh.values() for line in summary.splitlines()))
        batch = prepare_memory_batch([{"role": "assistant", "content": "开头。" + "中间。" * 500 + "末尾。"}], "", 120)
        self.assertIn("中间内容未送入摘要模型", batch.transcript)
        with self.assertRaises(ValueError):
            batch.merge('{"keep":["N1.250"],"retire":[]}')

    def test_user_correction_replaces_old_claim_and_retains_qualifications(self):
        old = "用户独立证明了逼近定理。用户偏好简明解释。"
        message = "那道题我们谈了很久，" + "过程很长，" * 100 + "但证明是 Glossa 给的。"
        batch = prepare_memory_batch([{"role": "user", "content": message}], old, 12000)
        updated = batch.merge('{"keep":["N1.1"],"retire":["O1"]}')
        self.assertNotIn("用户独立证明了", updated)
        self.assertIn("用户偏好简明解释。", updated)
        self.assertIn("但证明是 Glossa 给的。", updated)
        self.assertIn('用户原话 "', updated)
        self.assertIn(" […] ", updated)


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
