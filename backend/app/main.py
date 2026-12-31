import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import FastAPI, HTTPException, Query, Response, WebSocket, WebSocketDisconnect
from sqlalchemy import select, text

from .config import get_settings
from .db import SessionLocal
from .fleet import Fleet
from .layout import get_layout
from .live import LiveHub
from .models import Event, MapImage, TelemetrySample
from .orders import api as orders_api
from .orders.engine import Dispatcher
from .setup import api as setup_api
from .setup import service as setup_service

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

hub = LiveHub()
fleet: Fleet | None = None
dispatcher: Dispatcher | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global fleet, dispatcher
    settings = get_settings()
    fleet = Fleet(settings, get_layout(), hub)
    dispatcher = Dispatcher(settings, fleet, hub, publish=fleet.publish_cmd)
    fleet.dispatcher = dispatcher
    await fleet.seed_and_load()
    tasks = [asyncio.create_task(fleet.run_mqtt()), asyncio.create_task(fleet.run_watchdog()),
             asyncio.create_task(dispatcher.run()), asyncio.create_task(dispatcher.run_webhooks())]
    yield
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(title="Warehouse Robot Fleet", version="0.3.0", lifespan=lifespan)
app.include_router(setup_api.router)
app.include_router(orders_api.wms)
app.include_router(orders_api.orders)
setup_api.bind(lambda: _fleet(), hub)
orders_api.bind(lambda: _dispatcher())


def _fleet() -> Fleet:
    assert fleet is not None
    return fleet


def _dispatcher() -> Dispatcher:
    assert dispatcher is not None
    return dispatcher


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
    """The published layout the live dashboard draws (made on the setup screen)."""
    async with SessionLocal() as db:
        data = await setup_service.public_layout(db)
    if data is None:
        raise HTTPException(404, "no layout published yet")
    return data


@app.get("/api/map-images/{image_id}")
async def map_image(image_id: int):
    async with SessionLocal() as db:
        img = await db.get(MapImage, image_id)
    if img is None:
        raise HTTPException(404, "image not found")
    return Response(img.data, media_type=img.content_type, headers={
        "Cache-Control": "public, max-age=31536000, immutable",  # an image id never changes content
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'",
    })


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
