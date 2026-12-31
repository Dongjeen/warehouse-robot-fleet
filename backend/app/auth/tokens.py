"""Access tokens (JWT, HS256, 15 minutes) and refresh tokens (random, 12 hours, rotated).

Access token claims: sub (user name), role, sid (login session = refresh family), iat, exp,
iss, aud, jti. `decode` pins the algorithm to HS256, so a token that says `alg: none` or
`alg: RS256` (the classic algorithm-confusion attacks) is refused before anything else."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import jwt

ISSUER = "fleet-backend"
AUDIENCE = "fleet-dashboard"
ALGORITHM = "HS256"


@dataclass(frozen=True)
class Principal:
    username: str
    role: str
    session: str | None = None
    expires_at: datetime | None = None


def issue_access(secret: str, username: str, role: str, session: str | None, ttl_s: int,
                 now: datetime | None = None) -> tuple[str, datetime]:
    now = now or datetime.now(timezone.utc)
    exp = now + timedelta(seconds=ttl_s)
    claims = {"sub": username, "role": role, "sid": session, "iat": int(now.timestamp()),
              "exp": int(exp.timestamp()), "iss": ISSUER, "aud": AUDIENCE, "jti": uuid.uuid4().hex}
    return jwt.encode(claims, secret, algorithm=ALGORITHM), exp


def decode_access(secret: str, token: str) -> Principal:
    """Raises jwt.InvalidTokenError (bad signature, expired, wrong issuer/audience, missing claim)."""
    claims = jwt.decode(token, secret, algorithms=[ALGORITHM], audience=AUDIENCE, issuer=ISSUER,
                        options={"require": ["sub", "role", "exp", "iat", "iss", "aud"]}, leeway=5)
    return Principal(username=claims["sub"], role=claims["role"], session=claims.get("sid"),
                     expires_at=datetime.fromtimestamp(claims["exp"], timezone.utc))


def new_refresh_token() -> tuple[str, str]:
    """(token for the cookie, SHA-256 hex for the database). A database leak gives no usable tokens."""
    token = secrets.token_urlsafe(32)
    return token, hash_refresh(token)


def hash_refresh(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_family() -> str:
    return secrets.token_hex(8)
