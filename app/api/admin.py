"""
系统管理员 API 路由

用户管理、角色变更、系统配置查看等管理功能。
"""
from fastapi import APIRouter, Depends, HTTPException, File, Form, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.config import settings
import os, glob
from app.models.user import User
from app.services.auth import (
    get_current_user,
    require_permission,
    require_password_changed,
    validate_password,
    validate_username,
)
from app.models.upgrade import PlatformUpgrade
from app.api.common import (
    clamp_page,
    is_within,
    filter_tar_members,
    filter_zip_names,
    walk_project_entries,
)
import zipfile, tarfile, shutil, datetime
import logging

logger = logging.getLogger("microcapsule.admin")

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


class RollbackRequest(BaseModel):
    """回滚请求：指定快照文件名"""
    file: str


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
    page, page_size = clamp_page(page, page_size)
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
        target.display_name = req.display_name[:64]
    if req.password is not None:
        password_err = validate_password(req.password)
        if password_err:
            raise HTTPException(status_code=400, detail=password_err)
        target.set_password(req.password)
        target.password_changed = False
        target.password_version = (target.password_version or 1) + 1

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
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """获取平台运行日志（仅管理员）"""
    lines = max(1, min(lines, 5000))
    log_files = []
    # 当日平台日志 (格式: platform.YYYY-MM-DD.log)
    from app.log_utils import today_str, tail_file_lines
    platform_log_key = f"platform.{today_str()}.log"
    platform_log_path = os.path.join(settings.logs_dir, platform_log_key)
    if os.path.exists(platform_log_path):
        log_files.append((platform_log_key, platform_log_path))

    result = {}
    for name, path in log_files:
        tail = tail_file_lines(path, lines)
        result[name] = {
            "content": "".join(l + "\n" for l in tail),
            "total_lines": _count_lines(path),
            "shown_lines": len(tail),
        }

    # Also include recent per-app log file entries（仅读取尾部预览）
    import glob
    per_app_logs = []
    for log_file in sorted(glob.glob(os.path.join(settings.logs_dir, "*.log"))):
        basename = os.path.basename(log_file)
        if basename.startswith("platform.") or basename == "platform.log":
            continue
        try:
            size_kb = round(os.path.getsize(log_file) / 1024, 1)
        except OSError:
            size_kb = 0
        per_app_logs.append({
            "file": basename,
            "size_kb": size_kb,
            "content_tail": _tail_bytes(log_file, 2000),
        })

    return {
        "platform_log": result.get(platform_log_key, {}),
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
    target.password_version = (target.password_version or 1) + 1  # 旧 token 失效
    db.commit()

    # 注意：绝不将明文密码写入日志
    logger.info("密码重置成功: user=%s (user_id=%s)", target.username, target.id)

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

    # 平台运行时间（/proc/uptime 只读一次，同时推导运行时长与启动时间点）
    uptime_str = ""
    started_at = ""
    try:
        with open("/proc/uptime", "r") as f:
            uptime_sec = float(f.read().split()[0])
        days = int(uptime_sec // 86400)
        hours = int((uptime_sec % 86400) // 3600)
        mins = int((uptime_sec % 3600) // 60)
        uptime_str = f"{days}天 {hours}小时 {mins}分钟"
        started_at_dt = datetime.datetime.now() - datetime.timedelta(seconds=uptime_sec)
        started_at = started_at_dt.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        uptime_str = "N/A"

    # 最近审计日志（最近5条）
    recent_audit = []
    try:
        from app.log_utils import today_str
        audit_path = os.path.join(settings.logs_dir, f"audit.{today_str()}.log")
        if os.path.exists(audit_path):
            with open(audit_path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
                recent_audit = [l.strip() for l in lines[-5:]]
    except Exception:
        pass

    return {
        "total_users": total_users,
        "total_apps": total_apps,
        "running_apps": running_apps,
        "total_logs": total_logs,
        "disk_usage": disk_usage,
        "uptime": uptime_str,
        "started_at": started_at,
        "recent_audit": recent_audit,
    }


@router.get("/memory-stats")
def get_memory_stats(
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """内存统计：系统 / 平台 / 各微应用 RSS 与上限（仅管理员）"""
    from app.models.app import MicroApp

    # 系统内存（/proc/meminfo，KB → MB）
    system = {"total_mb": 0, "available_mb": 0, "used_mb": 0}
    try:
        with open("/proc/meminfo", "r") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    system["total_mb"] = int(line.split()[1]) // 1024
                elif line.startswith("MemAvailable:"):
                    system["available_mb"] = int(line.split()[1]) // 1024
        system["used_mb"] = system["total_mb"] - system["available_mb"]
    except OSError:
        pass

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
        "system": system,
        "platform": {"rss_mb": platform_rss_mb},
        "apps": apps,
    }


@router.get("/audit-logs")
def get_audit_logs(
    lines: int = 200,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """获取审计日志（仅管理员）"""
    lines = max(1, min(lines, 5000))
    from app.log_utils import today_str, tail_file_lines
    audit_key = f"audit.{today_str()}.log"
    audit_path = os.path.join(settings.logs_dir, audit_key)

    result = {"content": "", "total_lines": 0}
    if os.path.exists(audit_path):
        tail = tail_file_lines(audit_path, lines)
        result = {
            "content": "".join(l + "\n" for l in tail),
            "total_lines": _count_lines(audit_path),
        }

    # 列出所有历史审计日志文件
    import glob
    history = []
    for fp in sorted(glob.glob(os.path.join(settings.logs_dir, "audit.*.log")), reverse=True):
        basename = os.path.basename(fp)
        try:
            size_kb = round(os.path.getsize(fp) / 1024, 1)
        except OSError:
            size_kb = 0
        history.append({"file": basename, "size_kb": size_kb})
    result["history"] = history

    return result

# ---- 平台升级包管理 ----

UPGRADE_DIR = os.path.join(settings.data_dir, "upgrades")
# 项目根目录（用于自动解压覆盖）
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
# 升级包大小上限
MAX_UPGRADE_UPLOAD_SIZE = 200 * 1024 * 1024  # 200MB


def _safe_mtime(path: str) -> float:
    """读取文件修改时间，文件被并发删除时回退 0（避免 500）"""
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0


def _count_lines(path: str) -> int:
    """流式统计文件行数（避免把整个文件读入内存）"""
    try:
        with open(path, "rb") as f:
            return sum(1 for _ in f)
    except OSError:
        return 0


def _tail_bytes(path: str, n: int) -> str:
    """读取文件末尾至多 n 字节并解码（用于日志预览）"""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - n))
            return f.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def _parse_proc_statm(content: str) -> int:
    """解析 /proc/<pid>/statm 文本，返回 RSS KB；格式异常返回 0"""
    try:
        parts = content.split()
        if len(parts) < 2:
            return 0
        resident_pages = int(parts[1])
        return resident_pages * os.sysconf("SC_PAGE_SIZE") // 1024
    except (ValueError, OSError):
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
    filepath = os.path.join(UPGRADE_DIR, filename)
    os.makedirs(UPGRADE_DIR, exist_ok=True)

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
    snapshot_files = glob.glob(os.path.join(UPGRADE_DIR, "snapshot_*.tar.gz"))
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

    # 清理超过 9 个的旧快照
    if len(snapshots) > 9:
        for old_fp in [s["file"] for s in snapshots[9:]]:
            old_path = os.path.join(UPGRADE_DIR, old_fp)
            try:
                os.remove(old_path)
                logger.info(f"清理旧快照: {old_fp}")
            except OSError:
                pass

    return {"snapshots": snapshots[:9]}


@router.post("/upgrade/rollback")
def execute_rollback(
    req: RollbackRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """从指定快照文件恢复项目文件（回滚）"""
    import tarfile
    snapshot_file = req.file
    if not snapshot_file:
        raise HTTPException(status_code=400, detail="未指定快照文件")
    if os.path.basename(snapshot_file) != snapshot_file:
        raise HTTPException(status_code=400, detail="快照文件名不合法")

    snapshot_path = os.path.join(UPGRADE_DIR, snapshot_file)
    if not os.path.exists(snapshot_path):
        raise HTTPException(status_code=404, detail="快照文件不存在")

    # 回滚前反向备份即将被覆盖的文件
    ts = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    reverse_dir = os.path.join(UPGRADE_DIR, f"pre_rollback_{ts}")
    os.makedirs(reverse_dir, exist_ok=True)

    try:
        restored_count = 0
        with tarfile.open(snapshot_path, 'r:gz') as tar:
            safe_members = list(filter_tar_members(tar.getmembers()))
            for member in safe_members:
                target = os.path.normpath(os.path.join(PROJECT_ROOT, member.name))
                if not is_within(PROJECT_ROOT, target):
                    continue
                if os.path.isfile(target):
                    bk = os.path.join(reverse_dir, member.name)
                    os.makedirs(os.path.dirname(bk), exist_ok=True)
                    shutil.copy2(target, bk)
                restored_count += 1
            tar.extractall(PROJECT_ROOT, members=safe_members)

        msg = f"已从 {snapshot_file} 恢复，共 {restored_count} 个文件"
        logger.info(f"回滚成功: {msg}，回滚前备份: {os.path.basename(reverse_dir)}")
        return {
            "message": msg,
            "snapshot": snapshot_file,
            "restored_count": restored_count,
            "reverse_backup": os.path.basename(reverse_dir),
        }
    except Exception as e:
        logger.error(f"回滚失败: {e}")
        raise HTTPException(status_code=500, detail=f"回滚失败: {str(e)}")
@router.post("/restart")
def restart_service(
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """重启微舱服务（尝试 systemd / supervisor / SIGTERM）"""
    import threading, time, subprocess, signal, os

    def _do_restart():
        time.sleep(1)
        # 尝试 systemd
        try:
            subprocess.run(["systemctl", "restart", "microcapsule"], check=True, timeout=10)
            return
        except Exception:
            pass
        # 尝试 supervisor
        try:
            subprocess.run(["supervisorctl", "restart", "microcapsule"], check=True, timeout=10)
            return
        except Exception:
            pass
        # 最后手段：向自身发 SIGTERM，依赖 systemd Restart=always / 进程管理器自动拉起。
        # 不能 kill 父进程：systemd 部署下父进程是 PID 1（非 root 无权且无意义）。
        try:
            os.kill(os.getpid(), signal.SIGTERM)
        except Exception:
            pass

    threading.Thread(target=_do_restart, daemon=True).start()
    return {"message": "服务正在重启，请稍候（约 5-10 秒）"}



def _cleanup_upgrade_packages(keep_count: int = 16):
    """清理旧的升级包文件，只保留最新的 keep_count 个"""
    import glob
    files = []
    for fp in glob.glob(os.path.join(UPGRADE_DIR, "*")):
        basename = os.path.basename(fp)
        if not os.path.isfile(fp):
            continue
        if basename.startswith("snapshot_") or basename.startswith("backup_") or basename.startswith("pre_rollback_"):
            continue
        files.append((os.path.getmtime(fp), fp))
    files.sort(key=lambda x: x[0], reverse=True)
    for _, fp in files[keep_count:]:
        try:
            os.remove(fp)
            logger.info(f"清理旧升级包: {os.path.basename(fp)}")
        except OSError:
            pass


@router.post("/upgrade/backup")
def create_manual_backup(
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """手动创建项目快照备份（一键备份）"""
    version_label = "manual"
    try:
        result = _create_project_snapshot(version_label)
        # 清理旧的升级包和快照
        _cleanup_upgrade_packages(keep_count=16)
        return {"message": "备份成功", "snapshot": result}
    except Exception as e:
        logger.error(f"手动备份失败: {e}")
        raise HTTPException(status_code=500, detail=f"备份失败: {str(e)}")


@router.post("/upgrade/upload")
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

    os.makedirs(UPGRADE_DIR, exist_ok=True)

    safe_name = f"{version}_{original_filename}"
    file_path = os.path.join(UPGRADE_DIR, safe_name)

    content_bytes = await file.read(MAX_UPGRADE_UPLOAD_SIZE + 1)
    if len(content_bytes) > MAX_UPGRADE_UPLOAD_SIZE:
        raise HTTPException(status_code=413, detail="升级包大小不能超过 200MB")
    # 文件头校验，防止伪装扩展名的文件
    if original_filename.endswith(".zip") and not content_bytes.startswith(b"PK"):
        raise HTTPException(status_code=400, detail="不是有效的 ZIP 文件（文件头校验失败）")
    if original_filename.endswith((".tar.gz", ".tgz")) and not content_bytes.startswith(b"\x1f\x8b"):
        raise HTTPException(status_code=400, detail="不是有效的 gzip 压缩文件（文件头校验失败）")
    if original_filename.endswith(".tar") and not content_bytes[257:262] == b"ustar":
        raise HTTPException(status_code=400, detail="不是有效的 tar 文件（文件头校验失败）")
    with open(file_path, "wb") as f:
        f.write(content_bytes)

    upgrade = PlatformUpgrade(
        version=version,
        file_name=safe_name,
        file_size=len(content_bytes),
        description=description,
        uploaded_by=user.id,
        status="pending",
    )
    db.add(upgrade)
    db.commit()
    db.refresh(upgrade)

    # 自动解压覆盖项目文件
    try:
        # 检查项目目录是否可写
        test_file = os.path.join(PROJECT_ROOT, ".upgrade_write_test")
        try:
            with open(test_file, "w") as tf:
                tf.write("")
            os.remove(test_file)
        except (IOError, OSError):
            raise PermissionError(
                f"项目目录 {PROJECT_ROOT} 不可写。请先在服务器上执行: sudo chown -R $(stat -c '%u:%g' {PROJECT_ROOT}) {PROJECT_ROOT} 2>/dev/null || sudo chmod -R u+w {PROJECT_ROOT}"
            )

        upgrade.status = "applying"
        db.commit()

        # 备份即将被覆盖的文件
        backup_dir = os.path.join(UPGRADE_DIR, f"backup_{version}_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}")

        if original_filename.endswith(".zip"):
            with zipfile.ZipFile(file_path, 'r') as zf:
                safe_names = list(filter_zip_names(zf.namelist()))
                if "app/main.py" not in {n.lstrip("./") for n in safe_names}:
                    raise ValueError("升级包缺少 app/main.py，已取消应用")
                for name in safe_names:
                    target_path = os.path.normpath(os.path.join(PROJECT_ROOT, name))
                    if os.path.isfile(target_path):
                        bk = os.path.join(backup_dir, name)
                        os.makedirs(os.path.dirname(bk), exist_ok=True)
                        shutil.copy2(target_path, bk)
                zf.extractall(PROJECT_ROOT, members=safe_names)
        elif original_filename.endswith((".tar.gz", ".tgz", ".tar")):
            mode = 'r:gz' if original_filename.endswith(('.tar.gz', '.tgz')) else 'r'
            with tarfile.open(file_path, mode) as tf:
                safe_members = list(filter_tar_members(tf.getmembers()))
                if "app/main.py" not in {m.name.lstrip("./") for m in safe_members}:
                    raise ValueError("升级包缺少 app/main.py，已取消应用")
                for member in safe_members:
                    target_path = os.path.normpath(os.path.join(PROJECT_ROOT, member.name))
                    if os.path.isfile(target_path):
                        bk = os.path.join(backup_dir, member.name)
                        os.makedirs(os.path.dirname(bk), exist_ok=True)
                        shutil.copy2(target_path, bk)
                tf.extractall(PROJECT_ROOT, members=safe_members)

        # 创建完整项目快照，用于版本回滚
        try:
            _create_project_snapshot(version)
        except Exception as snap_e:
            logger.warning(f"创建项目快照失败（不影响升级）: {snap_e}")

        upgrade.status = "applied"
        db.commit()
        logger.info(f"平台升级 v{version} 已自动解压覆盖到 {PROJECT_ROOT}，备份: {backup_dir}")
    except PermissionError as e:
        upgrade.status = "failed"
        db.commit()
        logger.error(f"平台升级 v{version} 权限不足: {e}")
        raise HTTPException(status_code=500, detail=f"权限不足，无法自动解压。请先修复目录权限:\n\n  sudo chown -R $(whoami) {PROJECT_ROOT}\n\n或手动解压:\n  cd {PROJECT_ROOT} && unzip -o {file_path}\n  supervisorctl restart microcapsule")
    except Exception as e:
        upgrade.status = "failed"
        db.commit()
        logger.error(f"平台升级 v{version} 自动解压失败: {e}")
        raise HTTPException(status_code=500, detail=f"升级包解压失败: {e}")

    # 清理旧的升级包和快照
    _cleanup_upgrade_packages(keep_count=16)
    return {"message": "升级包上传并自动解压成功", "upgrade": upgrade.to_dict()}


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
    return {"total": total, "items": [u.to_dict() for u in items]}
