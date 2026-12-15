import hashlib
import hmac
import secrets
from collections.abc import Callable
from datetime import UTC, datetime

from app.domain.device import (
    Device,
    DeviceAlreadyRevoked,
    DeviceNotFound,
    DeviceRepository,
    DeviceUnauthorized,
)
from app.domain.entities import User
from app.services.authorization import require_admin

_KEY_PREFIX_TAG = "fck_"
_KEY_DISPLAY_LENGTH = 12
_DUMMY_KEY_HASH = "0" * 64


def hash_device_key(raw_key: str) -> str:
    """Return the lowercase SHA-256 hex digest of a raw device API key."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def generate_device_key() -> tuple[str, str, str]:
    """Generate a high-entropy device API key alongside its display prefix and SHA-256 hash.

    Returns ``(raw_key, key_prefix, key_hash)``. Only ``key_prefix`` and ``key_hash``
    should be persisted; ``raw_key`` is shown to the administrator exactly once.
    """
    raw_key = f"{_KEY_PREFIX_TAG}{secrets.token_urlsafe(32)}"
    key_prefix = raw_key[:_KEY_DISPLAY_LENGTH]
    key_hash = hash_device_key(raw_key)
    return raw_key, key_prefix, key_hash


class DeviceService:
    """Application service managing check-in device credentials and authentication."""

    def __init__(
        self,
        devices: DeviceRepository,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._devices = devices
        self._clock = clock or (lambda: datetime.now(UTC))

    def create_device(self, requester: User, *, name: str) -> tuple[Device, str]:
        """Create a new active device (admin only) and return ``(device, raw_key)``."""
        require_admin(requester)
        cleaned_name = name.strip()
        if not cleaned_name:
            raise ValueError("Device name must not be empty")

        raw_key, key_prefix, key_hash = generate_device_key()
        device = self._devices.add(
            Device(
                id=None,
                name=cleaned_name,
                key_prefix=key_prefix,
                key_hash=key_hash,
                is_active=True,
                created_at=self._clock(),
                revoked_at=None,
            )
        )
        return device, raw_key

    def list_devices(self, requester: User) -> list[Device]:
        """Return every registered device in identifier order (admin only)."""
        require_admin(requester)
        return self._devices.list_all()

    def revoke_device(self, requester: User, device_id: int) -> Device:
        """Permanently revoke an active device (admin only)."""
        require_admin(requester)
        existing = self._devices.get(device_id)
        if existing is None:
            raise DeviceNotFound(f"Device {device_id} was not found")
        if not existing.is_active or existing.revoked_at is not None:
            raise DeviceAlreadyRevoked(f"Device {device_id} is already revoked")

        revoked = self._devices.revoke(device_id, self._clock())
        if revoked is None:
            raise DeviceNotFound(f"Device {device_id} was not found")
        return revoked

    def authenticate_device(self, raw_key: str | None) -> Device:
        """Validate a raw API key and return its active, unrevoked device."""
        if raw_key is None or not raw_key.strip():
            raise DeviceUnauthorized()

        candidate_hash = hash_device_key(raw_key)
        device = self._devices.get_by_key_hash(candidate_hash)
        stored_hash = device.key_hash if device is not None else _DUMMY_KEY_HASH
        hash_matches = hmac.compare_digest(candidate_hash, stored_hash)
        if (
            device is None
            or not hash_matches
            or not device.is_active
            or device.revoked_at is not None
        ):
            raise DeviceUnauthorized()
        return device
