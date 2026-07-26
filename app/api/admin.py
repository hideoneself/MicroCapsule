"""
系统管理员 API 路由

用户管理、角色变更、系统配置查看等管理功能。
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.config import settings
import os, glob
from app.models.user import User
from app.services.auth import get_current_user, require_permission, require_password_changed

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


# ---- 路由 ----

@router.get("/users", response_model=UserListResponse)
def list_users(
    page: int = 1,
    page_size: int = 20,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """列出所有用户（仅管理员）"""
    query = db.query(User)
    total = query.count()
    items = (
        query.order_by(User.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return {"total": total, "items": [u.to_dict() for u in items]}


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

    if len(req.password) < 6:
        raise HTTPException(status_code=400, detail="密码长度至少 6 位")

    existing = db.query(User).filter(User.username == req.username).first()
    if existing:
        raise HTTPException(status_code=400, detail="用户名已存在")

    new_user = User(
        username=req.username,
        role=req.role,
        display_name=req.display_name or req.username,
    )
    new_user.set_password(req.password)
    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    return {"message": "用户创建成功", "user": new_user.to_dict()}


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

    if req.role is not None:
        if req.role not in ("user", "developer", "admin"):
            raise HTTPException(status_code=400, detail="无效的角色")
        target.role = req.role
    if req.display_name is not None:
        target.display_name = req.display_name
    if req.password is not None:
        target.set_password(req.password)

    db.commit()
    db.refresh(target)
    return {"message": "用户信息已更新", "user": target.to_dict()}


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

    db.delete(target)
    db.commit()
    return {"message": "用户已删除"}




@router.get("/logs")
def get_platform_logs(
    lines: int = 200,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """获取平台运行日志（仅管理员）"""
    log_files = []
    # Main platform log
    platform_log = os.path.join(settings.logs_dir, "platform.log")
    if os.path.exists(platform_log):
        log_files.append(("platform.log", platform_log))

    result = {}
    for name, path in log_files:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                all_lines = f.readlines()
                result[name] = {
                    "content": "".join(all_lines[-lines:]),
                    "total_lines": len(all_lines),
                    "shown_lines": min(lines, len(all_lines)),
                }
        except IOError:
            result[name] = {
                "content": "无法读取日志文件",
                "total_lines": 0,
                "shown_lines": 0,
            }

    # Also include recent per-app log file entries
    import glob
    per_app_logs = []
    for log_file in sorted(glob.glob(os.path.join(settings.logs_dir, "*.log"))):
        basename = os.path.basename(log_file)
        if basename == "platform.log":
            continue
        try:
            with open(log_file, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
            per_app_logs.append({
                "file": basename,
                "size_kb": round(os.path.getsize(log_file) / 1024, 1),
                "content_tail": content[-2000:] if len(content) > 2000 else content,
            })
        except IOError:
            pass

    return {
        "platform_log": result.get("platform.log", {}),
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

    target.set_password(new_password)
    target.password_changed = False  # 强制下次登录修改密码
    db.commit()

    # 调试日志
    import logging
    logger = logging.getLogger("microcapsule")
    logger.info("=== 密码重置成功: user=%s new_password=%s ===", target.username, new_password)

    return {
        "message": "密码已重置",
        "user_id": target.id,
        "username": target.username,
        "new_password": new_password,
        "warning": "此密码仅显示一次，请立即保存"
    }

@router.get("/stats")
def get_system_stats(
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """获取系统统计概览"""
    from app.models.app import MicroApp, AppLog

    total_users = db.query(User).count()
    total_apps = db.query(MicroApp).count()
    running_apps = db.query(MicroApp).filter(MicroApp.status == "running").count()
    total_logs = db.query(AppLog).count()

    return {
        "total_users": total_users,
        "total_apps": total_apps,
        "running_apps": running_apps,
        "total_logs": total_logs,
    }
