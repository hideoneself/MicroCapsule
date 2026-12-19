import datetime
import logging
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.models.platform_log import PlatformLog
from app.services.database_logs import DatabaseLogHandler, log_summary, recent_log_lines
from tools import import_platform_logs


def test_platform_and_audit_records_are_queryable(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'logs.db'}")
    PlatformLog.__table__.create(engine)
    root = logging.getLogger("test.platform.database")
    audit = logging.getLogger("test.audit.database")
    old_audit_level = audit.level
    audit.setLevel(logging.INFO)
    root.propagate = False
    audit.propagate = False
    platform_handler = DatabaseLogHandler("platform", db_engine=engine)
    platform_handler.setFormatter(logging.Formatter("[%(asctime)s] %(levelname)s %(name)s: %(message)s"))
    audit_handler = DatabaseLogHandler("audit", db_engine=engine)
    audit_handler.setFormatter(logging.Formatter("[%(asctime)s] AUDIT %(message)s"))
    root.addHandler(platform_handler)
    audit.addHandler(audit_handler)
    try:
        root.warning("service started")
        audit.info("user=admin ip=10.10.10.12 action=login result=success role=admin")
    finally:
        root.removeHandler(platform_handler)
        audit.removeHandler(audit_handler)
        audit.setLevel(old_audit_level)

    with Session(engine) as db:
        assert "service started" in log_summary(db, "platform", 10)["content"]
        assert "action=login" in log_summary(db, "audit", 10)["content"]
        assert len(recent_log_lines(db, "audit", 10)) == 1
        assert len(db.scalars(select(PlatformLog)).all()) == 2


def test_file_import_is_idempotent(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'logs.db'}")
    PlatformLog.__table__.create(engine)
    monkeypatch.setattr(import_platform_logs, "engine", engine)
    directory = tmp_path / "snapshot"
    directory.mkdir()
    today = datetime.date.today().isoformat()
    (directory / f"platform.{today}.log").write_text(
        f"[{today} 10:00:00,000] INFO microcapsule: started\n"
    )
    (directory / f"audit.{today}.log").write_text(
        f"[{today} 10:00:01,000] AUDIT user=admin ip=10.10.10.12 action=login result=success role=admin\n"
    )
    assert import_platform_logs.import_logs(directory) == 2
    assert import_platform_logs.import_logs(directory) == 2
    with Session(engine) as db:
        rows = db.scalars(select(PlatformLog)).all()
        assert len(rows) == 2
        assert {row.kind for row in rows} == {"platform", "audit"}
        assert all(row.source_file and row.source_line == 1 for row in rows)
