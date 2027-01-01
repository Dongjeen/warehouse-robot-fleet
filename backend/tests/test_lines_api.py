"""Packaging lines end to end with a real PostgreSQL: PLC tags over (fake) MQTT, production per
minute, stops, OEE over the API, stop reasons by operators (audited) and the line alerts."""

import json
import os
from datetime import timedelta

import pytest

pytestmark = [
    pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="needs TEST_DATABASE_URL (PostgreSQL)"),
    pytest.mark.anyio,
]

from .conftest import bearer
from .test_ops_api import _audit_actions
from .test_orders_api import Clock, anyio_backend, env  # noqa: F401 (fixtures)


@pytest.fixture
async def lenv(env):
    from app import main
    from app.config import get_settings
    from app.lines.service import Lines

    c, fleet, d, sent, _ = env
    clock = Clock()
    main.lines = Lines(get_settings(), main.hub, clock=clock)
    main.lines.ops = main.ops
    fleet.lines = main.lines
    await main.lines.load()
    yield c, fleet, main.lines, clock


class Plc:
    """Plays one line's PLC: cumulative counters, seq, one message per call."""

    def __init__(self, fleet, clock, line_id="PKG-L1", boot="boot-1"):
        self.fleet, self.clock, self.line_id, self.boot = fleet, clock, line_id, boot
        self.seq, self.processed, self.defective, self.seal = 0, 0, 0, 0

    async def send(self, state="execute", reason=0, made=0, rejects=0, advance=1.0, **extra):
        self.clock.advance(advance)
        self.seq += 1
        self.processed += made
        self.defective += rejects
        self.seal += rejects
        body = {"ts": self.clock.now.isoformat(), "seq": self.seq, "boot_id": self.boot, "state": state,
                "mode": "production", "stop_reason": reason, "cur_speed_ppm": 110.0 if state == "execute" else 0.0,
                "rated_speed_ppm": 120.0, "processed_count": self.processed, "defective_count": self.defective,
                "defect_counts": {"seal": self.seal}, "product": "SUP-250G-ZIP", "work_order": "WO-1", **extra}
        await self.fleet.handle(f"wh/site01/lines/{self.line_id}/tags", json.dumps(body))

    async def run_for(self, seconds, rejects_every=0):
        for i in range(int(seconds)):
            await self.send(made=2, rejects=1 if rejects_every and i % rejects_every == 0 else 0)


async def _stops(line_id="PKG-L1"):
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models import LineStop
    async with SessionLocal() as db:
        return list((await db.execute(select(LineStop).where(LineStop.line_id == line_id)
                                      .order_by(LineStop.id))).scalars())


async def test_demo_lines_are_registered_with_their_own_broker_passwords(lenv):
    c, fleet, lines, clock = lenv
    from app.db import SessionLocal
    from app.setup.mqtt_accounts import verify_password
    from fleet_schemas.demo_credentials import plc_password
    async with SessionLocal() as db:
        entries = await lines.password_entries(db)
    assert sorted(entries) == ["PKG-L1", "PKG-L2"]
    assert verify_password(plc_password("test-demo-plc-secret", "PKG-L1"), entries["PKG-L1"])
    assert not verify_password(plc_password("test-demo-plc-secret", "PKG-L2"), entries["PKG-L1"])
    summary = (await c.get("/api/lines")).json()
    assert [x["line"]["line_id"] for x in summary["lines"]] == ["PKG-L1", "PKG-L2"]
    assert summary["lines"][0]["line"]["seen"] is False and summary["lines"][0]["oee"]["oee"] is None


async def test_tags_become_production_stops_and_oee(lenv):
    c, fleet, lines, clock = lenv
    plc = Plc(fleet, clock)
    await plc.send()  # baseline
    await plc.run_for(120, rejects_every=20)  # 2 min running at 120 packs/min: 240 packs, 6 rejects
    await plc.send(state="held", reason=103)  # cutter jam
    for _ in range(59):
        await plc.send(state="held", reason=103)
    await plc.send(state="idle", reason=401)  # a scheduled break: planned, not a loss
    for _ in range(29):
        await plc.send(state="idle", reason=401)
    await plc.send()  # running again

    r = (await c.get("/api/lines/PKG-L1?window=1h")).json()
    o = r["oee"]
    assert o["good"] == 234 and o["rejects"] == 6
    assert o["run_s"] == 121 and o["down_s"] == 60 and o["planned_s"] == 30
    assert o["availability"] == pytest.approx(121 / 181, abs=0.01)
    assert o["performance"] == pytest.approx(240 / 242, abs=0.01)  # 2 packs/s vs 120/min ideal
    assert o["quality"] == pytest.approx(234 / 240)
    assert [(p["reason_code"], p["seconds"]) for p in r["pareto"]] == [(103, 60)]
    assert r["defects"]["seal"] == 6
    stops = r["stops"]  # newest first
    assert [(s["category"], s["reason_code"], s["duration_s"]) for s in stops] == [("planned", 401, 30), ("down", 103, 60)]
    assert r["line"]["category"] == "running" and r["line"]["product"] == "SUP-250G-ZIP"
    assert sum(b["good"] for b in r["buckets"]) == 234
    summary = (await c.get("/api/lines?window=1h")).json()["lines"][0]
    assert summary["oee"]["oee"] == pytest.approx(o["oee"])


async def test_unknown_stop_is_classified_by_an_operator_and_audited(lenv):
    c, fleet, lines, clock = lenv
    plc = Plc(fleet, clock)
    await plc.run_for(5)
    for _ in range(20):
        await plc.send(state="stopped", reason=0)  # stopped on the HMI without a reason
    await plc.send()
    summary = (await c.get("/api/lines?window=1h")).json()["lines"][0]
    assert summary["unclassified"] == 1
    stop = next(s for s in (await c.get("/api/lines/PKG-L1?window=1h")).json()["stops"] if s["reason_code"] == 900)
    url = f"/api/lines/PKG-L1/stops/{stop['id']}/reason"

    r = await c.post(url, json={"reason_code": 103}, headers=bearer("viewer"))
    assert r.status_code == 403  # viewers only look
    r = await c.post(url, json={"reason_code": 401})
    assert r.status_code == 403 and "admin" in r.json()["detail"]  # operator can't make it "planned"
    r = await c.post(url, json={"reason_code": 103, "note": "blade worn"})
    assert r.status_code == 200, r.text
    assert r.json()["label"] == "Cutter jam" and r.json()["plc_reason_code"] == 900
    assert r.json()["classified_by"] == "test-operator" and r.json()["note"] == "blade worn"
    assert ("test-operator", "line.stop_reason", f"line:PKG-L1:stop:{stop['id']}") in await _audit_actions()
    assert (await c.get("/api/lines?window=1h")).json()["lines"][0]["unclassified"] == 0

    r = await c.post(url, json={"reason_code": 403}, headers=bearer("admin"))
    assert r.status_code == 200 and r.json()["category"] == "planned"  # an admin may
    o = (await c.get("/api/lines/PKG-L1?window=1h")).json()["oee"]
    assert o["down_s"] == 0 and o["planned_s"] == 20
    assert (await c.post(url, json={"reason_code": 900})).status_code == 422
    assert (await c.post("/api/lines/PKG-L2/stops/%d/reason" % stop["id"], json={"reason_code": 103})).status_code == 404


async def test_silence_opens_no_data_and_alerts_and_data_closes_them(lenv):
    c, fleet, lines, clock = lenv
    from app.ops import alerts as A
    plc = Plc(fleet, clock)
    await plc.run_for(3)
    clock.advance(40)  # the gateway goes quiet
    await lines.tick()
    stops = await _stops()
    assert [(s.category, s.ended_at) for s in stops] == [("no_data", None)]
    assert lines.ops.is_open(A.key("line_no_data", "PKG-L1"))
    line = (await c.get("/api/lines?window=1h")).json()["lines"][0]["line"]
    assert line["online"] is False and line["category"] == "no_data"
    alerts = (await c.get("/api/alerts?state=open&line_id=PKG-L1")).json()
    assert [a["kind"] for a in alerts] == ["line_no_data"] and alerts[0]["detail"]["line_id"] == "PKG-L1"

    await plc.send(state="aborted", reason=101)  # back, but with a film break
    await lines.tick()
    stops = await _stops()
    assert [(s.category, s.reason_code, s.ended_at is not None) for s in stops] == [("no_data", 0, True), ("down", 101, False)]
    assert not lines.ops.is_open(A.key("line_no_data", "PKG-L1"))
    o = (await c.get("/api/lines/PKG-L1?window=1h")).json()["oee"]
    assert o["no_data_s"] == 41 and o["run_s"] == 2  # silence is neither running nor stopped

    clock.advance(181)  # film break longer than 3 min -> alert
    await plc.send(state="aborted", reason=101)
    await lines.tick()
    assert lines.ops.is_open(A.key("line_down", "PKG-L1"))
    await plc.send()
    await lines.tick()
    assert not lines.ops.is_open(A.key("line_down", "PKG-L1"))


async def test_lwt_offline_and_bad_messages(lenv):
    c, fleet, lines, clock = lenv
    plc = Plc(fleet, clock)
    await plc.run_for(2)
    await fleet.handle("wh/site01/lines/PKG-L1/status", json.dumps({"state": "offline"}))
    assert [s.category for s in await _stops()] == ["no_data"]
    await fleet.handle("wh/site01/lines/PKG-L9/tags", "{}")  # not a registered line
    await plc.send(extra_field=1)  # strict contract
    await fleet.handle("wh/site01/lines/PKG-L1/tags", "not json")
    plc.clock.advance(1)
    await fleet.handle("wh/site01/lines/PKG-L1/tags", json.dumps({  # clock 10 min off
        "ts": (clock.now + timedelta(minutes=10)).isoformat(), "seq": 999, "boot_id": "boot-1", "state": "execute",
        "cur_speed_ppm": 1, "rated_speed_ppm": 1, "processed_count": 0, "defective_count": 0, "product": "X"}))
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models import Event
    async with SessionLocal() as db:
        types = set((await db.execute(select(Event.type).where(Event.type.startswith("line_rejected")))).scalars())
    assert types == {"line_rejected_unknown_line", "line_rejected_invalid_message", "line_rejected_bad_json",
                     "line_rejected_clock_skew"}
    assert (await c.get("/api/lines?window=2w")).status_code == 422
    assert (await c.get("/api/lines/AMR-01")).status_code == 404
