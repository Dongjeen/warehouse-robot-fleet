"""Virtual AMR fleet.

Each robot is its own MQTT client (own username, own Last Will), drives along the
waypoint loop from the layout file and publishes telemetry once per second.

    route waypoint = [x_m, y_m, dwell_seconds]
    the first waypoint of every route is the robot's charging spot
"""

from __future__ import annotations

import json
import logging
import math
import os
import signal
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

from fleet_schemas import StatusMessage, Telemetry, robot_topic

log = logging.getLogger("sim")

BROKER_HOST = os.getenv("MQTT_HOST", "localhost")
BROKER_PORT = int(os.getenv("MQTT_PORT", "1883"))
ROBOT_PASSWORD = os.environ["MQTT_ROBOT_PASSWORD"]
SITE_ID = os.getenv("SITE_ID", "site01")
LAYOUT_FILE = os.getenv("LAYOUT_FILE", "/app/layout/warehouse.json")
DRAIN_MULTIPLIER = float(os.getenv("SIM_DRAIN_MULTIPLIER", "1.0"))

TICK_S = 0.1  # physics step
TELEMETRY_EVERY_S = 1.0

# battery change in % per second
DRAIN = {"moving": 0.12, "working": 0.05, "idle": 0.02, "charging": 0.0, "error": 0.0}
CHARGE_RATE = 1.5
CHARGE_BELOW = 60.0  # start charging at the charger spot when battery is below this
CHARGE_UNTIL = 95.0


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Robot:
    robot_id: str
    route: list[list[float]]
    max_speed: float
    battery: float
    x: float = 0.0
    y: float = 0.0
    heading: float = 0.0
    speed: float = 0.0
    status: str = "idle"
    target: int = 1
    dwell_left: float = 0.0
    seq: int = 0
    client: mqtt.Client | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self.x, self.y = self.route[0][0], self.route[0][1]
        self.dwell_left = self.route[0][2]

    # ---- movement -------------------------------------------------------
    def step(self, dt: float) -> None:
        if self.dwell_left > 0:
            self._dwell(dt)
        else:
            self._move(dt)
        drain = DRAIN[self.status] * DRAIN_MULTIPLIER * dt
        self.battery = max(0.0, min(100.0, self.battery - drain))

    def _dwell(self, dt: float) -> None:
        self.speed = 0.0
        at_charger = self._current_wp() == 0
        if at_charger and (self.status == "charging" or self.battery < CHARGE_BELOW):
            # stay on the charger until full, no matter how long the dwell was
            self.status = "charging"
            self.battery = min(100.0, self.battery + CHARGE_RATE * dt)
            if self.battery >= CHARGE_UNTIL:
                self.dwell_left = 0
            return
        self.status = "idle" if at_charger else "working"
        self.dwell_left -= dt

    def _move(self, dt: float) -> None:
        tx, ty, dwell = self.route[self.target]
        dx, dy = tx - self.x, ty - self.y
        dist = math.hypot(dx, dy)
        travel = self.max_speed * dt
        self.status = "moving"
        self.speed = self.max_speed
        if dist > 1e-6:
            self.heading = math.degrees(math.atan2(dy, dx)) % 360
        if dist <= travel:
            self.x, self.y = tx, ty
            self.dwell_left = dwell
            self.target = (self.target + 1) % len(self.route)
        else:
            self.x += dx / dist * travel
            self.y += dy / dist * travel

    def _current_wp(self) -> int:
        # the waypoint we are standing on is the one before the next target
        return (self.target - 1) % len(self.route)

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
        )


def topic(robot: Robot, kind: str) -> str:
    return robot_topic(SITE_ID, robot.robot_id, kind)


def make_client(robot: Robot) -> mqtt.Client:
    client = mqtt.Client(
        callback_api_version=CallbackAPIVersion.VERSION2,
        client_id=f"sim-{robot.robot_id}",
    )
    client.username_pw_set(robot.robot_id, ROBOT_PASSWORD)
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

    def on_disconnect(client, userdata, flags, reason_code, properties):
        log.warning("%s disconnected: %s", robot.robot_id, reason_code)

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.reconnect_delay_set(min_delay=1, max_delay=10)
    client.connect_async(BROKER_HOST, BROKER_PORT, keepalive=10)
    client.loop_start()
    return client


def load_robots() -> list[Robot]:
    with open(LAYOUT_FILE, encoding="utf-8") as f:
        layout = json.load(f)
    return [
        Robot(
            robot_id=r["id"],
            route=r["route"],
            max_speed=r["max_speed_mps"],
            battery=r["start_battery_pct"],
        )
        for r in layout["robots"]
    ]


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    robots = load_robots()
    for robot in robots:
        robot.client = make_client(robot)
    log.info("simulating %d robots on site %s", len(robots), SITE_ID)

    running = True

    def stop(*_):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    next_telemetry = time.monotonic()
    last = time.monotonic()
    while running:
        time.sleep(TICK_S)
        now = time.monotonic()
        dt, last = now - last, now
        for robot in robots:
            robot.step(dt)
        if now >= next_telemetry:
            next_telemetry += TELEMETRY_EVERY_S
            for robot in robots:
                if robot.client and robot.client.is_connected():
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
