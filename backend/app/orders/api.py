"""REST API for orders.

    /api/wms/*     for the WMS: every request must carry an HMAC-SHA256 signature
                   (fleet_schemas/signing.py) with a fresh timestamp and a never-seen nonce
    /api/orders/*  for the dashboard's order screen: viewer may read, operator may create/cancel
"""

from __future__ import annotations

import logging
import random
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert

from fleet_schemas import signing

from .. import audit
from ..auth import deps
from ..config import get_settings
from ..db import SessionLocal
from ..models import SeenNonce
from . import service, states
from .service import OrderError, OrderIn

if TYPE_CHECKING:
    from .engine import Dispatcher

log = logging.getLogger("wms-api")
orders = APIRouter(prefix="/api/orders", tags=["orders"], dependencies=[Depends(deps.viewer)])
_ctx: dict = {}
_rejections: dict[tuple[str, str], int] = {}


def bind(dispatcher_getter) -> None:
    _ctx["dispatcher"] = dispatcher_getter


def _d() -> "Dispatcher":
    return _ctx["dispatcher"]()


# ====================================================================== signed WMS calls
@dataclass(frozen=True)
class SignedRequest:
    key_id: str
    body: bytes


def wms_keys() -> dict[str, str]:
    return signing.parse_keys(get_settings().wms_hmac_keys)


async def _refuse(request: Request, key_id: str | None, reason: str) -> HTTPException:
    # Audit the first refusal of each kind and then every 100th, so a flood can't fill the table.
    k = (key_id or "?", reason)
    n = _rejections[k] = _rejections.get(k, 0) + 1
    log.warning("refused WMS request %s %s: %s (key %s)", request.method, request.url.path, reason, key_id)
    if n == 1 or n % 100 == 0:
        await audit.record_now(f"wms:{key_id or '?'}"[:64], "wms.signature_refused", request.url.path,
                               {"reason": reason, "count": n, "client": request.client.host if request.client else "?"})
    return HTTPException(401, f"request signature refused: {reason}",
                         headers={"WWW-Authenticate": 'HMAC-SHA256 realm="wms"'})


async def signed_wms(request: Request) -> SignedRequest:
    """Dependency for every /api/wms route: reads the raw body (at most 64 KB), checks the
    signature and timestamp, then stores the nonce; a nonce that is already stored is a replay."""
    s = get_settings()
    keys = wms_keys()
    if not keys:
        raise HTTPException(503, "WMS_HMAC_KEYS is not set on the server")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > s.wms_max_body_bytes:
            raise HTTPException(413, "body too large")
    raw_path = request.scope.get("raw_path") or request.url.path.encode()
    query = request.scope.get("query_string", b"")
    path = raw_path.decode("latin-1") + (f"?{query.decode('latin-1')}" if query else "")
    key_id = request.headers.get(signing.H_KEY_ID)
    try:
        v = signing.verify(keys, request.headers, request.method, path, bytes(body))
    except signing.SignatureError as exc:
        raise await _refuse(request, key_id, exc.reason) from exc
    now = datetime.now(timezone.utc)
    async with SessionLocal() as db:
        stored = (await db.execute(insert(SeenNonce).values(key_id=v.key_id, nonce=v.nonce, seen_at=now)
                                   .on_conflict_do_nothing().returning(SeenNonce.nonce))).first()
        if stored is not None and int(now.timestamp()) % 20 == 0:  # now and then: forget old nonces
            await db.execute(delete(SeenNonce).where(SeenNonce.seen_at < now - timedelta(seconds=2 * signing.MAX_SKEW_S)))
        await db.commit()
    if stored is None:
        raise await _refuse(request, v.key_id, "replayed_nonce")
    return SignedRequest(key_id=v.key_id, body=bytes(body))


wms = APIRouter(prefix="/api/wms", tags=["wms"], dependencies=[Depends(signed_wms)])


def _order_from(req: SignedRequest) -> OrderIn:
    try:
        return OrderIn.model_validate_json(req.body)
    except ValidationError as exc:
        raise HTTPException(422, [{"loc": ["body", *e["loc"]], "msg": e["msg"]} for e in exc.errors()[:10]]) from exc


def _err(exc: OrderError) -> HTTPException:
    return HTTPException(exc.status, str(exc))


# ====================================================================== WMS
@wms.post("/orders", status_code=201)
async def wms_order(response: Response, req: SignedRequest = Depends(signed_wms)):
    """New order from the WMS. Sending the same `wms_order_id` again (a new request with a new
    nonce) is safe: the first order comes back with 200 and `Idempotent-Replayed: true`.
    Same id with different content: 409. Body: {"wms_order_id", "location_code", "priority", "dropoff"}"""
    body = _order_from(req)
    audit.set_actor(f"wms:{req.key_id}")
    try:
        wire, created = await _d().receive(body, source="wms")
    except OrderError as exc:
        raise _err(exc) from exc
    if not created:
        response.status_code = 200
        response.headers["Idempotent-Replayed"] = "true"
    return wire


@wms.get("/orders/{wms_order_id}")
async def wms_order_status(wms_order_id: str):
    async with SessionLocal() as db:
        found = await service.list_by_wms_id(db, wms_order_id)
    if found is None:
        raise HTTPException(404, "order not found")
    return found


@wms.get("/locations")
async def wms_locations():
    """Location codes and drop-off points of the published layout (the fake WMS uses this)."""
    return await _locations()


async def _locations() -> dict:
    site = await _d().site()
    if site is None:
        raise HTTPException(409, "no layout published yet")
    return {"layout_version": site.layout_version, "locations": sorted(site.locations),
            "dropoffs": sorted(site.dropoffs)}


# ====================================================================== dashboard
class NewOrder(BaseModel):
    model_config = ConfigDict(extra="forbid")
    location_code: str = Field(min_length=1, max_length=32)
    priority: int = Field(default=5, ge=1, le=9)
    dropoff: str | None = Field(default=None, max_length=32)


@orders.get("")
async def list_orders(status: str | None = None, active: bool = False, limit: int = Query(100, ge=1, le=500)):
    if status and status not in states.ORDER_STATUSES:
        raise HTTPException(400, f"status must be one of {', '.join(states.ORDER_STATUSES)}")
    async with SessionLocal() as db:
        return await service.list_orders(db, status=status, active=active, limit=limit)


@orders.get("/stats")
async def order_stats():
    async with SessionLocal() as db:
        return await service.stats(db)


@orders.get("/locations")
async def order_locations():
    return await _locations()


@orders.get("/{order_id}")
async def order_detail(order_id: int):
    async with SessionLocal() as db:
        try:
            d = await service.order_detail(db, order_id)
        except OrderError as exc:
            raise _err(exc) from exc
    d["waiting_for"] = _d().waiting_why.get(order_id) if d["status"] in states.WAITING else None
    return d


@orders.post("", status_code=201, dependencies=[Depends(deps.operator)])
async def create_order(body: NewOrder):
    """Make an order by hand on the order screen (as if the WMS had sent it)."""
    data = OrderIn(wms_order_id=f"UI-{uuid.uuid4().hex[:8].upper()}", **body.model_dump())
    try:
        wire, _ = await _d().receive(data, source="ui")
    except OrderError as exc:
        raise _err(exc) from exc
    return wire


@orders.post("/random", status_code=201, dependencies=[Depends(deps.operator)])
async def random_orders(count: int = Query(10, ge=1, le=50)):
    """Test button: `count` orders for random location codes."""
    locs = (await _locations())["locations"]
    if not locs:
        raise HTTPException(409, "the published layout has no location codes")
    made = []
    for _ in range(count):
        data = OrderIn(wms_order_id=f"UI-{uuid.uuid4().hex[:8].upper()}", location_code=random.choice(locs),
                       priority=random.choice([5, 5, 5, 7, 9]))
        made.append((await _d().receive(data, source="ui"))[0])
    return made


@orders.post("/{order_id}/cancel", dependencies=[Depends(deps.operator)])
async def cancel_order(order_id: int):
    try:
        return await _d().cancel(order_id)
    except OrderError as exc:
        raise _err(exc) from exc
