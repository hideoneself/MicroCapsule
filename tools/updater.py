#!/usr/bin/env python3
"""System service entry point for signed updates and confirmed code rollback.

The installer copies this bootstrap outside the mutable platform directories.
"""
from __future__ import annotations

import argparse
import ast
import configparser
from contextlib import closing
from datetime import datetime
import hashlib
import http.client
import json
import logging
import os
from pathlib import Path
import pwd
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from postgresql_cli import pg_cli

INSTALL = Path("/opt/microcapsule")
BASE = Path("/var/lib/microcapsule-updater")
BOOTSTRAP = Path("/usr/local/lib/microcapsule-updater")
TRUST = Path("/etc/microcapsule/release-trust")
SERVICE = "microcapsule.service"
PLATFORM_USER = "micro"
ASSETS = ("static/js/app.js", "static/css/style.css")
OPENSSL = "/usr/bin/openssl"
CONFIG_LIMIT = 1024 * 1024
MAX_BACKUP = 8 * 1024**3


def _configuration():
    with _open_config() as source:
        content = source.read(CONFIG_LIMIT + 1)
    if not content or len(content) > CONFIG_LIMIT:
        raise ValueError("invalid configuration size")
    config = configparser.ConfigParser(interpolation=None)
    config.read_string(content.decode("utf-8"))
    return config


def _open_config():
    fd = os.open(INSTALL / "data" / "config.ini", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("invalid configuration file")
        return os.fdopen(fd, "rb")
    except Exception:
        os.close(fd)
        raise


def _database_path():
    value = _configuration().get("database", "connection", fallback="sqlite:///./data/platform.db")
    prefix = "sqlite:///"
    if not value.startswith(prefix) or "?" in value:
        raise ValueError("updater requires local SQLite")
    path = Path(value[len(prefix):])
    if not path.is_absolute():
        path = INSTALL / path
    path = path.resolve(strict=True)
    if not path.is_relative_to(INSTALL / "data") or not path.is_file():
        raise ValueError("database must be under the shared data directory")
    return path


def _worker(action):
    """Execute protected-data operations under the platform UID."""
    if os.geteuid() == 0 or pwd.getpwuid(os.geteuid()).pw_name != PLATFORM_USER:
        raise PermissionError("updater worker requires the platform UID")
    if action == "snapshot":
        with _open_config() as source:
            payload = source.read(CONFIG_LIMIT + 1)
        if not payload or len(payload) > CONFIG_LIMIT:
            raise ValueError("invalid configuration snapshot")
        sys.stdout.buffer.write(payload)
    elif action == "restore":
        payload = sys.stdin.buffer.read(CONFIG_LIMIT + 1)
        if not payload or len(payload) > CONFIG_LIMIT:
            raise ValueError("invalid configuration snapshot")
        parent = INSTALL / "data"
        fd, temporary = tempfile.mkstemp(dir=parent, prefix=".config-")
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(payload)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, parent / "config.ini")
            descriptor = os.open(parent, os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        finally:
            Path(temporary).unlink(missing_ok=True)
    elif action in ("inspect", "backup") and _configuration().get(
        "database", "connection", fallback=""
    ).startswith("postgresql+psycopg:"):
        directory = "/usr/lib/postgresql/19/bin/"
        connection = _configuration().get("database", "connection")
        query = ("SELECT version_num, pg_database_size(current_database()) "
                 "FROM alembic_version WHERE current_setting('server_version_num')::int / 10000 = 19")
        command, env = pg_cli(connection, directory + "psql", "-XAtw", "-c", query)
        result = subprocess.check_output(command, env=env, text=True, timeout=10).strip()
        head, size = result.split("|")
        if not head or int(size) > MAX_BACKUP:
            raise ValueError("invalid PostgreSQL revision or size")
        if action == "inspect":
            print(json.dumps({"size": int(size), "head": head,
                              "port": _configuration().getint("server", "port", fallback=8080)}))
        else:
            command, env = pg_cli(connection, directory + "pg_dump", "-Fc", "-w")
            subprocess.run(command, env=env, check=True, timeout=165)
    elif action == "inspect":
        path = _database_path()
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
            rows = db.execute("SELECT version_num FROM alembic_version LIMIT 2").fetchall()
        if len(rows) != 1:
            raise ValueError("no single installed Alembic revision")
        print(json.dumps({"size": path.stat().st_size, "head": rows[0][0],
                          "port": _configuration().getint("server", "port", fallback=8080)}))
    elif action == "backup":
        path = _database_path()
        if path.stat().st_size > MAX_BACKUP:
            raise ValueError("database exceeds backup limit")
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / "database.sqlite3"
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as source:
                with closing(sqlite3.connect(destination)) as backup:
                    source.backup(backup, pages=1024)
                    if backup.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                        raise ValueError("backup integrity check failed")
            if destination.stat().st_size > MAX_BACKUP:
                raise ValueError("database exceeds backup limit")
            with destination.open("rb") as source:
                shutil.copyfileobj(source, sys.stdout.buffer, 1024 * 1024)
    else:
        raise ValueError("unknown worker action")


def _directory(path: Path, *, protected_leaf: bool = True):
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("invalid updater path")
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        info = current.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0:
            raise ValueError("unsafe updater directory")
        if (current != path or protected_leaf) and info.st_mode & 0o022:
            raise ValueError("writable updater directory")
    if not protected_leaf and path.lstat().st_mode & 0o007:
        raise ValueError("publicly accessible queue")


def _verify_with_host_openssl(manifest, signature, keys):
    from app.services.release_signing import _strict_signature, canonical_manifest_bytes

    # RFC 8410 SubjectPublicKeyInfo prefix for a raw Ed25519 public key.
    public_key = bytes.fromhex("302a300506032b6570032100") + keys[manifest["key_id"]]
    with tempfile.TemporaryDirectory() as directory:
        prefix = Path(directory)
        (prefix / "key.der").write_bytes(public_key)
        (prefix / "manifest.json").write_bytes(canonical_manifest_bytes(manifest))
        (prefix / "signature").write_bytes(_strict_signature(signature))
        subprocess.run(
            [OPENSSL, "pkeyutl", "-verify", "-pubin", "-keyform", "DER", "-rawin",
             "-inkey", "key.der", "-in", "manifest.json", "-sigfile", "signature"],
            cwd=directory, check=True, timeout=10,
            env={"PATH": "/usr/bin", "LANG": "C.UTF-8", "OPENSSL_CONF": "/dev/null"},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )


class HostPlatform:
    def __init__(self):
        self.account = pwd.getpwnam(PLATFORM_USER)
        if not self.account.pw_uid or not self.account.pw_gid:
            raise PermissionError("unsafe platform identity")
        self.python = INSTALL / "venv" / "bin" / "python"
        self.environment = {
            "PATH": "/usr/sbin:/usr/bin", "LANG": "C.UTF-8", "HOME": str(INSTALL / "data"),
            "MICROCAPSULE_CONFIG_FILE": str(INSTALL / "data" / "config.ini"),
        }

    def _as_platform(self, args, *, cwd=BOOTSTRAP, timeout=60, stdin=None, stdout=subprocess.PIPE,
                     host_python=False):
        interpreter = ("/usr/bin/python3", "-ISB") if host_python else (str(self.python), "-IB")
        return subprocess.run(
            [*interpreter, *args], cwd=cwd, env=self.environment,
            user=self.account.pw_uid, group=self.account.pw_gid, extra_groups=(),
            timeout=timeout, check=True, stdin=subprocess.DEVNULL if stdin is None else stdin,
            stdout=stdout, stderr=subprocess.DEVNULL,
        ).stdout

    def _private_worker(self, action, **kwargs):
        return self._as_platform(
            [str(BOOTSTRAP / "tools" / "updater.py"), "--worker", action], host_python=True, **kwargs,
        )

    def _inspect(self):
        return json.loads(self._private_worker("inspect"))

    def verify(self, archive, stage):
        from app.services.operations import check_disk
        from app.services.release_trust import TrustStore
        from app.services.upgrades import MAX_EXPANDED, stage_archive

        check_disk(stage.parent, MAX_EXPANDED)
        stage.mkdir(mode=0o700)
        return stage_archive(archive, stage, TrustStore.load(TRUST),
                             signature_verifier=_verify_with_host_openssl)

    def verify_installed(self, release):
        from app.services.release_trust import TrustStore, verify_release
        from app.services.update_engine import _SHARED

        return verify_release(
            release, TrustStore.load(TRUST), managed_links=_SHARED,
            allow_bootstrap_dependencies=release.name.startswith("bootstrap-"),
            signature_verifier=_verify_with_host_openssl,
        )

    def backup(self, target):
        from app.services.operations import check_disk
        from app.services.update_jobs import _fsync_dir

        database = self._inspect()
        check_disk(target.parent, database["size"] * 2)
        with target.open("xb") as output:
            self._private_worker("backup", stdout=output, timeout=180)
            output.flush()
            os.fsync(output.fileno())
        _fsync_dir(target.parent)

    def config_snapshot(self, target):
        from app.services.update_jobs import _atomic_bytes

        payload = self._private_worker("snapshot")
        if not payload or len(payload) > CONFIG_LIMIT:
            raise ValueError("invalid configuration snapshot")
        _atomic_bytes(target, payload, 0o600)

    def restore_config(self, source):
        with source.open("rb") as snapshot:
            self._private_worker("restore", stdin=snapshot)

    def preflight(self, candidate, previous, release):
        if (candidate / 'deploy' / 'nas' / 'setup.sh').is_file():
            missing = [name for name in ('mount.cifs', 'mount.nfs4', 'systemctl')
                       if shutil.which(name) is None]
            missing.extend(str(path) for path in (
                Path('/usr/local/lib/microcapsule-nas/mount.py'),
                Path('/usr/local/lib/microcapsule-nas/nas_policy.py'),
                Path('/etc/systemd/system/microcapsule-nas-action.service'),
                Path('/etc/polkit-1/rules.d/49-microcapsule-nas.rules'),
                Path('/etc/tmpfiles.d/microcapsule-nas.conf'),
            ) if not path.is_file())
            if missing:
                raise ValueError('NAS 组件缺失：' + ', '.join(missing) +
                                 '。请使用完整离线安装包补齐系统组件后再升级')
        old_lock = previous / "requirements.lock.txt"
        new_lock = candidate / "requirements.lock.txt"
        if old_lock.read_bytes() != new_lock.read_bytes():
            raise ValueError("changed dependencies require an offline deployment")
        previous_manifest = json.loads((previous / "release.json").read_bytes())
        if datetime.fromisoformat(release.built_at) <= datetime.fromisoformat(previous_manifest["built_at"]):
            raise ValueError("use confirmed rollback for an older release")
        self._as_platform(["-m", "pip", "check"], cwd=candidate)
        installed_head = self._inspect()["head"]
        _migration_path(candidate, installed_head, release.migration_head)

    def migrate(self, candidate, release):
        self._as_platform(
            ["-c", """import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
from alembic.config import main
main(argv=['upgrade', sys.argv[1]])
""", release.migration_head], cwd=candidate, timeout=180,
        )

    def _systemctl(self, *args):
        return subprocess.run(
            ["/usr/bin/systemctl", *args], timeout=180, check=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        ).stdout

    def stop(self):
        self._systemctl("stop", SERVICE)

    def start(self):
        self._systemctl("start", SERVICE)

    @staticmethod
    def _get(port, path, expected_status=200, limit=8 * 1024 * 1024):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        with closing(connection):
            connection.request("GET", path)
            with closing(connection.getresponse()) as response:
                if response.status != expected_status:
                    raise ValueError("unexpected health probe response")
                content = response.read(limit + 1)
                if len(content) > limit:
                    raise ValueError("oversize health probe response")
                return content

    def health(self, candidate, release):
        def timeout(_signal, _frame):
            raise TimeoutError("health checks exceeded their deadline")

        previous_handler = signal.signal(signal.SIGALRM, timeout)
        signal.setitimer(signal.ITIMER_REAL, 45)
        try:
            self._check_health(candidate, release)
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous_handler)

    def _check_health(self, candidate, release):
        from tools.healthcheck import verify_asset_versions

        self._systemctl("is-active", "--quiet", SERVICE)
        database = self._inspect()
        manifest = release.manifest if release is not None else json.loads((candidate / "release.json").read_bytes())
        if database["head"] != manifest["migration_head"]:
            raise ValueError("database migration head differs")
        port = database["port"]
        response = json.loads(self._get(port, "/healthz"))
        if not isinstance(response, dict) or response.get("status") != "ok" or response.get("database") != "ok":
            raise ValueError("database or platform health check failed")
        readiness = ("scheduler_ready", "maintenance_ready")
        if (release is not None or any(key in response for key in readiness)) and any(
            response.get(key) is not True for key in readiness
        ):
            raise ValueError("platform runtime services did not initialize")
        metadata = json.loads(self._get(port, "/api/system/version"))
        for key in ("version", "commit", "asset_version", "key_id"):
            if metadata.get(key) != manifest[key]:
                raise ValueError("unexpected release metadata")
        verify_asset_versions(self._get(port, "/").decode("utf-8"), metadata)
        for asset in ASSETS:
            content = self._get(port, "/" + asset)
            if hashlib.sha256(content).hexdigest() != manifest["files"][asset]:
                raise ValueError("served asset does not match release")
        self._get(port, "/api/auth/me", expected_status=401, limit=64 * 1024)
        invocation = self._systemctl("show", "--property=InvocationID", "--value", SERVICE).decode().strip()
        if len(invocation) != 32 or any(char not in "0123456789abcdef" for char in invocation):
            raise ValueError("invalid service invocation")
        errors = subprocess.run(
            ["/usr/bin/journalctl", "--quiet", "--no-pager",
             "--lines=200", "--output=cat", "_SYSTEMD_INVOCATION_ID=" + invocation],
            timeout=10, check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        ).stdout
        if any(marker in errors for marker in (b"Traceback (most recent call last)", b" ERROR ", b"CRITICAL", b"ERROR:")):
            raise ValueError("service startup reported errors")


def _migration_path(release: Path, installed: str, target: str):
    """Validate the single forward revision chain without importing release code."""
    revisions = {}
    for migration in (release / "alembic" / "versions").glob("*.py"):
        values = {}
        for node in ast.parse(migration.read_bytes()).body:
            if isinstance(node, ast.Assign):
                names = node.targets
            elif isinstance(node, ast.AnnAssign):
                names = [node.target]
            else:
                continue
            for name in names:
                if isinstance(name, ast.Name) and name.id in ("revision", "down_revision"):
                    values[name.id] = ast.literal_eval(node.value)
        revision = values.get("revision")
        parent = values.get("down_revision")
        if not isinstance(revision, str) or revision in revisions or (
            parent is not None and not isinstance(parent, str)
        ):
            raise ValueError("invalid migration revision")
        revisions[revision] = parent
    if set(revisions) - set(revisions.values()) != {target}:
        raise ValueError("release migration head differs")
    current = target
    seen = set()
    while current is not None and current in revisions and current not in seen:
        seen.add(current)
        current = revisions[current]
    if current is not None or len(seen) != len(revisions) or installed not in seen:
        raise ValueError("no single forward migration path")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rollback", metavar="RELEASE_ID", help="activate verified previous code")
    parser.add_argument("--confirm-code-only", action="store_true", help="confirm database is preserved")
    parser.add_argument("--worker", choices=("snapshot", "restore", "inspect", "backup"),
                        help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        try:
            _worker(args.worker)
            return 0
        except Exception:
            return 1
    if os.geteuid() != 0:
        parser.error("updater requires root")
    os.umask(0o027)
    if bool(args.rollback) != args.confirm_code_only:
        parser.error("rollback requires --rollback RELEASE_ID --confirm-code-only")
    if sys.version_info[:2] != (3, 12):
        parser.error("updater requires Python 3.12")
    release_info = platform_release()
    if release_info.get("ID") != "ubuntu" or release_info.get("VERSION_ID") != "24.04":
        parser.error("updater requires Ubuntu 24.04")

    logging.basicConfig(level=logging.INFO)
    try:
        if Path(__file__).absolute() != BOOTSTRAP / "tools" / "updater.py":
            raise ValueError("updater must run from the installed bootstrap")
        for path in (INSTALL / "releases", INSTALL / "venv" / "bin",
                     BOOTSTRAP / "tools", BASE / "state", TRUST):
            _directory(path)
        _directory(BASE / "jobs", protected_leaf=False)
        if (BASE / "state").lstat().st_mode & 0o077:
            raise ValueError("updater state must be private")
        sys.path.insert(0, str(BOOTSTRAP))
        from app.services.update_engine import UpdateEngine

        engine = UpdateEngine(INSTALL, BASE / "jobs", BASE / "state", HostPlatform())
        return 0 if (engine.manual_rollback(args.rollback) if args.rollback else engine.run()) else 1
    except Exception:
        logging.error("updater could not run; validate the configured installation and updater state")
        return 1


def platform_release():
    import platform

    return platform.freedesktop_os_release()


if __name__ == "__main__":
    sys.exit(main())
