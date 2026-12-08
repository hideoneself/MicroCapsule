"""
用户与 RBAC 角色模型

支持三级角色体系：
- user:      普通用户，仅可浏览应用市场与查看日志
- developer: 开发者，可上传/管理自有微应用
- admin:     系统管理员，拥有全部权限
"""
import datetime

from sqlalchemy import String, Integer, DateTime, Boolean, Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column
import bcrypt

from app.database import Base, utcnow, to_cst


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    _password_hash: Mapped[str] = mapped_column("password_hash", String(128), nullable=False)
    role: Mapped[str] = mapped_column(
        SAEnum("user", "developer", "admin", name="user_role"),
        nullable=False,
        default="user",
        index=True,
    )
    display_name: Mapped[str] = mapped_column(String(64), default="")
    password_changed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # 密码版本号：修改密码/重置密码时递增，使旧 JWT 立即失效
    password_version: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1"
    )
    last_login_at: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, default=utcnow
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime,
        default=utcnow,
        onupdate=utcnow,
    )

    def set_password(self, password: str):
        """设置密码（bcrypt 哈希）"""
        pwd_bytes = password.encode("utf-8")
        if len(pwd_bytes) > 72:
            raise ValueError("密码不能超过 72 字节")
        self._password_hash = bcrypt.hashpw(pwd_bytes, bcrypt.gensalt()).decode("utf-8")

    def verify_password(self, password: str) -> bool:
        """验证密码"""
        return bcrypt.checkpw(
            password.encode("utf-8"), self._password_hash.encode("utf-8")
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "username": self.username,
            "role": self.role,
            "display_name": self.display_name,
            "password_changed": self.password_changed,
            "created_at": to_cst(self.created_at).isoformat() if self.created_at else None,
        }

    def __repr__(self):
        return f"<User {self.username} role={self.role}>"
