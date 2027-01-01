"""Pure decision logic for incoming telemetry. No I/O here, so it is easy to unit test."""

from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from fleet_schemas import Telemetry


class Verdict(str, Enum):
    ACCEPT = "accept"
    STALE = "stale"  # older seq than what we already have
    OUT_OF_MAP = "out_of_map"  # coordinates outside the warehouse
    UNKNOWN_ROBOT = "unknown_robot"


@dataclass
class RobotSnapshot:
    robot_id: str
    x: float
    y: float
    heading_deg: float
    speed_mps: float
    battery_pct: float
    status: str  # idle | moving | working | charging | error | offline
    task_id: str | None
    seq: int
    robot_ts: datetime  # time the robot put in the message
    last_seen_at: datetime  # time the server received it (used for offline detection)
    online: bool = True
    # operations (phase 6), kept up to date by app/ops/monitor.py
    mode: str = "active"  # active | maintenance
    paused: bool = False  # this robot was paused by an operator
    held: bool = False  # should stand still now: own pause, fleet pause or maintenance

    def to_wire(self) -> dict:
        return {
            "robot_id": self.robot_id,
            "x": self.x,
            "y": self.y,
            "heading_deg": self.heading_deg,
            "speed_mps": self.speed_mps,
            "battery_pct": self.battery_pct,
            "status": self.status if self.online else "offline",
            "task_id": self.task_id,
            "seq": self.seq,
            "last_seen_at": self.last_seen_at.isoformat(),
            "mode": self.mode,
            "paused": self.paused,
            "held": self.held,
        }


def judge(
    msg: Telemetry,
    robot_id: str,
    prev: RobotSnapshot | None,
    known_robots: set[str],
    contains,
) -> Verdict:
    if robot_id not in known_robots:
        return Verdict.UNKNOWN_ROBOT
    if not contains(msg.x, msg.y):
        return Verdict.OUT_OF_MAP
    # A robot restart resets seq to a small number; accept that if the message is
    # clearly newer in time, otherwise treat a lower seq as an old, re-ordered message.
    if prev is not None and msg.seq <= prev.seq and msg.ts <= prev.robot_ts:
        return Verdict.STALE
    return Verdict.ACCEPT


def apply(msg: Telemetry, robot_id: str, received_at: datetime) -> RobotSnapshot:
    return RobotSnapshot(
        robot_id=robot_id,
        x=msg.x,
        y=msg.y,
        heading_deg=msg.heading_deg,
        speed_mps=msg.speed_mps,
        battery_pct=msg.battery_pct,
        status=msg.status,
        task_id=msg.task_id,
        seq=msg.seq,
        robot_ts=msg.ts,
        last_seen_at=received_at,
        online=True,
    )


def find_silent(snapshots: dict[str, RobotSnapshot], now: datetime, after_s: float) -> list[str]:
    """Robots still marked online that have sent nothing for `after_s` seconds."""
    return [
        rid
        for rid, s in snapshots.items()
        if s.online and (now - s.last_seen_at).total_seconds() > after_s
    ]
