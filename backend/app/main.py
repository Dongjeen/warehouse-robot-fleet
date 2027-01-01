import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import Depends, FastAPI, HTTPException, Query, Response, WebSocket, WebSocketDisconnect
from sqlalchemy import select, text

from fleet_schemas import signing

from .auth import api as auth_api
from .auth import deps
from .auth.users import bootstrap_users
from .config import Settings, get_settings
from .db import SessionLocal
from .fleet import Fleet
from .layout import get_layout
from .lines import api as lines_api
from .lines.service import Lines
from .live import LiveHub
from .models import Event, MapImage, TelemetrySample
from .orders import api as orders_api
from .orders.engine import Dispatcher
from .ops import api as ops_api
from .ops.monitor import Operations
from .setup import api as setup_api
from .setup import service as setup_service

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("main")

hub = LiveHub()
fleet: Fleet | None = None
dispatcher: Dispatcher | None = None
ops: Operations | None = None
lines: Lines | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global fleet, dispatcher, ops, lines
    settings = get_settings()
    check_secrets(settings)
    async with SessionLocal() as db:
        if made := await bootstrap_users(db, settings):
            log.info("created users from .env: %s", ", ".join(made))
        await db.commit()
    fleet = Fleet(settings, get_layout(), hub)
    dispatcher = Dispatcher(settings, fleet, hub, publish=fleet.publish_cmd)
    fleet.dispatcher = dispatcher
    ops = Operations(settings, fleet, hub, dispatcher, publish=fleet.publish_cmd)
    fleet.ops = dispatcher.ops = ops
    lines = Lines(settings, hub)
    lines.ops = ops
    fleet.lines = lines
    await lines.load()  # before the fleet writes the broker's password file: it holds the gateways too
    await fleet.seed_and_load()
    await ops.load()
    tasks = [asyncio.create_task(fleet.run_mqtt()), asyncio.create_task(fleet.run_watchdog()),
             asyncio.create_task(dispatcher.run()), asyncio.create_task(dispatcher.run_webhooks()),
             asyncio.create_task(ops.run()), asyncio.create_task(lines.run())]
    yield
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def check_secrets(s: Settings) -> None:
    """Refuse to start with missing or too short secrets instead of running half protected."""
    problems = []
    if len(s.jwt_secret) < 32:
        problems.append("JWT_SECRET must be at least 32 characters")
    try:
        if not signing.parse_keys(s.wms_hmac_keys):
            problems.append("WMS_HMAC_KEYS is empty")
    except ValueError as exc:
        problems.append(f"WMS_HMAC_KEYS: {exc}")
    if s.wms_webhook_url and len(s.wms_webhook_secret) < 16:
        problems.append("WMS_WEBHOOK_SECRET must be at least 16 characters")
    if problems:
        raise RuntimeError("; ".join(problems) + " (see .env.example)")


app = FastAPI(title="Warehouse Robot Fleet", version="0.8.0", lifespan=lifespan)
app.include_router(auth_api.auth)
app.include_router(auth_api.admin_api)
app.include_router(setup_api.router)
app.include_router(orders_api.wms)
app.include_router(orders_api.orders)
app.include_router(ops_api.router)
app.include_router(lines_api.router)
VIEWER = [Depends(deps.viewer)]
setup_api.bind(lambda: _fleet(), hub)
orders_api.bind(lambda: _dispatcher())
ops_api.bind(lambda: _ops(), lambda: _fleet())
lines_api.bind(lambda: _lines())


def _fleet() -> Fleet:
    assert fleet is not None
    return fleet


def _dispatcher() -> Dispatcher:
    assert dispatcher is not None
    return dispatcher


def _ops() -> Operations:
    assert ops is not None
    return ops


def _lines() -> Lines:
    assert lines is not None
    return lines


@app.get("/api/health")
async def health():
    db_ok = True
    try:
        async with SessionLocal() as db:
            await db.execute(text("select 1"))
    except Exception:
        db_ok = False
    f = _fleet()
    return {"db": db_ok, "mqtt": f.mqtt_connected, "robots_tracked": len(f.snapshots),
            "lines_tracked": len(lines.snaps) if lines else 0, "browsers": hub.count}


@app.get("/api/layout", dependencies=VIEWER)
async def layout():
    """The published layout the live dashboard draws (made on the setup screen)."""
    async with SessionLocal() as db:
        data = await setup_service.public_layout(db)
    if data is None:
        raise HTTPException(404, "no layout published yet")
    return data


@app.get("/api/map-images/{image_id}", dependencies=VIEWER)
async def map_image(image_id: int):
    async with SessionLocal() as db:
        img = await db.get(MapImage, image_id)
    if img is None:
        raise HTTPException(404, "image not found")
    return Response(img.data, media_type=img.content_type, headers={
        "Cache-Control": "private, max-age=31536000, immutable",  # an image id never changes content
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'",
    })


@app.get("/api/robots", dependencies=VIEWER)
async def robots():
    return [s.to_wire() for s in sorted(_fleet().snapshots.values(), key=lambda s: s.robot_id)]


@app.get("/api/robots/{robot_id}", dependencies=VIEWER)
async def robot(robot_id: str):
    snap = _fleet().snapshots.get(robot_id)
    if snap is None:
        raise HTTPException(404, "robot not found or no telemetry yet")
    return snap.to_wire()


@app.get("/api/robots/{robot_id}/telemetry", dependencies=VIEWER)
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


@app.get("/api/events", dependencies=VIEWER)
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


WS_AUTH_TIMEOUT_S = 5


@app.websocket("/ws/live")
async def live(ws: WebSocket):
    """Live updates for the dashboard. Browsers can't put an Authorization header on a WebSocket,
    and a token in the URL would end up in proxy logs, so the first message must be
    {"type": "auth", "token": "<access token>"}. The socket is closed with code 4401 when the
    token is missing, wrong or expires (the browser refreshes it and reconnects) and with 4403
    when the page comes from another site (cross-site WebSocket hijacking)."""
    s = get_settings()
    origin = ws.headers.get("origin")
    allowed = {o.strip() for o in s.allowed_origins.split(",") if o.strip()}
    if origin is not None and origin not in allowed:
        await ws.close(code=4403, reason="origin not allowed")
        return
    await ws.accept()
    try:
        first = await asyncio.wait_for(ws.receive_json(), timeout=WS_AUTH_TIMEOUT_S)
        if not isinstance(first, dict) or first.get("type") != "auth" or not isinstance(first.get("token"), str):
            raise ValueError("first message must be auth")
        p = deps.principal_from_token(first["token"])
    except (asyncio.TimeoutError, ValueError, HTTPException, WebSocketDisconnect):
        await _close(ws, 4401, "log in first")
        return
    await hub.add(ws)
    try:
        await ws.send_json({"type": "snapshot", "user": {"username": p.username, "role": p.role},
                            "robots": [snap.to_wire() for snap in _fleet().snapshots.values()],
                            "fleet": ops.state() if ops is not None else None})
        left = (p.expires_at - datetime.now(p.expires_at.tzinfo)).total_seconds() if p.expires_at else 0
        await asyncio.wait_for(_drain(ws), timeout=max(1.0, left))
    except asyncio.TimeoutError:
        await _close(ws, 4401, "token expired")
    except WebSocketDisconnect:
        pass
    finally:
        await hub.remove(ws)


async def _drain(ws: WebSocket) -> None:
    while True:
        await ws.receive_text()  # browsers send nothing more; this just waits for close


async def _close(ws: WebSocket, code: int, reason: str) -> None:
    try:
        await ws.close(code=code, reason=reason)
    except RuntimeError:
        pass  # already closed
