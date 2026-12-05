import json
import re
import tempfile
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import Mock, patch

import main
from api_auth import api_headers
from cancellation import RequestCancelled, cancel_request, cancellation_scope
from console_store import ConsoleStore
from conversation_context import ConversationContext
from fastapi.testclient import TestClient
from memory_store import MemoryStore
from model_router import _ROLLING_TURN, ModelOutput, estimate_messages_tokens
from rolling_context import Checkpoint, RollingTurn
from temporary_session import TemporarySessions, clear_marker


NOTE = {"requirements": "4、6 通道，5 张图，保留 CNN.py", "done": "形状已核对", "pending": "独立示例待写"}


def select_evidence(rule, data, schema):
    data = json.loads(data)
    rows = [data["旧摘要"]["done"], data["旧摘要"]["pending"], *(body for _, body in data["新增记录"])]
    refs = {line: int(i) for row in rows for i, line in re.findall(r"^\[(\d+)\] (.+)$", row, re.M)}
    return json.dumps({"requirements": NOTE["requirements"],
                       **{k: [refs[NOTE[k]]] if NOTE[k] in refs else [] for k in ("done", "pending")}})


def message(role, text, **other):
    return {"role": role, "content": text, **other}


def history():
    return [message("user", "保留 CNN.py，使用 4、6 通道和 5 张图"),
            message("assistant", "形状已核对。独立示例待写。" + "样本记录。" * 460),
            message("user", "再检查尺寸"), message("assistant", "尺寸也已通过。")]


class RollingContextTests(unittest.TestCase):
    def test_short_and_then_rolling_history_with_updates_and_checkpoint(self):
        prior = history()
        turn = RollingTurn(Checkpoint(), prior, "继续")
        messages = [message("system", "规则"), *prior, message("user", "继续")]
        summarize = Mock(side_effect=select_evidence)
        self.assertEqual(turn.prepare(messages, 10000, estimate_messages_tokens, summarize), messages)
        summarize.assert_not_called()
        compact = turn.prepare(messages, 2200, estimate_messages_tokens, summarize)
        self.assertIn("独立示例待写", compact[-1]["content"])
        self.assertEqual(compact[1:-1], prior[-2:])
        self.assertEqual(messages[-1]["content"], "继续")
        calls = summarize.call_count
        self.assertEqual(turn.prepare(messages, 2200, estimate_messages_tokens, summarize), compact)
        self.assertEqual(summarize.call_count, calls)
        new_pair = [message("user", "继续"), message("assistant", "独立示例已写完。")]
        checkpoint = turn.checkpoint_after_commit(new_pair, len(prior) + 2)
        following = RollingTurn(checkpoint, prior + new_pair, "把图片改成七张")
        self.assertEqual(following.history, prior[-2:] + new_pair)
        # The next compaction merges the first note and the newer correction.
        next_pair = [message("user", "把图片改成七张"), message("assistant", "现在用七张。" + "记录" * 1500)]
        following = RollingTurn(checkpoint, prior + new_pair + next_pair, "继续")
        seen = []
        def update(rule, data, schema):
            seen.append(json.loads(data))
            return json.dumps({"requirements":"现在七张", "done":[], "pending":[]})
        result = following.prepare([messages[0], *following.history, messages[-1]], 2000, estimate_messages_tokens, update)
        self.assertIn(NOTE["pending"], seen[0]["旧摘要"]["pending"])
        self.assertIn("独立示例已写完", str(seen))
        self.assertIn("七张", str(result))

    def test_tool_compaction_preserves_pairs_newest_request_and_middle_evidence(self):
        turn = RollingTurn(Checkpoint(), [], "依次查三份文件")
        call = message("assistant", "", tool_calls=[{"id": "a", "function": {"name": "file_read", "arguments": {"path": "a.py"}}}])
        tool = message("tool", "开头" * 700 + "中段独有线索" + "结尾" * 700, tool_call_id="a")
        chain = [message("system", "规则"), message("user", "依次查三份文件"), call, tool]
        seen = []
        def summarize(rule, data, schema):
            seen.append(json.loads(data))
            return select_evidence(rule, data, schema)
        compact = turn.prepare(chain, 2100, estimate_messages_tokens, summarize)
        self.assertIn("中段独有线索", "".join(r[1] for batch in seen for r in batch["新增记录"]))
        self.assertIn("a.py", str(seen))
        self.assertEqual(compact[2], call)
        self.assertEqual(compact[3]["tool_call_id"], "a")
        self.assertLess(len(compact[3]["content"]), len(tool["content"]))
        last = message("user", "请重新核对，不要改文件")
        retry = turn.prepare(chain + [last], 2100, estimate_messages_tokens, Mock(side_effect=AssertionError))
        self.assertEqual(retry[-1], last)
        self.assertIn("依次查三份文件", retry[1]["content"])
        updated = {**tool, "content": "后来的实际写入 supersedes 旧内容"}
        self.assertEqual(turn.prepare(chain[:3] + [updated], 2100, estimate_messages_tokens, summarize)[-1], updated)

    def test_second_file_joins_earlier_tool_note_without_summarizing_first_again(self):
        turn = RollingTurn(Checkpoint(), [], "核对两份文件")
        chain = [message("system", "规则"), message("user", "核对两份文件")]
        def exchange(name, char):
            return [message("assistant", "", tool_calls=[{"function": {"name":"file_read","arguments":{"path":name}}}]),
                    message("tool", char * 2700)]
        chain += exchange("A.py", "甲")
        summarize = Mock(side_effect=select_evidence)
        turn.prepare(chain, 3000, estimate_messages_tokens, summarize)
        summarize.reset_mock()
        chain += exchange("B.py", "乙")
        compact = turn.prepare(chain, 3000, estimate_messages_tokens, summarize)
        data = [json.loads(call.args[1]) for call in summarize.call_args_list]
        self.assertEqual(data[0]["旧摘要"]["requirements"], NOTE["requirements"])
        self.assertEqual(data[0]["旧摘要"]["done"], "")
        self.assertNotIn("甲甲", str(data))
        self.assertIn("B.py", str(data))
        self.assertLess(estimate_messages_tokens(compact), 1800)

    def test_invalid_summary_and_cancellation_do_not_consume_source(self):
        prior = history()
        note = Checkpoint(dict(NOTE))
        turn = RollingTurn(note, prior, "继续")
        messages = [message("system", "规则"), *prior, message("user", "继续")]
        batch = Mock(side_effect=[json.dumps({"requirements":"半成品","done":[],"pending":[]}), "not JSON"])
        view = turn.prepare(messages, 1900, estimate_messages_tokens, batch)
        self.assertEqual(view[1:-1], prior)
        self.assertEqual(turn.note, NOTE)
        self.assertEqual(turn.folded, 0)
        def cancel(*args):
            cancel_request("stop-rolling")
            return select_evidence(*args)
        with self.assertRaises(RequestCancelled), cancellation_scope("stop-rolling"):
            RollingTurn(note, prior, "继续").prepare(messages, 1900, estimate_messages_tokens, cancel)
        self.assertEqual(note, Checkpoint(dict(NOTE)))

    def test_rendered_budget_still_fits_a_large_current_request_and_counts_short_chat_once(self):
        turn = RollingTurn(Checkpoint(dict(NOTE)), [], "当前正文")
        short = [message("system", "规则"), message("user", "当前正文")]
        measured = Mock(side_effect=estimate_messages_tokens)
        summarize = Mock(side_effect=AssertionError)
        turn.fit(short, 5000, measured, summarize)
        self.assertEqual(measured.call_count, 1)
        large = [short[0], message("user", "保留当前正文" * 120)]
        exact = estimate_messages_tokens(large)
        self.assertEqual(turn.fit(large, exact, estimate_messages_tokens, summarize), large)
        self.assertEqual(turn.note, NOTE)

    def test_one_oversized_recent_turn_is_summarized_before_final_fitting(self):
        long_pair = [message("user", "做法保持"), message("assistant", "报告：" + "记录很多" * 900)]
        prior = [message("user","最早"), message("assistant","收到"), *long_pair]
        turn = RollingTurn(Checkpoint(), prior, "继续")
        batches = []
        def summarize(rule, data, schema):
            batches.append(json.loads(data))
            return select_evidence(rule, data, schema)
        turn.fit([message("system","规则"), *prior, message("user","继续")], 2200,
                 estimate_messages_tokens, summarize)
        self.assertIn("报告", str(batches))
        self.assertEqual(turn.folded, 4)

    def test_eviction_before_next_request_and_covered_offsets(self):
        prior = history()
        turn = RollingTurn(Checkpoint(), prior[:2], "最近要求")
        checkpoint = turn.checkpoint_after_commit(prior[2:], 2)
        self.assertEqual(checkpoint.deferred, prior[:2])
        resumed = RollingTurn(checkpoint, prior[2:], "继续")
        self.assertEqual(resumed.history, prior)
        resumed.prepare([message("system", ""), *prior, message("user", "继续")], 2000,
                        estimate_messages_tokens, select_evidence)
        next_pair = [message("user", "继续"), message("assistant", "完成")]
        checkpoint = resumed.checkpoint_after_commit(next_pair, 2)
        self.assertEqual(RollingTurn(checkpoint, next_pair, "再次").history, prior[2:] + next_pair)

    def test_smaller_history_limit_and_explicit_replacement_rebase_cursor(self):
        prior = history()
        extra = [message("user", "再来"), message("assistant", "新答复")]
        saved = Checkpoint(dict(NOTE), 2)
        retained = saved.for_history(prior + extra, extra)
        self.assertEqual(retained, Checkpoint(dict(NOTE), 0, prior[2:]))
        self.assertEqual(saved.for_history(prior, extra), Checkpoint())

    def test_nonexistent_evidence_reference_leaves_checkpoint_and_input_intact(self):
        prior = history()
        turn = RollingTurn(Checkpoint(), prior, "继续")
        messages = [message("system", "规则"), *prior, message("user", "继续")]
        invalid = Mock(return_value=json.dumps({"requirements":"原约束","done":[99999],"pending":[]}))
        self.assertEqual(turn.prepare(messages, 2200, estimate_messages_tokens, invalid), messages)
        self.assertFalse(turn.note)
        self.assertEqual(turn.folded, 0)


class RollingSessionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name, value in (("memory_store", MemoryStore(self.root)), ("history", deque()),
                            ("conversation_context", ConversationContext()), ("temporary_sessions", TemporarySessions())):
            self.enterContext(patch.object(main, name, value))
        self.client = self.enterContext(TestClient(main.app))
        self.headers = api_headers(main.API_TOKEN)
        self.addCleanup(clear_marker)
        self.store = main.console_runtime.store()

    def chat(self, body):
        seen = []
        def generate(messages, *args, **kwargs):
            turn = _ROLLING_TURN.get()
            seen.extend(turn.prepare(messages, 2200, estimate_messages_tokens, select_evidence))
            return ModelOutput(text="收到本轮任务。")
        with patch.object(main, "generate_model_response", side_effect=generate):
            result = self.client.post("/chat", headers=self.headers, json=body).json()
            self.assertTrue(result["ok"], result)
        return str(seen)

    def test_checkpoint_reload_and_isolation_from_other_chats_and_long_term_memory(self):
        cid = self.store.create("甲")["id"]
        self.store.save_context(cid, history())
        self.store.update(cid, {"memory_enabled":False})
        self.assertIn("独立示例待写", self.chat({"conversation_id":cid, "mode":"normal", "message":"继续"}))
        reopened = ConsoleStore(self.root)
        self.assertEqual(reopened.load_checkpoint(cid)["note"], NOTE)
        main.console_runtime._contexts.pop(main.console_runtime._key(cid), None)
        for mode in ("casual", "serious"):
            prompt = self.chat({"conversation_id":cid, "mode":mode, "message":"再继续"})
            self.assertIn("本对话滚动摘要", prompt)
            self.assertIn("独立示例待写", prompt)
            self.assertIn(NOTE["requirements"], prompt)
            self.assertIn("收到本轮任务。", [row["content"] for row in self.store.get(cid)["context"]])
        self.assertNotIn("本对话滚动摘要", self.chat({"message":"另一件事"}))
        self.assertNotIn("本对话滚动摘要", str(reopened.get(cid)["context"]))
        self.assertNotIn("独立示例待写", reopened.export(cid))
        self.assertEqual(main.memory_store.get_summary(), "")
        self.assertEqual(main.memory_store.load_pending(), [])

    def test_enabled_long_term_queue_only_receives_original_evicted_messages(self):
        cid = self.store.create("允许长期记忆")["id"]
        self.store.save_context(cid, history())
        # Keep the request's full prior history, then force an eviction at commit.
        self.store.activate(cid)
        main.history = deque(history(), maxlen=4)
        self.chat({"conversation_id":cid, "message":"继续"})
        self.assertTrue(self.store.load_checkpoint(cid)["note"])
        self.assertEqual(main.memory_store.load_pending(), history()[:2])
        self.assertNotIn("本对话滚动摘要", str(main.memory_store.load_history()))
        self.assertEqual(main.memory_store.get_summary(), "")

    def test_cancel_after_summary_does_not_publish_draft_checkpoint(self):
        cid = self.store.create("取消测试")["id"]
        self.store.save_context(cid, history())
        def stop(messages, *args, **kwargs):
            turn = _ROLLING_TURN.get()
            turn.prepare(messages, 2200, estimate_messages_tokens, select_evidence)
            self.assertTrue(turn.note)
            cancel_request("cancel-rolling-after-summary")
            return ModelOutput(text="这段不应提交。")
        with patch.object(main, "generate_model_response", side_effect=stop):
            resp = self.client.post("/chat", headers=self.headers, json={"message":"继续", "conversation_id":cid,
                                    "request_id":"cancel-rolling-after-summary"}).json()
        self.assertEqual(resp["error"], "request_cancelled")
        self.assertEqual(self.store.load_checkpoint(cid), {})
        self.assertEqual(self.store.get(cid)["context"], history())

    def test_temporary_checkpoint_is_usable_then_cleared_without_writing(self):
        sid = self.client.post("/session/temporary", headers=self.headers).json()["session_id"]
        try:
            main.history.extend(history())
            writes = self.enterContext(patch.object(self.store, "save_context", side_effect=AssertionError))
            self.chat({"session_id":sid, "message":"继续"})
            self.assertEqual(main.conversation_context.checkpoint.note, NOTE)
            self.assertIn("独立示例待写", self.chat({"session_id":sid, "message":"接着做"}))
            self.client.post("/reset", headers=self.headers)
            self.assertFalse(main.conversation_context.checkpoint.note)
            self.assertNotIn("本对话滚动摘要", self.chat({"session_id":sid, "message":"新任务"}))
            writes.assert_not_called()
        finally:
            self.client.post("/session/exit", headers=self.headers)
        self.assertFalse(main.conversation_context.checkpoint.note)
        self.assertEqual(self.store.load_checkpoint(self.store.active_id()), {})
        self.assertEqual(main.memory_store.load_pending(), [])
