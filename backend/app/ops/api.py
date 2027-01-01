"""REST API for operations (phase 6).

    viewer    GET  /api/fleet                        fleet pause state and every robot's flags
              GET  /api/alerts?state=open|all        alerts, newest first (&robot_id= / &line_id=)
              GET  /api/robots/{id}/detail           everything the robot page shows
    operator  POST /api/fleet/pause  /resume          stop or restart the whole fleet
              POST /api/robots/{id}/pause  /resume    one robot
              POST /api/robots/{id}/maintenance       no work, held in place (job goes back in the queue)
              POST /api/robots/{id}/maintenance/end
              POST /api/robots/{id}/charge            drive to its charger and charge until full
              POST /api/alerts/{id}/ack               "I've seen it"

Every operator action is written to the audit log with the user's name.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from ..auth import deps
from ..db import SessionLocal
from ..models import ACTIVE_TASK_STATUSES, Alert, Event, Order, Robot, Task, TelemetrySample
from .monitor import OpsError, alert_wire

if TYPE_CHECKING:
    from .monitor import Operations

router = APIRouter(prefix="/api", tags=["operations"], dependencies=[Depends(deps.viewer)])
OPERATOR = [Depends(deps.operator)]
_ctx: dict = {}


def bind(ops_getter, fleet_getter) -> None:
    _ctx["ops"], _ctx["fleet"] = ops_getter, fleet_getter


def _ops() -> "Operations":
    return _ctx["ops"]()


def _err(exc: OpsError) -> HTTPException:
    return HTTPException(exc.status, str(exc))


class Why(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str | None = Field(default=None, max_length=120)


# ====================================================================== fleet
@router.get("/fleet")
async def fleet_state():
    return _ops().state()


@router.post("/fleet/pause", dependencies=OPERATOR)
async def fleet_pause(body: Why | None = None):
    """Every robot stops where it is and keeps its job. New orders still arrive and wait."""
    return await _ops().pause_fleet(body.reason if body else None)


@router.post("/fleet/resume", dependencies=OPERATOR)
async def fleet_resume():
    """Robots carry on, except those paused one by one or in maintenance."""
    return await _ops().resume_fleet()


# ====================================================================== one robot
async def _call(coro):
    try:
        return await coro
    except OpsError as exc:
        raise _err(exc) from exc


@router.post("/robots/{robot_id}/pause", dependencies=OPERATOR)
async def robot_pause(robot_id: str, body: Why | None = None):
    return await _call(_ops().pause_robot(robot_id, True, body.reason if body else None))


@router.post("/robots/{robot_id}/resume", dependencies=OPERATOR)
async def robot_resume(robot_id: str):
    return await _call(_ops().pause_robot(robot_id, False))


@router.post("/robots/{robot_id}/maintenance", dependencies=OPERATOR)
async def robot_maintenance(robot_id: str, body: Why | None = None):
    """No orders for this robot and it stands still. An order it had not picked up yet goes back
    in the queue; with an item on board this is refused (409) until the drop-off."""
    return await _call(_ops().set_maintenance(robot_id, True, body.reason if body else None))


@router.post("/robots/{robot_id}/maintenance/end", dependencies=OPERATOR)
async def robot_maintenance_end(robot_id: str):
    return await _call(_ops().set_maintenance(robot_id, False))


@router.post("/robots/{robot_id}/charge", dependencies=OPERATOR)
async def robot_charge(robot_id: str):
    return await _call(_ops().send_to_charger(robot_id))


@router.get("/robots/{robot_id}/detail")
async def robot_detail(robot_id: str, minutes: int = Query(60, ge=5, le=24 * 60)):
    """The robot page: registry data, live state, current job, battery history, alerts, events."""
    fleet = _ctx["fleet"]()
    since = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    async with SessionLocal() as db:
        robot = await db.get(Robot, robot_id)
        if robot is None:
            raise HTTPException(404, "robot not found")
        row = (await db.execute(select(Task, Order).join(Order, Order.id == Task.order_id)
                                .where(Task.robot_id == robot_id, Task.status.in_(ACTIVE_TASK_STATUSES)))).first()
        samples = (await db.execute(select(TelemetrySample).where(TelemetrySample.robot_id == robot_id,
                                                                   TelemetrySample.ts >= since)
                                    .order_by(TelemetrySample.ts.desc()).limit(2000))).scalars().all()
        events = (await db.execute(select(Event).where(Event.robot_id == robot_id)
                                   .order_by(Event.id.desc()).limit(50))).scalars().all()
        alerts = (await db.execute(select(Alert).where(Alert.robot_id == robot_id)
                                   .order_by(Alert.id.desc()).limit(20))).scalars().all()
        done = (await db.execute(select(Task.status).where(Task.robot_id == robot_id,
                                                            Task.finished_at >= since))).scalars().all()
    cfg = fleet.configs.get(robot_id)
    snap = fleet.snapshots.get(robot_id)
    task = None
    if row:
        t, o = row
        task = {"id": t.wire_id, "status": t.status, "order_id": o.id, "wms_order_id": o.wms_order_id,
                "location_code": o.location_code, "dropoff": o.dropoff_key, "order_status": o.status,
                "cost_m": round(t.cost_m, 1), "assigned_at": t.assigned_at.isoformat(), "paused_s": round(t.paused_s or 0, 1),
                "route": t.route}
    return {
        "robot": {"id": robot.id, "model": robot.model, "max_speed_mps": robot.max_speed_mps,
                  "payload_kg": robot.payload_kg, "battery_warn_pct": robot.battery_warn_pct,
                  "battery_return_pct": robot.battery_return_pct, "home_charger": robot.home_charger_key,
                  "applied_layout_version": robot.applied_layout_version, "applied_config_id": robot.applied_config_id,
                  "applied_at": robot.applied_at.isoformat() if robot.applied_at else None,
                  "config_error": robot.config_error,
                  "config_current": cfg is not None and cfg.config_id == robot.applied_config_id,
                  "published_layout_version": fleet.layout_version},
        "state": snap.to_wire() if snap else None,
        "ops": _ops().robot_flags(robot_id),
        "fleet_paused": _ops().fleet_paused,
        "task": task,
        "battery": [{"ts": s.ts.isoformat(), "battery_pct": s.battery_pct, "status": s.status} for s in reversed(samples)],
        "alerts": [alert_wire(a) for a in alerts],
        "events": [{"id": e.id, "robot_id": e.robot_id, "type": e.type, "severity": e.severity, "payload": e.payload,
                    "created_at": e.created_at.isoformat()} for e in events],
        "tasks_done": {"minutes": minutes, "done": sum(s == "done" for s in done),
                       "failed": sum(s in ("failed", "timed_out") for s in done)},
    }


# ====================================================================== alerts
@router.get("/alerts")
async def list_alerts(state: str = Query("open", pattern="^(open|all)$"), robot_id: str | None = None,
                      line_id: str | None = Query(None, pattern=r"^PKG-[A-Za-z0-9_-]{1,28}$"),
                      limit: int = Query(100, ge=1, le=500)):
    async with SessionLocal() as db:
        q = select(Alert)
        if state == "open":
            q = q.where(Alert.resolved_at.is_(None))
        if robot_id:
            q = q.where(Alert.robot_id == robot_id)
        if line_id:  # packaging-line alerts (phase 8): key is kind:line:-
            q = q.where(Alert.kind.startswith("line_"), Alert.key.contains(f":{line_id}:"))
        rows = (await db.execute(q.order_by(Alert.id.desc()).limit(limit))).scalars().all()
    order = {"error": 0, "warning": 1, "info": 2}
    if state == "open":  # most serious first, then newest
        rows = sorted(rows, key=lambda a: (a.acked_at is not None, order.get(a.severity, 3), -a.id))
    return [alert_wire(a) for a in rows]


@router.post("/alerts/{alert_id}/ack", dependencies=OPERATOR)
async def ack_alert(alert_id: int):
    return await _call(_ops().ack_alert(alert_id))
