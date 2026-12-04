"""
平台升级包模型

记录平台升级包的上传与版本管理。
"""
import datetime

from sqlalchemy import String, Integer, DateTime, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base, utcnow, to_cst


class PlatformUpgrade(Base):
    """平台升级包"""
    __tablename__ = "platform_upgrades"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    version: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    file_name: Mapped[str] = mapped_column(String(256), nullable=False)
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    description: Mapped[str] = mapped_column(String(256), default="")
    uploaded_by: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending")
    task_id: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True, index=True)
    phase: Mapped[str] = mapped_column(String(32), nullable=False, default="legacy")
    safe_message: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    started_at: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, default=utcnow
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "version": self.version,
            "file_name": self.file_name,
            "file_size": self.file_size,
            "description": self.description,
            "uploaded_by": self.uploaded_by,
            "status": self.status,
            "task_id": self.task_id,
            "phase": self.phase,
            "safe_message": self.safe_message,
            "started_at": to_cst(self.started_at).isoformat() if self.started_at else None,
            "finished_at": to_cst(self.finished_at).isoformat() if self.finished_at else None,
            "created_at": to_cst(self.created_at).isoformat() if self.created_at else None,
        }

    def __repr__(self):
        return f"<PlatformUpgrade v{self.version} [{self.status}]>"
