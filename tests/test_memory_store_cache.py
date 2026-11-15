from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from memory_store import MemoryStore


class MemoryStoreCacheTests(unittest.TestCase):
    def test_summary_cache_avoids_rereads_and_refreshes_external_change(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            store = MemoryStore(Path(raw_dir))
            store.set_summary("first", messages_added=2)

            with patch.object(store, "_read_json", wraps=store._read_json) as read_json:
                self.assertEqual(store.get_summary(), "first")
                self.assertEqual(store.get_summary(), "first")
                self.assertEqual(read_json.call_count, 0)

                external = {
                    "summary": "externally replaced and longer",
                    "updated_at": "external",
                    "messages_summarized": 9,
                }
                store.memory_path.write_text(
                    json.dumps(external, ensure_ascii=False),
                    encoding="utf-8",
                )

                self.assertEqual(store.get_summary(), "externally replaced and longer")
                self.assertEqual(store.get_summary(), "externally replaced and longer")
                self.assertEqual(read_json.call_count, 1)

    def test_summary_cache_first_load_is_thread_safe(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            directory = Path(raw_dir)
            memory_path = directory / "long_term_memory.json"
            memory_path.write_text(
                json.dumps({"summary": "shared summary"}, ensure_ascii=False),
                encoding="utf-8",
            )
            store = MemoryStore(directory)
            results: list[str] = []
            start = threading.Barrier(9)

            def read_summary() -> None:
                start.wait()
                results.append(store.get_summary())

            threads = [threading.Thread(target=read_summary) for _ in range(8)]
            with patch.object(store, "_read_json", wraps=store._read_json) as read_json:
                for thread in threads:
                    thread.start()
                start.wait()
                for thread in threads:
                    thread.join(timeout=5)

            self.assertEqual(results, ["shared summary"] * 8)
            self.assertEqual(read_json.call_count, 1)
            self.assertTrue(all(not thread.is_alive() for thread in threads))


if __name__ == "__main__":
    unittest.main()
