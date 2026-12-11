from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
from collections import deque
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import main
from api_auth import api_headers
from cancellation import RequestCancelled
from console_store import ConsoleStore
from conversation_context import ConversationContext
from memory_store import MemoryStore
from model_router import ModelOutput, collect_ollama_stream
from temporary_session import TemporarySessions, clear_marker
from usage_tracking import configure_sink, report_metrics, usage_call, usage_scope


class ConsoleStoreTests(unittest.TestCase):
    def test_legacy_usage_keeps_unknown_reasoning_and_rates_use_paired_samples(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            with closing(sqlite3.connect(root / "console.sqlite3")) as db, db:
                db.execute("""CREATE TABLE usage (id TEXT PRIMARY KEY, conversation_id TEXT, request_id TEXT,
                    model TEXT, purpose TEXT, created_at TEXT, input_tokens INTEGER, output_tokens INTEGER,
                    eval_duration INTEGER, total_duration INTEGER, status TEXT)""")
                db.execute("""INSERT INTO usage VALUES
                    ('old','A',NULL,'m','chat','2026-12-01',17,20,NULL,4000000000,'measured')""")
            store = ConsoleStore(root)
            historical = store.usage("A")["models"][0]
            self.assertIsNone(historical["reasoning_tokens"])
            self.assertIsNone(historical["generation_tokens_per_sec"])
            self.assertEqual(historical["total_tokens_per_sec"], 5)
            sample = dict(model="m", conversation_id="A", purpose="chat", created_at="2026-12-02",
                          input_tokens=10, output_tokens=40, eval_duration=1_000_000_000,
                          first_text_duration=500_000_000, total_duration=2_000_000_000, status="measured")
            store.add_usage(dict(sample, id="new", reasoning_tokens=12))
            store.add_usage(dict(sample, id="zero", reasoning_tokens=0))
            store.add_usage(dict(sample, id="failed", output_tokens=100, status="failed"))
            store.add_usage(dict(sample, id="other", conversation_id="B", reasoning_tokens=35))
            usage = ConsoleStore(root).usage("A")
            self.assertEqual(usage["total"]["output_tokens"], 200)
            for row in (usage["total"], usage["models"][0], usage["groups"][0]):
                self.assertEqual((row["reasoning_tokens"], row["reasoning_calls"], row["calls"]), (12, 2, 4))
            for row in (usage["models"][0], usage["groups"][0]):
                self.assertEqual(row["generation_tokens_per_sec"], 40)
                self.assertEqual(row["total_tokens_per_sec"], 12.5)
                self.assertEqual(row["avg_first_text_ms"], 500)
            self.assertIsNone(usage["recent"][-1]["first_text_duration"])

    def test_migration_is_idempotent_backs_up_and_keeps_archive_separate(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            history = [{"role": "user", "content": "旧问题"}, {"role": "assistant", "content": "旧回答"}]
            text = "\n".join(json.dumps(row, ensure_ascii=False) for row in history)
            (root / "chat_history.jsonl").write_text(text, encoding="utf-8")
            store = ConsoleStore(root)
            self.assertEqual(len(store.messages("desktop")["items"]), 2)
            self.assertEqual((root / "chat_history.jsonl").read_text(encoding="utf-8"), text)
            self.assertTrue(list((root / "backups").glob("*/chat_history.jsonl")))
            store.save_context("desktop", [])
            restarted = ConsoleStore(root)
            self.assertEqual(restarted.get("desktop")["context"], [])
            self.assertEqual(len(restarted.messages("desktop")["items"]), 2)

    def test_daily_chart_uses_latest_14_active_days_but_totals_cover_all_45(self):
        with tempfile.TemporaryDirectory() as raw:
            store = ConsoleStore(Path(raw))
            dates = [(date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(45)]
            for i, day in enumerate(dates, 1):
                store.add_usage(dict(id=str(i), created_at=day, model="m", purpose="chat",
                                     input_tokens=i, output_tokens=1, status="ok"))
            usage = store.usage()
            self.assertEqual([row["date"] for row in usage["daily"]], dates[31:])
            self.assertEqual(usage["total"]["calls"], 45)
            self.assertEqual(usage["total"]["input_tokens"], sum(range(1, 46)))

    def test_search_is_literal_and_turns_are_deduplicated(self):
        with tempfile.TemporaryDirectory() as raw:
            store = ConsoleStore(Path(raw))
            for _ in range(2):
                store.append_turn("desktop", "same-request", "100% _完成", "<script>不能执行</script>")
            self.assertEqual(len(store.messages("desktop")["items"]), 2)
            self.assertEqual(len(store.search("%")["items"]), 1)
            self.assertEqual(len(store.search("_完成")["items"]), 1)
            self.assertIn("100% _完成", store.export("desktop"))


class ConsoleApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        for name, value in (
            ("memory_store", MemoryStore(Path(self.temp.name))),
            ("history", deque()), ("conversation_context", ConversationContext()),
            ("temporary_sessions", TemporarySessions()), ("current_mode", "normal"),
        ):
            p = patch.object(main, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.client = TestClient(main.app, base_url="http://127.0.0.1:8765")
        self.addCleanup(self.client.close)
        self.addCleanup(clear_marker)
        self.headers = api_headers(main.API_TOKEN)

    def login(self):
        response = self.client.get("/console")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(main.API_TOKEN, response.text)
        self.assertIn("HttpOnly", response.headers["set-cookie"])
        self.assertIn("SameSite=strict", response.headers["set-cookie"])
        return response

    def create(self, title):
        response = self.client.post("/console/api/conversations", json={"title": title})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["id"]

    def chat(self, cid, text):
        def output(user_message, mode, **kwargs):
            return ModelOutput(text="已收到这段对话的内容：" + main._ORIGINAL_REQUEST.get(), model_name="mock-model", provider="ollama")
        with patch.object(main, "handle_desktop_tool", return_value=None), patch.object(main, "generate_model_response", side_effect=output):
            return self.client.post("/chat", headers=self.headers, json={"conversation_id": cid, "message": text}).json()

    def test_browser_session_cannot_bypass_origin_or_host_checks(self):
        self.assertEqual(self.client.get("/console/api/bootstrap").status_code, 401)
        self.login()
        self.assertEqual(self.client.get("/console/api/bootstrap").status_code, 200)
        self.assertEqual(self.client.post("/console/api/conversations", json={}, headers={"Origin": "https://unrelated.example"}).status_code, 403)
        self.assertEqual(self.client.get("/console", headers={"Host": "unrelated.example:8765"}).status_code, 403)
        self.assertEqual(self.client.get("/console", headers={"Sec-Fetch-Site": "cross-site"}).status_code, 403)
        self.assertEqual(self.client.get("/reset").status_code, 401)

    def test_conversations_keep_context_independent_and_share_memory(self):
        self.login()
        a, b = self.create("小说"), self.create("程序")
        main.memory_store.set_summary("共同的长期记忆")
        self.assertTrue(self.chat(a, "只属于小说的内容")["ok"])
        self.assertTrue(self.chat(b, "只属于程序的内容")["ok"])
        store = main.console_runtime.store()
        self.assertNotIn("程序", json.dumps(store.get(a)["context"], ensure_ascii=False))
        self.assertNotIn("小说", json.dumps(store.get(b)["context"], ensure_ascii=False))
        self.assertEqual(list(main.history), [])
        self.assertEqual(self.client.get("/memory").json()["summary"], "共同的长期记忆")
        self.assertEqual(len(self.client.get(f"/console/api/conversations/{a}/messages").json()["items"]), 2)
        self.assertEqual(self.client.get("/console/api/search", params={"q": "只属于小说"}).json()["items"][0]["conversation_id"], a)

    def test_two_simultaneous_conversations_do_not_share_request_context(self):
        self.login()
        a, b = self.create("A"), self.create("B")
        self.chat(a, "A专属")
        self.chat(b, "B专属")
        barrier = threading.Barrier(2)
        snapshots, results, errors = {}, {}, []
        def generate(text, mode, **kwargs):
            barrier.wait(timeout=5)
            snapshots[main._ORIGINAL_REQUEST.get()] = json.dumps(list(main._current_history()), ensure_ascii=False)
            return ModelOutput(text="独立上下文验证完成。", model_name="mock-model")
        def send(cid, text):
            try:
                results[text] = self.client.post("/chat", headers=self.headers, json={"conversation_id": cid, "message": text}).json()
            except Exception as exc:
                errors.append(exc)
        with patch.object(main, "handle_desktop_tool", return_value=None), patch.object(main, "generate_model_response", side_effect=generate):
            threads = [threading.Thread(target=send, args=(a, "A继续")), threading.Thread(target=send, args=(b, "B继续"))]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
        self.assertFalse(errors)
        self.assertTrue(all(row["ok"] for row in results.values()))
        self.assertIn("A专属", snapshots["A继续"])
        self.assertNotIn("B专属", snapshots["A继续"])
        self.assertIn("B专属", snapshots["B继续"])
        self.assertNotIn("A专属", snapshots["B继续"])

    def test_activate_archive_restore_export_and_reload(self):
        self.login()
        cid = self.create("会话生命周期")
        self.chat(cid, "需要保存与恢复")
        response = self.client.post(f"/console/api/conversations/{cid}/activate")
        self.assertEqual(response.status_code, 200)
        self.assertIn("需要保存与恢复", json.dumps(list(main.history), ensure_ascii=False))
        self.assertEqual(self.client.patch(f"/console/api/conversations/{cid}", json={"archived": True}).status_code, 409)
        self.client.post("/console/api/conversations/desktop/activate")
        self.assertEqual(self.client.patch(f"/console/api/conversations/{cid}", json={"archived": True}).status_code, 200)
        self.assertEqual(self.client.get("/console/api/conversations", params={"archived": True}).json()["items"][0]["id"], cid)
        self.assertEqual(self.client.patch(f"/console/api/conversations/{cid}", json={"archived": False}).status_code, 200)
        self.assertIn("需要保存与恢复", self.client.get(f"/console/api/conversations/{cid}/export").text)
        restarted = ConsoleStore(Path(self.temp.name))
        self.assertEqual(len(restarted.get(cid)["context"]), 2)

    def test_temporary_session_never_persists_console_chat_or_usage(self):
        self.login()
        store = main.console_runtime.store()
        before = store.usage()["total"]["calls"]
        session = self.client.post("/session/temporary", headers=self.headers).json()["session_id"]
        self.assertEqual(self.client.get("/console/api/bootstrap").status_code, 409)
        with usage_scope(private=True), usage_call("private-model"):
            report_metrics({"prompt_eval_count": 10, "eval_count": 20})
        self.assertEqual(store.usage()["total"]["calls"], before)
        with patch.object(main, "handle_desktop_tool", return_value=None), patch.object(main, "generate_model_response", return_value=ModelOutput(text="临时回答")):
            body = self.client.post("/chat", headers=self.headers, json={"message": "临时内容", "session_id": session}).json()
        self.assertTrue(body["ok"])
        self.assertEqual(store.search("临时内容")["items"], [])
        self.client.post("/session/exit", headers=self.headers)

    def test_usage_records_all_calls_and_missing_metrics_remain_unknown(self):
        self.login()
        cid = self.create("统计")
        with usage_scope(cid, "request-one"):
            with usage_call("model"):
                report_metrics({"prompt_eval_count": 123, "eval_count": 45, "eval_duration": 1000000000})
            with usage_call("model"):
                pass
        with usage_call("model", "memory"):
            report_metrics({"prompt_eval_count": 10, "eval_count": 2})
        total = self.client.get("/console/api/usage").json()["total"]
        self.assertEqual((total["calls"], total["input_tokens"], total["output_tokens"], total["incomplete_calls"]), (3, 133, 47, 1))
        selected = self.client.get("/console/api/usage", params={"conversation_id": cid}).json()
        self.assertEqual(selected["total"]["calls"], 2)
        self.assertIsNone(selected["recent"][0]["input_tokens"])

    def test_disabled_memory_does_not_feed_summary_queue(self):
        self.login()
        cid = self.create("不提取记忆")
        self.client.patch(f"/console/api/conversations/{cid}", json={"memory_enabled": False})
        with patch.object(main, "trim_stored_history", return_value=[{"role": "user", "content": "不应进入记忆"}]), patch.object(main.memory_store, "append_pending") as pending:
            self.chat(cid, "保存记录，但不要贡献长期记忆")
        pending.assert_not_called()
        self.assertEqual(len(main.console_runtime.store().messages(cid)["items"]), 2)

    def test_desktop_reset_preserves_context_and_disabled_memory(self):
        self.login()
        cid = self.create("不参与记忆的桌面对话")
        self.chat(cid, "原对话应该可以继续")
        self.client.post(f"/console/api/conversations/{cid}/activate")
        self.client.patch(f"/console/api/conversations/{cid}", json={"memory_enabled": False})
        with patch.object(main.memory_store, "append_pending") as pending:
            result = self.client.post("/reset", headers=self.headers)
        self.assertEqual(result.status_code, 200)
        pending.assert_not_called()
        self.assertNotEqual(main.console_runtime.store().active_id(), cid)
        self.client.post(f"/console/api/conversations/{cid}/activate")
        self.assertIn("原对话应该可以继续", json.dumps(list(main.history), ensure_ascii=False))

    def test_desktop_stream_reset_creates_new_active_conversation(self):
        self.login()
        store = main.console_runtime.store()
        old = store.active_id()
        self.chat(old, "原对话独有的上下文")
        main.memory_store.set_summary("不同对话共享的长期记忆")
        before = store.get(old)["context"]
        with patch.object(main, "generate_model_response") as generate:
            response = self.client.post("/chat/stream", headers=self.headers, json={"message": "重置对话", "reset": True, "request_id": "desktop-new-dialogue"})
        generate.assert_not_called()
        result = [json.loads(line) for line in response.text.splitlines()][-1]["result"]
        self.assertTrue(result["new_conversation"])
        new = result["conversation_id"]
        self.assertNotEqual(old, new)
        self.assertEqual(store.active_id(), new)
        self.assertEqual(result["previous_conversation_id"], old)
        self.assertEqual(store.get(old)["context"], before)
        self.assertEqual(len(store.messages(old)["items"]), 2)
        self.assertEqual(store.messages(new)["items"], [])
        self.assertEqual(list(main.history), [])
        self.chat(new, "新对话第一轮")
        self.assertNotIn("原对话独有", json.dumps(store.get(new)["context"], ensure_ascii=False))
        self.assertEqual(main.memory_store.get_summary(), "不同对话共享的长期记忆")
        self.assertEqual(self.client.get("/session", headers=self.headers).json()["conversation_id"], new)

    def test_new_dialogue_conflict_does_not_create_or_clear_records(self):
        from cancellation import register_request, finish_request
        self.login()
        store = main.console_runtime.store()
        old = store.active_id()
        self.chat(old, "保留的上下文")
        before = store.get(old)["context"]
        other = register_request("another-active-request")
        try:
            response = self.client.post("/chat/stream", headers=self.headers, json={"reset": True, "request_id": "conflicting-new-dialogue"})
        finally:
            finish_request(other, completed_normally=False)
        result = [json.loads(line) for line in response.text.splitlines()][-1]["result"]
        self.assertFalse(result["ok"])
        self.assertEqual(store.active_id(), old)
        self.assertEqual(store.get(old)["context"], before)
        self.assertEqual(len(store.list()), 1)

    def test_private_stream_reset_never_creates_saved_conversation(self):
        self.login()
        store = main.console_runtime.store()
        before = (store.active_id(), len(store.list()), store.usage()["total"]["calls"])
        sid = self.client.post("/session/temporary", headers=self.headers).json()["session_id"]
        response = self.client.post("/chat/stream", headers=self.headers, json={"reset": True, "session_id": sid})
        result = [json.loads(line) for line in response.text.splitlines()][-1]["result"]
        self.assertTrue(result["ok"])
        self.assertFalse(result["new_conversation"])
        self.assertEqual(before, (store.active_id(), len(store.list()), store.usage()["total"]["calls"]))
        self.client.post("/session/exit", headers=self.headers)

    def test_public_assets_whitelist_serves_tokens_and_webp_and_blocks_traversal(self):
        self.assertEqual(self.client.get("/console/assets/tokens.css").status_code, 200)
        self.assertIn("--paper:", self.client.get("/console/assets/tokens.css").text)
        math = self.client.get("/console/assets/katex.min.js")
        self.assertEqual(math.status_code, 200)
        self.assertIn("javascript", math.headers["content-type"])
        css = self.client.get("/console/assets/katex.min.css")
        self.assertEqual(css.status_code, 200)
        self.assertIn("KaTeX_Math-Italic.woff2", css.text)
        font = self.client.get("/console/assets/fonts/KaTeX_Math-Italic.woff2")
        self.assertEqual(font.status_code, 200)
        self.assertEqual(font.content[:4], b"wOF2")
        webp = self.client.get("/console/assets/img/glossa_idle.webp")
        self.assertEqual(webp.status_code, 200)
        self.assertEqual(webp.headers["content-type"], "image/webp")
        self.assertIn(self.client.get("/console/assets/../../main.py").status_code, {401, 404})
        self.assertIn(self.client.get("/console/assets/..%2Fmain.py").status_code, {401, 404})
        self.assertIn(self.client.get("/console/assets/img/unknown.webp").status_code, {401, 404})

    def test_usage_daily_aggregation_and_status_metadata(self):
        self.login()
        cid = self.create("按日统计")
        with usage_scope(cid, "req-daily"):
            with usage_call("qwen-daily"):
                report_metrics({"prompt_eval_count": 50, "eval_count": 25, "eval_duration": 500000000})
        usage = self.client.get("/console/api/usage").json()
        self.assertIn("daily", usage)
        self.assertTrue(len(usage["daily"]) >= 1)
        self.assertEqual(usage["daily"][-1]["input_tokens"], 50)
        self.assertEqual(usage["daily"][-1]["output_tokens"], 25)
        status = self.client.get("/console/api/status").json()
        self.assertIn("mode", status)
        self.assertIn("normal_model", status)
        self.assertIn("serious_model", status)


class UsageStreamTests(unittest.TestCase):
    def test_exception_classification_preserves_partial_counts_and_wall_time(self):
        rows = []
        with patch("usage_tracking._sink", rows.append):
            for exc in (RequestCancelled("r"), OSError("local HTTP error")):
                with self.assertRaises(type(exc)), usage_call("qwen"):
                    report_metrics({"prompt_eval_count": 29})
                    raise exc
        self.assertEqual([row["status"] for row in rows], ["cancelled", "failed"])
        for row in rows:
            self.assertEqual(row["input_tokens"], 29)
            self.assertIsNone(row["output_tokens"])
            self.assertIsNone(row["eval_duration"])
            self.assertGreater(row["total_duration"], 0)

    def test_final_stream_counts_are_captured_without_retaining_thinking(self):
        rows = []
        configure_sink(rows.append)
        self.addCleanup(lambda: configure_sink(lambda row: main.console_runtime.store().add_usage(row)))
        class Response:
            def iter_lines(self, **kwargs):
                yield json.dumps({"message": {"content": "正文", "thinking": "不应存储的思考"}})
                yield json.dumps({"done": True, "prompt_eval_count": 31, "eval_count": 17})
            def close(self):
                pass
        with usage_scope("conversation", "request"), usage_call("model"):
            result = collect_ollama_stream(Response())
        self.assertEqual(result.content, "正文")
        self.assertEqual(rows[0]["input_tokens"], 31)
        self.assertEqual(rows[0]["output_tokens"], 17)
        self.assertNotIn("思考", json.dumps(rows, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
