"""REST API for orders.

    /api/wms/*     for the WMS: needs the X-API-Key header (phase 5 adds an HMAC signature)
    /api/orders/*  for the dashboard's order screen. Like the setup API it has no login until
                   phase 5 and is reachable only on 127.0.0.1 (see docker-compose.yml).
"""

from __future__ import annotations

import hmac
import random
import uuid
from typing import TYPE_CHECKING

from fastapi import APIRouter, Header, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from ..config import get_settings
from ..db import SessionLocal
from . import service, states
from .service import OrderError, OrderIn

if TYPE_CHECKING:
    from .engine import Dispatcher

wms = APIRouter(prefix="/api/wms", tags=["wms"])
orders = APIRouter(prefix="/api/orders", tags=["orders"])
_ctx: dict = {}


def bind(dispatcher_getter) -> None:
    _ctx["dispatcher"] = dispatcher_getter


def _d() -> "Dispatcher":
    return _ctx["dispatcher"]()


def _check_key(key: str | None) -> None:
    expected = get_settings().wms_api_key
    if not expected:
        raise HTTPException(503, "WMS_API_KEY is not set on the server")
    if not key or not hmac.compare_digest(key.encode(), expected.encode()):
        raise HTTPException(401, "missing or wrong X-API-Key")


def _err(exc: OrderError) -> HTTPException:
    return HTTPException(exc.status, str(exc))


# ====================================================================== WMS
@wms.post("/orders", status_code=201)
async def wms_order(body: OrderIn, response: Response, x_api_key: str | None = Header(default=None)):
    """New order from the WMS. Sending the same `wms_order_id` again is safe: the first order
    comes back with 200 and `Idempotent-Replayed: true`. Same id with different content: 409."""
    _check_key(x_api_key)
    try:
        wire, created = await _d().receive(body, source="wms")
    except OrderError as exc:
        raise _err(exc) from exc
    if not created:
        response.status_code = 200
        response.headers["Idempotent-Replayed"] = "true"
    return wire


@wms.get("/orders/{wms_order_id}")
async def wms_order_status(wms_order_id: str, x_api_key: str | None = Header(default=None)):
    _check_key(x_api_key)
    async with SessionLocal() as db:
        found = await service.list_by_wms_id(db, wms_order_id)
    if found is None:
        raise HTTPException(404, "order not found")
    return found


@wms.get("/locations")
async def wms_locations(x_api_key: str | None = Header(default=None)):
    """Location codes and drop-off points of the published layout (the fake WMS uses this)."""
    _check_key(x_api_key)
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


@orders.post("", status_code=201)
async def create_order(body: NewOrder):
    """Make an order by hand on the order screen (as if the WMS had sent it)."""
    data = OrderIn(wms_order_id=f"UI-{uuid.uuid4().hex[:8].upper()}", **body.model_dump())
    try:
        wire, _ = await _d().receive(data, source="ui")
    except OrderError as exc:
        raise _err(exc) from exc
    return wire


@orders.post("/random", status_code=201)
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


@orders.post("/{order_id}/cancel")
async def cancel_order(order_id: int):
    try:
        return await _d().cancel(order_id)
    except OrderError as exc:
        raise _err(exc) from exc
