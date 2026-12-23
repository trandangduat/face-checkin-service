import hashlib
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


def hash_device_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def generate_device_key() -> tuple[str, str, str]:
    """Return (raw_key, key_prefix, key_hash); only store prefix and hash."""
    raw_key = f"{_KEY_PREFIX_TAG}{secrets.token_urlsafe(32)}"
    return raw_key, raw_key[:_KEY_DISPLAY_LENGTH], hash_device_key(raw_key)


class DeviceService:
    def __init__(
        self,
        devices: DeviceRepository,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._devices = devices
        self._clock = clock or (lambda: datetime.now(UTC))

    def create_device(self, requester: User, *, name: str) -> tuple[Device, str]:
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
        require_admin(requester)
        return self._devices.list_all()

    def revoke_device(self, requester: User, device_id: int) -> Device:
        require_admin(requester)
        revoked = self._devices.revoke(device_id, self._clock())
        if revoked is not None:
            return revoked
        if self._devices.get(device_id) is None:
            raise DeviceNotFound(f"Device {device_id} was not found")
        raise DeviceAlreadyRevoked(f"Device {device_id} is already revoked")

    def authenticate_device(self, raw_key: str | None) -> Device:
        if raw_key is None or not raw_key.strip():
            raise DeviceUnauthorized()

        device = self._devices.get_by_key_hash(hash_device_key(raw_key))
        if device is None or not device.is_active or device.revoked_at is not None:
            raise DeviceUnauthorized()
        return device
