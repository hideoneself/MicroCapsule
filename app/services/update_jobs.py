"""Durable, unprivileged hand-off protocol for the root release updater."""

from __future__ import annotations

import datetime
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from app.services.release_signing import canonical_manifest_bytes
from app.services.release_trust import VerifiedRelease


DEFAULT_JOB_ROOT = Path("/var/lib/microcapsule-updater/jobs")
MAX_ARCHIVE_BYTES = 1024 * 1024 * 1024
TASK_ID_RE = re.compile(r"[0-9a-f]{32}\Z")
VERSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,31}\Z")
PHASE_RE = re.compile(r"[a-z][a-z0-9_]{0,39}\Z")
TERMINAL_PHASES = {
    "succeeded", "failed", "rolled_back", "manual_database_recovery_required", "canceled",
}
STATUS_FIELDS = {
    "task_id", "phase", "updated_at", "result", "message", "started_at", "finished_at",
}


class JobStateError(RuntimeError):
    pass


class ActiveUpdateJobError(JobStateError):
    pass


@dataclass(frozen=True)
class PreparedUpdateJob:
    task_id: str
    root: Path
    job_dir: Path
    request_path: Path
    archive_path: Path
    status_path: Path
    ready_path: Path


def _utc_iso(value: datetime.datetime | None = None) -> str:
    current = value or datetime.datetime.now(datetime.timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=datetime.timezone.utc)
    return current.astimezone(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def _validate_root(root: Path) -> tuple[Path, int]:
    root = Path(root)
    if not root.is_absolute():
        raise JobStateError("invalid update job root")
    current = Path(root.anchor)
    try:
        for part in root.parts[1:]:
            current = current / part
            info = current.lstat()
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                raise JobStateError("unsafe update job root")
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(root, flags)
        opened = os.fstat(descriptor)
        listed = root.lstat()
        if (opened.st_dev, opened.st_ino) != (listed.st_dev, listed.st_ino):
            os.close(descriptor)
            raise JobStateError("update job root changed")
    except JobStateError:
        raise
    except OSError as exc:
        raise JobStateError("update job root unavailable") from exc
    return root, descriptor


def _job_paths(root: Path, task_id: str) -> PreparedUpdateJob:
    if not isinstance(task_id, str) or TASK_ID_RE.fullmatch(task_id) is None:
        raise JobStateError("invalid update task id")
    job = root / task_id
    return PreparedUpdateJob(
        task_id, root, job, job / "request.json", job / "release.pkg",
        job / "status.json", job / ".ready",
    )


def _fsync_dir(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _atomic_bytes(path: Path, payload: bytes, mode: int) -> None:
    temporary = path.parent / ("." + path.name + "." + secrets.token_hex(8) + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(descriptor, "wb", closefd=True) as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
        os.chmod(temporary, mode, follow_symlinks=False)
        os.replace(temporary, path)
        _fsync_dir(path.parent)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _open_regular(path: Path, limit: int) -> tuple[int, int]:
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > limit:
            raise JobStateError("unsafe update job file")
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            after = os.fstat(descriptor)
            if (after.st_dev, after.st_ino, after.st_mode, after.st_nlink, after.st_size) != (
                before.st_dev, before.st_ino, before.st_mode, before.st_nlink, before.st_size
            ):
                raise JobStateError("update job file changed")
        except Exception:
            os.close(descriptor)
            raise
    except JobStateError:
        raise
    except OSError as exc:
        raise JobStateError("update job file unavailable") from exc
    return descriptor, before.st_size


def _read_regular(path: Path, limit: int) -> bytes:
    descriptor, expected_size = _open_regular(path, limit)
    try:
        payload = os.read(descriptor, limit + 1)
    finally:
        os.close(descriptor)
    if len(payload) > limit:
        raise JobStateError("update job file too large")
    if len(payload) != expected_size:
        raise JobStateError("update job file changed")
    return payload


def _strict_object(payload: bytes) -> dict:
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise JobStateError("duplicate update status field")
            result[key] = value
        return result
    try:
        value = json.loads(payload.decode("utf-8"), object_pairs_hook=pairs)
    except JobStateError:
        raise
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise JobStateError("invalid update status") from exc
    if not isinstance(value, dict):
        raise JobStateError("invalid update status")
    return value


def _validate_status(value: Mapping[str, object], task_id: str) -> dict:
    if set(value) != STATUS_FIELDS or value.get("task_id") != task_id:
        raise JobStateError("invalid update status")
    phase = value.get("phase")
    if not isinstance(phase, str) or PHASE_RE.fullmatch(phase) is None:
        raise JobStateError("invalid update status")
    message = value.get("message")
    if not isinstance(message, str) or len(message) > 256 or any(ord(char) < 32 for char in message):
        raise JobStateError("invalid update status")
    result = value.get("result")
    if result is not None and (not isinstance(result, str) or len(result) > 64):
        raise JobStateError("invalid update status")
    for name in ("updated_at", "started_at", "finished_at"):
        item = value.get(name)
        if item is not None and (not isinstance(item, str) or len(item) > 40):
            raise JobStateError("invalid update status")
    return dict(value)


def read_job_status(task_id: str, *, root: Path = DEFAULT_JOB_ROOT) -> dict:
    safe_root, descriptor = _validate_root(root)
    try:
        paths = _job_paths(safe_root, task_id)
        info = paths.job_dir.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise JobStateError("unsafe update job")
        return _validate_status(_strict_object(_read_regular(paths.status_path, 16 * 1024)), task_id)
    except JobStateError:
        raise
    except OSError as exc:
        raise JobStateError("update job unavailable") from exc
    finally:
        os.close(descriptor)


def list_job_statuses(*, root: Path = DEFAULT_JOB_ROOT) -> list[dict]:
    safe_root, descriptor = _validate_root(root)
    try:
        statuses = []
        for entry in sorted(safe_root.iterdir(), key=lambda item: item.name):
            if TASK_ID_RE.fullmatch(entry.name) is None:
                continue
            statuses.append(read_job_status(entry.name, root=safe_root))
        return statuses
    finally:
        os.close(descriptor)


def _has_active_job(root: Path) -> bool:
    for status in list_job_statuses(root=root):
        if status["phase"] not in TERMINAL_PHASES:
            return True
    return False


def _copy_archive(source: Path, target: Path) -> tuple[int, str]:
    source_fd, source_size = _open_regular(source, MAX_ARCHIVE_BYTES)
    try:
        target_fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        digest = hashlib.sha256(); size = 0
        try:
            while True:
                block = os.read(source_fd, 1024 * 1024)
                if not block:
                    break
                if size + len(block) > source_size:
                    raise JobStateError("release archive changed")
                view = memoryview(block)
                while view:
                    written = os.write(target_fd, view)
                    if written <= 0:
                        raise JobStateError("cannot copy release archive")
                    view = view[written:]
                digest.update(block); size += len(block)
            os.fsync(target_fd)
        finally:
            os.close(target_fd)
        if size != source_size:
            raise JobStateError("release archive changed")
        os.chmod(target, 0o440, follow_symlinks=False)
        return size, digest.hexdigest()
    except JobStateError:
        raise
    except OSError as exc:
        raise JobStateError("cannot copy release archive") from exc
    finally:
        os.close(source_fd)


def _remove_unready(paths: PreparedUpdateJob) -> None:
    if paths.ready_path.exists():
        raise JobStateError("published update job cannot be removed by platform")
    if not paths.job_dir.exists():
        return
    allowed = {"request.json", "release.pkg", "status.json"}
    for entry in paths.job_dir.iterdir():
        info = entry.lstat()
        if entry.name not in allowed or not stat.S_ISREG(info.st_mode):
            raise JobStateError("unsafe unready update job")
    for name in allowed:
        try:
            (paths.job_dir / name).unlink()
        except FileNotFoundError:
            pass
    paths.job_dir.rmdir()
    _fsync_dir(paths.root)


def prepare_update_job(
    archive: Path,
    verified: VerifiedRelease,
    *,
    upgrade_id: int,
    version: str,
    description: str,
    uploaded_by: int,
    root: Path = DEFAULT_JOB_ROOT,
    now: datetime.datetime | None = None,
) -> PreparedUpdateJob:
    if not isinstance(version, str) or VERSION_RE.fullmatch(version) is None or version != verified.version:
        raise ValueError("invalid release version")
    if not isinstance(description, str) or len(description) > 256 or any(ord(char) < 32 for char in description):
        raise ValueError("invalid release description")
    if not isinstance(upgrade_id, int) or upgrade_id < 1 or not isinstance(uploaded_by, int) or uploaded_by < 1:
        raise ValueError("invalid update job identity")
    safe_root, descriptor = _validate_root(root)
    fcntl.flock(descriptor, fcntl.LOCK_EX)
    paths = None
    try:
        if _has_active_job(safe_root):
            raise ActiveUpdateJobError("an update job is already active")
        for _attempt in range(16):
            task_id = secrets.token_hex(16)
            paths = _job_paths(safe_root, task_id)
            try:
                os.mkdir(paths.job_dir, 0o750)
                break
            except FileExistsError:
                paths = None
        if paths is None:
            raise JobStateError("cannot allocate update task id")
        try:
            size, digest = _copy_archive(Path(archive), paths.archive_path)
            created_at = _utc_iso(now)
            request = {
                "archive_name": "release.pkg", "archive_sha256": digest, "archive_size": size,
                "commit": verified.commit, "created_at": created_at, "description": description,
                "key_id": verified.key_id, "migration_head": verified.migration_head,
                "task_id": paths.task_id, "upgrade_id": upgrade_id, "uploaded_by": uploaded_by,
                "version": version,
            }
            _atomic_bytes(paths.request_path, canonical_manifest_bytes(request), 0o440)
            status = {
                "task_id": paths.task_id, "phase": "queued", "updated_at": created_at,
                "result": None, "message": "升级任务已排队", "started_at": None, "finished_at": None,
            }
            _atomic_bytes(paths.status_path, canonical_manifest_bytes(status), 0o440)
            _fsync_dir(paths.job_dir); _fsync_dir(safe_root)
            return paths
        except Exception:
            _remove_unready(paths)
            raise
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def publish_update_job(job: PreparedUpdateJob) -> None:
    safe_root, descriptor = _validate_root(job.root)
    fcntl.flock(descriptor, fcntl.LOCK_EX)
    marker_created = False
    try:
        paths = _job_paths(safe_root, job.task_id)
        if paths.job_dir != job.job_dir:
            raise JobStateError("update job path mismatch")
        if paths.ready_path.exists():
            raise JobStateError("update job is already published")
        _read_regular(paths.request_path, 16 * 1024)
        _read_regular(paths.status_path, 16 * 1024)
        archive_descriptor, _archive_size = _open_regular(paths.archive_path, MAX_ARCHIVE_BYTES)
        os.close(archive_descriptor)
        descriptor_ready = os.open(
            paths.ready_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o440,
        )
        marker_created = True
        try:
            os.fsync(descriptor_ready)
        finally:
            os.close(descriptor_ready)
        _fsync_dir(paths.job_dir); _fsync_dir(safe_root)
    except OSError as exc:
        if marker_created:
            try:
                paths.ready_path.unlink()
                _fsync_dir(paths.job_dir)
                _fsync_dir(safe_root)
            except OSError:
                pass
        raise JobStateError("cannot publish update job") from exc
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def abort_unready_job(job: PreparedUpdateJob) -> None:
    safe_root, descriptor = _validate_root(job.root)
    fcntl.flock(descriptor, fcntl.LOCK_EX)
    try:
        paths = _job_paths(safe_root, job.task_id)
        if paths.job_dir != job.job_dir:
            raise JobStateError("update job path mismatch")
        _remove_unready(paths)
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)
