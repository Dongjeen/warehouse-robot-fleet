"""/api/auth/*  log in, refresh, log out, who am I
/api/users/*  user management (admin)
/api/audit/*  audit log and its hash-chain check (admin)

The browser keeps the access token in memory only (not localStorage, where any injected script
could read it). The refresh token lives in an HttpOnly cookie that JavaScript can't read, limited
to /api/auth and SameSite=Strict, so other sites can't make the browser send it. Refresh and
logout also need the X-Fleet-Client header, which a cross-site form can't add.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from .. import audit
from ..config import get_settings
from ..db import SessionLocal
from . import deps, users
from .throttle import LoginThrottle
from .tokens import Principal, issue_access

COOKIE = "fleet_refresh"
COOKIE_PATH = "/api/auth"
CLIENT_HEADER = "x-fleet-client"

auth = APIRouter(prefix="/api/auth", tags=["auth"])
admin_api = APIRouter(tags=["admin"], dependencies=[Depends(deps.admin)])
_throttle: LoginThrottle | None = None


def throttle() -> LoginThrottle:
    global _throttle
    if _throttle is None:
        s = get_settings()
        _throttle = LoginThrottle(s.login_max_failures, s.login_window_s,
                                  client_max_failures=s.login_max_failures_per_client)
    return _throttle


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(_In):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


def _client(request: Request) -> str:
    return request.client.host if request.client else "?"


def _session_response(response: Response, user, refresh_token: str, session) -> dict:
    s = get_settings()
    access, exp = issue_access(s.jwt_secret, user.username, user.role, session.family, s.access_token_ttl_s)
    max_age = max(0, int((session.expires_at - users.utcnow()).total_seconds()))
    response.set_cookie(COOKIE, refresh_token, max_age=max_age, path=COOKIE_PATH, httponly=True,
                        secure=s.cookie_secure, samesite="strict")
    response.headers["Cache-Control"] = "no-store"
    return {"access_token": access, "token_type": "bearer", "expires_in": s.access_token_ttl_s,
            "expires_at": exp.isoformat(), "user": {"username": user.username, "role": user.role}}


def _need_client_header(request: Request) -> None:
    if request.headers.get(CLIENT_HEADER) != "dashboard":
        raise HTTPException(403, "missing X-Fleet-Client header")


@auth.post("/login")
async def login(body: Login, request: Request, response: Response):
    s = get_settings()
    name = body.username.strip().lower()
    keys = (f"user:{name}", f"client:{_client(request)}")
    wait = throttle().retry_after(*keys)
    if wait:
        raise HTTPException(429, "too many failed logins, try again later", headers={"Retry-After": str(wait)})
    async with SessionLocal() as db:
        try:
            user = await users.authenticate(db, s, name, body.password)
        except users.AuthError as exc:
            await db.rollback()
            throttle().failed(*keys)
            await audit.record_now(name[:64] or "?", "auth.login_failed", f"user:{name[:32]}",
                                   {"reason": str(exc), "client": _client(request)})
            # one message for every reason: don't tell an attacker which user names exist
            raise HTTPException(401, "wrong user name or password") from exc
        token, session = await users.start_session(db, s, user)
        await audit.record(db, user.username, "auth.login", f"user:{user.username}",
                           {"client": _client(request), "session": session.family})
        await db.commit()
    throttle().succeeded(keys[0])
    return _session_response(response, user, token, session)


@auth.post("/refresh")
async def refresh(request: Request, response: Response):
    _need_client_header(request)
    token = request.cookies.get(COOKIE)
    if not token:
        raise HTTPException(401, "not logged in")
    async with SessionLocal() as db:
        try:
            new_token, session, user = await users.rotate(db, token)
        except users.AuthError as exc:
            await db.commit()  # keep the revocations a reused token caused
            raise HTTPException(401, "session ended, log in again", headers={
                "Set-Cookie": f"{COOKIE}=; Max-Age=0; Path={COOKIE_PATH}; HttpOnly; SameSite=Strict"}) from exc
        await db.commit()
    return _session_response(response, user, new_token, session)


@auth.post("/logout", status_code=204)
async def logout(request: Request, response: Response):
    _need_client_header(request)
    token = request.cookies.get(COOKIE)
    if token:
        async with SessionLocal() as db:
            row = await users.end_session(db, token)
            if row is not None:
                user = await db.get(users.User, row.user_id)
                await audit.record(db, user.username if user else "?", "auth.logout",
                                   f"user:{user.username if user else row.user_id}", {"session": row.family})
            await db.commit()
    response.delete_cookie(COOKIE, path=COOKIE_PATH)
    response.status_code = 204
    return response


@auth.get("/me")
async def me(p: Principal = Depends(deps.get_principal)):
    return {"username": p.username, "role": p.role,
            "expires_at": p.expires_at.isoformat() if p.expires_at else None}


# ====================================================================== users (admin)
class NewUser(_In):
    username: str = Field(min_length=2, max_length=32)
    password: str = Field(min_length=1, max_length=256)
    role: Literal["viewer", "operator", "admin"]


class UserPatch(_In):
    role: Literal["viewer", "operator", "admin"] | None = None
    disabled: bool | None = None
    password: str | None = Field(default=None, min_length=1, max_length=256)


async def _users_run(fn):
    async with SessionLocal() as db:
        try:
            result = await fn(db)
            await db.commit()
        except users.AuthError as exc:
            await db.rollback()
            raise HTTPException(exc.status, str(exc)) from exc
    return result


@admin_api.get("/api/users")
async def list_users():
    from sqlalchemy import select
    async with SessionLocal() as db:
        rows = (await db.execute(select(users.User).order_by(users.User.username))).scalars().all()
    return [users.user_dict(u) for u in rows]


@admin_api.post("/api/users", status_code=201)
async def create_user(body: NewUser):
    s = get_settings()
    return users.user_dict(await _users_run(lambda db: users.create_user(db, s, body.username, body.password, body.role)))


@admin_api.patch("/api/users/{username}")
async def patch_user(username: str, body: UserPatch, p: Principal = Depends(deps.admin)):
    s = get_settings()
    return users.user_dict(await _users_run(lambda db: users.update_user(
        db, s, username, role=body.role, disabled=body.disabled, password=body.password, acting=p.username)))


# ====================================================================== audit (admin)
@admin_api.get("/api/audit")
async def audit_log(limit: int = Query(100, ge=1, le=1000), action: str | None = Query(None, max_length=64)):
    async with SessionLocal() as db:
        return await audit.entries(db, limit=limit, action_prefix=action)


@admin_api.get("/api/audit/verify")
async def audit_verify():
    """Recompute the hash chain from the first row. ok=false names the first row that was changed."""
    async with SessionLocal() as db:
        return await audit.verify_chain(db)
