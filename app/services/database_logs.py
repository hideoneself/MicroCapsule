"""Store platform and audit log records in the configured platform database."""

import datetime
import logging
import threading

from app.database import engine
from app.log_utils import local_day_utc_bounds
from app.models.platform_log import PlatformLog


class DatabaseLogHandler(logging.Handler):
    def __init__(self, kind: str, *, db_engine=None):
        super().__init__()
        if kind not in {"platform", "audit"}:
            raise ValueError("unsupported log kind")
        self.kind = kind
        self.db_engine = db_engine if db_engine is not None else engine
        self._emitting = threading.local()

    def emit(self, record: logging.LogRecord):
        if getattr(self._emitting, "active", False):
            return
        self._emitting.active = True
        try:
            created_at = datetime.datetime.fromtimestamp(record.created, datetime.timezone.utc).replace(tzinfo=None)
            with self.db_engine.begin() as connection:
                connection.execute(PlatformLog.__table__.insert().values(
                    kind=self.kind,
                    level=record.levelname,
                    logger_name=record.name[:128],
                    message=self.format(record),
                    created_at=created_at,
                ))
        except Exception:
            # Existing file handlers remain the recovery copy when the database is unavailable.
            self.handleError(record)
        finally:
            self._emitting.active = False


def install_database_handlers():
    root = logging.getLogger()
    audit = logging.getLogger("microcapsule.audit")
    if not any(isinstance(handler, DatabaseLogHandler) and handler.kind == "platform" for handler in root.handlers):
        handler = DatabaseLogHandler("platform")
        handler.setFormatter(logging.Formatter("[%(asctime)s] %(levelname)s %(name)s: %(message)s"))
        root.addHandler(handler)
    if not any(isinstance(handler, DatabaseLogHandler) and handler.kind == "audit" for handler in audit.handlers):
        handler = DatabaseLogHandler("audit")
        handler.setFormatter(logging.Formatter("[%(asctime)s] AUDIT %(message)s"))
        audit.addHandler(handler)


def log_summary(db, kind: str, limit: int, include_history: bool = False):
    query = db.query(PlatformLog).filter(PlatformLog.kind == kind)
    if not include_history:
        start, end = local_day_utc_bounds()
        query = query.filter(
            PlatformLog.created_at >= start.replace(tzinfo=None),
            PlatformLog.created_at < end.replace(tzinfo=None),
        )
    count = query.count()
    rows = query.order_by(PlatformLog.id.desc()).limit(limit).all()
    lines = [row.message for row in reversed(rows)]
    return {"content": "\n".join(lines), "total_lines": count, "shown_lines": len(lines)}


def recent_log_lines(db, kind: str, limit: int, include_history: bool = False):
    query = db.query(PlatformLog).filter(PlatformLog.kind == kind)
    if not include_history:
        start, end = local_day_utc_bounds()
        query = query.filter(
            PlatformLog.created_at >= start.replace(tzinfo=None),
            PlatformLog.created_at < end.replace(tzinfo=None),
        )
    return [row.message for row in query.order_by(PlatformLog.id.desc()).limit(limit).all()]
