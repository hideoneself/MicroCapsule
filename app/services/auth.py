"""
认证与授权服务（JWT + RBAC）

提供 JWT token 生成/验证、密码哈希、角色权限校验。
"""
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

    user = db.query(User).filter(User.id == int(user_id)).first()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="用户不存在"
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
        # 开发者仅允许操作自有资源
        if owner_id is not None and user.id == owner_id:
            return True
        # admin 可以操作所有资源
        if user.role == "admin":
            return True
        return False

    return bool(allowed)


def require_permission(permission: str):
    """
    FastAPI 依赖：校验权限的装饰器工厂

    用法: Depends(require_permission("upload_app"))
    """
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
    """
    FastAPI 依赖：校验资源归属或管理员权限

    需要在路由中通过 app_owner_id 传递资源所有者 ID。
    """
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
    """
    FastAPI 依赖：检查用户是否已修改过默认密码。

    若未修改（首次登录使用默认密码），仅允许访问 /api/auth/change-password，
    其他接口返回 403 提示修改密码。
    """
    # 放行密码修改接口和登录/注册接口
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
