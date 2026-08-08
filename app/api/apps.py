"""
微应用管理 API 路由

处理微应用的上传、部署、启停、更新、删除等全生命周期管理。
严格遵循 RBAC 权限矩阵与开发者属地校验。
"""
import json
import os
import re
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
from app.models.app import MicroApp, AppUploadRecord
from app.services.auth import get_current_user, check_permission, require_password_changed
from app.services.sandbox import MicroAppSandbox, SandboxError, run_app_in_sandbox
from app.services.scanner import scan_directory
from app.api.common import clamp_page

router = APIRouter(prefix="/api/apps", tags=["微应用管理"])

# 上传大小上限（与前端一致）
MAX_APP_UPLOAD_SIZE = 100 * 1024 * 1024  # 100MB
# app_id 规范：1-64 位字母/数字/下划线/连字符，首字符不能是符号
APP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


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
    page, page_size = clamp_page(page, page_size)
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

    # 消毒文件名：去除路径分隔符，只保留 basename
    original_filename = os.path.basename((file.filename or "").replace("\\", "/"))
    if not original_filename.endswith(".zip"):
        raise HTTPException(status_code=400, detail="仅支持 .zip 格式")

    # 服务端大小限制（前端限制可被直接调用 API 绕过）
    content = await file.read(MAX_APP_UPLOAD_SIZE + 1)
    if len(content) > MAX_APP_UPLOAD_SIZE:
        raise HTTPException(status_code=413, detail="文件大小不能超过 100MB")
    # 文件头校验（仅凭后缀可被伪装文件绕过）
    if not content.startswith(b"PK"):
        raise HTTPException(status_code=400, detail="不是有效的 ZIP 文件（文件头校验失败）")

    safe_filename = f"{uuid.uuid4().hex}_{original_filename}"
    zip_path = os.path.join(settings.uploads_dir, safe_filename)

    os.makedirs(settings.uploads_dir, exist_ok=True)
    with open(zip_path, "wb") as f:
        f.write(content)

    try:
        config = MicroAppSandbox.validate_zip_structure(zip_path)
    except SandboxError as e:
        os.remove(zip_path)
        raise HTTPException(status_code=400, detail=str(e))

    app_id = config.get("app_id") or os.path.splitext(original_filename)[0]
    if not isinstance(app_id, str) or not APP_ID_RE.match(app_id):
        os.remove(zip_path)
        raise HTTPException(
            status_code=400,
            detail="app_id 不合法：仅支持字母/数字/下划线/连字符，长度 1-64 位",
        )

    app_name = config.get("name", app_id)
    app_version = config.get("version", "1.0.0")
    app_description = config.get("description", "")
    max_memory_mb = config.get("max_memory_mb", settings.default_max_memory_mb)
    max_cpu_time_s = config.get("max_cpu_time_s", settings.default_max_cpu_time_s)

    existing = db.query(MicroApp).filter(MicroApp.app_id == app_id).first()
    if existing:
        _check_owner(user, existing)

    # 先解压到临时目录并扫描，全部通过后再替换旧应用目录，
    # 避免"扫描拒绝后旧版本已被删除"的数据丢失问题。
    app_dir_final = os.path.join(settings.apps_dir, app_id)
    tmp_dir = f"{app_dir_final}.tmp{uuid.uuid4().hex[:8]}"
    try:
        MicroAppSandbox.extract_app(zip_path, tmp_dir)
        os.remove(zip_path)
    except Exception as e:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        if os.path.exists(zip_path):
            os.remove(zip_path)
        raise HTTPException(status_code=400, detail=f"解压失败: {e}")

    findings = []
    if settings.static_scan_enabled:
        findings = scan_directory(tmp_dir)
        # 仅 HIGH 级别才拒绝上传
        high_risk = [f for f in findings if f.get("severity") == "HIGH"]
        if high_risk:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise HTTPException(
                status_code=400,
                detail={
                    "message": "静态代码扫描发现高危风险，已拒绝上传",
                    "findings": high_risk[:20],
                },
            )

    # 替换旧应用：先停止旧进程，再切换目录
    if existing:
        try:
            old_sandbox = MicroAppSandbox(existing, db)
            old_sandbox.stop()
        except Exception as e:
            db.rollback()
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise HTTPException(
                status_code=500,
                detail=f"停止旧应用进程失败，已取消替换: {e}",
            )

    # 先把旧目录改名备份（原子操作），新目录就位失败时回滚
    backup_old = None
    if os.path.exists(app_dir_final):
        backup_old = f"{app_dir_final}.old{uuid.uuid4().hex[:8]}"
        shutil.move(app_dir_final, backup_old)
    try:
        shutil.move(tmp_dir, app_dir_final)
    except Exception as e:
        shutil.rmtree(app_dir_final, ignore_errors=True)
        if backup_old and os.path.exists(backup_old):
            shutil.move(backup_old, app_dir_final)
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail=f"替换应用目录失败: {e}")
    if backup_old:
        shutil.rmtree(backup_old, ignore_errors=True)

    if existing:
        existing.name = app_name
        existing.version = app_version
        existing.description = app_description
        existing.max_memory_mb = max_memory_mb
        existing.max_cpu_time_s = max_cpu_time_s
        existing.status = "stopped"
        existing.pid = -1
        existing.port = 0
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
            max_cpu_time_s=max_cpu_time_s,
            pid=-1,
        )
        db.add(new_app)
        db.commit()
        db.refresh(new_app)
        result = new_app.to_dict()

    # 记录上传历史
    try:
        record = AppUploadRecord(
            app_id=app_id,
            version=app_version,
            file_name=safe_filename,
            file_size=len(content) if isinstance(content, bytes) else 0,
            uploaded_by=user.id,
            status="success",
            scan_findings=json.dumps(findings if settings.static_scan_enabled else []),
        )
        db.add(record)
        db.commit()
    except Exception:
        db.rollback()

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
    limit: int = 1000,
    offset: int = 0,
    db: Session = Depends(get_db),
    user: User = Depends(require_password_changed),
):
    """查看微应用运行日志（优先从日期日志文件读取，回退到数据库）"""
    app = _get_app_or_404(db, app_id)
    limit = max(1, min(limit, 5000))
    offset = max(0, offset)

    if user.role == "user":
        raise HTTPException(status_code=403, detail="权限不足：普通用户无法查看应用日志")
    if user.role == "developer" and app.owner_id != user.id:
        raise HTTPException(status_code=403, detail="权限不足：只能查看自己应用的日志")

    # 1) 优先从当日日志文件 {app_id}.YYYY-MM-DD.log 读取
    from app.log_utils import get_app_log_path
    log_path = get_app_log_path(settings.logs_dir, app_id)
    items = []
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        for line in lines[-limit:]:
            line = line.rstrip("\n\r")
            if not line:
                continue
            # 行格式: [ISO_TIMESTAMP][log_type] message
            log_type = "system"
            message = line
            created_at = ""
            if line.startswith("["):
                ts_end = line.find("]", 1)
                if ts_end > 0:
                    created_at = line[1:ts_end]
                    rest = line[ts_end+1:]
                    if rest.startswith("[") and "]" in rest:
                        type_end = rest.find("]", 1)
                        if type_end > 0:
                            log_type = rest[1:type_end].lower()
                            message = rest[type_end+1:].strip()
                        else:
                            message = rest
            items.append({
                "log_type": log_type,
                "message": message,
                "created_at": created_at,
            })
    except (IOError, OSError):
        pass

    # 2) 文件不存在时回退到数据库
    if not items:
        from app.services.sandbox import MicroAppSandbox
        sandbox = MicroAppSandbox(app, db)
        items = sandbox.get_logs(limit=limit, offset=offset)

    return {"total": len(items), "items": items}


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
    _check_owner(user, app)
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
    _check_owner(user, app)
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
