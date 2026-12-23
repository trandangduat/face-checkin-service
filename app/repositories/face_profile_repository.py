import threading
import weakref
from datetime import datetime

import numpy as np
from sqlalchemy import Engine, func, select
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from app.domain.embeddings import normalize_embedding
from app.domain.entities import CandidateMatrix, FaceProfile
from app.domain.ports import FaceProfileRepository
from app.models import FaceProfileORM
from app.repositories.mappers import face_profile_to_domain

_CACHE_LOCK = threading.Lock()
_GALLERY_CACHE: weakref.WeakKeyDictionary[
    Engine,
    dict[tuple[str, int], tuple[tuple[int, int, int, datetime | None], CandidateMatrix]],
] = weakref.WeakKeyDictionary()


def invalidate_candidate_matrix_cache(
    bind: Engine | Connection,
    *,
    model_name: str | None = None,
    embedding_dim: int | None = None,
) -> None:
    """Clear cached gallery matrices for the given engine (all or one model/dim pair)."""
    engine = bind.engine if isinstance(bind, Connection) else bind
    with _CACHE_LOCK:
        engine_cache = _GALLERY_CACHE.get(engine)
        if engine_cache is None:
            return
        if model_name is not None and embedding_dim is not None:
            engine_cache.pop((model_name, embedding_dim), None)
        else:
            engine_cache.clear()


class SQLAlchemyFaceProfileRepository(FaceProfileRepository):
    def __init__(self, session: Session) -> None:
        self._session = session
        self.last_cache_hit: bool | None = None

    def add(self, profile: FaceProfile) -> FaceProfile:
        embedding = np.asarray(profile.embedding, dtype="<f4")
        if embedding.ndim != 1 or embedding.size == 0:
            raise ValueError("Face profile embedding must be a non-empty one-dimensional vector")
        row = FaceProfileORM(
            user_id=profile.user_id,
            embedding=np.ascontiguousarray(embedding).tobytes(),
            embedding_dim=embedding.size,
            model_name=profile.model_name,
            created_at=profile.created_at,
        )
        self._session.add(row)
        self._session.flush()
        invalidate_candidate_matrix_cache(
            self._session.get_bind(),
            model_name=profile.model_name,
            embedding_dim=embedding.size,
        )
        return face_profile_to_domain(row)

    def get(self, profile_id: int) -> FaceProfile | None:
        row = self._session.get(FaceProfileORM, profile_id)
        return face_profile_to_domain(row) if row is not None else None

    def list_all(self) -> list[FaceProfile]:
        rows = self._session.scalars(select(FaceProfileORM).order_by(FaceProfileORM.id)).all()
        return [face_profile_to_domain(row) for row in rows]

    def list_candidates(self, *, model_name: str, embedding_dim: int) -> list[FaceProfile]:
        statement = (
            select(FaceProfileORM)
            .where(
                FaceProfileORM.model_name == model_name,
                FaceProfileORM.embedding_dim == embedding_dim,
            )
            .order_by(FaceProfileORM.id)
        )
        return [face_profile_to_domain(row) for row in self._session.scalars(statement).all()]

    def get_candidate_matrix(
        self, *, model_name: str, embedding_dim: int
    ) -> CandidateMatrix | None:
        """Return cached normalized candidate matrix, refreshing when DB fingerprint changes."""
        count, max_id, sum_id, max_created_at = self._session.execute(
            select(
                func.count(FaceProfileORM.id),
                func.coalesce(func.max(FaceProfileORM.id), 0),
                func.coalesce(func.sum(FaceProfileORM.id), 0),
                func.max(FaceProfileORM.created_at),
            ).where(
                FaceProfileORM.model_name == model_name,
                FaceProfileORM.embedding_dim == embedding_dim,
            )
        ).one()
        bind = self._session.get_bind()
        if count == 0:
            self.last_cache_hit = False
            invalidate_candidate_matrix_cache(
                bind, model_name=model_name, embedding_dim=embedding_dim
            )
            return None

        # Fingerprint syncs across processes; explicit invalidation covers SQLite rowid reuse.
        fingerprint = (int(count), int(max_id), int(sum_id), max_created_at)
        cache_key = (model_name, embedding_dim)
        engine = bind.engine if isinstance(bind, Connection) else bind

        with _CACHE_LOCK:
            engine_cache = _GALLERY_CACHE.get(engine)
            if engine_cache is not None:
                cached = engine_cache.get(cache_key)
                if cached is not None and cached[0] == fingerprint:
                    self.last_cache_hit = True
                    return cached[1]

        self.last_cache_hit = False

        statement = (
            select(FaceProfileORM.id, FaceProfileORM.user_id, FaceProfileORM.embedding)
            .where(
                FaceProfileORM.model_name == model_name,
                FaceProfileORM.embedding_dim == embedding_dim,
            )
            .order_by(FaceProfileORM.id)
        )
        rows = self._session.execute(statement).all()
        if not rows:
            invalidate_candidate_matrix_cache(
                bind, model_name=model_name, embedding_dim=embedding_dim
            )
            return None

        profile_ids: list[int] = []
        user_ids: list[int] = []
        vectors: list[np.ndarray] = []
        for profile_id, user_id, raw in rows:
            vector = np.frombuffer(raw, dtype="<f4")
            if vector.size != embedding_dim:
                raise ValueError(
                    f"Corrupt embedding for face profile {profile_id}: "
                    f"expected {embedding_dim} values, got {vector.size}"
                )
            profile_ids.append(int(profile_id))
            user_ids.append(int(user_id))
            vectors.append(normalize_embedding(vector))

        matrix = np.ascontiguousarray(np.stack(vectors), dtype=np.float32)
        candidate_matrix = CandidateMatrix(
            profile_ids=tuple(profile_ids),
            user_ids=tuple(user_ids),
            embeddings=matrix,
        )

        # Only cache when rows match the fingerprint count (guards cross-statement snapshot drift).
        if len(rows) == int(count):
            with _CACHE_LOCK:
                engine_cache = _GALLERY_CACHE.setdefault(engine, {})
                engine_cache[cache_key] = (fingerprint, candidate_matrix)
        return candidate_matrix

    def list_by_user(self, user_id: int) -> list[FaceProfile]:
        statement = (
            select(FaceProfileORM)
            .where(FaceProfileORM.user_id == user_id)
            .order_by(FaceProfileORM.id)
        )
        return [face_profile_to_domain(row) for row in self._session.scalars(statement).all()]

    def delete(self, profile_id: int) -> None:
        row = self._session.get(FaceProfileORM, profile_id)
        if row is not None:
            model_name = row.model_name
            embedding_dim = row.embedding_dim
            self._session.delete(row)
            self._session.flush()
            invalidate_candidate_matrix_cache(
                self._session.get_bind(),
                model_name=model_name,
                embedding_dim=embedding_dim,
            )
