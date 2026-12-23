import math
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

_EPSILON = 1e-9


@dataclass(slots=True)
class _TokenBucket:
    tokens: float
    last_refill: float


class TokenBucketRateLimiter:
    """In-memory token-bucket rate limiter (per process only).

    If running multiple workers/replicas, enforce limits at the reverse proxy
    or move state to Redis.
    """

    def __init__(
        self,
        max_requests: int,
        window_seconds: int,
        clock: Callable[[], float] = time.monotonic,
        *,
        max_keys: int = 10_000,
    ) -> None:
        if max_requests <= 0:
            raise ValueError("max_requests must be positive")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be positive")
        if max_keys <= 0:
            raise ValueError("max_keys must be positive")

        self._max_requests = float(max_requests)
        self._window_seconds = float(window_seconds)
        self._refill_rate = self._max_requests / self._window_seconds
        self._clock = clock
        self._max_keys = max_keys
        self._buckets: OrderedDict[str, _TokenBucket] = OrderedDict()
        self._lock = threading.Lock()

    def allow(self, key: str) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        with self._lock:
            now = self._clock()
            bucket = self._buckets.get(key)
            if bucket is not None:
                elapsed = max(0.0, now - bucket.last_refill)
                bucket.tokens = min(
                    self._max_requests,
                    bucket.tokens + elapsed * self._refill_rate,
                )
                bucket.last_refill = now
                self._buckets.move_to_end(key)
            else:
                self._evict_if_full(now)
                bucket = _TokenBucket(tokens=self._max_requests, last_refill=now)
                self._buckets[key] = bucket

            if bucket.tokens + _EPSILON >= 1.0:
                bucket.tokens = max(0.0, bucket.tokens - 1.0)
                return True, 0

            deficit = max(0.0, 1.0 - bucket.tokens)
            retry_after = max(1, math.ceil((deficit / self._refill_rate) - _EPSILON))
            return False, retry_after

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()

    def _evict_if_full(self, now: float) -> None:
        if len(self._buckets) < self._max_keys:
            return

        # Idle buckets have already refilled to capacity and are safe to drop first.
        idle_keys = [
            existing_key
            for existing_key, existing_bucket in self._buckets.items()
            if (now - existing_bucket.last_refill) >= self._window_seconds
        ]
        for existing_key in idle_keys:
            del self._buckets[existing_key]

        while len(self._buckets) >= self._max_keys:
            self._buckets.popitem(last=False)
