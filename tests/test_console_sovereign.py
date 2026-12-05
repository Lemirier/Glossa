import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

import console_web
from console_store import ConsoleStore
from memory_store import MAX_CORE_MEMORY_CHARS, MemoryStore


class ArchiveReader(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []
        self.text = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.text.append(data)


class SovereignConsoleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.store = ConsoleStore(root)
        self.memory = MemoryStore(root)
        self.backend = SimpleNamespace(
            MAX_CORE_MEMORY_CHARS=MAX_CORE_MEMORY_CHARS,
            memory_store=self.memory,
            temporary_sessions=SimpleNamespace(session_id=None),
            console_runtime=SimpleNamespace(store=lambda: self.store),
        )
        app = FastAPI()
        console_web.attach(app, self.backend)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_core_memory_defaults_to_local_and_scopes_remain_independent(self):
        path = "/console/api/core-memory"
        self.memory.set_core_memory("本地初稿")
        self.assertEqual(self.client.get(path).json()["content"], "本地初稿")
        self.assertEqual(self.client.get(path, params={"scope": "takeover"}).json()["content"],
                         self.memory.get_core_memory("takeover"))
        remote = self.client.put(path, params={"scope": "takeover"}, json={"content": "  远端资料🌙  "})
        self.assertEqual(remote.status_code, 200, remote.text)
        saved = remote.json()
        self.assertEqual((saved["scope"], saved["content"], saved["chars"]), ("takeover", "远端资料🌙", 5))
        self.assertEqual(saved["max_chars"], MAX_CORE_MEMORY_CHARS)
        self.assertEqual(self.client.put(path, json={"content": "本地修订"}).json()["scope"], "local")
        self.assertEqual(self.memory.get_core_memory(), "本地修订")
        self.assertEqual(self.client.get(path + "?scope=takeover").json()["content"], "远端资料🌙")
        self.assertEqual(self.client.put(path + "?scope=takeover", json={"content": ""}).json()["content"], "")
        self.assertEqual(self.memory.get_core_memory("local"), "本地修订")

    def test_core_memory_validates_scope_quota_and_session(self):
        path = "/console/api/core-memory"
        self.memory.set_core_memory("保留原文")
        self.assertEqual(self.client.put(path + "?scope=other", json={"content": "new"}).status_code, 422)
        self.assertEqual(self.client.put(path, json={"content": "字" * (MAX_CORE_MEMORY_CHARS + 1)}).status_code, 422)
        self.assertEqual(self.memory.get_core_memory(), "保留原文")
        self.backend.temporary_sessions.session_id = "private"
        self.assertEqual(self.client.get(path + "?scope=takeover").status_code, 409)
        self.assertEqual(self.client.put(path, json={"content": "new"}).status_code, 409)

    def test_html_archive_preserves_plain_text_and_download_formats(self):
        title = '手账 </title> & "引号"'
        cid = self.store.create(title)["id"]
        question = "正文</p><img> & 数学 2 < 3\n\n第二段"
        answer = "代码\n    <b>按原样保留</b>"
        model = '模型 <custom-tag> & "A"'
        self.store.append_turn(cid, "request-1", question, answer, model)
        path = f"/console/api/conversations/{cid}/export"
        download = self.client.get(path, params={"format": "html"})
        self.assertEqual(download.status_code, 200, download.text)
        self.assertEqual(download.headers["content-type"], "text/html; charset=utf-8")
        self.assertIn('attachment; filename="glossa-conversation.html"', download.headers["content-disposition"])
        reader = ArchiveReader()
        reader.feed(download.text)
        tags = [tag for tag, _ in reader.tags]
        self.assertEqual(tags.count("article"), 2)
        self.assertTrue({"html", "style", "title", "h1", "time"} <= set(tags))
        self.assertFalse({"script", "link", "img", "b", "custom-tag"} & set(tags))
        self.assertFalse(any("src" in attrs or "href" in attrs for _, attrs in reader.tags))
        for value in (title, question, answer, model):
            self.assertIn(value, reader.text)
        expected = self.store.export(cid).encode()
        for query in ({}, {"format": "markdown"}):
            response = self.client.get(path, params=query)
            self.assertEqual(response.content, expected)
            self.assertIn("glossa-conversation.md", response.headers["content-disposition"])
        response = self.client.get(path, params={"format": "json"})
        self.assertIn("glossa-conversation.json", response.headers["content-disposition"])
        self.assertEqual(response.json()["title"], title)
        self.assertEqual([row["content"] for row in response.json()["messages"]], [question, answer])

    def test_html_archive_includes_older_messages_and_empty_conversations(self):
        path = "/console/api/conversations/desktop/export?format=html"
        self.assertIn("还没有消息", self.client.get(path).text)
        for n in range(29):
            self.store.append_turn("desktop", str(n), f"问题 {n:02}", f"回答 {n:02}")
        reader = ArchiveReader()
        reader.feed(self.client.get(path).text)
        self.assertEqual(sum(tag == "article" for tag, _ in reader.tags), 58)
        self.assertLess(reader.text.index("问题 00"), reader.text.index("回答 28"))
        self.assertEqual(self.client.get("/console/api/conversations/absent/export?format=html").status_code, 404)


if __name__ == "__main__":
    unittest.main()
