from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import main
from api_auth import TOKEN_HEADER
from memory_store import MemoryStore


class MemoryEndpointV2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(main.app)
        cls.headers = {TOKEN_HEADER: main.API_TOKEN}

    def test_memory_can_be_seen_edited_and_cleared_with_redaction(self):
        with tempfile.TemporaryDirectory(prefix="glossa-memory-endpoint-") as raw:
            store = MemoryStore(Path(raw))
            core = "长期摘要清理不能删除的核心记忆。"
            store.set_core_memory(core)
            with patch.object(main, "memory_store", store):
                initial = self.client.get("/memory", headers=self.headers)
                self.assertEqual(initial.status_code, 200)
                self.assertEqual(initial.json()["summary"], "")

                saved = self.client.put(
                    "/memory",
                    json={"summary": "喜欢暖色。\napi_key=super-secret-value"},
                    headers=self.headers,
                )
                self.assertEqual(saved.status_code, 200)
                self.assertIn("喜欢暖色", saved.json()["summary"])
                self.assertNotIn("super-secret-value", saved.json()["summary"])

                store.append_pending(
                    [
                        {"role": "user", "content": "待总结内容"},
                        {"role": "assistant", "content": "待总结回答"},
                    ]
                )

                cleared = self.client.delete(
                    "/memory",
                    headers=self.headers,
                )
                self.assertEqual(cleared.status_code, 200)
                self.assertEqual(cleared.json()["summary"], "")
                self.assertEqual(store.pending_message_count(), 0)
                self.assertEqual(store.get_core_memory(), core)

    def test_core_memory_can_be_read_and_updated_without_touching_summary(self):
        with tempfile.TemporaryDirectory(prefix="glossa-core-memory-endpoint-") as raw:
            store = MemoryStore(Path(raw))
            pending = [
                {"role": "user", "content": "仍待总结的内容"},
                {"role": "assistant", "content": "仍待总结的回答"},
            ]
            store.set_summary("既有长期摘要。", messages_added=2)
            store.append_pending(pending)

            with patch.object(main, "memory_store", store):
                initial = self.client.get("/core-memory", headers=self.headers)
                self.assertEqual(initial.status_code, 200)
                self.assertEqual(initial.json()["content"], "")
                self.assertEqual(initial.json()["status"]["max_chars"], 6000)

                saved = self.client.put(
                    "/core-memory",
                    json={"content": "稳定身份：喜欢直截了当。\napi_key=super-secret-value"},
                    headers=self.headers,
                )
                self.assertEqual(saved.status_code, 200)
                self.assertIn("稳定身份", saved.json()["content"])
                self.assertNotIn("super-secret-value", saved.json()["content"])
                self.assertNotIn(
                    "super-secret-value",
                    store.core_memory_path.read_text(encoding="utf-8"),
                )
                self.assertEqual(store.get_summary(), "既有长期摘要。")
                self.assertEqual(store.load_pending(), pending)

                accepted = self.client.put(
                    "/core-memory",
                    json={"content": "核" * 6000},
                    headers=self.headers,
                )
                self.assertEqual(accepted.status_code, 200)
                self.assertEqual(len(accepted.json()["content"]), 6000)

                rejected = self.client.put(
                    "/core-memory",
                    json={"content": "核" * 6001},
                    headers=self.headers,
                )
                self.assertEqual(rejected.status_code, 422)
                current = self.client.get("/core-memory", headers=self.headers)
                self.assertEqual(current.status_code, 200)
                self.assertEqual(len(current.json()["content"]), 6000)

    def test_memory_routes_require_local_token(self):
        self.assertEqual(self.client.get("/memory").status_code, 401)
        self.assertEqual(self.client.put("/memory", json={"summary": "x"}).status_code, 401)
        self.assertEqual(self.client.delete("/memory").status_code, 401)
        self.assertEqual(self.client.get("/core-memory").status_code, 401)
        self.assertEqual(
            self.client.put("/core-memory", json={"content": "x"}).status_code,
            401,
        )

    def test_takeover_core_is_edited_separately_and_can_be_cleared(self):
        with tempfile.TemporaryDirectory() as raw:
            store = MemoryStore(Path(raw))
            store.set_core_memory("local-only")
            with patch.object(main, "memory_store", store):
                route = "/core-memory?scope=takeover"
                for content in ("remote-only", ""):
                    saved = self.client.put(route, json={"content": content}, headers=self.headers)
                    self.assertEqual(saved.status_code, 200)
                    self.assertEqual(saved.json()["content"], content)
                    self.assertEqual(self.client.get(route, headers=self.headers).json()["content"], content)
                    self.assertEqual(self.client.get("/core-memory", headers=self.headers).json()["content"], "local-only")
                self.assertEqual(self.client.get("/core-memory?scope=other", headers=self.headers).status_code, 422)


if __name__ == "__main__":
    unittest.main()
