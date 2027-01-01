"""Charging rules. Pure functions over plain data, so every rule is unit tested.

Design doc, "충전 규칙":
  * battery below the warning level: finish the current job, then go to the nearest free charger
    (the dispatcher already stops giving it new orders: planner.availability)
  * at or below the return level: give the job back (the order goes back in the queue) and go now.
    Once the item is on board (delivering) the job is finished first: handing it to another
    robot is impossible and dropping it would fail the order
  * every charger taken: wait at a waiting point next to the chargers, and take the first one
    that frees up

Charger spots: every robot has its own spot on its home charger (setup/robot_config.py spreads
robots along the charger), plus one spare spot on each charger that no robot calls home. A robot
goes to its own spot when it is free, otherwise to the nearest free spare spot. It never takes
another robot's home spot, because that robot drives home after every job.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field

Point = tuple[float, float]

AT_SPOT_M = 0.6  # a robot this close to a spot stands on it
BEFORE_PICKUP = ("sent", "accepted", "picking")  # the item is not on the robot yet


@dataclass(frozen=True)
class Spot:
    key: str  # CHG#AMR-01 (a home spot) or CHG#spare
    x: float
    y: float
    owner: str | None  # robot whose home spot this is; None = spare


@dataclass(frozen=True)
class TripView:
    purpose: str  # charge | park
    target: Point
    spot: str | None = None  # the charger spot a "charge" trip goes to


@dataclass(frozen=True)
class RobotView:
    robot_id: str
    x: float
    y: float
    status: str
    online: bool
    battery_pct: float
    battery_warn_pct: float
    battery_return_pct: float
    mode: str = "active"
    held: bool = False  # paused, fleet paused or in maintenance
    task_status: str | None = None  # status of its active order task, if any
    trip: TripView | None = None
    parked: bool = False  # waiting next to the chargers because they were all taken


@dataclass(frozen=True)
class ReleaseTask:
    robot_id: str
    reason: str


@dataclass(frozen=True)
class SendToCharger:
    robot_id: str
    spot: Spot


@dataclass(frozen=True)
class Park:
    robot_id: str


Action = ReleaseTask | SendToCharger | Park


@dataclass
class Plan:
    actions: list[Action] = field(default_factory=list)
    waiting: set[str] = field(default_factory=set)  # robots that need a charger and found none


def needs_charge(r: RobotView) -> bool:
    return r.status != "charging" and r.battery_pct < r.battery_warn_pct


def critical(r: RobotView) -> bool:
    return r.status != "charging" and r.battery_pct <= r.battery_return_pct


def spots_from(homes: dict[str, tuple[str, Point]], chargers: dict[str, list[float]]) -> list[Spot]:
    """homes: robot id -> (charger key, home pose); chargers: charger key -> rect [x, y, w, h].
    Each charger gets one spare spot: at its centre if nobody lives there, otherwise at the
    end of the row the home spots leave free (only if it is at least 1.2 m from every home spot)."""
    spots = [Spot(key=f"{ck}#{rid}", x=p[0], y=p[1], owner=rid) for rid, (ck, p) in sorted(homes.items())]
    for ck, (x, y, w, h) in sorted(chargers.items()):
        taken = [(s.x, s.y) for s in spots if s.key.startswith(f"{ck}#")]
        centre = (x + w / 2, y + h / 2)
        ends = [centre] if not taken else (
            [(x + w - 0.6, y + h / 2), (x + 0.6, y + h / 2)] if w >= h else [(x + w / 2, y + h - 0.6), (x + w / 2, y + 0.6)])
        for p in ends:
            if all(math.dist(p, t) >= 1.2 for t in taken):
                spots.append(Spot(key=f"{ck}#spare", x=round(p[0], 3), y=round(p[1], 3), owner=None))
                break
    return spots


Distance = Callable[[Point, Point], float | None]


def occupancy(robots: list[RobotView], spots: list[Spot]) -> dict[str, str]:
    """spot key -> the robot standing on it or driving to it."""
    taken: dict[str, str] = {}
    for r in robots:
        if r.trip and r.trip.purpose == "charge" and r.trip.spot:
            taken.setdefault(r.trip.spot, r.robot_id)
    for r in robots:
        for s in spots:
            if math.dist((r.x, r.y), (s.x, s.y)) <= AT_SPOT_M:
                taken.setdefault(s.key, r.robot_id)
    return taken


def on_a_spot(robot_id: str, pos: Point, spots: list[Spot]) -> bool:
    return any(math.dist(pos, (s.x, s.y)) <= AT_SPOT_M for s in spots)


def free_spot(robot_id: str, pos: Point, spots: list[Spot], taken: dict[str, str],
              distance: Distance = lambda a, b: math.dist(a, b)) -> Spot | None:
    """Its own home spot if nobody else is on it, otherwise the nearest free spare spot."""
    own = next((s for s in spots if s.owner == robot_id), None)
    if own and taken.get(own.key, robot_id) == robot_id:
        return own
    best: tuple[float, Spot] | None = None
    for s in spots:
        if s.owner is not None or taken.get(s.key, robot_id) != robot_id:
            continue
        d = distance(pos, (s.x, s.y))
        if d is not None and (best is None or d < best[0]):
            best = (d, s)
    return best[1] if best else None


def plan(robots: list[RobotView], spots: list[Spot], distance: Distance = lambda a, b: math.dist(a, b)) -> Plan:
    """What to do this second. The emptiest batteries choose first."""
    out = Plan()
    taken = occupancy(robots, spots)

    def on_spot(r: RobotView) -> bool:
        return any(taken.get(s.key) == r.robot_id and math.dist((r.x, r.y), (s.x, s.y)) <= AT_SPOT_M for s in spots)

    for r in sorted(robots, key=lambda r: (r.battery_pct, r.robot_id)):
        if not r.online or r.held or r.mode != "active":
            continue
        if critical(r) and r.task_status in BEFORE_PICKUP:
            out.actions.append(ReleaseTask(r.robot_id, f"battery {r.battery_pct:.0f}% is at the return level"))
        elif r.task_status is not None:
            continue  # finish the job first; it drives home to its charger afterwards
        if not needs_charge(r) or on_spot(r):
            continue
        if r.trip and r.trip.purpose == "charge":
            continue  # on its way
        spot = free_spot(r.robot_id, (r.x, r.y), spots, taken, distance)
        if spot is not None:
            taken[spot.key] = r.robot_id
            out.actions.append(SendToCharger(r.robot_id, spot))
            continue
        out.waiting.add(r.robot_id)
        if not r.parked and not (r.trip and r.trip.purpose == "park"):
            out.actions.append(Park(r.robot_id))
    return out


def waiting_points(free_cells: list[Point], chargers: list[list[float]], near_m: tuple[float, float] = (0.8, 3.0)) -> list[Point]:
    """Free floor cells next to (not on) the chargers, where a robot can wait for one."""
    def gap(p: Point, rect: list[float]) -> float:
        x, y, w, h = rect
        dx = max(x - p[0], 0.0, p[0] - (x + w))
        dy = max(y - p[1], 0.0, p[1] - (y + h))
        return math.hypot(dx, dy)

    lo, hi = near_m
    return [p for p in free_cells if chargers and lo <= min(gap(p, r) for r in chargers) <= hi]


def pick_waiting_point(points: list[Point], start: Point, others: list[Point],
                       distance: Callable[[Point, Point], float | None] = lambda a, b: math.dist(a, b),
                       min_gap_m: float = 1.2) -> Point | None:
    """The nearest waiting point that is at least `min_gap_m` from every other robot (and from
    every point another robot is driving to)."""
    best: tuple[float, Point] | None = None
    for p in points:
        if any(math.dist(p, o) < min_gap_m for o in others):
            continue
        d = distance(start, p)
        if d is not None and (best is None or d < best[0]):
            best = (d, p)
    return best[1] if best else None
