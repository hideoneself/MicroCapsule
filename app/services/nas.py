import base64
import hashlib
import json
import logging
import os
import shutil
import socket
import subprocess
import tempfile
import threading
from pathlib import Path

from cryptography.fernet import Fernet
from app.config import settings
from app.database import SessionLocal, utcnow
from app.models.nas import Nas
from app.services.nas_policy import ROOT, mounted, validate

lock = threading.RLock()
queue = Path('/run/microcapsule-nas')
logger = logging.getLogger('microcapsule.nas')


def system_dependencies():
    """Return actionable host prerequisites without reading NAS credentials."""
    missing = [name for name in ('mount.cifs', 'mount.nfs4', 'systemctl')
               if shutil.which(name) is None]
    for path in ('/usr/local/lib/microcapsule-nas/mount.py',
                 '/usr/local/lib/microcapsule-nas/nas_policy.py',
                 '/etc/systemd/system/microcapsule-nas-action.service',
                 '/etc/polkit-1/rules.d/49-microcapsule-nas.rules',
                 '/etc/tmpfiles.d/microcapsule-nas.conf'):
        if not Path(path).is_file():
            missing.append(path)
    if not queue.is_dir():
        missing.append(str(queue))
    return missing


def reachable(row, timeout=2):
    port = 445 if row.protocol == 'smb' else 2049
    try:
        with socket.create_connection((row.host, port), timeout=timeout):
            return True
    except (OSError, TimeoutError):
        return False


def failure_reason(row, error=None):
    """Keep diagnostics bounded and never copy transport errors or SMB secrets."""
    if system_dependencies():
        return '服务器缺少 NAS 挂载组件或辅助服务'
    if not reachable(row):
        return '无法连接 NAS 共享端口，请检查网络和 NAS 服务'
    if isinstance(error, ValueError):
        return 'NAS 挂载来源或专属目录无效，请检查共享路径和权限'
    return 'NAS 挂载失败，请检查共享路径、凭据和辅助服务日志'


def record_status(db, row, *, error='', recovered=False):
    row.last_checked_at = utcnow()
    row.last_error = error
    if recovered:
        row.last_recovered_at = row.last_checked_at
    db.commit()


def cipher():
    key = hashlib.sha256(b'microcapsule/nas/v1\0' + settings.secret_key.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def operate(row, action):
    with lock:
        d = row.public()
        if mounted(d) == (action == 'mount'):
            return
        d.update(action=action, password=cipher().decrypt(row.secret.encode()).decode()
                 if row.secret and action == 'mount' else 'unused')
        validate(d)
        request = queue/'request'
        with tempfile.NamedTemporaryFile('w',dir=queue,delete=False) as f:
            json.dump(d,f,ensure_ascii=False)
        os.replace(f.name, request)
        try:
            subprocess.run(['/usr/bin/systemctl','--no-ask-password','start',
                            'microcapsule-nas-action.service'],check=True,timeout=40)
            if mounted(d) != (action == 'mount'):
                raise RuntimeError
        finally:
            request.unlink(missing_ok=True)


def storage_dir(row):
    if not row.enabled or not mounted(row.public()):
        raise ValueError('NAS 未挂载，已阻止启动')
    # Only a direct child of the verified share may be exposed.
    path = ROOT / row.key / ('app-' + hashlib.sha256(row.app_id.encode()).hexdigest())
    if path.is_symlink():
        raise ValueError("拒绝链接目录")
    if not row.readonly:
        path.mkdir(mode=0o700,exist_ok=True)
    if not mounted(row.public()):
        raise ValueError("挂载已失效")
    if path.is_symlink() or not path.is_dir():
        raise ValueError('NAS 专属目录缺失或无效')
    return path


def inject(args, app_id):
    with SessionLocal() as db:
        row = db.query(Nas).filter_by(app_id=app_id).first()
        if row is not None:
            path = storage_dir(row)
            i = args.index('--')
            args[i:i] = ['--ro-bind' if row.readonly else '--bind',str(path),'/storage',
                         '--setenv','MICROAPP_STORAGE_PATH','/storage']


def recover(start_apps, stop):
    if settings.docker_enabled:
        start_apps()
        return
    first = True
    while not stop.is_set():
        try:
            with SessionLocal() as db:
                for row in db.query(Nas).filter_by(enabled=True).all():
                    with lock:
                        db.refresh(row)
                        if row.enabled:
                            try:
                                was_mounted = mounted(row.public())
                                if not reachable(row):
                                    record_status(db, row, error=failure_reason(row))
                                    continue
                                operate(row,'mount')
                                record_status(db, row, recovered=bool(row.last_error) or not was_mounted)
                            except Exception as error:
                                record_status(db, row, error=failure_reason(row, error))
                                logger.warning('NAS 自动挂载失败 %s: %s',row.key,row.last_error)
        except Exception:
            logger.exception('NAS 状态检查失败')
        if first:
            first = False
            if not stop.is_set():
                threading.Thread(target=start_apps, daemon=True,name='app-recovery').start()
        stop.wait(60)
