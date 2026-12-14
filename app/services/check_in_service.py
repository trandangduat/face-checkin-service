from collections.abc import Callable
from datetime import UTC, datetime
from typing import NoReturn

import numpy as np

from app.domain.embeddings import normalize_embedding
from app.domain.entities import CheckInRecord, CheckInStatus, User
from app.domain.errors import NoFaceDetected, UnmatchedFace
from app.domain.ports import CheckInRepository, FaceEmbedder, FaceProfileRepository
from app.services.check_in_read_service import CheckInReadService


class CheckInService:
    """Orchestrates face check-in matching, audit persistence, and history queries.

    Supports both single-step `check_in(image_bytes)` and a two-phase flow
    (`embed_image` followed by `match_and_record`) so API routes can run CPU-bound
    inference before opening a database transaction.
    """

    def __init__(
        self,
        check_ins: CheckInRepository,
        profiles: FaceProfileRepository,
        embedder: FaceEmbedder | None = None,
        *,
        threshold: float,
        clock: Callable[[], datetime] | None = None,
        resolve_full_name: Callable[[int], str | None] | None = None,
    ) -> None:
        if not -1.0 <= threshold <= 1.0:
            raise ValueError("Similarity threshold must be between -1 and 1")
        self._check_ins = check_ins
        self._profiles = profiles
        self._embedder = embedder
        self._threshold = threshold
        self._clock = clock or (lambda: datetime.now(UTC))
        self._resolve_full_name = resolve_full_name
        self._reader = CheckInReadService(check_ins)

    def embed_image(self, image_bytes: bytes) -> tuple[np.ndarray, str]:
        """Extract a query embedding without touching any database repository."""
        if self._embedder is None:
            raise RuntimeError("FaceEmbedder is required for embed_image()")
        return self._embedder.embed(image_bytes), self._embedder.model_name

    def match_and_record(
        self,
        query_embedding: np.ndarray | None,
        *,
        model_name: str,
        no_face_message: str | None = None,
    ) -> CheckInRecord:
        """Match a pre-computed embedding against the gallery and save the audit row.

        When `query_embedding` is `None`, persists a `NO_FACE` audit record and raises
        `NoFaceDetected` with `record_id` attached so the caller can commit the audit row.
        """
        if query_embedding is None:
            self._raise_no_face(no_face_message)

        query = normalize_embedding(query_embedding)
        gallery = self._profiles.get_candidate_matrix(
            model_name=model_name,
            embedding_dim=query.size,
        )
        if gallery is None:
            self._raise_unmatched(None)

        scores = np.clip(gallery.embeddings @ query, -1.0, 1.0)
        best_index = int(np.argmax(scores))
        best_score = float(scores[best_index])
        best_profile_id = gallery.profile_ids[best_index]
        best_user_id = gallery.user_ids[best_index]

        if best_score < self._threshold:
            self._raise_unmatched(best_score)

        return self._save(
            status=CheckInStatus.SUCCESS,
            user_id=best_user_id,
            profile_id=best_profile_id,
            score=best_score,
        )

    def check_in(self, image_bytes: bytes) -> CheckInRecord:
        if self._embedder is None:
            raise RuntimeError("FaceEmbedder is required for check_in()")
        try:
            query, model_name = self.embed_image(image_bytes)
        except NoFaceDetected as exc:
            # Lưu lịch sử trước khi trả lỗi để lần check-in này vẫn được ghi nhận.
            self._raise_no_face(str(exc), cause=exc)

        return self.match_and_record(query, model_name=model_name)

    def resolve_full_name(self, user_id: int | None) -> str | None:
        """Look up a matched user's display name via the optional resolver callback."""
        if user_id is None or self._resolve_full_name is None:
            return None
        return self._resolve_full_name(user_id)

    def get_check_in(self, record_id: int) -> CheckInRecord:
        return self._reader.get_check_in(record_id)

    def get_check_in_for(self, requester: User, record_id: int) -> CheckInRecord:
        return self._reader.get_check_in_for(requester, record_id)

    def list_check_ins(
        self,
        *,
        user_id: int | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = 50,
    ) -> list[CheckInRecord]:
        return self._reader.list_check_ins(
            user_id=user_id,
            start=start,
            end=end,
            limit=limit,
        )

    def list_check_ins_for(
        self,
        requester: User,
        *,
        user_id: int | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = 50,
    ) -> list[CheckInRecord]:
        return self._reader.list_check_ins_for(
            requester,
            user_id=user_id,
            start=start,
            end=end,
            limit=limit,
        )

    def delete_check_in(self, record_id: int) -> None:
        self._reader.delete_check_in(record_id)

    def delete_check_in_for(self, requester: User, record_id: int) -> None:
        self._reader.delete_check_in_for(requester, record_id)

    def _save(
        self,
        *,
        status: CheckInStatus,
        user_id: int | None,
        profile_id: int | None,
        score: float | None,
    ) -> CheckInRecord:
        return self._check_ins.add(
            CheckInRecord(
                id=None,
                user_id=user_id,
                matched_face_profile_id=profile_id,
                checkin_time=self._clock(),
                similarity_score=score,
                threshold=self._threshold,
                status=status,
            )
        )

    def _raise_no_face(
        self,
        message: str | None,
        *,
        cause: BaseException | None = None,
    ) -> NoReturn:
        record = self._save(
            status=CheckInStatus.NO_FACE,
            user_id=None,
            profile_id=None,
            score=None,
        )
        error = NoFaceDetected(message or "No face was detected", record_id=record.id)
        if cause is not None:
            raise error from cause
        raise error

    def _raise_unmatched(self, best_score: float | None) -> NoReturn:
        record = self._save(
            status=CheckInStatus.UNMATCHED,
            user_id=None,
            profile_id=None,
            score=best_score,
        )
        raise UnmatchedFace(best_score, record_id=record.id)
