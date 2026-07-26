"""
平台自身升级 API 路由（仅管理员）

采用"暂存 + 一键脚本重启"的安全升级模式：

    1. 管理员在"平台升级"页面上传新版平台离线包（build_dist.py 生成的
       platform_dist.tar.gz）。后端校验包结构、读取目标版本号，并把包
       **暂存**到 data/upgrades/pending/。
    2. 点击"应用升级"后，后端不在运行进程内直接覆盖自身，而是调用
       deploy/upgrade_apply.sh 一键脚本：备份当前版本 -> 覆盖代码 ->
       离线安装依赖 -> 迁移数据库 -> 通过 systemd 重启服务。
       （若无法自动触发，页面会给出可复制的手动命令。）
    3. 升级失败可用备份一键回滚（deploy/upgrade_rollback.sh）。

这样即使升级中途失败，运行中的进程与数据也不会被破坏。
"""
import json
import os
import shutil
import subprocess
import tarfile
import time
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db, utcnow, to_cst
from app.models.user import User
from app.services.auth import require_permission, require_password_changed
from app.version import get_version

router = APIRouter(prefix="/api/admin/upgrade", tags=["平台升级"])

# 升级包上传大小上限（含离线 wheel，默认放宽到 1024MB）
MAX_PACKAGE_BYTES = 1024 * 1024 * 1024
# 允许的包后缀
ALLOWED_SUFFIXES = (".tar.gz", ".tgz")
# systemd 服务名（与 deploy 下的 microcapsule.service 保持一致）
SERVICE_NAME = os.environ.get("MICROCAPSULE_SERVICE", "microcapsule")


# ----------------------------------------------------------------
# 路径辅助
# ----------------------------------------------------------------

def _backend_dir() -> str:
    """backend/ 根目录绝对路径。"""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _upgrade_dir() -> str:
    d = settings.upgrade_dir
    os.makedirs(d, exist_ok=True)
    return d


def _pending_dir() -> str:
    d = os.path.join(_upgrade_dir(), "pending")
    os.makedirs(d, exist_ok=True)
    return d


def _staging_dir() -> str:
    d = os.path.join(_upgrade_dir(), "staging")
    os.makedirs(d, exist_ok=True)
    return d


def _backups_dir() -> str:
    d = os.path.join(_upgrade_dir(), "backups")
    os.makedirs(d, exist_ok=True)
    return d


def _pending_package() -> str:
    return os.path.join(_pending_dir(), "package.tar.gz")


def _pending_manifest() -> str:
    return os.path.join(_pending_dir(), "manifest.json")


def _apply_script() -> str:
    return os.path.join(_backend_dir(), "deploy", "upgrade_apply.sh")


def _rollback_script() -> str:
    return os.path.join(_backend_dir(), "deploy", "upgrade_rollback.sh")


def _apply_log() -> str:
    return os.path.join(_upgrade_dir(), "upgrade_apply.log")


# ----------------------------------------------------------------
# 校验
# ----------------------------------------------------------------

def _read_member_text(tf: tarfile.TarFile, name: str) -> Optional[str]:
    try:
        f = tf.extractfile(name)
        if f is None:
            return None
        return f.read().decode("utf-8", errors="replace").strip()
    except (KeyError, OSError):
        return None


def _validate_package(path: str) -> dict:
    """
    校验升级包结构，返回 {target_version, structure, entrypoint}。

    合法包需为 gzip tar，且包含平台入口 app/main.py（允许带或不带 backend/ 前缀）。
    存在路径穿越成员（绝对路径 / ..）视为非法。
    """
    if not tarfile.is_tarfile(path):
        raise HTTPException(status_code=400, detail="升级包不是合法的 tar.gz 压缩包")

    try:
        with tarfile.open(path, "r:gz") as tf:
            names = tf.getnames()

            # 安全：拒绝路径穿越
            for n in names:
                norm = n.replace("\\", "/")
                if norm.startswith("/") or ".." in norm.split("/"):
                    raise HTTPException(status_code=400, detail=f"升级包包含非法路径: {n}")

            # 判断结构：优先带 backend/ 前缀（build_dist.py 产物）
            has_prefixed_main = any(
                n.replace("\\", "/") == "backend/app/main.py" for n in names
            )
            has_flat_main = any(
                n.replace("\\", "/") == "app/main.py" for n in names
            )
            if has_prefixed_main:
                structure = "prefixed"
                version_member = "backend/VERSION"
            elif has_flat_main:
                structure = "flat"
                version_member = "VERSION"
            else:
                raise HTTPException(
                    status_code=400,
                    detail="升级包结构不正确：未找到 app/main.py（请使用 build_dist.py 生成的平台包）",
                )

            target_version = _read_member_text(tf, version_member) or "unknown"
    except HTTPException:
        raise
    except (tarfile.TarError, OSError) as e:
        raise HTTPException(status_code=400, detail=f"读取升级包失败: {e}")

    return {
        "target_version": target_version,
        "structure": structure,
    }


# ----------------------------------------------------------------
# 状态查询
# ----------------------------------------------------------------

def _load_pending() -> Optional[dict]:
    if not (os.path.exists(_pending_package()) and os.path.exists(_pending_manifest())):
        return None
    try:
        with open(_pending_manifest(), "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def _list_backups() -> list:
    out = []
    bdir = _backups_dir()
    for name in sorted(os.listdir(bdir), reverse=True):
        path = os.path.join(bdir, name)
        if not (os.path.isfile(path) and (name.endswith(".tar.gz") or name.endswith(".tgz"))):
            continue
        # 备份文件名约定：backend_<version>_<YYYYmmdd-HHMMSS>.tar.gz
        version = ""
        parts = name.replace(".tar.gz", "").replace(".tgz", "").split("_")
        if len(parts) >= 2:
            version = parts[1]
        out.append({
            "filename": name,
            "version": version,
            "size_mb": round(os.path.getsize(path) / (1024 * 1024), 2),
            "created_at": to_cst(
                datetime.fromtimestamp(os.path.getmtime(path))
            ).strftime("%Y-%m-%d %H:%M:%S"),
        })
    return out


def _systemd_available() -> bool:
    """粗略判断是否处于可用 systemd 环境。"""
    if shutil.which("systemctl") is None:
        return False
    try:
        r = subprocess.run(
            ["systemctl", "is-enabled", SERVICE_NAME],
            capture_output=True, text=True, timeout=5,
        )
        # enabled / disabled / static 均表示服务已被 systemd 识别
        return r.returncode == 0 or "disabled" in (r.stdout + r.stderr)
    except Exception:
        return False


def _manual_apply_command() -> str:
    return f"sudo BACKEND_DIR={_backend_dir()} bash {_apply_script()}"


@router.get("/info")
def upgrade_info(
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """获取当前版本、暂存的升级包信息与历史备份列表。"""
    return {
        "current_version": get_version(),
        "pending": _load_pending(),
        "backups": _list_backups(),
        "systemd": _systemd_available(),
        "service_name": SERVICE_NAME,
        "apply_command": _manual_apply_command(),
    }


# ----------------------------------------------------------------
# 上传 / 暂存
# ----------------------------------------------------------------

@router.post("/upload")
async def upload_upgrade_package(
    file: UploadFile = File(...),
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """上传并暂存新版平台升级包（.tar.gz）。"""
    filename = file.filename or ""
    if not filename.lower().endswith(ALLOWED_SUFFIXES):
        raise HTTPException(status_code=400, detail="仅支持 .tar.gz / .tgz 平台升级包")

    staging_path = os.path.join(_staging_dir(), f"upload_{int(time.time())}.tar.gz")

    # 分块写入，避免大文件占用内存
    size = 0
    try:
        with open(staging_path, "wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_PACKAGE_BYTES:
                    raise HTTPException(
                        status_code=400,
                        detail=f"升级包超过大小上限（{MAX_PACKAGE_BYTES // (1024*1024)}MB）",
                    )
                out.write(chunk)
    except HTTPException:
        _safe_remove(staging_path)
        raise
    except OSError as e:
        _safe_remove(staging_path)
        raise HTTPException(status_code=500, detail=f"保存升级包失败: {e}")

    # 结构与版本校验
    try:
        meta = _validate_package(staging_path)
    except HTTPException:
        _safe_remove(staging_path)
        raise

    current = get_version()

    # 校验通过：替换 pending 目录中的包
    _clear_pending()
    shutil.move(staging_path, _pending_package())

    manifest = {
        "filename": filename,
        "current_version": current,
        "target_version": meta["target_version"],
        "structure": meta["structure"],
        "size_mb": round(size / (1024 * 1024), 2),
        "uploaded_at": to_cst(utcnow()).strftime("%Y-%m-%d %H:%M:%S"),
        "uploaded_by": user.username,
    }
    with open(_pending_manifest(), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    return {
        "message": "升级包已上传并校验通过，可执行升级",
        "pending": manifest,
    }


@router.delete("/pending")
def cancel_pending(
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """取消已暂存但未应用的升级包。"""
    if _load_pending() is None:
        raise HTTPException(status_code=404, detail="当前没有待应用的升级包")
    _clear_pending()
    return {"message": "已取消暂存的升级包"}


# ----------------------------------------------------------------
# 应用升级
# ----------------------------------------------------------------

@router.post("/apply")
def apply_upgrade(
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """
    应用已暂存的升级包。

    优先通过 systemd 触发 deploy/upgrade_apply.sh（在独立 systemd 作用域中运行，
    以免升级脚本随服务停止而被一并杀死）。若无法自动触发，则返回可复制的手动命令。
    """
    pending = _load_pending()
    if pending is None:
        raise HTTPException(status_code=404, detail="请先上传升级包")

    script = _apply_script()
    if not os.path.exists(script):
        raise HTTPException(
            status_code=500,
            detail=f"升级脚本缺失: {script}（请确认部署包完整）",
        )

    command = _manual_apply_command()
    env = {
        **os.environ,
        "BACKEND_DIR": _backend_dir(),
        "UPGRADE_DIR": _upgrade_dir(),
        "SERVICE_NAME": SERVICE_NAME,
        "PACKAGE": _pending_package(),
    }

    # 记录应用请求时间
    pending["apply_requested_at"] = to_cst(utcnow()).strftime("%Y-%m-%d %H:%M:%S")
    try:
        with open(_pending_manifest(), "w", encoding="utf-8") as f:
            json.dump(pending, f, ensure_ascii=False, indent=2)
    except OSError:
        pass

    triggered = False
    detail_msg = ""

    # 仅在 root 且 systemd 可用时尝试自动触发（在独立 scope 中运行，避免被服务停止波及）
    if _systemd_available() and hasattr(os, "geteuid") and os.geteuid() == 0 \
            and shutil.which("systemd-run"):
        try:
            unit = f"microcapsule-upgrade-{int(time.time())}"
            subprocess.Popen(
                [
                    "systemd-run", "--scope", "--collect", f"--unit={unit}",
                    "bash", script,
                ],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            triggered = True
            detail_msg = "升级已触发，服务将在数秒后自动重启，请稍候刷新页面。"
        except Exception as e:
            detail_msg = f"自动触发失败（{e}），请手动执行升级命令。"
    else:
        detail_msg = "当前无法自动触发（需 root + systemd），请复制下方命令在服务器手动执行。"

    return {
        "message": "已请求应用升级" if triggered else "升级包已就绪，请手动执行升级命令",
        "triggered": triggered,
        "detail": detail_msg,
        "command": command,
        "log_file": _apply_log(),
        "target_version": pending.get("target_version"),
    }


@router.post("/rollback")
def rollback_upgrade(
    body: dict,
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """回滚到指定备份（body: {"filename": "backend_x.y.z_...tar.gz"}）。"""
    filename = (body or {}).get("filename", "")
    if not filename:
        raise HTTPException(status_code=400, detail="请指定要回滚的备份文件名")
    # 防止路径穿越
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="非法的备份文件名")

    backup_path = os.path.join(_backups_dir(), filename)
    if not os.path.isfile(backup_path):
        raise HTTPException(status_code=404, detail="备份文件不存在")

    script = _rollback_script()
    if not os.path.exists(script):
        raise HTTPException(status_code=500, detail=f"回滚脚本缺失: {script}")

    command = f"sudo BACKEND_DIR={_backend_dir()} BACKUP={backup_path} bash {script}"
    env = {
        **os.environ,
        "BACKEND_DIR": _backend_dir(),
        "UPGRADE_DIR": _upgrade_dir(),
        "SERVICE_NAME": SERVICE_NAME,
        "BACKUP": backup_path,
    }

    triggered = False
    detail_msg = "当前无法自动触发（需 root + systemd），请复制下方命令在服务器手动执行。"
    if _systemd_available() and hasattr(os, "geteuid") and os.geteuid() == 0 \
            and shutil.which("systemd-run"):
        try:
            unit = f"microcapsule-rollback-{int(time.time())}"
            subprocess.Popen(
                [
                    "systemd-run", "--scope", "--collect", f"--unit={unit}",
                    "bash", script,
                ],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            triggered = True
            detail_msg = "回滚已触发，服务将在数秒后自动重启，请稍候刷新页面。"
        except Exception as e:
            detail_msg = f"自动触发失败（{e}），请手动执行回滚命令。"

    return {
        "message": "已请求回滚" if triggered else "请手动执行回滚命令",
        "triggered": triggered,
        "detail": detail_msg,
        "command": command,
    }


@router.get("/apply-log")
def get_apply_log(
    lines: int = 300,
    user: User = Depends(require_permission("system_admin")),
    _auth: User = Depends(require_password_changed),
):
    """查看最近一次升级脚本的执行日志。"""
    path = _apply_log()
    if not os.path.exists(path):
        return {"content": "（暂无升级日志）", "exists": False}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            all_lines = f.readlines()
        return {
            "content": "".join(all_lines[-lines:]),
            "exists": True,
            "total_lines": len(all_lines),
        }
    except OSError as e:
        return {"content": f"读取升级日志失败: {e}", "exists": False}


# ----------------------------------------------------------------
# 内部工具
# ----------------------------------------------------------------

def _safe_remove(path: str):
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def _clear_pending():
    for p in (_pending_package(), _pending_manifest()):
        _safe_remove(p)
