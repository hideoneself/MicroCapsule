"""Deny-by-default app access and one-time launch credentials."""
import hashlib
import secrets
import time
from urllib.parse import urlsplit

from fastapi import HTTPException
from jose import JWTError, jwt
from sqlalchemy import or_
from app.config import settings
from app.models.app import MicroApp, AppAccessGrant, AppLaunchTicket
from app.models.user import User

SESSION_TYPE = 'app_session'
SESSION_SECONDS = 8 * 3600


def explicit_permission(grant):
    """Serialize only the persisted grant, independently of inherent rights."""
    if grant is None:
        return 'none'
    return 'manage' if grant.can_manage else 'access'


def lock_permission_apps(db, app_ids):
    """Both grant writers lock apps in ID order, then the affected user rows.

    Authentication has already read this session. Start a fresh transaction so
    the catalog is read after taking the locks, including on repeatable-read DBs.
    SQLite reserves its writer slot up front because it ignores FOR UPDATE.
    """
    db.rollback()
    if db.get_bind().dialect.name == 'sqlite':
        from sqlalchemy import text
        connection = db.connection()
        if not connection.connection.driver_connection.in_transaction:
            connection.execute(text('BEGIN IMMEDIATE'))
        else:
            # Modern sqlite transaction mode may already have issued BEGIN.
            connection.execute(text('UPDATE users SET id=id WHERE 1=0'))
    else:
        db.connection(execution_options={'isolation_level': 'READ COMMITTED'})
    return db.query(MicroApp).filter(MicroApp.app_id.in_(app_ids)).order_by(
        MicroApp.app_id).with_for_update().all()


def can_access(db, user, app):
    if user.role == 'admin' or (user.role == 'developer' and user.id == app.owner_id):
        return True
    return db.query(AppAccessGrant).filter_by(app_id=app.app_id, user_id=user.id).first() is not None


def require_access(db, user, app):
    if not can_access(db, user, app):
        raise HTTPException(403, '没有此微应用的访问权限，请联系平台管理员授权')


def can_manage(db, user, app):
    if user.role == 'admin' or (user.role == 'developer' and user.id == app.owner_id):
        return True
    grant = db.query(AppAccessGrant).filter_by(app_id=app.app_id, user_id=user.id).first()
    return bool(grant and grant.can_manage)


def require_manage(db, user, app):
    if not can_manage(db, user, app):
        raise HTTPException(403, '没有此微应用的管理权限，请联系平台管理员授权')


def visible_apps(query, user):
    if user.role == 'admin':
        return query
    granted = (AppAccessGrant.app_id == MicroApp.app_id) & (AppAccessGrant.user_id == user.id)
    from sqlalchemy import exists
    allowed = exists().where(granted)
    if user.role == 'developer':
        allowed = or_(MicroApp.owner_id == user.id, allowed)
    return query.filter(allowed)


def gateway_origin(request):
    configured = settings.app_gateway_origin.strip().rstrip('/')
    host = request.url.hostname or ''
    if ':' in host:
        host = '[' + host + ']'
    origin = configured or f'{request.url.scheme}://{host}:{settings.app_gateway_port}'
    parsed = urlsplit(origin)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname or
            parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment):
        raise HTTPException(503, '微应用访问地址配置无效')
    def identity(url):
        return (url.scheme, url.hostname, url.port or (443 if url.scheme == 'https' else 80))
    if identity(parsed) == identity(urlsplit(str(request.base_url))):
        raise HTTPException(503, '微应用访问地址必须与平台使用不同源')
    if request.url.scheme == 'https' and parsed.scheme != 'https':
        raise HTTPException(503, 'HTTPS 平台需配置独立的 HTTPS 微应用访问地址')
    return origin


def issue_ticket(db, user, app):
    now = int(time.time())
    db.query(AppLaunchTicket).filter(AppLaunchTicket.expires_at < now).delete()
    raw = secrets.token_urlsafe(32)
    db.add(AppLaunchTicket(digest=hashlib.sha256(raw.encode()).hexdigest(),
                          user_id=user.id, app_id=app.app_id,
                          password_version=user.password_version or 1, expires_at=now + 60))
    db.commit()
    return raw


def consume_ticket(db, raw, app_id):
    if not raw or len(raw) > 128:
        raise HTTPException(401, '访问凭据无效或已过期，请从平台重新打开')
    digest = hashlib.sha256(raw.encode()).hexdigest()
    ticket = db.query(AppLaunchTicket).filter_by(digest=digest, app_id=app_id).first()
    if ticket is None or ticket.expires_at < time.time():
        raise HTTPException(401, '访问凭据无效或已过期，请从平台重新打开')
    user_id, pwdv = ticket.user_id, ticket.password_version
    removed = db.query(AppLaunchTicket).filter_by(digest=digest, app_id=app_id).delete()
    db.commit()
    if removed != 1:
        raise HTTPException(401, '访问凭据已使用，请从平台重新打开')
    return checked_user(db, user_id, pwdv, app_id)


def checked_user(db, user_id, pwdv, app_id):
    user = db.get(User, user_id)
    if user is None or (user.password_version or 1) != pwdv:
        raise HTTPException(401, '登录状态已失效，请从平台重新打开')
    if not user.password_changed:
        raise HTTPException(403, '请先修改默认密码')
    app = db.query(MicroApp).filter_by(app_id=app_id).first()
    if app is None:
        raise HTTPException(404, '微应用不存在')
    require_access(db, user, app)
    return user


def make_session(user, app_id):
    return jwt.encode({'typ': SESSION_TYPE, 'authv': 2, 'sub': str(user.id),
                       'app_id': app_id, 'pwdv': user.password_version or 1,
                       'exp': int(time.time()) + SESSION_SECONDS}, settings.secret_key, algorithm='HS256')


def session_user(db, raw, app_id):
    try:
        payload = jwt.decode(raw, settings.secret_key, algorithms=['HS256'], options={'require_exp': True})
        if payload.get('typ') != SESSION_TYPE or payload.get('authv') != 2 or payload.get('app_id') != app_id:
            raise ValueError('wrong scope')
        user_id = int(payload['sub'])
    except (JWTError, ValueError, KeyError, TypeError):
        raise HTTPException(401, '请从平台重新打开此微应用')
    return checked_user(db, user_id, payload.get('pwdv'), app_id)


def user_info(user):
    return dict(id=user.id, username=user.username, role=user.role,
                password_version=user.password_version or 1)
