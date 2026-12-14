import os
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from app.ml import InsightFaceEmbedder, insightface_embedder
from scripts.sample_images import face_image_bytes


def _synthetic_png() -> bytes:
    ok, encoded = cv2.imencode(".png", np.full((8, 8, 3), 127, dtype=np.uint8))
    assert ok
    return encoded.tobytes()


def test_v01_embedder_restricts_insightface_to_detection_and_recognition(monkeypatch) -> None:
    """Verify V01 module pruning is always wired without needing model downloads."""
    init_kwargs: list[dict[str, object]] = []
    prepare_kwargs: list[dict[str, object]] = []
    get_calls: list[int] = []

    class RecordingFaceAnalysis:
        def __init__(self, **kwargs: object) -> None:
            init_kwargs.append(kwargs)

        def prepare(self, **kwargs: object) -> None:
            prepare_kwargs.append(kwargs)

        def get(self, image: np.ndarray, max_num: int = 0) -> list[SimpleNamespace]:
            get_calls.append(max_num)
            return [SimpleNamespace(embedding=np.array([3.0, 4.0], dtype=np.float32))]

    monkeypatch.setattr(insightface_embedder, "FaceAnalysis", RecordingFaceAnalysis)

    embedder = InsightFaceEmbedder(model_name="buffalo_s")
    embedding = embedder.embed(_synthetic_png())

    assert init_kwargs == [
        {
            "name": "buffalo_s",
            "root": "~/.insightface",
            "allowed_modules": ["detection", "recognition"],
            "providers": ["CPUExecutionProvider"],
        }
    ]
    assert prepare_kwargs == [{"ctx_id": 0, "det_size": (640, 640)}]
    assert get_calls == [2]
    np.testing.assert_allclose(embedding, np.array([0.6, 0.8], dtype=np.float32))


@pytest.mark.real_model
@pytest.mark.skipif(
    os.getenv("RUN_REAL_MODEL_TESTS") != "1",
    reason="set RUN_REAL_MODEL_TESTS=1 after downloading the official buffalo_s model",
)
def test_v01_two_module_embedding_matches_five_module_pack() -> None:
    """Compare full 5-module pack vs pruned 2-module embedder on the real sample face."""
    from insightface.app import FaceAnalysis

    image_bytes = face_image_bytes()

    full_pack = FaceAnalysis(name="buffalo_s", providers=["CPUExecutionProvider"])
    full_pack.prepare(ctx_id=0, det_size=(640, 640))
    full_embedding = InsightFaceEmbedder(analysis=full_pack).embed(image_bytes)

    pruned_embedding = InsightFaceEmbedder(model_name="buffalo_s").embed(image_bytes)

    assert full_embedding.shape == (512,)
    assert pruned_embedding.shape == (512,)
    assert pruned_embedding.dtype == np.float32

    cosine_similarity = float(np.dot(full_embedding, pruned_embedding))
    assert cosine_similarity >= 0.99999
