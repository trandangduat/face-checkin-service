from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from app.domain.errors import DomainError


class DeviceNotFound(DomainError):
    """Raised when a device identifier does not exist."""


class DeviceUnauthorized(DomainError):
    """Raised when a device API key is missing, invalid, or revoked."""

    def __init__(self, message: str = "Invalid or revoked device API key") -> None:
        super().__init__(message)


class DeviceAlreadyRevoked(DomainError):
    """Raised when attempting to revoke a device that is already inactive."""


class RateLimitExceeded(DomainError):
    """Raised when a caller exceeds the configured request rate limit."""

    def __init__(
        self,
        message: str = "Rate limit exceeded",
        *,
        retry_after: int = 1,
    ) -> None:
        super().__init__(message)
        self.retry_after = retry_after


@dataclass(frozen=True, slots=True)
class Device:
    """Registered check-in kiosk or camera device authenticated by an API key."""

    id: int | None
    name: str
    key_prefix: str
    key_hash: str
    is_active: bool
    created_at: datetime
    revoked_at: datetime | None


class DeviceRepository(Protocol):
    """Persistence contract for check-in devices."""

    def add(self, device: Device) -> Device:
        """Persist a new device and return it with its generated identifier."""
        ...

    def get(self, device_id: int) -> Device | None:
        """Return a device by identifier, or None when absent."""
        ...

    def get_by_key_hash(self, key_hash: str) -> Device | None:
        """Return a device matching the stored SHA-256 key hash, or None."""
        ...

    def list_all(self) -> list[Device]:
        """Return all devices in stable identifier order."""
        ...

    def revoke(self, device_id: int, revoked_at: datetime) -> Device | None:
        """Mark a device inactive at revoked_at, returning None when absent."""
        ...
