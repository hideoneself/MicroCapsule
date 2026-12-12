"""Platform-owned report records and per-user permissions."""
from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.database import Base, utcnow


class ReportGrant(Base):
    __tablename__ = 'report_grants'
    __table_args__ = (UniqueConstraint('app_id', 'user_id'),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    app_id: Mapped[str] = mapped_column(String(128), ForeignKey('micro_apps.app_id', ondelete='CASCADE'), nullable=False, index=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    can_generate: Mapped[bool] = mapped_column(default=False, nullable=False)
    can_download: Mapped[bool] = mapped_column(default=False, nullable=False)


class ReportFile(Base):
    __tablename__ = 'report_files'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    app_id: Mapped[str] = mapped_column(String(128), ForeignKey('micro_apps.app_id', ondelete='CASCADE'), nullable=False, index=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(128), nullable=False)
    filename: Mapped[str] = mapped_column(String(180), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default='generating')
    created_at: Mapped[object] = mapped_column(DateTime, nullable=False, default=utcnow)
    completed_at: Mapped[object] = mapped_column(DateTime, nullable=True)
