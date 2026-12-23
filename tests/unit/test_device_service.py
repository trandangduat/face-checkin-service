from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.domain.device import (
    Device,
    DeviceAlreadyRevoked,
    DeviceNotFound,
    DeviceRepository,
    DeviceUnauthorized,
)
from app.domain.entities import Role, User
from app.domain.errors import PermissionDenied
from app.services.device_service import (
    DeviceService,
    generate_device_key,
    hash_device_key,
)


class InMemoryDeviceRepository(DeviceRepository):
    def __init__(self) -> None:
        self.items: dict[int, Device] = {}

    def add(self, device: Device) -> Device:
        saved = replace(device, id=max(self.items, default=0) + 1)
        assert saved.id is not None
        self.items[saved.id] = saved
        return saved

    def get(self, device_id: int) -> Device | None:
        return self.items.get(device_id)

    def get_by_key_hash(self, key_hash: str) -> Device | None:
        return next((item for item in self.items.values() if item.key_hash == key_hash), None)

    def list_all(self) -> list[Device]:
        return [self.items[key] for key in sorted(self.items)]

    def revoke(self, device_id: int, revoked_at: datetime) -> Device | None:
        existing = self.items.get(device_id)
        if existing is None or not existing.is_active:
            return None
        updated = replace(existing, is_active=False, revoked_at=revoked_at)
        self.items[device_id] = updated
        return updated


def _user(*, role: Role, user_id: int = 1) -> User:
    return User(
        id=user_id,
        email=f"{role.value}@example.com",
        hashed_password="hashed-password",
        role=role,
        full_name=f"Test {role.value.title()}",
        created_at=datetime(2026, 12, 22, 8, tzinfo=UTC),
    )


def _service(now: datetime | None = None) -> tuple[DeviceService, InMemoryDeviceRepository]:
    repo = InMemoryDeviceRepository()
    fixed_now = now or datetime(2026, 12, 22, 9, tzinfo=UTC)
    return DeviceService(repo, clock=lambda: fixed_now), repo


def test_generate_device_key_produces_unique_prefixed_keys_and_sha256_hashes() -> None:
    raw_a, prefix_a, hash_a = generate_device_key()
    raw_b, prefix_b, hash_b = generate_device_key()

    assert raw_a != raw_b
    assert raw_a.startswith("fck_")
    assert raw_a.startswith(prefix_a)
    assert len(prefix_a) <= 16
    assert hash_a == hash_device_key(raw_a)
    assert len(hash_a) == 64
    assert prefix_b != "" and hash_b != hash_a


def test_create_device_stores_hash_and_returns_raw_key_once() -> None:
    created_at = datetime(2026, 12, 22, 9, 30, tzinfo=UTC)
    service, repo = _service(now=created_at)
    admin = _user(role=Role.ADMIN)

    device, raw_key = service.create_device(admin, name="  Front Lobby Kiosk  ")

    assert device.id == 1
    assert device.name == "Front Lobby Kiosk"
    assert device.is_active is True
    assert device.created_at == created_at
    assert device.revoked_at is None
    assert raw_key.startswith("fck_")
    assert raw_key.startswith(device.key_prefix)
    assert device.key_hash == hash_device_key(raw_key)
    assert device.key_hash != raw_key
    assert repo.get(device.id) == device
    assert service.list_devices(admin) == [device]


def test_create_device_rejects_blank_name() -> None:
    service, _ = _service()
    admin = _user(role=Role.ADMIN)

    with pytest.raises(ValueError, match="empty"):
        service.create_device(admin, name="   ")


def test_authenticate_device_accepts_valid_key_and_rejects_invalid_or_missing() -> None:
    service, _ = _service()
    admin = _user(role=Role.ADMIN)
    device, raw_key = service.create_device(admin, name="Gate A")

    authenticated = service.authenticate_device(raw_key)
    assert authenticated == device

    for bad_key in (None, "", "   ", "fck_wrong_key", f"{raw_key}x"):
        with pytest.raises(DeviceUnauthorized):
            service.authenticate_device(bad_key)


def test_revoke_device_disables_authentication_and_rejects_repeat_revoke() -> None:
    current_time = datetime(2026, 12, 22, 9, tzinfo=UTC)
    repo = InMemoryDeviceRepository()
    service = DeviceService(repo, clock=lambda: current_time)
    admin = _user(role=Role.ADMIN)

    device, raw_key = service.create_device(admin, name="Gate B")
    assert device.id is not None

    current_time = current_time + timedelta(hours=2)
    revoked = service.revoke_device(admin, device.id)

    assert revoked.id == device.id
    assert revoked.is_active is False
    assert revoked.revoked_at == current_time

    with pytest.raises(DeviceUnauthorized):
        service.authenticate_device(raw_key)

    with pytest.raises(DeviceAlreadyRevoked):
        service.revoke_device(admin, device.id)

    with pytest.raises(DeviceNotFound):
        service.revoke_device(admin, 999)


def test_device_management_rejects_non_admin_requester() -> None:
    service, _ = _service()
    admin = _user(role=Role.ADMIN, user_id=1)
    ordinary_user = _user(role=Role.USER, user_id=2)
    device, _ = service.create_device(admin, name="Gate C")
    assert device.id is not None

    with pytest.raises(PermissionDenied):
        service.create_device(ordinary_user, name="Unauthorized Kiosk")

    with pytest.raises(PermissionDenied):
        service.list_devices(ordinary_user)

    with pytest.raises(PermissionDenied):
        service.revoke_device(ordinary_user, device.id)
