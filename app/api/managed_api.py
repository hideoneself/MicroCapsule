"""Administrator catalog and strictly scoped, authenticated data calls."""

import datetime
import json
from threading import BoundedSemaphore
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request as UpstreamRequest

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db, utcnow
from app.models.app import MicroApp
from app.models.managed_api import ManagedApiAudit, ManagedApiGrant
from app.models.user import User
from app.services.auth import require_password_changed, require_permission
from app.services.managed_api import (
    MYSQL_APP, MYSQL_ROWS, QueryLease, leases, registered_operations, validate_scope,
)

router = APIRouter(prefix="/api", tags=["接口管理"])
admin_required = require_permission("system_admin")
MAX_RESPONSE_BYTES = 512 * 1024
_call_slots = BoundedSemaphore(4)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GrantUpdate(BaseModel):
    model_config = {"extra": "forbid"}
    scope: dict
    valid_days: int | None = Field(default=None, strict=True, ge=1, le=365)


def _current_time():
    return utcnow().replace(tzinfo=None)


def _get_operation(db, app_id, operation):
    app = db.query(MicroApp).filter_by(app_id=app_id).first()
    if app and not settings.docker_enabled:
        for item in registered_operations(app, settings.apps_dir):
            if item.operation == operation:
                return app, item
    raise HTTPException(404, "该微应用未登记此接口")


def _audit(db, user_id, endpoint, action, result, target_user_id=None):
    db.add(ManagedApiAudit(
        user_id=user_id, target_user_id=target_user_id, app_id=endpoint.app_id,
        operation=endpoint.operation, action=action, result=result, created_at=_current_time(),
    ))


@router.get("/managed/access")
def my_access(db: Session = Depends(get_db), user: User = Depends(require_password_changed)):
    """Only expose the caller's registered or explicitly granted interfaces."""
    now = _current_time()
    grants = db.query(ManagedApiGrant).filter_by(user_id=user.id).all()
    by_app = {}
    for grant in grants:
        if grant.expires_at is None or grant.expires_at > now:
            by_app.setdefault(grant.micro_app_id, {})[grant.operation] = grant
    apps = db.query(MicroApp).order_by(MicroApp.name, MicroApp.id).all()
    items = []
    for app in apps:
        owned = user.role == 'developer' and app.owner_id == user.id
        app_grants = by_app.get(app.id, {})
        if not owned and not app_grants:
            continue
        operations = registered_operations(app, settings.apps_dir) if not settings.docker_enabled else []
        for operation in operations:
            grant = app_grants.get(operation.grant_key)
            if not owned and not grant:
                continue
            items.append({
                'app_id': app.app_id, 'app_name': app.name,
                'operation': operation.operation, 'label': operation.label,
                'path': f'/api/managed/{app.app_id}/{operation.operation}',
                'permission': 'granted' if grant else 'owner',
                'expires_at': grant.expires_at.isoformat() + 'Z' if grant and grant.expires_at else None,
            })
    return {'allowed': user.role in ('admin', 'developer') or bool(items), 'items': items}


@router.get("/admin/managed-apis")
def catalog(db: Session = Depends(get_db), _admin: User = Depends(admin_required),
            _changed: User = Depends(require_password_changed)):
    apps = db.query(MicroApp).order_by(MicroApp.name, MicroApp.id).all()
    selectable, keys = [], {}
    for app in apps:
        ops = registered_operations(app, settings.apps_dir) if not settings.docker_enabled else []
        selectable.append({"app_id": app.app_id, "name": app.name, "operations": [
            {"operation": op.operation, "label": op.label, "scope_mode": op.scope_mode,
             "path": f"/api/managed/{app.app_id}/{op.operation}"} for op in ops
        ]})
        keys.update({(app.id, op.grant_key): op for op in ops})
    rows = db.query(ManagedApiGrant, User.username).join(
        User, User.id == ManagedApiGrant.user_id
    ).order_by(ManagedApiGrant.user_id).all()
    grants = []
    for grant, username in rows:
        op = keys.get((grant.micro_app_id, grant.operation))
        if op is not None:
            grants.append({
                "app_id": op.app_id, "operation": op.operation, "user_id": grant.user_id,
                "username": username, "scope": json.loads(grant.scope_json),
                "expires_at": grant.expires_at.isoformat() + "Z" if grant.expires_at else None,
            })
    audit = db.query(ManagedApiAudit).order_by(ManagedApiAudit.id.desc()).limit(50).all()
    return {
        "apps": selectable, "grants": grants,
        "audit": [{"user_id": item.user_id, "app_id": item.app_id, "operation": item.operation,
                   "action": item.action, "result": item.result, "target_user_id": item.target_user_id,
                   "created_at": item.created_at.isoformat() + "Z"} for item in audit],
    }


def _validate_scope(endpoint, scope):
    if endpoint.scope_mode == "rows":
        return validate_scope(scope)
    if scope != {}:
        raise ValueError("此接口的数据范围由微应用预先定义")
    return scope


def _grant_draft(db, app_id, operation, user_id, body):
    microapp, endpoint = _get_operation(db, app_id, operation)
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(404, "用户不存在")
    try:
        scope = _validate_scope(endpoint, body.scope)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    return microapp, endpoint, target, scope


@router.post("/admin/managed-apis/{app_id}/{operation}/grants/{user_id}/preview")
def preview_grant(app_id: str, operation: str, user_id: int, body: GrantUpdate, db: Session = Depends(get_db),
                  _admin: User = Depends(admin_required), _changed: User = Depends(require_password_changed)):
    microapp, endpoint, target, scope = _grant_draft(db, app_id, operation, user_id, body)
    return {"app_name": microapp.name, "operation_label": endpoint.label, "username": target.username,
            "scope": scope, "valid_days": body.valid_days}


@router.put("/admin/managed-apis/{app_id}/{operation}/grants/{user_id}")
def save_grant(app_id: str, operation: str, user_id: int, body: GrantUpdate, db: Session = Depends(get_db),
               admin: User = Depends(admin_required), _changed: User = Depends(require_password_changed)):
    reader, endpoint, _target, scope = _grant_draft(db, app_id, operation, user_id, body)
    key = (reader.id, user_id, endpoint.grant_key)
    grant = db.get(ManagedApiGrant, key)
    if not grant:
        grant = ManagedApiGrant(micro_app_id=reader.id, user_id=user_id, operation=endpoint.grant_key)
        db.add(grant)
    grant.scope_json = json.dumps(scope, ensure_ascii=False, separators=(",", ":"))
    grant.expires_at = _current_time() + datetime.timedelta(days=body.valid_days) if body.valid_days else None
    _audit(db, admin.id, endpoint, "grant", "success", user_id)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "授权发生变化，请刷新后重试") from None
    return {"saved": True}


@router.delete("/admin/managed-apis/{app_id}/{operation}/grants/{user_id}")
def revoke_grant(app_id: str, operation: str, user_id: int, db: Session = Depends(get_db), admin: User = Depends(admin_required),
                 _changed: User = Depends(require_password_changed)):
    reader, endpoint = _get_operation(db, app_id, operation)
    grant = db.get(ManagedApiGrant, (reader.id, user_id, endpoint.grant_key))
    if grant is not None:
        db.delete(grant)
        _audit(db, admin.id, endpoint, "revoke", "success", user_id)
        db.commit()
    return {"revoked": grant is not None}


@router.post("/internal/managed-api/mysql-rows-v1/redeem", include_in_schema=False)
def redeem_legacy(request: Request):
    return redeem(MYSQL_APP, MYSQL_ROWS, request)


@router.post("/internal/managed-api/{app_id}/{operation}/redeem", include_in_schema=False)
def redeem(app_id: str, operation: str, request: Request):
    header = request.headers.get("authorization", "")
    token = header.removeprefix("Bearer ")
    if request.client is None or request.client.host != "127.0.0.1" or token == header or len(token) != 43:
        raise HTTPException(401, "接口调用凭据无效")
    lease = leases.redeem(token, app_id, operation)
    if lease is None:
        raise HTTPException(401, "接口调用凭据无效")
    return {"scope": lease.scope, "page": lease.page, "size": lease.size}


def _read_rows(port, token, adapter_path):
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    with opener.open(UpstreamRequest(
        f"http://127.0.0.1:{port}{adapter_path}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    ), timeout=8) as response:
        if response.status != 200 or response.headers.get_content_type() != "application/json":
            raise ValueError("invalid adapter response")
        raw = response.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("adapter response too large")
    return json.loads(raw)


@router.get("/managed/{app_id}/{operation}")
def read_rows(app_id: str, operation: str, request: Request, page: int = Query(1, ge=1, le=10000), size: int = Query(25, ge=1, le=100),
              db: Session = Depends(get_db), user: User = Depends(require_password_changed)):
    user_id = user.id
    app, endpoint = _get_operation(db, app_id, operation)
    grant = db.get(ManagedApiGrant, (app.id, user_id, endpoint.grant_key))
    if not grant or (grant.expires_at and grant.expires_at <= _current_time()):
        _audit(db, user_id, endpoint, "invoke", "denied")
        db.commit()
        raise HTTPException(403, "未获得此接口授权或授权已过期")
    if app.status != "running" or not 0 < app.port <= 65535:
        raise HTTPException(503, "接口应用暂不可用")
    allowed = {"page", "size"} if endpoint.scope_mode == "rows" else set()
    if set(request.query_params) - allowed or len(request.query_params.multi_items()) != len(request.query_params):
        raise HTTPException(422, "接口不支持所提供的查询参数")
    try:
        scope = _validate_scope(endpoint, json.loads(grant.scope_json))
    except ValueError:
        raise HTTPException(403, "接口数据范围无效") from None
    port = app.port
    db.rollback()
    if not _call_slots.acquire(blocking=False):
        raise HTTPException(429, "接口调用繁忙，请稍后再试")

    result = "failure"
    try:
        token = leases.issue(QueryLease(scope=scope, page=page, size=size, app_id=app_id, operation=operation))
        try:
            output = _read_rows(port, token, endpoint.adapter_path)
        finally:
            leases.discard(token)
        if endpoint.scope_mode == "fixed":
            if not isinstance(output, (dict, list)):
                raise ValueError("invalid adapter response")
            response = JSONResponse(output, headers={"Cache-Control": "no-store"})
            result = "success"
            return response
        columns = output.get("columns") if isinstance(output, dict) else None
        rows = output.get("rows") if isinstance(output, dict) else None
        if (not isinstance(columns, list) or not isinstance(rows, list) or len(rows) > size
                or any(not isinstance(col, dict) or not isinstance(col.get("name"), str) for col in columns)
                or len(columns) != len(scope["columns"])
                or {col["name"] for col in columns} != set(scope["columns"])
                or any(not isinstance(row, list) or len(row) != len(columns) for row in rows)):
            raise ValueError("invalid adapter response")
        result = "success"
        return JSONResponse(
            {"columns": [col["name"] for col in columns], "rows": rows,
             "page": page, "size": size, "has_more": output.get("has_more") is True},
            headers={"Cache-Control": "no-store"},
        )
    except (HTTPError, URLError, OSError, RuntimeError, ValueError):
        raise HTTPException(502, "数据接口读取失败") from None
    finally:
        _call_slots.release()
        _audit(db, user_id, endpoint, "invoke", result)
        db.commit()
