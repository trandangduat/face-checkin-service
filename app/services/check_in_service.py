from collections.abc import Callable
from datetime import UTC, datetime
from typing import NoReturn

import numpy as np

from app.domain.embeddings import normalize_embedding
from app.domain.entities import CheckInRecord, CheckInStatus
from app.domain.errors import NoFaceDetected, UnmatchedFace
from app.domain.ports import CheckInRepository, FaceEmbedder, FaceProfileRepository


class CheckInService:
    """Handle face check-in matching and audit logging.

    Call `check_in()` for the single-step flow, or `embed_image()` then
    `match_and_record()` to keep CPU inference outside the DB transaction.
    """

    def __init__(
        self,
        check_ins: CheckInRepository,
        profiles: FaceProfileRepository,
        embedder: FaceEmbedder | None = None,
        *,
        threshold: float,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not -1.0 <= threshold <= 1.0:
            raise ValueError("Similarity threshold must be between -1 and 1")
        self._check_ins = check_ins
        self._profiles = profiles
        self._embedder = embedder
        self._threshold = threshold
        self._clock = clock or (lambda: datetime.now(UTC))

    def embed_image(self, image_bytes: bytes) -> tuple[np.ndarray, str]:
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
            # Record NO_FACE audit row before bubbling up the error.
            self._raise_no_face(str(exc), cause=exc)

        return self.match_and_record(query, model_name=model_name)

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
