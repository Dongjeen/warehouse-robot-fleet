"""Operations end to end with a real PostgreSQL: fleet pause, robot pause and maintenance, the
charging rules and alerts. Same setup as test_orders_api.py: MQTT is a list of sent commands and
a fake clock drives the timers."""

import os
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = [
    pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="needs TEST_DATABASE_URL (PostgreSQL)"),
    pytest.mark.anyio,
]

from .conftest import WMS, bearer
from .test_orders_api import _ack, _event, _place, _robot_says, anyio_backend, env  # noqa: F401 (fixtures)

_seq = {"n": 100}


async def _telemetry(fleet, rid, x, y, battery=80.0, status="idle", speed=0.0, task_id=None):
    _seq["n"] += 1
    await _robot_says(fleet, rid, "telemetry", {
        "ts": (datetime.now(timezone.utc) + timedelta(seconds=_seq["n"])).isoformat(), "seq": _seq["n"],
        "x": x, "y": y, "heading_deg": 0, "speed_mps": speed, "battery_pct": battery, "status": status,
        "task_id": task_id})


def _types(sent, rid=None):
    return [cmd.type for r, cmd in sent if rid is None or r == rid]


async def _order(c, wms_id, code="B-06-01"):
    return (await c.post("/api/wms/orders", auth=WMS, json={"wms_order_id": wms_id, "location_code": code})).json()


async def _audit_actions():
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models import AuditLog
    async with SessionLocal() as db:
        return [(a.actor, a.action, a.target) for a in (await db.execute(select(AuditLog).order_by(AuditLog.id))).scalars()]


async def test_fleet_pause_stops_everyone_and_holds_new_orders(env):
    c, fleet, d, sent, clock = env
    r = await c.post("/api/fleet/pause", json={"reason": "aisle blocked"})
    assert r.status_code == 200 and r.json()["paused"] and r.json()["paused_by"] == "test-operator"
    assert sorted(rid for rid, cmd in sent if cmd.type == "pause") == ["AMR-01", "AMR-02", "AMR-03"]
    assert all(f["held"] for f in r.json()["robots"].values())
    assert ("test-operator", "fleet.pause", "fleet") in await _audit_actions()
    # pressing twice changes nothing and sends nothing
    n = len(sent)
    assert (await c.post("/api/fleet/pause")).json()["paused"] and len(sent) == n

    order = await _order(c, "WMS-P1")
    await d.tick()
    detail = (await c.get(f"/api/orders/{order['id']}")).json()
    assert detail["status"] == "received" and detail["waiting_for"] == {"*": "fleet paused"}
    assert "assign_task" not in _types(sent)

    r = await c.post("/api/fleet/resume")
    assert not r.json()["paused"]
    assert sorted(rid for rid, cmd in sent if cmd.type == "resume") == ["AMR-01", "AMR-02", "AMR-03"]
    await d.tick()
    assert "assign_task" in _types(sent)
    assert ("test-operator", "fleet.resume", "fleet") in await _audit_actions()


async def test_paused_robot_keeps_its_job_and_its_clock_stops(env):
    from app.db import SessionLocal
    from app.models import Task

    c, fleet, d, sent, clock = env
    _place(fleet, "AMR-02", 20.0, 11.2)
    order = await _order(c, "WMS-P2")
    await d.tick()
    rid, cmd = sent[-1]
    assert rid == "AMR-02"
    await _robot_says(fleet, "AMR-02", "cmd/ack", _ack(cmd))

    r = await c.post("/api/robots/AMR-02/pause", json={"reason": "person in the aisle"})
    assert r.json()["paused"] and r.json()["held"] and _types(sent, "AMR-02")[-1] == "pause"
    clock.advance(500)
    # still its job: nothing was cancelled or re-assigned, and the task is not "late"
    await d.tick()
    await d.ops.tick()
    detail = (await c.get(f"/api/orders/{order['id']}")).json()
    assert detail["status"] == "assigned" and detail["robot_id"] == "AMR-02"
    alerts = (await c.get("/api/alerts")).json()
    assert not [a for a in alerts if a["kind"] == "task_delayed"]

    await c.post("/api/robots/AMR-02/resume")
    assert _types(sent, "AMR-02")[-1] == "resume"
    async with SessionLocal() as db:
        task = await db.get(Task, int(cmd.task_id[2:]))
    assert 499 <= task.paused_s <= 501  # the 500 s on hold don't count towards its timeout
    actions = [a[1] for a in await _audit_actions()]
    assert "robot.pause" in actions and "robot.resume" in actions


async def test_held_robot_that_still_moves_gets_the_pause_again(env):
    c, fleet, d, sent, clock = env
    await c.post("/api/robots/AMR-01/pause")
    n = _types(sent, "AMR-01").count("pause")
    await _telemetry(fleet, "AMR-01", 5, 5, status="moving", speed=1.0)  # lost the command
    assert _types(sent, "AMR-01").count("pause") == n  # sent just now: wait a moment
    clock.advance(fleet.settings.hold_resend_s + 0.5)
    await _telemetry(fleet, "AMR-01", 5.5, 5, status="moving", speed=1.0)
    assert _types(sent, "AMR-01").count("pause") == n + 1
    clock.advance(10)
    await _telemetry(fleet, "AMR-01", 5.5, 5, status="paused")  # now it obeys: nothing more is sent
    assert _types(sent, "AMR-01").count("pause") == n + 1
    assert fleet.snapshots["AMR-01"].to_wire()["held"] is True


async def test_maintenance_gives_the_job_back_and_blocks_new_work(env):
    c, fleet, d, sent, clock = env
    _place(fleet, "AMR-02", 20.0, 11.2)
    order = await _order(c, "WMS-M1")
    await d.tick()
    rid, cmd = sent[-1]
    assert rid == "AMR-02"
    await _robot_says(fleet, "AMR-02", "cmd/ack", _ack(cmd))

    r = await c.post("/api/robots/AMR-02/maintenance", json={"reason": "wheel check"})
    assert r.status_code == 200 and r.json()["mode"] == "maintenance" and r.json()["mode_reason"] == "wheel check"
    assert _types(sent, "AMR-02")[-2:] == ["cancel_task", "pause"]
    detail = (await c.get(f"/api/orders/{order['id']}")).json()
    assert detail["status"] == "requeued" and detail["attempts"] == 0  # not the robot's fault
    await d.tick()
    detail = (await c.get(f"/api/orders/{order['id']}")).json()
    assert detail["status"] == "assigned" and detail["robot_id"] != "AMR-02"

    order2 = await _order(c, "WMS-M2")
    _place(fleet, "AMR-02", 20.0, 11.2)  # nearest again, but in maintenance
    await d.tick()
    assert (await c.get(f"/api/orders/{order2['id']}")).json()["robot_id"] != "AMR-02"
    assert (await c.post("/api/robots/AMR-02/charge")).status_code == 409

    r = await c.post("/api/robots/AMR-02/maintenance/end")
    assert r.json()["mode"] == "active" and not r.json()["held"] and _types(sent, "AMR-02")[-1] == "resume"
    actions = [a[1] for a in await _audit_actions()]
    assert "robot.maintenance_on" in actions and "robot.maintenance_off" in actions


async def test_maintenance_is_refused_while_carrying_an_item(env):
    c, fleet, d, sent, clock = env
    _place(fleet, "AMR-02", 20.0, 11.2)
    order = await _order(c, "WMS-M3")
    await d.tick()
    cmd = sent[-1][1]
    await _robot_says(fleet, "AMR-02", "cmd/ack", _ack(cmd))
    await _robot_says(fleet, "AMR-02", "events", _event(cmd.task_id, "task_picked"))
    r = await c.post("/api/robots/AMR-02/maintenance")
    assert r.status_code == 409 and "carrying" in r.json()["detail"]
    assert (await c.get(f"/api/orders/{order['id']}")).json()["status"] == "delivering"
    assert (await c.get("/api/fleet")).json()["robots"]["AMR-02"]["mode"] == "active"


async def test_empty_battery_gives_the_job_back_and_drives_to_the_charger(env):
    c, fleet, d, sent, clock = env
    _place(fleet, "AMR-02", 20.0, 11.2)
    order = await _order(c, "WMS-B1")
    await d.tick()
    cmd = sent[-1][1]
    await _robot_says(fleet, "AMR-02", "cmd/ack", _ack(cmd))
    await _telemetry(fleet, "AMR-02", 20.0, 11.2, battery=18, status="moving", speed=1.0, task_id=cmd.task_id)

    await d.ops.tick()
    kinds = _types(sent, "AMR-02")
    assert kinds[-2:] == ["cancel_task", "go_to"]
    go = sent[-1][1]
    home = fleet.configs["AMR-02"].robot.home_pose
    assert go.purpose == "charge" and tuple(go.route[-1]) == (round(home.x, 2), round(home.y, 2))
    detail = (await c.get(f"/api/orders/{order['id']}")).json()
    assert detail["status"] == "requeued" and detail["attempts"] == 0
    alerts = {a["kind"]: a for a in (await c.get("/api/alerts")).json()}
    assert alerts["battery_critical"]["robot_id"] == "AMR-02"

    # the trip is acknowledged and the robot arrives
    await _robot_says(fleet, "AMR-02", "cmd/ack", _ack(go))
    assert d.ops.trips["AMR-02"].acked
    await _robot_says(fleet, "AMR-02", "events", {"ts": datetime.now(timezone.utc).isoformat(), "type": "trip_arrived",
                                                  "detail": {"trip_id": go.task_id, "purpose": "charge"}})
    assert d.ops.trips["AMR-02"].arrived_at is not None  # kept a moment (telemetry may lag), then dropped
    n = len(sent)
    await d.ops.tick()
    assert len(sent) == n  # the last telemetry still shows it on the way: no second trip
    await _telemetry(fleet, "AMR-02", home.x, home.y, battery=19, status="charging")
    clock.advance(4)
    await d.ops.tick()
    assert "AMR-02" not in d.ops.trips and len(sent) == n  # nothing new: it charges
    alerts = {a["kind"] for a in (await c.get("/api/alerts?robot_id=AMR-02")).json()}
    assert "battery_critical" not in alerts  # charging is the fix


async def test_trip_without_an_ack_is_sent_again_then_raises_an_alert(env):
    c, fleet, d, sent, clock = env
    _place(fleet, "AMR-01", 20.0, 10.0, battery=25)
    await d.ops.tick()
    go = sent[-1][1]
    assert sent[-1][0] == "AMR-01" and go.type == "go_to"
    for _ in range(fleet.settings.cmd_resends):
        clock.advance(fleet.settings.ack_timeout_s + 0.5)
        await d.ops.tick()
        assert sent[-1][1].cmd_id == go.cmd_id
    clock.advance(fleet.settings.ack_timeout_s + 0.5)
    await d.ops.tick()
    alerts = {a["kind"]: a for a in (await c.get("/api/alerts?robot_id=AMR-01")).json()}
    assert "cmd_ack_timeout" in alerts and alerts["cmd_ack_timeout"]["needs_ack"]


async def test_alerts_open_close_and_need_an_acknowledgement_for_events(env):
    c, fleet, d, sent, clock = env
    _place(fleet, "AMR-03", 2.0, 6.0, battery=25, status="idle")  # on its charger spot, not charging yet
    await d.ops.tick()
    alerts = (await c.get("/api/alerts")).json()
    low = next(a for a in alerts if a["kind"] == "battery_low")
    assert low["robot_id"] == "AMR-03" and low["severity"] == "warning" and not low["needs_ack"]

    _place(fleet, "AMR-03", 2.0, 6.0, battery=60, status="charging")
    await d.ops.tick()
    assert not [a for a in (await c.get("/api/alerts")).json() if a["kind"] == "battery_low"]
    history = (await c.get("/api/alerts?state=all")).json()
    assert next(a for a in history if a["id"] == low["id"])["resolved_at"]

    # an order that fails stays in the list until someone acknowledges it
    _place(fleet, "AMR-01", 20.0, 11.2)
    order = await _order(c, "WMS-A1")
    await d.tick()
    cmd = sent[-1][1]
    await _robot_says(fleet, sent[-1][0], "cmd/ack", _ack(cmd))
    await _robot_says(fleet, sent[-1][0], "events", _event(cmd.task_id, "task_picked"))
    await _robot_says(fleet, sent[-1][0], "events", _event(cmd.task_id, "task_failed", reason="dropped the box"))
    failed = next(a for a in (await c.get("/api/alerts")).json() if a["kind"] == "order_failed")
    assert failed["order_id"] == order["id"] and "dropped the box" in failed["message"] and failed["needs_ack"]
    await d.ops.tick()
    assert [a for a in (await c.get("/api/alerts")).json() if a["kind"] == "order_failed"]  # rules leave it
    r = await c.post(f"/api/alerts/{failed['id']}/ack")
    assert r.json()["acked_by"] == "test-operator" and r.json()["resolved_at"]
    assert not [a for a in (await c.get("/api/alerts")).json() if a["kind"] == "order_failed"]
    assert ("test-operator", "alert.ack", f"alert:{failed['id']}") in await _audit_actions()
    assert (await c.post("/api/alerts/99999/ack")).status_code == 404


async def test_silent_robot_raises_no_response_after_30_seconds(env):
    c, fleet, d, sent, clock = env
    snap = fleet.snapshots["AMR-01"]
    snap.last_seen_at = clock.now - timedelta(seconds=31)
    await d.ops.tick()
    assert "no_response" in {a["kind"] for a in (await c.get("/api/alerts?robot_id=AMR-01")).json()}
    snap.last_seen_at = clock.now
    await d.ops.tick()
    assert "no_response" not in {a["kind"] for a in (await c.get("/api/alerts?robot_id=AMR-01")).json()}


async def test_send_to_charger_and_robot_detail(env):
    c, fleet, d, sent, clock = env
    _place(fleet, "AMR-01", 20.0, 10.0, battery=70)
    r = await c.post("/api/robots/AMR-01/charge")
    assert r.status_code == 200 and r.json()["trip"]["purpose"] == "charge"
    assert sent[-1][0] == "AMR-01" and sent[-1][1].type == "go_to"
    assert ("test-operator", "robot.send_to_charger", "robot:AMR-01") in await _audit_actions()

    _place(fleet, "AMR-02", 20.0, 11.2)
    await _order(c, "WMS-D1")
    await d.tick()
    assert (await c.post("/api/robots/AMR-02/charge")).status_code == 409  # busy with an order

    detail = (await c.get("/api/robots/AMR-02/detail", headers=bearer("viewer"))).json()
    assert detail["robot"]["id"] == "AMR-02" and detail["robot"]["battery_warn_pct"] == 30
    assert detail["task"]["wms_order_id"] == "WMS-D1" and detail["state"]["robot_id"] == "AMR-02"
    assert detail["ops"]["mode"] == "active" and detail["fleet_paused"] is False
    assert isinstance(detail["battery"], list) and isinstance(detail["events"], list)
    assert (await c.get("/api/robots/NOPE/detail")).status_code == 404
