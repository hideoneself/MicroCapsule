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
            "created_at": to_cst(self.created_at).isoformat() if self.created_at else None,
        }

    def __repr__(self):
        return f"<PlatformUpgrade v{self.version} [{self.status}]>"
