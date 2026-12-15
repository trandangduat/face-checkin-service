from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.device import Device, DeviceRepository
from app.models.device import DeviceORM


def _utc(value: datetime) -> datetime:
    """Restore UTC timezone information stripped by SQLite."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def device_to_domain(row: DeviceORM) -> Device:
    """Map a SQLAlchemy DeviceORM row to an immutable domain Device."""
    return Device(
        id=row.id,
        name=row.name,
        key_prefix=row.key_prefix,
        key_hash=row.key_hash,
        is_active=row.is_active,
        created_at=_utc(row.created_at),
        revoked_at=_utc(row.revoked_at) if row.revoked_at is not None else None,
    )


def device_to_orm(device: Device) -> DeviceORM:
    """Map a domain Device to a new SQLAlchemy DeviceORM row."""
    return DeviceORM(
        name=device.name,
        key_prefix=device.key_prefix,
        key_hash=device.key_hash,
        is_active=device.is_active,
        created_at=_utc(device.created_at),
        revoked_at=_utc(device.revoked_at) if device.revoked_at is not None else None,
    )


class SQLAlchemyDeviceRepository(DeviceRepository):
    """SQLAlchemy adapter implementing the DeviceRepository domain port."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, device: Device) -> Device:
        row = device_to_orm(device)
        self._session.add(row)
        self._session.flush()
        return device_to_domain(row)

    def get(self, device_id: int) -> Device | None:
        row = self._session.get(DeviceORM, device_id)
        return device_to_domain(row) if row is not None else None

    def get_by_key_hash(self, key_hash: str) -> Device | None:
        row = self._session.scalar(select(DeviceORM).where(DeviceORM.key_hash == key_hash))
        return device_to_domain(row) if row is not None else None

    def list_all(self) -> list[Device]:
        rows = self._session.scalars(select(DeviceORM).order_by(DeviceORM.id)).all()
        return [device_to_domain(row) for row in rows]

    def revoke(self, device_id: int, revoked_at: datetime) -> Device | None:
        row = self._session.get(DeviceORM, device_id)
        if row is None:
            return None
        row.is_active = False
        row.revoked_at = _utc(revoked_at)
        self._session.flush()
        return device_to_domain(row)
