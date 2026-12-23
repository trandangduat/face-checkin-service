from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from alembic import command
from app.core.config import get_settings
from app.domain.entities import Device
from app.models.device import DeviceORM
from app.repositories.device_repository import SQLAlchemyDeviceRepository
from app.services.device_service import hash_device_key


@pytest.fixture
def device_session() -> Iterator[Session]:
    """Provide an isolated in-memory SQLite session with the devices table."""
    engine = create_engine("sqlite:///:memory:")
    DeviceORM.__table__.create(bind=engine)
    with Session(bind=engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


def _make_device(
    *,
    name: str = "Lobby Kiosk",
    raw_key: str = "fck_test_key_alpha",
    created_at: datetime | None = None,
) -> Device:
    return Device(
        id=None,
        name=name,
        key_prefix=raw_key[:12],
        key_hash=hash_device_key(raw_key),
        is_active=True,
        created_at=created_at or datetime(2026, 12, 22, 8, tzinfo=UTC),
        revoked_at=None,
    )


def test_device_repository_create_lookup_list_and_revoke(device_session: Session) -> None:
    repo = SQLAlchemyDeviceRepository(device_session)
    first_created = datetime(2026, 12, 22, 8, tzinfo=UTC)
    second_created = first_created + timedelta(minutes=15)

    first = repo.add(_make_device(name="Lobby A", raw_key="fck_key_one", created_at=first_created))
    second = repo.add(
        _make_device(name="Lobby B", raw_key="fck_key_two", created_at=second_created)
    )

    assert first.id is not None
    assert second.id is not None
    assert first.is_active is True
    assert first.revoked_at is None
    assert first.created_at == first_created

    assert repo.get(first.id) == first
    assert repo.get(9999) is None
    assert repo.get_by_key_hash(first.key_hash) == first
    assert repo.get_by_key_hash(hash_device_key("fck_missing")) is None
    assert repo.list_all() == [first, second]

    revoked_at = first_created + timedelta(hours=3)
    revoked = repo.revoke(first.id, revoked_at)
    assert revoked is not None
    assert revoked.id == first.id
    assert revoked.is_active is False
    assert revoked.revoked_at == revoked_at
    assert repo.get(first.id) == revoked
    assert repo.get_by_key_hash(first.key_hash) == revoked
    assert repo.revoke(first.id, revoked_at) is None
    assert repo.revoke(9999, revoked_at) is None


def test_device_repository_enforces_unique_key_hash(device_session: Session) -> None:
    repo = SQLAlchemyDeviceRepository(device_session)
    repo.add(_make_device(name="Kiosk 1", raw_key="fck_duplicate_key"))

    with pytest.raises(IntegrityError), device_session.begin_nested():
        repo.add(_make_device(name="Kiosk 2", raw_key="fck_duplicate_key"))


def test_alembic_0004_devices_migration_upgrade_and_downgrade(tmp_path, monkeypatch) -> None:
    database_url = f"sqlite:///{(tmp_path / 'devices_migration.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("JWT_SECRET", "test-secret")
    get_settings.cache_clear()
    config = Config("alembic.ini")

    engine = create_engine(database_url)
    try:
        command.upgrade(config, "0004")

        inspector = inspect(engine)
        assert "devices" in inspector.get_table_names()
        indexes = {idx["name"]: idx for idx in inspector.get_indexes("devices")}
        assert "ix_devices_key_hash" in indexes
        assert bool(indexes["ix_devices_key_hash"]["unique"]) is True

        with engine.connect() as connection:
            assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "0004"

        # Verify repository works cleanly against the Alembic-created schema.
        with Session(bind=engine, expire_on_commit=False) as session:
            repo = SQLAlchemyDeviceRepository(session)
            saved = repo.add(_make_device(name="Migrated Kiosk", raw_key="fck_migrated_key"))
            session.commit()
            assert saved.id is not None
            assert repo.get_by_key_hash(saved.key_hash) == saved

        command.downgrade(config, "0003")
        assert "devices" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()
        get_settings.cache_clear()
