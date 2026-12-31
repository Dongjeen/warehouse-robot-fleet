"""Users and refresh sessions in the database."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .. import audit
from ..config import Settings
from ..models import ROLES, RefreshSession, User
from . import passwords, tokens

log = logging.getLogger("auth")
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,31}$")
REUSE_GRACE_S = 10  # two tabs refreshing at the same moment is not an attack


class AuthError(Exception):
    def __init__(self, message: str, status: int = 401) -> None:
        super().__init__(message)
        self.status = status


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def user_dict(u: User) -> dict:
    return {"username": u.username, "role": u.role, "disabled": u.disabled,
            "created_at": u.created_at.isoformat() if u.created_at else None,
            "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None}


async def get_user(db: AsyncSession, username: str) -> User | None:
    return (await db.execute(select(User).where(User.username == username.lower()))).scalar_one_or_none()


async def create_user(db: AsyncSession, s: Settings, username: str, password: str, role: str) -> User:
    username = username.lower()
    if not USERNAME_RE.match(username):
        raise AuthError("user name: 2-32 characters, a-z 0-9 . _ -", 400)
    if role not in ROLES:
        raise AuthError(f"role must be one of {', '.join(ROLES)}", 400)
    if (why := passwords.check_strength(password)) is not None:
        raise AuthError(f"password: {why}", 400)
    if await get_user(db, username) is not None:
        raise AuthError("that user name is taken", 409)
    user = User(username=username, role=role, password_hash=passwords.hash_password(password, s.password_iterations))
    db.add(user)
    await db.flush()
    await audit.record(db, audit.current_actor(), "user.create", f"user:{username}", {"role": role})
    return user


async def update_user(db: AsyncSession, s: Settings, username: str, *, role: str | None = None,
                      disabled: bool | None = None, password: str | None = None, acting: str) -> User:
    user = await get_user(db, username)
    if user is None:
        raise AuthError("user not found", 404)
    changes: dict = {}
    if user.username == acting and (disabled or (role is not None and role != "admin")):
        raise AuthError("you can't disable yourself or take away your own admin role", 409)
    if role is not None and role != user.role:
        if role not in ROLES:
            raise AuthError(f"role must be one of {', '.join(ROLES)}", 400)
        changes["role"] = [user.role, role]
        user.role = role
    if disabled is not None and disabled != user.disabled:
        changes["disabled"] = disabled
        user.disabled = disabled
    if password is not None:
        if (why := passwords.check_strength(password)) is not None:
            raise AuthError(f"password: {why}", 400)
        user.password_hash = passwords.hash_password(password, s.password_iterations)
        changes["password"] = "changed"
    if changes:
        # a new role, a disabled account or a new password ends every open login of that user
        await revoke_all(db, user.id, reason="user_changed")
        await audit.record(db, acting, "user.update", f"user:{user.username}", changes)
    return user


async def authenticate(db: AsyncSession, s: Settings, username: str, password: str) -> User:
    user = await get_user(db, username)
    if user is None:
        passwords.dummy_verify(password, s.password_iterations)
        raise AuthError("unknown_user")
    if not passwords.verify_password(password, user.password_hash):
        raise AuthError("wrong_password")
    if user.disabled:
        raise AuthError("disabled")
    if passwords.needs_rehash(user.password_hash, s.password_iterations):
        user.password_hash = passwords.hash_password(password, s.password_iterations)
    user.last_login_at = utcnow()
    return user


async def start_session(db: AsyncSession, s: Settings, user: User) -> tuple[str, RefreshSession]:
    token, digest = tokens.new_refresh_token()
    now = utcnow()
    row = RefreshSession(token_hash=digest, family=tokens.new_family(), user_id=user.id, created_at=now,
                         expires_at=now + timedelta(seconds=s.refresh_token_ttl_s))
    db.add(row)
    await db.flush()
    return token, row


async def rotate(db: AsyncSession, token: str) -> tuple[str, RefreshSession, User]:
    """Use a refresh token once: it is revoked and a new one (same family and end time) returned."""
    now = utcnow()
    row = (await db.execute(select(RefreshSession).where(RefreshSession.token_hash == tokens.hash_refresh(token))
                            .with_for_update())).scalar_one_or_none()
    if row is None:
        raise AuthError("refresh_unknown")
    user = await db.get(User, row.user_id)
    if row.revoked_at is not None:
        if row.revoked_reason == "rotated" and (now - row.revoked_at).total_seconds() > REUSE_GRACE_S:
            # an old, already used token came back: a copy of it is out there
            await revoke_family(db, row.family, reason="reuse_detected")
            await audit.record(db, user.username if user else "?", "auth.refresh_reuse",
                               f"user:{user.username if user else row.user_id}", {"session": row.family})
            raise AuthError("refresh_reused")
        raise AuthError("refresh_revoked")
    if row.expires_at <= now:
        raise AuthError("refresh_expired")
    if user is None or user.disabled:
        await revoke_family(db, row.family, reason="user_disabled")
        raise AuthError("disabled")
    row.revoked_at = now
    row.revoked_reason = "rotated"
    new_token, digest = tokens.new_refresh_token()
    new_row = RefreshSession(token_hash=digest, family=row.family, user_id=row.user_id, created_at=now,
                             expires_at=row.expires_at)  # absolute end: refreshing never extends a login
    db.add(new_row)
    await db.flush()
    return new_token, new_row, user


async def end_session(db: AsyncSession, token: str) -> RefreshSession | None:
    row = (await db.execute(select(RefreshSession).where(RefreshSession.token_hash == tokens.hash_refresh(token))
                            )).scalar_one_or_none()
    if row is not None:
        await revoke_family(db, row.family, reason="logout")
    return row


async def revoke_family(db: AsyncSession, family: str, reason: str) -> None:
    await db.execute(update(RefreshSession).where(RefreshSession.family == family, RefreshSession.revoked_at.is_(None))
                     .values(revoked_at=utcnow(), revoked_reason=reason))


async def revoke_all(db: AsyncSession, user_id: int, reason: str) -> None:
    await db.execute(update(RefreshSession).where(RefreshSession.user_id == user_id, RefreshSession.revoked_at.is_(None))
                     .values(revoked_at=utcnow(), revoked_reason=reason))


async def bootstrap_users(db: AsyncSession, s: Settings) -> list[str]:
    """Create admin / operator / viewer from .env on first start. Existing users are left alone
    (change a password with `python -m app.auth.cli set-password <user>`)."""
    made = []
    for username, role, password in (("admin", "admin", s.fleet_admin_password),
                                      ("operator", "operator", s.fleet_operator_password),
                                      ("viewer", "viewer", s.fleet_viewer_password)):
        if not password or await get_user(db, username) is not None:
            continue
        if (why := passwords.check_strength(password)) is not None:
            log.error("not creating user %s from .env: password %s", username, why)
            continue
        db.add(User(username=username, role=role, password_hash=passwords.hash_password(password, s.password_iterations)))
        await db.flush()
        await audit.record(db, audit.SYSTEM, "user.create", f"user:{username}", {"role": role, "from": ".env"})
        made.append(username)
    return made
