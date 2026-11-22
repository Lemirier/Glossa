from __future__ import annotations

import json
import threading
import unittest
from unittest.mock import patch

import requests

from cancellation import (
    CancellationRegistry,
    DuplicateRequestIdError,
    REQUEST_CANCELLATIONS,
    RequestCancelled,
    bind_cancellation,
    cancel_request,
    cancel_request_status,
    cancellation_scope,
    current_cancellation_token,
    finish_request,
    is_request_active,
    register_request,
    request_commit_gate,
)
from model_router import ModelRouter, collect_ollama_stream, empty_workspace


def response_payload(text: str = "done") -> str:
    return json.dumps(
        {
            "text": text,
            "emotion": "idle",
            "action": "speak",
            "intensity": 0.5,
            "duration_ms": 1200,
            "tool_name": "none",
            "tool_args": {},
            "workspace": empty_workspace(),
        },
        ensure_ascii=False,
    )


class BlockingResponse:
    """A response whose iterator only exits when ``close`` is called."""

    def __init__(self):
        self.iterator_entered = threading.Event()
        self.closed = threading.Event()
        self._close_lock = threading.Lock()
        self.close_calls = 0

    def iter_lines(self, decode_unicode: bool = True):
        del decode_unicode
        self.iterator_entered.set()
        if not self.closed.wait(timeout=5):
            raise TimeoutError("test response was not closed")
        raise requests.ConnectionError("stream closed")
        yield b""  # pragma: no cover - makes this function a generator

    def raise_for_status(self):
        return None

    def close(self):
        with self._close_lock:
            self.close_calls += 1
        self.closed.set()


class CancellationRegistryTests(unittest.TestCase):
    def test_request_ids_are_restricted_to_response_header_safe_ascii(self):
        registry = CancellationRegistry()
        for invalid in ("请求一", "has space", "line\r\nbreak", "slash/value", "a" * 201):
            with self.subTest(invalid=repr(invalid)):
                with self.assertRaises(ValueError):
                    registry.register(invalid)

        token = registry.register("safe.ID_1:part-2")
        self.assertTrue(registry.unregister(token))

    def test_cancel_wins_if_it_arrives_before_scope_is_atomically_retired(self):
        registry = CancellationRegistry()

        with self.assertRaises(RequestCancelled) as raised:
            with registry.track("late-cancel"):
                self.assertTrue(registry.cancel("late-cancel"))

        self.assertEqual(raised.exception.stage, "request_complete")
        self.assertEqual(registry.active_count, 0)

    def test_nested_same_request_scope_reuses_outer_registration(self):
        request_id = "nested-request-scope"

        with cancellation_scope(request_id) as outer:
            self.assertTrue(is_request_active(request_id))
            with cancellation_scope(request_id) as inner:
                self.assertIs(inner, outer)
                self.assertEqual(REQUEST_CANCELLATIONS.active_count, 1)
            self.assertTrue(is_request_active(request_id))

        self.assertFalse(is_request_active(request_id))

    def test_duplicate_active_request_id_is_rejected_and_cleanup_is_identity_safe(self):
        registry = CancellationRegistry()
        first = registry.register("same-request")

        with self.assertRaises(DuplicateRequestIdError):
            registry.register("same-request")

        self.assertTrue(registry.unregister(first))
        replacement = registry.register("same-request")
        self.assertFalse(registry.unregister(first))
        self.assertTrue(registry.is_active("same-request"))
        self.assertTrue(registry.unregister(replacement))
        self.assertEqual(registry.active_count, 0)

    def test_concurrent_cancel_is_idempotent_and_callbacks_run_once(self):
        registry = CancellationRegistry()
        token = registry.register("parallel-cancel")
        callback_count = 0
        callback_lock = threading.Lock()

        def callback() -> None:
            nonlocal callback_count
            with callback_lock:
                callback_count += 1

        token.add_cancel_callback(callback)
        barrier = threading.Barrier(9)
        results: list[bool] = []

        def cancel() -> None:
            barrier.wait()
            results.append(registry.cancel("parallel-cancel"))

        threads = [threading.Thread(target=cancel) for _ in range(8)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join(timeout=2)

        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(results, [True] * 8)
        self.assertTrue(token.is_cancelled)
        self.assertEqual(callback_count, 1)
        self.assertTrue(registry.unregister(token))
        self.assertFalse(registry.cancel("parallel-cancel"))


class CancellationCommitGateTests(unittest.TestCase):
    def tearDown(self):
        self.assertEqual(
            REQUEST_CANCELLATIONS.active_count,
            0,
            "a pre-registered cancellation token leaked",
        )

    def test_cancel_wins_before_commit_body_and_legacy_bool_stays_idempotent(self):
        token = register_request("cancel-wins-commit-gate")
        commit_calls: list[str] = []
        try:
            with bind_cancellation(token):
                first = cancel_request_status(token.request_id)
                self.assertEqual(first.status, "cancellation_requested")
                self.assertTrue(first.cancelled)
                self.assertFalse(first.too_late)
                self.assertTrue(cancel_request(token.request_id))

                with self.assertRaises(RequestCancelled) as raised:
                    with request_commit_gate():
                        commit_calls.append("ran")
                self.assertEqual(raised.exception.stage, "before_commit")
        finally:
            finish_request(token, completed_normally=False)
        self.assertEqual(commit_calls, [])

    def test_retiring_cancelled_registration_keeps_worker_commit_gate_cancelled(self):
        token = register_request("retired-cancelled-worker")
        with bind_cancellation(token):
            self.assertTrue(cancel_request(token.request_id))
            self.assertTrue(finish_request(token, completed_normally=False))
            with self.assertRaises(RequestCancelled):
                with request_commit_gate():
                    self.fail("a retired cancelled worker must not enter commit")

        self.assertFalse(is_request_active(token.request_id))

    def test_commit_wins_and_detailed_cancel_reports_too_late(self):
        token = register_request("commit-wins-cancel-race")
        completed_normally = False
        try:
            with bind_cancellation(token):
                with request_commit_gate():
                    during = cancel_request_status(token.request_id)
                    self.assertEqual(during.status, "committing")
                    self.assertFalse(during.cancelled)
                    self.assertTrue(during.too_late)
                    self.assertFalse(cancel_request(token.request_id))

                after = cancel_request_status(token.request_id)
                self.assertEqual(after.status, "committed")
                self.assertFalse(after.cancelled)
                self.assertTrue(after.too_late)
                self.assertEqual(after.to_dict()["status"], "committed")
            completed_normally = True
        finally:
            finish_request(token, completed_normally=completed_normally)

        inactive = cancel_request_status(token.request_id)
        self.assertEqual(inactive.status, "not_active")
        self.assertFalse(inactive.cancelled)

    def test_nested_and_sequential_commit_gates_reuse_the_winning_state(self):
        token = register_request("repeat-commit-gates")
        committed: list[str] = []
        completed_normally = False
        try:
            with bind_cancellation(token):
                with request_commit_gate():
                    committed.append("workspace")
                    with request_commit_gate():
                        committed.append("nested")
                with request_commit_gate():
                    committed.append("memory")
                status = cancel_request_status(token.request_id)
                self.assertEqual(status.status, "committed")
                self.assertTrue(status.too_late)
            completed_normally = True
        finally:
            finish_request(token, completed_normally=completed_normally)

        self.assertEqual(committed, ["workspace", "nested", "memory"])

    def test_pre_registered_token_binds_in_worker_and_is_finished_by_owner(self):
        token = register_request("pre-registered-worker")
        observations: list[object] = []

        def worker() -> None:
            completed_normally = False
            try:
                with bind_cancellation(token):
                    observations.append(current_cancellation_token())
                    observations.append(is_request_active(token.request_id))
                completed_normally = True
            finally:
                finish_request(token, completed_normally=completed_normally)

        thread = threading.Thread(target=worker)
        thread.start()
        thread.join(timeout=2)

        self.assertFalse(thread.is_alive())
        self.assertEqual(observations, [token, True])
        self.assertIsNone(current_cancellation_token())
        self.assertFalse(is_request_active(token.request_id))

    def test_cancel_between_pre_registration_and_worker_bind_is_not_lost(self):
        token = register_request("cancel-before-worker-bind")
        result = cancel_request_status(token.request_id)
        errors: list[BaseException] = []
        body_ran: list[bool] = []

        def worker() -> None:
            try:
                with bind_cancellation(token):
                    body_ran.append(True)
            except BaseException as exc:
                errors.append(exc)
            finally:
                finish_request(token, completed_normally=False)

        thread = threading.Thread(target=worker)
        thread.start()
        thread.join(timeout=2)

        self.assertEqual(result.status, "cancellation_requested")
        self.assertFalse(thread.is_alive())
        self.assertEqual(body_ran, [])
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], RequestCancelled)
        self.assertFalse(is_request_active(token.request_id))

    def test_simultaneous_cancel_and_commit_have_exactly_one_winner(self):
        for index in range(20):
            token = register_request(f"atomic-commit-race-{index}")
            barrier = threading.Barrier(2)
            cancel_done = threading.Event()
            commit_ran: list[bool] = []
            cancel_results = []
            worker_errors: list[BaseException] = []

            def commit_worker() -> None:
                completed_normally = False
                try:
                    with bind_cancellation(token):
                        barrier.wait()
                        with request_commit_gate():
                            cancel_done.wait(timeout=2)
                            commit_ran.append(True)
                    completed_normally = True
                except RequestCancelled:
                    pass
                except BaseException as exc:
                    worker_errors.append(exc)
                finally:
                    finish_request(token, completed_normally=completed_normally)

            thread = threading.Thread(target=commit_worker)
            thread.start()
            barrier.wait()
            cancel_results.append(cancel_request_status(token.request_id))
            cancel_done.set()
            thread.join(timeout=2)

            self.assertFalse(thread.is_alive())
            self.assertEqual(worker_errors, [])
            result = cancel_results[0]
            if result.cancelled:
                self.assertEqual(commit_ran, [])
                self.assertEqual(result.status, "cancellation_requested")
            else:
                self.assertEqual(commit_ran, [True])
                self.assertEqual(result.status, "committing")
                self.assertTrue(result.too_late)


class ProviderStreamCancellationTests(unittest.TestCase):
    def test_header_polling_hands_off_to_normal_long_stream_collection(self):
        router = ModelRouter()
        payload = response_payload("slow but complete")

        class SlowResponse:
            def __init__(self):
                self.closed = False

            def raise_for_status(self):
                return None

            def iter_lines(self, decode_unicode=True):
                del decode_unicode
                midpoint = len(payload) // 2
                for chunk in (payload[:midpoint], payload[midpoint:]):
                    threading.Event().wait(0.06)
                    yield json.dumps({"message": {"content": chunk}, "done": False})
                yield json.dumps({"message": {"content": ""}, "done": True})

            def close(self):
                self.closed = True

        response = SlowResponse()
        with (
            patch("model_router.requests.post", return_value=response) as post,
            cancellation_scope("slow-stream-after-headers"),
        ):
            cfg = router.config_for_mode("serious")
            result = router.call_provider(cfg, [{"role": "user", "content": "answer"}], "30m")

        self.assertEqual(result.content, payload)
        self.assertTrue(response.closed)
        self.assertEqual(post.call_args.kwargs["timeout"][1], cfg.timeout)
        self.assertFalse(is_request_active("slow-stream-after-headers"))

    def test_cancel_while_waiting_for_response_headers_releases_request_worker(self):
        router = ModelRouter()
        post_entered = threading.Event()
        release_post = threading.Event()
        late_response = BlockingResponse()
        errors: list[BaseException] = []

        def blocked_post(*_args, **_kwargs):
            post_entered.set()
            release_post.wait(timeout=2)
            return late_response

        def generate() -> None:
            try:
                with cancellation_scope("blocked-before-headers"):
                    cfg = router.config_for_mode("serious")
                    router.call_provider(cfg, [{"role": "user", "content": "answer"}], "30m")
            except BaseException as exc:
                errors.append(exc)

        with patch("model_router.requests.post", side_effect=blocked_post):
            worker = threading.Thread(target=generate)
            worker.start()
            self.assertTrue(post_entered.wait(timeout=1))
            self.assertTrue(cancel_request("blocked-before-headers"))
            worker.join(timeout=1)
            self.assertFalse(worker.is_alive())
            self.assertFalse(is_request_active("blocked-before-headers"))
            release_post.set()
            self.assertTrue(late_response.closed.wait(timeout=1))

        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], RequestCancelled)

    def test_cancel_closes_blocked_stream_and_surfaces_distinct_exception(self):
        registry = CancellationRegistry()
        token = registry.register("blocked-stream")
        response = BlockingResponse()
        errors: list[BaseException] = []

        def collect() -> None:
            try:
                collect_ollama_stream(response, cancellation_token=token)
            except BaseException as exc:  # captured for assertion in this thread
                errors.append(exc)

        worker = threading.Thread(target=collect)
        worker.start()
        self.assertTrue(response.iterator_entered.wait(timeout=2))

        self.assertTrue(registry.cancel("blocked-stream"))
        worker.join(timeout=2)

        self.assertFalse(worker.is_alive())
        self.assertEqual(response.close_calls, 1)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], RequestCancelled)
        self.assertEqual(errors[0].code, "request_cancelled")
        self.assertTrue(registry.unregister(token))

    def test_vision_stream_is_closed_by_request_cancellation(self):
        router = ModelRouter()
        response = BlockingResponse()
        errors: list[BaseException] = []

        def describe() -> None:
            try:
                with cancellation_scope("blocked-vision"):
                    router.describe_image("aW1hZ2U=", "describe")
            except BaseException as exc:
                errors.append(exc)

        with patch("model_router.requests.post", return_value=response) as post:
            worker = threading.Thread(target=describe)
            worker.start()
            self.assertTrue(response.iterator_entered.wait(timeout=2))
            self.assertTrue(cancel_request("blocked-vision"))
            worker.join(timeout=2)

        self.assertFalse(worker.is_alive())
        self.assertTrue(response.closed.is_set())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], RequestCancelled)
        self.assertTrue(post.call_args.kwargs["stream"])
        self.assertTrue(post.call_args.kwargs["json"]["stream"])
        self.assertFalse(is_request_active("blocked-vision"))


class ModelGenerationCancellationTests(unittest.TestCase):
    def tearDown(self):
        self.assertEqual(
            REQUEST_CANCELLATIONS.active_count,
            0,
            "a request cancellation token leaked after generation",
        )

    def test_provider_failure_after_cancel_does_not_fallback(self):
        router = ModelRouter()
        request_id = "cancel-before-fallback"
        events: list[dict] = []

        def provider(_cfg, _messages, _keep_alive):
            self.assertTrue(cancel_request(request_id))
            raise requests.ConnectionError("closed by cancellation")

        with patch.object(router, "call_provider", side_effect=provider) as call:
            with self.assertRaises(RequestCancelled) as raised:
                router.generate(
                    [{"role": "user", "content": "answer"}],
                    str.strip,
                    mode="normal",
                    event_callback=events.append,
                    request_id=request_id,
                )

        self.assertEqual(raised.exception.code, "request_cancelled")
        self.assertEqual(call.call_count, 1)
        self.assertFalse(is_request_active(request_id))
        phases = [event.get("phase") for event in events]
        self.assertNotIn("fallback", phases)

    def test_cancel_during_validation_does_not_quality_retry(self):
        router = ModelRouter()
        request_id = "cancel-before-quality-retry"
        events: list[dict] = []

        def validator(_output) -> bool:
            self.assertTrue(cancel_request(request_id))
            return False

        with patch.object(router, "call_provider", return_value=response_payload()) as call:
            with self.assertRaises(RequestCancelled):
                router.generate(
                    [{"role": "user", "content": "answer"}],
                    str.strip,
                    output_validator=validator,
                    event_callback=events.append,
                    request_id=request_id,
                )

        self.assertEqual(call.call_count, 1)
        self.assertFalse(is_request_active(request_id))
        phases = [event.get("phase") for event in events]
        self.assertNotIn("quality_retry", phases)
        self.assertNotIn("fallback", phases)


if __name__ == "__main__":
    unittest.main()
