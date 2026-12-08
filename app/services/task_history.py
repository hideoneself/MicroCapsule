"""Associate a scheduled native task with its process exit."""

from contextvars import ContextVar

from app.database import SessionLocal, utcnow
from app.models.operations_history import ScheduledRun

scheduled_run_id = ContextVar("scheduled_run_id", default=None)


def finish_run(db, run_id, status, detail=""):
    if run_id is None:
        return
    db.query(ScheduledRun).filter(
        ScheduledRun.id == run_id, ScheduledRun.status == "running",
    ).update({"status": status, "detail": detail, "finished_at": utcnow()}, synchronize_session=False)


def interrupt_stale_runs():
    with SessionLocal() as db:
        db.query(ScheduledRun).filter(ScheduledRun.status == "running").update(
            {"status": "interrupted", "detail": "platform_restart", "finished_at": utcnow()},
            synchronize_session=False,
        )
        db.commit()
