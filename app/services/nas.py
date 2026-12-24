import base64
import hashlib
import json
import logging
import os
import subprocess
import tempfile
import threading
from pathlib import Path

from cryptography.fernet import Fernet
from app.config import settings
from app.database import SessionLocal
from app.models.nas import Nas
from app.services.nas_policy import ROOT, mounted, validate

lock = threading.RLock()
queue = Path('/run/microcapsule-nas')
logger = logging.getLogger('microcapsule.nas')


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
                                operate(row,'mount')
                            except Exception:
                                logger.warning('NAS 自动挂载失败 %s',row.key)
        except Exception:
            logger.exception('NAS 状态检查失败')
        if first:
            first = False
            if not stop.is_set():
                threading.Thread(target=start_apps, daemon=True,name='app-recovery').start()
        stop.wait(60)
