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
    """Thread-safe, bounded in-memory token-bucket rate limiter.

    Each key starts with a burst capacity of ``max_requests`` tokens that refills
    continuously at ``max_requests / window_seconds`` tokens per second.

    Single-instance limitation:
        Bucket state lives in local process memory. When running multiple Uvicorn
        workers or horizontally scaled application replicas, each process enforces
        its own independent quota. For multi-worker or multi-instance production
        deployments, enforce rate limits at the reverse proxy (e.g. Nginx) or back
        the limiter with a shared store such as Redis.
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
        """Consume one token for ``key`` if available.

        Returns ``(True, 0)`` when allowed, or ``(False, retry_after_seconds)``
        with a positive integer number of seconds until at least one token refills.
        """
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
        """Clear all tracked rate-limit buckets."""
        with self._lock:
            self._buckets.clear()

    def _evict_if_full(self, now: float) -> None:
        """Keep memory bounded by purging idle buckets first, then oldest LRU keys."""
        if len(self._buckets) < self._max_keys:
            return

        # Buckets idle for at least one full window have already refilled to capacity.
        idle_keys = [
            existing_key
            for existing_key, existing_bucket in self._buckets.items()
            if (now - existing_bucket.last_refill) >= self._window_seconds
        ]
        for existing_key in idle_keys:
            del self._buckets[existing_key]

        while len(self._buckets) >= self._max_keys:
            self._buckets.popitem(last=False)
