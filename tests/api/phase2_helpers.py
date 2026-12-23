# shared helpers for phase 2 api tests

from __future__ import annotations

import struct
import zlib
from datetime import UTC, datetime, timedelta

import numpy as np

from app.api import deps
from app.core.config import get_settings
from app.core.security import create_access_token
from app.domain import FaceEmbedder, Role
from app.models import Base, FaceProfileORM, UserORM

JWT_SECRET = "phase2-round2-test-secret-do-not-use-in-production"
FAKE_MODEL_NAME = "round2-fake-model"


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    chunk_body = chunk_type + data
    checksum = zlib.crc32(chunk_body) & 0xFFFFFFFF
    return len(data).to_bytes(4, "big") + chunk_body + checksum.to_bytes(4, "big")


def valid_png_bytes() -> bytes:
    ihdr = struct.pack(">IIBBBBB", 2, 2, 8, 6, 0, 0, 0)
    scanline = b"\x00" + b"\xff\x00\x00\xff" * 2
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(scanline * 2))
        + _png_chunk(b"IEND", b"")
    )


def reset_caches() -> None:
    if deps.get_engine.cache_info().currsize:
        deps.get_engine().dispose()
    deps.get_session_factory.cache_clear()
    deps.get_engine.cache_clear()
    deps.get_embedder.cache_clear()
    deps.get_rate_limiter.cache_clear()
    get_settings.cache_clear()


class StubEmbedder(FaceEmbedder):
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


def seed_user(*, email: str, role: str = "user", full_name: str = "Test User") -> int:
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


def seed_profile(user_id: int, vector: list[float]) -> int:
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


def bearer_headers(user_id: int, role: Role) -> dict[str, str]:
    token = create_access_token(
        user_id=user_id,
        role=role,
        secret=JWT_SECRET,
        algorithm="HS256",
        expires_delta=timedelta(minutes=5),
    )
    return {"Authorization": f"Bearer {token}"}


def build_app(tmp_path, monkeypatch, **env_overrides: str):
    db_file = tmp_path / "round2.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file.as_posix()}")
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("JWT_ALGORITHM", "HS256")
    for key, value in env_overrides.items():
        monkeypatch.setenv(key, value)
    reset_caches()
    from app.main import create_app

    app = create_app()
    Base.metadata.create_all(bind=deps.get_engine())
    return app
