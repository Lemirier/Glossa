from __future__ import annotations

import asyncio
import json
import tempfile
import threading
import time
import unittest
from collections import deque
from unittest.mock import patch

from fastapi.testclient import TestClient

import main
from api_auth import TOKEN_HEADER
from cancellation import REQUEST_CANCELLATIONS, finish_request, raise_if_cancelled, register_request
from designated_workspace import clear_designated_workspace, set_designated_workspace
from model_router import ModelOutput, empty_workspace


class CancellationHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(main.app)
        cls.headers = {TOKEN_HEADER: main.API_TOKEN}

    def test_http_cancel_interrupts_request_and_skips_memory_and_workspace(self):
        generation_started = threading.Event()
        response_holder: list[object] = []

        def blocking_generation(*_args, **_kwargs):
            generation_started.set()
            while True:
                raise_if_cancelled("fake_generation")
                time.sleep(0.005)

        def run_request():
            response_holder.append(
                main.process_chat(main.ChatRequest(message="一直生成", request_id="cancel-http-test"))
            )

        with (
            patch.object(main, "generate_model_response_with_progress", side_effect=blocking_generation),
            patch.object(main, "remember_turn") as remember,
            patch.object(main, "persist_generated_workspace") as persist,
        ):
            worker = threading.Thread(target=run_request, daemon=True)
            worker.start()
            self.assertTrue(generation_started.wait(1.0))
            cancel = self.client.post(
                "/chat/cancel",
                json={"request_id": "cancel-http-test"},
                headers=self.headers,
            )
            self.assertEqual(cancel.status_code, 200)
            self.assertTrue(cancel.json()["cancelled"])
            worker.join(2.0)
            self.assertFalse(worker.is_alive())
            remember.assert_not_called()
            persist.assert_not_called()

        payload = json.loads(response_holder[0].body.decode("utf-8"))
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"], "request_cancelled")
        self.assertEqual(payload["request_id"], "cancel-http-test")

    def test_immediate_stop_before_stream_registration(self):
        rid = "stop-before-stream"
        cancel = {"request_id": rid, "allow_early": True}
        for _ in range(2):
            response = self.client.post("/chat/cancel", json=cancel, headers=self.headers)
            self.assertTrue(response.json()["cancelled"])
        with patch.object(main, "_process_chat_active") as generate:
            response = self.client.post("/chat/stream", json={"message": "原问题", "request_id": rid},
                                        headers=self.headers)
        generate.assert_not_called()
        result = json.loads(response.text.splitlines()[-1])["result"]
        self.assertEqual(result["error"], "request_cancelled")
        self.assertEqual(result["request_id"], rid)
        self.assertFalse(REQUEST_CANCELLATIONS.is_active(rid))

    def test_unknown_cancel_is_safe_and_idempotent(self):
        response = self.client.post(
            "/chat/cancel",
            json={"request_id": "not-active"},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["cancelled"])
        self.assertEqual(response.json()["status"], "not_active")

    @staticmethod
    def output(*, workspace=None, tool_name: str = "none") -> ModelOutput:
        return ModelOutput(
            text="完成。",
            emotion="idle",
            action="speak",
            mode="normal",
            model_name="mock-medium",
            workspace=workspace if workspace is not None else empty_workspace(),
            tool_name=tool_name,
            tool_args={"path": "old.txt"} if tool_name != "none" else {},
        )

    def test_cancel_after_generation_but_before_memory_commit_writes_nothing(self):
        persist_entered = threading.Event()
        release_persist = threading.Event()
        responses: list[object] = []
        isolated_history = deque()

        def pause_before_memory(_output, *_args, **_kwargs):
            persist_entered.set()
            self.assertTrue(release_persist.wait(2.0))
            return None

        def run_request():
            responses.append(
                main.process_chat(
                    main.ChatRequest(message="不要留下这一轮", request_id="late-memory-cancel")
                )
            )

        with (
            patch.object(main, "history", isolated_history),
            patch.object(main, "handle_desktop_tool", return_value=None),
            patch.object(
                main,
                "generate_model_response_with_progress",
                return_value=self.output(),
            ),
            patch.object(main, "persist_generated_workspace", side_effect=pause_before_memory),
            patch.object(main.memory_store, "append_pending") as append_pending,
            patch.object(main.memory_store, "save_history") as save_history,
            patch.object(main, "maybe_summarize_async") as summarize,
        ):
            worker = threading.Thread(target=run_request, daemon=True)
            worker.start()
            self.assertTrue(persist_entered.wait(1.0))
            cancel = self.client.post(
                "/chat/cancel",
                json={"request_id": "late-memory-cancel"},
                headers=self.headers,
            ).json()
            self.assertTrue(cancel["cancelled"])
            self.assertEqual(cancel["status"], "cancellation_requested")
            release_persist.set()
            worker.join(2.0)

            self.assertFalse(worker.is_alive())
            self.assertEqual(list(isolated_history), [])
            append_pending.assert_not_called()
            save_history.assert_not_called()
            summarize.assert_not_called()

        payload = json.loads(responses[0].body.decode("utf-8"))
        self.assertEqual(payload["error"], "request_cancelled")

    def test_workspace_commit_wins_and_cancel_reports_too_late(self):
        commit_entered = threading.Event()
        release_commit = threading.Event()
        responses: list[object] = []
        isolated_history = deque()
        workspace = {
            "kind": "code",
            "title": "demo.py",
            "language": "python",
            "content": "print('committed')",
        }

        def persist(_workspace):
            commit_entered.set()
            self.assertTrue(release_commit.wait(2.0))
            return {"ok": True, "saved": True, "path": "demo.py", "reply": "已保存。"}

        def run_request():
            responses.append(
                main.process_chat(
                    main.ChatRequest(message="保存代码", request_id="workspace-commit-wins")
                )
            )

        with (
            patch.object(main, "history", isolated_history),
            patch.object(main, "handle_desktop_tool", return_value=None),
            patch.object(
                main,
                "generate_model_response_with_progress",
                return_value=self.output(workspace=workspace),
            ),
            patch.object(main, "persist_model_workspace", side_effect=persist),
            patch.object(main.memory_store, "append_pending"),
            patch.object(main.memory_store, "save_history") as save_history,
            patch.object(main, "maybe_summarize_async") as summarize,
        ):
            worker = threading.Thread(target=run_request, daemon=True)
            worker.start()
            self.assertTrue(commit_entered.wait(1.0))
            cancel = self.client.post(
                "/chat/cancel",
                json={"request_id": "workspace-commit-wins"},
                headers=self.headers,
            ).json()
            self.assertFalse(cancel["cancelled"])
            self.assertTrue(cancel["too_late"])
            self.assertEqual(cancel["status"], "committing")
            release_commit.set()
            worker.join(2.0)

            self.assertFalse(worker.is_alive())
            save_history.assert_called_once()
            summarize.assert_called_once()

        payload = json.loads(responses[0].body.decode("utf-8"))
        self.assertTrue(payload["ok"])
        self.assertIsNone(payload["error"])
        self.assertEqual(len(isolated_history), 2)

    def test_mutating_tool_commit_wins_and_is_not_reported_cancelled(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.assertTrue(set_designated_workspace(folder)["ok"])
        self.addCleanup(clear_designated_workspace)
        tool_entered = threading.Event()
        release_tool = threading.Event()
        responses: list[object] = []
        isolated_history = deque()

        def execute(_name, _args):
            tool_entered.set()
            self.assertTrue(release_tool.wait(2.0))
            return {
                "ok": True,
                "pass_to_model": False,
                "tool": "workspace_delete",
                "reply": "已删除。",
            }

        def run_request():
            responses.append(
                main.process_chat(
                    main.ChatRequest(
                        message="删除 Glossa 工作区里的旧文件",
                        request_id="tool-commit-wins",
                    )
                )
            )

        with (
            patch.object(main, "history", isolated_history),
            patch.object(main, "handle_desktop_tool", return_value=None),
            patch.object(
                main,
                "generate_model_response_with_progress",
                return_value=self.output(tool_name="workspace_delete"),
            ),
            patch.object(main, "execute_model_tool", side_effect=execute),
            patch.object(main.memory_store, "append_pending"),
            patch.object(main.memory_store, "save_history") as save_history,
            patch.object(main, "maybe_summarize_async"),
        ):
            worker = threading.Thread(target=run_request, daemon=True)
            worker.start()
            self.assertTrue(tool_entered.wait(1.0))
            cancel = self.client.post(
                "/chat/cancel",
                json={"request_id": "tool-commit-wins"},
                headers=self.headers,
            ).json()
            self.assertFalse(cancel["cancelled"])
            self.assertTrue(cancel["too_late"])
            self.assertEqual(cancel["status"], "committing")
            release_tool.set()
            worker.join(2.0)

            self.assertFalse(worker.is_alive())
            save_history.assert_called_once()

        payload = json.loads(responses[0].body.decode("utf-8"))
        self.assertTrue(payload["ok"])
        self.assertIsNone(payload["error"])

    def test_blank_request_ids_are_stable_validation_errors(self):
        for path in ("/chat", "/chat/stream", "/chat/cancel"):
            with self.subTest(path=path):
                response = self.client.post(
                    path,
                    json={"message": "test", "request_id": "   "},
                    headers=self.headers,
                )
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.headers["content-type"].split(";", 1)[0], "application/json")

    def test_unsafe_request_ids_are_rejected_before_stream_setup(self):
        for request_id in ("请求一", "has space", "line\r\nbreak", "slash/value"):
            for path in ("/chat", "/chat/stream", "/chat/cancel"):
                with self.subTest(path=path, request_id=repr(request_id)):
                    response = self.client.post(
                        path,
                        json={"message": "test", "request_id": request_id},
                        headers=self.headers,
                    )
                    self.assertEqual(response.status_code, 422)

    def test_reset_clears_history_and_returns_without_model_generation(self):
        isolated_history = deque(
            [
                {"role": "user", "content": "old"},
                {"role": "assistant", "content": "turn"},
            ]
        )
        with (
            patch.object(main, "history", isolated_history),
            patch.object(main.memory_store, "append_pending") as append_pending,
            patch.object(main.memory_store, "save_history") as save_history,
            patch.object(main, "maybe_summarize_async"),
            patch.object(main, "generate_model_response_with_progress") as generate,
        ):
            response = main.process_chat(
                main.ChatRequest(message="重置对话", reset=True, request_id="reset-direct-return")
            )
            self.assertEqual(list(main.history), [])

        payload = json.loads(response.body.decode("utf-8"))
        generate.assert_not_called()
        append_pending.assert_called_once()
        save_history.assert_called_once_with([])
        # The old conversation remains recoverable; the new active one is empty.
        self.assertEqual(len(isolated_history), 2)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["source"], "reset")
        self.assertEqual(payload["history_turns"], 0)
        self.assertEqual(payload["request_id"], "reset-direct-return")

    def test_duplicate_stream_id_is_rejected_before_ndjson_headers(self):
        token = register_request("duplicate-stream")
        try:
            response = self.client.post(
                "/chat/stream",
                json={"message": "test", "request_id": "duplicate-stream"},
                headers=self.headers,
            )
        finally:
            finish_request(token, completed_normally=False)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"], "request_id_conflict")
        self.assertEqual(response.json()["request_id"], "duplicate-stream")


class StreamingDisconnectTests(unittest.IsolatedAsyncioTestCase):
    async def test_response_setup_failure_retires_pre_registered_token(self):
        scope = {"type": "http", "method": "POST", "path": "/chat/stream", "headers": []}

        async def receive():
            return {"type": "http.disconnect"}

        request = main.Request(scope, receive)
        with (
            patch.object(main, "_CancellationStreamingResponse", side_effect=RuntimeError("setup")),
            patch.object(main, "process_chat") as process,
        ):
            with self.assertRaises(RuntimeError):
                await main.chat_stream(
                    main.ChatRequest(message="test", request_id="response-setup-failure"),
                    request,
                )

        process.assert_not_called()
        self.assertEqual(REQUEST_CANCELLATIONS.active_count, 0)

    async def test_late_stream_close_cannot_cancel_reused_id(self):
        rid = "reused-after-final"
        request = main.Request({"type": "http", "method": "POST", "path": "/chat/stream", "headers": []})
        with patch.object(main, "_process_chat_active", return_value=main.JSONResponse({"ok": True})):
            response = await main.chat_stream(main.ChatRequest(message="第一轮", request_id=rid), request)
            for _ in range(100):
                if not REQUEST_CANCELLATIONS.is_active(rid):
                    break
                await asyncio.sleep(.01)
        replacement = register_request(rid)
        try:
            response._on_close()
            self.assertFalse(replacement.is_cancelled)
        finally:
            finish_request(replacement, completed_normally=False)
            await response.body_iterator.aclose()

    async def test_closed_event_loop_delivery_cancels_and_retires_worker(self):
        generation_stopped = threading.Event()

        async def receive():
            await asyncio.sleep(60)
            return {"type": "http.request", "body": b"", "more_body": False}

        request = main.Request(
            {"type": "http", "method": "POST", "path": "/chat/stream", "headers": []},
            receive,
        )

        def emitting_process(_req, callback):
            try:
                callback({"type": "status", "phase": "attempt_started", "message": "started"})
                while True:
                    raise_if_cancelled("closed_loop_delivery")
                    time.sleep(0.005)
            finally:
                generation_stopped.set()

        loop = asyncio.get_running_loop()
        with (
            patch.object(main, "_process_chat_active", side_effect=emitting_process),
            patch.object(loop, "call_soon_threadsafe", side_effect=RuntimeError("closed")),
        ):
            response = await main.chat_stream(
                main.ChatRequest(message="test", request_id="closed-loop-delivery"),
                request,
            )
            self.assertTrue(generation_stopped.wait(timeout=1))

        self.assertEqual(REQUEST_CANCELLATIONS.active_count, 0)
        await response.body_iterator.aclose()

    async def test_disconnect_before_first_body_still_cancels_registered_worker(self):
        generation_started = threading.Event()
        generation_stopped = threading.Event()

        async def receive():
            return {"type": "http.disconnect"}

        async def send(_message):
            return None

        scope = {
            "type": "http",
            "asgi": {"spec_version": "2.3"},
            "method": "POST",
            "path": "/chat/stream",
            "headers": [],
        }
        request = main.Request(scope, receive)

        def blocking_process(_req, _callback):
            generation_started.set()
            try:
                while True:
                    raise_if_cancelled("pre_body_disconnect_test")
                    time.sleep(0.005)
            finally:
                generation_stopped.set()

        with patch.object(main, "_process_chat_active", side_effect=blocking_process):
            response = await main.chat_stream(
                main.ChatRequest(message="尚未发出事件", request_id="pre-body-disconnect"),
                request,
            )
            self.assertTrue(generation_started.wait(1.0))
            await asyncio.wait_for(response(scope, receive, send), timeout=1.0)

        stopped = await asyncio.to_thread(generation_stopped.wait, 1.0)
        self.assertTrue(stopped)

    async def test_disconnect_cancels_worker_while_no_new_events_arrive(self):
        disconnected = threading.Event()
        generation_started = threading.Event()
        generation_stopped = threading.Event()

        async def receive():
            if disconnected.is_set():
                return {"type": "http.disconnect"}
            await asyncio.sleep(60)
            return {"type": "http.request", "body": b"", "more_body": False}

        request = main.Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/chat/stream",
                "headers": [],
            },
            receive,
        )

        def blocking_process(_req, callback):
            callback({"type": "status", "phase": "attempt_started", "message": "started"})
            generation_started.set()
            try:
                while True:
                    raise_if_cancelled("disconnect_test")
                    time.sleep(0.005)
            finally:
                generation_stopped.set()

        with patch.object(main, "_process_chat_active", side_effect=blocking_process):
            response = await main.chat_stream(
                main.ChatRequest(message="保持阻塞", request_id="disconnect-request"),
                request,
            )
            chunks: list[bytes] = []
            async for chunk in response.body_iterator:
                chunks.append(chunk)
                disconnected.set()

        self.assertTrue(generation_started.is_set())
        self.assertEqual(len(chunks), 1)
        stopped = await asyncio.to_thread(generation_stopped.wait, 1.0)
        self.assertTrue(stopped)


if __name__ == "__main__":
    unittest.main()
