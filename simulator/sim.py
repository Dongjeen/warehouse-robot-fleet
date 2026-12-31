"""Virtual AMR fleet.

Each robot is its own MQTT client (own username, own Last Will), publishes telemetry once
per second and does the jobs the backend sends it:

    cmd assign_task  ->  ack  ->  drive route_to_pickup  ->  event task_at_pickup, pick (a few s)
                      ->  event task_picked  ->  drive route_to_dropoff  ->  drop (a few s)
                      ->  event task_completed  ->  drive route_home  ->  park / charge
    cmd cancel_task  ->  ack  ->  stop the job and drive route_home

The backend plans every route (A* around racks), so the robot only follows the points.
A command is handled once per cmd_id: a repeated command gets the same ack again.

Every robot also subscribes to its retained `config` topic and answers on `config/ack`
with the config id it applied (layout version, speed limit, home charger).

Every robot talks MQTT over TLS (port 8883) and trusts only the fleet's own CA
(MQTT_CA_FILE); it checks the broker's certificate and host name before sending its password.

Run it:
    python sim.py                      the demo robots from the layout file; each one's own
                                       password is derived from MQTT_DEMO_ROBOT_SECRET
    SIM_ROBOT_ID=AMR-04 SIM_ROBOT_PASSWORD=... python sim.py
                                       one robot registered on the setup screen

Switches for demos and tests:
    SIM_TIME_SCALE=5         everything (driving, picking, battery) runs 5x faster
    SIM_DRAIN_MULTIPLIER=8   battery drains 8x faster -> low-battery alerts
    SIM_DEAF_ROBOTS=AMR-02   these robots never answer commands -> backend re-assigns
    SIM_FAIL_PCT=20          a job fails at the pickup ("item not found") this % of the time
"""

from __future__ import annotations

import json
import logging
import math
import os
import queue
import random
import signal
import ssl
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone

import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion
from pydantic import ValidationError

from fleet_schemas import (
    Command,
    CommandAck,
    ConfigAck,
    RobotConfig,
    RobotEvent,
    StatusMessage,
    Telemetry,
    robot_topic,
)
from fleet_schemas.demo_credentials import demo_password
from fleet_schemas.commands import TASK_AT_PICKUP, TASK_COMPLETED, TASK_FAILED, TASK_PICKED

log = logging.getLogger("sim")

BROKER_HOST = os.getenv("MQTT_HOST", "localhost")
BROKER_PORT = int(os.getenv("MQTT_PORT", "8883"))
CA_FILE = os.getenv("MQTT_CA_FILE", "")  # empty = plain MQTT (only against a broker without TLS)
DEMO_SECRET = os.getenv("MQTT_DEMO_ROBOT_SECRET", "")
SINGLE_ID = os.getenv("SIM_ROBOT_ID")
SINGLE_PASSWORD = os.getenv("SIM_ROBOT_PASSWORD")
SITE_ID = os.getenv("SITE_ID", "site01")
LAYOUT_FILE = os.getenv("LAYOUT_FILE", "/app/layout/warehouse.json")
DRAIN_MULTIPLIER = float(os.getenv("SIM_DRAIN_MULTIPLIER", "1.0"))
TIME_SCALE = max(0.1, float(os.getenv("SIM_TIME_SCALE", "1.0")))
DEAF = {r.strip() for r in os.getenv("SIM_DEAF_ROBOTS", "").split(",") if r.strip()}
FAIL_PCT = float(os.getenv("SIM_FAIL_PCT", "0"))

TICK_S = 0.1  # physics step (real seconds)
TELEMETRY_EVERY_S = 1.0
PICK_S = 4.0  # time at the rack slot
DROP_S = 3.0  # time at the drop-off point

# battery change in % per second
DRAIN = {"moving": 0.12, "working": 0.05, "idle": 0.02, "charging": 0.0, "error": 0.0}
CHARGE_RATE = 1.5
CHARGE_BELOW = 60.0  # start charging at the home charger when battery is below this
CHARGE_UNTIL = 95.0
AT_HOME_M = 0.3


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Job:
    task_id: str
    order_id: str | None
    to_dropoff: list[tuple[float, float]]
    home: list[tuple[float, float]]
    stage: str = "to_pickup"  # to_pickup -> picking -> to_dropoff -> dropping


@dataclass
class Robot:
    robot_id: str
    max_speed: float
    battery: float
    password: str = ""
    x: float = 0.0
    y: float = 0.0
    placed: bool = False  # a registered robot appears only once it knows its home charger
    heading: float = 0.0
    speed: float = 0.0
    status: str = "idle"
    path: list[tuple[float, float]] = field(default_factory=list)  # points still to drive to
    dwell_left: float = 0.0
    job: Job | None = None
    home: tuple[float, float] | None = None
    seq: int = 0
    config_id: str | None = None
    layout_version: int = 0
    inbox: queue.Queue = field(default_factory=queue.Queue)  # filled by the MQTT thread
    handled: OrderedDict = field(default_factory=OrderedDict)  # cmd_id -> ack json (last 200)
    client: mqtt.Client | None = field(default=None, repr=False)

    # ---- config ---------------------------------------------------------
    def apply_config(self, cfg: RobotConfig) -> None:
        self.max_speed = cfg.robot.max_speed_mps
        pose = cfg.robot.home_pose
        if pose is not None:
            self.home = (pose.x, pose.y)
            if not self.placed:  # first config: stand on the home charger
                self.x, self.y, self.heading, self.placed = pose.x, pose.y, pose.heading_deg, True
        self.config_id = cfg.config_id
        self.layout_version = cfg.layout_version

    # ---- commands -------------------------------------------------------
    def handle_command(self, cmd: Command) -> CommandAck | None:
        """Runs in the main loop (not the MQTT thread). Returns the ack to send, or None."""
        if self.robot_id in DEAF:
            return None
        if cmd.cmd_id in self.handled:
            return CommandAck.model_validate_json(self.handled[cmd.cmd_id])  # same answer again
        ack = self._decide(cmd)
        self.handled[cmd.cmd_id] = ack.model_dump_json()
        while len(self.handled) > 200:
            self.handled.popitem(last=False)
        return ack

    def _decide(self, cmd: Command) -> CommandAck:
        def answer(ok: bool, reason: str | None = None) -> CommandAck:
            return CommandAck(cmd_id=cmd.cmd_id, task_id=cmd.task_id, ts=utcnow(), accepted=ok, reason=reason)

        if cmd.type == "cancel_task":
            if self.job and self.job.task_id == cmd.task_id:
                log.info("%s cancels %s", self.robot_id, cmd.task_id)
                self.job = None
                self.dwell_left = 0
                self.path = list(cmd.route_home[1:]) if cmd.route_home else []
            return answer(True)
        if cmd.expires_at < utcnow():
            return answer(False, "expired")
        if not self.placed:
            return answer(False, "no home position yet")
        if cmd.layout_version != self.layout_version:
            return answer(False, f"robot runs layout v{self.layout_version}")
        if self.job is not None:
            return answer(False, f"busy with {self.job.task_id}")
        if not cmd.route_to_pickup or not cmd.route_to_dropoff:
            return answer(False, "route missing")
        self.job = Job(task_id=cmd.task_id, order_id=cmd.order_id, to_dropoff=list(cmd.route_to_dropoff[1:]),
                       home=list(cmd.route_home[1:]) if cmd.route_home else [])
        self.path = list(cmd.route_to_pickup[1:]) or [cmd.route_to_pickup[0]]
        self.dwell_left = 0  # stop charging and go
        log.info("%s takes %s (order %s, pickup %s)", self.robot_id, cmd.task_id, cmd.order_id,
                 cmd.pickup.location_code if cmd.pickup else "?")
        return answer(True)

    # ---- movement -------------------------------------------------------
    def step(self, dt: float, emit) -> None:
        if not self.placed:
            return
        if self.dwell_left > 0:
            self.speed = 0.0
            self.status = "working"
            self.dwell_left -= dt
            if self.dwell_left <= 0:
                self._dwell_done(emit)
        elif self.path:
            self._move(dt, emit)
        else:
            self._rest(dt)
        drain = DRAIN[self.status] * DRAIN_MULTIPLIER * dt
        self.battery = max(0.0, min(100.0, self.battery - drain))

    def _rest(self, dt: float) -> None:
        self.speed = 0.0
        at_home = self.home is not None and math.dist((self.x, self.y), self.home) <= AT_HOME_M
        if at_home and (self.status == "charging" or self.battery < CHARGE_BELOW) and self.battery < CHARGE_UNTIL:
            self.status = "charging"
            self.battery = min(100.0, self.battery + CHARGE_RATE * dt)
        else:
            self.status = "idle"

    def _move(self, dt: float, emit) -> None:
        tx, ty = self.path[0]
        dx, dy = tx - self.x, ty - self.y
        dist = math.hypot(dx, dy)
        travel = self.max_speed * dt
        self.status = "moving"
        self.speed = self.max_speed
        if dist > 1e-6:
            self.heading = math.degrees(math.atan2(dy, dx)) % 360
        if dist > travel:
            self.x += dx / dist * travel
            self.y += dy / dist * travel
            return
        self.x, self.y = tx, ty
        self.path.pop(0)
        if not self.path:
            self._arrived(emit)

    def _arrived(self, emit) -> None:
        job = self.job
        if job is None:
            return  # back home
        if job.stage == "to_pickup":
            job.stage = "picking"
            self.dwell_left = PICK_S
            emit(TASK_AT_PICKUP, {"task_id": job.task_id})
        elif job.stage == "to_dropoff":
            job.stage = "dropping"
            self.dwell_left = DROP_S

    def _dwell_done(self, emit) -> None:
        job = self.job
        if job is None:
            return
        if job.stage == "picking":
            if random.uniform(0, 100) < FAIL_PCT:
                emit(TASK_FAILED, {"task_id": job.task_id, "reason": "item not found"}, "warning")
                self._finish(job)
                return
            job.stage = "to_dropoff"
            self.path = list(job.to_dropoff)
            emit(TASK_PICKED, {"task_id": job.task_id})
            if not self.path:
                self._arrived(emit)
        elif job.stage == "dropping":
            emit(TASK_COMPLETED, {"task_id": job.task_id})
            self._finish(job)

    def _finish(self, job: Job) -> None:
        self.job = None
        self.path = list(job.home)  # drive back to the home charger

    # ---- messages -------------------------------------------------------
    def telemetry(self) -> Telemetry:
        self.seq += 1
        return Telemetry(
            ts=utcnow(),
            seq=self.seq,
            x=round(self.x, 3),
            y=round(self.y, 3),
            heading_deg=round(self.heading, 1) % 360,
            speed_mps=round(self.speed, 2),
            battery_pct=round(self.battery, 1),
            status=self.status,
            task_id=self.job.task_id if self.job else None,
        )


def topic(robot: Robot, kind: str) -> str:
    return robot_topic(SITE_ID, robot.robot_id, kind)


def make_client(robot: Robot) -> mqtt.Client:
    client = mqtt.Client(
        callback_api_version=CallbackAPIVersion.VERSION2,
        client_id=f"sim-{robot.robot_id}",
    )
    if CA_FILE:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # checks the certificate and the host name
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_verify_locations(cafile=CA_FILE)  # our CA only, not the system's public CAs
        client.tls_set_context(ctx)
    client.username_pw_set(robot.robot_id, robot.password)
    offline = StatusMessage(state="offline").model_dump_json()
    # If the connection drops without a clean disconnect, the broker publishes this.
    client.will_set(topic(robot, "status"), offline, qos=1, retain=True)

    def on_connect(client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            log.error("%s connect failed: %s", robot.robot_id, reason_code)
            return
        log.info("%s connected", robot.robot_id)
        online = StatusMessage(state="online", ts=utcnow()).model_dump_json()
        client.publish(topic(robot, "status"), online, qos=1, retain=True)
        client.subscribe([(topic(robot, "config"), 1), (topic(robot, "cmd"), 1)])

    def on_message(client, userdata, message):
        if message.topic.endswith("/cmd"):
            robot.inbox.put(message.payload)  # handled in the main loop, one thread owns the robot
        else:
            on_config(message.payload)

    def on_config(payload: bytes):
        if not payload:
            return  # empty retained message = config cleared (robot was removed)
        try:
            cfg = RobotConfig.model_validate_json(payload)
        except ValidationError as exc:
            log.error("%s got an invalid config: %s", robot.robot_id, exc.errors()[:2])
            return
        if cfg.layout_version < robot.layout_version:
            log.info("%s ignores older layout v%s", robot.robot_id, cfg.layout_version)
            return
        robot.inbox.put(cfg)

    def on_disconnect(client, userdata, flags, reason_code, properties):
        log.warning("%s disconnected: %s", robot.robot_id, reason_code)

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    client.reconnect_delay_set(min_delay=1, max_delay=10)
    client.connect_async(BROKER_HOST, BROKER_PORT, keepalive=10)
    client.loop_start()
    return client


def process_inbox(robot: Robot) -> None:
    client = robot.client
    while True:
        try:
            item = robot.inbox.get_nowait()
        except queue.Empty:
            return
        if isinstance(item, RobotConfig):
            robot.apply_config(item)
            log.info("%s applied layout v%s (config %s, max %.1f m/s)", robot.robot_id, item.layout_version,
                     item.config_id, item.robot.max_speed_mps)
            ack = ConfigAck(config_id=item.config_id, layout_version=item.layout_version, ts=utcnow())
            client.publish(topic(robot, "config/ack"), ack.model_dump_json(), qos=1)
            continue
        try:
            cmd = Command.model_validate_json(item)
        except ValidationError as exc:
            log.error("%s got an invalid command: %s", robot.robot_id, exc.errors()[:2])
            continue
        ack = robot.handle_command(cmd)
        if ack is None:
            log.info("%s ignores %s (deaf robot for the demo)", robot.robot_id, cmd.cmd_id)
            continue
        client.publish(topic(robot, "cmd/ack"), ack.model_dump_json(), qos=1)


def load_robots() -> list[Robot]:
    if SINGLE_ID:
        if not SINGLE_PASSWORD:
            raise SystemExit("SIM_ROBOT_PASSWORD is required with SIM_ROBOT_ID")
        return [Robot(robot_id=SINGLE_ID, max_speed=1.0, battery=90.0, password=SINGLE_PASSWORD)]
    if not DEMO_SECRET:
        raise SystemExit("MQTT_DEMO_ROBOT_SECRET is required for the demo robots")
    with open(LAYOUT_FILE, encoding="utf-8") as f:
        layout = json.load(f)
    robots = []
    for r in layout["robots"]:
        x, y = r["start"]
        robots.append(Robot(robot_id=r["id"], max_speed=r["max_speed_mps"], battery=r["start_battery_pct"],
                            password=demo_password(DEMO_SECRET, r["id"]), x=x, y=y, placed=True))
    return robots


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    robots = load_robots()
    for robot in robots:
        robot.client = make_client(robot)
    log.info("simulating %d robots on site %s (time x%.1f)", len(robots), SITE_ID, TIME_SCALE)

    running = True

    def stop(*_):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    def emitter(robot: Robot):
        def emit(kind: str, detail: dict, severity: str = "info") -> None:
            ev = RobotEvent(ts=utcnow(), type=kind, severity=severity, detail=detail)
            robot.client.publish(topic(robot, "events"), ev.model_dump_json(), qos=1)
            log.info("%s %s %s", robot.robot_id, kind, detail.get("task_id"))
        return emit

    emits = {r.robot_id: emitter(r) for r in robots}
    next_telemetry = time.monotonic()
    last = time.monotonic()
    while running:
        time.sleep(TICK_S)
        now = time.monotonic()
        dt, last = (now - last) * TIME_SCALE, now
        for robot in robots:
            process_inbox(robot)
            robot.step(dt, emits[robot.robot_id])
        if now >= next_telemetry:
            next_telemetry += TELEMETRY_EVERY_S
            for robot in robots:
                if robot.placed and robot.client and robot.client.is_connected():
                    robot.client.publish(topic(robot, "telemetry"), robot.telemetry().model_dump_json(), qos=0)

    # Clean shutdown: say offline ourselves (a clean disconnect does not fire the LWT).
    for robot in robots:
        if robot.client:
            offline = StatusMessage(state="offline", ts=utcnow()).model_dump_json()
            robot.client.publish(topic(robot, "status"), offline, qos=1, retain=True).wait_for_publish(2)
            robot.client.disconnect()
            robot.client.loop_stop()


if __name__ == "__main__":
    main()
