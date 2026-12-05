import os
import threading
import unittest
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch

from cancellation import RequestCancelled, cancellation_scope
from llama_runtime import LocalInference, local_json
from memory_idle import IdleMemory
from model_router import ModelRouter


class ResidencyTests(unittest.TestCase):
    def setUp(self):
        self.url = "http://127.0.0.1:41234"
        self.enterContext(patch.dict(os.environ, GLOSSA_PRIVATE_OLLAMA_URL=self.url, GLOSSA_PRIVATE_OLLAMA_PID="300"))
        self.pid = self.enterContext(patch("llama_runtime.listener_pid", return_value=300))
        self.gpu = LocalInference()
        self.enterContext(patch.object(self.gpu, "_arm_timer"))
        self.models = []
        self.requests = []
        self.post = self.enterContext(patch("llama_runtime.local_json", side_effect=self.ollama))
        self.router = ModelRouter()
        self.casual = self.router.config_for_mode("casual")
        # This fixture exercises two different weights on the same private Ollama.
        self.serious = replace(self.casual, model_name="second-ollama-model")
        self.normal = self.router.config_for_mode("normal")

    def ollama(self, url, payload, *_args, **_kwargs):
        self.requests.append((url, payload))
        self.assertTrue(url.startswith(self.url + "/"))
        if url.endswith("/api/ps"):
            return {"models": [{"name": name} for name in self.models]}
        if payload.get("keep_alive") == 0:
            self.assertEqual(self.models, [payload["model"]])
            self.models.clear()
        else:
            self.assertEqual(self.models, [])
            self.assertEqual(payload["keep_alive"], "20m")
            self.models.append(payload["model"])
        return {}

    def use(self, cfg):
        phases = []
        with self.gpu.use(cfg, lambda phase, message: phases.append(phase)):
            pass
        return phases

    def test_failed_strata_preload_does_not_leave_a_resident_for_idle_summaries(self):
        cfg = replace(self.router.config_for_mode("serious"), provider="strata")
        with self.assertRaises(FileNotFoundError), self.gpu.use(cfg):
            raise FileNotFoundError("weights")
        self.assertIsNone(self.gpu.resident)
        self.gpu._arm_timer.assert_not_called()

    def test_warm_reuse_different_quantization_and_confirmed_unload_before_next_weight(self):
        self.assertEqual(self.use(self.casual), ["model_load"])
        self.assertEqual(self.use(self.casual), [])
        self.assertEqual(self.router.ollama_retention(self.casual, 0), {"keep_alive": "20m"})
        self.assertNotEqual(self.casual.model_name, self.serious.model_name)
        self.requests.clear()
        self.assertEqual(self.use(self.serious), ["model_release", "model_load"])
        self.assertEqual([url[len(self.url):] for url, _ in self.requests], ["/api/generate", "/api/ps", "/api/chat"])
        self.assertEqual(self.use(self.normal), ["model_release", "model_load"])
        self.assertEqual(self.models, [])

    def test_reused_port_or_failed_unload_prevents_next_allocation(self):
        self.use(self.casual)
        self.pid.return_value = 301
        with self.assertRaises(RuntimeError):
            self.use(self.normal)
        self.assertEqual(len(self.requests), 1)
        self.pid.return_value = 300
        self.post.side_effect = OSError("unload unavailable")
        with self.assertRaises(OSError):
            self.use(self.normal)
        self.assertIs(self.gpu.resident, self.casual)

    def test_deadline_follows_foreground_work_and_stale_timer_cannot_release_new_model(self):
        with patch("llama_runtime.time.monotonic", return_value=50):
            self.use(self.casual)
        self.assertEqual(self.gpu.deadline, 1250)
        with patch("llama_runtime.time.monotonic", return_value=100):
            self.use(self.serious)
        with patch("llama_runtime.time.monotonic", return_value=1260):
            self.gpu._expire(1250)
            with self.gpu.use(self.serious, background=True):
                pass
        self.assertEqual(self.gpu.deadline, 1300)
        self.assertEqual(self.models, [self.serious.model_name])
        with patch("llama_runtime.time.monotonic", return_value=1301):
            self.gpu._expire(1300)
        self.assertIsNone(self.gpu.resident)
        self.assertFalse(self.models)

    def test_background_cannot_load_cold_evicted_or_different_weights(self):
        with self.assertRaises(RuntimeError), self.gpu.use(self.casual, background=True):
            self.fail("cold model was accepted")
        self.use(self.serious)
        with self.assertRaises(RuntimeError), self.gpu.use(self.casual, background=True):
            self.fail("background switched models")
        self.models.clear()
        with self.assertRaises(RuntimeError), self.gpu.use(self.serious, background=True):
            self.fail("evicted model was reloaded")
        self.assertEqual([url for url, _ in self.requests if url.endswith("/api/chat")], [self.casual.chat_url])

    def test_cancelled_gpu_wait_cannot_release_or_extend_active_residency(self):
        self.use(self.casual)
        deadline = self.gpu.deadline
        with self.assertRaises(RequestCancelled), self.gpu.lock, cancellation_scope("next") as token:
            token.cancel()
            self.use(self.normal)
        self.assertIs(self.gpu.resident, self.casual)
        self.assertEqual(self.gpu.deadline, deadline)


class IdleMemoryTests(unittest.TestCase):
    def test_foreground_interrupts_pending_http_headers_then_worker_retries(self):
        started, disconnected = threading.Event(), threading.Event()
        scheduler = IdleMemory(idle_seconds=0)

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                started.set()
                self.connection.settimeout(4)
                if self.connection.recv(1) == b"":
                    disconnected.set()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        runs = []

        def summarize():
            runs.append("start")
            if len(runs) == 1:
                local_json(f"http://127.0.0.1:{server.server_port}/summary", {"test": True}, 5)
            runs.append("commit")
            return True

        worker = threading.Thread(target=scheduler.run, args=(lambda: True, summarize), daemon=True)
        worker.start()
        self.assertTrue(started.wait(2))
        with scheduler.foreground():
            self.assertTrue(disconnected.wait(2))
            self.assertEqual(runs, ["start"])
            self.assertFalse(scheduler.release(self.fail))
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(runs, ["start", "start", "commit"])

    def test_release_pauses_background_and_next_foreground_resumes_it(self):
        scheduler = IdleMemory(idle_seconds=0)
        summarize = Mock(return_value=True)
        self.assertTrue(scheduler.release(lambda: None))
        scheduler.run(lambda: True, summarize)
        summarize.assert_not_called()
        with scheduler.foreground():
            pass
        scheduler.run(lambda: True, summarize)
        summarize.assert_called_once()

    def test_idle_delay_and_failure_backoff_are_independent(self):
        scheduler = IdleMemory()
        clock = 100.0
        waits = []
        scheduler.last_activity = clock
        def advance(seconds):
            nonlocal clock
            waits.append(seconds)
            clock += seconds
        with (patch("memory_idle.time.monotonic", side_effect=lambda: clock),
              patch.object(scheduler.changed, "wait", side_effect=advance)):
            scheduler.run(lambda: True, Mock(side_effect=[False, False, True]))
        self.assertEqual(waits, [90, 300, 600])
        self.assertEqual(scheduler.failures, 0)
