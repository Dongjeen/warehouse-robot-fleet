"""Append-only, hash-chained audit log.

    row_hash = SHA-256( prev_hash + canonical JSON of {actor, action, target, detail, created_at} )

The first row's prev_hash is 64 zeros. To change row 17 without being noticed, someone would
have to recompute the hash of row 17 and of every row after it. Two more guards:

  * a PostgreSQL trigger refuses UPDATE and DELETE on audit_log (migration 0004), so even the
    application's own database user can only add rows;
  * GET /api/audit/verify walks the chain and names the first row that doesn't match.

This catches edits made inside the database. It does not stop someone who controls the server
from rewriting the whole chain; for that the latest hash would be copied somewhere else (an
external log service, a daily e-mail). The README says so.

Rows are added under a transaction-level advisory lock, so two requests can't both chain onto
the same previous row.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
from datetime import datetime, timezone

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .models import AuditLog

GENESIS = "0" * 64
_LOCK_KEY = 0x6175646974  # "audit"
SYSTEM = "system"

# Who is making the current request. Set by the login check (auth/deps.py) for every protected
# route, so service code can write audit rows without passing the user around.
_actor: contextvars.ContextVar[str] = contextvars.ContextVar("audit_actor", default=SYSTEM)


def current_actor() -> str:
    return _actor.get()


def set_actor(name: str) -> None:
    _actor.set(name)


def _canonical(actor: str, action: str, target: str, detail: dict, created_at: datetime) -> bytes:
    ts = created_at.astimezone(timezone.utc).isoformat(timespec="microseconds")
    body = {"actor": actor, "action": action, "target": target, "detail": detail, "created_at": ts}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode()


def row_hash(prev_hash: str, actor: str, action: str, target: str, detail: dict, created_at: datetime) -> str:
    return hashlib.sha256(prev_hash.encode() + _canonical(actor, action, target, detail, created_at)).hexdigest()


async def record(db: AsyncSession, actor: str, action: str, target: str, detail: dict | None = None) -> AuditLog:
    """Add one row in the caller's transaction (it is written when the caller commits)."""
    detail = json.loads(json.dumps(detail or {}, default=str))  # what the JSON column will give back
    await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK_KEY})
    prev = (await db.execute(select(AuditLog.row_hash).order_by(AuditLog.id.desc()).limit(1))).scalar()
    prev = prev or GENESIS
    now = datetime.now(timezone.utc)
    row = AuditLog(actor=actor[:64], action=action[:64], target=target[:128], detail=detail, created_at=now,
                   prev_hash=prev, row_hash=row_hash(prev, actor[:64], action[:64], target[:128], detail, now))
    db.add(row)
    await db.flush()  # a second record() in the same transaction must see this row
    return row


async def record_now(actor: str, action: str, target: str, detail: dict | None = None) -> None:
    """Own transaction, for events outside any other database work (a refused login)."""
    from .db import SessionLocal
    async with SessionLocal() as db:
        await record(db, actor, action, target, detail)
        await db.commit()


async def entries(db: AsyncSession, limit: int = 50, action_prefix: str | None = None) -> list[dict]:
    q = select(AuditLog)
    if action_prefix:
        q = q.where(AuditLog.action.startswith(action_prefix))
    rows = (await db.execute(q.order_by(AuditLog.id.desc()).limit(limit))).scalars().all()
    return [{"id": a.id, "actor": a.actor, "action": a.action, "target": a.target, "detail": a.detail,
             "created_at": a.created_at.isoformat(), "hash": a.row_hash} for a in rows]


async def verify_chain(db: AsyncSession) -> dict:
    prev = GENESIS
    n = 0
    result = await db.stream(select(AuditLog).order_by(AuditLog.id))
    async for (row,) in result:
        n += 1
        expected = row_hash(prev, row.actor, row.action, row.target, row.detail or {}, row.created_at)
        if row.prev_hash != prev or row.row_hash != expected:
            return {"ok": False, "rows": n, "first_bad_id": row.id,
                    "reason": "prev_hash does not match the row before" if row.prev_hash != prev
                    else "row content does not match its hash"}
        prev = row.row_hash
    return {"ok": True, "rows": n, "head": prev}
