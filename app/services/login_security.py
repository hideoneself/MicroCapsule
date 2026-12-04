"""Persistent account lockout and IP login-rate protection."""

from __future__ import annotations

import datetime
import ipaddress
import re
from dataclasses import dataclass

from sqlalchemy import case, delete, or_, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.auth_session import AccountLoginSecurity, IpLoginWindow


UTC = datetime.timezone.utc
_USERNAME_KEY = re.compile(r"^[A-Za-z0-9_]{3,32}$")


def _utc(value: datetime.datetime | None = None) -> datetime.datetime:
    current = value or datetime.datetime.now(UTC)
    if current.tzinfo is None:
        return current.replace(tzinfo=UTC)
    return current.astimezone(UTC)


def normalize_username(username: object) -> str:
    """Return the bounded key used by the platform's ASCII username policy."""
    if not isinstance(username, str):
        raise ValueError("invalid username")
    candidate = username.strip()
    if not _USERNAME_KEY.fullmatch(candidate):
        raise ValueError("invalid username")
    return candidate.lower()


def normalize_client_ip(client_ip: object) -> str:
    if not isinstance(client_ip, str):
        raise ValueError("invalid client IP")
    try:
        return str(ipaddress.ip_address(client_ip.strip()))
    except ValueError as exc:
        raise ValueError("invalid client IP") from exc


@dataclass(frozen=True)
class SecurityPolicy:
    account_failure_limit: int = 5
    account_lock_seconds: int = 15 * 60
    ip_attempt_limit: int = 10
    ip_window_seconds: int = 60
    retention_seconds: int = 30 * 24 * 60 * 60
    prune_batch_size: int = 500

    def __post_init__(self) -> None:
        bounds = (
            ("account_failure_limit", self.account_failure_limit, 3, 20),
            ("account_lock_seconds", self.account_lock_seconds, 60, 24 * 60 * 60),
            ("ip_attempt_limit", self.ip_attempt_limit, 3, 100),
            ("ip_window_seconds", self.ip_window_seconds, 10, 60 * 60),
            ("retention_seconds", self.retention_seconds, 60 * 60, 365 * 24 * 60 * 60),
            ("prune_batch_size", self.prune_batch_size, 1, 5000),
        )
        for name, value, lower, upper in bounds:
            if isinstance(value, bool) or not isinstance(value, int) or not lower <= value <= upper:
                raise ValueError(f"{name} must be between {lower} and {upper}")

    @classmethod
    def from_settings(cls, settings: object) -> "SecurityPolicy":
        return cls(
            account_failure_limit=getattr(settings, "login_account_failure_limit", 5),
            account_lock_seconds=getattr(settings, "login_account_lock_seconds", 900),
            ip_attempt_limit=getattr(settings, "login_ip_attempt_limit", 10),
            ip_window_seconds=getattr(settings, "login_ip_window_seconds", 60),
            retention_seconds=getattr(settings, "login_security_retention_seconds", 2592000),
            prune_batch_size=getattr(settings, "login_security_prune_batch_size", 500),
        )


@dataclass(frozen=True)
class LoginDecision:
    account_allowed: bool
    ip_allowed: bool
    account_unlocked: bool = False

    @property
    def allowed(self) -> bool:
        return self.account_allowed and self.ip_allowed


def _consume_ip_sqlite(
    db: Session, client_ip: str, policy: SecurityPolicy, now: datetime.datetime
) -> int:
    cutoff = now - datetime.timedelta(seconds=policy.ip_window_seconds)
    table = IpLoginWindow.__table__
    new_window = table.c.window_started_at <= cutoff
    statement = sqlite_insert(table).values(
        client_ip=client_ip,
        window_started_at=now,
        attempt_count=1,
        last_attempt_at=now,
    )
    statement = statement.on_conflict_do_update(
        index_elements=[table.c.client_ip],
        set_={
            "window_started_at": case((new_window, now), else_=table.c.window_started_at),
            "attempt_count": case((new_window, 1), else_=table.c.attempt_count + 1),
            "last_attempt_at": now,
        },
    ).returning(table.c.attempt_count)
    return int(db.execute(statement).scalar_one())


def _consume_ip_generic(
    db: Session, client_ip: str, policy: SecurityPolicy, now: datetime.datetime
) -> int:
    row = db.execute(
        select(IpLoginWindow).where(IpLoginWindow.client_ip == client_ip).with_for_update()
    ).scalar_one_or_none()
    cutoff = now - datetime.timedelta(seconds=policy.ip_window_seconds)
    if row is None:
        row = IpLoginWindow(
            client_ip=client_ip, window_started_at=now, attempt_count=1,
            last_attempt_at=now,
        )
        try:
            # The savepoint preserves the caller's transaction if another worker
            # wins the absent-row insertion race.
            with db.begin_nested():
                db.add(row)
                db.flush()
            return 1
        except IntegrityError:
            row = db.execute(
                select(IpLoginWindow)
                .where(IpLoginWindow.client_ip == client_ip)
                .with_for_update()
            ).scalar_one()
    elif _utc(row.window_started_at) <= cutoff:
        row.window_started_at = now
        row.attempt_count = 1
        row.last_attempt_at = now
    else:
        row.attempt_count += 1
        row.last_attempt_at = now
    db.flush()
    return row.attempt_count


def check_login_allowed(
    db: Session,
    username: object,
    client_ip: object,
    policy: SecurityPolicy,
    now: datetime.datetime | None = None,
) -> LoginDecision:
    """Atomically consume one IP attempt and evaluate/reset account lock state."""
    current = _utc(now)
    ip_key = normalize_client_ip(client_ip)
    dialect = db.get_bind().dialect.name
    if dialect == "sqlite":
        attempt_count = _consume_ip_sqlite(db, ip_key, policy, current)
    else:
        attempt_count = _consume_ip_generic(db, ip_key, policy, current)

    try:
        username_key = normalize_username(username)
    except ValueError:
        # Invalid usernames can never map to an account, but the request still
        # consumes the shared IP budget.
        return LoginDecision(
            account_allowed=True,
            ip_allowed=attempt_count <= policy.ip_attempt_limit,
        )

    # An expired lock begins a fresh failure sequence at the exact boundary.
    unlock_result = db.execute(
        update(AccountLoginSecurity)
        .where(
            AccountLoginSecurity.username_key == username_key,
            AccountLoginSecurity.locked_until.is_not(None),
            AccountLoginSecurity.locked_until <= current,
        )
        .values(
            consecutive_failures=0,
            first_failed_at=None,
            locked_until=None,
            updated_at=current,
        )
        .execution_options(synchronize_session=False)
    )
    account = db.get(AccountLoginSecurity, username_key, populate_existing=True)
    account_allowed = not (
        account is not None
        and account.locked_until is not None
        and _utc(account.locked_until) > current
    )
    return LoginDecision(
        account_allowed=account_allowed,
        ip_allowed=attempt_count <= policy.ip_attempt_limit,
        account_unlocked=(unlock_result.rowcount or 0) == 1,
    )


def _record_failure_sqlite(
    db: Session, username_key: str, policy: SecurityPolicy, now: datetime.datetime
) -> tuple[int, datetime.datetime | None]:
    table = AccountLoginSecurity.__table__
    next_count = table.c.consecutive_failures + 1
    lock_until = now + datetime.timedelta(seconds=policy.account_lock_seconds)
    statement = sqlite_insert(table).values(
        username_key=username_key,
        consecutive_failures=1,
        first_failed_at=now,
        locked_until=None,
        updated_at=now,
    )
    statement = statement.on_conflict_do_update(
        index_elements=[table.c.username_key],
        set_={
            "consecutive_failures": next_count,
            "first_failed_at": case(
                (table.c.consecutive_failures == 0, now),
                else_=table.c.first_failed_at,
            ),
            "locked_until": case(
                (next_count >= policy.account_failure_limit, lock_until),
                else_=table.c.locked_until,
            ),
            "updated_at": now,
        },
    ).returning(table.c.consecutive_failures, table.c.locked_until)
    count, locked_until = db.execute(statement).one()
    return int(count), locked_until


def _record_failure_generic(
    db: Session, username_key: str, policy: SecurityPolicy, now: datetime.datetime
) -> tuple[int, datetime.datetime | None]:
    row = db.execute(
        select(AccountLoginSecurity)
        .where(AccountLoginSecurity.username_key == username_key)
        .with_for_update()
    ).scalar_one_or_none()
    if row is None:
        row = AccountLoginSecurity(
            username_key=username_key, consecutive_failures=0, updated_at=now
        )
        try:
            with db.begin_nested():
                db.add(row)
                db.flush()
        except IntegrityError:
            row = db.execute(
                select(AccountLoginSecurity)
                .where(AccountLoginSecurity.username_key == username_key)
                .with_for_update()
            ).scalar_one()
    if row.consecutive_failures == 0:
        row.first_failed_at = now
    row.consecutive_failures += 1
    if row.consecutive_failures >= policy.account_failure_limit:
        row.locked_until = now + datetime.timedelta(seconds=policy.account_lock_seconds)
    row.updated_at = now
    db.flush()
    return row.consecutive_failures, row.locked_until


def record_login_failure(
    db: Session,
    username: object,
    policy: SecurityPolicy,
    now: datetime.datetime | None = None,
) -> AccountLoginSecurity:
    """Atomically record a credential failure; the caller owns commit/rollback."""
    current = _utc(now)
    username_key = normalize_username(username)
    if db.get_bind().dialect.name == "sqlite":
        _record_failure_sqlite(db, username_key, policy, current)
    else:
        _record_failure_generic(db, username_key, policy, current)
    return db.get(AccountLoginSecurity, username_key, populate_existing=True)


def record_login_success(
    db: Session, username: object, now: datetime.datetime | None = None
) -> None:
    """Reset account failures inside the caller's token-issuance transaction."""
    current = _utc(now)
    username_key = normalize_username(username)
    db.execute(
        update(AccountLoginSecurity)
        .where(AccountLoginSecurity.username_key == username_key)
        .values(
            consecutive_failures=0,
            first_failed_at=None,
            locked_until=None,
            updated_at=current,
        )
        .execution_options(synchronize_session=False)
    )


def prune_login_security(
    db: Session,
    policy: SecurityPolicy,
    now: datetime.datetime | None = None,
) -> int:
    """Delete at most one configured batch of inactive security records."""
    current = _utc(now)
    cutoff = current - datetime.timedelta(seconds=policy.retention_seconds)
    ip_keys = list(db.scalars(
        select(IpLoginWindow.client_ip)
        .where(IpLoginWindow.last_attempt_at < cutoff)
        .order_by(IpLoginWindow.last_attempt_at, IpLoginWindow.client_ip)
        .limit(policy.prune_batch_size)
    ))
    deleted = 0
    if ip_keys:
        deleted += db.execute(
            delete(IpLoginWindow).where(
                IpLoginWindow.client_ip.in_(ip_keys),
                IpLoginWindow.last_attempt_at < cutoff,
            ).execution_options(synchronize_session=False)
        ).rowcount or 0
    remaining = policy.prune_batch_size - deleted
    if remaining > 0:
        username_keys = list(db.scalars(
            select(AccountLoginSecurity.username_key)
            .where(
                AccountLoginSecurity.updated_at < cutoff,
                or_(
                    AccountLoginSecurity.locked_until.is_(None),
                    AccountLoginSecurity.locked_until <= current,
                ),
            )
            .order_by(AccountLoginSecurity.updated_at, AccountLoginSecurity.username_key)
            .limit(remaining)
        ))
        if username_keys:
            deleted += db.execute(
                delete(AccountLoginSecurity).where(
                    AccountLoginSecurity.username_key.in_(username_keys),
                    AccountLoginSecurity.updated_at < cutoff,
                    or_(
                        AccountLoginSecurity.locked_until.is_(None),
                        AccountLoginSecurity.locked_until <= current,
                    ),
                ).execution_options(synchronize_session=False)
            ).rowcount or 0
    return deleted
