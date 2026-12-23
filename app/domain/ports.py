from abc import ABC, abstractmethod
from datetime import datetime

import numpy as np

from app.domain.embeddings import normalize_embedding
from app.domain.entities import CandidateMatrix, CheckInRecord, Device, FaceProfile, User


class UserRepository(ABC):
    @abstractmethod
    def add(self, user: User) -> User:
        """Persist a user and return it with its generated identifier."""

    @abstractmethod
    def get(self, user_id: int) -> User | None:
        """Return a user by identifier, or None when it does not exist."""

    @abstractmethod
    def get_by_email(self, email: str) -> User | None:
        """Return a user by its normalized email address."""

    @abstractmethod
    def list_all(self) -> list[User]:
        """Return all users in stable identifier order."""

    @abstractmethod
    def delete(self, user_id: int) -> None:
        """Delete a user when it exists."""


class FaceProfileRepository(ABC):
    @abstractmethod
    def add(self, profile: FaceProfile) -> FaceProfile:
        """Persist a face profile and return it with its generated identifier."""

    @abstractmethod
    def get(self, profile_id: int) -> FaceProfile | None:
        """Return a face profile by identifier, or None when absent."""

    @abstractmethod
    def list_all(self) -> list[FaceProfile]:
        """Return all profiles in the repository's stable order."""

    def list_candidates(self, *, model_name: str, embedding_dim: int) -> list[FaceProfile]:
        """Return compatible profiles in the repository's stable order."""
        return [
            profile
            for profile in self.list_all()
            if profile.model_name == model_name
            and profile.embedding.ndim == 1
            and profile.embedding.size == embedding_dim
        ]

    def get_candidate_matrix(
        self, *, model_name: str, embedding_dim: int
    ) -> CandidateMatrix | None:
        """Return pre-normalized candidate embeddings and IDs in stable order."""
        candidates = [
            profile
            for profile in self.list_candidates(model_name=model_name, embedding_dim=embedding_dim)
            if profile.id is not None
        ]
        if not candidates:
            return None
        matrix = np.stack([normalize_embedding(profile.embedding) for profile in candidates])
        return CandidateMatrix(
            profile_ids=tuple(profile.id for profile in candidates if profile.id is not None),
            user_ids=tuple(profile.user_id for profile in candidates),
            embeddings=matrix,
        )

    @abstractmethod
    def list_by_user(self, user_id: int) -> list[FaceProfile]:
        """Return every face profile registered by one user."""

    @abstractmethod
    def delete(self, profile_id: int) -> None:
        """Delete a face profile when it exists."""


class CheckInRepository(ABC):
    @abstractmethod
    def add(self, record: CheckInRecord) -> CheckInRecord:
        """Persist a check-in record and return it with its generated identifier."""

    @abstractmethod
    def get(self, record_id: int) -> CheckInRecord | None:
        """Return a check-in record by identifier, or None when absent."""

    @abstractmethod
    def list(
        self,
        *,
        user_id: int | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = 50,
    ) -> list[CheckInRecord]:
        """Return newest records matching the optional user and time filters."""

    @abstractmethod
    def delete(self, record_id: int) -> None:
        """Delete a check-in record when it exists."""


class FaceEmbedder(ABC):
    @property
    @abstractmethod
    def model_name(self) -> str:
        """Return the stable name of the model that produces embeddings."""

    @abstractmethod
    def embed(self, image_bytes: bytes) -> np.ndarray:
        """Return a float32, L2-normalized embedding for the supplied image."""


class PasswordHasher(ABC):
    @abstractmethod
    def hash(self, password: str) -> str:
        """Return a non-reversible representation of a password."""

    @abstractmethod
    def verify(self, password: str, password_hash: str) -> bool:
        """Return whether a password matches a stored representation."""


class DeviceRepository(ABC):
    @abstractmethod
    def add(self, device: Device) -> Device:
        """save a new device"""

    @abstractmethod
    def get(self, device_id: int) -> Device | None:
        """get device by id"""

    @abstractmethod
    def get_by_key_hash(self, key_hash: str) -> Device | None:
        """get device by key hash"""

    @abstractmethod
    def list_all(self) -> list[Device]:
        """list devices by id"""

    @abstractmethod
    def revoke(self, device_id: int, revoked_at: datetime) -> Device | None:
        """mark active device revoked"""
