"""
微应用管理 API 路由

处理微应用的上传、部署、启停、更新、删除等全生命周期管理。
严格遵循 RBAC 权限矩阵与开发者属地校验。
"""
import json
import os
import uuid
import shutil
from pathlib import Path
from app.database import utcnow

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.config import settings
from app.models.user import User
from app.models.app import MicroApp
from app.services.auth import get_current_user, check_permission, require_password_changed
from app.services.sandbox import MicroAppSandbox, SandboxError, run_app_in_sandbox
from app.services.scanner import scan_directory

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
    max_memory_mb: int
    pid: int
    created_at: str = None
    updated_at: str = None


class AppListResponse(BaseModel):
    total: int
    items: list


class LogResponse(BaseModel):
    total: int
    items: list


# ---- 辅助函数 ----

def _get_app_or_404(db: Session, app_id: str) -> MicroApp:
    app = db.query(MicroApp).filter(MicroApp.app_id == app_id).first()
    if not app:
        raise HTTPException(status_code=404, detail="微应用不存在")
    return app


def _check_owner(user: User, app: MicroApp):
    """校验开发者仅能操作自有应用（管理员不受限）"""
    if user.role == "admin":
        return
    if user.role == "developer" and app.owner_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="权限不足：只能操作自己的应用",
        )
    if user.role == "user":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="权限不足：普通用户无法管理应用",
        )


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
    """浏览微应用
    - scope=market: 市场模式，开发者仅见自有应用，普通用户无权
    - 其他/无scope: 仪表盘模式，所有用户可见全部应用"""
    query = db.query(MicroApp)

    if scope == "market":
        # 市场模式：权限严格过滤
        if user.role == "user":
            raise HTTPException(status_code=403, detail="权限不足：普通用户无法浏览应用市场")
        # 开发者只能看到自己的应用
        if user.role == "developer":
            query = query.filter(MicroApp.owner_id == user.id)
    # 仪表盘模式（无scope或scope=其他）: 所有用户可见全部应用

    if keyword:
        query = query.filter(
            MicroApp.name.ilike(f"%{keyword}%")
            | MicroApp.app_id.ilike(f"%{keyword}%")
            | MicroApp.description.ilike(f"%{keyword}%")
        )
    if status_filter:
        query = query.filter(MicroApp.status == status_filter)

    total = query.count()
    items = (
        query.order_by(MicroApp.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    return {"total": total, "items": [app.to_dict() for app in items]}


@router.get("/{app_id}", response_model=AppInfoResponse)
def get_app_detail(
    app_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """查看微应用详情 - 管理员可见全部，开发者仅见自有应用"""
    app = _get_app_or_404(db, app_id)

    # 开发者只能查看自己的应用（管理员和普通用户可见全部）
    if user.role == "developer" and app.owner_id != user.id:
        raise HTTPException(status_code=403, detail="权限不足：只能查看自己的应用详情")

    return app.to_dict()


@router.post("/upload")
async def upload_app(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """
    上传微应用 ZIP 包

    权限：developer / admin
    流程：保存 ZIP -> 校验结构 -> 静态扫描 -> 解压 -> 注册到数据库
    """
    if not check_permission(user, "upload_app"):
        raise HTTPException(status_code=403, detail="权限不足：无法上传应用")

    if not file.filename.endswith(".zip"):
        raise HTTPException(status_code=400, detail="仅支持 .zip 格式")

    safe_filename = f"{uuid.uuid4().hex}_{file.filename}"
    zip_path = os.path.join(settings.uploads_dir, safe_filename)

    os.makedirs(settings.uploads_dir, exist_ok=True)
    with open(zip_path, "wb") as f:
        content = await file.read()
        f.write(content)

    try:
        config = MicroAppSandbox.validate_zip_structure(zip_path)
    except SandboxError as e:
        os.remove(zip_path)
        raise HTTPException(status_code=400, detail=str(e))

    app_id = config.get("app_id", os.path.splitext(file.filename)[0])
    app_name = config.get("name", app_id)
    app_version = config.get("version", "1.0.0")
    app_description = config.get("description", "")
    max_memory_mb = config.get("max_memory_mb", settings.default_max_memory_mb)

    existing = db.query(MicroApp).filter(MicroApp.app_id == app_id).first()
    if existing:
        _check_owner(user, existing)
        app_dir = os.path.join(settings.apps_dir, app_id)
        if os.path.exists(app_dir):
            shutil.rmtree(app_dir)

    app_dir = os.path.join(settings.apps_dir, app_id)
    MicroAppSandbox.extract_app(zip_path, app_dir)
    os.remove(zip_path)

    if settings.static_scan_enabled:
        findings = scan_directory(app_dir)
        # 仅 HIGH 级别才拒绝上传
        high_risk = [f for f in findings if f.get("severity") == "HIGH"]
        if high_risk:
            shutil.rmtree(app_dir, ignore_errors=True)
            raise HTTPException(
                status_code=400,
                detail={
                    "message": "静态代码扫描发现高危风险，已拒绝上传",
                    "findings": high_risk[:20],
                },
            )

    if existing:
        existing.name = app_name
        existing.version = app_version
        existing.description = app_description
        existing.max_memory_mb = max_memory_mb
        existing.status = "stopped"
        existing.pid = -1
        existing.updated_at = utcnow()
        db.commit()
        db.refresh(existing)
        result = existing.to_dict()
    else:
        new_app = MicroApp(
            app_id=app_id,
            name=app_name,
            version=app_version,
            description=app_description,
            owner_id=user.id,
            status="stopped",
            storage_path=app_dir,
            max_memory_mb=max_memory_mb,
            pid=-1,
        )
        db.add(new_app)
        db.commit()
        db.refresh(new_app)
        result = new_app.to_dict()

    return {"message": "应用上传成功", "app": result}


@router.post("/{app_id}/start")
def start_app(
    app_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """启动微应用"""
    app = _get_app_or_404(db, app_id)
    _check_owner(user, app)

    if app.status == "running":
        raise HTTPException(status_code=400, detail="应用已在运行中")

    try:
        pid = run_app_in_sandbox(app, db)
        sandbox = MicroAppSandbox(app, db)
        sandbox._write_log("system", f"访问地址: http://<IP>:{app.port}")
        sandbox._write_log("system", f"端口: {app.port}")
        return {"message": "应用已启动", "app_id": app_id, "pid": pid, "port": app.port}
    except SandboxError as e:
        raise HTTPException(status_code=500, detail=f"启动失败: {str(e)}")


@router.post("/{app_id}/stop")
def stop_app(
    app_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """停止微应用"""
    app = _get_app_or_404(db, app_id)
    _check_owner(user, app)

    sandbox = MicroAppSandbox(app, db)
    sandbox.stop()
    app.port = 0
    app.updated_at = utcnow()
    db.commit()
    return {"message": "应用已停止", "app_id": app_id}


@router.post("/{app_id}/restart")
def restart_app(
    app_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """重启微应用"""
    app = _get_app_or_404(db, app_id)
    _check_owner(user, app)

    sandbox = MicroAppSandbox(app, db)
    sandbox.stop()
    try:
        pid = run_app_in_sandbox(app, db)
        return {"message": "应用已重启", "app_id": app_id, "pid": pid}
    except SandboxError as e:
        raise HTTPException(status_code=500, detail=f"重启失败: {str(e)}")


@router.delete("/{app_id}")
def delete_app(
    app_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """删除微应用"""
    app = _get_app_or_404(db, app_id)
    _check_owner(user, app)

    sandbox = MicroAppSandbox(app, db)
    sandbox.cleanup()

    db.delete(app)
    db.commit()
    return {"message": "应用已删除", "app_id": app_id}


@router.get("/{app_id}/logs", response_model=LogResponse)
def get_app_logs(
    app_id: str,
    limit: int = 100,
    offset: int = 0,
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """查看微应用运行日志"""
    app = _get_app_or_404(db, app_id)

    if user.role == "user":
        raise HTTPException(status_code=403, detail="权限不足：普通用户无法查看应用日志")
    if user.role == "developer" and app.owner_id != user.id:
        raise HTTPException(status_code=403, detail="权限不足：只能查看自己应用的日志")

    sandbox = MicroAppSandbox(app, db)
    logs = sandbox.get_logs(limit=limit, offset=offset)
    return {"total": len(logs), "items": logs}


@router.get("/{app_id}/status")
def get_app_status(
    app_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """获取微应用运行状态"""
    app = _get_app_or_404(db, app_id)
    sandbox = MicroAppSandbox(app, db)
    return sandbox.get_status()


@router.get("/{app_id}/env")
def get_app_env(
    app_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """获取微应用的运行时 .env 环境变量"""
    app = _get_app_or_404(db, app_id)
    # 普通用户无权查看环境变量
    if user.role == "user":
        raise HTTPException(status_code=403, detail="权限不足：普通用户无法查看环境变量")
    return {"app_id": app_id, "runtime_env": app.runtime_env or ""}


@router.put("/{app_id}/env")
def update_app_env(
    app_id: str,
    req: dict,
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """更新微应用的运行时 .env 环境变量"""
    app = _get_app_or_404(db, app_id)
    _check_owner(user, app)
    app.runtime_env = req.get("runtime_env", "")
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
    # 普通用户无权查看运行时配置
    if user.role == "user":
        raise HTTPException(status_code=403, detail="权限不足：普通用户无法查看运行时配置")
    return {"app_id": app_id, "runtime_config": json.loads(app.runtime_config or "{}")}


@router.put("/{app_id}/config")
def update_app_config(
    app_id: str,
    req: dict,
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """更新微应用的运行时配置"""
    app = _get_app_or_404(db, app_id)
    _check_owner(user, app)
    app.runtime_config = json.dumps(req.get("runtime_config", {}), ensure_ascii=False)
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
    _check_owner(user, app)

    app_dir = os.path.join(settings.apps_dir, app_id)
    if not os.path.exists(app_dir):
        raise HTTPException(status_code=404, detail="应用目录不存在")

    findings = scan_directory(app_dir)

    return {
        "message": f"扫描完成，共发现 {len(findings)} 项",
        "total_findings": len(findings),
        "findings": findings[:50],
    }
