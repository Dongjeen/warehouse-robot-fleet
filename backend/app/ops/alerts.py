"""Alert rules. Pure functions over plain data, so every rule is unit tested.

Two kinds of alert:

  * condition alerts are true or false right now (battery low, robot silent, task too slow).
    Every second the monitor asks `evaluate()` which ones should be open, opens the new ones and
    closes the ones that went away. An operator can acknowledge one ("I've seen it"); it stays in
    the list until the problem itself is gone.
  * event alerts are about something that happened (an order failed, a robot never answered a
    command). Nothing can make them "go away", so they stay open until an operator acknowledges
    them (cmd_ack_timeout also closes when that robot answers a command again).

Design doc, "관제 대시보드": battery low, no response for 30 s or more, task delayed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime

# condition alerts (opened and closed by evaluate())
BATTERY_LOW = "battery_low"  # below the robot's warning level, not charging
BATTERY_CRITICAL = "battery_critical"  # at or below the return level, not charging
NO_RESPONSE = "no_response"  # nothing heard for silent_after_s (30 s)
ROBOT_ERROR = "robot_error"  # the robot reports status "error"
TASK_DELAYED = "task_delayed"  # a task takes much longer than its route suggests
CHARGER_FULL = "charger_full"  # a robot needs a charger and every charger is taken
CONDITION_KINDS = (BATTERY_LOW, BATTERY_CRITICAL, NO_RESPONSE, ROBOT_ERROR, TASK_DELAYED, CHARGER_FULL)

# event alerts (opened by the code that saw it happen, closed by an acknowledgement)
CMD_ACK_TIMEOUT = "cmd_ack_timeout"
ORDER_FAILED = "order_failed"
CONFIG_REJECTED = "config_rejected"
EVENT_KINDS = (CMD_ACK_TIMEOUT, ORDER_FAILED, CONFIG_REJECTED)

SEVERITY = {
    BATTERY_LOW: "warning", BATTERY_CRITICAL: "error", NO_RESPONSE: "error", ROBOT_ERROR: "error",
    TASK_DELAYED: "warning", CHARGER_FULL: "warning",
    CMD_ACK_TIMEOUT: "warning", ORDER_FAILED: "error", CONFIG_REJECTED: "error",
    # packaging lines (phase 8): condition alerts opened and closed by app/lines (oee.evaluate_line)
    "line_down": "warning", "line_no_data": "error", "line_rejects": "warning",
}


def key(kind: str, robot_id: str | None = None, order_id: int | None = None) -> str:
    """One open alert per problem: the same kind for the same robot (and order) is the same alert."""
    return f"{kind}:{robot_id or '-'}:{order_id if order_id is not None else '-'}"


@dataclass(frozen=True)
class Rules:
    silent_after_s: float = 30.0  # design doc: "30초 이상 응답 없음"
    battery_hysteresis_pct: float = 5.0  # a battery alert closes only this much above its level
    delay_factor: float = 1.5  # a task is late after factor x expected time + grace
    delay_grace_s: float = 30.0
    dwell_s: float = 15.0  # time at the rack slot and the drop-off point together


@dataclass(frozen=True)
class RobotFacts:
    robot_id: str
    online: bool
    status: str  # idle | moving | working | charging | error | paused
    battery_pct: float
    battery_warn_pct: float
    battery_return_pct: float
    last_seen_at: datetime
    mode: str = "active"  # active | maintenance
    waiting_for_charger: bool = False  # the charging rules found no free charger for it


@dataclass(frozen=True)
class TaskFacts:
    task_id: str  # T-12
    order_id: int
    wms_order_id: str
    robot_id: str
    assigned_at: datetime
    cost_m: float  # route length robot -> pickup -> drop-off
    max_speed_mps: float
    paused_s: float = 0.0  # time the robot was held during finished holds
    held_since: datetime | None = None  # the robot is held right now, since then


@dataclass(frozen=True)
class AlertSpec:
    key: str
    kind: str
    severity: str
    message: str
    robot_id: str | None = None
    order_id: int | None = None
    detail: dict = field(default_factory=dict)


def spec(kind: str, message: str, robot_id: str | None = None, order_id: int | None = None,
         detail: dict | None = None) -> AlertSpec:
    return AlertSpec(key=key(kind, robot_id, order_id), kind=kind, severity=SEVERITY[kind], message=message[:200],
                     robot_id=robot_id, order_id=order_id, detail=detail or {})


def _pct(v: float) -> int:
    """Rounded down, so 29.8 % reads "29 %" next to a 30 % level, not "30 %"."""
    return math.floor(v)


# ---------------------------------------------------------------------- task timing
def active_elapsed_s(assigned_at: datetime, paused_s: float, held_since: datetime | None, now: datetime) -> float:
    """How long a task has been running, not counting the time its robot was held (paused,
    fleet paused or in maintenance): a task isn't late because an operator pressed pause."""
    held_now = (now - held_since).total_seconds() if held_since else 0.0
    return max(0.0, (now - assigned_at).total_seconds() - paused_s - max(0.0, held_now))


def expected_task_s(cost_m: float, max_speed_mps: float, dwell_s: float) -> float:
    return cost_m / max(0.1, max_speed_mps) + dwell_s


def delay_limit_s(expected_s: float, rules: Rules) -> float:
    return expected_s * rules.delay_factor + rules.delay_grace_s


# ---------------------------------------------------------------------- rules
def evaluate(robots: list[RobotFacts], tasks: list[TaskFacts], now: datetime, rules: Rules = Rules(),
             open_keys: frozenset[str] | set[str] = frozenset()) -> dict[str, AlertSpec]:
    """Condition alerts that should be open now. `open_keys` (the ones open already) gives the
    battery alerts their hysteresis, so a battery at 29.9/30.1 % doesn't open and close all day."""
    out: dict[str, AlertSpec] = {}

    def add(a: AlertSpec) -> None:
        out[a.key] = a

    for r in robots:
        charging = r.status == "charging"
        crit_key, low_key = key(BATTERY_CRITICAL, r.robot_id), key(BATTERY_LOW, r.robot_id)
        h = rules.battery_hysteresis_pct
        critical = not charging and (r.battery_pct <= r.battery_return_pct
                                     or (crit_key in open_keys and r.battery_pct < r.battery_return_pct + h))
        low = not charging and (r.battery_pct < r.battery_warn_pct
                                or (low_key in open_keys and r.battery_pct < r.battery_warn_pct + h))
        if critical:  # the stronger alert replaces the weaker one
            add(spec(BATTERY_CRITICAL, f"Battery {_pct(r.battery_pct)}%, at or below the return level "
                                       f"({r.battery_return_pct:.0f}%)", r.robot_id,
                     detail={"battery_pct": r.battery_pct, "level_pct": r.battery_return_pct}))
        elif low:
            add(spec(BATTERY_LOW, f"Battery {_pct(r.battery_pct)}%, below the warning level ({r.battery_warn_pct:.0f}%)",
                     r.robot_id, detail={"battery_pct": r.battery_pct, "level_pct": r.battery_warn_pct}))

        silent_s = (now - r.last_seen_at).total_seconds()
        # a robot in maintenance may well be switched off: that is not an alarm
        if r.mode != "maintenance" and silent_s >= rules.silent_after_s:
            add(spec(NO_RESPONSE, f"No response for {rules.silent_after_s:.0f} s or more", r.robot_id,
                     detail={"last_seen_at": r.last_seen_at.isoformat(), "online": r.online}))
        if r.online and r.status == "error":
            add(spec(ROBOT_ERROR, "The robot reports an error", r.robot_id))
        if r.waiting_for_charger and not charging:
            add(spec(CHARGER_FULL, "Needs to charge, but every charger is taken: waiting next to them", r.robot_id,
                     detail={"battery_pct": r.battery_pct}))

    for t in tasks:
        expected = expected_task_s(t.cost_m, t.max_speed_mps, rules.dwell_s)
        limit = delay_limit_s(expected, rules)
        elapsed = active_elapsed_s(t.assigned_at, t.paused_s, t.held_since, now)
        if elapsed > limit:
            add(spec(TASK_DELAYED, f"Order {t.wms_order_id} is taking longer than expected "
                                   f"(about {expected:.0f} s planned)", t.robot_id, t.order_id,
                     detail={"task_id": t.task_id, "wms_order_id": t.wms_order_id, "expected_s": round(expected),
                             "limit_s": round(limit)}))
    return out


def diff(should_be_open: dict[str, AlertSpec], open_now: dict[str, str]) -> tuple[list[AlertSpec], list[str]]:
    """(alerts to open, keys to close). `open_now` is key -> kind of the open alerts; only
    condition alerts are closed here (event alerts wait for an acknowledgement)."""
    to_open = [a for k, a in sorted(should_be_open.items()) if k not in open_now]
    to_close = sorted(k for k, kind in open_now.items() if kind in CONDITION_KINDS and k not in should_be_open)
    return to_open, to_close
