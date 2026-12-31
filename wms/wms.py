"""Fake WMS (warehouse management system) for the demo.

It plays the company system on the other side of the integration:
  * sends orders to the fleet backend:  POST {FLEET_API}/api/wms/orders  (X-API-Key)
    automatically every WMS_AUTO_ORDERS_EVERY_S seconds (0 = off), or on request
  * receives the backend's status webhooks:  POST /webhook
  * shows what it knows at http://localhost:8090 (auto-refreshing table)

    POST /send?count=10        send 10 orders for random location codes now
    POST /send/{order_id}?location=A-03-02   send one order with a chosen id (try it twice)
    GET  /orders               every order with the last status the webhook reported
"""

from __future__ import annotations

import asyncio
import hmac
import html
import logging
import os
import random
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse

log = logging.getLogger("wms")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

FLEET_API = os.getenv("FLEET_API", "http://backend:8000")
API_KEY = os.getenv("WMS_API_KEY", "")
AUTO_EVERY_S = float(os.getenv("WMS_AUTO_ORDERS_EVERY_S", "0"))

orders: dict[str, dict] = {}  # wms order id -> what the WMS knows about it
seen_events: set[int] = set()
_counter = 0
_prefix = f"WMS-{int(time.time()) % 100000:05d}"  # ids stay unique across restarts


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def next_id() -> str:
    global _counter
    _counter += 1
    return f"{_prefix}-{_counter:03d}"


async def locations(http: httpx.AsyncClient) -> list[str]:
    r = await http.get(f"{FLEET_API}/api/wms/locations", headers={"X-API-Key": API_KEY})
    r.raise_for_status()
    return r.json()["locations"]


async def send(http: httpx.AsyncClient, order_id: str, location: str, priority: int = 5) -> dict:
    body = {"wms_order_id": order_id, "location_code": location, "priority": priority}
    r = await http.post(f"{FLEET_API}/api/wms/orders", json=body, headers={"X-API-Key": API_KEY})
    entry = orders.setdefault(order_id, {"wms_order_id": order_id, "location_code": location, "priority": priority,
                                         "sent_at": now(), "status": None, "robot_id": None, "history": []})
    entry["last_response"] = r.status_code
    if r.status_code >= 400:
        entry["status"] = f"rejected ({r.status_code})"
        entry["error"] = r.json().get("detail") if r.headers.get("content-type", "").startswith("application/json") else r.text
    log.info("sent %s for %s -> HTTP %s", order_id, location, r.status_code)
    return {"wms_order_id": order_id, "location_code": location, "http_status": r.status_code,
            "replayed": r.headers.get("Idempotent-Replayed") == "true"}


async def auto_orders() -> None:
    async with httpx.AsyncClient(timeout=5) as http:
        while True:
            await asyncio.sleep(AUTO_EVERY_S)
            try:
                codes = await locations(http)
                await send(http, next_id(), random.choice(codes), random.choice([5, 5, 5, 7, 9]))
            except Exception as exc:  # backend not up yet, no layout, ...
                log.warning("could not send an order: %s", exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(auto_orders()) if AUTO_EVERY_S > 0 else None
    yield
    if task:
        task.cancel()


app = FastAPI(title="Fake WMS", lifespan=lifespan)


@app.get("/health")
async def health():
    return {"ok": True, "orders": len(orders)}


@app.post("/send")
async def send_random(count: int = 1):
    if not 1 <= count <= 100:
        raise HTTPException(400, "count must be 1..100")
    async with httpx.AsyncClient(timeout=5) as http:
        codes = await locations(http)
        return [await send(http, next_id(), random.choice(codes)) for _ in range(count)]


@app.post("/send/{order_id}")
async def send_one(order_id: str, location: str, priority: int = 5):
    async with httpx.AsyncClient(timeout=5) as http:
        return await send(http, order_id, location, priority)


@app.post("/webhook")
async def webhook(request: Request, x_api_key: str | None = Header(default=None)):
    if not API_KEY or not x_api_key or not hmac.compare_digest(x_api_key.encode(), API_KEY.encode()):
        raise HTTPException(401, "wrong key")
    ev = await request.json()
    event_id = int(ev["event_id"])
    if event_id in seen_events:  # the backend retries until it gets a 2xx; handle each event once
        return {"duplicate": True}
    seen_events.add(event_id)
    entry = orders.setdefault(ev["wms_order_id"], {"wms_order_id": ev["wms_order_id"],
                                                   "location_code": ev.get("location_code"), "priority": None,
                                                   "sent_at": None, "status": None, "robot_id": None, "history": []})
    entry["status"] = ev["status"]
    entry["robot_id"] = ev.get("robot_id") or entry["robot_id"]
    entry["history"].append({"status": ev["status"], "at": ev.get("at"), "robot_id": ev.get("robot_id"),
                             "reason": ev.get("reason")})
    return {"ok": True}


@app.get("/orders")
async def list_orders():
    return sorted(orders.values(), key=lambda o: o["wms_order_id"])


@app.get("/", response_class=HTMLResponse)
async def page():
    rows = "".join(
        f"<tr><td>{html.escape(o['wms_order_id'])}</td><td>{html.escape(str(o['location_code']))}</td>"
        f"<td class='{html.escape(str(o['status']))}'>{html.escape(str(o['status']))}</td>"
        f"<td>{html.escape(str(o['robot_id'] or ''))}</td>"
        f"<td>{html.escape(' → '.join(h['status'] for h in o['history']))}</td></tr>"
        for o in sorted(orders.values(), key=lambda o: o["wms_order_id"], reverse=True)[:100]
    )
    return f"""<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="2">
<title>Fake WMS</title>
<style>body{{font:14px system-ui;margin:24px;background:#f6f7f9}}table{{border-collapse:collapse;background:#fff}}
td,th{{padding:6px 10px;border-bottom:1px solid #ddd;text-align:left}}.completed{{color:#15803d}}.failed{{color:#b91c1c}}</style>
<h1>Fake WMS</h1><p>Orders sent to the robot fleet and the status its webhook reported.
Auto orders: {'every %g s' % AUTO_EVERY_S if AUTO_EVERY_S > 0 else 'off'}.</p>
<table><tr><th>Order</th><th>Location</th><th>Status</th><th>Robot</th><th>History</th></tr>{rows}</table>"""
