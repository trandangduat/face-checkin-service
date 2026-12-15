from datetime import datetime

from sqlalchemy import Boolean, DateTime, Identity, String, true
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, PkType


class DeviceORM(Base):
    __tablename__ = "devices"

    id: Mapped[int] = mapped_column(PkType, Identity(always=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
