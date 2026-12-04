"""Persistent, independently revocable platform-session primitives."""

from __future__ import annotations

import datetime
import ipaddress
import secrets
from typing import Optional

from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.config import settings
from app.models.auth_session import AuthSession
from app.models.user import User


UTC = datetime.timezone.utc
SESSION_LIFETIME = datetime.timedelta(hours=12)
SESSION_IDLE_TIMEOUT = datetime.timedelta(minutes=30)
SESSION_TOUCH_INTERVAL = datetime.timedelta(seconds=60)


def _policy_durations():
    lifetime = datetime.timedelta(seconds=getattr(settings, "session_lifetime_seconds", 43200))
    idle = datetime.timedelta(seconds=getattr(settings, "session_idle_seconds", 1800))
    touch = datetime.timedelta(seconds=getattr(settings, "session_touch_seconds", 60))
    return lifetime, idle, touch


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(UTC)


def _as_utc(value: datetime.datetime) -> datetime.datetime:
    """Normalize SQLite's naive UTC values and aware values for safe comparisons."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _clean_text(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(char for char in value if char >= " " and char != "\x7f")[:limit]


def _request_ip(request: object) -> str:
    # Keep proxy handling centralized in auth.get_client_ip while avoiding a module
    # import cycle during application startup.
    try:
        from app.services.auth import get_client_ip

        value = get_client_ip(request)  # type: ignore[arg-type]
        return str(ipaddress.ip_address(value))[:64]
    except (AttributeError, TypeError, ValueError):
        return "unknown"


def create_session(
    db: Session,
    user: User,
    request: object,
    now: Optional[datetime.datetime] = None,
) -> AuthSession:
    """Create a pending database session; the caller owns commit/rollback."""
    current = _as_utc(now or _utc_now())
    lifetime, _idle, _touch = _policy_durations()
    headers = getattr(request, "headers", {}) or {}
    user_agent = _clean_text(headers.get("user-agent", ""), 512)
    session = AuthSession(
        session_id=secrets.token_urlsafe(32),
        user_id=user.id,
        created_at=current,
        expires_at=current + lifetime,
        last_seen_at=current,
        client_ip=_request_ip(request),
        user_agent=user_agent,
        device_label=user_agent[:128],
        password_version=user.password_version or 1,
    )
    db.add(session)
    db.flush()
    return session


def validate_session(
    db: Session,
    session_id: object,
    user: User,
    now: Optional[datetime.datetime] = None,
) -> Optional[AuthSession]:
    """Return a live session only when every platform-session invariant holds."""
    if not isinstance(session_id, str) or not 1 <= len(session_id) <= 64:
        return None
    session = db.get(AuthSession, session_id)
    if session is None or session.user_id != user.id or session.revoked_at is not None:
        return None
    current = _as_utc(now or _utc_now())
    lifetime, idle_timeout, _touch = _policy_durations()
    created_at = _as_utc(session.created_at)
    expires_at = _as_utc(session.expires_at)
    last_seen_at = _as_utc(session.last_seen_at)
    if current >= expires_at or current >= created_at + lifetime:
        return None
    if current >= last_seen_at + idle_timeout:
        return None
    password_version = user.password_version or 1
    if session.password_version != password_version:
        return None
    return session


def touch_session(
    db: Session,
    session: AuthSession,
    now: Optional[datetime.datetime] = None,
) -> bool:
    """Update activity at most once per write interval; the caller owns commit."""
    current = _as_utc(now or _utc_now())
    _lifetime, _idle, touch_interval = _policy_durations()
    threshold = current - touch_interval
    if _as_utc(session.last_seen_at) > threshold:
        return False
    updated = db.query(AuthSession).filter(
        AuthSession.session_id == session.session_id,
        AuthSession.revoked_at.is_(None),
        AuthSession.last_seen_at <= threshold,
    ).update({AuthSession.last_seen_at: current}, synchronize_session=False)
    if updated != 1:
        db.expire(session, ["last_seen_at"])
        return False
    set_committed_value(session, "last_seen_at", current)
    return True


def revoke_session(
    db: Session,
    session: AuthSession,
    *,
    reason: str,
    revoked_by_user_id: Optional[int] = None,
    now: Optional[datetime.datetime] = None,
) -> bool:
    """Idempotently revoke one session; the caller owns commit."""
    if session.revoked_at is not None:
        return False
    session.revoked_at = _as_utc(now or _utc_now())
    session.revoked_reason = _clean_text(reason, 64) or "revoked"
    session.revoked_by_user_id = revoked_by_user_id
    db.flush()
    return True


def revoke_user_sessions(
    db: Session,
    user_id: int,
    *,
    reason: str,
    revoked_by_user_id: Optional[int] = None,
    exclude_session_id: Optional[str] = None,
    now: Optional[datetime.datetime] = None,
) -> int:
    """Revoke every active session for a user, optionally preserving one session."""
    query = db.query(AuthSession).filter(
        AuthSession.user_id == user_id,
        AuthSession.revoked_at.is_(None),
    )
    if exclude_session_id is not None:
        query = query.filter(AuthSession.session_id != exclude_session_id)
    sessions = query.all()
    current = _as_utc(now or _utc_now())
    for session in sessions:
        session.revoked_at = current
        session.revoked_reason = _clean_text(reason, 64) or "revoked"
        session.revoked_by_user_id = revoked_by_user_id
    if sessions:
        db.flush()
    return len(sessions)
