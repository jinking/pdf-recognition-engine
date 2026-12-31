"""Process-wide request pacing and concurrency limits for cloud providers."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager


class RequestGate:
    def __init__(self, minimum_interval_seconds: float = 0.2, max_concurrent: int = 1):
        if minimum_interval_seconds < 0:
            raise ValueError("minimum_interval_seconds must be non-negative")
        if max_concurrent < 1:
            raise ValueError("max_concurrent must be positive")
        self.minimum_interval_seconds = minimum_interval_seconds
        self._semaphore = threading.BoundedSemaphore(max_concurrent)
        self._schedule_lock = threading.Lock()
        self._next_start = 0.0

    @contextmanager
    def request(self) -> Iterator[None]:
        self._semaphore.acquire()
        try:
            with self._schedule_lock:
                now = time.monotonic()
                scheduled = max(now, self._next_start)
                self._next_start = scheduled + self.minimum_interval_seconds
            delay = scheduled - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            yield
        finally:
            self._semaphore.release()


_registry_lock = threading.Lock()
_gates: dict[tuple[str, float, int], RequestGate] = {}


def request_gate(
    provider: str,
    minimum_interval_seconds: float = 0.2,
    max_concurrent: int = 1,
) -> RequestGate:
    key = (provider, minimum_interval_seconds, max_concurrent)
    with _registry_lock:
        gate = _gates.get(key)
        if gate is None:
            gate = RequestGate(minimum_interval_seconds, max_concurrent)
            _gates[key] = gate
        return gate
