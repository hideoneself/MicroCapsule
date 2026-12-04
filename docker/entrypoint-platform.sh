#!/bin/sh
set -eu
case "$#:${1:-}" in
    0:) ;;
    1:--healthcheck) ;;
    *) echo 'Only the fixed platform service or --healthcheck is supported' >&2; exit 2 ;;
esac
exec /usr/local/bin/python - "$@" <<'PYTHON'
import configparser
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tempfile
from urllib.parse import urlsplit

ROOT = Path('/opt/microcapsule-docker')
CONFIG = ROOT / 'config/config.ini'
SECRET = Path('/run/secrets/microcapsule-agent-secret')
SOCKET = '/run/microcapsule-agent/agent.sock'


def healthcheck():
    config = configparser.ConfigParser()
    if not config.read(CONFIG):
        raise ValueError()
    origin = config.get('server', 'app_gateway_origin', fallback='')
    host = urlsplit(origin).netloc if origin else '127.0.0.1:8081'
    for port, headers in ((8080, {}), (8081, {'Host': host})):
        connection = http.client.HTTPConnection('127.0.0.1', port, timeout=2)
        try:
            connection.request('GET', '/healthz', headers=headers)
            response = connection.getresponse()
            if response.status != 200 or json.loads(response.read(4096)).get('status') != 'ok':
                raise ValueError()
        finally:
            connection.close()


def startup():
    candidate = os.environ.get('MICROCAPSULE_DEPLOYMENT_CANDIDATE')
    prepared = os.environ.get('MICROCAPSULE_SCHEMA_PREPARED')
    if candidate is not None and (candidate != '1' or prepared != '1'):
        raise ValueError()
    if prepared:
        # Import performs the exact prepared contract and immutable DB checks
        # before mount probes, config generation, or the platform launcher.
        from app.config import settings
    if os.getuid() != 10001 or os.getgid() != 10001:
        raise ValueError()
    for directory in ('config', 'apps', 'data', 'uploads', 'logs', 'backups'):
        path = ROOT / directory
        info = path.stat()
        if (path.resolve() != path or not stat.S_ISDIR(info.st_mode)
                or info.st_mode & stat.S_IWOTH):
            raise ValueError()
        if candidate is None:
            with tempfile.TemporaryFile(dir=path):
                pass  # Verify actual mount writability, including a read-only rootfs.
    info = SECRET.stat()
    if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o027
            or len(SECRET.read_bytes()) < 32):
        raise ValueError()
    instance = os.environ['MICROCAPSULE_INSTANCE_ID']
    runner = os.environ['MICROCAPSULE_RUNNER_IMAGE']
    network = os.environ['MICROCAPSULE_NETWORK_NAME']
    origin = os.environ.get('MICROCAPSULE_APP_GATEWAY_ORIGIN', '')
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,31}', instance):
        raise ValueError()
    if network != 'microcapsule-apps' or runner != 'microcapsule/python-runner:3.12-1.1.0':
        raise ValueError()
    if origin:
        parsed = urlsplit(origin)
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname
                or parsed.username or parsed.password or parsed.path not in ('', '/')
                or parsed.query or parsed.fragment or '%' in origin):
            raise ValueError()
        parsed.port  # Reject malformed ports before writing the persistent file.
    config = configparser.ConfigParser()
    expected = {
        'database': {'connection': 'sqlite:////opt/microcapsule-docker/data/platform.db'},
        'platform': {name + '_dir': str(ROOT / name) for name in ('apps', 'uploads', 'logs', 'data')},
        'server': {'host': '0.0.0.0', 'port': '8080', 'app_gateway_port': '8081', 'app_gateway_origin': origin},
        'docker': {'enabled': 'true', 'agent_socket': SOCKET, 'agent_secret': str(SECRET),
                   'instance_id': instance, 'network_name': network, 'python_runner_image': runner},
    }
    if not CONFIG.exists():
        if prepared:
            raise ValueError()
        config.read_dict(expected)
        config.set('server', 'secret_key', secrets.token_hex(32))
        # Write complete content before exposing the first persistent config.
        descriptor, temporary = tempfile.mkstemp(prefix='.config-', dir=CONFIG.parent)
        try:
            with os.fdopen(descriptor, 'w') as stream:
                config.write(stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.link(temporary, CONFIG)  # Never replace a concurrently provided file.
        finally:
            os.unlink(temporary)
    info = CONFIG.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or not os.access(CONFIG, os.W_OK):
        raise ValueError()
    if not config.read(CONFIG):
        raise ValueError()
    for section, fields in expected.items():
        for key, value in fields.items():
            if config.get(section, key, fallback=None) != value:
                raise ValueError()
    key = config.get('server', 'secret_key', fallback='')
    if len(key) < 32 or key in {'microcapsule-secret-key-change-in-production', 'microcapsule-dev-key'}:
        raise ValueError()
    info = Path(SOCKET).stat()
    if not stat.S_ISSOCK(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o660:
        raise ValueError()
    os.umask(0o027)
    os.execv(sys.executable, [sys.executable, '-m', 'app.run'])


try:
    healthcheck() if sys.argv[1:] else startup()
except Exception:
    # Credentials, configuration contents and exception diagnostics stay private.
    raise SystemExit('platform health/configuration check failed') from None
PYTHON
