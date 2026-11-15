from __future__ import annotations

import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from turn_store import (
    MAX_ASSISTANT_TEXT_CHARS,
    MAX_EVIDENCE_ITEMS,
    MAX_JSONL_LINE_CHARS,
    MAX_USER_TEXT_CHARS,
    MAX_WORKSPACE_CONTENT_CHARS,
    MAX_WORKSPACE_PATHS,
    TurnStore,
)


class TurnStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temporary.name)
        self.store = TurnStore(self.data_dir)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_round_trip_keeps_metadata_but_never_evidence_bodies(self) -> None:
        record = self.store.append_turn(
            timestamp="2026-08-03T10:20:30.456+08:00",
            request_id="request-1",
            user_text="请分析这些来源。",
            assistant_text="分析完成。",
            mode="serious",
            model="qwen3:32b",
            latency_ms=1234.9,
            workspace={
                "kind": "document",
                "title": "example.py",
                "language": "python",
                "saved": True,
                "relative_path": "project/example.py",
                "saved_path": r"C:\Workspace\project\example.py",
                "content": "WORKSPACE_BODY_SENTINEL",
                7: "ignored non-string key",
            },
            evidence=(
                item
                for item in (
                    {
                        "kind": "attachment",
                        "name": "notes.txt",
                        "path": r"C:\Documents\notes.txt",
                        "size_bytes": 321,
                        "content": "ATTACHMENT_BODY_SENTINEL",
                        "context": "ATTACHMENT_CONTEXT_SENTINEL",
                    },
                    {
                        "kind": "screen",
                        "application": "editor.exe",
                        "window_title": "Editor",
                        "screen_count": 1,
                        "ocr_text": "SCREEN_BODY_SENTINEL",
                    },
                    {
                        "kind": "web",
                        "title": "Documentation",
                        "url": (
                            "https://alice:password@example.com/guide"
                            "?token=top-secret&lang=zh#private-fragment"
                        ),
                        "body": "WEB_BODY_SENTINEL",
                    },
                    {
                        "kind": "file",
                        "path": r"C:\Source\settings.json",
                        "text": "FILE_BODY_SENTINEL",
                        None: "ignored non-string key",
                    },
                )
            ),
        )

        self.assertEqual(record["request_id"], "request-1")
        self.assertEqual(record["mode"], "serious")
        self.assertEqual(record["model"], "qwen3:32b")
        self.assertEqual(record["latency_ms"], 1234)
        self.assertEqual(record["workspace"]["language"], "python")
        self.assertTrue(record["workspace"]["saved"])
        self.assertEqual(len(record["evidence"]), 4)
        self.assertTrue(record["privacy"]["evidence_bodies_omitted"])

        web_url = record["evidence"][2]["url"]
        parsed = urlsplit(web_url)
        self.assertEqual(parsed.hostname, "example.com")
        self.assertIsNone(parsed.username)
        self.assertEqual(parsed.fragment, "")
        query = parse_qs(parsed.query)
        self.assertEqual(query["lang"], ["zh"])
        self.assertNotEqual(query["token"], ["top-secret"])

        disk_text = self.store.path.read_text(encoding="utf-8")
        for forbidden in (
            "WORKSPACE_BODY_SENTINEL",
            "ATTACHMENT_BODY_SENTINEL",
            "ATTACHMENT_CONTEXT_SENTINEL",
            "SCREEN_BODY_SENTINEL",
            "WEB_BODY_SENTINEL",
            "FILE_BODY_SENTINEL",
            "alice",
            "password",
            "top-secret",
            "private-fragment",
        ):
            self.assertNotIn(forbidden, disk_text)
        for forbidden_key in ("content", "context", "ocr_text", "body", "text"):
            self.assertNotIn(f'"{forbidden_key}":', disk_text)

        loaded = self.store.list_turns()
        self.assertEqual(loaded, [record])

    def test_code_workspace_content_is_replayable_and_redacted(self) -> None:
        secret = "sk-proj-abcdefghijklmnop"
        source = (
            "def greet():\n"
            "    return \"hello\"\n"
            "\n"
            f"api_key = {secret}\n"
        )
        record = self.store.append_turn(
            request_id="code-replay",
            user_text="生成代码",
            assistant_text="代码已生成。",
            workspace={
                "kind": "code",
                "title": "hello.py",
                "language": "python",
                "relative_path": "src/hello.py",
                "content": source,
                "body": "WORKSPACE_BODY_MUST_NOT_PERSIST",
                "tool_output": "TOOL_OUTPUT_MUST_NOT_PERSIST",
            },
        )

        expected = source.replace(secret, "[敏感值已省略]")
        self.assertEqual(record["workspace"]["content"], expected)
        self.assertFalse(record["workspace"]["content_truncated"])
        self.assertFalse(record["truncated"]["workspace"])
        self.assertTrue(record["privacy"]["sensitive_text_redacted"])
        self.assertTrue(record["privacy"]["evidence_bodies_omitted"])
        self.assertNotIn("body", record["workspace"])
        self.assertNotIn("tool_output", record["workspace"])

        loaded = self.store.get_turn("code-replay")
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded["workspace"]["content"], expected)
        self.assertEqual(loaded["workspace"]["relative_path"], "src/hello.py")
        raw = self.store.path.read_text(encoding="utf-8")
        self.assertNotIn(secret, raw)
        self.assertNotIn("WORKSPACE_BODY_MUST_NOT_PERSIST", raw)
        self.assertNotIn("TOOL_OUTPUT_MUST_NOT_PERSIST", raw)

    def test_code_workspace_content_limit_survives_reload(self) -> None:
        source = "print('safe')\n" * (MAX_WORKSPACE_CONTENT_CHARS // 14 + 100)
        record = self.store.append_turn(
            request_id="code-limit",
            user_text="生成长代码",
            assistant_text="完成。",
            workspace={"kind": "code", "content": source},
        )

        self.assertEqual(
            len(record["workspace"]["content"]),
            MAX_WORKSPACE_CONTENT_CHARS,
        )
        self.assertTrue(record["workspace"]["content_truncated"])
        self.assertTrue(record["truncated"]["workspace"])
        loaded = self.store.get_turn("code-limit")
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertTrue(loaded["workspace"]["content_truncated"])
        self.assertTrue(loaded["truncated"]["workspace"])

    def test_conversation_text_is_redacted_before_it_reaches_disk(self) -> None:
        url_secret = "short-ledger-session"
        record = self.store.append_turn(
            request_id="request-private",
            user_text="请检查配置：\napi_key = sk-proj-abcdefghijklmnop",
            assistant_text=(
                "密码: hunter2\n"
                f"来源 https://example.test/callback?view=ok&session={url_secret}"
            ),
        )

        raw = self.store.path.read_text(encoding="utf-8")
        self.assertNotIn("sk-proj-abcdefghijklmnop", raw)
        self.assertNotIn("hunter2", raw)
        self.assertNotIn(url_secret, raw)
        self.assertIn("view=ok", raw)
        self.assertTrue(record["privacy"]["sensitive_text_redacted"])

    def test_url_path_tokens_are_redacted_before_persistence(self) -> None:
        secret = "sk-proj-abcdefghijklmnop"
        record = self.store.append_turn(
            request_id="url-secret",
            user_text="检查链接",
            assistant_text="完成。",
            evidence=[
                {
                    "kind": "web_fetch",
                    "url": f"https://example.com/reset/{secret}/finish",
                }
            ],
        )

        stored_url = record["evidence"][0]["url"]
        self.assertNotIn(secret, stored_url)
        self.assertNotIn(secret, self.store.path.read_text(encoding="utf-8"))
        self.assertTrue(record["privacy"]["sensitive_text_redacted"])

    def test_oversized_allowed_record_is_fitted_before_write_and_remains_readable(self) -> None:
        evidence = [
            {
                "kind": "web_search",
                "name": "来源说明。" * 250,
                "title": "检索结果。" * 250,
                "label": f"来源 {index} " + ("摘要。" * 250),
                "query": "检索条件。" * 250,
                "application": "浏览器窗口。" * 250,
                "status": "来源状态。" * 250,
                "source_id": "来源编号。" * 250,
            }
            for index in range(MAX_EVIDENCE_ITEMS)
        ]
        record = self.store.append_turn(
            request_id="large-record",
            user_text="U. " * 4000,
            assistant_text="A. " * 8000,
            workspace={"kind": "code", "content": "# code line\n" * 6000},
            evidence=evidence,
        )

        line = self.store.path.read_text(encoding="utf-8").strip()
        self.assertLessEqual(len(line), MAX_JSONL_LINE_CHARS)
        self.assertTrue(record["record_truncated"])
        self.assertTrue(record["truncated"]["record"])
        loaded = self.store.list_turns()
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["request_id"], "large-record")
        self.assertTrue(loaded[0]["record_truncated"])

    def test_locations_are_structured_and_can_be_cleared_selectively(self) -> None:
        self.store.append_turn(
            request_id="one",
            user_text="first",
            assistant_text="done",
            workspace={"saved_path": r"C:\Workspace\one.txt"},
            evidence=[
                {"kind": "web", "title": "source one", "url": "https://example.com/one"},
                {"kind": "file", "path": r"C:\Evidence\one.txt"},
            ],
        )
        self.store.append_turn(
            request_id="two",
            user_text="second",
            assistant_text="done",
            workspace={"saved_paths": [r"C:\Workspace\two.txt"]},
            evidence=[{"kind": "web", "url": "https://example.com/two"}],
        )

        self.assertEqual(self.store.clear_locations("one"), 1)
        first = self.store.get_turn("one")
        second = self.store.get_turn("two")
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        assert first is not None and second is not None
        self.assertTrue(first["locations_cleared"])
        self.assertNotIn("saved_path", first["workspace"])
        self.assertNotIn("url", first["evidence"][0])
        self.assertNotIn("path", first["evidence"][1])
        self.assertEqual(first["evidence"][0]["title"], "source one")
        self.assertIn("saved_paths", second["workspace"])
        self.assertIn("url", second["evidence"][0])

        self.assertEqual(self.store.clear_locations(), 1)
        self.assertEqual(self.store.clear_locations(), 0)
        second = self.store.get_turn("two")
        assert second is not None
        self.assertTrue(second["locations_cleared"])
        self.assertNotIn("saved_paths", second["workspace"])
        self.assertNotIn("url", second["evidence"][0])

    def test_malformed_jsonl_rows_are_ignored_and_cleaned_on_next_write(self) -> None:
        self.store.append_turn(
            request_id="valid-one",
            user_text="hello",
            assistant_text="world",
        )
        valid_line = self.store.path.read_bytes()
        self.store.path.write_bytes(
            b"not json\n"
            + b"\xff\xfe\n"
            + b"[]\n"
            + b'{"request_id":"missing-timestamp"}\n'
            + valid_line
        )

        self.assertEqual(
            [row["request_id"] for row in self.store.list_turns()],
            ["valid-one"],
        )
        self.store.append_turn(
            request_id="valid-two",
            user_text="next",
            assistant_text="reply",
        )

        lines = self.store.path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(
            [json.loads(line)["request_id"] for line in lines],
            ["valid-one", "valid-two"],
        )

    def test_limits_are_enforced_and_reported(self) -> None:
        long_user = "用户内容。" * (MAX_USER_TEXT_CHARS // 5 + 100)
        long_assistant = "助手内容。" * (MAX_ASSISTANT_TEXT_CHARS // 5 + 100)
        paths = [rf"C:\Workspace\file-{index}.txt" for index in range(MAX_WORKSPACE_PATHS + 3)]
        evidence = (
            {"kind": "file", "name": f"file-{index}.txt"}
            for index in range(MAX_EVIDENCE_ITEMS + 3)
        )

        record = self.store.append_turn(
            request_id="limited",
            user_text=long_user,
            assistant_text=long_assistant,
            mode="认真模式" * 20,
            model="本地模型" * 100,
            latency_ms=10**20,
            workspace={"saved_paths": paths},
            evidence=evidence,
        )

        self.assertEqual(len(record["user_text"]), MAX_USER_TEXT_CHARS)
        self.assertEqual(len(record["assistant_text"]), MAX_ASSISTANT_TEXT_CHARS)
        self.assertEqual(len(record["workspace"]["saved_paths"]), MAX_WORKSPACE_PATHS)
        self.assertEqual(len(record["evidence"]), MAX_EVIDENCE_ITEMS)
        self.assertTrue(record["truncated"]["user_text"])
        self.assertTrue(record["truncated"]["assistant_text"])
        self.assertTrue(record["truncated"]["mode"])
        self.assertTrue(record["truncated"]["model"])
        self.assertTrue(record["truncated"]["workspace"])
        self.assertTrue(record["truncated"]["evidence"])
        self.assertLess(record["latency_ms"], 10**20)

    def test_concurrent_appends_are_valid_unique_and_bounded(self) -> None:
        store = TurnStore(self.data_dir, max_turns=40)

        def append(index: int) -> None:
            store.append_turn(
                request_id=f"request-{index}",
                user_text=f"user {index}",
                assistant_text=f"assistant {index}",
            )

        with ThreadPoolExecutor(max_workers=12) as executor:
            list(executor.map(append, range(64)))

        rows = store.list_turns()
        self.assertEqual(len(rows), 40)
        self.assertEqual(len({row["request_id"] for row in rows}), 40)
        raw_lines = store.path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(raw_lines), 40)
        for line in raw_lines:
            self.assertIsInstance(json.loads(line), dict)

    def test_cursor_pages_cover_entire_ledger_without_overlap(self) -> None:
        for index in range(73):
            self.store.append_turn(
                timestamp=f"2026-08-03T10:{index // 60:02d}:{index % 60:02d}+08:00",
                request_id=f"request-{index}",
                user_text=f"user {index}",
                assistant_text=f"assistant {index}",
                evidence=(
                    [{"kind": "file", "path": f"C:/docs/{index}.txt"}]
                    if index % 3 == 0
                    else []
                ),
            )

        loaded: list[str] = []
        cursor = None
        page_sizes: list[int] = []
        while True:
            page = self.store.list_turn_page(limit=17, before=cursor)
            page_sizes.append(len(page["turns"]))
            loaded = [row["request_id"] for row in page["turns"]] + loaded
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]

        self.assertEqual(loaded, [f"request-{index}" for index in range(73)])
        self.assertEqual(page_sizes, [17, 17, 17, 17, 5])
        self.assertEqual(len(loaded), len(set(loaded)))

        evidence_loaded: list[str] = []
        cursor = None
        while True:
            page = self.store.list_turn_page(
                limit=7,
                before=cursor,
                evidence_only=True,
            )
            evidence_loaded = [row["request_id"] for row in page["turns"]] + evidence_loaded
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]
        self.assertEqual(evidence_loaded, [f"request-{index}" for index in range(0, 73, 3)])

        invalid = self.store.list_turn_page(limit=10, before="not-a-valid-cursor")
        self.assertFalse(invalid["cursor_valid"])
        self.assertEqual(invalid["turns"], [])

    def test_get_delete_clear_and_status(self) -> None:
        generated = self.store.append_turn(
            request_id=None,
            user_text="generated id",
            assistant_text="ok",
        )
        self.assertTrue(generated["request_id"])
        self.store.append_turn(
            request_id="duplicate",
            user_text="older",
            assistant_text="first",
        )
        self.store.append_turn(
            request_id="duplicate",
            user_text="newer",
            assistant_text="second",
        )

        duplicate = self.store.get_turn("duplicate")
        assert duplicate is not None
        self.assertEqual(duplicate["user_text"], "newer")
        self.assertEqual(self.store.delete_turn("duplicate"), 2)
        self.assertEqual(self.store.delete_turn("missing"), 0)
        self.assertEqual(self.store.status()["turns_on_disk"], 1)
        self.assertEqual(Path(self.store.status()["path"]), self.store.path)

        self.store.clear()
        self.assertEqual(self.store.list_turns(), [])
        self.assertEqual(self.store.status()["turns_on_disk"], 0)


if __name__ == "__main__":
    unittest.main()
