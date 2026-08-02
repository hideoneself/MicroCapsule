"""
认证与授权服务（JWT + RBAC）

提供 JWT token 生成/验证、密码哈希、角色权限校验。
"""
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from jose import JWTError, jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models.user import User

# HTTP Bearer token 安全方案
bearer_scheme = HTTPBearer(auto_error=False)

# 角色层级（数字越大权限越高）
ROLE_HIERARCHY = {"user": 0, "developer": 1, "admin": 2}

# 用户名规范：3-32 位字母/数字/下划线
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,32}$")

# 简单的内存限流（单进程有效；多 worker 部署请改用 Redis 等共享存储）
_rate_limits: dict = {}
_rate_lock = threading.Lock()
RATE_LIMIT_MAX_ATTEMPTS = 5
RATE_LIMIT_WINDOW_SECONDS = 300


def validate_username(username: str) -> Optional[str]:
    """校验用户名格式，返回错误信息或 None"""
    if not isinstance(username, str) or not USERNAME_RE.match(username):
        return "用户名仅支持 3-32 位字母、数字、下划线"
    return None


def validate_password(password: str) -> Optional[str]:
    """校验密码强度，返回错误信息或 None（bcrypt 仅使用前 72 字节）"""
    if not password or len(password) < 6:
        return "密码长度至少 6 位"
    if len(password.encode("utf-8")) > 72:
        return "密码过长（bcrypt 仅支持最多 72 字节）"
    return None


def rate_limit_allowed(key: str) -> bool:
    """检查 key 是否超过失败次数限制（未超过/已过窗口返回 True）"""
    with _rate_lock:
        now = time.time()
        count, start = _rate_limits.get(key, (0, now))
        if now - start > RATE_LIMIT_WINDOW_SECONDS:
            count, start = 0, now
        return count < RATE_LIMIT_MAX_ATTEMPTS


def rate_limit_record(key: str, reset: bool = False) -> None:
    """记录一次失败尝试；reset=True 时清空该 key 的计数"""
    with _rate_lock:
        now = time.time()
        if reset:
            _rate_limits.pop(key, None)
            return
        count, start = _rate_limits.get(key, (0, now))
        if now - start > RATE_LIMIT_WINDOW_SECONDS:
            count, start = 0, now
        _rate_limits[key] = (count + 1, start)

# 权限矩阵
PERMISSIONS = {
    "browse_market":     {"user": True, "developer": True, "admin": True},
    "view_logs":         {"user": True, "developer": "own", "admin": True},
    "upload_app":        {"user": False, "developer": True, "admin": True},
    "manage_lifecycle":  {"user": False, "developer": "own", "admin": True},
    "update_delete_app": {"user": False, "developer": "own", "admin": True},
    "system_admin":      {"user": False, "developer": False, "admin": True},
    "view_all_logs":     {"user": False, "developer": False, "admin": True},
}


def create_access_token(user: User, expires_delta: Optional[timedelta] = None) -> str:
    """创建 JWT 访问令牌"""
    to_encode = {
        "sub": str(user.id),
        "username": user.username,
        "role": user.role,
        "pwdv": user.password_version or 1,
    }
    if expires_delta:
        expire = datetime.now(timezone.utc) + expires_delta
    else:
        expire = datetime.now(timezone.utc) + timedelta(hours=24)
    to_encode["exp"] = expire
    return jwt.encode(to_encode, settings.secret_key, algorithm="HS256")


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    """从 JWT 令牌解析并获取当前用户"""
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="未提供认证凭据",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = credentials.credentials
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=["HS256"])
        user_id: str = payload.get("sub")
        if user_id is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="无效的令牌"
            )
    except JWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="无效的令牌"
        )

    try:
        user_id_int = int(user_id)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="无效的令牌"
        )

    user = db.query(User).filter(User.id == user_id_int).first()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="用户不存在"
        )
    # 密码已变更/重置后，旧令牌立即失效
    if (user.password_version or 1) != payload.get("pwdv", 1):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="登录状态已失效，请重新登录",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def check_permission(user: User, permission: str, owner_id: Optional[int] = None) -> bool:
    """
    检查用户是否具有指定权限

    Args:
        user: 当前用户
        permission: 权限名称
        owner_id: 资源所有者 ID（用于校验 "own" 级别权限）

    Returns:
        bool: 是否允许
    """
    rule = PERMISSIONS.get(permission, {})
    allowed = rule.get(user.role, False)

    if allowed == "own":
        if owner_id is not None and user.id == owner_id:
            return True
        if user.role == "admin":
            return True
        return False

    return bool(allowed)


def require_permission(permission: str):
    """FastAPI 依赖：校验权限的装饰器工厂"""
    def _checker(
        user: User = Depends(get_current_user),
    ):
        if not check_permission(user, permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"权限不足：需要 '{permission}' 权限",
            )
        return user
    return _checker


def require_owner_or_admin(permission: str):
    """FastAPI 依赖：校验资源归属或管理员权限"""
    def _checker(
        app_owner_id: int,
        user: User = Depends(get_current_user),
    ):
        if user.role == "admin":
            return user
        if user.id == app_owner_id and check_permission(user, permission):
            return user
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="权限不足：只能操作自己的应用",
        )
    return _checker


def require_password_changed(
    request: Request,
    user: User = Depends(get_current_user),
) -> User:
    """FastAPI 依赖：检查用户是否已修改过默认密码"""
    allowed_paths = ("/api/auth/change-password", "/api/auth/me")
    if request.url.path in allowed_paths:
        return user
    if user.password_changed:
        return user
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="请先修改默认密码后再使用平台",
        headers={"X-Require-Password-Change": "true"},
    )


def get_current_user_no_error(request: Request) -> Optional[dict]:
    """
    从 JWT 令牌中解析用户信息，不抛异常。
    用于无需严格依赖注入的场景（如代理处理器），失败时返回 None。
    """
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return None
    try:
        token = auth_header.replace("Bearer ", "")
        payload = jwt.decode(token, settings.secret_key, algorithms=["HS256"])
        user_id = int(payload.get("sub", 0))
        # 校验密码版本，确保改密后的旧令牌不再被认可
        from app.database import SessionLocal
        session = SessionLocal()
        try:
            user = session.query(User).filter(User.id == user_id).first()
            if user is None or (user.password_version or 1) != payload.get("pwdv", 1):
                return None
        finally:
            session.close()
        return {
            "id": user_id,
            "username": payload.get("username", "unknown"),
            "role": payload.get("role", "user"),
        }
    except JWTError:
        return None
    except Exception:
        return None


def get_client_ip(request: Request) -> str:
    """获取客户端真实 IP（优先取 X-Forwarded-For）"""
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client:
        return request.client.host
    return "unknown"
