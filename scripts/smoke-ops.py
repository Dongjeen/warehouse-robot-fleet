#!/usr/bin/env python3
"""Operations against the running stack: pause, maintenance, send to charger, alerts.
Used by CI (after the other smoke tests); locally:

    WMS_AUTO_ORDERS_EVERY_S=0 SIM_TIME_SCALE=5 docker compose up -d --build --wait
    python3 scripts/smoke-ops.py            add --no-radio to skip the last (slow) step

  roles     a viewer can't pause the fleet or put a robot into maintenance
  pause     fleet pause: every robot reports "paused" and a new order waits; resume: it is done
  maint.    a robot in maintenance stands still and gets no orders; the others do the work
  radio     the simulator is restarted with SIM_LINK_DROP: the silent robot raises the
            "no response" alert after 30 s, and it closes when the robot talks again
  audit     every button press above is in the audit log under the user's name

Standard library only (and `docker compose` for the radio step).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fleet  # noqa: E402  (scripts/fleet.py)

failures: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    print(f"{'ok  ' if ok else 'FAIL'} {what}" + (f"   ({detail})" if detail and not ok else ""))
    if not ok:
        failures.append(what)


def api(method: str, path: str, token: str, body: dict | None = None):
    h = {"Authorization": f"Bearer {token}"}
    raw = None
    if body is not None:
        raw = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    status, _, data = fleet.request(method, path, raw, h)
    try:
        return status, json.loads(data) if data else None
    except ValueError:
        return status, data


def wait(what: str, fn, timeout: float = 30, every: float = 1.0):
    """Poll until fn() is truthy; returns its value (or None after the timeout)."""
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(every)
    print(f"     (gave up waiting: {what})")
    return None


def robots(token: str) -> dict[str, dict]:
    return {r["robot_id"]: r for r in api("GET", "/api/robots", token)[1]}


def send_order(wms_id: str, code: str = "B-03-02") -> dict:
    status, _, raw = fleet.wms("POST", "/api/wms/orders", json.dumps({"wms_order_id": wms_id, "location_code": code}))
    assert status in (200, 201), f"order {wms_id}: HTTP {status} {raw[:200]!r}"
    return json.loads(raw)


def order(token: str, oid: int) -> dict:
    return api("GET", f"/api/orders/{oid}", token)[1]


def main() -> None:
    run = str(int(time.time()))[-6:]
    viewer, op, admin = fleet.login("viewer"), fleet.login("operator"), fleet.login("admin")

    print("-- roles")
    for path in ("/api/fleet/pause", "/api/robots/AMR-01/maintenance", "/api/robots/AMR-01/pause",
                 "/api/robots/AMR-01/charge"):
        check(api("POST", path, viewer)[0] == 403, f"viewer: POST {path} -> 403")

    print("-- fleet pause")
    status, state = api("POST", "/api/fleet/pause", op, {"reason": "smoke test"})
    check(status == 200 and state["paused"], "operator pauses the fleet")
    # (robots that are offline, like the one the setup test registered, can't answer)
    paused = wait("every robot reports paused",
                  lambda: all(r["status"] in ("paused", "offline") for r in robots(viewer).values()), timeout=20)
    check(bool(paused), "every online robot stops and reports \"paused\"")
    o = send_order(f"OPS-{run}-1")
    time.sleep(4)
    d = order(viewer, o["id"])
    check(d["status"] == "received" and (d.get("waiting_for") or {}).get("*") == "fleet paused",
          "an order that arrives during the pause waits", d.get("status"))
    status, state = api("POST", "/api/fleet/resume", op)
    check(status == 200 and not state["paused"], "operator resumes the fleet")
    check(bool(wait("robots move again", lambda: not any(r["status"] == "paused" for r in robots(viewer).values()),
                    timeout=20)), "no robot reports \"paused\" any more")
    done = wait("order completed", lambda: order(viewer, o["id"])["status"] == "completed", timeout=120, every=2)
    check(bool(done), "the waiting order is delivered after the resume", order(viewer, o["id"])["status"])

    print("-- maintenance")
    status, flags = api("POST", "/api/robots/AMR-01/maintenance", op, {"reason": "smoke test"})
    check(status == 200 and flags["mode"] == "maintenance" and flags["held"], "AMR-01 goes into maintenance",
          str(flags))
    check(bool(wait("AMR-01 paused", lambda: robots(viewer)["AMR-01"]["status"] == "paused", timeout=20)),
          "AMR-01 stands still")
    orders = [send_order(f"OPS-{run}-M{i}", code) for i, code in enumerate(("A-01-01", "A-02-01", "B-01-02"))]
    finished = wait("orders done", lambda: all(order(viewer, x["id"])["status"] == "completed" for x in orders),
                    timeout=180, every=2)
    check(bool(finished), "the other robots deliver 3 orders")
    used = {t["robot_id"] for x in orders for t in order(viewer, x["id"])["tasks"]}
    check("AMR-01" not in used, "no order went to the robot in maintenance", str(used))
    status, flags = api("POST", "/api/robots/AMR-01/maintenance/end", op)
    check(status == 200 and flags["mode"] == "active", "maintenance ends")
    check(bool(wait("AMR-01 resumes", lambda: robots(viewer)["AMR-01"]["status"] != "paused", timeout=20)),
          "AMR-01 is back in service")

    print("-- one robot, send to charger, robot page")
    check(api("POST", "/api/robots/AMR-02/pause", op)[0] == 200, "operator pauses AMR-02")
    check(bool(wait("AMR-02 paused", lambda: robots(viewer)["AMR-02"]["status"] == "paused", timeout=20)),
          "AMR-02 reports paused")
    check(api("POST", "/api/robots/AMR-02/charge", op)[0] == 409, "a paused robot can't be sent to the charger")
    check(api("POST", "/api/robots/AMR-02/resume", op)[0] == 200, "operator resumes AMR-02")
    wait("AMR-02 idle", lambda: robots(viewer)["AMR-02"]["status"] in ("idle", "charging"), timeout=30)
    status, _ = api("POST", "/api/robots/AMR-02/charge", op)
    check(status in (200, 409), "send to charger answers", str(status))
    status, detail = api("GET", "/api/robots/AMR-02/detail", viewer)
    check(status == 200 and detail["robot"]["id"] == "AMR-02" and len(detail["battery"]) > 0
          and any(e["type"] == "robot_pause" for e in detail["events"]),
          "robot page: settings, battery history and the pause in its events")

    if "--no-radio" not in sys.argv:
        print("-- radio outage (SIM_LINK_DROP)")
        env = {**os.environ, "SIM_LINK_DROP": "AMR-03:3:45"}
        subprocess.run(["docker", "compose", "up", "-d", "--no-deps", "simulator"], env=env, check=True,
                       capture_output=True)

        def no_response(open_: bool):
            alerts = api("GET", "/api/alerts?robot_id=AMR-03", viewer)[1]
            found = any(a["kind"] == "no_response" for a in alerts)
            return found if open_ else not found

        check(bool(wait("no_response alert", lambda: no_response(True), timeout=60, every=2)),
              "AMR-03 goes silent: \"no response\" alert after 30 s")
        check(bool(wait("alert closes", lambda: no_response(False), timeout=40, every=2)),
              "AMR-03 talks again: the alert closes by itself")
        subprocess.run(["docker", "compose", "up", "-d", "--no-deps", "simulator"],
                       env={k: v for k, v in os.environ.items() if k != "SIM_LINK_DROP"}, check=True, capture_output=True)

    print("-- audit")
    status, rows = api("GET", "/api/audit?limit=200", admin)
    seen = {(r["actor"], r["action"]) for r in rows} if status == 200 else set()
    for action in ("fleet.pause", "fleet.resume", "robot.maintenance_on", "robot.maintenance_off",
                   "robot.pause", "robot.resume"):
        check(("operator", action) in seen, f"audit log: operator {action}")

    print()
    if failures:
        print(f"operations smoke test FAILED: {len(failures)} check(s)")
        for f in failures:
            print(f"  - {f}")
        sys.exit(1)
    print("operations smoke test passed")


if __name__ == "__main__":
    main()
