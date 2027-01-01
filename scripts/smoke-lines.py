#!/usr/bin/env python3
"""Packaging lines (phase 8) against the running stack. Used by CI; locally:

    PLC_EVENT_SCALE=6 PLC_DEMO_STOP=PKG-L1:15:20 docker compose up -d --build --wait
    python3 scripts/smoke-lines.py

  data      both lines' PLC gateways log in and send tags; packs are counted, OEE is computed
  stop      the demo stop without a reason code becomes a stop with reason 900 "unknown"
  reasons   a viewer can't give it a reason, an operator can (audited), only an admin may call
            it planned
  broker    a gateway can't write another line's tags or a robot's topics, and can subscribe to
            nothing at all: nothing can be sent to a machine

Standard library only (and `docker compose exec` for the broker checks).
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fleet  # noqa: E402  (scripts/fleet.py)

SITE = fleet.env("SITE_ID", "site01")
TLS = ["-h", "localhost", "-p", "8883", "--cafile", "/pki/ca.crt"]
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


def wait(what: str, fn, timeout: float = 60, every: float = 2.0):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(every)
    print(f"     (gave up waiting: {what})")
    return None


def _plc_password(line_id: str) -> str:
    import importlib.util
    spec = importlib.util.spec_from_file_location("demo_credentials", fleet.ROOT / "shared/fleet_schemas/demo_credentials.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.plc_password(fleet.env("MQTT_DEMO_PLC_SECRET"), line_id)


def q(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


def in_broker(script: str, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", "compose", "exec", "-T", "mqtt", "sh", "-c", script], capture_output=True,
                          text=True, timeout=timeout)


def watch_while(action: str, sub_topic: str, seconds: int = 4) -> str:
    """Subscribe as the backend (reads everything), run `action` in the broker container, return what arrived."""
    pw = fleet.env("MQTT_BACKEND_PASSWORD")
    r = in_broker(f"""
        mosquitto_sub {' '.join(TLS)} -u backend -P {q(pw)} -t {q(sub_topic)} -W {seconds} -v > /tmp/seen.txt 2>/dev/null &
        sleep 1
        {action}
        wait
        cat /tmp/seen.txt""", timeout=seconds + 20)
    return r.stdout


def main() -> None:
    viewer, op, admin = fleet.login("viewer"), fleet.login("operator"), fleet.login("admin")

    print("== data")
    def both_online():
        s, body = api("GET", "/api/lines?window=1h", viewer)
        return body if s == 200 and all(x["line"]["seen"] and x["line"]["online"] for x in body["lines"]) else None
    first = wait("both lines online", both_online)
    check(first is not None and [x["line"]["line_id"] for x in first["lines"]] == ["PKG-L1", "PKG-L2"],
          "both PLC gateways log in over TLS with their own passwords and send tags")
    if first is None:
        finish()
    made_before = {x["line"]["line_id"]: x["oee"]["total"] for x in first["lines"]}
    time.sleep(6)
    _, later = api("GET", "/api/lines?window=1h", viewer)
    grew = [x["line"]["line_id"] for x in later["lines"] if x["oee"]["total"] > made_before[x["line"]["line_id"]]]
    check(len(grew) >= 1, "packs are counted from the PLC's cumulative counters", f"grew: {grew}")
    check(any(x["oee"]["oee"] is not None for x in later["lines"]), "OEE is computed for the window")
    _, detail = api("GET", "/api/lines/PKG-L2?window=shift", viewer)
    check(isinstance(detail, dict) and {"buckets", "pareto", "stops", "defects", "oee"} <= set(detail),
          "line detail has output per period, stop Pareto, stops, rejects and OEE")

    print("== stop")
    def unknown_stop():
        _, d = api("GET", "/api/lines/PKG-L1?window=1h", viewer)
        return next((s for s in d["stops"] if s["reason_code"] == 900 and s["ended_at"]), None)
    stop = wait("the demo stop without a reason", unknown_stop, timeout=90)
    check(stop is not None and stop["plc_reason_code"] == 900 and stop["category"] == "down",
          "a stop without a reason code is filed as 900 'unknown' (unplanned)")

    print("== reasons")
    if stop is not None:
        url = f"/api/lines/PKG-L1/stops/{stop['id']}/reason"
        s, _ = api("POST", url, viewer, {"reason_code": 103})
        check(s == 403, "a viewer can't give a stop a reason", f"HTTP {s}")
        s, _ = api("POST", url, op, {"reason_code": 401})
        check(s == 403, "an operator can't turn an unplanned stop into a planned one", f"HTTP {s}")
        s, body = api("POST", url, op, {"reason_code": 103, "note": "smoke test"})
        check(s == 200 and body["label"] == "Cutter jam" and body["classified_by"] == "operator",
              "an operator gives it its real reason", f"HTTP {s} {body}")
        _, audit = api("GET", "/api/audit?limit=20", admin)
        rows = audit if isinstance(audit, list) else (audit or {}).get("entries", [])
        check(any(r["action"] == "line.stop_reason" and r["actor"] == "operator" for r in rows),
              "the change is in the audit log under the operator's name")

    print("== broker")
    pw1, pw2 = _plc_password("PKG-L1"), _plc_password("PKG-L2")
    marker = f"SPOOF-{int(time.time())}"
    seen = watch_while(f"mosquitto_pub {' '.join(TLS)} -u PKG-L2 -P {q(pw2)} -t {q(f'wh/{SITE}/lines/PKG-L1/tags')} -m {marker}",
                       f"wh/{SITE}/lines/PKG-L1/tags")
    check(marker not in seen and "PKG-L1/tags" in seen, "PKG-L2's gateway can't write PKG-L1's tags (real tags still arrive)")
    seen = watch_while(f"mosquitto_pub {' '.join(TLS)} -u PKG-L1 -P {q(pw1)} -t {q(f'wh/{SITE}/robots/AMR-01/cmd')} -m {marker}",
                       f"wh/{SITE}/robots/AMR-01/cmd")
    check(marker not in seen, "a gateway can't send a robot a command")
    r = in_broker(f"mosquitto_sub {' '.join(TLS)} -u PKG-L1 -P {q(pw1)} -t 'wh/#' -v -W 4")
    check(r.stdout.strip() == "", "a gateway can subscribe to nothing (no command can reach a machine)",
          r.stdout[:200])
    finish()


def finish() -> None:
    if failures:
        print(f"\nlines smoke test FAILED: {len(failures)} check(s)")
        sys.exit(1)
    print("\nlines smoke test passed")
    sys.exit(0)


if __name__ == "__main__":
    main()
