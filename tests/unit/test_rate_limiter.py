from concurrent.futures import ThreadPoolExecutor

import pytest

from app.api.rate_limit import TokenBucketRateLimiter


class FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_allows_within_burst_and_rejects_excess_with_positive_retry_after() -> None:
    clock = FakeClock()
    limiter = TokenBucketRateLimiter(max_requests=3, window_seconds=60, clock=clock)

    assert limiter.allow("client-1") == (True, 0)
    assert limiter.allow("client-1") == (True, 0)
    assert limiter.allow("client-1") == (True, 0)

    allowed, retry_after = limiter.allow("client-1")
    assert allowed is False
    assert retry_after == 20


def test_refills_tokens_over_time_and_caps_at_burst_limit() -> None:
    clock = FakeClock()
    limiter = TokenBucketRateLimiter(max_requests=3, window_seconds=60, clock=clock)

    for _ in range(3):
        assert limiter.allow("client-1") == (True, 0)

    # Half a token after 10s is still rejected, with 10s remaining.
    clock.advance(10.0)
    assert limiter.allow("client-1") == (False, 10)

    # Full token available after another 10s (total 20s).
    clock.advance(10.0)
    assert limiter.allow("client-1") == (True, 0)
    assert limiter.allow("client-1") == (False, 20)

    # Long idle refills up to burst capacity (3), never above it.
    clock.advance(600.0)
    assert limiter.allow("client-1") == (True, 0)
    assert limiter.allow("client-1") == (True, 0)
    assert limiter.allow("client-1") == (True, 0)
    allowed, retry_after = limiter.allow("client-1")
    assert allowed is False
    assert retry_after > 0


def test_isolates_rate_limit_buckets_across_keys() -> None:
    clock = FakeClock()
    limiter = TokenBucketRateLimiter(max_requests=2, window_seconds=10, clock=clock)

    assert limiter.allow("device-a") == (True, 0)
    assert limiter.allow("device-a") == (True, 0)
    assert limiter.allow("device-a")[0] is False

    # Key B has its own full burst capacity.
    assert limiter.allow("device-b") == (True, 0)
    assert limiter.allow("device-b") == (True, 0)
    assert limiter.allow("device-b")[0] is False


def test_reset_clears_all_buckets() -> None:
    clock = FakeClock()
    limiter = TokenBucketRateLimiter(max_requests=1, window_seconds=30, clock=clock)

    assert limiter.allow("client-1") == (True, 0)
    assert limiter.allow("client-1")[0] is False

    limiter.reset()
    assert limiter.allow("client-1") == (True, 0)


def test_bounded_key_eviction_prevents_unbounded_memory_growth() -> None:
    clock = FakeClock()
    limiter = TokenBucketRateLimiter(max_requests=1, window_seconds=10, clock=clock, max_keys=3)

    limiter.allow("k1")
    limiter.allow("k2")
    limiter.allow("k3")
    assert len(limiter._buckets) == 3

    # Adding a 4th key evicts the oldest key so size never exceeds max_keys.
    limiter.allow("k4")
    assert len(limiter._buckets) == 3
    assert "k1" not in limiter._buckets
    assert set(limiter._buckets) == {"k2", "k3", "k4"}

    # After one full window, idle keys are purged on next insertion.
    clock.advance(10.0)
    limiter.allow("k5")
    assert set(limiter._buckets) == {"k5"}


def test_validates_positive_configuration_parameters() -> None:
    with pytest.raises(ValueError, match="max_requests"):
        TokenBucketRateLimiter(max_requests=0, window_seconds=60)
    with pytest.raises(ValueError, match="window_seconds"):
        TokenBucketRateLimiter(max_requests=10, window_seconds=0)
    with pytest.raises(ValueError, match="max_keys"):
        TokenBucketRateLimiter(max_requests=10, window_seconds=60, max_keys=0)


def test_thread_safe_concurrent_requests_respect_burst_cap() -> None:
    clock = FakeClock()
    limiter = TokenBucketRateLimiter(max_requests=10, window_seconds=60, clock=clock)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: limiter.allow("shared-key")[0], range(40)))

    assert results.count(True) == 10
    assert results.count(False) == 30
