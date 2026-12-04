"""微应用定时任务模型"""
import datetime

from sqlalchemy import String, Integer, DateTime, Boolean, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base, utcnow, to_cst


class ScheduledTask(Base):
    """定时任务"""
    __tablename__ = "scheduled_tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    app_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    owner_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    cron_minute: Mapped[str] = mapped_column(String(10), default="0")
    cron_hour: Mapped[str] = mapped_column(String(10), default="9")
    cron_day_of_week: Mapped[str] = mapped_column(String(20), default="*")
    description: Mapped[str] = mapped_column(String(256), default="")
    last_run_at: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    # UTC slot claim; separate from legacy last_run_at values stored as CST.
    last_scheduled_at: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "app_id": self.app_id,
            "owner_id": self.owner_id,
            "enabled": self.enabled,
            "cron_minute": self.cron_minute,
            "cron_hour": self.cron_hour,
            "cron_day_of_week": self.cron_day_of_week,
            "description": self.description,
            "last_run_at": to_cst(self.last_run_at).isoformat() if self.last_run_at else None,
            "created_at": to_cst(self.created_at).isoformat() if self.created_at else None,
            "updated_at": to_cst(self.updated_at).isoformat() if self.updated_at else None,
        }

    def __repr__(self):
        return f"<ScheduledTask {self.app_id} [{self.cron_hour}:{self.cron_minute}]>"
