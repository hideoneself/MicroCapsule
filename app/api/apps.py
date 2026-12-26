"""
微应用管理 API 路由

处理微应用的上传、部署、启停、更新、删除等全生命周期管理。
严格遵循 RBAC 权限矩阵与开发者属地校验。
"""
import json
import os
import re
from app.database import utcnow

from fastapi import Request, APIRouter, Depends, HTTPException, UploadFile, File, Form, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.config import settings
from app.models.user import User
from app.models.app import MicroApp, AppUploadRecord, AppAccessGrant
from app.models.nas import Nas
from app.services.app_access import (require_access, require_manage, can_manage, visible_apps,
                                     gateway_origin, issue_ticket, checked_user, lock_permission_apps)
from app.services.auth import get_current_user, check_permission, require_password_changed
from app.services.auth import APP_TOKEN_TYP
from jose import JWTError, jwt
from app.services.app_lifecycle import (
    get_app_runtime_logs,
    get_app_runtime_status,
    remove_app_runtime,
    restart_app_runtime,
    start_app_runtime,
    stop_app_runtime,
)
from app.services.scanner import scan_directory
from app.api.common import clamp_page
from app.services.app_audit import audit_actor
from app.services.app_resources import bounded_directory_mb, sample_visible_resources
from app.services.app_health_monitor import app_health_monitor, probe_health
from app.services.app_presentation import (
    audit_app, describe_app, runtime_view, public_runtime_error, runtime_error_status,
)

router = APIRouter(prefix="/api/apps", tags=["微应用管理"])

# ---- 请求/响应模型 ----

class AppInfoResponse(BaseModel):
    id: int
    app_id: str
    name: str
    version: str
    description: str
    owner_id: int
    status: str
    availability: str
    web_ui: bool = True
    report_enabled: bool = False
    max_memory_mb: int | None = None
    max_cpu_time_s: int | None = None
    execution_mode: str | None = None
    runtime_type: str | None = None
    runtime_backend: str | None = None
    runtime_id_summary: str | None = None
    container_health: str | None = None
    port: int | None = None
    max_cpu: float | None = None
    container_port: int | None = None
    network_mode: str | None = None
    health_path: str | None = None
    health_monitor: dict[str, str] | None = None
    previous_version: str | None = None
    restart_limit: int | None = None
    restart_count: int | None = None
    max_disk_mb: int | None = None
    last_error: str | None = None
    pid: int | None = None
    created_at: str | None = None
    updated_at: str | None = None
    can_manage: bool = False
    can_administer: bool = False


class AppListResponse(BaseModel):
    total: int
    items: list


class LogResponse(BaseModel):
    total: int
    items: list


class EnvUpdateRequest(BaseModel):
    """微应用运行时 .env 更新请求"""
    runtime_env: str = ""


class ConfigUpdateRequest(BaseModel):
    """微应用运行时配置更新请求"""
    runtime_config: dict = {}


# ---- 辅助函数 ----

def _get_app_or_404(db: Session, app_id: str) -> MicroApp:
    app = db.query(MicroApp).filter(MicroApp.app_id == app_id).first()
    if not app:
        raise HTTPException(status_code=404, detail="微应用不存在")
    return app


def _check_owner(user: User, app: MicroApp):
    if user.role == 'admin' or (user.role == 'developer' and app.owner_id == user.id):
        return
    raise HTTPException(status_code=403, detail='权限不足：只有管理员或应用所有者可以管理此应用')


def _rollback_safely(db):
    """Database cleanup must not suppress a bounded response or audit event."""
    try:
        db.rollback()
    except Exception:
        pass


def _describe_app(db: Session, user: User, app: MicroApp, manager_ids: set[str] | None = None, *, live=False) -> dict:
    # Capture primitives before runtime/persistence work can expire ORM rows.
    actor, audit_id = (user.id, app.app_id) if live else (None, None)
    outcome = 'failure'
    try:
        managed = (
            can_manage(db, user, app) if manager_ids is None else
            user.role == 'admin' or (user.role == 'developer' and app.owner_id == user.id) or app.app_id in manager_ids
        )
        administer = user.role == 'admin' or (user.role == 'developer' and app.owner_id == user.id)
        state, unavailable = None, False
        if live:
            try:
                state = get_app_runtime_status(app, db=db)
            except Exception:
                # The management page remains usable while the agent is unavailable.
                _rollback_safely(db)
                unavailable = True
        result = describe_app(app, managed, administer, state=state, unavailable=unavailable)
        if live and managed and not settings.docker_enabled:
            from app.services.app_rollback import previous_app_version
            result["health_monitor"] = app_health_monitor.status(app)
            try:
                result["previous_version"] = previous_app_version(app)
            except (HTTPException, OSError):
                pass
        outcome = 'failure' if unavailable else 'success'
        return result
    finally:
        if live:
            audit_app(actor, audit_id, 'runtime_status', outcome)


# ---- 路由 ----

@router.get("", response_model=AppListResponse)
def list_apps(
    keyword: str = "",
    status_filter: str = "",
    page: int = 1,
    page_size: int = 20,
    scope: str = "",
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """所有列表入口均按自有应用和显式授权过滤。"""
    page, page_size = clamp_page(page, page_size)
    query = visible_apps(db.query(MicroApp), user)

    if keyword:
        query = query.filter(
            MicroApp.name.ilike(f"%{keyword}%")
            | MicroApp.app_id.ilike(f"%{keyword}%")
            | MicroApp.description.ilike(f"%{keyword}%")
        )
    if status_filter:
        from sqlalchemy import case, exists, or_
        if user.role == 'admin':
            public_status = MicroApp.status
        else:
            managed = exists().where(
                (AppAccessGrant.app_id == MicroApp.app_id)
                & (AppAccessGrant.user_id == user.id) & AppAccessGrant.can_manage.is_(True))
            if user.role == 'developer':
                managed = or_(managed, MicroApp.owner_id == user.id)
            public_status = case((managed, MicroApp.status),
                                 (MicroApp.status == 'running', 'running'), else_='stopped')
        query = query.filter(public_status == status_filter)

    total = query.count()
    items = (
        query.order_by(MicroApp.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    manager_ids = set()
    if user.role != 'admin' and items:
        manager_ids = {row[0] for row in db.query(AppAccessGrant.app_id).filter(
            AppAccessGrant.user_id == user.id,
            AppAccessGrant.can_manage.is_(True),
            AppAccessGrant.app_id.in_([app.app_id for app in items]),
        ).all()}
    return {"total": total, "items": [
        AppInfoResponse(**_describe_app(db, user, app, manager_ids)).model_dump(exclude_none=True) for app in items
    ]}



@router.get("/upload/history")
def list_upload_history(
    app_id: str = "",
    page: int = 1,
    page_size: int = 10,
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """查看上传记录"""
    page, page_size = clamp_page(page, page_size)
    # 权限：admin 可见全部，developer 仅见自己的
    query = db.query(AppUploadRecord)
    if app_id:
        query = query.filter(AppUploadRecord.app_id == app_id)
    if user.role != "admin":
        query = query.filter(AppUploadRecord.uploaded_by == user.id)

    total = query.count()
    items = (
        query.order_by(AppUploadRecord.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return {"total": total, "items": [r.to_dict() for r in items]}


@router.get("/resources")
def get_app_resources(
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """Resource metrics contain only the current user's visible DB apps."""
    apps = visible_apps(db.query(MicroApp), user).all()
    return {"items": sample_visible_resources(apps, db, user.id)}


@router.get('/{app_id}/resource-summary')
def get_app_resource_summary(
    app_id: str, db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """Current process metrics and bounded application-directory usage for managers."""
    app = _get_app_or_404(db, app_id)
    require_manage(db, user, app)
    usage = sample_visible_resources([app], db, user.id).get(app_id, {})
    disk_mb = None
    if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', app_id):
        disk_mb = bounded_directory_mb(os.path.join(settings.apps_dir, app_id))
    return {'usage': usage, 'disk_mb': disk_mb, 'disk_limit_mb': app.max_disk_mb,
            'health_monitor': app_health_monitor.status(app)}


@router.get("/{app_id}/detail", response_model=AppInfoResponse, response_model_exclude_none=True)
@router.get("/{app_id}", response_model=AppInfoResponse, response_model_exclude_none=True)
def get_app_detail(
    app_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """查看微应用详情 - 管理员可见全部，开发者仅见自有应用"""
    app = _get_app_or_404(db, app_id)

    require_manage(db, user, app)

    return _describe_app(db, user, app, live=True)


@router.get('/{app_id}/preflight')
def get_app_preflight(
    app_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    app = _get_app_or_404(db, app_id)
    require_manage(db, user, app)
    from app.services.app_preflight import check_app_start
    return check_app_start(app, db)


@router.post("/upload/preflight")
async def preflight_app(
    file: UploadFile = File(...), runtime_type: str = Form('python'),
    db: Session = Depends(get_db), user: User = Depends(require_password_changed),
):
    from app.services.app_upload import preflight_upload
    return await preflight_upload(file, runtime_type, db, user)


@router.post("/{app_id}/rollback")
def rollback_app(app_id: str, db: Session = Depends(get_db), user: User = Depends(require_password_changed)):
    from app.services.app_rollback import restore_previous_app
    app = _get_app_or_404(db, app_id)
    _check_owner(user, app)
    version = restore_previous_app(app, db)
    audit_app(user.id, app_id, "upload_rollback", "success")
    return {"version": version}


@router.post("/upload")
async def upload_app(
    file: UploadFile = File(...),
    runtime_type: str = Form('python'),
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """Install a validated Python ZIP or OCI offline bundle; never browser paths."""
    from app.services.app_upload import install_upload
    return await install_upload(file, runtime_type, db, user)


def _lifecycle_action(app_id, db, user, action):
    actor = user.id
    with audit_actor(actor):
        try:
            app = _get_app_or_404(db, app_id)
            if action == 'delete':
                _check_owner(user, app)
            else:
                require_manage(db, user, app)
            if action == 'start':
                if app.status == 'running':
                    raise HTTPException(400, '应用已在运行中')
                app.restart_count = 0
                db.commit()
                start_app_runtime(app, db)
            elif action == 'stop':
                stop_app_runtime(app, db)
            elif action == 'restart':
                restart_app_runtime(app, db)
            else:
                if db.query(Nas.key).filter_by(app_id=app_id).first():
                    raise HTTPException(409, '请先在存储管理中卸载并删除 NAS 配置')
                remove_app_runtime(app, db)
                db.delete(app)
                db.commit()
        except HTTPException as error:
            audit_app(actor, app_id, action, 'denied' if error.status_code == 403 else 'failure')
            raise
        except Exception as error:
            _rollback_safely(db)
            audit_app(actor, app_id, action, 'failure')
            raise HTTPException(runtime_error_status(error), public_runtime_error(error)) from None
    audit_app(actor, app_id, action, 'success')
    messages = {'start': '应用已启动', 'stop': '应用已停止', 'restart': '应用已重启', 'delete': '应用已删除'}
    response = {'message': messages[action], 'app_id': app_id}
    if action != 'delete':
        response.update(runtime_view(app, True), pid=app.pid, port=app.port)
    return response


@router.post("/{app_id}/start")
def start_app(app_id: str, db: Session = Depends(get_db), user: User = Depends(require_password_changed)):
    return _lifecycle_action(app_id, db, user, 'start')


@router.post("/{app_id}/stop")
def stop_app(app_id: str, db: Session = Depends(get_db), user: User = Depends(require_password_changed)):
    return _lifecycle_action(app_id, db, user, 'stop')


@router.post("/{app_id}/restart")
def restart_app(app_id: str, db: Session = Depends(get_db), user: User = Depends(require_password_changed)):
    return _lifecycle_action(app_id, db, user, 'restart')


@router.delete("/{app_id}")
def delete_app(app_id: str, db: Session = Depends(get_db), user: User = Depends(require_password_changed)):
    return _lifecycle_action(app_id, db, user, 'delete')


@router.get("/{app_id}/logs", response_model=LogResponse)
def get_app_logs(
    app_id: str,
    limit: int = 1000,
    offset: int = 0,
    include_history: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """查看微应用运行日志（优先从日期日志文件读取，回退到数据库）"""
    app = _get_app_or_404(db, app_id)
    limit = max(1, min(limit, 5000))
    offset = max(0, offset)

    require_manage(db, user, app)

    items = get_app_runtime_logs(app, limit, db=db, offset=offset, include_history=include_history)

    return {"total": len(items), "items": items}


@router.get("/{app_id}/status")
def get_app_status(
    app_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """获取微应用运行状态"""
    actor = user.id
    try:
        app = _get_app_or_404(db, app_id)
        require_access(db, user, app)
    except HTTPException as error:
        _rollback_safely(db)
        audit_app(actor, app_id, 'runtime_status', 'denied' if error.status_code == 403 else 'failure')
        raise
    except Exception as error:
        _rollback_safely(db)
        audit_app(actor, app_id, 'runtime_status', 'failure')
        raise HTTPException(runtime_error_status(error), public_runtime_error(error)) from None
    try:
        # Live description audits its result independently of database cleanup.
        result = _describe_app(db, user, app, live=True)
    except Exception as error:
        _rollback_safely(db)
        raise HTTPException(runtime_error_status(error), public_runtime_error(error)) from None
    fields = {'app_id', 'status', 'availability', 'runtime_backend', 'runtime_id_summary', 'container_health'}
    return {key: value for key, value in result.items() if key in fields}


@router.get("/{app_id}/env")
def get_app_env(
    app_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """获取微应用的运行时 .env 环境变量"""
    app = _get_app_or_404(db, app_id)
    require_manage(db, user, app)
    return {"app_id": app_id, "runtime_env": app.runtime_env or ""}


@router.put("/{app_id}/env")
def update_app_env(
    app_id: str,
    req: EnvUpdateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """更新微应用的运行时 .env 环境变量"""
    app = _get_app_or_404(db, app_id)
    require_manage(db, user, app)
    app.runtime_env = req.runtime_env
    app.updated_at = utcnow()
    db.commit()
    return {"message": "环境变量已更新", "app_id": app_id}


@router.get("/{app_id}/config")
def get_app_config(
    app_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """获取微应用的运行时配置（API Key、数据库连接等）"""
    app = _get_app_or_404(db, app_id)
    require_manage(db, user, app)
    from app.services.runtime_config_file import read_runtime_config
    try:
        config = read_runtime_config(app.storage_path)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="当前微应用中未找到 runtime_config.json；保存配置并启动应用后生成")
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    except OSError:
        raise HTTPException(status_code=400, detail="无法读取 runtime_config.json；请检查权限，且应用目录和配置文件不能是符号链接")
    return {"app_id": app_id, "runtime_config": config, "source": "runtime_config.json"}


@router.put("/{app_id}/config")
def update_app_config(
    app_id: str,
    req: ConfigUpdateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """更新微应用的运行时配置"""
    app = _get_app_or_404(db, app_id)
    require_manage(db, user, app)
    app.runtime_config = json.dumps(req.runtime_config, ensure_ascii=False)
    app.updated_at = utcnow()
    db.commit()
    return {"message": "配置已更新", "app_id": app_id}

@router.post("/{app_id}/scan")
def scan_app_code(
    app_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """对已部署的微应用执行静态代码扫描"""
    app = _get_app_or_404(db, app_id)
    require_manage(db, user, app)

    if app.runtime_type != "python":
        raise HTTPException(
            status_code=400,
            detail="OCI 应用不支持 Python AST 静态代码扫描",
        )

    app_dir = os.path.join(settings.apps_dir, app_id)
    if not os.path.exists(app_dir):
        raise HTTPException(status_code=404, detail="应用目录不存在")

    findings = scan_directory(app_dir)

    return {
        "message": f"扫描完成，共发现 {len(findings)} 项",
        "total_findings": len(findings),
        "findings": findings[:50],
    }


@router.put('/{app_id}/policy')
def update_app_policy(
    app_id: str, req: dict, db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """Persist Python app policy; process limits apply on its next start."""
    app = _get_app_or_404(db, app_id)
    require_manage(db, user, app)
    from app.services.operations import serialized_app, validate_app_options

    @serialized_app
    def update(row, session):
        if row.runtime_type != 'python':
            raise HTTPException(status_code=409, detail='仅 Python 应用支持调整运行策略')
        if row.status == 'stopping':
            raise HTTPException(status_code=409, detail='应用正在停止，请稍后重试')
        keys = {'execution_mode', 'health_path', 'network_mode', 'restart_limit',
                'max_disk_mb', 'max_memory_mb', 'max_cpu_time_s'}
        if set(req) - keys:
            raise HTTPException(status_code=400, detail='包含不支持的策略字段')
        values = {key: getattr(row, key) for key in keys}
        values.update(req)
        try:
            validate_app_options(values)
        except (ValueError, TypeError) as error:
            raise HTTPException(status_code=400, detail=str(error))
        for key, value in values.items():
            setattr(row, key, value)
        if row.status != 'running':
            row.restart_count = 0
        row.updated_at = utcnow()
        session.commit()
        return {'message': '运行策略已更新，应用数据保持不变', 'app': _describe_app(session, user, row)}

    return update(app, db)


@router.post('/{app_id}/health-check')
def check_app_health(app_id: str, db: Session = Depends(get_db), user: User = Depends(require_password_changed)):
    """Run one configured local probe without changing monitor state or restart counters."""
    app = _get_app_or_404(db, app_id)
    require_manage(db, user, app)
    from app.services.operations import serialized_app

    @serialized_app
    def check(row, session):
        if settings.docker_enabled or row.runtime_type != 'python' or row.execution_mode != 'service':
            raise HTTPException(409, '仅本机 Python 常驻服务支持立即检查')
        if row.status != 'running' or not row.port or not row.health_path:
            raise HTTPException(409, '请先配置健康检查路径并启动应用')
        port, path = row.port, row.health_path
        session.rollback()
        return {'healthy': probe_health(port, path), 'checked_at': utcnow().isoformat()}

    return check(app, db)


class AccessUpdateRequest(BaseModel):
    usernames: list[str]
    manager_usernames: list[str] = []


@router.get('/{app_id}/session-identity')
def microapp_session_identity(app_id: str, request: Request, db: Session = Depends(get_db)):
    """Validate a gateway-issued app token without exposing the platform signing key."""
    raw = request.headers.get('authorization', '')
    if not raw.startswith('Bearer '):
        raise HTTPException(401, '微应用身份凭据无效')
    try:
        payload = jwt.decode(raw[7:], settings.secret_key, algorithms=['HS256'], options={'require_exp': True})
        if payload.get('typ') != APP_TOKEN_TYP or payload.get('app_id') != app_id:
            raise ValueError('wrong token scope')
        user_id = int(payload['sub'])
    except (JWTError, ValueError, KeyError, TypeError):
        raise HTTPException(401, '微应用身份凭据无效')
    user = checked_user(db, user_id, payload.get('pwdv'), app_id)
    app = db.query(MicroApp).filter_by(app_id=app_id).first()
    return {'user_id': user.id, 'username': user.username,
            'privileged': user.role == 'admin' or (user.role == 'developer' and app.owner_id == user.id)}


@router.get('/{app_id}/access')
def get_access(app_id: str, db: Session = Depends(get_db), user: User = Depends(require_password_changed)):
    app = _get_app_or_404(db, app_id)
    _check_owner(user, app)
    rows = db.query(User, AppAccessGrant).join(
        AppAccessGrant, AppAccessGrant.user_id == User.id
    ).filter(AppAccessGrant.app_id == app_id).all()
    return {
        'usernames': sorted(u.username for u, grant in rows if not grant.can_manage),
        'manager_usernames': sorted(u.username for u, grant in rows if grant.can_manage),
    }


@router.put('/{app_id}/access')
def set_access(app_id: str, req: AccessUpdateRequest, db: Session = Depends(get_db), user: User = Depends(require_password_changed)):
    actor = user.id
    try:
        if user.role != 'admin':
            raise HTTPException(403, '只有平台管理员可以修改应用授权')
        if not lock_permission_apps(db, [app_id]):
            raise HTTPException(404, '应用不存在')
        if user.role != 'admin':
            raise HTTPException(403, '只有平台管理员可以修改应用授权')
        manager_names = {name.strip() for name in req.manager_usernames if name.strip()}
        access_names = {name.strip() for name in req.usernames if name.strip()} - manager_names
        names = sorted(access_names | manager_names)
        if len(names) > 1000:
            raise HTTPException(400, '一次最多授权 1000 个账号')
        users = db.query(User).filter(User.username.in_(names)).all()
        missing = set(names) - {u.username for u in users}
        if missing:
            raise HTTPException(400, '以下账号不存在：' + '、'.join(sorted(missing)))
        existing = {g.user_id: g for g in db.query(AppAccessGrant).filter_by(app_id=app_id)}
        desired = {u.id: u.username in manager_names for u in users}
        affected = sorted(uid for uid in existing.keys() | desired.keys()
                          if uid not in desired or uid not in existing or desired[uid] != existing[uid].can_manage)
        # Coordinate disjoint app changes for the same target with the user editor.
        db.query(User.id).filter(User.id.in_(affected)).order_by(User.id).with_for_update().all()
        for uid in affected:
            if uid not in desired:
                db.delete(existing[uid])
            elif uid in existing:
                existing[uid].can_manage = desired[uid]
            else:
                db.add(AppAccessGrant(app_id=app_id, user_id=uid, can_manage=desired[uid]))
        from app.models.app import AppLaunchTicket
        db.query(AppLaunchTicket).filter(AppLaunchTicket.app_id == app_id,
                                         AppLaunchTicket.user_id.in_(affected)).delete()
        db.commit()
    except HTTPException as error:
        _rollback_safely(db)
        audit_app(actor, app_id, 'app_access_update', 'denied' if error.status_code == 403 else 'failure')
        raise
    except Exception:
        _rollback_safely(db)
        audit_app(actor, app_id, 'app_access_update', 'failure')
        raise HTTPException(500, 'access_update_failed') from None
    audit_app(actor, app_id, 'app_access_update', 'success')
    return {'message': '应用授权已更新', 'usernames': sorted(access_names),
            'manager_usernames': sorted(manager_names)}


@router.post('/{app_id}/launch')
def launch_app(app_id: str, request: Request, db: Session = Depends(get_db), user: User = Depends(require_password_changed)):
    app = _get_app_or_404(db, app_id)
    require_access(db, user, app)
    if not app.web_ui or app.execution_mode == 'task':
        raise HTTPException(409, '此微应用没有网页界面')
    if app.status != 'running' or app.port <= 0:
        raise HTTPException(503, '微应用未运行')
    origin = gateway_origin(request)
    ticket = issue_ticket(db, user, app)
    from fastapi.responses import JSONResponse
    return JSONResponse({'url': f'{origin}/app/{app_id}/_launch?ticket={ticket}'}, headers={'Cache-Control': 'no-store'})
