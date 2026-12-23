import threading

import numpy as np

from app.domain.errors import InferenceOverloaded
from app.domain.ports import FaceEmbedder


class BoundedFaceEmbedder(FaceEmbedder):
    """Cap concurrent CPU face embeddings with a BoundedSemaphore.

    If all slots stay busy past `wait_ms`, fail fast with `InferenceOverloaded`
    so heavy POST /checkins bursts don't starve GET endpoints.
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

    @property
    def model_name(self) -> str:
        return self._inner.model_name

    @property
    def max_concurrent(self) -> int:
        return self._max_concurrent

    @property
    def wait_ms(self) -> int:
        return self._wait_ms

    def embed(self, image_bytes: bytes) -> np.ndarray:
        if self._wait_ms == 0:
            acquired = self._semaphore.acquire(blocking=False)
        else:
            acquired = self._semaphore.acquire(timeout=self._wait_ms / 1000.0)

        if not acquired:
            raise InferenceOverloaded(retry_after=self._retry_after)

        try:
            return self._inner.embed(image_bytes)
        finally:
            self._semaphore.release()
