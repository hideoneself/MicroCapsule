"""Unified report creation and download with application and report grants."""
from pathlib import Path
from threading import Semaphore, Thread
from datetime import timedelta
import shutil
import os
import tempfile
import urllib.request
import zipfile
import io

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db, utcnow, SessionLocal
from app.models.app import MicroApp
from app.models.report import ReportFile, ReportGrant
from app.models.user import User
from app.services.auth import require_password_changed
from app.services.app_access import require_access
from app.services.auth import create_app_access_token

router = APIRouter(prefix='/api/reports', tags=['报表中心'])
MAX_XLSX = 25 * 1024 * 1024
REPORT_RETENTION_DAYS = 7
_slots = Semaphore(2)


class GrantInput(BaseModel):
    app_id: str
    user_id: int
    can_generate: bool
    can_download: bool


class GenerateInput(BaseModel):
    app_id: str
    title: str = Field(min_length=1, max_length=128)


def permission(db, user, app, operation):
    require_access(db, user, app)
    if user.role == 'admin' or user.id == app.owner_id:
        return
    grant = db.query(ReportGrant).filter_by(app_id=app.app_id, user_id=user.id).first()
    if not grant or not getattr(grant, operation):
        raise HTTPException(403, '没有此报表的权限')


def store():
    root = Path(settings.data_dir) / 'reports'
    root.mkdir(mode=0o700, exist_ok=True)
    if root.is_symlink() or root.stat().st_mode & 0o077:
        raise HTTPException(503, '报表存储不可用')
    return root


def center_allowed(db, user):
    if user.role == 'admin':
        return True
    apps = db.query(MicroApp).filter_by(owner_id=user.id, report_enabled=True).first()
    if apps:
        return True
    grants = db.query(ReportGrant).filter_by(user_id=user.id).all()
    for grant in grants:
        if not (grant.can_generate or grant.can_download):
            continue
        app = db.query(MicroApp).filter_by(app_id=grant.app_id).first()
        if app and app.report_enabled:
            try:
                require_access(db, user, app)
                return True
            except HTTPException:
                pass
    return False


def require_center(db, user):
    if not center_allowed(db, user):
        raise HTTPException(403, '没有报表中心权限')


@router.get('/access')
def center_access(db: Session = Depends(get_db), user: User = Depends(require_password_changed)):
    return {'allowed': center_allowed(db, user)}


@router.get('/catalog')
def catalog(db: Session = Depends(get_db), user: User = Depends(require_password_changed)):
    require_center(db, user)
    result = []
    for app in db.query(MicroApp).filter_by(execution_mode='service', report_enabled=True).all():
        if app.runtime_type != 'python' and app.runtime_type != 'oci':
            continue
        try:
            permission(db, user, app, 'can_generate')
        except HTTPException:
            continue
        result.append({'app_id': app.app_id, 'name': app.name, 'running': app.status == 'running'})
    return result


@router.put('/grants')
def set_grant(value: GrantInput, db: Session = Depends(get_db), user: User = Depends(require_password_changed)):
    if user.role != 'admin':
        raise HTTPException(403)
    app = db.query(MicroApp).filter_by(app_id=value.app_id).first()
    target = db.get(User, value.user_id)
    if not app or not target:
        raise HTTPException(404)
    if not app.report_enabled:
        raise HTTPException(409, '此应用未声明报表生成功能')
    grant = db.query(ReportGrant).filter_by(app_id=app.app_id, user_id=target.id).first()
    if not grant:
        grant = ReportGrant(app_id=app.app_id, user_id=target.id)
        db.add(grant)
    grant.can_generate, grant.can_download = value.can_generate, value.can_download
    db.commit()
    return {'ok': True}


@router.get('/grants/{app_id}')
def get_grants(app_id: str, db: Session = Depends(get_db), user: User = Depends(require_password_changed)):
    if user.role != 'admin':
        raise HTTPException(403)
    return [{'user_id': row.user_id, 'can_generate': row.can_generate, 'can_download': row.can_download} for row in db.query(ReportGrant).filter_by(app_id=app_id).all()]


@router.get('')
def list_reports(page: int | None = None, page_size: int = 20,
                 db: Session = Depends(get_db), user: User = Depends(require_password_changed)):
    require_center(db, user)
    query = db.query(ReportFile).order_by(ReportFile.id.desc())
    if user.role != 'admin':
        query = query.filter_by(user_id=user.id)
    visible_apps = []
    for app in db.query(MicroApp).all():
        try:
            permission(db, user, app, 'can_download')
            visible_apps.append(app.app_id)
        except HTTPException:
            continue
    query = query.filter(ReportFile.app_id.in_(visible_apps))
    if page is not None:
        if page < 1 or not 1 <= page_size <= 100:
            raise HTTPException(422, '分页参数无效')
        total = query.count()
        rows = query.offset((page - 1) * page_size).limit(page_size).all()
    else:
        rows = query.limit(100).all()
    result = []
    for row in rows:
        result.append({'id': row.id, 'app_id': row.app_id, 'title': row.title, 'status': row.status, 'created_at': row.created_at.isoformat(), 'filename': row.filename})
    return {'items': result, 'total': total, 'page': page, 'page_size': page_size} if page is not None else result


def _generate_report(report_id, port, token):
    try:
        request = urllib.request.Request(
            f'http://127.0.0.1:{port}/report.xlsx',
            headers={'Authorization': 'Bearer ' + token},
        )
        with urllib.request.urlopen(request, timeout=300) as response:
            content = response.read(MAX_XLSX + 1)
        if len(content) > MAX_XLSX or not zipfile.is_zipfile(io.BytesIO(content)):
            raise ValueError('invalid xlsx')
        root = store()
        folder = root / str(report_id)
        folder.mkdir(mode=0o700)
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as output:
            output.write(content)
            temporary = output.name
        os.chmod(temporary, 0o600)
        os.replace(temporary, folder / 'report.xlsx')
        with SessionLocal() as db:
            row = db.get(ReportFile, report_id)
            if row and row.status == 'generating':
                row.filename = f'report-{row.id}.xlsx'
                row.status = 'completed'
                row.completed_at = utcnow()
                db.commit()
    except Exception:
        with SessionLocal() as db:
            row = db.get(ReportFile, report_id)
            if row and row.status == 'generating':
                row.status = 'failed'
                row.completed_at = utcnow()
                db.commit()
    finally:
        _slots.release()


@router.post('', status_code=202)
def generate(value: GenerateInput, db: Session = Depends(get_db), user: User = Depends(require_password_changed)):
    app = db.query(MicroApp).filter_by(app_id=value.app_id).first()
    if not app:
        raise HTTPException(404)
    permission(db, user, app, 'can_generate')
    if not app.report_enabled:
        raise HTTPException(409, '此应用未声明报表生成功能')
    if app.status != 'running' or not 1 <= int(app.port or 0) <= 65535 or app.execution_mode != 'service':
        raise HTTPException(409, '报表应用未运行')
    if not _slots.acquire(blocking=False):
        raise HTTPException(429, '报表生成队列已满，请稍后重试')
    try:
        token = create_app_access_token({
            'id': user.id, 'username': user.username, 'role': user.role,
            'password_version': user.password_version,
        }, app.app_id)
        row = ReportFile(app_id=app.app_id, user_id=user.id, title=value.title, filename='', status='generating')
        db.add(row)
        db.commit()
        Thread(target=_generate_report, args=(row.id, int(app.port), token), daemon=True,
               name=f'report-{row.id}').start()
        return {'id': row.id, 'status': 'generating'}
    except Exception:
        _slots.release()
        raise


def prune_reports():
    cutoff = utcnow().replace(tzinfo=None) - timedelta(days=REPORT_RETENTION_DAYS)
    with SessionLocal() as db:
        rows = (db.query(ReportFile).filter(ReportFile.status.in_(['completed', 'failed']),
                                           ReportFile.completed_at < cutoff)
                .order_by(ReportFile.id).limit(100).all())
        for row in rows:
            folder = store() / str(row.id)
            if folder.is_dir() and not folder.is_symlink():
                shutil.rmtree(folder)
            db.delete(row)
        db.commit()


def interrupt_reports():
    with SessionLocal() as db:
        rows = db.query(ReportFile).filter_by(status='generating').all()
        for row in rows:
            row.status = 'failed'
            row.completed_at = utcnow()
        db.commit()


@router.get('/{report_id}/download')
def download(report_id: int, db: Session = Depends(get_db), user: User = Depends(require_password_changed)):
    row = db.get(ReportFile, report_id)
    if not row or row.status != 'completed':
        raise HTTPException(404)
    app = db.query(MicroApp).filter_by(app_id=row.app_id).first()
    if not app:
        raise HTTPException(404)
    permission(db, user, app, 'can_download')
    if user.role != 'admin' and row.user_id != user.id:
        raise HTTPException(403)
    path = store() / str(row.id) / 'report.xlsx'
    if path.is_symlink() or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, filename=row.filename, media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
