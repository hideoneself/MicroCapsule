"""
认证 API 路由

处理用户注册、登录、获取当前用户信息、修改密码。
"""
import datetime
import hashlib

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi import Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.user import User
from app.services.auth import (
    create_access_token,
    get_current_auth_session,
    get_current_user,
    get_client_ip,
    validate_password,
    validate_username,
    rate_limit_allowed,
    rate_limit_record,
)
from app.models.auth_session import AuthSession
from app.services.sessions import create_session, revoke_session, revoke_user_sessions
from app.services.login_access import EMPTY_LOGIN_ACCESS_RULES
from app.services.login_security import (
    SecurityPolicy,
    check_login_allowed,
    normalize_client_ip,
    normalize_username,
    record_login_failure,
    record_login_success,
)
from app.log_utils import get_audit_logger
from app.config import settings
import logging


audit_logger = logging.getLogger("microcapsule.audit")
# Tests may inject a clock-controlled policy. Production resolves the singleton on
# every login so an administrator update takes effect without a restart.
login_security_policy = None


router = APIRouter(prefix="/api/auth", tags=["认证"])


# ---- 请求/响应模型 ----

class LoginRequest(BaseModel):
    username: str
    password: str


class RegisterRequest(BaseModel):
    username: str
    password: str
    display_name: str = ""
    role: str = "user"


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: dict
    require_password_change: bool = False


class SessionItemResponse(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    current: bool
    device_label: str = Field(max_length=128)
    user_agent: str = Field(max_length=160)
    client_ip: str = Field(max_length=64)
    created_at: str
    last_seen_at: str
    expires_at: str
    revoked_at: str | None = None
    revoked_reason: str | None = Field(default=None, max_length=64)


class SessionListResponse(BaseModel):
    items: list[SessionItemResponse]


class SessionRevokeResponse(BaseModel):
    message: str
    revoked: bool


class SessionRevokeManyResponse(BaseModel):
    message: str
    revoked_count: int = Field(ge=0)


def _utc_iso(value):
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=datetime.timezone.utc)
    return value.astimezone(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def _session_response(session: AuthSession, current_sid: str):
    return {
        "session_id": session.session_id,
        "current": session.session_id == current_sid,
        "device_label": (session.device_label or "")[:128],
        "user_agent": (session.user_agent or "")[:160],
        "client_ip": (session.client_ip or "")[:64],
        "created_at": _utc_iso(session.created_at),
        "last_seen_at": _utc_iso(session.last_seen_at),
        "expires_at": _utc_iso(session.expires_at),
        "revoked_at": _utc_iso(session.revoked_at),
        "revoked_reason": (session.revoked_reason or "")[:64] or None,
    }


def _sid_fingerprint(session_id: str) -> str:
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:12]


def _issue_platform_token(db: Session, user: User, request: Request, *, record_login=False) -> str:
    """Atomically persist pending user/session state before exposing its JWT."""
    try:
        # Registration needs the generated user ID before the session FK is flushed.
        # Login/password change may already have a transaction; do not nest begin().
        db.flush()
        auth_session = create_session(db, user, request)
        if record_login:
            user.last_login_at = auth_session.created_at
        token = create_access_token(user, auth_session)
        db.commit()
        return token
    except Exception:
        db.rollback()
        raise


# ---- 路由 ----

@router.get("/registration")
def registration_status():
    from fastapi.responses import JSONResponse

    return JSONResponse({"enabled": settings.registration_enabled}, headers={"Cache-Control": "no-store"})


@router.post("/register", response_model=TokenResponse)
def register(req: RegisterRequest, request: Request, db: Session = Depends(get_db)):
    """注册新用户（开放注册仅允许 user 角色）"""
    if not settings.registration_enabled:
        raise HTTPException(status_code=403, detail="平台已关闭开放注册")

    ip = get_client_ip(request)
    if not getattr(settings, "login_access_rules", EMPTY_LOGIN_ACCESS_RULES).allows(ip, req.username):
        audit_logger.info("action=register result=failed reason=login_access_rules")
        raise HTTPException(status_code=403, detail="当前来源或账号不允许注册")

    # 注册限流（按 IP），防止批量注册
    rate_key = f"register:{ip}"
    if not rate_limit_allowed(rate_key):
        raise HTTPException(status_code=429, detail="注册尝试过于频繁，请稍后再试")

    # 开放注册仅允许普通用户角色，developer/admin 需由管理员创建
    if req.role not in ("user",):
        rate_limit_record(rate_key)
        audit_logger.info(
            f"user={req.username} ip={ip} action=register result=failed "
            f"reason=invalid_role role={req.role}"
        )
        raise HTTPException(
            status_code=400,
            detail="开放注册仅支持普通用户角色，如需开发者权限请联系管理员",
        )

    username_err = validate_username(req.username)
    if username_err:
        rate_limit_record(rate_key)
        audit_logger.info(
            f"user={req.username} ip={ip} action=register result=failed "
            f"reason=invalid_username"
        )
        raise HTTPException(status_code=400, detail=username_err)

    password_err = validate_password(req.password)
    if password_err:
        rate_limit_record(rate_key)
        audit_logger.info(
            f"user={req.username} ip={ip} action=register result=failed "
            f"reason=invalid_password"
        )
        raise HTTPException(status_code=400, detail=password_err)

    existing = db.query(User).filter(User.username == req.username).first()
    if existing:
        rate_limit_record(rate_key)
        audit_logger.info(
            f"user={req.username} ip={ip} action=register result=failed "
            f"reason=username_exists"
        )
        raise HTTPException(status_code=400, detail="用户名已存在")

    user = User(
        username=req.username,
        role="user",
        display_name=req.display_name or req.username,
        password_changed=True,  # 自注册用户已自行设置密码
    )
    user.set_password(req.password)
    db.add(user)
    token = _issue_platform_token(db, user, request)
    rate_limit_record(rate_key, reset=True)

    audit_logger.info(
        f"user={req.username} ip={ip} action=register result=success "
        f"role={user.role}"
    )

    return TokenResponse(
        access_token=token,
        user=user.to_dict(),
        require_password_change=False,
    )


@router.post("/login", response_model=TokenResponse)
def login(req: LoginRequest, request: Request, db: Session = Depends(get_db)):
    """用户登录"""
    policy = login_security_policy or SecurityPolicy.from_settings(settings)
    client_ip = get_client_ip(request)
    try:
        ip = normalize_client_ip(client_ip)
    except ValueError:
        # A malformed trusted-proxy value must fail closed into one bounded bucket.
        ip = "0.0.0.0"
    try:
        username_key = normalize_username(req.username)
    except ValueError:
        username_key = "<invalid>"

    if not getattr(settings, "login_access_rules", EMPTY_LOGIN_ACCESS_RULES).allows(client_ip, req.username):
        audit_logger.info("user=%s ip=%s action=login result=failed reason=login_access_rules", username_key, ip)
        raise HTTPException(status_code=401, detail="用户名或密码错误")

    decision = check_login_allowed(
        db, req.username, ip, policy
    )
    # Persist every IP attempt before the comparatively expensive password check.
    db.commit()
    if decision.account_unlocked:
        audit_logger.info(
            f"user={username_key} ip={ip} action=login_security result=success "
            "reason=account_unlocked"
        )
    if not decision.ip_allowed:
        audit_logger.info(
            f"user={username_key} ip={ip} action=login result=failed "
            "reason=ip_rate_limited"
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="登录请求过于频繁，请稍后再试",
        )
    if not decision.account_allowed:
        audit_logger.info(
            f"user={username_key} ip={ip} action=login result=failed "
            "reason=account_locked"
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误",
        )

    user = db.query(User).filter(User.username == req.username).first()
    if not user or not user.verify_password(req.password):
        if username_key != "<invalid>":
            state = record_login_failure(
                db, username_key, policy
            )
            locked = state.consecutive_failures >= policy.account_failure_limit
        else:
            locked = False
        db.commit()
        audit_logger.info(
            f"user={username_key} ip={ip} action=login result=failed "
            f"reason={'account_locked' if locked else 'wrong_credentials'}"
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误",
        )

    # The reset commits atomically with the new session. Issuance rollback leaves
    # the prior failure state intact.
    record_login_success(db, username_key)
    token = _issue_platform_token(db, user, request, record_login=True)
    audit_logger.info(
        f"user={username_key} ip={ip} action=login result=success "
        f"role={user.role}"
    )

    return TokenResponse(
        access_token=token,
        user=user.to_dict(),
        require_password_change=not user.password_changed,
    )


@router.get("/me")
def get_me(user: User = Depends(get_current_user)):
    """获取当前登录用户信息"""
    return {
        "user": user.to_dict(),
        "require_password_change": not user.password_changed,
    }


@router.get("/sessions", response_model=SessionListResponse)
def list_sessions(
    user: User = Depends(get_current_user),
    current: AuthSession = Depends(get_current_auth_session),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(AuthSession)
        .filter(AuthSession.user_id == user.id)
        .order_by(AuthSession.created_at.desc(), AuthSession.session_id.asc())
        .all()
    )
    return {"items": [_session_response(row, current.session_id) for row in rows]}


@router.delete("/sessions/{session_id}", response_model=SessionRevokeResponse)
def delete_session(
    session_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    target = db.get(AuthSession, session_id) if 1 <= len(session_id) <= 64 else None
    if target is None or target.user_id != user.id:
        raise HTTPException(status_code=404, detail="会话不存在")
    actor_username = user.username
    actor_id = user.id
    fingerprint = _sid_fingerprint(target.session_id)
    try:
        changed = revoke_session(
            db, target, reason="user_revoked", revoked_by_user_id=actor_id
        )
        db.commit()
    except Exception:
        db.rollback()
        audit_logger.warning(
            "user=%s action=session_revoke result=failure reason=database_error target=%s",
            actor_username, fingerprint,
        )
        raise
    audit_logger.info(
        "user=%s action=session_revoke result=success changed=%s target=%s",
        actor_username, changed, fingerprint,
    )
    return {"message": "会话已撤销", "revoked": changed}


@router.post("/logout", response_model=SessionRevokeResponse)
def logout(
    user: User = Depends(get_current_user),
    current: AuthSession = Depends(get_current_auth_session),
    db: Session = Depends(get_db),
):
    actor_username = user.username
    actor_id = user.id
    fingerprint = _sid_fingerprint(current.session_id)
    try:
        changed = revoke_session(
            db, current, reason="logout", revoked_by_user_id=actor_id
        )
        db.commit()
    except Exception:
        db.rollback()
        audit_logger.warning(
            "user=%s action=logout result=failure reason=database_error target=%s",
            actor_username, fingerprint,
        )
        raise
    audit_logger.info(
        "user=%s action=logout result=success changed=%s target=%s",
        actor_username, changed, fingerprint,
    )
    return {"message": "已退出当前会话", "revoked": changed}


@router.post("/logout-others", response_model=SessionRevokeManyResponse)
def logout_others(
    user: User = Depends(get_current_user),
    current: AuthSession = Depends(get_current_auth_session),
    db: Session = Depends(get_db),
):
    actor_username = user.username
    actor_id = user.id
    current_sid = current.session_id
    try:
        count = revoke_user_sessions(
            db,
            actor_id,
            reason="logout_others",
            revoked_by_user_id=actor_id,
            exclude_session_id=current_sid,
        )
        db.commit()
    except Exception:
        db.rollback()
        audit_logger.warning(
            "user=%s action=logout_others result=failure reason=database_error",
            actor_username,
        )
        raise
    audit_logger.info(
        "user=%s action=logout_others result=success count=%s", actor_username, count
    )
    return {"message": "其他会话已退出", "revoked_count": count}


@router.post("/change-password")
def change_password(
    req: ChangePasswordRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """修改密码"""
    if not user.verify_password(req.old_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="原密码错误",
        )
    password_err = validate_password(req.new_password)
    if password_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=password_err,
        )
    try:
        user.set_password(req.new_password)
        user.password_changed = True
        user.password_version = (user.password_version or 1) + 1
        revoke_user_sessions(
            db,
            user.id,
            reason="password_changed",
            revoked_by_user_id=user.id,
        )
        user_payload = user.to_dict()
        # Password change, old-session revocation, and replacement issuance commit once.
        token = _issue_platform_token(db, user, request)
    except Exception:
        db.rollback()
        raise
    return {
        "message": "密码修改成功",
        "access_token": token,
        "user": user_payload,
    }
