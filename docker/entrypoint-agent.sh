#!/bin/sh
set -eu
case "$#:${1:-}" in
    0:) ;;
    1:--healthcheck) ;;
    *) echo 'Only the fixed runtime-agent service or --healthcheck is supported' >&2; exit 2 ;;
esac
exec /usr/local/bin/python - "$@" <<'PYTHON'
import fcntl
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import sys
import tempfile
import time

from app.runtime_protocol import REQUEST_ID_HEADER, SIGNATURE_HEADER, TIMESTAMP_HEADER, sign_request

SOCKET_DIR = Path('/run/microcapsule-agent')
SOCKET = SOCKET_DIR / 'agent.sock'
SECRET = Path('/run/secrets/microcapsule-agent-secret')
APPS = Path('/opt/microcapsule-docker/apps')
SCRATCH = Path('/opt/microcapsule-docker/agent-tmp')


def healthcheck():
    # Health remains authenticated; never add an anonymous endpoint or print HMACs.
    timestamp = int(time.time())
    request_id = secrets.token_hex(32)
    signature = sign_request(SECRET.read_bytes(), 'GET', '/v1/health', timestamp, request_id, b'')
    connection = http.client.HTTPConnection('localhost', timeout=2)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(2)
        sock.connect(str(SOCKET))
        connection.sock = sock
        connection.request('GET', '/v1/health', headers={
            TIMESTAMP_HEADER: str(timestamp), REQUEST_ID_HEADER: request_id, SIGNATURE_HEADER: signature})
        response = connection.getresponse()
        if response.status != 200 or json.loads(response.read(4096)) != {'ok': True}:
            raise ValueError()
    finally:
        connection.close()
        sock.close()


def startup():
    if os.getuid() != 10002 or os.getgid() != 10001:
        raise ValueError()
    if (os.environ['MICROCAPSULE_APPS_ROOT'] != str(APPS)
            or os.environ['MICROCAPSULE_DOCKER_SOCKET'] != '/var/run/docker.sock'
            or os.environ['MICROCAPSULE_AGENT_SECRET_FILE'] != str(SECRET)
            or os.environ['TMPDIR'] != str(SCRATCH)
            or os.environ['MICROCAPSULE_NETWORK_NAME'] != 'microcapsule-apps'
            or os.environ['MICROCAPSULE_RUNNER_IMAGE'] != 'microcapsule/python-runner:3.12-1.1.0'
            or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,31}', os.environ['MICROCAPSULE_INSTANCE_ID'])):
        raise ValueError()
    for directory in (APPS, SOCKET_DIR, SCRATCH):
        info = directory.stat()
        if directory.resolve() != directory or not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o002:
            raise ValueError()
    info = SCRATCH.stat()
    if info.st_uid != 10002 or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError()
    with tempfile.TemporaryFile(dir=SCRATCH):
        pass  # Anonymous import snapshots can use up to 4 GiB of disk, not tmpfs.
    info = SOCKET_DIR.stat()
    if info.st_uid != 10002 or info.st_gid != 10001 or stat.S_IMODE(info.st_mode) != 0o770:
        raise ValueError()
    with tempfile.TemporaryFile(dir=SOCKET_DIR):
        pass
    info = SECRET.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o027 or len(SECRET.read_bytes()) < 32:
        raise ValueError()
    docker_socket = Path('/var/run/docker.sock')
    if not stat.S_ISSOCK(docker_socket.stat().st_mode) or not os.access(docker_socket, os.R_OK | os.W_OK):
        raise ValueError()
    # Validate the same strict production policy before touching a stale socket.
    from app.runtime_agent import app_from_environment
    app_from_environment()
    # A lock shared by all launches prevents a restart from deleting a live peer.
    lock_fd = os.open(SOCKET_DIR / 'agent.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.set_inheritable(lock_fd, True)  # Retain the lock for the fixed service lifetime.
    try:
        info = SOCKET.lstat()
    except FileNotFoundError:
        info = None
    if info is not None:
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError()
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            probe.settimeout(1)
            try:
                probe.connect(str(SOCKET))
            except ConnectionRefusedError:
                current = SOCKET.lstat()
                if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
                    raise ValueError()
                SOCKET.unlink()
            else:
                raise ValueError()
        finally:
            probe.close()
    os.umask(0o027)
    os.execv(sys.executable, [sys.executable, '-m', 'app.runtime_agent', '--uds', str(SOCKET)])


try:
    healthcheck() if sys.argv[1:] else startup()
except Exception:
    raise SystemExit('runtime-agent health/configuration check failed') from None
PYTHON
