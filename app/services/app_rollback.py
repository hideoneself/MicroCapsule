"""Retain and restore one previous native Python application directory."""

import json
import logging
import os
from pathlib import Path
import re
import shutil
import tempfile
import uuid

from fastapi import HTTPException

from app.config import settings
from app.database import utcnow
from app.services.operations import app_operation_lock

logger = logging.getLogger(__name__)

_FIELDS = (
    "name", "version", "description", "execution_mode", "network_mode", "health_path",
    "restart_limit", "max_disk_mb", "max_memory_mb", "max_cpu_time_s", "web_ui", "report_enabled",
)


def rollback_metadata(app):
    return {**{key: getattr(app, key) for key in _FIELDS}, "created": app.created_at.isoformat()}


def _manifest(root, app):
    return root / f".rollback-{app.id}.json"


def _load(root, app):
    path = _manifest(root, app)
    try:
        if path.is_symlink() or not path.is_file():
            return None
        with path.open(encoding="utf-8") as stream:
            saved = json.loads(stream.read(65536))
        folder = saved["folder"]
        if (not re.fullmatch(re.escape(app.app_id) + r"\.old[0-9a-f]{32}", folder)
                or saved["metadata"]["created"] != app.created_at.isoformat()
                or (root / folder).is_symlink() or not (root / folder).is_dir()):
            return None
        if "web_ui" not in saved["metadata"]:
            saved["metadata"]["web_ui"] = saved["metadata"]["execution_mode"] == "service"
        if "report_enabled" not in saved["metadata"]:
            saved["metadata"]["report_enabled"] = False
        if set(saved["metadata"]) != {*_FIELDS, "created"}:
            return None
        return saved
    except (OSError, ValueError, KeyError, TypeError):
        return None


def retain_previous(root, app, directory, metadata):
    former = _load(root, app)
    manifest = _manifest(root, app)
    with tempfile.NamedTemporaryFile(mode="w", dir=root, encoding="utf-8", delete=False) as output:
        temporary = Path(output.name)
        json.dump({"folder": directory.name, "metadata": metadata}, output)
        output.flush()
        os.fsync(output.fileno())
    try:
        os.replace(temporary, manifest)
    finally:
        temporary.unlink(missing_ok=True)
    if former and former["folder"] != directory.name:
        shutil.rmtree(root / former["folder"], ignore_errors=True)


def previous_app_version(app):
    from app.services.app_upload import _application_root

    if settings.docker_enabled or app.runtime_type != "python":
        return None
    root = _application_root(settings.apps_dir, settings.project_root)
    snapshot = _load(root, app)
    return snapshot["metadata"]["version"] if snapshot else None


def restore_previous_app(app, db):
    from app.services.app_upload import _application_root

    with app_operation_lock(app.app_id):
        db.refresh(app)
        if settings.docker_enabled or app.runtime_type != "python" or app.status != "stopped":
            raise HTTPException(409, "请先停止本机 Python 微应用再回滚")
        root = _application_root(settings.apps_dir, settings.project_root)
        previous = _load(root, app)
        if previous is None:
            raise HTTPException(404, "没有可回滚的上一版")
        final = root / app.app_id
        if final.is_symlink() or not final.is_dir():
            raise HTTPException(409, "应用目录无效")
        older = root / previous["folder"]
        displaced = root / f"{app.app_id}.old{uuid.uuid4().hex}"
        outgoing = rollback_metadata(app)
        os.replace(final, displaced)
        replaced = False
        try:
            os.replace(older, final)
            replaced = True
            for key in _FIELDS:
                setattr(app, key, previous["metadata"][key])
            app.restart_count = 0
            app.last_error = ""
            app.updated_at = utcnow()
            db.commit()
        except Exception:
            db.rollback()
            if replaced:
                os.replace(final, older)
            os.replace(displaced, final)
            raise
        try:
            retain_previous(root, app, displaced, outgoing)
        except OSError:
            logger.warning("Could not publish reverse app snapshot")
        return app.version
