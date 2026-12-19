"""Import a quiesced copy of platform/audit files into platform_logs.

Run as the platform service user from the installed release directory. Re-running
the import is safe because each source file and line has a unique key.
"""

import argparse
import datetime
import os
import re
from pathlib import Path

from app.config import settings
from app.database import engine
from app.log_utils import dated_log_files
from app.models.platform_log import PlatformLog

STAMP = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})\]")
PLATFORM = re.compile(r"^\[[^]]+\] (DEBUG|INFO|WARNING|ERROR|CRITICAL) ([^:]{1,128}):")


def _insert(batch):
    if not batch:
        return
    if engine.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    elif engine.dialect.name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        raise RuntimeError("Unsupported database for log import")
    with engine.begin() as connection:
        connection.execute(insert(PlatformLog).values(batch).on_conflict_do_nothing(
            index_elements=["source_file", "source_line"]
        ))


def import_logs(directory: Path):
    if not directory.is_dir() or directory.is_symlink():
        raise ValueError("Log snapshot must be a regular directory")
    cutoff = datetime.datetime.now().timestamp() - settings.log_backup_days * 86400
    scanned = 0
    for kind in ("platform", "audit"):
        for filename, path in dated_log_files(str(directory), kind, include_history=True):
            if os.path.getmtime(path) < cutoff:
                continue
            last_time = datetime.datetime.fromtimestamp(os.path.getmtime(path), datetime.timezone.utc).replace(tzinfo=None)
            batch = []
            with open(path, encoding="utf-8", errors="replace") as stream:
                for line_number, line in enumerate(stream, 1):
                    message = line.rstrip("\r\n")
                    stamp = STAMP.match(message)
                    if stamp:
                        local_time = datetime.datetime.strptime(stamp.group(1), "%Y-%m-%d %H:%M:%S,%f")
                        last_time = local_time.astimezone(datetime.timezone.utc).replace(tzinfo=None)
                    parsed = PLATFORM.match(message) if kind == "platform" else None
                    batch.append({
                        "kind": kind,
                        "level": parsed.group(1) if parsed else "INFO",
                        "logger_name": parsed.group(2) if parsed else ("microcapsule.audit" if kind == "audit" else "microcapsule.legacy"),
                        "message": message,
                        "created_at": last_time,
                        "source_file": filename,
                        "source_line": line_number,
                    })
                    scanned += 1
                    if len(batch) == 500:
                        _insert(batch)
                        batch.clear()
            _insert(batch)
    return scanned


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    print(f"Scanned {import_logs(args.directory)} file log lines")
