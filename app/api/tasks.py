"""定时任务 API 路由"""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db, to_cst
from app.models.user import User
from app.models.task import ScheduledTask
from app.models.operations_history import ScheduledRun
from app.models.app import MicroApp
from app.services.auth import get_current_user, require_permission, require_password_changed

router = APIRouter(prefix="/api/tasks", tags=["定时任务"])


# ---- 请求模型 ----

class TaskCreateRequest(BaseModel):
    app_id: str
    cron_minute: str = "0"
    cron_hour: str = "9"
    cron_day_of_week: str = "*"
    description: str = ""


class TaskUpdateRequest(BaseModel):
    cron_minute: str = None
    cron_hour: str = None
    cron_day_of_week: str = None
    description: str = None
    enabled: bool = None


# ---- 辅助函数 ----

def _validate_cron_field(field, low: int, high: int, name: str) -> str:
    """校验 cron 字段（*、逗号列表、连字符区间），返回规范化字段"""
    if not isinstance(field, str):
        raise HTTPException(status_code=400, detail=f"{name} 必须是字符串")
    field = field.strip()
    if field == "*":
        return field
    for part in field.split(","):
        part = part.strip()
        if part == "":
            raise HTTPException(status_code=400, detail=f"{name} 格式错误")
        if "-" in part:
            a, _, b = part.partition("-")
            if not (a.isdigit() and b.isdigit()):
                raise HTTPException(status_code=400, detail=f"{name} 格式错误")
            lo, hi = int(a), int(b)
            if lo > hi or lo < low or hi > high:
                raise HTTPException(
                    status_code=400, detail=f"{name} 取值超出范围（{low}-{high}）"
                )
        elif not part.isdigit() or not (low <= int(part) <= high):
            raise HTTPException(
                status_code=400, detail=f"{name} 取值超出范围（{low}-{high}）"
            )
    return field


def _validate_task_cron(req):
    """校验定时任务 cron 字段"""
    req.cron_minute = _validate_cron_field(req.cron_minute, 0, 59, "分钟")
    req.cron_hour = _validate_cron_field(req.cron_hour, 0, 23, "小时")
    req.cron_day_of_week = _validate_cron_field(req.cron_day_of_week, 0, 6, "星期")


def _check_app_permission(user: User, app_id: str, db: Session):
    """校验用户是否有权限操作该应用的定时任务"""
    if user.role == "admin":
        return
    app = db.query(MicroApp).filter(MicroApp.app_id == app_id).first()
    if not app:
        raise HTTPException(status_code=404, detail="微应用不存在")
    if app.owner_id != user.id:
        raise HTTPException(status_code=403, detail="权限不足：只能为自己上传的应用创建定时任务")


def _get_task_or_404(task_id: int, db: Session) -> ScheduledTask:
    task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="定时任务不存在")
    return task


def _check_task_owner(user: User, task: ScheduledTask):
    """校验用户是否有权限管理该定时任务"""
    if user.role == "admin":
        return
    if task.owner_id != user.id:
        raise HTTPException(status_code=403, detail="权限不足：只能管理自己的定时任务")


# ---- 路由 ----

@router.get("")
def list_tasks(
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("upload_app")),
    _auth: User = Depends(require_password_changed),
):
    """列出定时任务 - 管理员见全部，开发者见自己的"""
    query = db.query(ScheduledTask)
    if user.role != "admin":
        query = query.filter(ScheduledTask.owner_id == user.id)
    items = query.order_by(ScheduledTask.id.desc()).all()
    return {"total": len(items), "items": [t.to_dict() for t in items]}


@router.get("/{task_id}/runs")
def list_task_runs(
    task_id: int, db: Session = Depends(get_db),
    user: User = Depends(require_permission("upload_app")),
    _auth: User = Depends(require_password_changed),
):
    task = _get_task_or_404(task_id, db)
    _check_task_owner(user, task)
    runs = db.query(ScheduledRun).filter_by(task_id=task.id).order_by(ScheduledRun.id.desc()).limit(50).all()
    return {"items": [{
        "started_at": to_cst(run.started_at).isoformat(),
        "finished_at": to_cst(run.finished_at).isoformat() if run.finished_at else None,
        "duration_seconds": max(0, int((run.finished_at - run.started_at).total_seconds())) if run.finished_at else None,
        "status": run.status, "detail": run.detail,
    } for run in runs]}


@router.post("", status_code=201)
def create_task(
    req: TaskCreateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("upload_app")),
    _auth: User = Depends(require_password_changed),
):
    """创建定时任务"""
    _validate_task_cron(req)
    _check_app_permission(user, req.app_id, db)

    # 检查是否已存在该应用的定时任务
    existing = db.query(ScheduledTask).filter(
        ScheduledTask.app_id == req.app_id,
        ScheduledTask.owner_id == user.id,
    ).first()
    if existing:
        raise HTTPException(status_code=400, detail="该应用已存在定时任务，请编辑已有任务")

    task = ScheduledTask(
        app_id=req.app_id,
        owner_id=user.id,
        cron_minute=req.cron_minute,
        cron_hour=req.cron_hour,
        cron_day_of_week=req.cron_day_of_week,
        description=req.description,
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return {"message": "定时任务已创建", "task": task.to_dict()}


@router.put("/{task_id}")
def update_task(
    task_id: int,
    req: TaskUpdateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("upload_app")),
    _auth: User = Depends(require_password_changed),
):
    """更新定时任务"""
    task = _get_task_or_404(task_id, db)
    _check_task_owner(user, task)

    if req.cron_minute is not None:
        task.cron_minute = _validate_cron_field(req.cron_minute, 0, 59, "分钟")
    if req.cron_hour is not None:
        task.cron_hour = _validate_cron_field(req.cron_hour, 0, 23, "小时")
    if req.cron_day_of_week is not None:
        task.cron_day_of_week = _validate_cron_field(req.cron_day_of_week, 0, 6, "星期")
    if req.description is not None:
        task.description = req.description
    if req.enabled is not None:
        task.enabled = req.enabled

    db.commit()
    db.refresh(task)
    return {"message": "定时任务已更新", "task": task.to_dict()}


@router.delete("/{task_id}")
def delete_task(
    task_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("upload_app")),
    _auth: User = Depends(require_password_changed),
):
    """删除定时任务"""
    task = _get_task_or_404(task_id, db)
    _check_task_owner(user, task)

    db.delete(task)
    db.commit()
    return {"message": "定时任务已删除"}


@router.post("/{task_id}/toggle")
def toggle_task(
    task_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("upload_app")),
    _auth: User = Depends(require_password_changed),
):
    """启用/禁用定时任务"""
    task = _get_task_or_404(task_id, db)
    _check_task_owner(user, task)

    task.enabled = not task.enabled
    db.commit()
    db.refresh(task)
    return {
        "message": f"定时任务已{'启用' if task.enabled else '禁用'}",
        "task": task.to_dict(),
    }
