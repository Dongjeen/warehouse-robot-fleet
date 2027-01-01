"""Which robot gets an order. Pure functions over plain data, so every rule is unit tested.

Rules (design doc, "작업 배정 로직"):
  * candidates: online, not busy, mode active (not in maintenance), not paused, layout applied,
    battery at or above the warning level (phase 6: a robot below it goes to charge first;
    a robot on the charger counts once it is CHARGE_MARGIN_PCT above the warning level, so it
    doesn't leave with just enough for one job and come straight back)
  * cost = path length robot -> pickup + pickup -> drop-off (A*, not straight line)
  * a robot whose battery would end below the return level after the job and the drive
    back to its charger is left out
  * lowest cost wins; ties go to the robot id that sorts first
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from .pathfind import Point, Route


class RouterLike(Protocol):
    def route(self, start: Point, goal: Point) -> Route | None: ...


CHARGE_MARGIN_PCT = 20.0


@dataclass(frozen=True)
class Candidate:
    robot_id: str
    x: float
    y: float
    status: str  # idle | moving | working | charging | error
    online: bool
    battery_pct: float
    battery_warn_pct: float
    battery_return_pct: float
    home: Point | None  # home charger pose from the robot's config
    layout_ok: bool  # robot applied the published layout
    busy: bool  # has an active task (from the database) or reports a task id
    mode: str = "active"  # active | maintenance (phase 6)
    held: bool = False  # paused by an operator or by the fleet pause
    ops_reason: str | None = None  # busy with operations: driving to a charger, charging until full


@dataclass(frozen=True)
class Job:
    order_id: int
    pickup: Point
    dropoff: Point


@dataclass
class Option:
    robot_id: str
    cost_m: float
    to_pickup: Route
    to_dropoff: Route
    home: Route | None
    battery_after_pct: float


@dataclass
class Decision:
    best: Option | None
    options: list[Option] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)  # robot id -> reason


def availability(c: Candidate) -> str | None:
    """None if the robot may take a job, otherwise the reason it can't."""
    if not c.online:
        return "offline"
    if c.mode != "active":
        return "in maintenance"
    if c.held or c.status == "paused":
        return "paused"
    if c.ops_reason:
        return c.ops_reason
    if c.busy:
        return "busy"
    if not c.layout_ok:
        return "layout not applied"
    if c.status == "error":
        return "error state"
    if c.status == "working":
        return "working"
    if c.battery_pct <= c.battery_return_pct:
        return "battery at return level"
    if c.status == "charging" and c.battery_pct < c.battery_warn_pct + CHARGE_MARGIN_PCT:
        return "charging"
    if c.battery_pct < c.battery_warn_pct:
        return "battery below the warning level (going to charge)"
    return None


def choose(
    job: Job,
    candidates: list[Candidate],
    router: RouterLike,
    battery_pct_per_m: float,
    exclude: set[str] = frozenset(),
) -> Decision:
    decision = Decision(best=None)
    to_dropoff = router.route(job.pickup, job.dropoff)
    if to_dropoff is None:
        decision.skipped["*"] = "drop-off not reachable from the pickup point"
        return decision
    for c in sorted(candidates, key=lambda c: c.robot_id):
        if c.robot_id in exclude:
            decision.skipped[c.robot_id] = "failed this order before"
            continue
        reason = availability(c)
        if reason:
            decision.skipped[c.robot_id] = reason
            continue
        to_pickup = router.route((c.x, c.y), job.pickup)
        if to_pickup is None:
            decision.skipped[c.robot_id] = "pickup not reachable"
            continue
        home = router.route(job.dropoff, c.home) if c.home else None
        drive_m = to_pickup.length_m + to_dropoff.length_m + (home.length_m if home else 0.0)
        after = c.battery_pct - drive_m * battery_pct_per_m
        if after < c.battery_return_pct:
            decision.skipped[c.robot_id] = f"battery would drop to {after:.0f}%"
            continue
        decision.options.append(Option(robot_id=c.robot_id, cost_m=to_pickup.length_m + to_dropoff.length_m,
                                       to_pickup=to_pickup, to_dropoff=to_dropoff, home=home,
                                       battery_after_pct=after))
    decision.options.sort(key=lambda o: (round(o.cost_m, 3), o.robot_id))
    decision.best = decision.options[0] if decision.options else None
    return decision


def nearest(router: RouterLike, start: Point, targets: dict[str, Point]) -> tuple[str, Point] | None:
    """The target with the shortest path from `start` (used to pick a drop-off point)."""
    best: tuple[float, str, Point] | None = None
    for key in sorted(targets):
        r = router.route(start, targets[key])
        if r is not None and (best is None or r.length_m < best[0]):
            best = (r.length_m, key, targets[key])
    return None if best is None else (best[1], best[2])
