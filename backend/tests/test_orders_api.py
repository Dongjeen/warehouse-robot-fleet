"""Orders end to end with a real PostgreSQL: WMS intake, assignment, robot acks and progress,
re-assignment after a silent robot, webhooks. MQTT is replaced by a list of sent commands and a
fake clock drives the timeouts."""

import json
import os
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = [
    pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="needs TEST_DATABASE_URL (PostgreSQL)"),
    pytest.mark.anyio,
]
from fleet_schemas import signing

from .conftest import WEBHOOK_SECRET, WMS, WmsAuth, bearer


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Clock:
    def __init__(self):
        self.now = datetime(2027, 1, 5, 9, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


@pytest.fixture
async def env():
    import httpx
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, text

    from app import main
    from app.config import get_settings
    from app.fleet import Fleet
    from app.layout import get_layout
    from app.orders.engine import Dispatcher

    sync = create_engine(get_settings().database_url)
    with sync.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    cfg = Config(os.path.join(os.path.dirname(__file__), "../alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(os.path.dirname(__file__), "../alembic"))
    command.upgrade(cfg, "head")

    sent = []

    async def publish(robot_id, cmd):
        sent.append((robot_id, cmd))

    clock = Clock()
    main.fleet = Fleet(get_settings(), get_layout(), main.hub)
    main.dispatcher = Dispatcher(get_settings(), main.fleet, main.hub, publish=publish, clock=clock)
    main.fleet.dispatcher = main.dispatcher
    from app.ops.monitor import Operations
    main.ops = Operations(get_settings(), main.fleet, main.hub, main.dispatcher, publish=publish,
                          clock=clock)
    main.fleet.ops = main.dispatcher.ops = main.ops
    await main.fleet.seed_and_load()
    await main.ops.load()
    # every demo robot has applied layout v1 and stands on its charger spot
    with sync.begin() as conn:
        conn.execute(text("UPDATE robots SET applied_layout_version = 1"))
    sync.dispose()
    for rid, cfg_ in main.fleet.configs.items():
        _place(main.fleet, rid, cfg_.robot.home_pose.x, cfg_.robot.home_pose.y, battery=90)
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=bearer("operator")) as c:
        yield c, main.fleet, main.dispatcher, sent, clock


def _place(fleet, rid, x, y, battery=90.0, status="idle", online=True):
    from app.state import RobotSnapshot
    now = datetime.now(timezone.utc)
    fleet.snapshots[rid] = RobotSnapshot(robot_id=rid, x=x, y=y, heading_deg=0, speed_mps=0, battery_pct=battery,
                                         status=status, task_id=None, seq=1, robot_ts=now, last_seen_at=now,
                                         online=online)


async def _robot_says(fleet, rid, kind, body):
    await fleet.handle(f"wh/site01/robots/{rid}/{kind}", json.dumps(body))


def _event(task_id, type_, **detail):
    return {"ts": datetime.now(timezone.utc).isoformat(), "type": type_, "detail": {"task_id": task_id, **detail}}


def _ack(cmd, accepted=True, reason=None):
    return {"cmd_id": cmd.cmd_id, "task_id": cmd.task_id, "ts": datetime.now(timezone.utc).isoformat(),
            "accepted": accepted, "reason": reason}


async def test_wms_intake_is_authenticated_and_idempotent(env):
    c, *_ = env
    body = {"wms_order_id": "WMS-1001", "location_code": "B-03-02", "priority": 7}
    assert (await c.post("/api/wms/orders", json=body)).status_code == 401
    assert (await c.post("/api/wms/orders", json=body, auth=WmsAuth(secret="a-wrong-secret-xyz"))).status_code == 401

    first = await c.post("/api/wms/orders", json=body, auth=WMS)
    assert first.status_code == 201
    order = first.json()
    assert order["status"] == "received" and order["rack"] == "R-B" and order["bay"] == 3 and order["level"] == 2
    assert order["dropoff"] in ("PACK-1", "PACK-2")

    again = await c.post("/api/wms/orders", json=body, auth=WMS)
    assert again.status_code == 200 and again.headers["Idempotent-Replayed"] == "true"
    assert again.json()["id"] == order["id"]

    changed = await c.post("/api/wms/orders", json={**body, "location_code": "C-01-01"}, auth=WMS)
    assert changed.status_code == 409
    unknown = await c.post("/api/wms/orders", json={"wms_order_id": "WMS-1002", "location_code": "Z-99-99"}, auth=WMS)
    assert unknown.status_code == 422
    assert len((await c.get("/api/orders")).json()) == 1
    status = (await c.get("/api/wms/orders/WMS-1001", auth=WMS)).json()
    assert status["status"] == "received"


async def test_order_goes_to_the_nearest_robot_and_completes(env):
    import httpx
    from app.db import SessionLocal
    from app.models import WebhookOutbox
    from sqlalchemy import select

    c, fleet, d, sent, clock = env
    _place(fleet, "AMR-02", 20.0, 11.2, battery=80)  # in the aisle right next to the pickup point
    order = (await c.post("/api/wms/orders", auth=WMS,
                          json={"wms_order_id": "WMS-2001", "location_code": "B-06-01"})).json()
    await d.tick()
    assert [(rid, cmd.type) for rid, cmd in sent] == [("AMR-02", "assign_task")]
    cmd = sent[0][1]
    assert cmd.pickup.location_code == "B-06-01" and cmd.route_to_pickup[0] == (20.0, 11.2)
    assert cmd.route_home is not None  # back to its charger after the drop-off

    await _robot_says(fleet, "AMR-02", "cmd/ack", _ack(cmd))
    await _robot_says(fleet, "AMR-02", "events", _event(cmd.task_id, "task_at_pickup"))
    assert (await c.get(f"/api/orders/{order['id']}")).json()["status"] == "picking"
    await _robot_says(fleet, "AMR-02", "events", _event(cmd.task_id, "task_picked"))
    await _robot_says(fleet, "AMR-02", "events", _event(cmd.task_id, "task_completed"))
    await _robot_says(fleet, "AMR-02", "events", _event(cmd.task_id, "task_completed"))  # QoS 1 duplicate
    detail = (await c.get(f"/api/orders/{order['id']}")).json()
    assert detail["status"] == "completed" and detail["robot_id"] == "AMR-02"
    assert [t["to"] for t in detail["timeline"]] == ["received", "assigned", "picking", "delivering", "completed"]
    assert detail["tasks"][0]["status"] == "done"
    assert (await c.get("/api/orders/stats")).json()["completed_24h"] == 1

    # webhook: the first try fails (WMS down), the retry delivers everything in order
    got = []

    def wms(request):
        if not got and request.headers["X-Fleet-Event-Id"] == "1" and not getattr(wms, "failed", False):
            wms.failed = True
            return httpx.Response(503)
        # signed with the webhook secret: the WMS can check it came from the fleet backend
        signing.verify({"fleet": WEBHOOK_SECRET}, request.headers, "POST", request.url.raw_path.decode(), request.content)
        got.append(json.loads(request.content))
        return httpx.Response(200)

    d.s = d.s.model_copy(update={"wms_webhook_url": "http://wms.test/webhook"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(wms)) as http:
        assert await d.deliver_webhooks(http) == 0
        assert await d.deliver_webhooks(http) == 0  # back-off: not due yet
        clock.advance(2)
        assert await d.deliver_webhooks(http) == 5
    assert [g["status"] for g in got] == ["received", "assigned", "picking", "delivering", "completed"]
    async with SessionLocal() as db:
        rows = (await db.execute(select(WebhookOutbox).order_by(WebhookOutbox.id))).scalars().all()
    assert rows[0].attempts == 1 and all(r.delivered_at for r in rows)


async def test_silent_robot_gets_the_command_again_then_the_order_moves_on(env):
    c, fleet, d, sent, clock = env
    _place(fleet, "AMR-01", 20.0, 11.2)  # nearest, but it will never answer
    order = (await c.post("/api/wms/orders", auth=WMS,
                          json={"wms_order_id": "WMS-3001", "location_code": "B-06-01"})).json()
    await d.tick()
    first = sent[-1]
    assert first[0] == "AMR-01"
    for _ in range(2):  # two re-sends with the same cmd_id (robots handle a cmd_id once)
        clock.advance(d.s.ack_timeout_s + 0.5)
        await d.tick()
        assert sent[-1][0] == "AMR-01" and sent[-1][1].cmd_id == first[1].cmd_id
    clock.advance(d.s.ack_timeout_s + 0.5)
    await d.tick()
    kinds = [(rid, cmd.type) for rid, cmd in sent[3:]]
    assert ("AMR-01", "cancel_task") in kinds  # in case it starts the job late
    assert kinds[-1][1] == "assign_task" and kinds[-1][0] != "AMR-01"  # someone else took it
    detail = (await c.get(f"/api/orders/{order['id']}")).json()
    assert detail["status"] == "assigned" and detail["attempts"] == 1
    assert [t["status"] for t in detail["tasks"]] == ["timed_out", "sent"]
    assert "requeued" in [t["to"] for t in detail["timeline"]]

    # the late ack from the first robot changes nothing
    await _robot_says(fleet, "AMR-01", "cmd/ack", _ack(first[1]))
    assert (await c.get(f"/api/orders/{order['id']}")).json()["robot_id"] != "AMR-01"


async def test_one_robot_gets_one_order_at_a_time(env):
    c, fleet, d, sent, clock = env
    for rid in ("AMR-02", "AMR-03"):
        _place(fleet, rid, 2.0, 4.0, online=False)
    for n in (1, 2):
        await c.post("/api/wms/orders", auth=WMS, json={"wms_order_id": f"WMS-40{n}", "location_code": "A-02-01"})
    await d.tick()
    await d.tick()
    assert [rid for rid, _ in sent] == ["AMR-01"]
    orders = (await c.get("/api/orders")).json()
    assert sorted(o["status"] for o in orders) == ["assigned", "received"]
    waiting = next(o for o in orders if o["status"] == "received")
    why = (await c.get(f"/api/orders/{waiting['id']}")).json()["waiting_for"]
    assert why == {"AMR-01": "busy", "AMR-02": "offline", "AMR-03": "offline"}


async def test_failures_requeue_before_pickup_and_fail_after(env):
    c, fleet, d, sent, clock = env
    order = (await c.post("/api/wms/orders", auth=WMS,
                          json={"wms_order_id": "WMS-5001", "location_code": "C-02-01", "priority": 9})).json()
    await d.tick()
    rid, cmd = sent[-1]
    await _robot_says(fleet, rid, "cmd/ack", _ack(cmd))
    await _robot_says(fleet, rid, "events", _event(cmd.task_id, "task_failed", reason="item not found"))
    detail = (await c.get(f"/api/orders/{order['id']}")).json()
    assert detail["status"] == "requeued" and detail["fail_reason"] == "item not found"

    await d.tick()
    rid2, cmd2 = sent[-1]
    assert rid2 != rid
    await _robot_says(fleet, rid2, "events", _event(cmd2.task_id, "task_picked"))  # no ack, no at_pickup
    assert (await c.get(f"/api/orders/{order['id']}")).json()["status"] == "delivering"
    await fleet._mark_offline(rid2, reason="lwt_or_disconnect")  # goes away with the item on board
    detail = (await c.get(f"/api/orders/{order['id']}")).json()
    assert detail["status"] == "failed" and detail["fail_reason"] == "robot went offline"


async def test_cancel_stops_the_robot(env):
    c, fleet, d, sent, clock = env
    order = (await c.post("/api/orders", json={"location_code": "D-04-01"})).json()
    assert order["wms_order_id"].startswith("UI-") and order["source"] == "ui"
    await d.tick()
    rid, cmd = sent[-1]
    res = await c.post(f"/api/orders/{order['id']}/cancel")
    assert res.json()["status"] == "cancelled"
    assert sent[-1][0] == rid and sent[-1][1].type == "cancel_task" and sent[-1][1].task_id == cmd.task_id
    assert (await c.post(f"/api/orders/{order['id']}/cancel")).status_code == 409
    await d.tick()  # the robot is free again: nothing else to do
    assert len(sent) == 2


async def test_random_orders_and_locations(env):
    c, *_ = env
    locs = (await c.get("/api/orders/locations")).json()
    assert locs["layout_version"] == 1 and "A-01-01" in locs["locations"] and locs["dropoffs"] == ["PACK-1", "PACK-2"]
    made = (await c.post("/api/orders/random?count=5")).json()
    assert len(made) == 5 and all(o["location_code"] in locs["locations"] for o in made)
