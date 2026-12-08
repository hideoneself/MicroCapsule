"""
定时任务调度服务

后台轮询检查 ScheduledTask 表中到期的任务，自动启动对应的微应用。
"""
from __future__ import annotations

import logging
import threading
import time
import datetime

from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.database import engine, utcnow, to_cst
from app.models.operations_history import ScheduledRun
from app.services.task_history import finish_run, scheduled_run_id
from app.models.app import MicroApp
from app.models.task import ScheduledTask
from app.services.sandbox import is_app_starting
from app.services.app_lifecycle import start_app_runtime
from app.services.app_presentation import public_runtime_error
from app.services.app_audit import audit_app

logger = logging.getLogger("microcapsule.scheduler")

_scheduler_thread: threading.Thread | None = None


def is_running() -> bool:
    return _scheduler_thread is not None and _scheduler_thread.is_alive()
_stop_event = threading.Event()


def _field_matches(field: str, value: int, low: int, high: int) -> bool:
    """匹配 cron 字段（支持 *、逗号列表、连字符区间）"""
    field = (field or "").strip()
    if field == "*":
        return True
    for part in field.split(","):
        part = part.strip()
        if "-" in part:
            a, _, b = part.partition("-")
            try:
                lo, hi = int(a), int(b)
            except ValueError:
                continue
            if lo <= value <= hi:
                return True
        elif part.isdigit() and low <= int(part) <= high:
            if int(part) == value:
                return True
    return False


def _match_cron(current: datetime.datetime, minute: str, hour: str, dow: str) -> bool:
    """检查当前时间是否匹配 cron 表达式"""
    if not _field_matches(minute, current.minute, 0, 59):
        return False
    if not _field_matches(hour, current.hour, 0, 23):
        return False
    # 星期：Python weekday() 0=Monday..6=Sunday
    return _field_matches(dow, current.weekday(), 0, 6)


def _poll_once():
    """单次轮询：检查所有启用的定时任务，到期的就启动应用"""
    Session = sessionmaker(bind=engine)
    db = Session()
    now_utc = utcnow()
    now = to_cst(now_utc)  # cron 使用 CST，数据库时间统一存 UTC
    minute_start = now_utc.replace(second=0, microsecond=0, tzinfo=None)
    try:
        tasks = db.query(ScheduledTask).filter(ScheduledTask.enabled == True).all()  # noqa: E712
        for task in tasks:
            try:
                if _match_cron(now, task.cron_minute, task.cron_hour, task.cron_day_of_week):
                    # 检查应用是否已存在
                    app = db.query(MicroApp).filter(MicroApp.app_id == task.app_id).first()
                    if not app:
                        logger.warning(f"定时任务 {task.id}: 应用 {task.app_id} 不存在，跳过")
                        continue

                    if app.status != "stopped":
                        logger.info(
                            f"定时任务 {task.id}: 应用 {task.app_id} 状态为 "
                            f"{app.status}，跳过"
                        )
                        continue
                    if is_app_starting(app.app_id):
                        logger.info(
                            f"定时任务 {task.id}: 应用 {task.app_id} 正在启动中，跳过"
                        )
                        continue

                    # Persist the slot before starting. Short jobs, process
                    # restarts and a second poll in this minute cannot rerun it.
                    claimed = db.query(ScheduledTask).filter(
                        ScheduledTask.id == task.id,
                        ScheduledTask.enabled == True,  # noqa: E712
                        (ScheduledTask.last_scheduled_at.is_(None))
                        | (ScheduledTask.last_scheduled_at < minute_start),
                    ).update({ScheduledTask.last_scheduled_at: minute_start},
                             synchronize_session=False)
                    if not claimed:
                        db.rollback()
                        continue

                    app_id = task.app_id
                    run = ScheduledRun(task_id=task.id, started_at=utcnow(), status="running", detail="")
                    db.add(run)
                    db.flush()
                    run_id = run.id
                    native_task = not settings.docker_enabled and app.runtime_type == "python" and app.execution_mode == "task"
                    db.commit()
                    token = scheduled_run_id.set(run_id if native_task else None)
                    try:
                        start_app_runtime(app, db)
                        task.last_run_at = utcnow()
                        if not native_task:
                            finish_run(db, run_id, "started")
                        db.commit()
                        audit_app(0, app_id, 'start', 'success')
                    except Exception as error:
                        db.rollback()
                        finish_run(db, run_id, "failed", public_runtime_error(error))
                        db.commit()
                        logger.error("定时应用启动失败 code=%s", public_runtime_error(error))
                        audit_app(0, app_id, 'start', 'failure')
                    finally:
                        scheduled_run_id.reset(token)
            except Exception as e:
                logger.error("定时任务执行失败 code=%s", public_runtime_error(e))
                db.rollback()
    finally:
        db.close()


def _scheduler_loop():
    """后台调度循环"""
    logger.info("定时任务调度器已启动")
    while not _stop_event.is_set():
        try:
            _poll_once()
        except Exception as e:
            logger.error("调度轮询失败 code=%s", public_runtime_error(e))
        # 每 30 秒检查一次
        _stop_event.wait(timeout=30)
    logger.info("定时任务调度器已停止")


def start_scheduler():
    """启动后台调度线程"""
    global _scheduler_thread
    if _scheduler_thread and _scheduler_thread.is_alive():
        logger.warning("调度器已在运行")
        return

    _stop_event.clear()
    _scheduler_thread = threading.Thread(
        target=_scheduler_loop,
        name="scheduler",
        daemon=True,
    )
    _scheduler_thread.start()


def stop_scheduler():
    """停止后台调度线程"""
    _stop_event.set()
    if _scheduler_thread:
        _scheduler_thread.join(timeout=5)
