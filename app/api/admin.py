"""
系统管理员 API 路由

用户管理、角色变更、系统配置查看等管理功能。
"""
import hashlib
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, File, Form, UploadFile, Request
from pydantic import BaseModel, Field, ValidationError, model_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db, utcnow
from app.config import persist_backup_settings, persist_login_access_rules, persist_registration_setting, persist_security_policy, security_policy_values, settings
from app.services.log_presentation import admin_audit_line, admin_audit_record, admin_audit_text, public_log_text
from app.services.system_cpu import system_cpu
from app.services.performance_history import performance_history, system_memory_stats
from app.services.scheduled_backup import backup_status
from app.models.operations_history import HealthAcknowledgement
import os, glob, stat
from app.models.user import User
from app.models.app import MicroApp, AppAccessGrant, AppLaunchTicket
from app.services.app_access import explicit_permission, lock_permission_apps
from app.services.app_audit import audit_permission
from app.services.app_health_monitor import HEALTH_EVENTS, app_health_monitor
from app.services.login_access import EMPTY_LOGIN_ACCESS_RULES, LoginAccessRules, MAX_RULES_PER_LIST
from app.services.auth import (
    get_current_user,
    get_client_ip,
    require_permission,
    require_password_changed,
    validate_password,
    validate_username,
)
from app.models.upgrade import PlatformUpgrade
from app.api.common import (
    clamp_page,
    _parse_proc_statm,
    is_within,
    filter_tar_members,
    filter_zip_names,
    walk_project_entries,
)
import zipfile, tarfile, shutil, datetime
import logging
from app.models.auth_session import AuthSession
from app.services.sessions import revoke_session, revoke_user_sessions

logger = logging.getLogger("microcapsule.admin")
audit_logger = logging.getLogger("microcapsule.audit")

router = APIRouter(prefix="/api/admin", tags=["系统管理"])


# ---- 请求/响应模型 ----

class CreateUserRequest(BaseModel):
    """管理员创建用户请求"""
    username: str
    password: str
    role: str = "user"
    display_name: str = ""


class UserUpdateRequest(BaseModel):
    role: str = None
    display_name: str = None
    password: str = None


class UserListResponse(BaseModel):
    total: int
    items: list


class AdminSessionItemResponse(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    device_label: str = Field(max_length=128)
    user_agent: str = Field(max_length=160)
    client_ip: str = Field(max_length=64)
    created_at: str
    last_seen_at: str
    expires_at: str
    revoked_at: str | None = None
    revoked_reason: str | None = Field(default=None, max_length=64)


class AdminSessionListResponse(BaseModel):
    user_id: int
    items: list[AdminSessionItemResponse]


class AdminSessionRevokeResponse(BaseModel):
    message: str
    revoked: bool


class AdminSessionRevokeManyResponse(BaseModel):
    message: str
    revoked_count: int = Field(ge=0)


class SecurityPolicyResponse(BaseModel):
    account_failure_limit: int = Field(ge=3, le=20)
    account_lock_seconds: int = Field(ge=60, le=86400)
    ip_attempt_limit: int = Field(ge=3, le=100)
    ip_window_seconds: int = Field(ge=10, le=3600)
    session_lifetime_seconds: int = Field(ge=3600, le=604800)
    session_idle_seconds: int = Field(ge=300, le=86400)
    session_touch_seconds: int = Field(ge=10, le=3600)
    retention_seconds: int = Field(ge=3600, le=31536000)
    prune_batch_size: int = Field(ge=1, le=5000)

    @model_validator(mode="after")
    def validate_session_windows(self):
        if self.session_idle_seconds >= self.session_lifetime_seconds:
            raise ValueError("session_idle_seconds must be less than session_lifetime_seconds")
        if self.session_touch_seconds >= self.session_idle_seconds:
            raise ValueError("session_touch_seconds must be less than session_idle_seconds")
        return self


class SecurityPolicyUpdate(SecurityPolicyResponse):
    model_config = {"extra": "forbid"}


class LoginAccessUpdate(BaseModel):
    model_config = {"extra": "forbid", "strict": True}
    ip_blacklist: list[str] = Field(max_length=MAX_RULES_PER_LIST)
    ip_whitelist: list[str] = Field(max_length=MAX_RULES_PER_LIST)
    account_blacklist: list[str] = Field(max_length=MAX_RULES_PER_LIST)
    account_whitelist: list[str] = Field(max_length=MAX_RULES_PER_LIST)


def _session_utc_iso(value):
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=datetime.timezone.utc)
    return value.astimezone(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def _admin_session_response(session):
    return {
        "session_id": session.session_id,
        "device_label": (session.device_label or "")[:128],
        "user_agent": (session.user_agent or "")[:160],
        "client_ip": (session.client_ip or "")[:64],
        "created_at": _session_utc_iso(session.created_at),
        "last_seen_at": _session_utc_iso(session.last_seen_at),
        "expires_at": _session_utc_iso(session.expires_at),
        "revoked_at": _session_utc_iso(session.revoked_at),
        "revoked_reason": (session.revoked_reason or "")[:64] or None,
    }


def _admin_sid_fingerprint(session_id):
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:12]


PERMISSION_BATCH_LIMIT = 256
PERMISSION_BODY_LIMIT = 64 * 1024


class AppPermissionUpdate(BaseModel):
    model_config = {'extra': 'forbid'}
    app_id: str = Field(min_length=1, max_length=64, pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]*$')
    permission: Literal['none', 'access', 'manage']


class UserAppPermissionsUpdate(BaseModel):
    model_config = {'extra': 'forbid'}
    revision: str = Field(min_length=64, max_length=64, pattern=r'^[a-f0-9]{64}$')
    permissions: list[AppPermissionUpdate] = Field(max_length=PERMISSION_BATCH_LIMIT)


@router.get("/security-policy", response_model=SecurityPolicyResponse)
def get_security_policy(
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """Return only the bounded public login/session policy."""
    return security_policy_values(settings)


@router.put("/security-policy", response_model=SecurityPolicyResponse)
def update_security_policy(
    req: SecurityPolicyUpdate,
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    values = req.model_dump()
    try:
        result = persist_security_policy(values, settings)
    except Exception:
        audit_logger.warning(
            "actor=%s action=security_policy_update result=failure reason=persist_error",
            user.id,
        )
        raise HTTPException(status_code=500, detail="安全策略保存失败") from None
    audit_logger.info(
        "actor=%s action=security_policy_update result=success", user.id
    )
    return result


class RegistrationSetting(BaseModel):
    model_config = {"extra": "forbid", "strict": True}
    enabled: bool


@router.get("/registration", response_model=RegistrationSetting)
def get_registration_setting(
    _user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    return RegistrationSetting(enabled=settings.registration_enabled)


@router.put("/registration", response_model=RegistrationSetting)
def update_registration_setting(
    req: RegistrationSetting,
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    try:
        persist_registration_setting(req.enabled, settings)
    except (OSError, RuntimeError):
        audit_logger.warning("actor=%s action=registration_setting result=failure", user.id)
        raise HTTPException(500, "注册设置保存失败") from None
    audit_logger.info("actor=%s action=registration_setting enabled=%s result=success", user.id, req.enabled)
    return req


@router.get("/login-access")
def get_login_access(
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    return getattr(settings, "login_access_rules", EMPTY_LOGIN_ACCESS_RULES)


@router.put("/login-access")
def update_login_access(
    req: LoginAccessUpdate,
    request: Request,
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    try:
        rules = LoginAccessRules(**req.model_dump())
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    if not rules.allows(get_client_ip(request), user.username):
        raise HTTPException(400, "这组规则会阻止当前管理员重新登录，请检查当前账号和来源 IP")
    try:
        persist_login_access_rules(rules, settings)
    except (OSError, RuntimeError):
        audit_logger.warning("actor=%s action=login_access_update result=failure", user.id)
        raise HTTPException(500, "登录名单保存失败") from None
    audit_logger.info("actor=%s action=login_access_update result=success", user.id)
    return rules


async def _permission_batch(user_id: int, request: Request, user: User = Depends(require_password_changed)):
    if user.role != 'admin':
        audit_permission(user.id, user_id, '', 'none', 'denied')
        raise HTTPException(403, '只有平台管理员可以修改应用授权')
    # Read incrementally, including requests without Content-Length.
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > PERMISSION_BODY_LIMIT:
            audit_permission(user.id, user_id, '', 'none', 'failure')
            raise HTTPException(413, '授权请求过大')
        body.extend(chunk)
    try:
        return UserAppPermissionsUpdate.model_validate_json(body)
    except ValidationError:
        audit_permission(user.id, user_id, '', 'none', 'failure')
        raise HTTPException(422, '授权请求格式无效') from None


def _permission_lock(target, app):
    if target.role == 'admin':
        return 'admin'
    if target.role == 'developer' and target.id == app.owner_id:
        return 'owner'
    return None


def _user_app_permissions(db, target):
    rows = db.query(MicroApp.app_id, MicroApp.name, MicroApp.owner_id,
                    AppAccessGrant.can_manage).outerjoin(
        AppAccessGrant,
        (AppAccessGrant.app_id == MicroApp.app_id) & (AppAccessGrant.user_id == target.id),
    ).order_by(MicroApp.app_id).all()
    items = []
    for app in rows:
        permission = explicit_permission(app if app.can_manage is not None else None)
        locked_reason = _permission_lock(target, app)
        items.append({
            'app_id': app.app_id, 'name': app.name, 'owner_id': app.owner_id,
            'permission': permission,
            'effective_permission': 'manage' if locked_reason else permission,
            'locked_reason': locked_reason,
        })
    # Fixed-size token covers explicit and inherent permissions and catalog IDs.
    state = [(item['app_id'], item['permission'], item['locked_reason']) for item in items]
    revision = hashlib.sha256(json.dumps([target.id, target.role, state],
                                         separators=(',', ':')).encode()).hexdigest()
    return {'user': target.to_dict(), 'items': items, 'revision': revision}


# ---- 路由 ----

@router.get("/users", response_model=UserListResponse)
def list_users(
    page: int = 1,
    page_size: int = 20,
    keyword: str = "",
    role: str = "",
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """列出所有用户（仅管理员）"""
    page, page_size = clamp_page(page, page_size)
    query = db.query(User)
    if keyword:
        search = keyword.strip()[:64]
        query = query.filter(User.username.icontains(search, autoescape=True)
                             | User.display_name.icontains(search, autoescape=True))
    if role:
        query = query.filter(User.role == role)
    total = query.count()
    items = (
        query.order_by(User.created_at.desc(), User.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return {"total": total, "items": [{**u.to_dict(), "last_login_at": _session_utc_iso(u.last_login_at)} for u in items]}


@router.post("/users", status_code=201)
def create_user(
    req: CreateUserRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """管理员创建用户（可指定密码和角色）"""
    if req.role not in ("user", "developer", "admin"):
        raise HTTPException(status_code=400, detail="无效的角色，仅支持 user/developer/admin")

    username_err = validate_username(req.username)
    if username_err:
        raise HTTPException(status_code=400, detail=username_err)
    password_err = validate_password(req.password)
    if password_err:
        raise HTTPException(status_code=400, detail=password_err)

    existing = db.query(User).filter(User.username == req.username).first()
    if existing:
        raise HTTPException(status_code=400, detail="用户名已存在")

    display_name = (req.display_name or req.username)[:64]
    new_user = User(
        username=req.username,
        role=req.role,
        display_name=display_name,
    )
    new_user.set_password(req.password)
    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    return {"message": "用户创建成功", "user": new_user.to_dict()}


@router.get("/users/{user_id}/sessions", response_model=AdminSessionListResponse)
def list_user_sessions(
    user_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    rows = (
        db.query(AuthSession)
        .filter(AuthSession.user_id == user_id)
        .order_by(AuthSession.created_at.desc(), AuthSession.session_id.asc())
        .all()
    )
    return {"user_id": user_id, "items": [_admin_session_response(row) for row in rows]}


@router.delete(
    "/users/{user_id}/sessions/{session_id}",
    response_model=AdminSessionRevokeResponse,
)
def revoke_user_session(
    user_id: int,
    session_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    auth_session = db.get(AuthSession, session_id) if 1 <= len(session_id) <= 64 else None
    if auth_session is None or auth_session.user_id != user_id:
        raise HTTPException(status_code=404, detail="会话不存在")
    actor_id = user.id
    fingerprint = _admin_sid_fingerprint(auth_session.session_id)
    try:
        changed = revoke_session(
            db,
            auth_session,
            reason="admin_revoked",
            revoked_by_user_id=actor_id,
        )
        db.commit()
    except Exception:
        db.rollback()
        audit_logger.warning(
            "actor=%s target_user_id=%s action=admin_session_revoke "
            "result=failure reason=database_error target=%s",
            actor_id, user_id, fingerprint,
        )
        raise
    audit_logger.info(
        "actor=%s target_user_id=%s action=admin_session_revoke "
        "result=success changed=%s target=%s",
        actor_id, user_id, changed, fingerprint,
    )
    return {"message": "会话已撤销", "revoked": changed}


@router.post(
    "/users/{user_id}/sessions/revoke-all",
    response_model=AdminSessionRevokeManyResponse,
)
def revoke_all_user_sessions(
    user_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    actor_id = user.id
    try:
        count = revoke_user_sessions(
            db,
            user_id,
            reason="admin_revoke_all",
            revoked_by_user_id=actor_id,
        )
        db.commit()
    except Exception:
        db.rollback()
        audit_logger.warning(
            "actor=%s target_user_id=%s action=admin_sessions_revoke_all "
            "result=failure reason=database_error",
            actor_id, user_id,
        )
        raise
    audit_logger.info(
        "actor=%s target_user_id=%s action=admin_sessions_revoke_all result=success count=%s",
        actor_id, user_id, count,
    )
    return {"message": "用户会话已全部撤销", "revoked_count": count}


@router.get("/users/{user_id}")
def get_user_detail(
    user_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """查看用户详情"""
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="用户不存在")
    return {"user": target.to_dict()}


@router.get('/users/{user_id}/app-permissions')
def get_user_app_permissions(
    user_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission('system_admin')),
    _auth: User = Depends(require_password_changed),
):
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(404, '用户不存在')
    return _user_app_permissions(db, target)


@router.put('/users/{user_id}/app-permissions', openapi_extra={
    'requestBody': {'required': True, 'content': {'application/json': {'schema': {
        'type': 'object', 'additionalProperties': False, 'required': ['permissions', 'revision'],
        'properties': {
            'revision': UserAppPermissionsUpdate.model_json_schema()['properties']['revision'],
            'permissions': {'type': 'array', 'maxItems': PERMISSION_BATCH_LIMIT, 'items': AppPermissionUpdate.model_json_schema()},
        },
    }}}},
})
def update_user_app_permissions(
    user_id: int,
    req: UserAppPermissionsUpdate = Depends(_permission_batch),
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    # Keep primitives for audits even if rollback expires ORM objects.
    actor = user.id
    changes = [(item.app_id, item.permission) for item in req.permissions]
    try:
        app_ids = [app_id for app_id, _ in changes]
        if len(set(app_ids)) != len(app_ids):
            raise HTTPException(400, '应用 ID 不可重复')
        apps = {app.app_id: app for app in lock_permission_apps(db, app_ids)}
        target = db.query(User).filter_by(id=user_id).with_for_update().one_or_none()
        if target is None:
            raise HTTPException(404, '用户不存在')
        if user.role != 'admin':
            raise HTTPException(403, '只有平台管理员可以修改应用授权')
        if req.revision != _user_app_permissions(db, target)['revision']:
            raise HTTPException(409, '应用授权已变更，请重新加载后再保存')
        if set(app_ids) - apps.keys():
            raise HTTPException(400, '包含不存在的应用')
        if any(_permission_lock(target, app) for app in apps.values()):
            raise HTTPException(400, '管理员和应用所有者的固有权限不可修改')
        grants = {grant.app_id: grant for grant in db.query(AppAccessGrant).filter(
            AppAccessGrant.user_id == user_id, AppAccessGrant.app_id.in_(app_ids)).all()}
        for app_id, permission in changes:
            grant = grants.get(app_id)
            if permission == 'none':
                if grant is not None:
                    db.delete(grant)
            elif grant is None:
                db.add(AppAccessGrant(app_id=app_id, user_id=user_id, can_manage=permission == 'manage'))
            else:
                grant.can_manage = permission == 'manage'
        db.query(AppLaunchTicket).filter(
            AppLaunchTicket.user_id == user_id, AppLaunchTicket.app_id.in_(app_ids)).delete()
        db.flush()
        # Build the result in this transaction; no fallible reads after commit.
        result = _user_app_permissions(db, target)
        db.commit()
    except Exception as error:
        try:
            db.rollback()
        except Exception:
            pass
        outcome = 'denied' if isinstance(error, HTTPException) and error.status_code == 403 else 'failure'
        audit_permission(actor, user_id, '', 'none', outcome)
        if isinstance(error, HTTPException):
            raise
        raise HTTPException(500, 'app_permissions_update_failed') from None
    for app_id, permission in changes:
        audit_permission(actor, user_id, app_id, permission, 'success')
    return result


@router.put("/users/{user_id}")
def update_user(
    user_id: int,
    req: UserUpdateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """修改用户信息（角色、名称、密码）"""
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="用户不存在")

    if req.password is not None and user_id == user.id:
        raise HTTPException(
            status_code=400,
            detail="不能通过用户管理修改自己的密码，请使用修改密码功能",
        )

    try:
        if req.role is not None:
            if req.role not in ("user", "developer", "admin"):
                raise HTTPException(status_code=400, detail="无效的角色")
            target.role = req.role
        if req.display_name is not None:
            target.display_name = req.display_name[:64]
        if req.password is not None:
            password_err = validate_password(req.password)
            if password_err:
                raise HTTPException(status_code=400, detail=password_err)
            target.set_password(req.password)
            target.password_changed = False
            target.password_version = (target.password_version or 1) + 1
            revoke_user_sessions(
                db,
                target.id,
                reason="admin_password_changed",
                revoked_by_user_id=user.id,
            )

        result = {"message": "用户信息已更新", "user": target.to_dict()}
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


@router.delete("/users/{user_id}")
def delete_user(
    user_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """删除用户（仅管理员）"""
    if user_id == user.id:
        raise HTTPException(status_code=400, detail="不能删除自己")

    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="用户不存在")

    # 防止删除后应用/定时任务归属悬空
    from app.models.app import MicroApp
    from app.models.task import ScheduledTask
    owned_apps = db.query(MicroApp).filter(MicroApp.owner_id == user_id).count()
    owned_tasks = db.query(ScheduledTask).filter(ScheduledTask.owner_id == user_id).count()
    if owned_apps or owned_tasks:
        raise HTTPException(
            status_code=400,
            detail=(
                f"该用户仍拥有 {owned_apps} 个应用和 {owned_tasks} 个定时任务，"
                "请先删除或转移后再删除用户"
            ),
        )

    db.delete(target)
    db.commit()
    return {"message": "用户已删除"}




@router.get("/logs")
def get_platform_logs(
    lines: int = 200,
    include_history: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """获取平台运行日志（仅管理员）"""
    lines = max(1, min(lines, 5000))
    from app.log_utils import today_str, dated_log_summary
    platform_log_key = f"platform.{today_str()}.log"
    platform_summary = dated_log_summary(settings.logs_dir, 'platform', lines, include_history)
    platform_summary['content'] = public_log_text(platform_summary['content'])

    # Also include recent per-app log file entries
    import glob
    per_app_logs = []
    from app.log_utils import dated_log_files, tail_file_lines
    for basename, log_file in dated_log_files(settings.logs_dir, include_history=include_history):
        if basename.startswith("platform.") or basename.startswith("audit."):
            continue
        try:
            content = public_log_text("\n".join(tail_file_lines(log_file, lines)))
            per_app_logs.append({
                "file": basename,
                "size_kb": round(os.path.getsize(log_file) / 1024, 1),
                "content_tail": content[-2000:] if len(content) > 2000 else content,
            })
        except IOError:
            pass

    return {
        "date": today_str(),
        "platform_log_file": platform_log_key,
        "platform_log": platform_summary,
        "app_logs": per_app_logs,
    }


@router.post("/users/{user_id}/reset-password")
def reset_user_password(
    user_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """管理员重置用户密码 - 生成16位随机密码（大小写字母+数字），仅返回一次"""
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="用户不存在")

    if user_id == user.id:
        raise HTTPException(status_code=400, detail="不能重置自己的密码，请使用修改密码功能")

    # 生成 16 位随机密码
    import secrets
    import string
    alphabet = string.ascii_letters + string.digits
    new_password = ''.join(secrets.choice(alphabet) for _ in range(16))

    target_id = target.id
    target_username = target.username
    try:
        target.set_password(new_password)
        target.password_changed = False  # 强制下次登录修改密码
        target.password_version = (target.password_version or 1) + 1
        revoke_user_sessions(
            db,
            target.id,
            reason="admin_password_reset",
            revoked_by_user_id=user.id,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise

    # 注意：绝不将明文密码写入日志
    logger.info("密码重置成功: user=%s (user_id=%s)", target_username, target_id)

    return {
        "message": "密码已重置",
        "user_id": target_id,
        "username": target_username,
        "new_password": new_password,
        "warning": "此密码仅显示一次，请立即保存"
    }

@router.get("/stats")
def get_system_stats(
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """获取系统统计概览（含磁盘、运行时间）"""
    from app.models.app import MicroApp, AppLog

    total_users = db.query(User).count()
    total_apps = db.query(MicroApp).count()
    running_apps = db.query(MicroApp).filter(MicroApp.status == "running").count()
    total_logs = db.query(AppLog).count()

    # 磁盘使用率
    disk_usage = {}
    try:
        st = os.statvfs(settings.data_dir)
        total = st.f_frsize * st.f_blocks
        free = st.f_frsize * st.f_bfree
        used = total - free
        disk_usage = {
            "total_gb": round(total / (1024**3), 1),
            "used_gb": round(used / (1024**3), 1),
            "free_gb": round(free / (1024**3), 1),
            "usage_pct": round(used / total * 100, 1) if total else 0,
        }
    except Exception:
        disk_usage = {"error": "无法读取"}

    # 平台运行时间
    uptime_str = ""
    try:
        with open("/proc/uptime", "r") as f:
            uptime_sec = float(f.read().split()[0])
            days = int(uptime_sec // 86400)
            hours = int((uptime_sec % 86400) // 3600)
            mins = int((uptime_sec % 3600) // 60)
            uptime_str = f"{days}天 {hours}小时 {mins}分钟"
    except Exception:
        uptime_str = "N/A"

    from app.log_utils import tail_dated_logs
    recent_audit = [admin_audit_record(line) for line in reversed(tail_dated_logs(settings.logs_dir, "audit", 500))]
    # Repeated proxied asset requests are noise in the overview. Keep the latest
    # visit for each account and app; leave lifecycle and login events intact.
    seen_visits = set()
    compact_audit = []
    for row in recent_audit:
        if row['action'] == '访问应用':
            key = (row['account'], row['app_id'])
            if key in seen_visits:
                continue
            seen_visits.add(key)
        compact_audit.append(row)
        if len(compact_audit) == 12:
            break
    recent_audit = compact_audit
    actor_ids = {row['actor_id'] for row in recent_audit if row['actor_id']}
    if actor_ids:
        names = dict(db.query(User.id, User.username).filter(User.id.in_(actor_ids)).all())
        for row in recent_audit:
            if row['actor_id']:
                row['account'] = names.get(row['actor_id'], row['account'])
    app_ids = {row['app_id'] for row in recent_audit if row['app_id']}
    if app_ids:
        app_names = dict(db.query(MicroApp.app_id, MicroApp.name).filter(MicroApp.app_id.in_(app_ids)).all())
        for row in recent_audit:
            if row['app_id'] in app_names:
                row['app'] = app_names[row['app_id']]
    for row in recent_audit:
        row.pop('actor_id')
        row.pop('app_id')

    now = utcnow()
    online_sessions = db.query(AuthSession).join(User, User.id == AuthSession.user_id).filter(
        AuthSession.revoked_at.is_(None), AuthSession.expires_at > now,
        AuthSession.last_seen_at > now - datetime.timedelta(seconds=settings.session_idle_seconds),
        AuthSession.created_at > now - datetime.timedelta(seconds=settings.session_lifetime_seconds),
        AuthSession.password_version == User.password_version,
    ).count()

    health_events = db.query(AppLog).filter(
        AppLog.log_type == "system", AppLog.message.in_(tuple(HEALTH_EVENTS.values()))
    ).order_by(AppLog.id.desc()).limit(15).all()
    unhealthy_apps = []
    if not settings.docker_enabled:
        monitored = db.query(MicroApp).filter(
            MicroApp.status == "running", MicroApp.runtime_type == "python", MicroApp.health_path != "",
        ).all()
        for microapp in monitored:
            health = app_health_monitor.status(microapp)
            if health and health["state"] == "unhealthy":
                alert = db.query(AppLog).filter_by(
                    app_id=microapp.app_id, log_type="system", message=HEALTH_EVENTS["failed"],
                ).order_by(AppLog.id.desc()).first()
                acknowledgement = db.get(HealthAcknowledgement, alert.id) if alert else None
                unhealthy_apps.append({
                    "app_id": microapp.app_id, "name": microapp.name,
                    "checked_at": health.get("checked_at"),
                    "alert_id": alert.id if alert else None, "acknowledged": acknowledgement is not None,
                    "restart_count": microapp.restart_count, "restart_limit": microapp.restart_limit,
                })

    # 启动时间点
    started_at = ""
    try:
        with open("/proc/uptime", "r") as f:
            sec = float(f.read().split()[0])
            started_at_dt = datetime.datetime.now() - datetime.timedelta(seconds=sec)
            started_at = started_at_dt.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        pass

    return {
        "total_users": total_users,
        "total_apps": total_apps,
        "running_apps": running_apps,
        "total_logs": total_logs,
        "online_sessions": online_sessions,
        "backup_status": backup_status(),
        "system_memory": system_memory_stats(),
        "cpu_percent": system_cpu.sample(),
        "disk_usage": disk_usage,
        "uptime": uptime_str,
        "started_at": started_at,
        "recent_audit": recent_audit,
        "unhealthy_apps": unhealthy_apps,
        "health_events": [event.to_dict() for event in health_events],
    }


class ScheduledBackupSetting(BaseModel):
    model_config = {"strict": True, "extra": "forbid"}
    enabled: bool
    hour: int = Field(ge=0, le=23)
    retention_days: int = Field(ge=1, le=90)


@router.get("/scheduled-backup")
def get_scheduled_backup(
    _user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    return {"enabled": settings.scheduled_backup_enabled, "hour": settings.scheduled_backup_hour,
            "retention_days": settings.backup_retention_days, "status": backup_status()}


@router.put("/scheduled-backup")
def update_scheduled_backup(
    body: ScheduledBackupSetting,
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    try:
        persist_backup_settings(body.enabled, body.hour, body.retention_days, settings)
    except (OSError, RuntimeError):
        raise HTTPException(500, "备份计划保存失败") from None
    audit_logger.info("actor=%s action=scheduled_backup_setting result=success", user.id)
    return body


@router.get("/performance-history")
def get_performance_history(
    db: Session = Depends(get_db),
    _user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    return {"items": performance_history(db)}


@router.post("/health-alerts/{alert_id}/acknowledge")
def acknowledge_health_alert(
    alert_id: int, db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    from app.models.app import AppLog

    event = db.get(AppLog, alert_id)
    if event is None or event.log_type != "system" or event.message != HEALTH_EVENTS["failed"]:
        raise HTTPException(404, "健康告警不存在")
    if db.get(HealthAcknowledgement, alert_id) is None:
        db.add(HealthAcknowledgement(alert_id=alert_id, user_id=user.id, acknowledged_at=utcnow()))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            if db.get(HealthAcknowledgement, alert_id) is None:
                raise HTTPException(404, "健康告警不存在") from None
    return {"acknowledged": True}


@router.get("/system-performance")
@router.get("/memory-stats")
def get_memory_stats(
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """系统 CPU 和内存，以及平台和各微应用内存（仅管理员）。"""
    from app.models.app import MicroApp

    # 平台自身进程
    platform_rss_mb = _proc_rss_kb(os.getpid()) // 1024

    apps = []
    for app in db.query(MicroApp).order_by(MicroApp.created_at.desc()).all():
        rss_kb = _cgroup_memory_current_kb(app.app_id)
        if rss_kb <= 0:
            rss_kb = _proc_rss_kb(app.pid)
        rss_mb = rss_kb // 1024
        max_mb = app.max_memory_mb or 0
        apps.append({
            "app_id": app.app_id,
            "name": app.name,
            "status": app.status,
            "pid": app.pid,
            "port": app.port,
            "rss_mb": rss_mb,
            "max_memory_mb": max_mb,
            "usage_pct": round(rss_mb / max_mb * 100, 1) if max_mb > 0 and rss_mb > 0 else 0,
            "cpu_time_s": app.max_cpu_time_s or 0,
        })

    return {
        "system": {**system_memory_stats(), "cpu_percent": system_cpu.sample()},
        "platform": {"rss_mb": platform_rss_mb},
        "apps": apps,
    }


@router.get("/audit-logs")
def get_audit_logs(
    lines: int = 200,
    include_history: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """获取审计日志（仅管理员）"""
    lines = max(1, min(lines, 5000))
    from app.log_utils import today_str
    audit_key = f"audit.{today_str()}.log"
    from app.log_utils import dated_log_summary
    result = dated_log_summary(settings.logs_dir, 'audit', lines, include_history)
    result['content'] = admin_audit_text(result['content'])

    # 列出所有历史审计日志文件
    import glob
    history = []
    from app.log_utils import dated_log_files
    for basename, fp in reversed(dated_log_files(settings.logs_dir, "audit", include_history)):
        try:
            size_kb = round(os.path.getsize(fp) / 1024, 1)
        except OSError:
            size_kb = 0
        history.append({"file": basename, "size_kb": size_kb})
    result["history"] = history
    result["date"] = today_str()
    result["file"] = audit_key

    return result

# ---- 平台升级包管理 ----

UPGRADE_DIR = os.path.join(settings.data_dir, "upgrades")
# 项目根目录（用于自动解压覆盖）
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
# 升级包大小上限
MAX_UPGRADE_UPLOAD_SIZE = 200 * 1024 * 1024  # 200MB
from app.services.update_jobs import DEFAULT_JOB_ROOT
UPDATE_JOB_ROOT = DEFAULT_JOB_ROOT


def _upgrade_subdir(name: str) -> str:
    root = os.path.abspath(UPGRADE_DIR)
    os.makedirs(root, mode=0o700, exist_ok=True)
    if os.path.islink(root) or not os.path.isdir(root):
        raise RuntimeError("upgrade_storage_unsafe")
    target = os.path.join(root, name)
    os.makedirs(target, mode=0o700, exist_ok=True)
    if os.path.islink(target) or not os.path.isdir(target) or os.path.commonpath((root, os.path.abspath(target))) != root:
        raise RuntimeError("upgrade_storage_unsafe")
    return target


def _safe_mtime(path: str) -> float:
    """读取文件修改时间，文件被并发删除时回退 0（避免 500）"""
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0


def _proc_rss_kb(pid: int) -> int:
    """读取进程 RSS（KB）；进程不存在/无权限返回 0"""
    if pid <= 0:
        return 0
    try:
        with open(f"/proc/{pid}/statm", "r") as f:
            return _parse_proc_statm(f.read())
    except OSError:
        return 0


def _cgroup_memory_current_kb(app_id: str) -> int:
    """
    读取应用 cgroup v2 的 memory.current（KB），包含整棵子进程树内存；
    cgroup v1 / 未启用 Delegate 时返回 0（调用方回退到 /proc/<pid>/statm）。
    """
    try:
        with open("/proc/self/cgroup", "r") as f:
            rel = None
            for line in f:
                line = line.strip()
                if line.startswith("0::"):
                    rel = line[3:]
                    break
        if not rel:
            return 0
        path = f"/sys/fs/cgroup/{rel.lstrip('/')}/apps/{app_id}/memory.current"
        with open(path, "r") as f:
            return int(f.read().strip()) // 1024
    except (OSError, ValueError):
        return 0


def _create_project_snapshot(version: str) -> dict:
    """
    创建项目代码的 tar.gz 快照（仅平台代码，排除运行时数据与构建产物）。

    快照用于升级回滚，只应包含平台代码；apps/（微应用含 venv）、uploads/、
    logs/、data/ 等运行时数据若被打进快照，既拖慢升级速度，也可能被回滚覆盖。
    """
    import tarfile
    timestamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    filename = f"snapshot_{version}_{timestamp}.tar.gz"
    snapshot_dir = _upgrade_subdir("snapshots")
    filepath = os.path.join(snapshot_dir, filename)

    skip_names = {
        # 缓存/版本库/构建产物
        '__pycache__', 'venv', '.venv', '.git', '.agents', '.codex',
        'wheels', 'node_modules', 'centos-rpms', 'python-src',
        '.pytest_cache', '.idea', '.vscode', 'tests',
        # 运行时数据（不属于平台代码，快照/回滚均不应涉及）
        'data', 'apps', 'uploads', 'logs', 'runtime-debs', 'backups',
        # 机器本地/重型文件
        'config.ini', 'python310_prebuilt.tar.gz', 'platform_dist.tar.gz',
    }

    with tarfile.open(filepath, 'w:gz') as tar:
        for arc, path in walk_project_entries(PROJECT_ROOT, skip_names):
            if os.path.isdir(path):
                tar.add(path, arcname=arc, recursive=False)
            else:
                tar.add(path, arcname=arc)

    size_kb = round(os.path.getsize(filepath) / 1024, 1)
    logger.info(f"项目快照已创建: {filename} ({size_kb} KB)")
    return {"file": filename, "size_kb": size_kb}


@router.get("/upgrade/rollback/versions")
def list_rollback_versions(
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """列出所有可回滚的快照版本"""
    import glob
    snapshots = []
    # 按文件修改时间倒序（最新创建的排最前）
    snapshot_dir = _upgrade_subdir("snapshots")
    snapshot_files = glob.glob(os.path.join(snapshot_dir, "snapshot_*.tar.gz"))
    snapshot_files.sort(key=_safe_mtime, reverse=True)
    for fp in snapshot_files:
        basename = os.path.basename(fp)
        parts = basename.replace('.tar.gz', '').split('_')
        if len(parts) >= 4:
            # snapshot_{version}_{YYYYMMDD}_{HHMMSS}
            version = '_'.join(parts[1:-2])
            full_ts = parts[-2] + parts[-1]
        elif len(parts) >= 3:
            version = '_'.join(parts[1:-1])
            full_ts = parts[-1]
        else:
            version = "unknown"
            full_ts = ""
        try:
            sz = round(os.path.getsize(fp) / 1024, 1)
        except OSError:
            sz = 0
        snapshots.append({
            "file": basename,
            "version": version,
            "full_timestamp": full_ts,
            "size_kb": sz,
        })

    return {"snapshots": snapshots[:9]}


@router.post("/upgrade/rollback")
def execute_rollback(
    req: dict,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """Require the isolated updater for code rollback."""
    raise HTTPException(status_code=503, detail="代码回滚需要独立更新服务")


@router.post("/restart")
def restart_service(
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """Require the isolated updater for service control."""
    raise HTTPException(status_code=503, detail="服务重启需要独立更新服务")



def _cleanup_upgrade_packages(keep_count: int = 16):
    """清理升级包及自动备份；保留最近恢复点。"""
    from app.services.upgrades import prune_backups
    prune_backups(UPGRADE_DIR)
    prune_backups(_upgrade_subdir("snapshots"))
    import glob
    files = []
    for fp in glob.glob(os.path.join(_upgrade_subdir("packages"), "*")):
        basename = os.path.basename(fp)
        if not os.path.isfile(fp):
            continue
        files.append((os.path.getmtime(fp), fp))
    files.sort(key=lambda x: x[0], reverse=True)
    for _, fp in files[keep_count:]:
        try:
            os.remove(fp)
            logger.info(f"清理旧升级包: {os.path.basename(fp)}")
        except OSError:
            pass


def _remove_uploaded_package(path: str | None) -> None:
    """Best-effort removal of exactly one request-owned regular package."""
    if not path:
        return
    try:
        package_dir = os.path.abspath(_upgrade_subdir("packages"))
        candidate = os.path.abspath(path)
        if (os.path.dirname(candidate) != package_dir
                or not os.path.basename(candidate).startswith("package_")):
            raise OSError("unsafe cleanup target")
        info = os.lstat(candidate)
        if not stat.S_ISREG(info.st_mode):
            raise OSError("unsafe cleanup type")
        os.unlink(candidate)
    except FileNotFoundError:
        return
    except OSError:
        logger.warning("upgrade package cleanup failed code=upload_package_cleanup_failed")


def _queue_uploaded_upgrade(file_path, safe_name, file_size, version, description, db, user):
    """Verify an upload and durably hand it to the isolated root updater."""
    import tempfile
    from pathlib import Path
    from app.services.upgrades import stage_archive
    from app.services.release_trust import DEFAULT_TRUST_DIR, TrustStore
    from app.services.update_jobs import (
        ActiveUpdateJobError,
        JobStateError,
        abort_unready_job,
        prepare_update_job,
        publish_update_job,
    )

    prepared = None
    upgrade_id = None
    upgrade = PlatformUpgrade(
        version=version, file_name=safe_name, file_size=file_size,
        description=description, uploaded_by=user.id, status="preflighting",
        phase="preflight", safe_message="正在验证升级包",
    )
    try:
        db.add(upgrade)
        db.flush()
        upgrade_id = upgrade.id
        db.commit()
        with tempfile.TemporaryDirectory(prefix="upgrade-stage-", dir=_upgrade_subdir("staging")) as stage:
            verified = stage_archive(file_path, stage, TrustStore.load(DEFAULT_TRUST_DIR))
        if verified.version != version:
            raise ValueError("release version does not match request")
        prepared = prepare_update_job(
            Path(file_path), verified, upgrade_id=upgrade_id, version=version,
            description=description, uploaded_by=user.id, root=UPDATE_JOB_ROOT,
        )
        upgrade.file_name = "release.pkg"
        upgrade.status = "queued"
        upgrade.phase = "queued"
        upgrade.safe_message = "升级任务已排队"
        upgrade.task_id = prepared.task_id
        db.commit()
        response = {
            "message": "升级包已验证并排队，将由独立更新服务处理",
            "task_id": prepared.task_id,
            "upgrade": upgrade.to_dict(),
        }
        publish_update_job(prepared)
    except ActiveUpdateJobError:
        db.rollback()
        if prepared is not None:
            abort_unready_job(prepared)
        try:
            failed = db.get(PlatformUpgrade, upgrade_id)
            if failed is not None:
                failed.status = "failed"; failed.phase = "failed"
                failed.safe_message = "已有升级正在处理"
                failed.finished_at = datetime.datetime.now(datetime.timezone.utc)
                db.commit()
        except Exception:
            db.rollback()
        raise HTTPException(status_code=409, detail="已有升级正在处理") from None
    except Exception:
        db.rollback()
        if prepared is not None:
            try:
                abort_unready_job(prepared)
            except JobStateError:
                logger.error("update job cleanup failed code=job_cleanup_failed")
        if upgrade_id is not None:
            try:
                failed = db.get(PlatformUpgrade, upgrade_id)
                if failed is not None:
                    failed.status = "failed"
                    failed.phase = "failed"
                    failed.safe_message = "升级任务排队失败"
                    failed.finished_at = datetime.datetime.now(datetime.timezone.utc)
                    db.commit()
            except Exception:
                db.rollback()
                logger.error("update job database recovery failed code=job_db_recovery_failed")
        logger.warning("upgrade queue failed code=queue_failed")
        raise HTTPException(status_code=400, detail="升级包验证或排队失败") from None
    return response


@router.post("/upgrade/backup")
def create_manual_backup(
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """手动创建项目快照备份（一键备份）"""
    from app.services.upgrades import UPGRADE_LOCK
    if not UPGRADE_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail='已有升级或备份正在处理')
    version_label = "manual"
    try:
        result = _create_project_snapshot(version_label)
        # 清理旧的升级包和快照
        _cleanup_upgrade_packages(keep_count=16)
        return {"message": "备份成功", "snapshot": result}
    except Exception:
        logger.error("手动备份失败 code=backup_failed")
        raise HTTPException(status_code=500, detail="backup_failed") from None
    finally:
        UPGRADE_LOCK.release()


@router.post("/upgrade/upload", status_code=202)
async def upload_upgrade(
    file: UploadFile = File(...),
    version: str = Form(...),
    description: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """上传平台升级包（仅管理员）"""
    import re
    original_filename = os.path.basename((file.filename or "").replace("\\", "/"))
    if not original_filename.endswith((".tar.gz", ".zip", ".tgz", ".tar")):
        raise HTTPException(status_code=400, detail="仅支持 .tar.gz / .zip / .tgz / .tar 格式")
    if not re.match(r"^[A-Za-z0-9._-]{1,32}$", version or ""):
        raise HTTPException(status_code=400, detail="版本号不合法（仅支持字母/数字/./_/-，1-32 位）")
    if not isinstance(description, str) or len(description) > 256 or any(ord(char) < 32 for char in description):
        raise HTTPException(status_code=400, detail="升级说明不合法（最多 256 个可显示字符）")

    package_dir = _upgrade_subdir("packages")

    from app.services.operations import save_upload
    import uuid
    extension = ".tar.gz" if original_filename.endswith((".tar.gz", ".tgz")) else os.path.splitext(original_filename)[1]
    safe_name = f"package_{uuid.uuid4().hex}{extension}"
    file_path = os.path.join(package_dir, safe_name)
    try:
        try:
            file_size = await save_upload(file, file_path, MAX_UPGRADE_UPLOAD_SIZE)
        except ValueError as error:
            raise HTTPException(status_code=413, detail=str(error))
        except RuntimeError as error:
            raise HTTPException(status_code=507, detail=str(error))
        return _queue_uploaded_upgrade(file_path, safe_name, file_size, version, description, db, user)
    finally:
        _remove_uploaded_package(file_path)


@router.get("/upgrade/list")
def list_upgrades(
    page: int = 1,
    page_size: int = 10,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """列出所有平台升级包"""
    page, page_size = clamp_page(page, page_size)
    query = db.query(PlatformUpgrade)
    total = query.count()
    items = (
        query.order_by(PlatformUpgrade.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    from app.services.update_jobs import JobStateError, read_job_status

    result = []
    for upgrade in items:
        item = upgrade.to_dict()
        if upgrade.task_id:
            try:
                status = read_job_status(upgrade.task_id, root=UPDATE_JOB_ROOT)
            except JobStateError:
                item["phase"] = "status_unavailable"
            else:
                item["phase"] = status["phase"]
                item["safe_message"] = status["message"]
        result.append(item)
    return {"total": total, "items": result}


@router.get("/upgrade/jobs/{task_id}")
def get_upgrade_job_status(
    task_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """Read only the status bound to the requested durable task ID."""
    from app.services.update_jobs import JobStateError, read_job_status

    upgrade = db.query(PlatformUpgrade).filter(PlatformUpgrade.task_id == task_id).first()
    if upgrade is None:
        raise HTTPException(status_code=404, detail="升级任务不存在")
    try:
        status_value = read_job_status(task_id, root=UPDATE_JOB_ROOT)
    except JobStateError:
        raise HTTPException(status_code=409, detail="升级任务状态暂不可用") from None
    return {"task_id": task_id, "status": status_value, "upgrade": upgrade.to_dict()}
