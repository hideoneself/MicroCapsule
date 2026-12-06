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
    MYSQL_ADAPTER_PATH, MYSQL_APP, MYSQL_READER_VERSION, MYSQL_ROWS, QueryLease, leases, validate_scope,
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


def _reader(db):
    return db.query(MicroApp).filter_by(app_id=MYSQL_APP, runtime_type="python").first()


def _supported(app):
    return bool(app and app.version == MYSQL_READER_VERSION and not settings.docker_enabled)


def _audit(db, user_id, action, result, target_user_id=None):
    db.add(ManagedApiAudit(
        user_id=user_id, target_user_id=target_user_id, app_id=MYSQL_APP, operation=MYSQL_ROWS, action=action,
        result=result, created_at=_current_time(),
    ))


@router.get("/admin/managed-apis")
def catalog(db: Session = Depends(get_db), _admin: User = Depends(admin_required),
            _changed: User = Depends(require_password_changed)):
    reader = _reader(db)
    grants = []
    if reader:
        rows = (db.query(ManagedApiGrant, User.username)
                .join(User, User.id == ManagedApiGrant.user_id)
                .filter(ManagedApiGrant.micro_app_id == reader.id, ManagedApiGrant.operation == MYSQL_ROWS)
                .order_by(ManagedApiGrant.user_id).all())
        grants = [
            {"user_id": grant.user_id, "username": username, "scope": json.loads(grant.scope_json),
             "expires_at": grant.expires_at.isoformat() + "Z" if grant.expires_at else None}
            for grant, username in rows
        ]
    audit = db.query(ManagedApiAudit).order_by(ManagedApiAudit.id.desc()).limit(50).all()
    return {
        "endpoint": {"app_id": MYSQL_APP, "operation": MYSQL_ROWS, "available": _supported(reader),
                     "path": f"/api/managed/{MYSQL_APP}/{MYSQL_ROWS}"},
        "grants": grants,
        "audit": [{"user_id": item.user_id, "app_id": item.app_id, "operation": item.operation,
                   "action": item.action, "result": item.result, "target_user_id": item.target_user_id, "created_at": item.created_at.isoformat() + "Z"}
                  for item in audit],
    }


@router.put("/admin/managed-apis/mysql-reader/mysql-rows-v1/grants/{user_id}")
def save_grant(user_id: int, body: GrantUpdate, db: Session = Depends(get_db),
               admin: User = Depends(admin_required), _changed: User = Depends(require_password_changed)):
    reader = _reader(db)
    if not _supported(reader):
        raise HTTPException(409, "请先安装支持接口管理的 MySQL 阅读器")
    if db.get(User, user_id) is None:
        raise HTTPException(404, "用户不存在")
    try:
        scope = validate_scope(body.scope)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    key = (reader.id, user_id, MYSQL_ROWS)
    grant = db.get(ManagedApiGrant, key)
    if not grant:
        grant = ManagedApiGrant(micro_app_id=reader.id, user_id=user_id, operation=MYSQL_ROWS)
        db.add(grant)
    grant.scope_json = json.dumps(scope, ensure_ascii=False, separators=(",", ":"))
    grant.expires_at = _current_time() + datetime.timedelta(days=body.valid_days) if body.valid_days else None
    _audit(db, admin.id, "grant", "success", user_id)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "授权发生变化，请刷新后重试") from None
    return {"saved": True}


@router.delete("/admin/managed-apis/mysql-reader/mysql-rows-v1/grants/{user_id}")
def revoke_grant(user_id: int, db: Session = Depends(get_db), admin: User = Depends(admin_required),
                 _changed: User = Depends(require_password_changed)):
    reader = _reader(db)
    grant = db.get(ManagedApiGrant, (reader.id, user_id, MYSQL_ROWS)) if reader else None
    if grant is not None:
        db.delete(grant)
        _audit(db, admin.id, "revoke", "success", user_id)
        db.commit()
    return {"revoked": grant is not None}


@router.post("/internal/managed-api/mysql-rows-v1/redeem", include_in_schema=False)
def redeem(request: Request):
    header = request.headers.get("authorization", "")
    token = header.removeprefix("Bearer ")
    if request.client is None or request.client.host != "127.0.0.1" or token == header or len(token) != 43:
        raise HTTPException(401, "接口调用凭据无效")
    lease = leases.redeem(token)
    if lease is None:
        raise HTTPException(401, "接口调用凭据无效")
    return {"scope": lease.scope, "page": lease.page, "size": lease.size}


def _read_rows(port, token):
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    with opener.open(UpstreamRequest(
        f"http://127.0.0.1:{port}{MYSQL_ADAPTER_PATH}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    ), timeout=8) as response:
        if response.status != 200 or response.headers.get_content_type() != "application/json":
            raise ValueError("invalid adapter response")
        raw = response.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("adapter response too large")
    return json.loads(raw)


@router.get("/managed/mysql-reader/mysql-rows-v1")
def read_rows(request: Request, page: int = Query(1, ge=1, le=10000), size: int = Query(25, ge=1, le=100),
              db: Session = Depends(get_db), user: User = Depends(require_password_changed)):
    user_id = user.id
    app = _reader(db)
    grant = db.get(ManagedApiGrant, (app.id, user_id, MYSQL_ROWS)) if app else None
    if not grant or (grant.expires_at and grant.expires_at <= _current_time()):
        _audit(db, user_id, "invoke", "denied")
        db.commit()
        raise HTTPException(403, "未获得此接口授权或授权已过期")
    if not _supported(app) or app.status != "running" or not 0 < app.port <= 65535:
        raise HTTPException(503, "接口应用暂不可用")
    if set(request.query_params) - {"page", "size"} or len(request.query_params.multi_items()) != len(request.query_params):
        raise HTTPException(422, "调用仅支持单一 page 和 size 参数")
    try:
        scope = validate_scope(json.loads(grant.scope_json))
    except ValueError:
        raise HTTPException(403, "接口数据范围无效") from None
    port = app.port
    db.rollback()
    if not _call_slots.acquire(blocking=False):
        raise HTTPException(429, "接口调用繁忙，请稍后再试")

    result = "failure"
    try:
        token = leases.issue(QueryLease(scope=scope, page=page, size=size))
        try:
            output = _read_rows(port, token)
        finally:
            leases.discard(token)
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
        _audit(db, user_id, "invoke", result)
        db.commit()
