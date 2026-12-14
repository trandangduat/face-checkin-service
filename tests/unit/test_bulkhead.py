import threading
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest

from app.domain.errors import InferenceOverloaded, NoFaceDetected
from app.domain.ports import FaceEmbedder
from app.ml.bulkhead import BoundedFaceEmbedder


class BlockingEmbedder(FaceEmbedder):
    """Test stub that blocks inside `embed()` until released, tracking max concurrency."""

    def __init__(self, *, model_name: str = "buffalo_s") -> None:
        self._model_name = model_name
        self.entered = threading.Event()
        self.release = threading.Event()
        self._lock = threading.Lock()
        self.active = 0
        self.peak_active = 0
        self.entered_count = 0

    @property
    def model_name(self) -> str:
        return self._model_name

    def embed(self, image_bytes: bytes) -> np.ndarray:
        with self._lock:
            self.active += 1
            self.entered_count += 1
            self.peak_active = max(self.peak_active, self.active)
            self.entered.set()
        try:
            assert self.release.wait(timeout=5.0), "Test timed out waiting to release embedder"
            return np.array([1.0, 0.0], dtype=np.float32)
        finally:
            with self._lock:
                self.active -= 1


class FailingEmbedder(FaceEmbedder):
    def __init__(self, error: Exception) -> None:
        self._error = error
        self.calls = 0

    @property
    def model_name(self) -> str:
        return "buffalo_s"

    def embed(self, image_bytes: bytes) -> np.ndarray:
        self.calls += 1
        if self.calls == 1:
            raise self._error
        return np.array([0.6, 0.8], dtype=np.float32)


def test_bulkhead_validates_configuration() -> None:
    stub = BlockingEmbedder()
    with pytest.raises(ValueError, match="max_concurrent"):
        BoundedFaceEmbedder(stub, max_concurrent=0)
    with pytest.raises(ValueError, match="wait_ms"):
        BoundedFaceEmbedder(stub, wait_ms=-1)
    with pytest.raises(ValueError, match="retry_after"):
        BoundedFaceEmbedder(stub, retry_after=0)


def test_bulkhead_caps_concurrency_and_tracks_counters() -> None:
    inner = BlockingEmbedder()
    bulkhead = BoundedFaceEmbedder(inner, max_concurrent=2, wait_ms=2000)
    assert bulkhead.model_name == "buffalo_s"
    assert bulkhead.max_concurrent == 2
    assert bulkhead.wait_ms == 2000

    entered_two = threading.Barrier(3)

    class BarrierEmbedder(FaceEmbedder):
        def __init__(self) -> None:
            self._lock = threading.Lock()
            self.active = 0
            self.peak_active = 0
            self.release = threading.Event()
            self.calls = 0

        @property
        def model_name(self) -> str:
            return "buffalo_s"

        def embed(self, image_bytes: bytes) -> np.ndarray:
            with self._lock:
                self.active += 1
                self.peak_active = max(self.peak_active, self.active)
                call_no = self.calls
                self.calls += 1
            if call_no < 2:
                entered_two.wait(timeout=5.0)
                assert self.release.wait(timeout=5.0)
            try:
                return np.array([1.0, 0.0], dtype=np.float32)
            finally:
                with self._lock:
                    self.active -= 1

    barrier_inner = BarrierEmbedder()
    bounded = BoundedFaceEmbedder(barrier_inner, max_concurrent=2, wait_ms=2000)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(bounded.embed, b"img") for _ in range(4)]
        entered_two.wait(timeout=5.0)

        assert bounded.in_flight == 2
        assert bounded.acquired_total == 2
        assert bounded.rejected_total == 0

        barrier_inner.release.set()
        results = [future.result(timeout=5.0) for future in futures]

    assert len(results) == 4
    assert barrier_inner.peak_active == 2
    assert bounded.in_flight == 0
    assert bounded.acquired_total == 4
    assert bounded.rejected_total == 0


@pytest.mark.parametrize("wait_ms", [0, 30])
def test_bulkhead_rejects_with_inference_overloaded_when_saturated(wait_ms: int) -> None:
    inner = BlockingEmbedder()
    bulkhead = BoundedFaceEmbedder(inner, max_concurrent=1, wait_ms=wait_ms, retry_after=2)

    with ThreadPoolExecutor(max_workers=2) as pool:
        holder = pool.submit(bulkhead.embed, b"first")
        assert inner.entered.wait(timeout=5.0)
        assert bulkhead.in_flight == 1

        with pytest.raises(InferenceOverloaded) as caught:
            bulkhead.embed(b"second")

        assert caught.value.retry_after == 2
        assert bulkhead.rejected_total == 1
        assert bulkhead.acquired_total == 1

        inner.release.set()
        holder.result(timeout=5.0)

    assert bulkhead.in_flight == 0
    assert bulkhead.acquired_total == 1
    assert bulkhead.rejected_total == 1


@pytest.mark.parametrize("error", [NoFaceDetected(), RuntimeError("onnx crash")])
def test_bulkhead_always_releases_slot_on_exception(error: Exception) -> None:
    inner = FailingEmbedder(error)
    bulkhead = BoundedFaceEmbedder(inner, max_concurrent=1, wait_ms=0)

    with pytest.raises(type(error)):
        bulkhead.embed(b"bad")

    assert bulkhead.in_flight == 0
    assert bulkhead.acquired_total == 1
    assert bulkhead.rejected_total == 0

    # Slot must be available for the next request.
    embedding = bulkhead.embed(b"good")
    np.testing.assert_allclose(embedding, np.array([0.6, 0.8], dtype=np.float32))
    assert bulkhead.in_flight == 0
    assert bulkhead.acquired_total == 2
