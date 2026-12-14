import threading

import numpy as np

from app.domain.errors import InferenceOverloaded
from app.domain.ports import FaceEmbedder


class BoundedFaceEmbedder(FaceEmbedder):
    """Decorator that caps concurrent CPU face inference with a bounded semaphore.

    Prevents request bursts from saturating CPU threads and growing latency queues
    unboundedly. Callers that cannot acquire a slot within `wait_ms` fail fast with
    `InferenceOverloaded`.
    """

    def __init__(
        self,
        inner: FaceEmbedder,
        *,
        max_concurrent: int = 2,
        wait_ms: int = 1000,
        retry_after: int = 1,
    ) -> None:
        if max_concurrent < 1:
            raise ValueError("max_concurrent must be at least 1")
        if wait_ms < 0:
            raise ValueError("wait_ms must be non-negative")
        if retry_after < 1:
            raise ValueError("retry_after must be at least 1")

        self._inner = inner
        self._max_concurrent = max_concurrent
        self._wait_ms = wait_ms
        self._retry_after = retry_after
        self._semaphore = threading.BoundedSemaphore(max_concurrent)

        self._stats_lock = threading.Lock()
        self._in_flight = 0
        self._acquired_total = 0
        self._rejected_total = 0

    @property
    def model_name(self) -> str:
        return self._inner.model_name

    @property
    def max_concurrent(self) -> int:
        return self._max_concurrent

    @property
    def wait_ms(self) -> int:
        return self._wait_ms

    @property
    def in_flight(self) -> int:
        """Number of embed calls currently executing inside the bulkhead."""
        with self._stats_lock:
            return self._in_flight

    @property
    def acquired_total(self) -> int:
        """Total number of calls that acquired an inference slot."""
        with self._stats_lock:
            return self._acquired_total

    @property
    def rejected_total(self) -> int:
        """Total number of calls rejected because all slots stayed busy."""
        with self._stats_lock:
            return self._rejected_total

    def embed(self, image_bytes: bytes) -> np.ndarray:
        if self._wait_ms == 0:
            acquired = self._semaphore.acquire(blocking=False)
        else:
            acquired = self._semaphore.acquire(timeout=self._wait_ms / 1000.0)

        if not acquired:
            with self._stats_lock:
                self._rejected_total += 1
            raise InferenceOverloaded(retry_after=self._retry_after)

        with self._stats_lock:
            self._in_flight += 1
            self._acquired_total += 1

        try:
            return self._inner.embed(image_bytes)
        finally:
            with self._stats_lock:
                self._in_flight -= 1
            self._semaphore.release()
