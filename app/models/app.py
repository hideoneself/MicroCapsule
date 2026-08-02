"""
微应用（MicroApp）与运行日志模型

微应用通过 ZIP 包上传，解压后在隔离沙箱中执行。
"""
import datetime
import json

from sqlalchemy import String, Integer, DateTime, Text, Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base, utcnow, to_cst


class MicroApp(Base):
    """微应用注册表"""
    __tablename__ = "micro_apps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    app_id: Mapped[str] = mapped_column(
        String(128), unique=True, nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    version: Mapped[str] = mapped_column(String(32), default="1.0.0")
    description: Mapped[str] = mapped_column(Text, default="")

    # 所属开发者
    owner_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)

    # 应用状态
    status: Mapped[str] = mapped_column(
        SAEnum("stopped", "running", "error", name="app_status"),
        nullable=False,
        default="stopped",
    )

    # 存储路径（相对 apps_dir）
    storage_path: Mapped[str] = mapped_column(String(256), nullable=False)

    # 资源限制（来自 config.json）
    max_memory_mb: Mapped[int] = mapped_column(Integer, default=2048)
    # CPU 时间预算（秒，超出后由内核/平台终止）
    max_cpu_time_s: Mapped[int] = mapped_column(Integer, default=300)

    # 当前进程 PID（-1 表示未运行）
    # 应用访问端口（由平台分配）
    port: Mapped[int] = mapped_column(Integer, default=0)

    pid: Mapped[int] = mapped_column(Integer, default=-1)

    # 运行时配置（JSON 格式，如 API Key、数据库连接等）
    runtime_config: Mapped[str] = mapped_column(Text, default="{}")
    runtime_env: Mapped[str] = mapped_column(Text, default="")

    # 上传时间戳
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, default=utcnow
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime,
        default=utcnow,
        onupdate=utcnow,
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "app_id": self.app_id,
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "owner_id": self.owner_id,
            "status": self.status,
            "max_memory_mb": self.max_memory_mb,
            "max_cpu_time_s": self.max_cpu_time_s,
            "pid": self.pid,
            "port": self.port,
            "runtime_config": self.runtime_config or "{}",
            "runtime_env": self.runtime_env or "",
            "created_at": to_cst(self.created_at).isoformat() if self.created_at else None,
            "updated_at": to_cst(self.updated_at).isoformat() if self.updated_at else None,
        }

    def __repr__(self):
        return f"<MicroApp {self.app_id} v{self.version} [{self.status}]>"


class AppLog(Base):
    """微应用运行日志"""
    __tablename__ = "app_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    app_id: Mapped[str] = mapped_column(
        String(128), nullable=False, index=True
    )
    log_type: Mapped[str] = mapped_column(
        SAEnum("stdout", "stderr", "system", name="log_type"),
        nullable=False,
        default="system",
    )
    message: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, default=utcnow
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "app_id": self.app_id,
            "log_type": self.log_type,
            "message": self.message,
            "created_at": to_cst(self.created_at).isoformat() if self.created_at else None,
        }


class AppUploadRecord(Base):
    """微应用上传记录"""
    __tablename__ = "app_upload_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    app_id: Mapped[str] = mapped_column(
        String(128), nullable=False, index=True
    )
    version: Mapped[str] = mapped_column(String(32), default="1.0.0")
    file_name: Mapped[str] = mapped_column(String(256), nullable=False)
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    uploaded_by: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="success")
    scan_findings: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, default=utcnow
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "app_id": self.app_id,
            "version": self.version,
            "file_name": self.file_name,
            "file_size": self.file_size,
            "uploaded_by": self.uploaded_by,
            "status": self.status,
            "created_at": to_cst(self.created_at).isoformat() if self.created_at else None,
        }
