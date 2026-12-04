"""Privileged, durable release transaction over immutable release directories."""

from __future__ import annotations

from contextlib import contextmanager
from enum import Enum
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import time
import traceback

from app.services.update_jobs import (
    MAX_ARCHIVE_BYTES, TASK_ID_RE, TERMINAL_PHASES, _atomic_bytes, _fsync_dir,
    _strict_object, _utc_iso,
)

logger = logging.getLogger("microcapsule.updater")
_RELEASE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_SHARED = {
    "apps": "apps", "data": "data", "uploads": "uploads", "logs": "logs",
    "backups": "backups", "venv": "venv", "config.ini": "data/config.ini",
}
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_RESERVATION_GRACE = 15 * 60


class Phase(str, Enum):
    CLAIMING = "claiming"
    VERIFYING = "verifying"
    BACKING_UP = "backing_up"
    PREFLIGHT = "preflight"
    STOPPING = "stopping"
    SWITCHING = "switching"
    MIGRATING = "migrating"
    STARTING = "starting"
    HEALTH_CHECK = "health_check"
    ROLLING_BACK = "rolling_back"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    ROLLED_BACK = "rolled_back"
    MANUAL_RECOVERY = "manual_database_recovery_required"


@contextmanager
def _regular(directory: int, name: str, limit: int):
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
            raise ValueError("unsafe queue file")
        yield stream, info.st_size


def _claim(source: int, target: Path, task_id: str) -> dict:
    with _regular(source, "request.json", 16 * 1024) as (stream, _):
        request = _strict_object(stream.read(16 * 1024 + 1))
    if request.get("task_id") != task_id or request.get("archive_name") != "release.pkg":
        raise ValueError("invalid queue request")
    with _regular(source, "release.pkg", MAX_ARCHIVE_BYTES) as (stream, size):
        if not size or type(request.get("archive_size")) is not int or request["archive_size"] != size:
            raise ValueError("invalid release archive size")
        if shutil.disk_usage(target.parent).free < size + 512 * 1024**2:
            raise ValueError("insufficient space to claim release archive")
        digest = hashlib.sha256()
        with target.open("xb") as output:
            remaining = size
            while remaining:
                block = stream.read(min(remaining, 1024 * 1024))
                if not block:
                    raise ValueError("release archive changed")
                digest.update(block)
                output.write(block)
                remaining -= len(block)
            if stream.read(1) or digest.hexdigest() != request.get("archive_sha256"):
                raise ValueError("invalid release archive digest")
            output.flush()
            os.fsync(output.fileno())
    _fsync_dir(target.parent)
    return request


def _durable_release(path: Path) -> None:
    for root, _dirs, files in os.walk(path, topdown=False):
        for name in files:
            file = Path(root) / name
            if file.is_symlink():
                continue
            with file.open("rb") as stream:
                os.fchmod(stream.fileno(), 0o644)
                os.fsync(stream.fileno())
        os.chmod(root, 0o755)
        _fsync_dir(Path(root))


class UpdateEngine:
    def __init__(self, install: Path, jobs: Path, state: Path, platform):
        self.install = install
        self.jobs = jobs
        self.state = state
        self.releases = install / "releases"
        self.platform = platform

    def _current(self) -> Path:
        target = (self.install / "current").readlink()
        if len(target.parts) != 2 or target.parts[0] != "releases":
            raise ValueError("invalid current release pointer")
        return self._release(target.parts[1])

    def _release(self, name: str) -> Path:
        if _RELEASE_ID.fullmatch(name) is None:
            raise ValueError("invalid release identifier")
        path = self.releases / name
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise ValueError("unsafe release directory")
        return path

    def _switch(self, release: Path) -> None:
        self._release(release.name)
        temporary = self.install / (".current-" + secrets.token_hex(8))
        temporary.symlink_to(Path("releases") / release.name)
        try:
            os.replace(temporary, self.install / "current")
            _fsync_dir(self.install)
        finally:
            temporary.unlink(missing_ok=True)

    def _boot_guard(self, enabled: bool) -> None:
        marker = self.state.parent / "transaction"
        if enabled:
            _atomic_bytes(marker, b"updater transaction in progress\n", 0o644)
        else:
            marker.unlink(missing_ok=True)
            _fsync_dir(marker.parent)

    def _publish(self, job: Path, descriptor: int, journal: dict) -> None:
        phase = journal["phase"]
        terminal = phase in TERMINAL_PHASES
        status = {
            "task_id": job.name, "phase": phase, "updated_at": journal["updated_at"],
            "started_at": journal["started_at"],
            "finished_at": journal["updated_at"] if terminal else None,
            "result": phase if terminal else None,
            "message": journal["message"],
        }
        temporary = job / ".public-status"
        try:
            directory = os.fstat(descriptor)
            _atomic_bytes(temporary, json.dumps(status).encode(), 0o440)
            os.chown(temporary, -1, directory.st_gid)
            os.replace(temporary, "status.json", dst_dir_fd=descriptor)
            os.fsync(descriptor)
        except OSError:
            logger.warning("could not publish updater status task=%s phase=%s", job.name, phase)
        finally:
            temporary.unlink(missing_ok=True)

    def _record(self, job: Path, descriptor: int | None, journal: dict,
                phase: Phase, *, message: str | None = None) -> None:
        journal.update(phase=phase.value, updated_at=_utc_iso(), message=message or phase.value)
        _atomic_bytes(job / "journal.json", json.dumps(journal).encode(), 0o600)
        logger.info("updater task=%s phase=%s", job.name, phase.value)
        if descriptor is not None:
            self._publish(job, descriptor, journal)

    def _rollback(self, job: Path, descriptor: int | None, journal: dict) -> bool:
        self._record(job, descriptor, journal, Phase.ROLLING_BACK)
        try:
            previous = self._release(journal["previous"])
            self._boot_guard(True)
            self.platform.stop()
            self._switch(previous)
            self.platform.restore_config(job / "config.ini")
            self._boot_guard(False)
            self.platform.start()
            self.platform.health(previous, None)
        except Exception:
            logger.error("rollback health or service action failed task=%s", job.name)
            phase = Phase.MANUAL_RECOVERY if journal["migration_possible"] else Phase.FAILED
            self._record(job, descriptor, journal, phase, message="Previous release did not pass recovery")
        else:
            self._record(job, descriptor, journal, Phase.ROLLED_BACK)
        return False

    def _process(self, job: Path, descriptor: int) -> bool:
        journal = {"started_at": _utc_iso(), "previous": None, "migration_possible": False}
        stage = self.releases / (".pending-" + job.name)
        archive = job / "release.pkg"
        self._record(job, descriptor, journal, Phase.CLAIMING)
        try:
            request = _claim(descriptor, archive, job.name)
            self._record(job, descriptor, journal, Phase.VERIFYING)
            release = self.platform.verify(archive, stage)
            if any(request.get(field) != getattr(release, field)
                   for field in ("version", "commit", "key_id", "migration_head")):
                raise ValueError("verified release does not match request")
            previous = self._current()
            journal["previous"] = previous.name
            self._record(job, descriptor, journal, Phase.BACKING_UP)
            self.platform.backup(job / "database.sqlite3")
            self.platform.config_snapshot(job / "config.ini")
            self._record(job, descriptor, journal, Phase.PREFLIGHT)
            for name, shared in _SHARED.items():
                (stage / name).symlink_to(Path("../..") / shared)
            _durable_release(stage)
            self.platform.preflight(stage, previous, release)
            candidate = self.releases / job.name
            if candidate.exists() or candidate.is_symlink():
                raise ValueError("release identifier already exists")
            os.rename(stage, candidate)
            _fsync_dir(self.releases)
            self._record(job, descriptor, journal, Phase.STOPPING)
            self._boot_guard(True)
            self.platform.stop()
            self._record(job, descriptor, journal, Phase.SWITCHING)
            self._switch(candidate)
            journal["migration_possible"] = True
            self._record(job, descriptor, journal, Phase.MIGRATING)
            self.platform.migrate(candidate, release)
            self._record(job, descriptor, journal, Phase.STARTING)
            metadata = {name: getattr(release, name, "") for name in ("version", "commit", "key_id", "asset_version")}
            metadata["installed_at"] = _utc_iso()
            _atomic_bytes(candidate / ".installed.json", json.dumps(metadata).encode(), 0o644)
            self._boot_guard(False)
            self.platform.start()
            self._record(job, descriptor, journal, Phase.HEALTH_CHECK)
            self.platform.health(candidate, release)
            self._record(job, descriptor, journal, Phase.SUCCEEDED)
            return True
        except Exception as error:
            phase = Phase(journal["phase"])
            origin = traceback.extract_tb(error.__traceback__, limit=-1)[0]
            logger.error(
                "release transaction failed task=%s phase=%s error_type=%s errno=%s origin=%s:%s:%s",
                job.name, phase.value, type(error).__name__,
                error.errno if isinstance(error, OSError) else None,
                Path(origin.filename).name, origin.name, origin.lineno,
            )
            if phase in _DISRUPTIVE:
                return self._rollback(job, descriptor, journal)
            self._record(job, descriptor, journal, Phase.FAILED, message=f"Release failed during {phase.value}")
            return False
        finally:
            if stage.is_dir():
                shutil.rmtree(stage)
            archive.unlink(missing_ok=True)
            self._consume(descriptor)

    @staticmethod
    def _consume(descriptor: int) -> None:
        for name in (".ready", "release.pkg"):
            try:
                os.unlink(name, dir_fd=descriptor)
            except OSError:
                # The protected journal prevents replay if the queue refuses cleanup.
                pass
        os.fsync(descriptor)

    def _recover(self, job: Path, descriptor: int | None) -> bool:
        journal = json.loads((job / "journal.json").read_text())
        phase = Phase(journal["phase"])
        if phase.value in TERMINAL_PHASES:
            if descriptor is not None:
                try:
                    with _regular(descriptor, "status.json", 16 * 1024) as (stream, _):
                        status = _strict_object(stream.read(16 * 1024 + 1))
                except (OSError, ValueError, RuntimeError):
                    status = {}
                if status.get("phase") != phase.value or status.get("task_id") != job.name:
                    self._publish(job, descriptor, journal)
                self._consume(descriptor)
            (job / "release.pkg").unlink(missing_ok=True)
            return True
        if phase in _DISRUPTIVE:
            result = self._rollback(job, descriptor, journal)
        else:
            self._record(job, descriptor, journal, Phase.FAILED, message="Interrupted before release activation")
            result = False
        stage = self.releases / (".pending-" + job.name)
        if stage.is_dir():
            shutil.rmtree(stage)
        (job / "release.pkg").unlink(missing_ok=True)
        if descriptor is not None:
            self._consume(descriptor)
        return result

    def run(self) -> bool:
        try:
            with self._locked():
                jobs_fd = os.open(self.jobs, _DIRECTORY)
                try:
                    return self._drain(jobs_fd)
                finally:
                    os.close(jobs_fd)
        except BlockingIOError:
            return False

    @contextmanager
    def _locked(self):
        with (self.state / "updater.lock").open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    def manual_rollback(self, release_id: str) -> bool:
        with self._locked():
            eligible_configs = []
            for item in self.state.iterdir():
                if TASK_ID_RE.fullmatch(item.name) and (item / "journal.json").is_file():
                    history = json.loads((item / "journal.json").read_bytes())
                    if history["phase"] not in TERMINAL_PHASES:
                        raise RuntimeError("an update requires recovery")
                    if history["previous"] == release_id and history["phase"] == Phase.SUCCEEDED.value:
                        eligible_configs.append((history["updated_at"], item / "config.ini"))
            previous = self._current()
            candidate = self._release(release_id)
            if candidate == previous:
                raise ValueError("release is already active")
            job = self.state / secrets.token_hex(16)
            job.mkdir(mode=0o700)
            _fsync_dir(self.state)
            journal = {"started_at": _utc_iso(), "previous": previous.name, "migration_possible": False}
            self._record(job, None, journal, Phase.VERIFYING)
            try:
                release = self.platform.verify_installed(candidate)
                self._record(job, None, journal, Phase.BACKING_UP)
                self.platform.backup(job / "database.sqlite3")
                self.platform.config_snapshot(job / "config.ini")
                if not eligible_configs:
                    raise ValueError("no configuration snapshot for selected release")
                self._record(job, None, journal, Phase.STOPPING)
                self._boot_guard(True)
                self.platform.stop()
                self._record(job, None, journal, Phase.SWITCHING)
                self._switch(candidate)
                self.platform.restore_config(max(eligible_configs)[1])
                self._record(job, None, journal, Phase.STARTING)
                self._boot_guard(False)
                self.platform.start()
                self._record(job, None, journal, Phase.HEALTH_CHECK)
                self.platform.health(candidate, release)
                self._record(job, None, journal, Phase.SUCCEEDED)
                return True
            except Exception:
                phase = Phase(journal["phase"])
                logger.error("manual rollback failed task=%s phase=%s", job.name, phase.value)
                if phase in _DISRUPTIVE:
                    return self._rollback(job, None, journal)
                self._record(job, None, journal, Phase.FAILED)
                return False

    def _drain(self, jobs_fd: int) -> bool:
        success = True
        existing = {job.name for job in self.state.iterdir() if TASK_ID_RE.fullmatch(job.name)}
        queued = {name for name in os.listdir(jobs_fd) if TASK_ID_RE.fullmatch(name)}
        for name in sorted(existing) + sorted(queued - existing):
            job = self.state / name
            try:
                descriptor = os.open(name, _DIRECTORY, dir_fd=jobs_fd)
            except OSError:
                descriptor = None
            try:
                if name in existing:
                    if (job / "journal.json").is_file():
                        success = self._recover(job, descriptor) and success
                    else:
                        # A crash can leave an empty claim before the first journal write.
                        job.rmdir()
                        existing.remove(name)
                if name not in existing and descriptor is not None:
                    if not self._published(jobs_fd, descriptor):
                        self._expire_reservation(jobs_fd, descriptor, job)
                        continue
                    job.mkdir(mode=0o700)
                    _fsync_dir(self.state)
                    success = self._process(job, descriptor) and success
            finally:
                if descriptor is not None:
                    os.close(descriptor)
        return success

    @staticmethod
    def _published(jobs_fd: int, descriptor: int) -> bool:
        try:
            fcntl.flock(jobs_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        try:
            with _regular(descriptor, ".ready", 0):
                return True
        except (OSError, ValueError):
            return False
        finally:
            fcntl.flock(jobs_fd, fcntl.LOCK_UN)

    def _expire_reservation(self, jobs_fd: int, descriptor: int, job: Path) -> None:
        # Platform holds this lock while assembling/publishing a reservation. A
        # long grace period also covers the gap while it commits the SQL row.
        try:
            fcntl.flock(jobs_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        try:
            if time.time() - os.fstat(descriptor).st_mtime < _RESERVATION_GRACE:
                return
            try:
                with _regular(descriptor, ".ready", 0):
                    return
            except (OSError, ValueError):
                pass
            job.mkdir(mode=0o700)
            _fsync_dir(self.state)
            journal = {"started_at": _utc_iso(), "previous": None, "migration_possible": False}
            self._record(job, descriptor, journal, Phase.FAILED, message="Update reservation expired")
            self._consume(descriptor)
        finally:
            fcntl.flock(jobs_fd, fcntl.LOCK_UN)


_DISRUPTIVE = {
    Phase.STOPPING, Phase.SWITCHING, Phase.MIGRATING, Phase.STARTING,
    Phase.HEALTH_CHECK, Phase.ROLLING_BACK,
}
