"""Run optional long-term memory inference only during gaps between foreground turns."""
import threading
import time
from contextlib import contextmanager

from cancellation import CancellationRegistry, RequestCancelled, bind_cancellation


class IdleMemory:
    def __init__(self, idle_seconds=90):
        self.idle_seconds = idle_seconds
        self.changed = threading.Condition()
        self.active = 0
        self.last_activity = time.monotonic()
        self.failures = 0
        self.retry_at = 0.0
        self.worker_token = None
        self.registry = CancellationRegistry()
        self.releasing = False
        self.paused = False

    @contextmanager
    def foreground(self):
        with self.changed:
            self.changed.wait_for(lambda: not self.releasing)
            self.active += 1
            self.paused = False
            token = self.worker_token
        if token:
            token.cancel()
        try:
            yield
        finally:
            with self.changed:
                self.active -= 1
                self.last_activity = time.monotonic()
                self.changed.notify_all()

    def release(self, unload):
        with self.changed:
            if self.active or self.releasing:
                return False
            self.releasing = self.paused = True
            token = self.worker_token
            self.changed.notify_all()
        try:
            if token:
                token.cancel()
            unload()
            return True
        finally:
            with self.changed:
                self.releasing = False
                self.changed.notify_all()

    def run(self, eligible, summarize):
        while True:
            with self.changed:
                while not self.paused:
                    delay = max(self.last_activity + self.idle_seconds, self.retry_at) - time.monotonic()
                    if not self.active and delay <= 0:
                        break
                    self.changed.wait(None if self.active else delay)
                if self.paused or not eligible():
                    return
                token = self.worker_token = self.registry.register("idle-memory")
            try:
                with bind_cancellation(token, registry=self.registry):
                    succeeded = summarize()
            except RequestCancelled:
                continue
            finally:
                with self.changed:
                    self.registry.unregister(token)
                    self.worker_token = None
            if token.is_cancelled:
                continue
            with self.changed:
                self.failures = 0 if succeeded else min(5, self.failures + 1)
                self.retry_at = 0 if succeeded else time.monotonic() + min(3600, 300 * 2 ** (self.failures - 1))
            if succeeded:
                return
