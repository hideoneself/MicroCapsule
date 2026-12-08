"""Bounded history for scheduled work and operational metrics."""

import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ScheduledRun(Base):
    __tablename__ = "scheduled_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("scheduled_tasks.id", ondelete="CASCADE"), index=True)
    started_at: Mapped[datetime.datetime] = mapped_column(DateTime, index=True)
    finished_at: Mapped[datetime.datetime | None] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(16))
    detail: Mapped[str] = mapped_column(String(64))


class PerformanceSample(Base):
    __tablename__ = "performance_samples"

    sampled_at: Mapped[datetime.datetime] = mapped_column(DateTime, primary_key=True)
    cpu_percent: Mapped[float | None] = mapped_column(Float)
    memory_percent: Mapped[float | None] = mapped_column(Float)


class HealthAcknowledgement(Base):
    __tablename__ = "health_acknowledgements"

    alert_id: Mapped[int] = mapped_column(ForeignKey("app_logs.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int]
    acknowledged_at: Mapped[datetime.datetime] = mapped_column(DateTime)
