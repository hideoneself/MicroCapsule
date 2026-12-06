"""Durable explicit grants for registered read-only microapp operations."""

import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ManagedApiGrant(Base):
    __tablename__ = "managed_api_grants"

    micro_app_id: Mapped[int] = mapped_column(ForeignKey("micro_apps.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    operation: Mapped[str] = mapped_column(String(64), primary_key=True)
    scope_json: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)


class ManagedApiAudit(Base):
    __tablename__ = "managed_api_audit"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    target_user_id: Mapped[int | None]
    app_id: Mapped[str] = mapped_column(String(64))
    operation: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(16))
    result: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime.datetime] = mapped_column(DateTime, index=True)
