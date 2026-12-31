"""FastAPI dependencies that protect routes.

    viewer    may look: live map, robots, orders, events
    operator  viewer + create and cancel orders (later: pause robots, send commands)
    admin     operator + the setup screen (layouts, robots, credentials), users and the audit log

Every protected route names the lowest role it needs: `Depends(require("operator"))`.
A missing or invalid token is 401 (log in again); a valid token with too low a role is 403.
"""

from __future__ import annotations

import jwt
from fastapi import Depends, HTTPException, Request

from .. import audit
from ..config import get_settings
from ..models import ROLES
from .tokens import Principal, decode_access

RANK = {role: i for i, role in enumerate(ROLES)}


def principal_from_token(token: str) -> Principal:
    try:
        p = decode_access(get_settings().jwt_secret, token)
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(401, "token expired", headers={"WWW-Authenticate": 'Bearer error="invalid_token"'}) from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(401, "invalid token", headers={"WWW-Authenticate": 'Bearer error="invalid_token"'}) from exc
    if p.role not in RANK:
        raise HTTPException(401, "invalid token")
    return p


async def get_principal(request: Request) -> Principal:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "log in first", headers={"WWW-Authenticate": "Bearer"})
    p = principal_from_token(token.strip())
    audit.set_actor(p.username)
    request.state.principal = p
    return p


def require(role: str):
    if role not in RANK:
        raise ValueError(role)

    async def check(p: Principal = Depends(get_principal)) -> Principal:
        if RANK[p.role] < RANK[role]:
            raise HTTPException(403, f"needs the {role} role (you are {p.role})")
        return p

    check.__name__ = f"require_{role}"
    return check


viewer = require("viewer")
operator = require("operator")
admin = require("admin")
