from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.domain.device import Device, DeviceRepository
from app.models.device import DeviceORM
from app.repositories.mappers import _utc


def device_to_domain(row: DeviceORM) -> Device:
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
    return DeviceORM(
        name=device.name,
        key_prefix=device.key_prefix,
        key_hash=device.key_hash,
        is_active=device.is_active,
        created_at=_utc(device.created_at),
        revoked_at=_utc(device.revoked_at) if device.revoked_at is not None else None,
    )


class SQLAlchemyDeviceRepository(DeviceRepository):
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
        # Atomic guard avoids double-revoke races when two requests run concurrently.
        result = self._session.execute(
            update(DeviceORM)
            .where(DeviceORM.id == device_id, DeviceORM.is_active.is_(True))
            .values(is_active=False, revoked_at=_utc(revoked_at))
        )
        if result.rowcount == 0:
            return None
        row = self._session.get(DeviceORM, device_id, populate_existing=True)
        return device_to_domain(row) if row is not None else None
