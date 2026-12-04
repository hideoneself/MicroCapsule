"""
认证与授权服务（JWT + RBAC）

提供 JWT token 生成/验证、密码哈希、角色权限校验。
"""
import ipaddress
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Optional

from jose import JWTError, jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models.user import User

if TYPE_CHECKING:
    from app.models.auth_session import AuthSession

# HTTP Bearer token 安全方案
bearer_scheme = HTTPBearer(auto_error=False)

# 角色层级（数字越大权限越高）
ROLE_HIERARCHY = {"user": 0, "developer": 1, "admin": 2}

# 微应用代理令牌的类型标识：平台鉴权必须拒绝此类令牌，
# 防止微应用拿到用户令牌后冒充用户调用平台 API。
APP_TOKEN_TYP = "microapp"
# 应用令牌有效期（秒）：短期失效，降低泄露影响
APP_TOKEN_TTL_SECONDS = 300

# 用户名规范：3-32 位字母/数字/下划线
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,32}$")

# 简单的内存限流（单进程有效；多 worker 部署请改用 Redis 等共享存储）
_rate_limits: dict = {}
_rate_lock = threading.Lock()
_rate_last_prune = 0.0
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
        _prune_rate_limits()
        now = time.time()
        count, start = _rate_limits.get(key, (0, now))
        if now - start > RATE_LIMIT_WINDOW_SECONDS:
            count, start = 0, now
        return count < RATE_LIMIT_MAX_ATTEMPTS


def rate_limit_record(key: str, reset: bool = False) -> None:
    """记录一次失败尝试；reset=True 时清空该 key 的计数"""
    with _rate_lock:
        _prune_rate_limits()
        now = time.time()
        if reset:
            _rate_limits.pop(key, None)
            return
        count, start = _rate_limits.get(key, (0, now))
        if now - start > RATE_LIMIT_WINDOW_SECONDS:
            count, start = 0, now
        _rate_limits[key] = (count + 1, start)


def _prune_rate_limits() -> None:
    """每小时清理一次已过窗口的限流记录，避免字典无限增长（需持有 _rate_lock）"""
    global _rate_last_prune
    now = time.time()
    if now - _rate_last_prune < 3600:
        return
    expired = [
        k for k, (count, start) in _rate_limits.items()
        if now - start > RATE_LIMIT_WINDOW_SECONDS
    ]
    for k in expired:
        _rate_limits.pop(k, None)
    _rate_last_prune = now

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


def create_access_token(user: User, session: "AuthSession") -> str:
    """创建 JWT 访问令牌"""
    to_encode = {
        "typ": "platform",
        "authv": 2,
        "sub": str(user.id),
        "username": user.username,
        "role": user.role,
        "pwdv": user.password_version or 1,
        "sid": session.session_id,
    }
    expire = session.expires_at
    if expire.tzinfo is None:
        expire = expire.replace(tzinfo=timezone.utc)
    to_encode["exp"] = expire
    return jwt.encode(to_encode, settings.secret_key, algorithm="HS256")


def _authentication_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="无效的认证凭据",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _decode_platform_token(token: str) -> Optional[dict]:
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=["HS256"])
        if payload.get("typ") != "platform" or payload.get("authv") != 2:
            return None
        if not isinstance(payload.get("sid"), str):
            return None
        int(payload.get("sub"))
        return payload
    except (JWTError, TypeError, ValueError):
        return None


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    """从 JWT 令牌解析并获取当前用户"""
    if credentials is None:
        raise _authentication_error()
    payload = _decode_platform_token(credentials.credentials)
    if payload is None:
        raise _authentication_error()
    user_id_int = int(payload["sub"])

    user = db.query(User).filter(User.id == user_id_int).first()
    if user is None:
        raise _authentication_error()
    from app.services.sessions import touch_session, validate_session

    session = validate_session(db, payload["sid"], user)
    if session is None or (user.password_version or 1) != payload.get("pwdv"):
        raise _authentication_error()
    if touch_session(db, session):
        try:
            db.commit()
        except Exception:
            db.rollback()
    return user


def get_current_auth_session(
    user: User = Depends(get_current_user),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> "AuthSession":
    """Return the already-authenticated request's persisted session."""
    if credentials is None:
        raise _authentication_error()
    payload = _decode_platform_token(credentials.credentials)
    if payload is None:
        raise _authentication_error()
    from app.models.auth_session import AuthSession

    session = db.get(AuthSession, payload["sid"])
    if session is None or session.user_id != user.id or session.revoked_at is not None:
        raise _authentication_error()
    return session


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


def get_user_info_from_token(token: str) -> Optional[dict]:
    """
    解析单个 JWT 为用户信息 dict，校验签名与密码版本；无效/应用令牌返回 None。
    """
    try:
        payload = _decode_platform_token(token)
        if payload is None:
            return None
        user_id = int(payload["sub"])
        from app.database import SessionLocal
        from app.services.sessions import touch_session, validate_session
        db = SessionLocal()
        try:
            user = db.query(User).filter(User.id == user_id).first()
            auth_session = validate_session(db, payload["sid"], user) if user else None
            if (
                user is None
                or auth_session is None
                or (user.password_version or 1) != payload.get("pwdv")
            ):
                return None
            user_info = {
                "id": user_id,
                "username": user.username,
                "role": user.role,
                "password_changed": user.password_changed,
                "password_version": user.password_version or 1,
            }
            if touch_session(db, auth_session):
                try:
                    db.commit()
                except Exception:
                    db.rollback()
        finally:
            db.close()
        return user_info
    except Exception:
        return None


def get_current_user_no_error(request: Request) -> Optional[dict]:
    """
    从请求的 JWT 令牌中解析用户信息，不抛异常。
    用于无需严格依赖注入的场景（如代理处理器），失败时返回 None。
    """
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return None
    return get_user_info_from_token(auth_header[len("Bearer "):])


def create_app_access_token(
    user_info: dict,
    app_id: str,
    expires_delta: Optional[timedelta] = None,
) -> str:
    """
    为微应用代理签发短期受限令牌：
    - 有效期默认 5 分钟，过期即失效；
    - 携带 app_id 限定目标应用；
    - 携带 sub / username / role，供微应用判断普通/管理权限；
    - typ=microapp，平台鉴权会拒绝该令牌（不可用于冒充用户调用平台 API）。
    """
    to_encode = {
        "sub": str(user_info.get("id", 0)),
        "username": user_info.get("username", "unknown"),
        "role": user_info.get("role", "user"),
        "pwdv": user_info.get("password_version", 1) or 1,
        "typ": APP_TOKEN_TYP,
        "app_id": app_id,
    }
    expire = datetime.now(timezone.utc) + (
        expires_delta or timedelta(seconds=APP_TOKEN_TTL_SECONDS)
    )
    to_encode["exp"] = expire
    return jwt.encode(to_encode, settings.secret_key, algorithm="HS256")


def get_client_ip(request: Request) -> str:
    """
    Resolve the first untrusted client hop from an append-style proxy chain.

    X-Forwarded-For is ignored unless the direct TCP peer is inside an explicitly
    configured trusted IP/CIDR. Starting at the peer, only trusted hops are removed
    from right to left; attacker-controlled values farther left cannot replace the
    first untrusted address. Malformed/oversized chains fail closed to the peer.
    """
    if not request.client:
        return "unknown"
    try:
        peer = ipaddress.ip_address(request.client.host)
    except (TypeError, ValueError):
        return "unknown"
    peer_text = str(peer)
    trusted_networks = getattr(settings, "trusted_proxy_networks", ())
    if not trusted_networks or not any(peer in network for network in trusted_networks):
        return peer_text

    forwarded = request.headers.get("X-Forwarded-For", "")
    if not forwarded or len(forwarded) > 4096:
        return peer_text
    raw_hops = [item.strip() for item in forwarded.split(",")]
    if len(raw_hops) > 64 or any(not item for item in raw_hops):
        return peer_text
    try:
        hops = [ipaddress.ip_address(item) for item in raw_hops]
    except ValueError:
        return peer_text

    chain = [*hops, peer]
    while chain and any(chain[-1] in network for network in trusted_networks):
        chain.pop()
    return str(chain[-1]) if chain else peer_text
