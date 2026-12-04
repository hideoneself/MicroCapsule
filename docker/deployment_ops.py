"""Privileged, offline operations for the fixed MicroCapsule Compose project."""

import argparse
import configparser
import contextlib
import fcntl
import hashlib
import gzip
import io
import json
import math
import os
from pathlib import Path, PurePosixPath
import platform
import re
import secrets
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.parse import urlsplit

ROOT = Path('/opt/microcapsule-docker')
OLD = Path('/opt/microcapsule')
UNIT = 'microcapsule.service'
UNIT_FILE = Path('/etc/systemd/system') / UNIT
SOCKET = Path('/var/run/docker.sock')
OS_RELEASE = Path('/etc/os-release')
MOUNTS = Path('/proc/self/mountinfo')
DOCKER = '/usr/bin/docker'
SYSTEMCTL = '/usr/bin/systemctl'
ADMIN, APP, AGENT, GROUP = 0, 10001, 10002, 10001
SERVICES = ('runtime-agent', 'platform')
DATA = ('config', 'apps', 'data', 'uploads', 'logs', 'secrets')
DATABASE_FILES = ('platform.db', 'platform.db-wal', 'platform.db-shm', 'platform.db-journal')
COMPONENTS = ('platform', 'runtime-agent', 'python-runner')
TEMPLATE = Path(__file__).with_name('compose.yaml')
TEMPLATE_SHA256 = 'dd6dc832a23d24a5976f82779f4f916217b359f8ea7b88c413479c92f02c9e2b'
MAX_ARCHIVE = 64 * 1024**3
MAX_EXPANDED = 128 * 1024**3
MAX_MEMBERS = 100000
MAX_EXTENSION = 65536
MAX_EXTENSIONS = 1024**2
TRUST_ANCHOR = Path('/')
COMPOSE_OVERRIDE = None
# Required columns for this release, also checked against ORM metadata at startup.
SCHEMA = {
    'users': 'id username password_hash role display_name password_changed password_version created_at updated_at',
    'micro_apps': (
        'id app_id name version description owner_id status resume_on_start storage_path '
        'max_memory_mb max_cpu_time_s execution_mode health_path restart_limit restart_count last_error '
        'network_mode max_disk_mb runtime_type image_ref image_digest container_id runtime_host '
        'container_port max_cpu port pid runtime_config runtime_env created_at updated_at'
    ),
    'scheduled_tasks': (
        'id app_id owner_id enabled cron_minute cron_hour cron_day_of_week description last_run_at '
        'last_scheduled_at created_at updated_at'
    ),
    'app_logs': 'id app_id log_type message created_at',
    'app_upload_records': 'id app_id version file_name file_size uploaded_by status scan_findings created_at',
    'platform_upgrades': (
        'id version file_name file_size description uploaded_by status task_id phase safe_message '
        'started_at finished_at created_at'
    ),
    'app_access_grants': 'app_id user_id can_manage',
    'app_launch_tickets': 'digest app_id user_id password_version expires_at',
    'auth_sessions': (
        'session_id user_id created_at expires_at last_seen_at revoked_at revoked_reason '
        'revoked_by_user_id client_ip user_agent device_label password_version'
    ),
    'account_login_security': (
        'username_key consecutive_failures first_failed_at locked_until updated_at'
    ),
    'ip_login_windows': 'client_ip window_started_at attempt_count last_attempt_at',
}
SQLITE_USER_VERSION = 0
ALEMBIC_HEADS = ('012',)
ALEMBIC_OPTIONAL = True
NOFOLLOW = os.O_NOFOLLOW | os.O_NONBLOCK
DIR = os.O_DIRECTORY | os.O_NOFOLLOW
ENV = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C', 'DOCKER_HOST': 'unix:///var/run/docker.sock'}


class Failure(Exception):
    """Operator-safe diagnostic; do not include credentials or file contents."""


def require(ok, message):
    if not ok:
        raise Failure(message)


def run(args, *, check=True, stdin=None, timeout=600):
    result = subprocess.run(
        args,
        stdin=stdin or subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=ENV,
        timeout=timeout,
    )
    if check and result.returncode:
        # Only the action and status are safe to print; config and daemon errors may be sensitive.
        action = next((s for s in ('up', 'stop', 'down', 'run', 'load', 'tag', 'exec') if s in args), args[1])
        raise Failure(f'{Path(args[0]).name} {action} failed (exit {result.returncode})')
    return result


def output(args):
    return run(args).stdout.decode().strip()


def compose(*args):
    return [
        DOCKER,
        'compose',
        '--project-name',
        'microcapsule',
        '--env-file',
        str(ROOT / '.env'),
        '-f',
        str(ROOT / 'compose.yaml'),
        *(['-f', str(COMPOSE_OVERRIDE)] if COMPOSE_OVERRIDE else []),
        *args,
    ]


def trusted_chain(path, *, file=True):
    path = Path(path).absolute()
    require(path.resolve() == path, 'symlink in trusted package or deployment path')
    for current in (path, *path.parents):
        info = current.lstat()
        require(
            info.st_uid == ADMIN and not info.st_mode & 0o022,
            'trusted package and ancestors must be root-owned and privately writable',
        )
        if current == path and file:
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'unsafe trusted file')
        else:
            require(stat.S_ISDIR(info.st_mode), 'unsafe trusted directory')
        if current == TRUST_ANCHOR:
            break


def validate_package():
    for name in (
        'deployment_ops.py',
        'compose.yaml',
        'install-docker.sh',
        'migrate-to-docker.sh',
        'upgrade-docker.sh',
        'backup-docker.sh',
        'restore-docker.sh',
        'uninstall-docker.sh',
    ):
        trusted_chain(TEMPLATE.parent / name)
    require(
        hashlib.sha256(read_regular(TEMPLATE, 100000)).hexdigest() == TEMPLATE_SHA256,
        'release Compose content does not match the committed policy',
    )


def protected_record():
    path = ROOT / 'deployment.json'
    trusted_chain(path)
    record = json.loads(read_regular(path, 100000))
    require(record.get('schema') == 1 and record.get('root') == str(ROOT), 'invalid deployment record')
    for name, key in (('.env', 'env_sha256'), ('compose.yaml', 'compose_sha256')):
        trusted_chain(ROOT / name)
        require(
            hashlib.sha256(read_regular(ROOT / name, 100000)).hexdigest() == record.get(key),
            'protected deployment configuration mismatch',
        )
    require(re.fullmatch('[a-z0-9][a-z0-9-]{0,31}', record.get('instance', '')), 'invalid protected instance')
    return record


def release_schema():
    return {
        'tables': SCHEMA, 'user_version': SQLITE_USER_VERSION,
        'alembic_heads': list(ALEMBIC_HEADS), 'alembic_optional': ALEMBIC_OPTIONAL,
    }


def release_id(tags, images, contract):
    # Bind the exact component IDs, in release order, to their installed DB contract.
    payload = json.dumps([[images[tag] for tag in tags], contract], sort_keys=True, separators=(',', ':'))
    return 'sha256:' + hashlib.sha256(payload.encode()).hexdigest()


def deployment_record(stage, tags, images, instance):
    verify_image_ids(images)
    contract = release_schema()
    record = {
        'schema': 1,
        'schema_contract': contract,
        'release_id': release_id(tags, images, contract),
        'root': str(ROOT),
        'tags': tags,
        'images': images,
        'instance': instance,
        'env_sha256': hashlib.sha256((stage / '.env').read_bytes()).hexdigest(),
        'compose_sha256': hashlib.sha256((stage / 'compose.yaml').read_bytes()).hexdigest(),
        'status': 'installed',
    }
    write_file(stage / 'deployment.json', json.dumps(record).encode())
    verify_image_ids(images)
    return record


def verify_installed_images(record):
    require(
        local_images(record['tags']) == record['images'],
        'local image tags differ from protected installed image IDs',
    )
    containers = {}
    for service in running_services():
        cid = output(compose('ps', '-q', service))
        require(re.fullmatch('[a-f0-9]{64}', cid), 'invalid service container identity')
        image = output([DOCKER, 'container', 'inspect', '--format', '{{.Image}}', cid])
        require(
            image == record['images'][record['tags'][COMPONENTS.index(service)]],
            'running service differs from protected installed release',
        )
        containers[service] = {'container': cid, 'image': image}
    return containers


def verify_image_ids(images):
    require(local_images(list(images)) == images, 'release image tags changed during transaction')


def validate_database(path, contract):
    with regular(path) as stream:
        require(
            os.fstat(stream.fileno()).st_size >= 512 and stream.read(16) == b'SQLite format 3\0',
            'backup database is empty or is not SQLite',
        )
    with contextlib.closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        require(db.execute('PRAGMA quick_check').fetchone() == ('ok',), 'invalid SQLite database')
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        require(contract['tables'].keys() <= tables, 'database lacks required platform tables')
        for table, columns in contract['tables'].items():
            present = {row[0] for row in db.execute('SELECT name FROM pragma_table_info(?)', (table,))}
            require(
                set(columns.split()) <= present, 'database schema is incompatible with this platform release'
            )
        version = db.execute('PRAGMA user_version').fetchone()[0]
        require(version == contract['user_version'], 'unsupported SQLite schema version')
        heads = {row[0] for row in db.execute('SELECT version_num FROM alembic_version')} if 'alembic_version' in tables else set()
        require(heads == set(contract['alembic_heads']) or not heads and contract['alembic_optional'],
                'unsupported Alembic schema version')



def raw_tar_preflight(stream, *, layer=False):
    stream.seek(0, os.SEEK_END)
    total = stream.tell()
    require(total <= MAX_EXPANDED, 'expanded archive quota exceeded')
    stream.seek(0)
    records = extensions = consecutive_extensions = regular_bytes = 0
    global_paths = {}
    overrides = []
    while True:
        header = stream.read(512)
        require(len(header) == 512, 'truncated archive')
        if header == bytes(512):
            require(not overrides, 'archive extension has no following member')
            require(stream.read(512) == bytes(512), 'invalid archive terminator')
            for block in iter(lambda: stream.read(1024**2), b''):
                require(not any(block), 'trailing archive payload')
            stream.seek(0)
            return
        records += 1
        require(records <= MAX_MEMBERS, 'archive member quota exceeded')
        # GNU/PAX replace the fallback name, which may end in a partial UTF-8 codepoint.
        member = tarfile.TarInfo.frombuf(header, encoding='utf-8', errors='surrogateescape')
        padded = (member.size + 511) // 512 * 512
        require(member.size >= 0 and stream.tell() + padded <= total, 'invalid raw tar size')
        extension_types = (tarfile.XHDTYPE, tarfile.XGLTYPE, tarfile.GNUTYPE_LONGNAME)
        if layer:
            extension_types += (tarfile.GNUTYPE_LONGLINK,)
        if member.type in extension_types:
            consecutive_extensions += 1
            require(consecutive_extensions <= 8, 'too many consecutive tar extensions')
            extensions += padded
            require(
                padded <= MAX_EXTENSION and extensions <= MAX_EXTENSIONS, 'archive extension quota exceeded'
            )
            payload = stream.read(padded)[: member.size]
            if member.type in (tarfile.GNUTYPE_LONGNAME, tarfile.GNUTYPE_LONGLINK):
                require(payload.endswith(b'\0') and b'\0' not in payload[:-1], 'invalid GNU long name')
                overrides.append((('path' if member.type == tarfile.GNUTYPE_LONGNAME else 'linkpath'), payload[:-1].decode('utf-8')))
                continue
            position = 0
            pax = dict(global_paths)
            while position < len(payload):
                space = payload.find(b' ', position)
                size = payload[position:space]
                require(space > position and re.fullmatch(rb'[1-9][0-9]{0,5}', size), 'invalid PAX record')
                end = position + int(size)
                require(
                    space + 2 < end <= len(payload) and payload[end - 1 : end] == b'\n', 'invalid PAX record'
                )
                key, equals, value = payload[space + 1 : end - 1].partition(b'=')
                require(
                    equals
                    and key
                    and key != b'size'
                    and b'sparse' not in key.lower()
                    and key != b'SCHILY.realsize',
                    'unsafe PAX override',
                )
                require(layer or key in (b'path', b'linkpath', b'mtime', b'atime', b'ctime'), 'unsupported PAX override')
                if key in (b'path', b'linkpath'):
                    pax[key.decode()] = value.decode('utf-8')
                position = end
            if member.type == tarfile.XGLTYPE:
                global_paths = pax
            else:
                overrides.append(('pax', pax))
        else:
            data_member = member.type in (tarfile.REGTYPE, tarfile.AREGTYPE)
            metadata_types = (tarfile.DIRTYPE,)
            if layer:
                metadata_types += (
                    tarfile.SYMTYPE,
                    tarfile.LNKTYPE,
                    tarfile.CHRTYPE,
                    tarfile.BLKTYPE,
                    tarfile.FIFOTYPE,
                )
            require(
                data_member or (member.type in metadata_types and member.size == 0), 'unsafe raw tar member'
            )
            consecutive_extensions = 0
            effective = {'path': member.name, 'linkpath': member.linkname}
            effective.update(global_paths)
            # Match tarfile's recursive GNU/PAX handling: the outer extension wins.
            for key, value in reversed(overrides):
                if key == 'pax':
                    effective.update(value)
                else:
                    effective[key] = value
            overrides.clear()
            for value in effective.values():
                value.encode('utf-8', errors='strict')
                require('\0' not in value, 'invalid archive path')
            if not layer:
                name = effective['path']
                safe_name(name.rstrip('/') if member.isdir() else name)
            regular_bytes += member.size
            require(regular_bytes <= MAX_EXPANDED, 'expanded file quota exceeded')
            stream.seek(padded, os.SEEK_CUR)


def private_input(path, handles, *, compressed=False):
    # Copy from exactly one opened inode. After this point only the private file is read.
    with regular(path) as source:
        info = os.fstat(source.fileno())
        require(info.st_nlink == 1, 'hardlinked input is forbidden')
        require(info.st_uid == ADMIN and not info.st_mode & 0o022, 'unsafe archive ownership/mode')
        require(info.st_size <= MAX_ARCHIVE, 'archive size quota exceeded')
        private = handles.enter_context(tempfile.TemporaryFile(dir=ROOT.parent))
        os.fchmod(private.fileno(), 0o600)
        fcntl.flock(private.fileno(), fcntl.LOCK_EX)
        copied = 0
        for block in iter(lambda: source.read(1024**2), b''):
            copied += len(block)
            require(copied <= MAX_ARCHIVE, 'archive size quota exceeded')
            private.write(block)
    side = Path(str(path) + '.sha256')
    with regular(side) as checksum:
        info = os.fstat(checksum.fileno())
        require(
            info.st_nlink == 1 and info.st_uid == ADMIN and not info.st_mode & 0o022,
            'unsafe checksum ownership/mode',
        )
        data = checksum.read(1025)
    require(len(data) <= 1024, 'checksum metadata too large')
    fields = data.decode().strip().split()
    private.seek(0)
    require(
        len(fields) in (1, 2)
        and (len(fields) == 1 or fields[1] == path.name)
        and re.fullmatch('[a-f0-9]{64}', fields[0])
        and hexdigest(private) == fields[0],
        'SHA-256 checksum verification failed',
    )
    private.seek(0)
    if compressed:
        expanded = handles.enter_context(tempfile.TemporaryFile(dir=ROOT.parent))
        os.fchmod(expanded.fileno(), 0o600)
        count = 0
        with gzip.GzipFile(fileobj=private) as src:
            for block in iter(lambda: src.read(1024**2), b''):
                count += len(block)
                require(count <= MAX_EXPANDED, 'expanded archive quota exceeded')
                expanded.write(block)
        private = expanded
    raw_tar_preflight(private)
    return private


def topology(path):
    doc = json.loads(read_regular(path, 100000))
    names = [doc['services'][s]['image'] for s in COMPONENTS[:2]] + [doc['x-python-runner']['image']]
    for component, tag in zip(COMPONENTS, names):
        prefix = '3.12-' if component == 'python-runner' else ''
        require(
            re.fullmatch(
                r'microcapsule/'
                + component
                + ':'
                + re.escape(prefix)
                + r'\d+\.\d+\.\d+(?:[-.][a-zA-Z0-9.-]+)?',
                tag,
            ),
            'invalid release image tag',
        )
    for service in [*doc['services'].values(), doc['x-python-runner']]:
        service.pop('build', None)
    for service in doc['services'].values():
        service['pull_policy'] = 'never'
    return doc, names


@contextlib.contextmanager
def regular(path):
    fd = os.open(path, NOFOLLOW | os.O_RDONLY)
    with os.fdopen(fd, 'rb') as stream:
        require(stat.S_ISREG(os.fstat(fd).st_mode), 'expected a regular file')
        yield stream


def read_regular(path, limit):
    with regular(path) as stream:
        data = stream.read(limit + 1)
    require(len(data) <= limit, 'metadata exceeds size limit')
    return data


def hexdigest(stream):
    h = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b''):
        h.update(block)
    return h.hexdigest()


def local_images(tags):
    ids = {}
    for tag in tags:
        image = output([DOCKER, 'image', 'inspect', '--format', '{{.Os}}/{{.Architecture}} {{.Id}}', tag])
        require(
            re.fullmatch('linux/amd64 sha256:[a-f0-9]{64}', image),
            'missing exact local linux/amd64 release image',
        )
        ids[tag] = image.split()[1]
    return ids


def owned_dir(path, uid, mode):
    path.mkdir(mode=mode, exist_ok=True)
    fd = os.open(path, DIR)
    try:
        os.fchown(fd, uid, GROUP if uid != ADMIN or path.name == 'secrets' else os.getgid())
        os.fchmod(fd, mode)
    finally:
        os.close(fd)


def write_file(path, data, mode=0o600, uid=None):
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fchown(fd, ADMIN if uid is None else uid, GROUP)
            os.fchmod(fd, mode)
            os.fsync(fd)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def preflight():
    require(os.geteuid() == 0, 'run this command as root')
    release = dict(line.split('=', 1) for line in OS_RELEASE.read_text().splitlines() if '=' in line)
    require(
        release.get('ID', '').strip('"') == 'ubuntu'
        and release.get('VERSION_ID', '').strip('"') == '24.04'
        and platform.machine() == 'x86_64',
        'Ubuntu 24.04 amd64 is required',
    )
    require(
        ROOT.parent.resolve() == ROOT.parent and ROOT.resolve() == ROOT, 'installation path must be canonical'
    )
    if ROOT.exists():
        info = ROOT.stat()
        require(
            stat.S_ISDIR(info.st_mode) and info.st_uid == ADMIN and not info.st_mode & 0o022,
            'unsafe installation root',
        )
    require(
        shutil.disk_usage(ROOT if ROOT.exists() else ROOT.parent).free >= 4 * 1024**3,
        'agent scratch needs at least 4 GiB available',
    )
    require(os.access(DOCKER, os.X_OK), 'install Docker Engine and the Compose v2 plugin before deployment')
    info = SOCKET.lstat()
    require(
        stat.S_ISSOCK(info.st_mode) and info.st_mode & 0o060 == 0o060,
        'local Docker socket requires group read/write access',
    )
    run([DOCKER, 'info'])
    require(
        re.fullmatch(r'v?2\.\d+\.\d+[^\s]*', output([DOCKER, 'compose', 'version', '--short'])),
        'Docker Compose v2 is required',
    )
    return info.st_gid


def preflight_state():
    for name in (*DATA, 'agent-tmp', 'backups'):
        p = ROOT / name
        info = p.lstat()
        require(stat.S_ISDIR(info.st_mode) and not info.st_mode & 0o022, 'unsafe deployment directory')
    for name in ('compose.yaml', '.env'):
        info = (ROOT / name).lstat()
        require(
            stat.S_ISREG(info.st_mode) and info.st_uid == ADMIN and not info.st_mode & 0o077,
            'unsafe Compose configuration ownership or mode',
        )
    key = ROOT / 'secrets/agent-secret'
    info = key.lstat()
    require(
        stat.S_ISREG(info.st_mode)
        and info.st_uid == ADMIN
        and info.st_gid == GROUP
        and stat.S_IMODE(info.st_mode) == 0o440
        and info.st_size >= 32,
        'unsafe agent secret',
    )
    scratch = (ROOT / 'agent-tmp').stat()
    require(scratch.st_uid == AGENT and stat.S_IMODE(scratch.st_mode) == 0o700, 'unsafe scratch directory')
    require(
        shutil.disk_usage(ROOT / 'agent-tmp').free >= 4 * 1024**3,
        'agent scratch needs at least 4 GiB available',
    )


def new_layout(base):
    for name in DATA:
        owned_dir(
            base / name, ADMIN if name == 'secrets' else APP, 0o750 if name in ('apps', 'secrets') else 0o700
        )
    write_file(base / 'secrets/agent-secret', secrets.token_bytes(48), 0o440)


def configure(base, tags, gid, *, legacy=False, instance='default'):
    cfg = configparser.ConfigParser(interpolation=None)
    path = base / 'config/config.ini'
    if path.exists():
        cfg.read_string(read_regular(path, 1024 * 1024).decode())
    if legacy:
        db = cfg.get('database', 'connection', fallback='sqlite:///./data/platform.db')
        require(
            db
            in (
                'sqlite:///./data/platform.db',
                'sqlite:///data/platform.db',
                'sqlite:///' + str(OLD / 'data/platform.db'),
            ),
            'legacy database is outside the known layout',
        )
        for name in ('apps', 'uploads', 'logs', 'data'):
            require(
                cfg.get('platform', name + '_dir', fallback='./' + name)
                in (name, './' + name, str(OLD / name)),
                'legacy data is outside the known layout',
            )
    origin = cfg.get('server', 'app_gateway_origin', fallback='')
    if origin:
        url = urlsplit(origin)
        require(
            re.fullmatch(r'https?://[A-Za-z0-9.\[\]:-]+/?', origin) and url.hostname and url.port != 0,
            'unsupported gateway origin',
        )
    key = cfg.get('server', 'secret_key', fallback='')
    require(
        not key
        or (
            len(key) >= 32
            and key not in ('microcapsule-secret-key-change-in-production', 'microcapsule-dev-key')
        ),
        'legacy server secret must be rotated before migration',
    )
    cfg.read_dict(
        {
            'database': {'connection': 'sqlite:///' + str(ROOT / 'data/platform.db')},
            'platform': {n + '_dir': str(ROOT / n) for n in ('apps', 'uploads', 'logs', 'data')},
            'server': {
                'host': '0.0.0.0',
                'port': '8080',
                'app_gateway_port': '8081',
                'app_gateway_origin': origin,
                'secret_key': key or secrets.token_hex(32),
            },
            'docker': {
                'enabled': 'true',
                'agent_socket': '/run/microcapsule-agent/agent.sock',
                'agent_secret': '/run/secrets/microcapsule-agent-secret',
                'instance_id': instance,
                'network_name': 'microcapsule-apps',
                'python_runner_image': tags[2],
            },
        }
    )
    buf = io.StringIO()
    cfg.write(buf)
    write_file(path, buf.getvalue().encode(), uid=APP)
    return (
        f'DOCKER_GID={gid}\nMICROCAPSULE_INSTANCE_ID={instance}\n'
        f'MICROCAPSULE_APP_GATEWAY_ORIGIN={origin}\nMICROCAPSULE_SCHEMA_PREPARED=1\n'
    ).encode()


def snapshot_tree(source, dest, *, contract=None, legacy=False):
    """Copy a quiesced source through anchored directory FDs; never follow a link."""
    links = {}
    metadata = {}

    def walk(directory, target, parts):
        for name in sorted(os.listdir(directory)):
            rel = (*parts, name)
            if (
                legacy == 'persistent'
                and not parts
                and name not in ('config.ini', 'data', 'apps', 'uploads', 'logs')
            ):
                continue
            path = target / name
            info = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if legacy:
                metadata['/'.join(rel)] = [
                    info.st_uid,
                    info.st_gid,
                    stat.S_IMODE(info.st_mode),
                    info.st_mtime_ns,
                ]
            if stat.S_ISLNK(info.st_mode):
                link = os.readlink(name, dir_fd=directory)
                # Linux venv creates this alias even with --copies. Python uses lib/ directly.
                venv_alias = (
                    len(rel) == 4 and rel[0] == 'apps' and rel[-2:] == ('venv', 'lib64') and link == 'lib'
                )
                if legacy and (rel[0] not in ('config.ini', 'data', 'apps', 'uploads', 'logs') or venv_alias):
                    links['/'.join(rel)] = link
                    continue
                if venv_alias:
                    links['/'.join(rel)] = 'lib'
                    continue
                raise Failure('unsafe symlink in persistent data')
            if stat.S_ISDIR(info.st_mode):
                fd = os.open(name, DIR, dir_fd=directory)
                try:
                    require(os.fstat(fd).st_dev == device, 'nested mount in persistent data')
                    path.mkdir(mode=0o700)
                    walk(fd, path, rel)
                finally:
                    os.close(fd)
            else:
                require(stat.S_ISREG(info.st_mode), 'unsafe special file in deployment')
                fd = os.open(name, os.O_RDONLY | NOFOLLOW, dir_fd=directory)
                with os.fdopen(fd, 'rb') as inp, path.open('xb') as out:
                    current = os.fstat(fd)
                    require(
                        stat.S_ISREG(current.st_mode)
                        and current.st_ino == info.st_ino
                        and current.st_dev == device,
                        'source changed during snapshot',
                    )
                    shutil.copyfileobj(inp, out, 1024 * 1024)
                    os.fchmod(out.fileno(), 0o700 if info.st_mode & 0o111 else 0o600)

    if legacy:
        fd = os.open(source, DIR)
        try:
            device = os.fstat(fd).st_dev
            walk(fd, dest, ())
        finally:
            os.close(fd)
    else:
        for name in DATA:
            fd = os.open(source / name, DIR)
            try:
                device = os.fstat(fd).st_dev
                (dest / name).mkdir(mode=0o700)
                walk(fd, dest / name, (name,))
            finally:
                os.close(fd)
    db = dest / 'data/platform.db'
    require(db.is_file(), 'missing SQLite database')
    # Work only on a private copy of the main file AND its WAL/journal from the stopped
    # (or systemd-frozen) service. SQLite may recover its journal without touching production.
    if not legacy:
        validate_database(db, contract)
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        clean = Path(tmp) / 'snapshot.db'
        with contextlib.closing(sqlite3.connect(db)) as src, contextlib.closing(
            sqlite3.connect(clean)
        ) as dst:
            src.backup(dst)
            require(dst.execute('PRAGMA quick_check').fetchone() == ('ok',), 'SQLite integrity check failed')
        if not legacy:
            validate_database(clean, contract)
        for suffix in ('-wal', '-shm', '-journal'):
            Path(str(db) + suffix).unlink(missing_ok=True)
        os.replace(clean, db)
    return {'links': links, 'stat': metadata}


def inventory(base):
    return sorted(base.rglob('*'), key=lambda p: p.relative_to(base).as_posix())


def archive_snapshot(staged, work, kind, tags, images, links=None, *, contract=None):
    name = f'{kind}-{time.strftime("%Y%m%dT%H%M%SZ",time.gmtime())}-{secrets.token_hex(5)}.tar.gz'
    path = work / name
    files = {}
    directories = []
    with tarfile.open(path, 'w:gz', dereference=True, format=tarfile.GNU_FORMAT) as tar:
        for p in inventory(staged):
            rel = p.relative_to(staged).as_posix()
            tar.add(p, rel, recursive=False)
            if p.is_dir():
                directories.append(rel)
            elif p.is_file():
                with p.open('rb') as stream:
                    files[rel] = hexdigest(stream)
        manifest = {
            'schema': 1,
            'kind': kind,
            'tags': tags,
            'images': images,
            'files': files,
            'directories': directories,
            'legacy_metadata': links if kind == 'legacy' else {},
            'venv_aliases': sorted(links['links']) if kind == 'docker' else [],
        }
        meta = work / 'manifest.json'
        meta.write_text(json.dumps(manifest, sort_keys=True))
        tar.add(meta, 'MANIFEST.json', recursive=False)
    with path.open('rb') as stream:
        require(os.fstat(stream.fileno()).st_size <= MAX_ARCHIVE, 'archive size quota exceeded')
        digest = hexdigest(stream)
        stream.seek(0)
        with gzip.GzipFile(fileobj=stream) as zipped, tempfile.TemporaryFile(dir=work) as raw:
            copied = 0
            for block in iter(lambda: zipped.read(1024**2), b''):
                copied += len(block)
                require(copied <= MAX_EXPANDED, 'expanded archive quota exceeded')
                raw.write(block)
            raw_tar_preflight(raw)
            if kind == 'docker':
                # Verify the DB and any SQLite sidecars from the very bytes being published.
                with tempfile.TemporaryDirectory(dir=work) as db_check:
                    verify_archive(raw, tags, kind, database_dir=Path(db_check))
                    validate_database(Path(db_check) / 'platform.db', contract)
            else:
                verify_archive(raw, tags, kind)
    side = Path(str(path) + '.sha256')
    side.write_text(f'{digest}  {name}\n')
    verify_image_ids(images)
    journal(work, published_backup=name)
    # The parent of backups is root-owned. link() creates new names only, so even an
    # app-controlled backups directory cannot trick root into overwriting another file.
    backup = ROOT / 'backups'
    os.link(side, backup / side.name)
    verify_image_ids(images)
    os.link(path, backup / name)
    verify_image_ids(images)
    print('Verified backup', backup / name, flush=True)
    return backup / name


def withdraw_backup(work, name):
    require(Path(name).name == name and name.endswith('.tar.gz'), 'invalid backup publication name')
    directory = os.open(ROOT / 'backups', DIR)
    try:
        for filename in (name, name + '.sha256'):
            source = (work / filename).stat()
            try:
                target = os.stat(filename, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                continue
            require((source.st_dev, source.st_ino) == (target.st_dev, target.st_ino), 'backup publication was replaced')
            os.unlink(filename, dir_fd=directory)
    finally:
        os.close(directory)


def safe_name(name):
    parts = PurePosixPath(name).parts
    require(
        parts
        and '/'.join(parts) == name
        and not name.startswith('/')
        and '..' not in parts
        and '\\' not in name
        and not any(ord(c) < 32 for c in name),
        'unsafe archive member path',
    )
    return parts


def verify_archive(stream, tags, kind='docker', dest=None, database_dir=None):
    seen = set()
    directories = set()
    files = {}
    manifest = None
    with tarfile.open(fileobj=stream, mode='r|') as tar:
        for member in tar:
            name = member.name
            parts = safe_name(name)
            require(
                name not in seen
                and (member.type in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE))
                and not member.sparse
                and member.size >= 0,
                'unsafe or duplicate archive member',
            )
            require(len(seen) < MAX_MEMBERS, 'backup has too many files')
            seen.add(name)
            if name == 'MANIFEST.json':
                require(member.isfile() and member.size <= 64 * 1024**2, 'invalid backup manifest')
                manifest = json.load(tar.extractfile(member))
                continue
            require(kind == 'legacy' or parts[0] in DATA, 'unexpected persistent directory')
            require(len(parts) == 1 or '/'.join(parts[:-1]) in seen, 'missing archive parent')
            if member.isdir():
                directories.add(name)
                if dest:
                    (dest / name).mkdir(mode=0o700)
                continue
            if kind == 'docker':
                require(
                    len(parts) > 1 and (parts[0] != 'secrets' or name == 'secrets/agent-secret'),
                    'invalid persistent file',
                )
            h = hashlib.sha256()
            with contextlib.ExitStack() as stack:
                inp = stack.enter_context(tar.extractfile(member))
                target = dest / name if dest else None
                if database_dir and parts[0] == 'data' and len(parts) == 2 and parts[1] in DATABASE_FILES:
                    target = database_dir / parts[-1]
                out = stack.enter_context(target.open('xb')) if target else None
                for block in iter(lambda: inp.read(1024 * 1024), b''):
                    h.update(block)
                    if out:
                        out.write(block)
                if out:
                    os.fchmod(out.fileno(), 0o700 if member.mode & 0o111 else 0o600)
            files[name] = h.hexdigest()
    require(
        isinstance(manifest, dict)
        and manifest.get('schema') == 1
        and manifest.get('kind') == kind
        and manifest.get('tags') == tags
        and manifest.get('files') == files
        and sorted(directories) == manifest.get('directories'),
        'backup manifest mismatch',
    )
    if kind == 'docker':
        require(
            set(DATA) <= seen
            and {'config/config.ini', 'data/platform.db', 'secrets/agent-secret'} <= files.keys(),
            'incomplete deployment backup',
        )
        for name in manifest.get('venv_aliases', []):
            parts = safe_name(name)
            require(
                len(parts) == 4
                and parts[0] == 'apps'
                and parts[-2:] == ('venv', 'lib64')
                and name not in seen
                and '/'.join((*parts[:-1], 'lib')) in directories,
                'invalid generated venv alias',
            )
            if dest:
                (dest / name).symlink_to('lib')
    return manifest


def set_owners(base):
    # This is a private stage beneath a 0700 root-owned parent, never a live app-controlled tree.
    for name in DATA:
        root = base / name
        owned_dir(root, ADMIN if name == 'secrets' else APP, 0o750 if name in ('apps', 'secrets') else 0o700)
        for p in inventory(root):
            os.chown(p, ADMIN if name == 'secrets' else APP, GROUP, follow_symlinks=False)
            if name == 'secrets' and p.is_file():
                p.chmod(0o440)
            if name == 'apps' and not p.is_symlink():
                p.chmod(0o750 if p.is_dir() or p.stat().st_mode & 0o100 else 0o640)
    require((base / 'secrets/agent-secret').stat().st_size >= 32, 'agent secret is too short')


def stop():
    # Platform shutdown records resume intent and stops managed apps while agent still exists.
    run(compose('stop', '-t', '180', 'platform'))
    run(compose('stop', '-t', '30', 'runtime-agent'))
    running = output(
        [
            DOCKER,
            'ps',
            '-q',
            '--filter',
            'label=io.microcapsule.managed=true',
            '--filter',
            'label=io.microcapsule.instance=' + instance_id(),
        ]
    )
    require(not running, 'managed micro-apps are still running; snapshot aborted')


def instance_id():
    instance = protected_record()['instance']
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read_string(read_regular(ROOT / 'config/config.ini', 1024**2).decode())
    require(
        cfg.get('docker', 'instance_id') == instance,
        'application configuration conflicts with protected instance',
    )
    return instance


def running_services():
    active = set(output(compose('ps', '--status', 'running', '--services')).splitlines())
    require(active <= set(SERVICES), 'unexpected Compose service')
    return tuple(s for s in SERVICES if s in active)


def run_pinned_compose(*args, timeout=600, verify=True):
    record = protected_record()
    with tempfile.TemporaryDirectory(dir=ROOT.parent) as directory:
        path = Path(directory) / 'images.json'
        overrides = {
            'services': {
                service: {'image': record['images'][record['tags'][COMPONENTS.index(service)]]}
                for service in SERVICES
            }
        }
        write_file(path, json.dumps(overrides).encode())
        if verify:
            verify_image_ids(record['images'])
        run([*compose(), '-f', str(path), *args], timeout=timeout)
        if verify:
            verify_image_ids(record['images'])


def up(services=SERVICES, *, verify=True):
    if services:
        if verify:
            verify_image_ids(protected_record()['images'])
        if 'platform' in services:
            record = protected_record()
            runner = record['tags'][2]
            require(local_images([runner])[runner] == record['images'][runner], 'runner tag changed')
        run_pinned_compose(
            'up',
            '-d',
            '--no-build',
            '--pull',
            'never',
            '--wait',
            '--wait-timeout',
            '180',
            *services,
            timeout=240,
            verify=verify,
        )


MIGRATION = 'from app.database import init_db; init_db()'
PREPARE = """
import sys
from app.database import SessionLocal
from app.models.app import MicroApp
from app.services.app_lifecycle import prepare_app_runtime
with SessionLocal() as db:
    query = db.query(MicroApp).order_by(MicroApp.id)
    if sys.argv[1:] == ['oci']:
        query = query.filter_by(runtime_type='oci')
    for app in query:
        prepare_app_runtime(app, db)
"""


def one_off(code, *args):
    run_pinned_compose(
        'run',
        '--rm',
        '--no-deps',
        '--pull',
        'never',
        '-T',
        # This command creates or upgrades the schema; subsequent containers require it.
        *(['-e', 'MICROCAPSULE_SCHEMA_PREPARED='] if code == MIGRATION else []),
        '--entrypoint',
        'python',
        'platform',
        '-c',
        code,
        *args,
        timeout=3600,
    )


def journal(work, **changes):
    path = work / 'recovery.json'
    data = json.loads(read_regular(path, 100000)) if path.exists() else {'schema': 1, 'root': str(ROOT)}
    data.update(changes)
    encoded = json.dumps(data, sort_keys=True).encode()
    require(len(encoded) <= 100000, 'recovery journal capacity exceeded')
    write_file(path, encoded)
    descriptor = os.open(work, DIR)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    return data


def read_journal(work):
    trusted_chain(work / 'recovery.json')
    data = json.loads(read_regular(work / 'recovery.json', 100000))
    require(data.get('schema') == 1 and data.get('root') == str(ROOT), 'invalid recovery journal')
    require(
        data.get('operation') in ('install', 'migrate', 'upgrade', 'restore', 'backup', 'uninstall'),
        'invalid recovery operation',
    )
    return data


def publish(stage, names):
    work = stage.parent
    original = {name: (ROOT / name).exists() for name in names}
    journal(work, publish_names=list(names), original=original, restored=[])
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, (signal.SIGTERM, signal.SIGINT, signal.SIGHUP))
    try:
        for name in names:
            live = ROOT / name
            if original[name]:
                os.rename(live, work / ('old-' + name))
            os.rename(stage / name, live)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)


def recover_directory(work, data, name):
    require(name in (*DATA, '.env', 'compose.yaml', 'deployment.json'), 'invalid recovery directory')
    if name in data['restored']:
        return
    live = ROOT / name
    saved = work / ('old-' + name)
    failed = work / ('failed-' + name)
    if saved.exists():
        if live.exists():
            require(not failed.exists(), 'ambiguous failed deployment directory')
            os.rename(live, failed)
        os.rename(saved, live)
    elif not data['original'][name] and live.exists():
        require(not failed.exists(), 'ambiguous new deployment directory')
        os.rename(live, failed)
    data['restored'].append(name)
    journal(work, restored=data['restored'])


def candidate_up(work):
    global COMPOSE_OVERRIDE
    # A locally cached pre-contract platform would ignore the candidate environment.
    one_off('from app.main import DEPLOYMENT_PROTOCOL; assert DEPLOYMENT_PROTOCOL == 1')
    path = work / 'candidate.json'
    write_file(
        path,
        json.dumps(
            {'services': {'platform': {'environment': {'MICROCAPSULE_DEPLOYMENT_CANDIDATE': '1'}}}}
        ).encode(),
    )
    COMPOSE_OVERRIDE = path
    journal(work, services_started=True)
    try:
        up()
    finally:
        COMPOSE_OVERRIDE = None


def rollback(work):
    require(
        read_journal(work)['phase'] in ('prepared', 'mutating', 'rolling-back', 'rollback-incomplete'),
        'transaction has no rollback decision',
    )
    data = journal(work, phase='rolling-back')
    errors = []
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, signal.SIG_IGN)

    def attempt(name, action):
        try:
            action()
            return True
        except BaseException as exc:
            errors.append(name + ': ' + type(exc).__name__)
            return False

    stopped = True
    if data['operation'] == 'backup' and data.get('published_backup'):
        attempt('withdraw backup', lambda: withdraw_backup(work, data['published_backup']))
    if data.get('services_started'):
        stopped = attempt('stop candidate', lambda: run(compose('stop', '-t', '180', *reversed(SERVICES))))
    if stopped and data['operation'] in ('install', 'migrate') and data.get('services_started'):
        stopped = attempt(
            'remove candidate services', lambda: run(compose('down', '--volumes', '--timeout', '180'))
        )
    directories_ready = stopped
    if stopped:
        journal(work, services_started=False)
        for name in reversed(data.get('publish_names', [])):
            if not attempt('restore ' + name, lambda: recover_directory(work, data, name)):
                directories_ready = False
    reversals = (
        {tag: [image, image] for tag, image in data['images'].items()}
        if data['operation'] not in ('install', 'migrate') else {}
    )
    reversals.update(data.get('changed_tags', {}))
    for tag, value in reversals.items():
        previous, loaded = value
        if previous:
            attempt('restore ' + tag, lambda: run([DOCKER, 'tag', previous, tag]))
        else:
            attempt('remove new ' + tag, lambda: remove_release_tag(tag, loaded))
    if data['operation'] == 'migrate':
        if data.get('legacy_frozen'):
            attempt('thaw legacy service', lambda: run([SYSTEMCTL, 'thaw', UNIT]))
        if data.get('legacy_enabled'):
            attempt('enable legacy service', lambda: run([SYSTEMCTL, 'enable', UNIT]))
        if data.get('legacy_active'):
            attempt('start legacy service', lambda: run([SYSTEMCTL, 'start', UNIT]))
    elif directories_ready and data.get('active') and not data.get('previous_recovered'):
        expected = data.get('previous_apps', [])
        if data.get('restarting_previous') and expected:
            directories_ready = attempt('rearm previous apps', lambda: rearm(expected))
        if directories_ready:
            journal(work, restarting_previous=True)
            if attempt('start previous services', lambda: up(tuple(data['active']), verify=False)):
                if 'platform' not in data['active'] or attempt(
                    'recover previous apps', lambda: check_recovered(expected)
                ):
                    journal(work, previous_recovered=True)
    if errors:
        journal(work, phase='rollback-incomplete', errors=errors)
        raise Failure('rollback incomplete; recovery retained at ' + str(work) + '; retry with --resume')
    journal(work, phase='rolled-back', errors=[])
    print('Rollback completed', file=sys.stderr, flush=True)


def rearm(expected):
    # Stop schedulers/recovery before rearming previously running apps in the committed DB.
    run(compose('stop', '-t', '180', 'platform'))
    one_off(
        """import sys
from app.database import SessionLocal
from app.models.app import MicroApp
with SessionLocal() as db:
    for app_id in sys.argv[1:]:
        app = db.query(MicroApp).filter_by(app_id=app_id).one()
        app.resume_on_start = 1
    db.commit()
""",
        *expected,
    )


def activate(work):
    data = read_journal(work)
    require(data['phase'] == 'activating', 'transaction is not ready for activation')
    # Commit has happened. OCI import and app recovery are retryable forward work;
    # they are never attempted while an old-state rollback is still possible.
    up(('runtime-agent',))
    if data.get('prepare') and not data.get('prepared_apps'):
        remove_managed()
        one_off(PREPARE, *(['oci'] if data['operation'] == 'restore' else []))
        journal(work, prepared_apps=True)
    expected = data.get('expected_apps', [])
    if data.get('starting_platform') and expected:
        rearm(expected)
    journal(work, starting_platform=True)
    up()
    check_recovered(data.get('expected_apps', []))
    journal(work, phase='done')


def remove_release_tag(tag, image):
    current = output([DOCKER, 'image', 'ls', '-q', '--no-trunc', tag])
    if current:
        require(current == image, 'release image tag changed; refusing removal')
        run([DOCKER, 'image', 'rm', tag])


def finish_purge(work):
    data = read_journal(work)
    record = protected_record()
    if data['phase'] == 'uninstalling':
        if record['status'] == 'installed':
            remove_managed()
            run(compose('down', '--volumes', '--timeout', '180'))
            record['status'] = 'uninstalled'
            write_file(ROOT / 'deployment.json', json.dumps(record).encode())
        journal(work, phase='purging')
    require(record['status'] == 'uninstalled', 'purge requires a stopped, uninstalled deployment')
    if data.get('purge_images'):
        for tag, image in data['images'].items():
            remove_release_tag(tag, image)
    if data.get('purge_data'):
        reject_nested_mounts(ROOT, include_root=True)
        allowed = set((*DATA, 'agent-tmp', 'backups', '.env', 'compose.yaml', 'deployment.json', work.name))
        require(set(os.listdir(ROOT)) <= allowed, 'unexpected persistent file; purge refused')
        purge = ROOT.parent / '.microcapsule-docker-purge'
        require(not purge.exists(), 'another data purge needs recovery')
        info = ROOT.stat()
        # Record the exact transaction payload before moving it outside the authorized root.
        allowed_artifacts = {'stage', 'backup', 'manifest.json'}
        if data.get('published_backup'):
            archive = data['published_backup']
            allowed_artifacts.update((archive, archive + '.sha256'))
        artifacts = {}
        for entry in work.iterdir():
            if entry.name != 'recovery.json':
                require(entry.name in allowed_artifacts, 'unrecognized purge recovery file')
                artifact = entry.lstat()
                artifacts[entry.name] = [artifact.st_dev, artifact.st_ino]
        journal(work, phase='purge-data', purge_root=[info.st_dev, info.st_ino],
                purge_artifacts=artifacts, deletion_complete=False)
        finish_data_purge(work)
    else:
        journal(work, phase='done')
        print('Services are removed; persistent data and verified backups remain at', ROOT)


def clear_transaction(work):
    # Keep the completion record available if removing any retained payload fails.
    for path in work.iterdir():
        if path.name == 'recovery.json':
            continue
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
    (work / 'recovery.json').unlink()
    work.rmdir()


def purge_artifact_tree(name, parent, expected):
    """Delete only the recorded directory, through the opened recovery parent."""
    descriptor = os.open(name, DIR, dir_fd=parent)
    try:
        opened = os.fstat(descriptor)
        require([opened.st_dev, opened.st_ino] == expected, 'purge recovery file was replaced')
        # Descend through the verified inode even if its parent entry is renamed.
        # The stdlib fd-based rmtree also refuses symlink swaps in descendants.
        for child in os.listdir(descriptor):
            entry = os.stat(child, dir_fd=descriptor, follow_symlinks=False)
            if stat.S_ISDIR(entry.st_mode):
                shutil.rmtree(child, dir_fd=descriptor)
            else:
                os.unlink(child, dir_fd=descriptor)
        os.fsync(descriptor)
        current = os.stat(name, dir_fd=parent, follow_symlinks=False)
        require([current.st_dev, current.st_ino] == expected, 'purge recovery file was replaced')
        os.rmdir(name, dir_fd=parent)
    finally:
        os.close(descriptor)


def finish_data_purge(work):
    data = read_journal(work)
    require(data['operation'] == 'uninstall' and data['phase'] == 'purge-data', 'invalid data purge record')
    complete = data.get('deletion_complete', False)
    artifacts = data.get('purge_artifacts', {})
    external = ROOT.parent / '.microcapsule-docker-purge'
    require(work == external or work.parent == ROOT, 'unexpected purge recovery directory')
    with contextlib.ExitStack() as handles:
        def directory(path, parent=None):
            fd = os.open(path, DIR, dir_fd=parent)
            handles.callback(os.close, fd)
            return fd

        def identity(info):
            return [info.st_dev, info.st_ino]

        def check_artifacts():
            entries = set(os.listdir(parent)) - {'data', 'recovery.json'}
            require(entries <= artifacts.keys(), 'foreign file in purge recovery directory')
            if not complete:
                require(entries == artifacts.keys(), 'missing purge recovery file')
            for name in entries:
                current = os.stat(name, dir_fd=parent, follow_symlinks=False)
                require(identity(current) == artifacts[name], 'purge recovery file was replaced')
            return entries

        parent = directory(work)
        check_artifacts()
        if os.path.lexists(ROOT):
            root = directory(ROOT)
            require(not complete and identity(os.fstat(root)) == data['purge_root'], 'data purge root was replaced')
            require(not data.get('purge_data_root'), 'moved data purge root is missing')
            require(not os.path.lexists(work / 'data'), 'ambiguous data purge')
            reject_nested_mounts(ROOT, include_root=True)
            if work.parent == ROOT:
                require(not os.path.lexists(external), 'another data purge needs recovery')
                os.rename(work, external)
                work = external
                os.fsync(root)
                os.fsync(directory(ROOT.parent))
            os.rename(ROOT, work / 'data')
            os.fsync(parent)
            os.fsync(directory(ROOT.parent))

        reject_nested_mounts(work, include_root=True)
        if os.path.lexists(work / 'data'):
            moved = directory('data', parent)
            recorded = data.get('purge_data_root', data['purge_root'])
            require(identity(os.fstat(moved)) == recorded == data['purge_root'], 'moved data purge root was replaced')
            if not complete:
                journal(work, purge_data_root=recorded, deletion_complete=False)
                for name in sorted(os.listdir(moved)):
                    entry = os.stat(name, dir_fd=moved, follow_symlinks=False)
                    if stat.S_ISDIR(entry.st_mode):
                        shutil.rmtree(name, dir_fd=moved)
                    else:
                        os.unlink(name, dir_fd=moved)
                os.fsync(moved)
                # Commit deletion of the authorized contents while their empty root
                # still exists. Resume can then finish rmdir or recognize it already ran.
                require(identity(os.stat('data', dir_fd=parent, follow_symlinks=False)) == recorded,
                        'moved data purge root was replaced')
                journal(work, deletion_complete=True)
                complete = True
            require(identity(os.stat('data', dir_fd=parent, follow_symlinks=False)) == recorded,
                    'moved data purge root was replaced')
            os.rmdir('data', dir_fd=parent)
            os.fsync(parent)
        else:
            require(complete and data.get('purge_data_root') == data['purge_root'],
                    'authorized data purge root is missing before completion')

        for name in sorted(check_artifacts()):
            entry = os.stat(name, dir_fd=parent, follow_symlinks=False)
            require(identity(entry) == artifacts[name], 'purge recovery file was replaced')
            if stat.S_ISDIR(entry.st_mode):
                purge_artifact_tree(name, parent, artifacts[name])
            else:
                os.unlink(name, dir_fd=parent)
        require(os.listdir(parent) == ['recovery.json'], 'unexpected remaining purge recovery files')
        os.fsync(parent)
        os.unlink('recovery.json', dir_fd=parent)
        os.fsync(parent)
        work.rmdir()
        os.fsync(directory(work.parent))
    print('Data and local backups purged; recovery requires an external backup')


def snapshot(staged, work, tags, ids, contract):
    metadata = snapshot_tree(ROOT, staged, contract=contract)
    verify_image_ids(ids)
    archive = archive_snapshot(staged, work, 'docker', tags, ids, metadata, contract=contract)
    for name in metadata['links']:
        (staged / name).symlink_to('lib')
    return archive


def legacy_unit():
    require(
        OLD.resolve() == OLD and OLD.is_dir() and UNIT_FILE.resolve() == UNIT_FILE,
        'known systemd deployment is missing',
    )
    for key, wanted in [
        ('LoadState', 'loaded'),
        ('WorkingDirectory', str(OLD)),
        ('FragmentPath', str(UNIT_FILE)),
    ]:
        require(
            output([SYSTEMCTL, 'show', '--property=' + key, '--value', UNIT]) == wanted,
            'unexpected legacy systemd unit or working directory',
        )
    for name in ('apps', 'data', 'uploads', 'logs'):
        require(stat.S_ISDIR((OLD / name).lstat().st_mode), 'unexpected legacy layout')
    require(stat.S_ISREG((OLD / 'config.ini').lstat().st_mode), 'unexpected legacy config')


def legacy_state(action, states):
    result = run([SYSTEMCTL, action, UNIT], check=False)
    value = result.stdout.decode().strip()
    # systemctl on supported hosts prints the state even for a nonzero status.
    if result.returncode == 0:
        return True
    require(value in states, 'unsupported legacy service state')
    return False


def resume_ids(stage):
    with contextlib.closing(sqlite3.connect(stage / 'data/platform.db')) as db:
        cols = {row[1] for row in db.execute('PRAGMA table_info(micro_apps)')}
        if not cols:
            return set()
        resume = ' OR resume_on_start=1' if 'resume_on_start' in cols else ''
        return {r[0] for r in db.execute("SELECT app_id FROM micro_apps WHERE status='running'" + resume)}


def migrate_rows(stage, before):
    with contextlib.closing(sqlite3.connect(stage / 'data/platform.db')) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='micro_apps'").fetchone():
            return []
        cols = {row[1] for row in db.execute('PRAGMA table_info(micro_apps)')}
        expected = []
        resume = 'resume_on_start' if 'resume_on_start' in cols else '0'
        for app_id, status, intent in db.execute(f'SELECT app_id,status,{resume} FROM micro_apps'):
            require(
                re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', app_id) and (stage / 'apps' / app_id).is_dir(),
                'invalid legacy application identity or missing app',
            )
            if status == 'running' or intent or app_id in before:
                expected.append(app_id)
            fields = {
                'storage_path': str(ROOT / 'apps' / app_id),
                'pid': -1,
                'port': 0,
                'runtime_host': '',
                'container_id': '',
                'image_digest': '',
            }
            if app_id in before:
                if 'resume_on_start' in cols:
                    fields['resume_on_start'] = 1
                else:
                    fields['status'] = 'running'
            assign = {k: v for k, v in fields.items() if k in cols}
            db.execute(
                'UPDATE micro_apps SET ' + ','.join(k + '=?' for k in assign) + ' WHERE app_id=?',
                (*assign.values(), app_id),
            )
        db.commit()
        return expected


def check_recovered(expected):
    if expected:
        code = """import sys,time
from app.database import SessionLocal
from app.models.app import MicroApp
wanted=set(sys.argv[1:])
for attempt in range(180):
    with SessionLocal() as db:
        rows=db.query(MicroApp).filter(MicroApp.app_id.in_(wanted)).all()
        if len(rows)==len(wanted) and all(r.status=='running' and r.runtime_host for r in rows):
            sys.exit(0)
        if any(r.status=='error' for r in rows):
            sys.exit(1)
    time.sleep(1)
sys.exit(1)"""
        run(compose('exec', '-T', 'platform', 'python', '-c', code, *expected), timeout=200)


def validate_layer(tar, name, expected, remaining):
    # Docker save uses uncompressed diff IDs even when the containerd blob is gzip.
    with tar.extractfile(name) as source:
        if name.startswith('blobs/'):
            require(name == 'blobs/sha256/' + hexdigest(source), 'image blob digest mismatch')
            source.seek(0)
        compressed = source.read(2) == b'\x1f\x8b'
        source.seek(0)
        digest = hashlib.sha256()
        total = 0
        with contextlib.ExitStack() as stack:
            contents = stack.enter_context(gzip.GzipFile(fileobj=source)) if compressed else source
            raw = stack.enter_context(tempfile.TemporaryFile(dir=ROOT.parent)) if compressed else source
            for block in iter(lambda: contents.read(1024**2), b''):
                total += len(block)
                require(total <= remaining, 'image layer expansion exceeds quota')
                digest.update(block)
                if compressed:
                    raw.write(block)
            require('sha256:' + digest.hexdigest() == expected, 'image layer content digest mismatch')
            raw_tar_preflight(raw, layer=True)
        return total


def image_json(raw, limit):
    require(len(raw) <= limit, 'image JSON exceeds size limit')
    # Bound nesting before the decoder can recurse or allocate nested containers.
    depth = 0
    quoted = escaped = False
    for char in raw.decode('utf-8'):
        if quoted:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in '[{':
            depth += 1
            require(depth <= 32, 'image JSON nesting exceeds limit')
        elif char in ']}':
            depth -= 1

    def invalid_constant(value):
        raise Failure('nonfinite image JSON number')

    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, 'duplicate image JSON field')
            result[key] = value
        return result

    doc = json.loads(raw, parse_constant=invalid_constant, object_pairs_hook=unique_keys)
    pending = [doc]
    count = 0
    while pending:
        value = pending.pop()
        count += 1
        require(count <= 100000, 'image JSON node quota exceeded')
        if isinstance(value, dict):
            require(len(value) <= 10000, 'image JSON object quota exceeded')
            pending.extend(value.keys())
            pending.extend(value.values())
        elif isinstance(value, list):
            require(len(value) <= 10000, 'image JSON array quota exceeded')
            pending.extend(value)
        elif isinstance(value, str):
            require(len(value) <= 65536 and '\0' not in value, 'invalid image JSON string')
        elif isinstance(value, float):
            require(math.isfinite(value), 'nonfinite image JSON number')
        elif type(value) is int:
            require(-(2**63) <= value < 2**64, 'image JSON integer exceeds limit')
    return doc


def validate_image_config(doc):
    require(
        isinstance(doc, dict) and doc.get('os') == 'linux' and doc.get('architecture') == 'amd64',
        'offline image must contain a linux/amd64 Docker configuration',
    )

    def strings(value):
        return isinstance(value, list) and all(isinstance(item, str) for item in value)

    def canonical_fields(obj, fields):
        # Go decodes struct fields case-insensitively. Only accept their wire spelling.
        # Map keys (such as Labels) are data and stay case-sensitive.
        names = {key.replace('_', '').casefold(): key for key in fields}
        folded = {key.casefold() for key in obj}
        require(len(folded) == len(obj), 'duplicate case-insensitive Docker field')
        require(
            all(key == names.get(key.replace('_', '').casefold(), key) for key in obj),
            'noncanonical Docker field',
        )

    scalar_fields = ('variant', 'os.version', 'created', 'author', 'docker_version', 'container', 'parent')
    canonical_fields(doc, (
        *scalar_fields, 'os', 'architecture', 'os.features', 'config', 'container_config', 'rootfs', 'history'
    ))
    for key in scalar_fields:
        require(key not in doc or isinstance(doc[key], str), 'invalid Docker scalar field')
    require('os.features' not in doc or strings(doc['os.features']), 'invalid Docker OS features')
    rootfs = doc.get('rootfs')
    require(isinstance(rootfs, dict), 'invalid Docker rootfs')
    canonical_fields(rootfs, ('type', 'diff_ids', 'base_layer'))

    string_fields = ('WorkingDir', 'User', 'Hostname', 'Domainname', 'Image', 'MacAddress', 'StopSignal')
    bool_fields = (
        'AttachStdin', 'AttachStdout', 'AttachStderr', 'Tty', 'OpenStdin', 'StdinOnce', 'ArgsEscaped', 'NetworkDisabled'
    )
    list_fields = ('Shell', 'OnBuild', 'PortSpecs')
    map_fields = ('Labels', 'ExposedPorts', 'Volumes')
    fields = {
        *string_fields, *bool_fields, *list_fields, *map_fields, 'Env', 'Cmd', 'Entrypoint', 'StopTimeout', 'Healthcheck',
    }
    for key in ('config', 'container_config'):
        if key not in doc and key != 'config':
            continue
        config = doc.get(key)
        require(isinstance(config, dict), 'invalid Docker runtime configuration')
        require(config.keys() <= fields, 'unsupported or noncanonical Docker runtime field')
        require('Env' not in config or strings(config['Env']), 'invalid Docker Env')
        for field in ('Cmd', 'Entrypoint'):
            value = config.get(field)
            require(value is None or isinstance(value, str) or strings(value), 'invalid Docker command')
        for field in string_fields:
            require(field not in config or isinstance(config[field], str), 'invalid Docker string field')
        for field in bool_fields:
            require(field not in config or type(config[field]) is bool, 'invalid Docker boolean field')
        for field in list_fields:
            require(config.get(field) is None or strings(config[field]), 'invalid Docker command list')
        for field in map_fields:
            value = config.get(field)
            require(value is None or isinstance(value, dict), 'invalid Docker map field')
            if value is not None:
                require(
                    all(isinstance(v, str) if field == 'Labels' else v in ({}, None) for v in value.values()),
                    'invalid Docker map value',
                )
        stop = config.get('StopTimeout')
        require(stop is None or type(stop) is int and 0 <= stop < 2**63, 'invalid Docker stop timeout')
        health = config.get('Healthcheck')
        require(health is None or isinstance(health, dict), 'invalid Docker healthcheck')
        if health is not None:
            durations = ('Interval', 'Timeout', 'StartPeriod', 'StartInterval')
            require(
                health.keys() <= {'Test', 'Retries', *durations}, 'unsupported or noncanonical Docker healthcheck field'
            )
            require('Test' not in health or strings(health['Test']), 'invalid Docker healthcheck command')
            for field in durations:
                duration = health.get(field, 0)
                require(type(duration) is int and 0 <= duration < 2**63, 'invalid Docker healthcheck duration')
            retries = health.get('Retries', 0)
            require(type(retries) is int and 0 <= retries < 2**31, 'invalid Docker healthcheck retries')
    history = doc.get('history', [])
    require(isinstance(history, list) and len(history) <= 10000, 'invalid Docker history')
    for entry in history:
        require(isinstance(entry, dict), 'invalid Docker history entry')
        canonical_fields(entry, ('created', 'created_by', 'author', 'comment', 'empty_layer'))
        for key in ('created', 'created_by', 'author', 'comment'):
            require(key not in entry or isinstance(entry[key], str), 'invalid Docker history string')
        require('empty_layer' not in entry or type(entry['empty_layer']) is bool, 'invalid Docker history layer flag')


def image_archives(folder, tags, handles):
    """Hold checked archives open; daemon receives only the inspected bytes via stdin."""
    archives = []
    for component, tag in zip(COMPONENTS, tags):
        path = folder / (component + '.tar')
        stream = private_input(path, handles)
        with tarfile.open(fileobj=stream, mode='r:') as tar:
            names = set()
            for member in tar:
                safe_name(member.name)
                require(
                    member.name not in names
                    and (member.isdir() or member.type in (tarfile.REGTYPE, tarfile.AREGTYPE))
                    and not member.sparse,
                    'unsafe Docker image archive',
                )
                names.add(member.name)

            def metadata(name):
                member = tar.getmember(name)
                require(member.isfile() and member.size <= 16 * 1024**2, 'invalid image metadata')
                return image_json(tar.extractfile(member).read(), 16 * 1024**2)

            manifest = metadata('manifest.json')
            require(
                isinstance(manifest, list)
                and len(manifest) == 1
                and isinstance(manifest[0], dict)
                and manifest[0].get('RepoTags') == [tag],
                'archive must contain exactly the expected versioned image',
            )
            # Docker interprets legacy repositories and OCI index annotations as tags too.
            if 'repositories' in names:
                repo, version = tag.split(':')
                repos = metadata('repositories')
                require(list(repos) == [repo] and list(repos[repo]) == [version], 'unexpected Docker tag')
            if 'index.json' in names:
                index = metadata('index.json')
                descriptors = index.get('manifests', [])
                require(len(descriptors) == 1, 'unexpected OCI image index')
                labels = descriptors[0].get('annotations', {})
                for key in ('org.opencontainers.image.ref.name', 'io.containerd.image.name'):
                    if key in labels:
                        require(labels[key] in (tag, 'docker.io/' + tag), 'unexpected OCI image tag')
            config = manifest[0]['Config']
            require(config in names and tar.getmember(config).isfile(), 'missing image configuration')
            layers = manifest[0]['Layers']
            require(
                isinstance(layers, list) and all(n in names and tar.getmember(n).isfile() for n in layers),
                'missing offline image layer',
            )
            config_member = tar.getmember(config)
            require(config_member.size <= 1024**2, 'image configuration too large')
            raw = tar.extractfile(config_member).read()
            config_doc = image_json(raw, 1024**2)
            validate_image_config(config_doc)
            rootfs = config_doc.get('rootfs', {})
            require(isinstance(rootfs, dict), 'invalid Docker rootfs')
            diffs = rootfs.get('diff_ids')
            require(
                rootfs.get('type') == 'layers'
                and isinstance(diffs, list)
                and len(diffs) == len(layers)
                and all(isinstance(v, str) and re.fullmatch('sha256:[a-f0-9]{64}', v) for v in diffs),
                'invalid Docker rootfs layer inventory',
            )
            digest = 'sha256:' + hashlib.sha256(raw).hexdigest()
            require(
                config in (digest[7:] + '.json', 'blobs/sha256/' + digest[7:]),
                'image config content digest mismatch',
            )
            remaining = MAX_EXPANDED
            for layer, diff in zip(layers, diffs):
                remaining -= validate_layer(tar, layer, diff, remaining)
        stream.seek(0)
        archives.append((tag, digest, stream, tuple(dict.fromkeys(['manifest.json', config, *layers]))))
    return archives


def load_image(archive, work):
    tag, digest, stream, names = archive
    # Feed Docker only the single checked manifest and its config/layers. A secondary
    # containerd OCI index or a legacy repositories map can otherwise introduce extra tags.
    with tempfile.TemporaryFile(dir=work) as clean:
        with tarfile.open(fileobj=stream, mode='r:') as src, tarfile.open(fileobj=clean, mode='w|') as dst:
            # Strip optional foreign-layer sources and other daemon-specific manifest fields.
            manifest = json.load(src.extractfile('manifest.json'))[0]
            body = json.dumps([{key: manifest[key] for key in ('Config', 'RepoTags', 'Layers')}]).encode()
            header = tarfile.TarInfo('manifest.json')
            header.size = len(body)
            dst.addfile(header, io.BytesIO(body))
            for name in names[1:]:
                source = src.getmember(name)
                info = tarfile.TarInfo(name)
                info.size = source.size
                dst.addfile(info, src.extractfile(source))
        clean.seek(0)
        run([DOCKER, 'load'], stdin=clean, timeout=3600)
    require(local_images([tag])[tag] == digest, 'loaded image digest mismatch')


def archive_input(path, tags, ids, handles):
    stream = private_input(path, handles, compressed=True)
    manifest = verify_archive(stream, tags)
    require(manifest.get('images') == ids, 'backup image IDs do not match this installed release')
    stream.seek(0)
    return stream, manifest


def restore_input(incoming, stage, tags, contract):
    stream, manifest = incoming
    stream.seek(0)
    require(verify_archive(stream, tags, dest=stage) == manifest, 'private backup manifest mismatch')
    validate_database(stage / 'data/platform.db', contract)
    restored = configparser.ConfigParser(interpolation=None)
    restored.read_string(read_regular(stage / 'config/config.ini', 1024 * 1024).decode())
    current = configparser.ConfigParser(interpolation=None)
    current.read_string(read_regular(ROOT / 'config/config.ini', 1024 * 1024).decode())
    for section, keys in [
        ('database', ('connection',)),
        ('platform', ('apps_dir', 'data_dir', 'uploads_dir', 'logs_dir')),
        ('server', ('host', 'port', 'app_gateway_port', 'app_gateway_origin')),
        (
            'docker',
            ('enabled', 'agent_socket', 'agent_secret', 'instance_id', 'network_name', 'python_runner_image'),
        ),
    ]:
        for key in keys:
            require(
                restored.get(section, key) == current.get(section, key),
                'backup deployment configuration mismatch',
            )
    set_owners(stage)


def fresh(args, gid, doc, tags, ids, work):
    migrate = args.operation == 'migrate'
    stage = work / 'stage'
    stage.mkdir()
    new_layout(stage)
    expected = []
    try:
        if migrate:
            active = legacy_state('is-active', ('inactive',))
            enabled = legacy_state('is-enabled', ('disabled',))
            before = work / 'legacy-before'
            before.mkdir()
            try:
                if active:
                    journal(work, legacy_frozen=True)
                    run([SYSTEMCTL, 'freeze', UNIT])
                metadata = snapshot_tree(OLD, before, legacy=True)
            finally:
                if active:
                    run([SYSTEMCTL, 'thaw', UNIT])
                    journal(work, legacy_frozen=False)
            archive_snapshot(before, work, 'legacy', tags, ids, metadata)
            journal(work, phase='mutating', legacy_active=active, legacy_enabled=enabled)
            run([SYSTEMCTL, 'stop', UNIT])
            run([SYSTEMCTL, 'disable', UNIT])
            final = work / 'legacy-final'
            final.mkdir()
            snapshot_tree(OLD, final, legacy='persistent')
            os.rename(final / 'config.ini', stage / 'config/config.ini')
            for name in ('apps', 'uploads', 'logs', 'data'):
                (stage / name).rmdir()
                os.rename(final / name, stage / name)
            expected = migrate_rows(stage, resume_ids(before))
        env = configure(stage, tags, gid, legacy=migrate)
        set_owners(stage)
        write_file(stage / '.env', env)
        write_file(stage / 'compose.yaml', json.dumps(doc, indent=2).encode())
        deployment_record(stage, tags, ids, 'default')
        journal(work, phase='mutating')
        publish(stage, (*DATA, '.env', 'compose.yaml', 'deployment.json'))
        one_off(MIGRATION)
        validate_database(ROOT / 'data/platform.db', release_schema())
        candidate_up(work)
        verify_image_ids(ids)
        journal(work, phase='activating', expected_apps=expected, prepare=migrate)
    except BaseException:
        if read_journal(work)['phase'] in ('prepared', 'mutating'):
            rollback(work)
        raise
    activate(work)


def replace(args, gid, tags, ids, new_doc, new_tags, work, archives, incoming, installed_contract):
    stage = work / 'stage'
    stage.mkdir()
    saved = work / 'backup'
    saved.mkdir()
    if incoming:
        restore_input(incoming, stage, tags, installed_contract)
    # Do not overwrite a different release's pre-existing tag when changing versions.
    previous_tags = dict(ids)
    for tag, digest, *_ in archives:
        if tag not in ids:
            prior = output([DOCKER, 'image', 'ls', '-q', '--no-trunc', tag])
            require(prior in ('', digest), 'release would overwrite an unrelated tag')
            previous_tags[tag] = prior
    active = running_services()
    journal(work, active=list(active))
    try:
        journal(work, phase='mutating')
        stop()
        require(local_images(tags) == ids, 'release image tag changed while quiescing services')
        snapshot(saved, work, tags, ids, installed_contract)
        verify_image_ids(ids)
        journal(work, previous_apps=sorted(resume_ids(saved)))
        if args.operation == 'backup':
            up(active)
            verify_image_ids(ids)
            journal(work, phase='done')
            return
        if args.operation == 'uninstall':
            # From this point managed-container removal must always resume forward.
            journal(work, phase='uninstalling')
            return
        if archives:
            changed_tags = {}
            for archive in archives:
                tag, digest, *_ = archive
                changed_tags[tag] = [previous_tags[tag], digest]
                journal(work, changed_tags=changed_tags)
                load_image(archive, work)
            loaded = {tag: digest for tag, digest, *_ in archives}
            verify_image_ids(loaded)
            for name in DATA:
                os.rename(saved / name, stage / name)
            instance = instance_id()
            env = configure(stage, new_tags, gid, instance=instance)
            set_owners(stage)
            write_file(stage / '.env', env)
            write_file(stage / 'compose.yaml', json.dumps(new_doc, indent=2).encode())
            deployment_record(stage, new_tags, loaded, instance)
            verify_image_ids(loaded)
        expected = sorted(resume_ids(stage))
        names = (*DATA, '.env', 'compose.yaml', 'deployment.json') if archives else DATA
        publish(stage, names)
        if archives:
            one_off(MIGRATION)
        validate_database(ROOT / 'data/platform.db', release_schema() if archives else installed_contract)
        candidate_up(work)
        verify_image_ids(loaded if archives else ids)
        journal(
            work, phase='activating', expected_apps=expected, prepare=bool(incoming) or new_tags[2] != tags[2]
        )
    except BaseException:
        if read_journal(work)['phase'] in ('prepared', 'mutating'):
            rollback(work)
        raise
    activate(work)


def remove_managed():
    instance = instance_id()
    ids = output(
        [
            DOCKER,
            'ps',
            '-aq',
            '--no-trunc',
            '--filter',
            'label=io.microcapsule.managed=true',
            '--filter',
            'label=io.microcapsule.instance=' + instance,
        ]
    ).splitlines()
    for cid in ids:
        require(re.fullmatch('[0-9a-f]{64}', cid), 'invalid container ID')
        info = json.loads(output([DOCKER, 'container', 'inspect', cid]))
        require(isinstance(info, list) and len(info) == 1, 'ambiguous managed container')
        obj = info[0]
        labels = obj['Config']['Labels']
        app_id = labels.get('io.microcapsule.app_id', '')
        name = '/' + 'mc-app-' + instance + '-' + app_id
        require(
            obj['Id'] == cid
            and not obj['State']['Running']
            and re.fullmatch('[a-z0-9][a-z0-9-]*', app_id)
            and obj['Name'] in (name, name + '-prepare')
            and labels.get('io.microcapsule.managed') == 'true'
            and labels.get('io.microcapsule.instance') == instance,
            'unexpected managed container identity',
        )
        run([DOCKER, 'container', 'rm', cid])  # refuses running containers, never force


def trusted_target():
    preflight_state()
    record = protected_record()
    instance_id()
    doc, tags = topology(ROOT / 'compose.yaml')
    require(tags == record['tags'], 'installed image policy mismatch')
    contract = record.get('schema_contract')
    require(contract and record.get('release_id'), 'installed schema contract is missing; migrate the protected record with the installed release before proceeding')
    require(
        record['release_id'] == release_id(tags, record['images'], contract)
        and isinstance(contract.get('tables'), dict) and contract['tables']
        and type(contract.get('user_version')) is int
        and isinstance(contract.get('alembic_heads'), list)
        and type(contract.get('alembic_optional')) is bool,
        'invalid installed release schema contract',
    )
    return doc, record


def resume_transaction(args, work):
    if not (work / 'recovery.json').exists():
        trusted_chain(work, file=False)
        require(args.resume and not args.check and not any(work.iterdir()), 'missing recovery journal')
        work.rmdir()
        return
    data = read_journal(work)
    require(args.operation == data['operation'], 'resume using the original operation')
    require(not args.check, '--check cannot resume a transaction')
    if data['phase'] in ('activating', 'done', 'rolled-back'):
        if data['phase'] == 'activating':
            activate(work)
    elif data['phase'] in ('uninstalling', 'purging', 'purge-data'):
        if data.get('purge_images') or data.get('purge_data'):
            require(args.confirm, 'purge recovery requires --confirm')
        if data['phase'] == 'purge-data':
            finish_data_purge(work)
            return
        finish_purge(work)
    else:
        rollback(work)
    if work.exists():
        clear_transaction(work)


def main():
    args = parse_args()
    validate_package()
    os.umask(0o077)
    require(ROOT.parent.resolve() == ROOT.parent, 'unsafe installation parent')
    trusted_chain(ROOT.parent, file=False)
    lock = os.open(ROOT.parent, DIR)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failure('another deployment operation is active') from None
        gid = preflight()
        reject_nested_mounts(ROOT, include_root=args.operation == 'uninstall' and args.purge_data)
        pending = list(ROOT.glob('.transaction-*')) if ROOT.exists() else []
        external = ROOT.parent / '.microcapsule-docker-purge'
        if external.exists():
            pending.append(external)
        if pending:
            require(
                len(pending) == 1 and args.resume,
                'interrupted transaction; use the original command with --resume',
            )
            resume_transaction(args, pending[0])
            return
        require(not args.resume, 'no retained transaction to resume')
        doc, tags = topology(TEMPLATE)
        installed = (ROOT / 'deployment.json').exists()
        if args.operation == 'uninstall' and not ROOT.exists():
            print('Already uninstalled')
            return
        if installed:
            _, record = trusted_target()
            old_tags = record['tags']
            ids = record['images']
            if record['status'] == 'installed':
                containers = verify_installed_images(record)
            else:
                require(
                    record['status'] == 'uninstalled' and args.operation in ('install', 'uninstall'),
                    'deployment is uninstalled; reinstall exact local images first',
                )
                require(not running_services(), 'uninstalled deployment has running services')
                containers = {}
        else:
            old_tags = tags
            ids = local_images(tags)
            containers = {}
        if args.operation in ('install', 'migrate'):
            if installed:
                require(
                    args.operation == 'install' and tags == old_tags, 'deployment already exists; use upgrade'
                )
                if record['status'] == 'uninstalled':
                    require(local_images(old_tags) == ids, 'reinstall requires the original local images')
                    if not args.check:
                        record['status'] = 'installed'
                        write_file(ROOT / 'deployment.json', json.dumps(record).encode())
                if not args.check:
                    up()
                return
            require(
                not output(
                    [DOCKER, 'ps', '-aq', '--filter', 'label=com.docker.compose.project=microcapsule']
                ),
                'existing MicroCapsule containers conflict with installation',
            )
            if ROOT.exists():
                require(set(os.listdir(ROOT)) <= {'agent-tmp', 'backups'}, 'refusing existing data')
            if args.operation == 'migrate':
                legacy_unit()
                reject_nested_mounts(OLD)
        else:
            require(installed, 'no installed Docker deployment')
        with contextlib.ExitStack() as handles:
            archives = image_archives(args.release, tags, handles) if args.operation == 'upgrade' else []
            incoming = (
                archive_input(args.archive, old_tags, ids, handles) if args.operation == 'restore' else None
            )
            if installed and (record['status'] == 'installed' or args.operation == 'uninstall' and args.purge_data):
                # Before stopping writers or changing images, validate only private bytes,
                # including committed WAL/journal content. The stopped snapshot rechecks them.
                with tempfile.TemporaryDirectory(dir=ROOT.parent) as directory:
                    for name in DATABASE_FILES:
                        source = ROOT / 'data' / name
                        if os.path.lexists(source):
                            with regular(source) as inp, (Path(directory) / name).open('xb') as out:
                                shutil.copyfileobj(inp, out, 1024**2)
                    validate_database(Path(directory) / 'platform.db', record['schema_contract'])
            if incoming and args.check:
                checked = Path(handles.enter_context(tempfile.TemporaryDirectory(dir=ROOT.parent)))
                restore_input(incoming, checked, old_tags, record['schema_contract'])
            if args.check:
                print('Preflight passed')
                return
            if not installed:
                owned_dir(ROOT, ADMIN, 0o700)
                owned_dir(ROOT / 'backups', APP, 0o700)
                owned_dir(ROOT / 'agent-tmp', AGENT, 0o700)
            work = Path(tempfile.mkdtemp(prefix='.transaction-', dir=ROOT))
            journal(
                work,
                phase='prepared',
                operation=args.operation,
                images=ids,
                instance=record['instance'] if installed else 'default',
                active=[],
                containers=containers,
                purge_images=getattr(args, 'purge_images', False),
                purge_data=getattr(args, 'purge_data', False),
            )
            try:
                if args.operation in ('install', 'migrate'):
                    fresh(args, gid, doc, tags, ids, work)
                elif args.operation == 'uninstall' and record['status'] == 'uninstalled':
                    journal(work, phase='purging')
                else:
                    replace(args, gid, old_tags, ids, doc, tags, work, archives, incoming, record['schema_contract'])
                if args.operation == 'uninstall':
                    finish_purge(work)
            except BaseException:
                if work.exists():
                    phase = read_journal(work)['phase']
                    if phase in ('prepared', 'rolled-back'):
                        clear_transaction(work)
                    else:
                        print(
                            'Recovery retained at '
                            + str(work)
                            + '; retry the original operation with --resume',
                            file=sys.stderr,
                            flush=True,
                        )
                elif external.exists():
                    print('Recovery retained at ' + str(external), file=sys.stderr, flush=True)
                raise
            if work.exists():
                clear_transaction(work)
    finally:
        os.close(lock)


def reject_nested_mounts(path, include_root=False):
    # rmtree does not follow symlinks but would descend into a bind mount, even on
    # the same device. mountinfo escapes whitespace in mount points.
    with MOUNTS.open() as mounts:
        for line in mounts:
            mount = Path(re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), line.split()[4]))
            require(
                (not include_root or mount != path) and path not in mount.parents,
                'nested mount; destructive purge refused',
            )


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='operation', required=True)
    for op in ('install', 'migrate', 'upgrade', 'backup', 'restore', 'uninstall'):
        sub = subs.add_parser(op)
        sub.add_argument('--check', action='store_true', help='read-only preflight')
        sub.add_argument('--resume', action='store_true', help='resume a retained recovery transaction')
        if op == 'upgrade':
            sub.add_argument(
                'release', nargs='?', type=Path, help='directory with three image .tar and .tar.sha256 files'
            )
        if op == 'restore':
            sub.add_argument('archive', nargs='?', type=Path)
        if op in ('restore', 'uninstall'):
            sub.add_argument('--confirm', action='store_true')
        if op == 'uninstall':
            sub.add_argument('--purge-data', action='store_true')
            sub.add_argument('--purge-images', action='store_true')
    args = parser.parse_args()
    if (
        not args.resume
        and args.operation in ('restore', 'upgrade')
        and not getattr(args, 'archive', None)
        and not getattr(args, 'release', None)
    ):
        parser.error('a backup archive or release directory is required')
    if (
        not args.check
        and (
            args.operation == 'restore'
            or (args.operation == 'uninstall' and (args.purge_data or args.purge_images))
        )
        and not args.confirm
    ):
        parser.error('destructive replacement or purge requires --confirm')
    return args


def interrupted(signum, frame):
    raise Failure('deployment interrupted')


if __name__ == "__main__":
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, interrupted)
    try:
        main()
    except Failure as exc:
        sys.exit(str(exc))
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        sqlite3.Error,
        tarfile.TarError,
        EOFError,
        subprocess.SubprocessError,
        configparser.Error,
    ) as exc:
        # File names and parsed config lines may contain private user data.
        sys.exit(
            'Deployment failed ('
            + type(exc).__name__
            + '); check filesystem, archive and service prerequisites'
        )
