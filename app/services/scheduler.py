"""
定时任务调度服务

后台轮询检查 ScheduledTask 表中到期的任务，自动启动对应的微应用。
"""
import logging
import threading
import time
import datetime

from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.database import engine, utcnow, to_cst
from app.models.app import MicroApp
from app.models.task import ScheduledTask
from app.services.sandbox import run_app_in_sandbox, SandboxError, MicroAppSandbox
from app.services.log_manager import cleanup_old_logs

logger = logging.getLogger("microcapsule.scheduler")

_scheduler_thread: threading.Thread | None = None
_stop_event = threading.Event()
# 记录最近一次执行日志清理的日期，确保每个自然日仅清理一次
_last_log_cleanup_date: datetime.date | None = None


def _maybe_cleanup_logs():
    """每个自然日执行一次过期日志清理（删除超过保留天数的日志文件）。"""
    global _last_log_cleanup_date
    today = to_cst(utcnow()).date()
    if _last_log_cleanup_date == today:
        return
    _last_log_cleanup_date = today
    try:
        removed = cleanup_old_logs(settings.logs_dir, settings.log_retention_days)
        if removed:
            logger.info(
                f"日志清理：删除 {len(removed)} 个过期日志文件（保留 {settings.log_retention_days} 天）"
            )
        else:
            logger.info("日志清理：无过期日志需要删除")
    except Exception as e:
        logger.error(f"日志清理失败: {e}")


def _match_cron(current: datetime.datetime, minute: str, hour: str, dow: str) -> bool:
    """检查当前时间是否匹配 cron 表达式"""
    # 分钟匹配
    if minute != "*":
        try:
            if int(current.minute) != int(minute):
                return False
        except ValueError:
            return False

    # 小时匹配
    if hour != "*":
        try:
            if int(current.hour) != int(hour):
                return False
        except ValueError:
            return False

    # 星期匹配
    if dow != "*":
        current_dow = current.weekday()  # 0=Monday
        if "," in dow:
            dows = [int(d.strip()) for d in dow.split(",") if d.strip().isdigit()]
            if current_dow not in dows:
                return False
        elif "-" in dow:
            parts = dow.split("-")
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                if not (int(parts[0]) <= current_dow <= int(parts[1])):
                    return False
        else:
            try:
                if current_dow != int(dow):
                    return False
            except ValueError:
                return False

    return True


def _poll_once():
    """单次轮询：检查所有启用的定时任务，到期的就启动应用"""
    Session = sessionmaker(bind=engine)
    db = Session()
    now = to_cst(utcnow())  # 使用中国标准时间 (UTC+8) 匹配 cron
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

                    if app.status == "running":
                        logger.info(f"定时任务 {task.id}: 应用 {task.app_id} 已在运行，跳过")
                        continue

                    logger.info(f"定时任务 {task.id}: 启动应用 {task.app_id}")
                    pid = run_app_in_sandbox(app, db)
                    task.last_run_at = now
                    db.commit()
                    logger.info(f"定时任务 {task.id}: 应用 {task.app_id} 已启动 PID={pid}")
            except Exception as e:
                logger.error(f"定时任务 {task.id} 执行失败: {e}")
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
            logger.error(f"调度轮询异常: {e}")
        # 顺带执行每日过期日志清理（内部保证每天仅清理一次）
        try:
            _maybe_cleanup_logs()
        except Exception as e:
            logger.error(f"日志清理调度异常: {e}")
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
