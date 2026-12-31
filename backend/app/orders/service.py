"""Database work for orders: intake (idempotent), status changes with timeline and webhook
outbox, and the read models for the API and the dashboard."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import ACTIVE_TASK_STATUSES, Order, OrderEvent, Task, WebhookOutbox
from . import states
from .planner import nearest
from .site import Site


class OrderError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


class OrderIn(BaseModel):
    """What the WMS sends. Only `wms_order_id` and `location_code` are required."""

    model_config = ConfigDict(extra="forbid")

    wms_order_id: str = Field(pattern=r"^[A-Za-z0-9._:-]{1,64}$")
    location_code: str = Field(min_length=1, max_length=32)
    priority: int = Field(default=5, ge=1, le=9)
    dropoff: str | None = Field(default=None, max_length=32)  # drop-off zone key; nearest one if empty

    def request_hash(self) -> str:
        body = json.dumps(self.model_dump(mode="json"), sort_keys=True)
        return hashlib.sha256(body.encode()).hexdigest()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ====================================================================== intake
def resolve(site: Site, location_code: str, dropoff: str | None) -> dict:
    """Location code -> stop point and drop-off, on the published layout. Raises OrderError."""
    loc = site.locations.get(location_code.strip().upper())
    if loc is None:
        raise OrderError(f"location {location_code} is not in published layout v{site.layout_version}", 422)
    if not site.dropoffs:
        raise OrderError("the published layout has no drop-off point", 422)
    if dropoff:
        if dropoff not in site.dropoffs:
            raise OrderError(f"drop-off {dropoff} is not in published layout v{site.layout_version}", 422)
        key, point = dropoff, site.dropoffs[dropoff]
    else:
        found = nearest(site.router, loc.stop, site.dropoffs)
        if found is None:
            raise OrderError(f"no drop-off point can be reached from {loc.code}", 422)
        key, point = found
    return dict(location_code=loc.code, layout_version=site.layout_version, rack_key=loc.rack_key, bay=loc.bay,
                level=loc.level, pickup_x=loc.stop[0], pickup_y=loc.stop[1],
                dropoff_key=key, dropoff_x=point[0], dropoff_y=point[1])


async def receive(db: AsyncSession, site: Site | None, data: OrderIn, source: str = "wms") -> tuple[Order, bool]:
    """Store a new order, or return the existing one for a repeated `wms_order_id`.
    Returns (order, created). Same id with a different body -> 409."""
    h = data.request_hash()
    existing = await _by_wms_id(db, data.wms_order_id)
    if existing is not None:
        return _replay(existing, h)
    if site is None:
        raise OrderError("no layout published yet", 409)
    fields = resolve(site, data.location_code, data.dropoff)
    order = Order(wms_order_id=data.wms_order_id, request_hash=h, source=source, priority=data.priority,
                  status=states.RECEIVED, dropoff_requested=bool(data.dropoff), **fields)
    db.add(order)
    try:
        await db.flush()
    except IntegrityError:
        # the same order arrived twice at the same moment: the other request won
        await db.rollback()
        existing = await _by_wms_id(db, data.wms_order_id)
        if existing is None:
            raise
        return _replay(existing, h)
    _timeline(db, order, None, states.RECEIVED, None, {"location_code": order.location_code,
                                                      "dropoff": order.dropoff_key, "priority": order.priority})
    _outbox(db, order, None, None)
    return order, True


def _replay(order: Order, h: str) -> tuple[Order, bool]:
    if order.request_hash != h:
        raise OrderError(f"order {order.wms_order_id} already exists with different content", 409)
    return order, False


async def _by_wms_id(db: AsyncSession, wms_order_id: str) -> Order | None:
    return (await db.execute(select(Order).where(Order.wms_order_id == wms_order_id))).scalar_one_or_none()


# ====================================================================== status changes
def set_status(db: AsyncSession, order: Order, new: str, *, robot_id: str | None = None,
               detail: dict | None = None, now: datetime | None = None) -> None:
    """The only place an order's status changes: checks the rule, writes the timeline entry
    and the webhook in the same transaction."""
    states.check_transition(order.status, new)
    now = now or utcnow()
    old = order.status
    order.status = new
    order.updated_at = now
    if robot_id is not None:
        order.robot_id = robot_id
    if new == states.ASSIGNED:
        order.assigned_at = now
    if new in states.FINAL:
        order.completed_at = now
    if new in (states.FAILED, states.REQUEUED, states.CANCELLED) and detail and detail.get("reason"):
        order.fail_reason = str(detail["reason"])[:120]
    _timeline(db, order, old, new, robot_id, detail or {})
    _outbox(db, order, old, detail)


def _timeline(db, order: Order, old: str | None, new: str, robot_id: str | None, detail: dict) -> None:
    db.add(OrderEvent(order_id=order.id, from_status=old, to_status=new, robot_id=robot_id, detail=detail))


def _outbox(db, order: Order, old: str | None, detail: dict | None) -> None:
    db.add(WebhookOutbox(order_id=order.id, payload={
        "event": "order.status_changed",
        "wms_order_id": order.wms_order_id,
        "status": order.status,
        "previous_status": old,
        "robot_id": order.robot_id,
        "location_code": order.location_code,
        "dropoff": order.dropoff_key,
        "reason": (detail or {}).get("reason"),
        "at": (order.updated_at or utcnow()).isoformat(),
    }))


# ====================================================================== read models
def order_wire(o: Order, task: Task | None = None) -> dict:
    end = o.completed_at
    d = {
        "id": o.id, "wms_order_id": o.wms_order_id, "source": o.source, "location_code": o.location_code,
        "priority": o.priority, "status": o.status, "robot_id": o.robot_id, "attempts": o.attempts,
        "dropoff": o.dropoff_key, "pickup_xy": [o.pickup_x, o.pickup_y], "dropoff_xy": [o.dropoff_x, o.dropoff_y],
        "rack": o.rack_key, "bay": o.bay, "level": o.level, "layout_version": o.layout_version,
        "fail_reason": o.fail_reason,
        "created_at": o.created_at.isoformat() if o.created_at else None,
        "assigned_at": o.assigned_at.isoformat() if o.assigned_at else None,
        "completed_at": end.isoformat() if end else None,
        "duration_s": round((end - o.created_at).total_seconds(), 1) if end and o.created_at else None,
    }
    if task is not None:
        d["task"] = {"id": task.wire_id, "status": task.status, "cost_m": round(task.cost_m, 1), "route": task.route}
    return d


async def list_orders(db: AsyncSession, *, status: str | None, active: bool, limit: int) -> list[dict]:
    q = select(Order)
    if active:
        q = q.where(Order.status.not_in(states.FINAL))
    elif status:
        q = q.where(Order.status == status)
    orders = (await db.execute(q.order_by(Order.id.desc()).limit(limit))).scalars().all()
    tasks = await _active_tasks(db, [o.id for o in orders])
    return [order_wire(o, tasks.get(o.id)) for o in orders]


async def _active_tasks(db: AsyncSession, order_ids: list[int]) -> dict[int, Task]:
    if not order_ids:
        return {}
    rows = (await db.execute(select(Task).where(Task.order_id.in_(order_ids),
                                                Task.status.in_(ACTIVE_TASK_STATUSES)))).scalars().all()
    return {t.order_id: t for t in rows}


async def order_detail(db: AsyncSession, order_id: int) -> dict:
    o = await db.get(Order, order_id)
    if o is None:
        raise OrderError("order not found", 404)
    tasks = (await db.execute(select(Task).where(Task.order_id == o.id).order_by(Task.id))).scalars().all()
    events = (await db.execute(select(OrderEvent).where(OrderEvent.order_id == o.id).order_by(OrderEvent.id))).scalars().all()
    active = next((t for t in tasks if t.status in ACTIVE_TASK_STATUSES), None)
    d = order_wire(o, active)
    d["tasks"] = [{"id": t.wire_id, "robot_id": t.robot_id, "status": t.status, "cost_m": round(t.cost_m, 1),
                   "sends": t.sends, "assigned_at": t.assigned_at.isoformat(),
                   "acked_at": t.acked_at.isoformat() if t.acked_at else None,
                   "finished_at": t.finished_at.isoformat() if t.finished_at else None,
                   "fail_reason": t.fail_reason} for t in tasks]
    d["timeline"] = [{"at": e.created_at.isoformat(), "from": e.from_status, "to": e.to_status,
                      "robot_id": e.robot_id, "detail": e.detail} for e in events]
    return d


async def stats(db: AsyncSession, now: datetime | None = None) -> dict:
    now = now or utcnow()
    since = now - timedelta(hours=24)  # "today" without guessing the warehouse time zone
    counts = dict((await db.execute(select(Order.status, func.count()).group_by(Order.status))).all())
    done_today = (await db.execute(select(
        func.count(), func.avg(func.extract("epoch", Order.completed_at - Order.created_at)),
    ).where(Order.status == states.COMPLETED, Order.completed_at >= since))).one()
    return {
        "open": sum(counts.get(s, 0) for s in states.WAITING + states.IN_PROGRESS),
        "waiting": sum(counts.get(s, 0) for s in states.WAITING),
        "in_progress": sum(counts.get(s, 0) for s in states.IN_PROGRESS),
        "completed_24h": done_today[0],
        "avg_completion_s": round(float(done_today[1]), 1) if done_today[1] is not None else None,
        "by_status": {s: counts.get(s, 0) for s in states.ORDER_STATUSES},
    }


async def list_by_wms_id(db: AsyncSession, wms_order_id: str) -> dict | None:
    o = await _by_wms_id(db, wms_order_id)
    if o is None:
        return None
    tasks = await _active_tasks(db, [o.id])
    return order_wire(o, tasks.get(o.id))
