import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.domain.embeddings import normalize_embedding
from app.domain.entities import FaceProfile, Role, User
from app.domain.errors import UnmatchedFace
from app.domain.ports import FaceEmbedder
from app.models import Base, FaceProfileORM
from app.repositories import (
    SQLAlchemyCheckInRepository,
    SQLAlchemyFaceProfileRepository,
    SQLAlchemyUserRepository,
)
from app.services import CheckInService


class _FixedEmbedder(FaceEmbedder):
    def __init__(self, vector: np.ndarray, *, model_name: str = "buffalo_s") -> None:
        self._vector = vector
        self._model_name = model_name

    @property
    def model_name(self) -> str:
        return self._model_name

    def embed(self, image_bytes: bytes) -> np.ndarray:
        return self._vector


def _make_session_factory(tmp_path: Path) -> tuple[sessionmaker[Session], object]:
    db_path = tmp_path / "gallery_cache.db"
    engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False, autoflush=False), engine


def _seed_user(session: Session, email: str) -> User:
    repo = SQLAlchemyUserRepository(session)
    user = repo.add(
        User(
            id=None,
            email=email,
            hashed_password="hash",
            role=Role.USER,
            full_name="Test User",
            created_at=datetime.now(UTC),
        )
    )
    session.commit()
    return user


def _seed_profile(
    session: Session,
    user_id: int,
    vector: np.ndarray,
    *,
    model_name: str = "buffalo_s",
) -> FaceProfile:
    repo = SQLAlchemyFaceProfileRepository(session)
    profile = repo.add(
        FaceProfile(
            id=None,
            user_id=user_id,
            embedding=vector,
            model_name=model_name,
            created_at=datetime.now(UTC),
        )
    )
    session.commit()
    return profile


def test_gallery_cache_reuses_matrix_and_invalidates_on_mutations(tmp_path: Path) -> None:
    factory, engine = _make_session_factory(tmp_path)
    try:
        v1 = normalize_embedding(np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32))
        v2 = normalize_embedding(np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32))

        with factory() as s:
            u1 = _seed_user(s, "u1@example.com")
            u2 = _seed_user(s, "u2@example.com")
            assert u1.id is not None and u2.id is not None
            p1 = _seed_profile(s, u1.id, v1)

        with factory() as s:
            repo = SQLAlchemyFaceProfileRepository(s)
            m1 = repo.get_candidate_matrix(model_name="buffalo_s", embedding_dim=4)
        with factory() as s:
            repo = SQLAlchemyFaceProfileRepository(s)
            m2 = repo.get_candidate_matrix(model_name="buffalo_s", embedding_dim=4)

        assert m1 is not None
        assert m1 is m2  # Exact same cached object on hit

        # Add second profile -> cache must invalidate and include p2
        with factory() as s:
            assert u2.id is not None
            p2 = _seed_profile(s, u2.id, v2)

        with factory() as s:
            svc = CheckInService(
                SQLAlchemyCheckInRepository(s),
                SQLAlchemyFaceProfileRepository(s),
                _FixedEmbedder(v2),
                threshold=0.4,
            )
            record = svc.check_in(b"img")
            s.commit()
            assert record.user_id == u2.id
            assert record.matched_face_profile_id == p2.id

        # Delete p2 -> cache must invalidate and stop matching v2
        with factory() as s:
            assert p2.id is not None
            SQLAlchemyFaceProfileRepository(s).delete(p2.id)
            s.commit()

        with factory() as s:
            svc = CheckInService(
                SQLAlchemyCheckInRepository(s),
                SQLAlchemyFaceProfileRepository(s),
                _FixedEmbedder(v2),
                threshold=0.4,
            )
            with pytest.raises(UnmatchedFace):
                svc.check_in(b"img")

        # Delete u1 (cascade delete of p1) -> cache must return None
        with factory() as s:
            assert u1.id is not None and p1.id is not None
            SQLAlchemyUserRepository(s).delete(u1.id)
            s.commit()

        with factory() as s:
            assert (
                SQLAlchemyFaceProfileRepository(s).get_candidate_matrix(
                    model_name="buffalo_s", embedding_dim=4
                )
                is None
            )
    finally:
        engine.dispose()


def test_gallery_cache_parity_and_lowest_id_tie_breaking(tmp_path: Path) -> None:
    factory, engine = _make_session_factory(tmp_path)
    try:
        rng = np.random.default_rng(42)
        shared_vec = normalize_embedding(rng.standard_normal(16).astype(np.float32))
        other_vec = normalize_embedding(rng.standard_normal(16).astype(np.float32))

        with factory() as s:
            u1 = _seed_user(s, "tie1@example.com")
            u2 = _seed_user(s, "tie2@example.com")
            assert u1.id is not None and u2.id is not None
            p1 = _seed_profile(s, u1.id, shared_vec)
            _seed_profile(s, u2.id, shared_vec)
            _seed_profile(s, u2.id, other_vec)
            # Add incompatible model profile that must be excluded
            _seed_profile(s, u2.id, shared_vec, model_name="other_model")

        with factory() as s:
            repo = SQLAlchemyFaceProfileRepository(s)
            candidates = repo.list_candidates(model_name="buffalo_s", embedding_dim=16)
            expected_matrix = np.stack([normalize_embedding(p.embedding) for p in candidates])
            expected_scores = np.clip(expected_matrix @ shared_vec, -1.0, 1.0)
            expected_idx = int(np.argmax(expected_scores))

            svc = CheckInService(
                SQLAlchemyCheckInRepository(s),
                repo,
                _FixedEmbedder(shared_vec),
                threshold=0.4,
            )
            record = svc.check_in(b"img")
            s.commit()

            assert record.matched_face_profile_id == p1.id
            assert record.matched_face_profile_id == candidates[expected_idx].id
            assert record.similarity_score == pytest.approx(
                float(expected_scores[expected_idx]), abs=1e-6
            )
    finally:
        engine.dispose()


def test_gallery_cache_raises_on_corrupt_embedding_bytes(tmp_path: Path) -> None:
    factory, engine = _make_session_factory(tmp_path)
    try:
        with factory() as s:
            u = _seed_user(s, "corrupt@example.com")
            assert u.id is not None
            s.add(
                FaceProfileORM(
                    user_id=u.id,
                    embedding=b"\x00" * 8,  # 2 float32 values when 4 are expected
                    embedding_dim=4,
                    model_name="buffalo_s",
                    created_at=datetime.now(UTC),
                )
            )
            s.commit()

        with factory() as s:
            repo = SQLAlchemyFaceProfileRepository(s)
            with pytest.raises(ValueError, match="Corrupt embedding"):
                repo.get_candidate_matrix(model_name="buffalo_s", embedding_dim=4)
    finally:
        engine.dispose()


def test_gallery_cache_handles_sqlite_rowid_reuse_after_delete_and_reregister(
    tmp_path: Path,
) -> None:
    factory, engine = _make_session_factory(tmp_path)
    try:
        v_user1 = normalize_embedding(np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32))
        v_user2 = normalize_embedding(np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32))

        with factory() as s:
            u1 = _seed_user(s, "reuse1@example.com")
            u2 = _seed_user(s, "reuse2@example.com")
            assert u1.id is not None and u2.id is not None
            p1 = _seed_profile(s, u1.id, v_user1)
            assert p1.id == 1

        # Warm the cache with profile id=1 belonging to user 1
        with factory() as s:
            m1 = SQLAlchemyFaceProfileRepository(s).get_candidate_matrix(
                model_name="buffalo_s", embedding_dim=4
            )
            assert m1 is not None
            assert m1.user_ids == (u1.id,)

        # Delete profile id=1, then re-register a different face for user 2 (SQLite reuses id=1)
        with factory() as s:
            assert p1.id is not None
            SQLAlchemyFaceProfileRepository(s).delete(p1.id)
            s.commit()

        with factory() as s:
            assert u2.id is not None
            p2 = SQLAlchemyFaceProfileRepository(s).add(
                FaceProfile(
                    id=None,
                    user_id=u2.id,
                    embedding=v_user2,
                    model_name="buffalo_s",
                    created_at=datetime.now(UTC) + timedelta(seconds=1),
                )
            )
            s.commit()
            assert p2.id == 1

        # New owner's face must match user 2; deleted owner's face must be rejected
        with factory() as s:
            svc_new = CheckInService(
                SQLAlchemyCheckInRepository(s),
                SQLAlchemyFaceProfileRepository(s),
                _FixedEmbedder(v_user2),
                threshold=0.4,
            )
            rec = svc_new.check_in(b"img")
            s.commit()
            assert rec.user_id == u2.id
            assert rec.matched_face_profile_id == 1

        with factory() as s:
            svc_old = CheckInService(
                SQLAlchemyCheckInRepository(s),
                SQLAlchemyFaceProfileRepository(s),
                _FixedEmbedder(v_user1),
                threshold=0.4,
            )
            with pytest.raises(UnmatchedFace):
                svc_old.check_in(b"img")
    finally:
        engine.dispose()


def test_gallery_cache_fingerprint_uses_covering_index(tmp_path: Path) -> None:
    factory, engine = _make_session_factory(tmp_path)
    try:
        db_path = tmp_path / "gallery_cache.db"
        with closing(sqlite3.connect(db_path)) as conn:
            plan = conn.execute(
                "EXPLAIN QUERY PLAN "
                "SELECT count(id), coalesce(max(id), 0), coalesce(sum(id), 0), max(created_at) "
                "FROM face_profiles WHERE model_name=? AND embedding_dim=?",
                ("buffalo_s", 512),
            ).fetchall()
        plan_text = " ".join(str(row) for row in plan)
        assert "COVERING INDEX ix_face_profiles_model_dim_id" in plan_text
    finally:
        engine.dispose()
