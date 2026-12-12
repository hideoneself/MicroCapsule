"""
微应用（MicroApp）与运行日志模型

微应用通过 ZIP 包上传，解压后在隔离沙箱中执行。
"""
import datetime
import json

from sqlalchemy import ForeignKey, String, Integer, Float, DateTime, Text, Boolean, Enum as SAEnum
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
        SAEnum("stopped", "running", "stopping", "error", name="app_status"),
        nullable=False,
        default="stopped",
    )

    # 存储路径（相对 apps_dir）
    # 平台正常停机前保存恢复意图，不将手动停止或已完成的任务自动重启。
    resume_on_start: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )

    storage_path: Mapped[str] = mapped_column(String(256), nullable=False)

    # 资源限制（来自 config.json）
    max_memory_mb: Mapped[int] = mapped_column(Integer, default=256)
    # CPU 时间预算（秒，超出后由内核/平台终止）
    max_cpu_time_s: Mapped[int] = mapped_column(Integer, default=300)

    execution_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="service", server_default="service")
    web_ui: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1")
    report_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    health_path: Mapped[str] = mapped_column(String(256), nullable=False, default="", server_default="")
    restart_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    restart_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    last_error: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    network_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="shared", server_default="shared")
    max_disk_mb: Mapped[int] = mapped_column(Integer, nullable=False, default=1024, server_default="1024")

    # 运行时与 OCI 容器元数据（默认值保持既有 Python 微应用兼容）
    runtime_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="python"
    )
    image_ref: Mapped[str] = mapped_column(
        String(512), nullable=False, default=""
    )
    image_digest: Mapped[str] = mapped_column(
        String(71), nullable=False, default="", server_default=""
    )
    container_id: Mapped[str] = mapped_column(
        String(128), nullable=False, default=""
    )
    runtime_host: Mapped[str] = mapped_column(
        String(253), nullable=False, default="", server_default=""
    )
    container_port: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    max_cpu: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)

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
            "execution_mode": self.execution_mode,
            "web_ui": self.web_ui,
            "report_enabled": self.report_enabled,
            "health_path": self.health_path,
            "restart_limit": self.restart_limit,
            "restart_count": self.restart_count,
            "last_error": self.last_error,
            "network_mode": self.network_mode,
            "max_disk_mb": self.max_disk_mb,
            "runtime_type": self.runtime_type,
            "image_ref": self.image_ref,
            "container_id": self.container_id,
            "runtime_host": self.runtime_host,
            "container_port": self.container_port,
            "max_cpu": self.max_cpu,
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


class AppAccessGrant(Base):
    """Explicit access; no grants means admin/developer-owner only."""
    __tablename__ = 'app_access_grants'
    app_id: Mapped[str] = mapped_column(ForeignKey('micro_apps.app_id', ondelete='CASCADE'), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'), primary_key=True)
    can_manage: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class AppLaunchTicket(Base):
    """Only a digest is persisted; a launch ticket is consumed once."""
    __tablename__ = 'app_launch_tickets'
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    app_id: Mapped[str] = mapped_column(ForeignKey('micro_apps.app_id', ondelete='CASCADE'), nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    password_version: Mapped[int] = mapped_column(Integer, nullable=False)
    expires_at: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
