"""Virtual PLC gateway for the packaging lines (phase 8).

Plays every line in shared/layout/lines.json. Each line is its own MQTT client (its own user
name = line id, its own password, its own Last Will) and publishes PackML-style tags once per
second on wh/{site}/lines/{line_id}/tags (format: shared/fleet_schemas/plc.py).

What a line does, so the dashboard has something real to show:

  * runs at 88-99 % of the product's rated speed (slow running = performance loss)
  * stops now and then: film break, seal temperature, cutter jam, zipper fault, e-stop
    (held/aborted); no film or a full case packer (suspended); roll changes and product
    changeovers (stopped, then the next product and work order); a scheduled break (idle)
  * sometimes stops without a reason code (someone pressed stop on the HMI): the backend files
    it as 900 "unknown" and an operator gives it a reason on the dashboard
  * rejects about 1 % of packs (seal, print, weight, zipper); a "seal drift" episode pushes the
    seal rejects up for a few minutes, and the first minutes after a changeover print worse

The counters are cumulative, like a PLC's, and start at 0 with a new boot_id whenever this
process starts. Nothing is ever received: the gateways don't subscribe to anything.

Switches:
    PLC_EVENT_SCALE=4          stops happen 4x as often and last a quarter as long (demos, CI);
                               production itself always runs in real time
    PLC_DEMO_STOP=PKG-L1:15:20 after 15 s, PKG-L1 stops for 20 s without a reason code (once),
                               so a test can find an "unknown" stop and classify it
    PLC_SEED=7                 same random sequence every run
"""

from __future__ import annotations

import json
import logging
import os
import random
import secrets
import signal
import ssl
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

from fleet_schemas.demo_credentials import plc_password
from fleet_schemas.plc import DEFECT_KINDS, LineStatus, LineTags, line_topic

log = logging.getLogger("plc")

BROKER_HOST = os.getenv("MQTT_HOST", "localhost")
BROKER_PORT = int(os.getenv("MQTT_PORT", "8883"))
CA_FILE = os.getenv("MQTT_CA_FILE", "")
SECRET = os.getenv("MQTT_DEMO_PLC_SECRET", "")
SITE_ID = os.getenv("SITE_ID", "site01")
LINES_FILE = os.getenv("LINES_FILE", "/app/layout/lines.json")
EVENT_SCALE = max(0.1, float(os.getenv("PLC_EVENT_SCALE", "1")))
DEMO_STOP = os.getenv("PLC_DEMO_STOP", "")
TICK_S = 1.0

# (reason code, PackML state, mean time between (sim minutes), duration range (sim seconds))
FAULTS = [
    (101, "aborted", 45, (120, 300)),  # film break
    (102, "held", 40, (60, 180)),  # seal temperature out of range
    (103, "held", 22, (30, 100)),  # cutter jam
    (104, "held", 55, (60, 120)),  # zipper applicator (zipper products only)
    (105, "held", 100, (20, 60)),  # emergency stop
    (201, "suspended", 50, (60, 240)),  # waiting for film roll
    (202, "suspended", 60, (60, 180)),  # case packer full
    (0, "stopped", 35, (30, 150)),  # stopped on the HMI, no reason code
]
ROLL_CHANGE_EVERY_MIN = (25, 40)
ROLL_CHANGE_S = (60, 120)
CHANGEOVER_EVERY_MIN = (50, 80)
CHANGEOVER_S = (300, 540)
BREAK_EVERY_MIN = 120
BREAK_S = (600, 900)
BASE_DEFECT = 0.010
DEFECT_MIX = {"seal": 0.45, "print": 0.30, "weight": 0.20, "zipper": 0.05}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def sim_minutes(lo: float, hi: float) -> float:
    """Real seconds until an event that happens every lo..hi sim minutes."""
    return random.uniform(lo, hi) * 60 / EVENT_SCALE


def sim_seconds(rng: tuple[float, float]) -> float:
    return max(3.0, random.uniform(*rng) / EVENT_SCALE)


@dataclass
class Line:
    line_id: str
    products: list[dict]
    client: mqtt.Client | None = None
    boot_id: str = field(default_factory=lambda: secrets.token_hex(4))
    seq: int = 0
    product_idx: int = 0
    work_order: str = ""
    state: str = "execute"
    stop_reason: int = 0
    stop_left_s: float = 0.0
    after_stop: str | None = None  # "changeover" switches product when the stop ends
    speed_factor: float = 0.95
    processed: float = 0.0
    processed_i: int = 0
    defective: int = 0
    defects: dict[str, int] = field(default_factory=lambda: {k: 0 for k in DEFECT_KINDS})
    next_roll_s: float = 0.0
    next_changeover_s: float = 0.0
    next_break_s: float = 0.0
    seal_drift_left_s: float = 0.0
    since_changeover_s: float = 9999.0
    demo_stop: tuple[float, float] | None = None
    uptime_s: float = 0.0

    def __post_init__(self) -> None:
        self.product_idx = random.randrange(len(self.products))
        self.new_work_order()
        self.next_roll_s = sim_minutes(*ROLL_CHANGE_EVERY_MIN)
        self.next_changeover_s = sim_minutes(*CHANGEOVER_EVERY_MIN)
        self.next_break_s = sim_minutes(BREAK_EVERY_MIN * 0.6, BREAK_EVERY_MIN * 1.1)

    @property
    def product(self) -> dict:
        return self.products[self.product_idx]

    def new_work_order(self) -> None:
        self.work_order = f"WO-{random.randint(240000, 249999)}"

    def zipper_product(self) -> bool:
        return "ZIP" in self.product["sku"]

    def stop(self, reason: int, state: str, seconds: float, after: str | None = None) -> None:
        self.state, self.stop_reason, self.stop_left_s, self.after_stop = state, reason, seconds, after
        log.info("%s stops: reason %s (%s) for %.0f s", self.line_id, reason or "none", state, seconds)

    def tick(self, dt: float) -> None:
        self.uptime_s += dt
        if self.demo_stop and self.state == "execute" and self.uptime_s >= self.demo_stop[0]:
            self.stop(0, "stopped", self.demo_stop[1])
            self.demo_stop = None
        if self.state != "execute":
            self.stop_left_s -= dt
            if self.stop_left_s <= 0:
                if self.after_stop == "changeover":
                    self.product_idx = (self.product_idx + 1) % len(self.products)
                    self.new_work_order()
                    self.since_changeover_s = 0.0
                self.state, self.stop_reason, self.after_stop = "execute", 0, None
                self.speed_factor = random.uniform(0.9, 0.97)
                log.info("%s runs again (%s)", self.line_id, self.product["sku"])
            return
        self.since_changeover_s += dt
        # planned and routine stops
        self.next_break_s -= dt
        self.next_changeover_s -= dt
        self.next_roll_s -= dt
        if self.next_break_s <= 0:
            self.next_break_s = sim_minutes(BREAK_EVERY_MIN * 0.9, BREAK_EVERY_MIN * 1.1)
            self.stop(401, "idle", sim_seconds(BREAK_S))
            return
        if self.next_changeover_s <= 0:
            self.next_changeover_s = sim_minutes(*CHANGEOVER_EVERY_MIN)
            self.stop(301, "stopped", sim_seconds(CHANGEOVER_S), after="changeover")
            return
        if self.next_roll_s <= 0:
            self.next_roll_s = sim_minutes(*ROLL_CHANGE_EVERY_MIN)
            self.stop(302, "held", sim_seconds(ROLL_CHANGE_S))
            return
        for code, state, mtbf_min, dur in FAULTS:
            if code == 104 and not self.zipper_product():
                continue
            if random.random() < dt * EVENT_SCALE / (mtbf_min * 60):
                self.stop(code, state, sim_seconds(dur))
                return
        # running: speed wanders, packs come out, some are rejected
        self.speed_factor = min(0.99, max(0.86, self.speed_factor + random.gauss(0, 0.006)))
        if self.seal_drift_left_s > 0:
            self.seal_drift_left_s -= dt
        elif random.random() < dt * EVENT_SCALE / (45 * 60):
            self.seal_drift_left_s = sim_seconds((180, 480))
            log.info("%s: seal temperature drifting", self.line_id)
        rate = self.product["rated_ppm"] * self.speed_factor / 60.0
        before = int(self.processed)
        self.processed += rate * dt
        made = int(self.processed) - before
        for _ in range(made):
            p_seal = BASE_DEFECT * DEFECT_MIX["seal"] + (0.06 if self.seal_drift_left_s > 0 else 0.0)
            p_print = BASE_DEFECT * DEFECT_MIX["print"] + (0.035 if self.since_changeover_s < 120 / EVENT_SCALE else 0.0)
            p_weight = BASE_DEFECT * DEFECT_MIX["weight"]
            p_zip = BASE_DEFECT * DEFECT_MIX["zipper"] if self.zipper_product() else 0.0
            r = random.random()
            for kind, p in (("seal", p_seal), ("print", p_print), ("weight", p_weight), ("zipper", p_zip)):
                if r < p:
                    self.defects[kind] += 1
                    self.defective += 1
                    break
                r -= p
        self.processed_i = int(self.processed)

    def tags(self) -> LineTags:
        self.seq += 1
        running = self.state == "execute"
        return LineTags(
            ts=utcnow(), seq=self.seq, boot_id=self.boot_id, state=self.state, mode="production",
            stop_reason=0 if running else self.stop_reason,
            cur_speed_ppm=round(self.product["rated_ppm"] * self.speed_factor, 1) if running else 0.0,
            rated_speed_ppm=self.product["rated_ppm"], processed_count=self.processed_i,
            defective_count=self.defective, defect_counts=dict(self.defects), product=self.product["sku"],
            work_order=self.work_order,
        )


def make_client(line: Line) -> mqtt.Client:
    client = mqtt.Client(callback_api_version=CallbackAPIVersion.VERSION2, client_id=f"plc-{line.line_id}")
    if CA_FILE:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # our CA only; checks the host name
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_verify_locations(cafile=CA_FILE)
        client.tls_set_context(ctx)
    client.username_pw_set(line.line_id, plc_password(SECRET, line.line_id))
    status = line_topic(SITE_ID, line.line_id, "status")
    client.will_set(status, LineStatus(state="offline").model_dump_json(), qos=1, retain=True)

    def on_connect(client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            log.error("%s connect failed: %s", line.line_id, reason_code)
            return
        log.info("%s connected", line.line_id)
        client.publish(status, LineStatus(state="online", ts=utcnow()).model_dump_json(), qos=1, retain=True)

    client.on_connect = on_connect
    client.reconnect_delay_set(min_delay=1, max_delay=10)
    client.connect_async(BROKER_HOST, BROKER_PORT, keepalive=10)
    client.loop_start()
    return client


def parse_demo_stop(spec: str) -> dict[str, tuple[float, float]]:
    out = {}
    for part in filter(None, (p.strip() for p in spec.split(","))):
        bits = part.split(":")
        out[bits[0]] = (float(bits[1]) if len(bits) > 1 else 15.0, float(bits[2]) if len(bits) > 2 else 20.0)
    return out


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if os.getenv("PLC_SEED"):
        random.seed(int(os.environ["PLC_SEED"]))
    if not SECRET:
        raise SystemExit("MQTT_DEMO_PLC_SECRET is required (see .env.example)")
    with open(LINES_FILE, encoding="utf-8") as f:
        spec = json.load(f)["lines"]
    demo = parse_demo_stop(DEMO_STOP)
    lines = [Line(line_id=ln["id"], products=ln["products"], demo_stop=demo.get(ln["id"])) for ln in spec]
    for line in lines:
        line.client = make_client(line)
    log.info("playing %d lines (event scale %.1f)", len(lines), EVENT_SCALE)

    running = True

    def stop(*_):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    last = time.monotonic()
    while running:
        time.sleep(max(0.0, TICK_S - (time.monotonic() - last)))
        now = time.monotonic()
        dt, last = now - last, now
        for line in lines:
            line.tick(dt)
            assert line.client is not None
            line.client.publish(line_topic(SITE_ID, line.line_id, "tags"), line.tags().model_dump_json(), qos=0)
    for line in lines:
        assert line.client is not None
        line.client.publish(line_topic(SITE_ID, line.line_id, "status"),
                            LineStatus(state="offline", ts=utcnow()).model_dump_json(), qos=1, retain=True).wait_for_publish(2)
        line.client.loop_stop()
        line.client.disconnect()


if __name__ == "__main__":
    main()
