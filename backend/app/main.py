import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from sqlalchemy import select, text

from .config import get_settings
from .db import SessionLocal
from .fleet import Fleet
from .layout import get_layout
from .live import LiveHub
from .models import Event, TelemetrySample

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

hub = LiveHub()
fleet: Fleet | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global fleet
    fleet = Fleet(get_settings(), get_layout(), hub)
    await fleet.seed_and_load()
    tasks = [asyncio.create_task(fleet.run_mqtt()), asyncio.create_task(fleet.run_watchdog())]
    yield
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(title="Warehouse Robot Fleet", version="0.1.0", lifespan=lifespan)


def _fleet() -> Fleet:
    assert fleet is not None
    return fleet


@app.get("/api/health")
async def health():
    db_ok = True
    try:
        async with SessionLocal() as db:
            await db.execute(text("select 1"))
    except Exception:
        db_ok = False
    f = _fleet()
    return {"db": db_ok, "mqtt": f.mqtt_connected, "robots_tracked": len(f.snapshots), "browsers": hub.count}


@app.get("/api/layout")
async def layout():
    return get_layout().public()


@app.get("/api/robots")
async def robots():
    return [s.to_wire() for s in sorted(_fleet().snapshots.values(), key=lambda s: s.robot_id)]


@app.get("/api/robots/{robot_id}")
async def robot(robot_id: str):
    snap = _fleet().snapshots.get(robot_id)
    if snap is None:
        raise HTTPException(404, "robot not found or no telemetry yet")
    return snap.to_wire()


@app.get("/api/robots/{robot_id}/telemetry")
async def robot_history(robot_id: str, since: datetime | None = None, limit: int = Query(720, le=5000)):
    async with SessionLocal() as db:
        q = select(TelemetrySample).where(TelemetrySample.robot_id == robot_id)
        if since:
            q = q.where(TelemetrySample.ts >= since)
        rows = (await db.execute(q.order_by(TelemetrySample.ts.desc()).limit(limit))).scalars().all()
    return [
        {"ts": r.ts.isoformat(), "x": r.x, "y": r.y, "battery_pct": r.battery_pct, "status": r.status}
        for r in reversed(rows)
    ]


@app.get("/api/events")
async def events(robot_id: str | None = None, severity: str | None = None, limit: int = Query(50, le=500)):
    async with SessionLocal() as db:
        q = select(Event)
        if robot_id:
            q = q.where(Event.robot_id == robot_id)
        if severity:
            q = q.where(Event.severity == severity)
        rows = (await db.execute(q.order_by(Event.id.desc()).limit(limit))).scalars().all()
    return [
        {"id": e.id, "robot_id": e.robot_id, "type": e.type, "severity": e.severity,
         "payload": e.payload, "created_at": e.created_at.isoformat()}
        for e in rows
    ]


@app.websocket("/ws/live")
async def live(ws: WebSocket):
    # Phase 1 has no login yet; phase 5 adds a JWT check here.
    await ws.accept()
    await hub.add(ws)
    try:
        await ws.send_json({"type": "snapshot", "robots": [s.to_wire() for s in _fleet().snapshots.values()]})
        while True:
            await ws.receive_text()  # browsers send nothing; this just waits for close
    except WebSocketDisconnect:
        pass
    finally:
        await hub.remove(ws)
