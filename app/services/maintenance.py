"""Periodic disk enforcement and bounded service recovery (single worker)."""
import datetime
import logging
from dataclasses import replace
from pathlib import Path
import threading
from sqlalchemy import and_, delete, or_, select
from app.config import settings
from app.database import SessionLocal, utcnow
from app.models.app import MicroApp, AppLog
from app.models.platform_log import PlatformLog
from app.models.auth_session import AuthSession
from app.models.managed_api import ManagedApiAudit
from app.models.operations_history import ScheduledRun
from app.services.performance_history import record_performance_sample
from app.services.scheduled_backup import poll_backup
from app.services.operations import directory_bytes, serialized_app
from app.services.app_presentation import public_runtime_error
from app.services.app_audit import audit_app
from app.services.app_health_monitor import HEALTH_EVENTS, app_health_monitor, probe_health
from app.services.login_security import SecurityPolicy, prune_login_security

_stop = threading.Event()
_thread = None
_last_report_cleanup_day = None
logger = logging.getLogger(__name__)


def is_running() -> bool:
    return _thread is not None and _thread.is_alive()


def _utc(value):
    current = value or utcnow()
    if current.tzinfo is None:
        return current.replace(tzinfo=datetime.timezone.utc)
    return current.astimezone(datetime.timezone.utc)


def _session_prune_condition(cutoff):
    """Eligibility repeated at DELETE time to avoid deleting newly active rows."""
    return or_(
        and_(
            AuthSession.revoked_at.is_not(None),
            AuthSession.revoked_at < cutoff,
            AuthSession.last_seen_at < cutoff,
        ),
        and_(
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at < cutoff,
        ),
    )


def _delete_auth_session_candidates(db, session_ids, cutoff):
    if not session_ids:
        return 0
    result = db.execute(
        delete(AuthSession).where(
            AuthSession.session_id.in_(session_ids),
            _session_prune_condition(cutoff),
        ).execution_options(synchronize_session=False)
    )
    return result.rowcount or 0


def prune_authentication_state(db, policy, now=None):
    """Delete one shared bounded batch of old sessions and login state."""
    current = _utc(now)
    cutoff = current - datetime.timedelta(seconds=policy.retention_seconds)
    session_ids = list(db.scalars(
        select(AuthSession.session_id)
        .where(_session_prune_condition(cutoff))
        .order_by(AuthSession.expires_at, AuthSession.session_id)
        .limit(policy.prune_batch_size)
    ))
    deleted = _delete_auth_session_candidates(db, session_ids, cutoff)
    remaining = max(0, policy.prune_batch_size - deleted)
    if remaining:
        deleted += prune_login_security(
            db, replace(policy, prune_batch_size=remaining), current
        )
    return deleted


def maintain_authentication_state(db, now=None):
    """Commit one bounded authentication cleanup, rolling back safely on error."""
    try:
        deleted = prune_authentication_state(
            db, SecurityPolicy.from_settings(settings), _utc(now)
        )
        db.commit()
        return deleted
    except Exception:
        db.rollback()
        logger.error("Authentication maintenance failed code=auth_state_prune_failed")
        return 0


@serialized_app
def maintain_app(row, db):
    from app.services.app_lifecycle import stop_app_runtime, start_app_runtime
    from app.services.sandbox import is_app_starting
    if _stop.is_set() or is_app_starting(row.app_id):
        return
    used = directory_bytes(Path(settings.apps_dir, row.app_id))
    if used > row.max_disk_mb*1048576:
        if row.status == 'running':
            stop_app_runtime(row, db)
        row.status = 'error'
        row.last_error = '应用目录超过磁盘上限；清理后手动启动'
        row.restart_count = row.restart_limit
        db.commit()
        return
    def save_health_event(event):
        db.add(AppLog(app_id=row.app_id, log_type='system', message=HEALTH_EVENTS[event]))
        db.commit()

    unhealthy = False
    if (not settings.docker_enabled and row.status == 'running'
            and app_health_monitor.configured(row) and row.port):
        unhealthy = app_health_monitor.record(
            row, probe_health(row.port, row.health_path), save_health_event,
        )
    crashed = row.status == 'error' and row.execution_mode == 'service'
    if _stop.is_set() or not (unhealthy or crashed) or row.restart_count >= row.restart_limit:
        return

    # Reserve one attempt durably before touching the process.
    row.restart_count += 1
    db.commit()
    try:
        if unhealthy:
            stop_app_runtime(row, db, preserve_for_restart=True, preserve_restart_budget=True)
        start_app_runtime(row, db)
    except Exception as error:
        db.rollback()
        logger.warning('应用恢复失败 code=%s', public_runtime_error(error))
        audit_app(0, row.app_id, 'runtime_recover', 'failure')
        if unhealthy:
            save_health_event('restart_failure')
    else:
        app_health_monitor.follow_restart(row)
        audit_app(0, row.app_id, 'runtime_recover', 'success')
        if unhealthy:
            save_health_event('restart_success')


def poll():
    global _last_report_cleanup_day
    with SessionLocal() as db:
        rows = db.query(MicroApp).filter(MicroApp.runtime_type == 'python').all()
        app_health_monitor.retain({row.app_id for row in rows if row.status in ('running', 'error')})
        for row in rows:
            if _stop.is_set():
                return
            maintain_app(row, db)
        cutoff = utcnow() - datetime.timedelta(days=settings.log_backup_days or 15)
        # Bounded deletion avoids a long SQLite write lock.
        ids = [r[0] for r in db.query(AppLog.id).filter(AppLog.created_at < cutoff).limit(1000).all()]
        if ids:
            db.query(AppLog).filter(AppLog.id.in_(ids)).delete(synchronize_session=False)
            db.commit()
        platform_log_ids = [row[0] for row in db.query(PlatformLog.id).filter(
            PlatformLog.created_at < cutoff.replace(tzinfo=None)
        ).limit(1000).all()]
        if platform_log_ids:
            db.query(PlatformLog).filter(PlatformLog.id.in_(platform_log_ids)).delete(synchronize_session=False)
            db.commit()
        audit_ids = db.query(ManagedApiAudit.id).filter(ManagedApiAudit.created_at < cutoff).limit(1000).all()
        if audit_ids:
            db.query(ManagedApiAudit).filter(
                ManagedApiAudit.id.in_([item[0] for item in audit_ids])
            ).delete(synchronize_session=False)
            db.commit()
        old_runs = db.query(ScheduledRun.id).filter(
            ScheduledRun.finished_at < cutoff
        ).limit(1000).all()
        if old_runs:
            db.query(ScheduledRun).filter(ScheduledRun.id.in_([row[0] for row in old_runs])).delete(
                synchronize_session=False,
            )
            db.commit()
        try:
            record_performance_sample(db)
        except Exception:
            db.rollback()
            logger.warning("Performance sample failed code=sample_failed")
        # Authentication cleanup owns its transaction and contains failures so
        # archive/log cleanup below continues even when the database prune fails.
        maintain_authentication_state(db)
    # Uploaded archives are transient; never remove application data or backups.
    cutoff_time = (datetime.datetime.now()-datetime.timedelta(days=7)).timestamp()
    for path in Path(settings.uploads_dir).glob('*.zip'):
        if not path.is_symlink() and path.is_file() and path.stat().st_mtime < cutoff_time:
            path.unlink(missing_ok=True)
    from app.main import _cleanup_old_logs
    _cleanup_old_logs()
    poll_backup()
    today = datetime.datetime.now().date()
    if _last_report_cleanup_day != today:
        from app.api.reports import prune_reports
        prune_reports()
        _last_report_cleanup_day = today


def _loop():
    while not _stop.wait(30):
        try: poll()
        except Exception: logger.error('Maintenance failed code=runtime_operation_failed')


def start():
    global _thread
    if _thread and _thread.is_alive(): return
    _stop.clear()
    _thread = threading.Thread(target=_loop, daemon=True, name='app-maintenance')
    _thread.start()


def stop():
    _stop.set()
    if _thread: _thread.join(timeout=2)
