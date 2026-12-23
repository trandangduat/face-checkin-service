"""End-to-end API tests for Phase 2 Round 2: V05, V01b, V04, V06, and V03 regression."""

from __future__ import annotations

import json
import logging
import struct
import threading
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api import deps
from app.api.v1 import check_ins as check_ins_router
from app.core.config import get_settings
from app.core.security import create_access_token
from app.domain import FaceEmbedder, NoFaceDetected, Role
from app.ml import BoundedFaceEmbedder
from app.models import Base, CheckInRecordORM, FaceProfileORM, UserORM

JWT_SECRET = "phase2-round2-test-secret-do-not-use-in-production"
FAKE_MODEL_NAME = "round2-fake-model"


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    chunk_body = chunk_type + data
    checksum = zlib.crc32(chunk_body) & 0xFFFFFFFF
    return len(data).to_bytes(4, "big") + chunk_body + checksum.to_bytes(4, "big")


def _valid_png_bytes() -> bytes:
    ihdr = struct.pack(">IIBBBBB", 2, 2, 8, 6, 0, 0, 0)
    scanline = b"\x00" + b"\xff\x00\x00\xff" * 2
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(scanline * 2))
        + _png_chunk(b"IEND", b"")
    )


def _reset_caches() -> None:
    if deps.get_engine.cache_info().currsize:
        deps.get_engine().dispose()
    deps.get_session_factory.cache_clear()
    deps.get_engine.cache_clear()
    deps.get_embedder.cache_clear()
    deps.get_rate_limiter.cache_clear()
    get_settings.cache_clear()


class _StubEmbedder(FaceEmbedder):
    def __init__(
        self,
        vector: list[float] | None = None,
        *,
        error: Exception | None = None,
        on_embed=None,
    ) -> None:
        self._vector = np.asarray(vector or [1.0, 0.0], dtype=np.float32)
        self._error = error
        self._on_embed = on_embed

    @property
    def model_name(self) -> str:
        return FAKE_MODEL_NAME

    def embed(self, image_bytes: bytes) -> np.ndarray:
        if self._on_embed is not None:
            self._on_embed()
        if self._error is not None:
            raise self._error
        return self._vector


def _seed_user(*, email: str, role: str = "user", full_name: str = "Test User") -> int:
    with deps.get_session_factory()() as session:
        user = UserORM(
            email=email,
            hashed_password="not-used-in-test",
            role=role,
            full_name=full_name,
            created_at=datetime.now(UTC),
        )
        session.add(user)
        session.commit()
        return user.id


def _seed_profile(user_id: int, vector: list[float]) -> int:
    arr = np.asarray(vector, dtype="<f4")
    with deps.get_session_factory()() as session:
        profile = FaceProfileORM(
            user_id=user_id,
            embedding=np.ascontiguousarray(arr).tobytes(),
            embedding_dim=int(arr.size),
            model_name=FAKE_MODEL_NAME,
            created_at=datetime.now(UTC),
        )
        session.add(profile)
        session.commit()
        return profile.id


def _bearer_headers(user_id: int, role: Role) -> dict[str, str]:
    token = create_access_token(
        user_id=user_id,
        role=role,
        secret=JWT_SECRET,
        algorithm="HS256",
        expires_delta=timedelta(minutes=5),
    )
    return {"Authorization": f"Bearer {token}"}


def _build_app(tmp_path, monkeypatch, **env_overrides: str):
    db_file = tmp_path / "round2.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file.as_posix()}")
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("JWT_ALGORITHM", "HS256")
    for key, value in env_overrides.items():
        monkeypatch.setenv(key, value)
    _reset_caches()
    from app.main import create_app

    app = create_app()
    Base.metadata.create_all(bind=deps.get_engine())
    return app


@pytest.fixture(autouse=True)
def _cleanup_after_test():
    yield
    _reset_caches()


def test_v05_history_routes_never_load_embedder_and_post_detaches_db_during_embed(
    tmp_path, monkeypatch
) -> None:
    app = _build_app(tmp_path, monkeypatch)
    admin_id = _seed_user(email="admin@example.com", role="admin", full_name="Admin")
    user_id = _seed_user(email="member@example.com", role="user", full_name="Member One")
    _seed_profile(user_id, [1.0, 0.0])

    # Track active SQLAlchemy sessions to prove none is open during embed().
    active_sessions = {"count": 0}
    sessions_seen_during_embed: list[int] = []
    original_init = Session.__init__
    original_close = Session.close

    def tracked_init(self, *args, **kwargs):
        active_sessions["count"] += 1
        return original_init(self, *args, **kwargs)

    def tracked_close(self, *args, **kwargs):
        active_sessions["count"] -= 1
        return original_close(self, *args, **kwargs)

    monkeypatch.setattr(Session, "__init__", tracked_init)
    monkeypatch.setattr(Session, "close", tracked_close)

    embedder_factory_calls = {"count": 0}
    stub = _StubEmbedder(
        [1.0, 0.0],
        on_embed=lambda: sessions_seen_during_embed.append(active_sessions["count"]),
    )

    def counting_embedder():
        embedder_factory_calls["count"] += 1
        return stub

    app.dependency_overrides[deps.get_embedder] = counting_embedder
    monkeypatch.setattr(check_ins_router, "get_embedder", counting_embedder)

    with TestClient(app) as client:
        headers = _bearer_headers(admin_id, Role.ADMIN)

        # GET /checkins must NEVER call get_embedder().
        assert client.get("/api/v1/checkins", headers=headers).status_code == 200
        assert embedder_factory_calls["count"] == 0
        assert deps.get_embedder_loaded() is False

        # POST /checkins runs embed() with 0 active DB sessions, then commits & resolves full_name.
        post_resp = client.post(
            "/api/v1/checkins",
            files={"image": ("face.png", _valid_png_bytes(), "image/png")},
        )
        assert post_resp.status_code == 201
        body = post_resp.json()
        assert body["full_name"] == "Member One"
        assert sessions_seen_during_embed == [0]
        assert embedder_factory_calls["count"] == 1

        # GET/{id} and DELETE/{id} must also NEVER call get_embedder().
        record_id = body["id"]
        assert client.get(f"/api/v1/checkins/{record_id}", headers=headers).status_code == 200
        assert client.delete(f"/api/v1/checkins/{record_id}", headers=headers).status_code == 204
        assert embedder_factory_calls["count"] == 1


def test_v01b_bulkhead_returns_503_with_retry_after_and_logs_rejection(
    tmp_path, monkeypatch, caplog
) -> None:
    app = _build_app(
        tmp_path,
        monkeypatch,
        INFERENCE_BULKHEAD_ENABLED="true",
        INFERENCE_MAX_CONCURRENT="1",
        INFERENCE_WAIT_MS="20",
    )
    user_id = _seed_user(email="bulkhead@example.com", full_name="Bulkhead User")
    _seed_profile(user_id, [1.0, 0.0])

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
            files={"image": ("face.png", _valid_png_bytes(), "image/png")},
        )
        assert entered.wait(timeout=5.0)

        rejected = client.post(
            "/api/v1/checkins",
            files={"image": ("face.png", _valid_png_bytes(), "image/png")},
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


def test_v04_device_lifecycle_auth_and_rate_limiting(tmp_path, monkeypatch) -> None:
    app = _build_app(
        tmp_path,
        monkeypatch,
        REQUIRE_DEVICE_KEY="true",
        RATE_LIMIT_ENABLED="true",
        RATE_LIMIT_REQUESTS="2",
        RATE_LIMIT_WINDOW_SECONDS="60",
    )
    admin_id = _seed_user(email="sec-admin@example.com", role="admin", full_name="Sec Admin")
    user_id = _seed_user(email="kiosk-user@example.com", role="user", full_name="Kiosk User")
    _seed_profile(user_id, [1.0, 0.0])
    monkeypatch.setattr(check_ins_router, "get_embedder", lambda: _StubEmbedder([1.0, 0.0]))

    admin_headers = _bearer_headers(admin_id, Role.ADMIN)
    user_headers = _bearer_headers(user_id, Role.USER)

    with TestClient(app) as client:
        # Non-admin cannot create devices.
        forbidden = client.post(
            "/api/v1/devices",
            json={"name": "Lobby Kiosk"},
            headers=user_headers,
        )
        assert forbidden.status_code == 403

        # Admin creates a device and receives the plaintext API key once.
        created = client.post(
            "/api/v1/devices",
            json={"name": "Lobby Kiosk"},
            headers=admin_headers,
        )
        assert created.status_code == 201
        device_body = created.json()
        device_id = device_body["id"]
        raw_key = device_body["api_key"]
        assert raw_key.startswith("fck_")

        listed = client.get("/api/v1/devices", headers=admin_headers)
        assert listed.status_code == 200
        assert len(listed.json()) == 1
        assert "api_key" not in listed.json()[0]

        # Missing or wrong key -> 401.
        missing_key = client.post(
            "/api/v1/checkins",
            files={"image": ("face.png", _valid_png_bytes(), "image/png")},
        )
        assert missing_key.status_code == 401
        assert missing_key.json()["error"] == "DeviceUnauthorized"

        bad_key = client.post(
            "/api/v1/checkins",
            headers={"X-Device-Key": "fck_invalid"},
            files={"image": ("face.png", _valid_png_bytes(), "image/png")},
        )
        assert bad_key.status_code == 401

        # Valid key succeeds up to the burst limit (2), then 3rd request hits 429 + Retry-After.
        for _ in range(2):
            ok_resp = client.post(
                "/api/v1/checkins",
                headers={"X-Device-Key": raw_key},
                files={"image": ("face.png", _valid_png_bytes(), "image/png")},
            )
            assert ok_resp.status_code == 201

        limited = client.post(
            "/api/v1/checkins",
            headers={"X-Device-Key": raw_key},
            files={"image": ("face.png", _valid_png_bytes(), "image/png")},
        )
        assert limited.status_code == 429
        assert int(limited.headers["retry-after"]) >= 1
        assert limited.json()["error"] == "RateLimitExceeded"

        # Revoke device -> 200, second revoke -> 409, subsequent check-in -> 401.
        revoked = client.post(f"/api/v1/devices/{device_id}/revoke", headers=admin_headers)
        assert revoked.status_code == 200
        assert revoked.json()["is_active"] is False

        revoked_again = client.post(f"/api/v1/devices/{device_id}/revoke", headers=admin_headers)
        assert revoked_again.status_code == 409
        assert revoked_again.json()["error"] == "DeviceAlreadyRevoked"

        deps.get_rate_limiter().reset()
        after_revoke = client.post(
            "/api/v1/checkins",
            headers={"X-Device-Key": raw_key},
            files={"image": ("face.png", _valid_png_bytes(), "image/png")},
        )
        assert after_revoke.status_code == 401


def test_v06_health_probes_and_request_id_header(tmp_path, monkeypatch, caplog) -> None:
    app = _build_app(tmp_path, monkeypatch)
    user_id = _seed_user(email="cache-metric@example.com", full_name="Cache Metric User")
    _seed_profile(user_id, [1.0, 0.0])
    monkeypatch.setattr(check_ins_router, "get_embedder", lambda: _StubEmbedder([1.0, 0.0]))

    with caplog.at_level(logging.INFO, logger="app.access"), TestClient(app) as client:
        live = client.get("/health/live", headers={"X-Request-Id": "req-round2-001"})
        assert live.status_code == 200
        assert live.json() == {"status": "alive"}
        assert live.headers["x-request-id"] == "req-round2-001"

        ready = client.get("/health/ready")
        assert ready.status_code == 200
        assert ready.json() == {
            "status": "ready",
            "checks": {"database": "ok", "embedder_loaded": False},
        }
        assert len(ready.headers["x-request-id"]) == 32

        # Cold gallery read logs cache_hit=False; warm second read logs cache_hit=True.
        assert (
            client.post(
                "/api/v1/checkins",
                files={"image": ("face.png", _valid_png_bytes(), "image/png")},
            ).status_code
            == 201
        )
        assert (
            client.post(
                "/api/v1/checkins",
                files={"image": ("face.png", _valid_png_bytes(), "image/png")},
            ).status_code
            == 201
        )

    checkin_logs = [
        json.loads(record.getMessage())
        for record in caplog.records
        if record.name == "app.access"
        and json.loads(record.getMessage())["path"] == "/api/v1/checkins"
    ]
    assert [entry["cache_hit"] for entry in checkin_logs] == [False, True]


def test_v03_regression_no_face_unmatched_audit_and_unexpected_error_rollback(
    tmp_path, monkeypatch
) -> None:
    app = _build_app(tmp_path, monkeypatch)
    user_id = _seed_user(email="v03@example.com", full_name="V03 User")
    _seed_profile(user_id, [1.0, 0.0])

    with TestClient(app, raise_server_exceptions=False) as client:
        # NoFaceDetected -> 422 + 1 persisted audit row.
        monkeypatch.setattr(
            check_ins_router,
            "get_embedder",
            lambda: _StubEmbedder(error=NoFaceDetected("No face detected")),
        )
        no_face_resp = client.post(
            "/api/v1/checkins",
            files={"image": ("face.png", _valid_png_bytes(), "image/png")},
        )
        assert no_face_resp.status_code == 422
        assert isinstance(no_face_resp.json()["record_id"], int)

        # UnmatchedFace -> 404 + 1 persisted audit row.
        monkeypatch.setattr(check_ins_router, "get_embedder", lambda: _StubEmbedder([0.0, 1.0]))
        unmatched_resp = client.post(
            "/api/v1/checkins",
            files={"image": ("face.png", _valid_png_bytes(), "image/png")},
        )
        assert unmatched_resp.status_code == 404
        assert isinstance(unmatched_resp.json()["record_id"], int)

        # Unexpected runtime error during DB phase -> 500 and rollback (no 3rd audit row).
        monkeypatch.setattr(check_ins_router, "get_embedder", lambda: _StubEmbedder([1.0, 0.0]))
        monkeypatch.setattr(
            "app.repositories.check_in_repository.SQLAlchemyCheckInRepository.get_user_full_name",
            lambda self, uid: (_ for _ in ()).throw(RuntimeError("boom after flush")),
        )
        failed_resp = client.post(
            "/api/v1/checkins",
            files={"image": ("face.png", _valid_png_bytes(), "image/png")},
        )
        assert failed_resp.status_code == 500

    with deps.get_session_factory()() as session:
        statuses = list(
            session.scalars(select(CheckInRecordORM.status).order_by(CheckInRecordORM.id)).all()
        )
    assert statuses == ["no_face", "unmatched"]
