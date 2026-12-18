"""Scheduled online SQLite snapshots and isolated restore checks."""

from contextlib import closing
import datetime
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
from threading import Lock, Thread

from app.config import settings
from app.database import to_cst, utcnow
from app.services.upgrades import backup_database

logger = logging.getLogger(__name__)
_lock = Lock()
_last_started = None
_worker = None
_FILENAME = re.compile(r"platform-(\d{4}-\d{2}-\d{2})\.sqlite3")


def _directory():
    path = Path(settings.data_dir) / "scheduled-backups"
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if path.is_symlink() or not path.is_dir() or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise OSError("unsafe backup path")
    return path


def backup_status():
    path = Path(settings.data_dir) / "scheduled-backups" / "last-result.json"
    try:
        if path.is_symlink() or not path.is_file():
            return {}
        with path.open(encoding="utf-8") as stream:
            value = json.loads(stream.read(1024))
        if isinstance(value, dict) and value.get("state") in {"verified", "failed"}:
            return {"state": value["state"], "day": str(value.get("day", ""))[:10]}
    except (OSError, ValueError):
        pass
    return {}


def create_verified_backup(directory, connection, day, retention_days):
    if connection == "postgresql+psycopg:///microcapsule":
        with tempfile.TemporaryDirectory(dir=directory) as temporary:
            snapshot = Path(temporary) / "snapshot.dump"
            backup_database(connection, snapshot)
            os.replace(snapshot, directory / f"platform-{day}.dump")
        cutoff = day - datetime.timedelta(days=retention_days - 1)
        for entry in directory.glob("platform-*.dump"):
            match = re.fullmatch(r"platform-(\d{4}-\d{2}-\d{2})\.dump", entry.name)
            if match and match[1] < cutoff.isoformat() and not entry.is_symlink():
                entry.unlink()
        return
    archive = directory / f"platform-{day}.sqlite3"
    with tempfile.TemporaryDirectory(prefix=".backup-", dir=directory) as temporary:
        snapshot = Path(temporary) / "snapshot.sqlite3"
        restored = Path(temporary) / "restored.sqlite3"
        backup_database(connection, snapshot)
        shutil.copyfile(snapshot, restored)
        with closing(sqlite3.connect(restored)) as database:
            check = database.execute("PRAGMA integrity_check").fetchone()
            present = database.execute("SELECT name FROM sqlite_master WHERE name='users'").fetchone()
            if check != ("ok",) or present is None:
                raise ValueError("restore verification failed")
        os.replace(snapshot, archive)
    cutoff = day - datetime.timedelta(days=retention_days - 1)
    for entry in directory.iterdir():
        match = _FILENAME.fullmatch(entry.name)
        if match and match[1] < cutoff.isoformat() and entry.is_file() and not entry.is_symlink():
            entry.unlink()


def _execute(day, connection, retention_days):
    directory = None
    result = "failed"
    try:
        directory = _directory()
        create_verified_backup(directory, connection, day, retention_days)
        result = "verified"
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, sqlite3.Error):
        logger.warning("Scheduled database snapshot failed code=backup_failed")
    finally:
        if directory:
            try:
                with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False, encoding="utf-8") as output:
                    json.dump({"state": result, "day": day.isoformat()}, output)
                    name = output.name
                os.replace(name, directory / "last-result.json")
            except OSError:
                logger.warning("Scheduled database snapshot status write failed")


def poll_backup():
    global _last_started, _worker
    if not settings.scheduled_backup_enabled:
        return
    now = to_cst(utcnow())
    if now.hour < settings.scheduled_backup_hour:
        return
    day = now.date()
    with _lock:
        if _worker is not None and _worker.is_alive():
            return
        if _last_started == day or backup_status().get("day") == day.isoformat():
            return
        _last_started = day
        _worker = Thread(
            target=_execute, args=(day, settings.database_connection, settings.backup_retention_days),
            daemon=True, name="sqlite-backup",
        )
        _worker.start()
