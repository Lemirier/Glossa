from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import main
from memory_store import MAX_CORE_MEMORY_CHARS, MAX_PENDING_MESSAGES, MemoryStore


def messages(count: int, *, prefix: str = "turn") -> list[dict[str, str]]:
    return [
        {
            "role": "user" if index % 2 == 0 else "assistant",
            "content": f"{prefix}-{index}",
        }
        for index in range(count)
    ]


class MemoryStoreLayerTests(unittest.TestCase):
    def test_core_memory_round_trip_is_a_separate_plain_text_layer(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            directory = Path(raw_dir)
            store = MemoryStore(directory)
            active = messages(2, prefix="active")
            pending = messages(2, prefix="pending")
            core = "Glossa 的稳定身份锚点。"

            store.save_history(active)
            store.append_pending(pending)
            store.set_summary("自动形成的长期摘要。", messages_added=2)
            store.set_core_memory(core)

            reopened = MemoryStore(directory)
            self.assertEqual(reopened.core_memory_path.name, "core_memory.md")
            self.assertNotEqual(reopened.core_memory_path, reopened.memory_path)
            self.assertEqual(reopened.get_core_memory(), core)
            self.assertEqual(
                reopened.core_memory_path.read_text(encoding="utf-8"),
                core + "\n",
            )
            self.assertEqual(reopened.get_summary(), "自动形成的长期摘要。")
            self.assertEqual(reopened.load_history(), active)
            self.assertEqual(reopened.load_pending(), pending)
            self.assertEqual(reopened.core_memory_status()["max_chars"], MAX_CORE_MEMORY_CHARS)

    def test_history_pending_and_summary_round_trip_as_three_separate_layers(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            directory = Path(raw_dir)
            store = MemoryStore(directory)
            active = messages(4, prefix="active")
            pending = messages(3, prefix="pending")

            store.save_history(active)
            store.append_pending(pending)
            store.set_summary("稳定偏好：回答简洁。", messages_added=8)

            reopened = MemoryStore(directory)
            self.assertEqual(reopened.load_history(), active)
            self.assertEqual(reopened.load_pending(), pending)
            self.assertEqual(reopened.get_summary(), "稳定偏好：回答简洁。")
            self.assertEqual(
                reopened.status(),
                {
                    "history_messages_on_disk": 4,
                    "pending_messages": 3,
                    "summary_chars": len("稳定偏好：回答简洁。"),
                    "summary_updated_at": reopened.status()["summary_updated_at"],
                    "messages_summarized": 8,
                    "data_dir": str(directory),
                },
            )

    def test_corrupt_jsonl_rows_are_ignored_without_losing_valid_rows(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            store = MemoryStore(Path(raw_dir))
            store.history_path.write_text(
                json.dumps({"role": "user", "content": "before"})
                + "\n{broken json\n"
                + json.dumps({"role": "assistant", "content": "after"})
                + "\n",
                encoding="utf-8",
            )

            self.assertEqual(
                store.load_history(),
                [
                    {"role": "user", "content": "before"},
                    {"role": "assistant", "content": "after"},
                ],
            )

    def test_pending_queue_is_not_destructively_capped_at_summary_batch_size(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            store = MemoryStore(Path(raw_dir))
            pending = messages(MAX_PENDING_MESSAGES + 7)

            store.append_pending(pending)

            self.assertEqual(store.load_pending(), pending)
            self.assertEqual(store.pending_message_count(), MAX_PENDING_MESSAGES + 7)

    def test_consume_pending_requires_an_exact_complete_prefix(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            store = MemoryStore(Path(raw_dir))
            pending = messages(5)
            store.append_pending(pending)

            mismatched = [dict(pending[0]), dict(pending[1])]
            mismatched[1]["content"] = "changed while summarizing"
            self.assertFalse(store.consume_pending(mismatched))
            self.assertEqual(store.load_pending(), pending)

            self.assertTrue(store.consume_pending(pending[:2]))
            self.assertEqual(store.load_pending(), pending[2:])
            self.assertFalse(store.consume_pending([]))
            self.assertEqual(store.load_pending(), pending[2:])

    def test_concurrent_append_survives_exact_snapshot_consumption(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            store = MemoryStore(Path(raw_dir))
            original = messages(MAX_PENDING_MESSAGES, prefix="old")
            arrived = messages(4, prefix="new")
            store.append_pending(original)
            snapshot = store.load_pending()

            append_done = threading.Event()

            def append_new_messages() -> None:
                store.append_pending(arrived)
                append_done.set()

            thread = threading.Thread(target=append_new_messages)
            thread.start()
            self.assertTrue(append_done.wait(timeout=5))
            self.assertTrue(store.consume_pending(snapshot))
            thread.join(timeout=5)

            self.assertFalse(thread.is_alive())
            self.assertEqual(store.load_pending(), arrived)

    def test_clear_prevents_stale_summary_commit(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            store = MemoryStore(Path(raw_dir))
            pending = messages(4, prefix="before-clear")
            core = "清理长期摘要时必须保留的核心记忆。"
            store.set_core_memory(core)
            core_bytes = store.core_memory_path.read_bytes()
            store.append_pending(pending)
            snapshot = store.load_pending()

            store.clear_long_term_memory()

            self.assertFalse(store.commit_summary_for_pending(snapshot, "stale summary"))
            self.assertEqual(store.get_summary(), "")
            self.assertEqual(store.load_pending(), [])
            self.assertEqual(store.get_core_memory(), core)
            self.assertEqual(store.core_memory_path.read_bytes(), core_bytes)


class BackgroundSummarizationTests(unittest.TestCase):
    def tearDown(self):
        main._summarize_in_flight.clear()

    def test_messages_appended_during_full_batch_summary_are_not_consumed(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            store = MemoryStore(Path(raw_dir))
            original = messages(MAX_PENDING_MESSAGES, prefix="old")
            arrived = messages(2, prefix="摘要期间新到消息")
            store.append_pending(original)

            prompts: list[str] = []

            def summarize(prompt: str, **_kwargs) -> str:
                prompts.append(prompt)
                store.append_pending(arrived)
                return '{"keep":["N1.1"],"retire":[]}'

            main._summarize_in_flight.set()
            with (
                patch("main.memory_store", store),
                patch.object(main.model_router, "plain_chat", side_effect=summarize),
            ):
                main._run_summarization()

            self.assertEqual(store.load_pending(), arrived)
            self.assertEqual(store.get_summary(), '用户原话 "old-0"')
            self.assertEqual(store.status()["messages_summarized"], MAX_PENDING_MESSAGES)
            self.assertIn("old-0", prompts[0])
            self.assertIn(f"old-{MAX_PENDING_MESSAGES - 1}", prompts[0])
            self.assertNotIn("摘要期间新到消息", prompts[0])

    def test_background_summary_never_reads_or_rewrites_core_memory(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            store = MemoryStore(Path(raw_dir))
            core = "CORE-MEMORY-SENTINEL：这是用户维护的稳定身份。"
            store.set_core_memory(core)
            core_bytes = store.core_memory_path.read_bytes()
            store.append_pending(messages(main.SUMMARY_BATCH_MESSAGES, prefix="summary-source"))
            prompts: list[str] = []

            main._summarize_in_flight.set()
            with (
                patch("main.memory_store", store),
                patch.object(
                    main.model_router,
                    "plain_chat",
                    side_effect=lambda prompt, **_kwargs: prompts.append(prompt) or '{"keep":["N1.1"],"retire":[]}',
                ),
            ):
                main._run_summarization()

            self.assertEqual(store.get_summary(), '用户原话 "summary-source-0"')
            self.assertEqual(store.get_core_memory(), core)
            self.assertEqual(store.core_memory_path.read_bytes(), core_bytes)
            self.assertEqual(len(prompts), 1)
            self.assertNotIn("CORE-MEMORY-SENTINEL", prompts[0])

    def test_transcript_limit_only_consumes_complete_messages_actually_sent(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            store = MemoryStore(Path(raw_dir))
            pending = [
                {
                    "role": "user" if index % 2 == 0 else "assistant",
                    "content": f"第{index:02d}条普通消息：" + ("这是用于验证摘要字符边界的普通中文内容。" * 55),
                }
                for index in range(20)
            ]
            store.append_pending(pending)
            prompts: list[str] = []

            main._summarize_in_flight.set()
            with (
                patch("main.memory_store", store),
                patch.object(
                    main.model_router,
                    "plain_chat",
                    side_effect=lambda prompt, **_kwargs: prompts.append(prompt) or '{"keep":[],"retire":[]}',
                ),
            ):
                main._run_summarization()

            summarized = store.status()["messages_summarized"]
            remaining = store.load_pending()
            self.assertGreater(summarized, 0)
            self.assertLess(summarized, len(pending))
            self.assertEqual(remaining, pending[summarized:])
            self.assertLessEqual(
                len(prompts[0].split("--- 新对话片段开始 ---\n", 1)[1].split("\n--- 新对话片段结束 ---", 1)[0]),
                main.SUMMARY_PROMPT_TRANSCRIPT_CHARS,
            )
            self.assertNotIn(remaining[0]["content"], prompts[0])

    def test_oversized_first_message_cannot_block_the_summary_queue(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            store = MemoryStore(Path(raw_dir))
            huge = "HEAD_SENTINEL" + ("中间内容" * 5000) + "TAIL_SENTINEL"
            pending = [{"role": "user", "content": huge}] + [
                {"role": "assistant", "content": f"后续消息{index}"}
                for index in range(main.SUMMARY_BATCH_MESSAGES - 1)
            ]
            store.append_pending(pending)
            prompts: list[str] = []

            main._summarize_in_flight.set()
            with (
                patch("main.memory_store", store),
                patch.object(
                    main.model_router,
                    "plain_chat",
                    side_effect=lambda prompt, **_kwargs: prompts.append(prompt) or '{"keep":[],"retire":[]}',
                ),
            ):
                main._run_summarization()

            self.assertEqual(store.load_pending(), pending[1:])
            self.assertEqual(store.status()["messages_summarized"], 1)
            self.assertIn("HEAD_SENTINEL", prompts[0])
            self.assertIn("TAIL_SENTINEL", prompts[0])
            self.assertIn("中间内容未送入摘要模型", prompts[0])
            transcript = prompts[0].split("--- 新对话片段开始 ---\n", 1)[1].split(
                "\n--- 新对话片段结束 ---", 1
            )[0]
            self.assertLessEqual(len(transcript), main.SUMMARY_PROMPT_TRANSCRIPT_CHARS)

    def test_concurrent_scheduler_starts_exactly_one_background_worker(self):
        started: list[str] = []

        class FakeThread:
            def __init__(self, *, target, daemon, name):
                del target, daemon
                self.name = name

            def start(self):
                started.append(self.name)

        main._summarize_in_flight.clear()
        barrier = threading.Barrier(9)

        def schedule() -> None:
            barrier.wait()
            main.maybe_summarize_async()

        workers = [threading.Thread(target=schedule) for _ in range(8)]
        with (
            patch.object(
                main.memory_store,
                "pending_message_count",
                return_value=main.SUMMARY_BATCH_MESSAGES,
            ),
            patch("main.threading.Thread", FakeThread),
        ):
            for worker in workers:
                worker.start()
            barrier.wait()
            for worker in workers:
                worker.join(timeout=5)

        self.assertEqual(started, ["glossa-memory-summary"])
        self.assertTrue(all(not worker.is_alive() for worker in workers))


if __name__ == "__main__":
    unittest.main()
