# phase 2 regression api tests (v01b bulkhead, v03 audit rollback)

from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api import deps
from app.api.v1 import check_ins as check_ins_router
from app.domain import FaceEmbedder, NoFaceDetected
from app.ml import BoundedFaceEmbedder
from app.models import CheckInRecordORM
from tests.api.phase2_helpers import (
    FAKE_MODEL_NAME,
    StubEmbedder,
    build_app,
    reset_caches,
    seed_profile,
    seed_user,
    valid_png_bytes,
)


@pytest.fixture(autouse=True)
def _cleanup():
    yield
    reset_caches()


def test_v01b_bulkhead_returns_503_with_retry_after_and_logs_rejection(
    tmp_path, monkeypatch, caplog
) -> None:
    app = build_app(
        tmp_path,
        monkeypatch,
        INFERENCE_BULKHEAD_ENABLED="true",
        INFERENCE_MAX_CONCURRENT="1",
        INFERENCE_WAIT_MS="20",
    )
    user_id = seed_user(email="bulkhead@example.com", full_name="Bulkhead User")
    seed_profile(user_id, [1.0, 0.0])

    entered = threading.Event()
    release = threading.Event()

    class BlockingInner(FaceEmbedder):
        @property
        def model_name(self) -> str:
            return FAKE_MODEL_NAME

        def embed(self, image_bytes: bytes) -> np.ndarray:
            entered.set()
            assert release.wait(timeout=5.0)
            return np.array([1.0, 0.0], dtype=np.float32)

    bounded = BoundedFaceEmbedder(BlockingInner(), max_concurrent=1, wait_ms=20, retry_after=2)
    monkeypatch.setattr(check_ins_router, "get_embedder", lambda: bounded)

    with (
        caplog.at_level(logging.INFO, logger="app.access"),
        TestClient(app) as client,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        first_future = pool.submit(
            client.post,
            "/api/v1/checkins",
            files={"image": ("face.png", valid_png_bytes(), "image/png")},
        )
        assert entered.wait(timeout=5.0)

        rejected = client.post(
            "/api/v1/checkins",
            files={"image": ("face.png", valid_png_bytes(), "image/png")},
        )
        release.set()
        first_resp = first_future.result(timeout=5.0)

    assert first_resp.status_code == 201
    assert rejected.status_code == 503
    assert rejected.headers["retry-after"] == "2"
    assert rejected.json()["error"] == "InferenceOverloaded"

    access_events = [json.loads(record.getMessage()) for record in caplog.records]
    rejected_logs = [event for event in access_events if event["status"] == 503]
    assert len(rejected_logs) == 1
    assert rejected_logs[0]["bulkhead_rejected"] is True
    assert "embed_ms" in rejected_logs[0]


def test_v03_regression_no_face_unmatched_audit_and_unexpected_error_rollback(
    tmp_path, monkeypatch
) -> None:
    app = build_app(tmp_path, monkeypatch)
    user_id = seed_user(email="v03@example.com", full_name="V03 User")
    seed_profile(user_id, [1.0, 0.0])

    with TestClient(app, raise_server_exceptions=False) as client:
        monkeypatch.setattr(
            check_ins_router,
            "get_embedder",
            lambda: StubEmbedder(error=NoFaceDetected("No face detected")),
        )
        no_face_resp = client.post(
            "/api/v1/checkins",
            files={"image": ("face.png", valid_png_bytes(), "image/png")},
        )
        assert no_face_resp.status_code == 422
        assert isinstance(no_face_resp.json()["record_id"], int)

        monkeypatch.setattr(check_ins_router, "get_embedder", lambda: StubEmbedder([0.0, 1.0]))
        unmatched_resp = client.post(
            "/api/v1/checkins",
            files={"image": ("face.png", valid_png_bytes(), "image/png")},
        )
        assert unmatched_resp.status_code == 404
        assert isinstance(unmatched_resp.json()["record_id"], int)

        monkeypatch.setattr(check_ins_router, "get_embedder", lambda: StubEmbedder([1.0, 0.0]))
        monkeypatch.setattr(
            "app.repositories.check_in_repository.SQLAlchemyCheckInRepository.get_user_full_name",
            lambda self, uid: (_ for _ in ()).throw(RuntimeError("boom after flush")),
        )
        failed_resp = client.post(
            "/api/v1/checkins",
            files={"image": ("face.png", valid_png_bytes(), "image/png")},
        )
        assert failed_resp.status_code == 500

    with deps.get_session_factory()() as session:
        statuses = list(
            session.scalars(select(CheckInRecordORM.status).order_by(CheckInRecordORM.id)).all()
        )
    assert statuses == ["no_face", "unmatched"]
