"""Operations: fleet pause, robot pause and maintenance mode, the charging rules and alerts.

    every second (run)      charging rules -> release a job / send to a charger / park
                            alert rules    -> open new alerts, close the ones that went away
                            trips          -> send a go_to again if it got no ack
    every telemetry message a robot that should be held but still moves gets the pause again
                            (and a robot that should move but says "paused" gets resume)

Holding a robot (pause, fleet pause, maintenance) is remembered in the database (robots.paused,
robots.mode, fleet_control.paused), so it survives a backend restart; the robot itself is told
with a pause / resume command, repeated until its telemetry shows it obeyed. While a robot is
held, its task's clock stops (tasks.paused_s): a paused job isn't late.

Trips (driving to a charger or a waiting point) live only in memory. After a restart a robot
that is already on its way simply arrives and charges; the rules send the others again.
"""

from __future__ import annotations

import asyncio
import logging
import math
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from fleet_schemas import Command, CommandAck, RobotEvent
from fleet_schemas.commands import TRIP_ARRIVED

from .. import audit
from ..config import Settings
from ..db import SessionLocal
from ..models import ACTIVE_TASK_STATUSES, Alert, Event, FleetControl, Order, Robot, Task
from . import alerts as A
from . import charging as C

log = logging.getLogger("ops")
OPS_PREFIX = "O-"  # cmd_id prefix of commands sent from here (the dispatcher uses C- and X-)
Publish = Callable[[str, Command], Awaitable[None]]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class OpsError(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class Trip:
    trip_id: str
    cmd: Command
    purpose: str  # charge | park
    target: C.Point
    spot: str | None
    sent_at: datetime
    started_at: datetime
    sends: int = 1
    acked: bool = False
    # kept a few seconds after arriving: the last telemetry may still show the robot on its way
    arrived_at: datetime | None = None


def alert_wire(a: Alert) -> dict:
    return {"id": a.id, "kind": a.kind, "severity": a.severity, "robot_id": a.robot_id, "order_id": a.order_id,
            "message": a.message, "detail": a.detail or {}, "opened_at": a.opened_at.isoformat(),
            "updated_at": a.updated_at.isoformat(),
            "resolved_at": a.resolved_at.isoformat() if a.resolved_at else None,
            "acked_at": a.acked_at.isoformat() if a.acked_at else None, "acked_by": a.acked_by,
            "needs_ack": a.kind in A.EVENT_KINDS}


class Operations:
    def __init__(self, settings: Settings, fleet, hub, dispatcher, publish: Publish | None = None,
                 clock: Callable[[], datetime] = utcnow) -> None:
        self.s = settings
        self.fleet = fleet
        self.hub = hub
        self.dispatcher = dispatcher
        self.publish = publish
        self.clock = clock
        self.rules = A.Rules(silent_after_s=settings.silent_alert_after_s, delay_factor=settings.task_delay_factor,
                             delay_grace_s=settings.task_delay_grace_s, dwell_s=settings.task_dwell_s)
        self.fleet_paused = False
        self.fleet_state: dict = {"paused": False, "paused_at": None, "paused_by": None, "reason": None}
        self.modes: dict[str, dict] = {}  # robot id -> {"mode", "reason", "paused", "changed_at", "changed_by"}
        self.held_since: dict[str, datetime] = {}
        self.trips: dict[str, Trip] = {}
        self.parked: dict[str, C.Point] = {}
        self.waiting_for_charger: set[str] = set()
        # "send to charger" pressed: no orders until it has charged (robot id -> when it arrived)
        self.manual_charge: dict[str, datetime | None] = {}
        self._open: dict[str, tuple[int, str]] = {}  # alert key -> (id, kind)
        self._hold_sent: dict[str, tuple[bool, datetime]] = {}  # robot id -> (held?, when sent)
        self._waiting_cache: tuple[int, list[C.Point]] | None = None
        self._lock = asyncio.Lock()  # one change at a time (API calls and the rules loop)

    # ================================================================== state
    async def load(self) -> None:
        async with SessionLocal() as db:
            fc = await db.get(FleetControl, 1)
            if fc is None:  # the migration inserts it; tests that create tables by hand may not
                fc = FleetControl(id=1, paused=False)
                db.add(fc)
                await db.commit()
            self._set_fleet(fc)
            await self._load_robots(db)
            rows = (await db.execute(select(Alert.key, Alert.id, Alert.kind).where(Alert.resolved_at.is_(None)))).all()
        self._open = {k: (i, kind) for k, i, kind in rows}
        for rid in self.fleet.snapshots:
            self._flag(rid)

    async def refresh(self) -> None:
        """Robots were added or removed on the setup screen."""
        async with SessionLocal() as db:
            await self._load_robots(db)
        for rid in list(self.trips):
            if rid not in self.modes:
                del self.trips[rid]
        for rid in self.fleet.snapshots:
            self._flag(rid)

    async def _load_robots(self, db) -> None:
        robots = (await db.execute(select(Robot))).scalars().all()
        self.modes = {r.id: {"mode": r.mode, "reason": r.mode_reason, "paused": r.paused,
                             "changed_at": r.mode_changed_at, "changed_by": r.mode_changed_by} for r in robots}
        self.held_since = {r.id: r.held_since for r in robots if r.held_since}

    def _set_fleet(self, fc: FleetControl) -> None:
        self.fleet_paused = fc.paused
        self.fleet_state = {"paused": fc.paused, "paused_at": fc.paused_at.isoformat() if fc.paused_at else None,
                            "paused_by": fc.paused_by, "reason": fc.reason}

    def is_held(self, robot_id: str) -> bool:
        m = self.modes.get(robot_id)
        if m is None:
            return False
        return self.fleet_paused or m["paused"] or m["mode"] != "active"

    def busy_reason(self, robot_id: str) -> str | None:
        """Why the dispatcher should leave this robot alone for now (None = it may take orders)."""
        trip = self.trips.get(robot_id)
        if trip and trip.arrived_at is not None:
            trip = None
        if trip and trip.purpose == "charge":
            return "driving to a charger"
        if trip or robot_id in self.parked:
            return "waiting for a charger"
        if robot_id in self.manual_charge:
            return "charging until full (operator)"
        return None

    def mode_of(self, robot_id: str) -> str:
        return self.modes.get(robot_id, {}).get("mode", "active")

    def _flag(self, robot_id: str) -> None:
        snap = self.fleet.snapshots.get(robot_id)
        if snap is not None:
            m = self.modes.get(robot_id, {})
            snap.mode = m.get("mode", "active")
            snap.paused = bool(m.get("paused"))
            snap.held = self.is_held(robot_id)

    def robot_flags(self, robot_id: str) -> dict:
        m = self.modes.get(robot_id, {})
        trip = self.trips.get(robot_id)
        return {
            "mode": m.get("mode", "active"), "mode_reason": m.get("reason"),
            "mode_changed_at": m["changed_at"].isoformat() if m.get("changed_at") else None,
            "mode_changed_by": m.get("changed_by"), "paused": bool(m.get("paused")),
            "held": self.is_held(robot_id),
            "held_since": self.held_since[robot_id].isoformat() if robot_id in self.held_since else None,
            "trip": {"id": trip.trip_id, "purpose": trip.purpose, "target": list(trip.target), "spot": trip.spot,
                     "acked": trip.acked, "started_at": trip.started_at.isoformat()} if trip else None,
            "parked": robot_id in self.parked, "waiting_for_charger": robot_id in self.waiting_for_charger,
            "charge_until_full": robot_id in self.manual_charge, "busy_reason": self.busy_reason(robot_id),
        }

    def state(self) -> dict:
        return {**self.fleet_state, "robots": {rid: self.robot_flags(rid) for rid in sorted(self.modes)}}

    # ================================================================== holds
    async def _commit_holds(self, db, before: dict[str, bool], now: datetime) -> list[str]:
        """After a change to the pause / mode flags (in self.modes / self.fleet_paused): start or
        stop the "held" clock of every robot whose held state changed. Returns those robots."""
        changed = []
        for rid in self.modes:
            after = self.is_held(rid)
            if after == before.get(rid, False):
                continue
            changed.append(rid)
            robot = await db.get(Robot, rid, with_for_update=True)
            if robot is None:
                continue
            if after:
                robot.held_since = robot.held_since or now
                self.held_since[rid] = robot.held_since
            else:
                since = robot.held_since or self.held_since.get(rid)
                robot.held_since = None
                self.held_since.pop(rid, None)
                if since is not None:
                    task = (await db.execute(select(Task).where(Task.robot_id == rid, Task.status.in_(ACTIVE_TASK_STATUSES))
                                             .with_for_update())).scalar_one_or_none()
                    if task is not None:
                        # only the part of the hold that fell inside the task counts
                        start = max(since, task.assigned_at)
                        task.paused_s = (task.paused_s or 0.0) + max(0.0, (now - start).total_seconds())
        return changed

    def _snapshot(self) -> tuple[bool, dict[str, dict]]:
        return self.fleet_paused, {rid: dict(m) for rid, m in self.modes.items()}

    def _restore(self, saved: tuple[bool, dict[str, dict]]) -> None:
        self.fleet_paused, self.modes = saved[0], saved[1]

    async def _after_change(self, changed: list[str], reason: str) -> None:
        for rid in changed:
            self._flag(rid)
            await self._send_hold(rid, reason)
            snap = self.fleet.snapshots.get(rid)
            if snap is not None:
                await self.hub.broadcast({"type": "robot_state", "robot": snap.to_wire()})
        await self.hub.broadcast({"type": "fleet_control", "fleet": self.state()})
        if self.dispatcher is not None:
            self.dispatcher.wake()

    async def _send_hold(self, robot_id: str, reason: str = "") -> None:
        held = self.is_held(robot_id)
        now = self.clock()
        self._hold_sent[robot_id] = (held, now)
        await self._send(robot_id, Command(
            cmd_id=f"{OPS_PREFIX}{uuid.uuid4().hex[:12]}", type="pause" if held else "resume",
            task_id=f"H-{uuid.uuid4().hex[:8]}", issued_at=now, expires_at=now + timedelta(seconds=self.s.cmd_ttl_s),
            layout_version=self.fleet.layout_version or 1, reason=(reason or self._hold_reason(robot_id))[:120]))

    def _hold_reason(self, robot_id: str) -> str:
        m = self.modes.get(robot_id, {})
        if m.get("mode") == "maintenance":
            return "maintenance"
        if m.get("paused"):
            return "paused by an operator"
        if self.fleet_paused:
            return "fleet paused"
        return "resume"

    # ------------------------------------------------------------------ fleet pause
    async def pause_fleet(self, reason: str | None) -> dict:
        return await self._fleet_change(True, reason)

    async def resume_fleet(self) -> dict:
        return await self._fleet_change(False, None)

    async def _fleet_change(self, paused: bool, reason: str | None) -> dict:
        async with self._lock:
            now = self.clock()
            actor = audit.current_actor()
            saved = self._snapshot()
            before = {rid: self.is_held(rid) for rid in self.modes}
            try:
                async with SessionLocal() as db:
                    fc = await db.get(FleetControl, 1, with_for_update=True)
                    if fc.paused == paused:
                        return self.state()  # already so: nothing to do (pressing twice is fine)
                    fc.paused = paused
                    fc.paused_at = now if paused else None
                    fc.paused_by = actor if paused else None
                    fc.reason = (reason or None) if paused else None
                    self.fleet_paused = paused
                    changed = await self._commit_holds(db, before, now)
                    await audit.record(db, actor, "fleet.pause" if paused else "fleet.resume", "fleet",
                                       {"reason": reason} if paused else {})
                    db.add(Event(robot_id=None, type="fleet_paused" if paused else "fleet_resumed",
                                 severity="warning" if paused else "info", payload={"by": actor, "reason": reason}))
                    await db.commit()
                    self._set_fleet(fc)
            except Exception:
                self._restore(saved)
                raise
            log.info("fleet %s by %s", "paused" if paused else "resumed", actor)
            await self._after_change(changed, "fleet paused" if paused else "fleet resumed")
            return self.state()

    # ------------------------------------------------------------------ one robot
    def _known(self, robot_id: str) -> None:
        if robot_id not in self.modes:
            raise OpsError("robot not found", 404)

    async def pause_robot(self, robot_id: str, paused: bool, reason: str | None = None) -> dict:
        self._known(robot_id)
        async with self._lock:
            if self.modes[robot_id]["paused"] == paused:
                return self.robot_flags(robot_id)
            await self._robot_change(robot_id, "robot.pause" if paused else "robot.resume", {"reason": reason},
                                     lambda m: m.update(paused=paused), reason or ("paused" if paused else "resumed"))
            return self.robot_flags(robot_id)

    async def set_maintenance(self, robot_id: str, on: bool, reason: str | None = None) -> dict:
        self._known(robot_id)
        async with self._lock:
            want = "maintenance" if on else "active"
            if self.modes[robot_id]["mode"] == want:
                return self.robot_flags(robot_id)
            if on:
                # the robot gives its job back first; with the item on board that isn't possible
                d = self.dispatcher
                if d is not None and robot_id in d._active_by_robot:
                    await d.release_task(robot_id, f"robot put into maintenance{': ' + reason if reason else ''}",
                                         refuse_if_carrying=True)
                await self._drop_trip(robot_id, cancel=True)
            now = self.clock()
            actor = audit.current_actor()

            def mutate(m: dict) -> None:
                m.update(mode=want, reason=(reason or None) if on else None, changed_at=now, changed_by=actor)

            await self._robot_change(robot_id, "robot.maintenance_on" if on else "robot.maintenance_off",
                                     {"reason": reason} if on else {}, mutate, "maintenance" if on else "back in service")
            return self.robot_flags(robot_id)

    async def _robot_change(self, robot_id: str, action: str, detail: dict, mutate, hold_reason: str) -> None:
        now = self.clock()
        actor = audit.current_actor()
        saved = self._snapshot()
        before = {rid: self.is_held(rid) for rid in self.modes}
        try:
            mutate(self.modes[robot_id])
            m = self.modes[robot_id]
            async with SessionLocal() as db:
                robot = await db.get(Robot, robot_id, with_for_update=True)
                if robot is None:
                    raise OpsError("robot not found", 404)
                robot.paused = m["paused"]
                robot.mode = m["mode"]
                robot.mode_reason = m["reason"]
                robot.mode_changed_at = m["changed_at"]
                robot.mode_changed_by = m["changed_by"]
                changed = await self._commit_holds(db, before, now)
                await audit.record(db, actor, action, f"robot:{robot_id}", {k: v for k, v in detail.items() if v})
                db.add(Event(robot_id=robot_id, type=action.replace(".", "_"), severity="info",
                             payload={"by": actor, **{k: v for k, v in detail.items() if v}}))
                await db.commit()
        except Exception:
            self._restore(saved)
            raise
        log.info("%s %s by %s", robot_id, action, actor)
        await self._after_change(changed or [robot_id], hold_reason)

    async def send_to_charger(self, robot_id: str) -> dict:
        """Operator button "send to charger": drive to the robot's own charger spot (or a free
        spare one) and charge until full."""
        self._known(robot_id)
        async with self._lock:
            snap = self.fleet.snapshots.get(robot_id)
            if snap is None or not snap.online:
                raise OpsError("the robot is offline")
            if self.mode_of(robot_id) != "active":
                raise OpsError("the robot is in maintenance; end maintenance first")
            if self.is_held(robot_id):
                raise OpsError("the robot is paused; resume it first")
            if self.dispatcher is not None and robot_id in self.dispatcher._active_by_robot:
                raise OpsError("the robot is working on an order; it drives to its charger when the order is done")
            site = await self.dispatcher.site() if self.dispatcher else None
            if site is None:
                raise OpsError("no layout published yet")
            spots = self._spots()
            views = self._views(await self._task_statuses())
            spot = C.free_spot(robot_id, (snap.x, snap.y), spots, C.occupancy([v for v in views if v.robot_id != robot_id], spots),
                               site.router.distance)
            if spot is None:
                raise OpsError("every charger is taken")
            if not await self._go(robot_id, (spot.x, spot.y), "charge", spot.key, site):
                raise OpsError("no route from the robot to the charger")
            self.manual_charge[robot_id] = None
            async with SessionLocal() as db:
                await audit.record(db, audit.current_actor(), "robot.send_to_charger", f"robot:{robot_id}",
                                   {"spot": spot.key})
                await db.commit()
            return self.robot_flags(robot_id)

    # ================================================================== robot messages
    async def on_telemetry(self, robot_id: str) -> None:
        snap = self.fleet.snapshots.get(robot_id)
        if snap is None or robot_id not in self.modes:
            return
        self._flag(robot_id)
        now = self.clock()
        # hold reconciliation: the robot's own report is the truth, repeat until it matches
        held = self.is_held(robot_id)
        reports_paused = snap.status == "paused"
        if held != reports_paused:
            last = self._hold_sent.get(robot_id)
            if last is None or last[0] != held or (now - last[1]).total_seconds() >= self.s.hold_resend_s:
                await self._send_hold(robot_id)
        # trip arrived (in case the trip_arrived event was lost)
        trip = self.trips.get(robot_id)
        if (trip and trip.acked and trip.arrived_at is None and snap.speed_mps == 0
                and math.dist((snap.x, snap.y), trip.target) <= 0.5):
            self._arrived(robot_id, trip)
        parked = self.parked.get(robot_id)
        if parked and math.dist((snap.x, snap.y), parked) > 1.0:
            del self.parked[robot_id]  # it drove off (a job, or an operator)
        arrived = self.manual_charge.get(robot_id)
        if (robot_id in self.manual_charge and (robot_id not in self.trips or self.trips[robot_id].arrived_at)
                and snap.status != "charging"
                and (arrived is None or (now - arrived).total_seconds() > 5)):
            del self.manual_charge[robot_id]  # charged (or it never got there): back to work

    async def on_robot_event(self, robot_id: str, ev: RobotEvent) -> bool:
        if ev.type != TRIP_ARRIVED:
            return False
        trip = self.trips.get(robot_id)
        if trip and trip.arrived_at is None and trip.trip_id == str(ev.detail.get("trip_id", "")):
            self._arrived(robot_id, trip)
        return True

    def _arrived(self, robot_id: str, trip: Trip) -> None:
        trip.arrived_at = self.clock()  # removed a few seconds later (_trips_housekeeping)
        if robot_id in self.manual_charge:
            self.manual_charge[robot_id] = self.clock()
        if trip.purpose == "park":
            self.parked[robot_id] = trip.target
        log.info("%s arrived (%s)", robot_id, trip.purpose)

    async def on_cmd_ack(self, robot_id: str, ack: CommandAck) -> bool:
        """True if the ack was for one of our commands."""
        await self.resolve(A.key(A.CMD_ACK_TIMEOUT, robot_id))  # it answers again
        if not ack.cmd_id.startswith(OPS_PREFIX):
            return False
        trip = self.trips.get(robot_id)
        if trip and trip.cmd.cmd_id == ack.cmd_id:
            if ack.accepted:
                trip.acked = True
            else:
                log.info("%s refused trip %s: %s", robot_id, trip.trip_id, ack.reason)
                self.trips.pop(robot_id, None)
        return True

    def on_assigned(self, robot_id: str) -> None:
        """The dispatcher gave the robot an order: its trip (if any) is over."""
        self.trips.pop(robot_id, None)
        self.parked.pop(robot_id, None)
        self.waiting_for_charger.discard(robot_id)
        self.manual_charge.pop(robot_id, None)

    # ================================================================== the rules loop
    async def run(self) -> None:
        while True:
            await asyncio.sleep(self.s.ops_every_s)
            try:
                await self.tick()
            except Exception:
                log.exception("operations round failed")

    async def tick(self) -> None:
        async with self._lock:
            tasks = await self._active_tasks()
            await self._trips_housekeeping()
            await self._charging(tasks)
            await self._alerts(tasks)

    async def _active_tasks(self) -> list[tuple[Task, Order]]:
        async with SessionLocal() as db:
            return list((await db.execute(select(Task, Order).join(Order, Order.id == Task.order_id)
                                          .where(Task.status.in_(ACTIVE_TASK_STATUSES)))).all())

    async def _task_statuses(self) -> dict[str, str]:
        return {t.robot_id: t.status for t, _ in await self._active_tasks()}

    def _spots(self) -> list[C.Spot]:
        homes, chargers = {}, {}
        for rid, cfg in self.fleet.configs.items():
            if cfg.robot.home_pose and cfg.robot.home_charger:
                homes[rid] = (cfg.robot.home_charger, (cfg.robot.home_pose.x, cfg.robot.home_pose.y))
            for z in cfg.zones:
                if z.type == "charger" and z.rect:
                    chargers[z.key] = z.rect
        return C.spots_from(homes, chargers)

    def _views(self, task_status: dict[str, str]) -> list[C.RobotView]:
        out = []
        for rid, snap in self.fleet.snapshots.items():
            cfg = self.fleet.configs.get(rid)
            if cfg is None or rid not in self.modes:
                continue
            trip = self.trips.get(rid)
            out.append(C.RobotView(
                robot_id=rid, x=snap.x, y=snap.y, status=snap.status, online=snap.online,
                battery_pct=snap.battery_pct, battery_warn_pct=cfg.robot.battery_warn_pct,
                battery_return_pct=cfg.robot.battery_return_pct, mode=self.mode_of(rid), held=self.is_held(rid),
                task_status=task_status.get(rid),
                trip=C.TripView(purpose=trip.purpose, target=trip.target, spot=trip.spot) if trip else None,
                parked=rid in self.parked))
        return out

    async def _charging(self, tasks: list[tuple[Task, Order]]) -> None:
        d = self.dispatcher
        site = await d.site() if d else None
        if site is None:
            return
        views = self._views({t.robot_id: t.status for t, _ in tasks})
        p = C.plan(views, self._spots(), site.router.distance)
        self.waiting_for_charger = p.waiting
        for a in p.actions:
            snap = self.fleet.snapshots.get(a.robot_id)
            if snap is None:
                continue
            if isinstance(a, C.ReleaseTask):
                log.info("%s: %s, giving its job back", a.robot_id, a.reason)
                await d.release_task(a.robot_id, a.reason)
            elif isinstance(a, C.SendToCharger):
                if await self._go(a.robot_id, (a.spot.x, a.spot.y), "charge", a.spot.key, site):
                    self.parked.pop(a.robot_id, None)
                    await self._event(a.robot_id, "sent_to_charger", "info",
                                      {"spot": a.spot.key, "battery_pct": snap.battery_pct})
            elif isinstance(a, C.Park):
                others = [(s.x, s.y) for r, s in self.fleet.snapshots.items() if r != a.robot_id]
                others += [t.target for r, t in self.trips.items() if r != a.robot_id] + list(self.parked.values())
                point = C.pick_waiting_point(self._waiting_points(site), (snap.x, snap.y), others, site.router.distance)
                if point and await self._go(a.robot_id, point, "park", None, site):
                    await self._event(a.robot_id, "waiting_for_charger", "warning",
                                      {"point": [round(point[0], 2), round(point[1], 2)], "battery_pct": snap.battery_pct})

    def _waiting_points(self, site) -> list[C.Point]:
        if self._waiting_cache and self._waiting_cache[0] == site.layout_version:
            return self._waiting_cache[1]
        grid = site.router.grid
        cells = [grid.center((i, j)) for i in range(grid.nx) for j in range(grid.ny) if not grid.blocked((i, j))]
        chargers = [r for r in {z.key: z.rect for cfg in self.fleet.configs.values() for z in cfg.zones
                                if z.type == "charger" and z.rect}.values()]
        pts = C.waiting_points(cells, chargers)
        self._waiting_cache = (site.layout_version, pts)
        return pts

    async def _go(self, robot_id: str, target: C.Point, purpose: str, spot: str | None, site) -> bool:
        snap = self.fleet.snapshots.get(robot_id)
        route = site.router.route((snap.x, snap.y), target) if snap else None
        if route is None:
            return False
        await self._drop_trip(robot_id, cancel=False)
        now = self.clock()
        trip_id = f"G-{uuid.uuid4().hex[:8]}"
        cmd = Command(cmd_id=f"{OPS_PREFIX}{uuid.uuid4().hex[:12]}", type="go_to", task_id=trip_id, issued_at=now,
                      expires_at=now + timedelta(seconds=self.s.cmd_ttl_s), layout_version=site.layout_version,
                      route=[tuple(p) for p in route.wire()], purpose=purpose)
        self.trips[robot_id] = Trip(trip_id=trip_id, cmd=cmd, purpose=purpose, target=target, spot=spot,
                                    sent_at=now, started_at=now)
        log.info("%s -> %s %s (%.1f m)", robot_id, purpose, spot or target, route.length_m)
        await self._send(robot_id, cmd)
        return True

    async def _drop_trip(self, robot_id: str, cancel: bool) -> None:
        trip = self.trips.pop(robot_id, None)
        self.parked.pop(robot_id, None)
        if trip and cancel:
            now = self.clock()
            await self._send(robot_id, Command(
                cmd_id=f"{OPS_PREFIX}{uuid.uuid4().hex[:12]}", type="cancel_task", task_id=trip.trip_id,
                issued_at=now, expires_at=now + timedelta(seconds=self.s.cmd_ttl_s),
                layout_version=self.fleet.layout_version or 1))

    async def _trips_housekeeping(self) -> None:
        now = self.clock()
        for rid, trip in list(self.trips.items()):
            if trip.arrived_at is not None:
                if (now - trip.arrived_at).total_seconds() >= 3:
                    self.trips.pop(rid, None)
                continue
            if not trip.acked and (now - trip.sent_at).total_seconds() > self.s.ack_timeout_s:
                if trip.sends <= self.s.cmd_resends:
                    trip.sends += 1
                    trip.sent_at = now
                    await self._send(rid, trip.cmd)  # same cmd_id: the robot does it once
                    continue
                self.trips.pop(rid, None)
                await self.raise_alert(A.CMD_ACK_TIMEOUT, "Did not answer a command (drive to the charger)",
                                       robot_id=rid, detail={"trip_id": trip.trip_id, "purpose": trip.purpose})
            elif trip.acked and (now - trip.started_at).total_seconds() > self.s.trip_timeout_s:
                log.info("%s trip %s never arrived; planning again", rid, trip.trip_id)
                self.trips.pop(rid, None)

    # ================================================================== alerts
    async def _alerts(self, tasks: list[tuple[Task, Order]]) -> None:
        now = self.clock()
        robots, speeds = [], {}
        for rid, snap in self.fleet.snapshots.items():
            cfg = self.fleet.configs.get(rid)
            if cfg is None or rid not in self.modes:
                continue
            speeds[rid] = cfg.robot.max_speed_mps
            robots.append(A.RobotFacts(
                robot_id=rid, online=snap.online, status=snap.status, battery_pct=snap.battery_pct,
                battery_warn_pct=cfg.robot.battery_warn_pct, battery_return_pct=cfg.robot.battery_return_pct,
                last_seen_at=snap.last_seen_at, mode=self.mode_of(rid),
                waiting_for_charger=rid in self.waiting_for_charger))
        facts = [A.TaskFacts(task_id=t.wire_id, order_id=o.id, wms_order_id=o.wms_order_id, robot_id=t.robot_id,
                             assigned_at=t.assigned_at, cost_m=t.cost_m, max_speed_mps=speeds.get(t.robot_id, 1.0),
                             paused_s=t.paused_s or 0.0, held_since=self.held_since.get(t.robot_id))
                 for t, o in tasks]
        should = A.evaluate(robots, facts, now, self.rules, open_keys=set(self._open))
        to_open, to_close = A.diff(should, {k: kind for k, (_, kind) in self._open.items()})
        for spec in to_open:
            await self._open_alert(spec)
        for k in to_close:
            await self.resolve(k)

    async def raise_alert(self, kind: str, message: str, robot_id: str | None = None, order_id: int | None = None,
                          detail: dict | None = None) -> None:
        """An event alert (something happened). Raising it again while it is open counts it."""
        spec = A.spec(kind, message, robot_id, order_id, detail)
        if spec.key in self._open:
            now = self.clock()
            async with SessionLocal() as db:
                a = await db.get(Alert, self._open[spec.key][0], with_for_update=True)
                if a is None or a.resolved_at is not None:
                    self._open.pop(spec.key, None)
                else:
                    a.updated_at = now
                    a.message = spec.message
                    a.detail = {**spec.detail, "count": int((a.detail or {}).get("count", 1)) + 1}
                    a.acked_at, a.acked_by = None, None  # it happened again: look again
                    await db.commit()
                    await self.hub.broadcast({"type": "alert", "alert": alert_wire(a)})
                    return
        await self._open_alert(spec)

    async def _open_alert(self, spec: A.AlertSpec) -> None:
        now = self.clock()
        async with SessionLocal() as db:
            a = Alert(key=spec.key, kind=spec.kind, severity=spec.severity, robot_id=spec.robot_id,
                      order_id=spec.order_id, message=spec.message, detail=spec.detail, opened_at=now, updated_at=now)
            db.add(a)
            try:
                await db.flush()
            except IntegrityError:  # opened at the same moment by someone else
                await db.rollback()
                return
            db.add(Event(robot_id=spec.robot_id, type=spec.kind, severity=spec.severity,
                         payload={"message": spec.message, **spec.detail}))
            await db.commit()
        self._open[spec.key] = (a.id, a.kind)
        log.info("alert %s: %s %s", spec.kind, spec.robot_id or "", spec.message)
        await self.hub.broadcast({"type": "alert", "alert": alert_wire(a)})

    # condition alerts owned by other rule sets (the packaging lines, app/lines)
    def is_open(self, key: str) -> bool:
        return key in self._open

    def open_keys(self, kinds: tuple[str, ...]) -> list[str]:
        return [k for k, (_, kind) in self._open.items() if kind in kinds]

    async def open_condition(self, spec: A.AlertSpec) -> None:
        if spec.key not in self._open:
            await self._open_alert(spec)

    async def resolve(self, key: str) -> None:
        if key not in self._open:
            return
        aid, _ = self._open.pop(key)
        async with SessionLocal() as db:
            a = await db.get(Alert, aid, with_for_update=True)
            if a is None or a.resolved_at is not None:
                return
            a.resolved_at = a.updated_at = self.clock()
            await db.commit()
        await self.hub.broadcast({"type": "alert", "alert": alert_wire(a)})

    async def ack_alert(self, alert_id: int) -> dict:
        actor = audit.current_actor()
        now = self.clock()
        async with SessionLocal() as db:
            a = await db.get(Alert, alert_id, with_for_update=True)
            if a is None:
                raise OpsError("alert not found", 404)
            if a.acked_at is None:
                a.acked_at, a.acked_by = now, actor
                if a.kind in A.EVENT_KINDS and a.resolved_at is None:
                    a.resolved_at = now  # nothing else will close it
                    self._open.pop(a.key, None)
                await audit.record(db, actor, "alert.ack", f"alert:{a.id}", {"kind": a.kind, "robot_id": a.robot_id})
                await db.commit()
        wire = alert_wire(a)
        await self.hub.broadcast({"type": "alert", "alert": wire})
        return wire

    # ================================================================== helpers
    async def _event(self, robot_id: str, type_: str, severity: str, payload: dict) -> None:
        async with SessionLocal() as db:
            db.add(Event(robot_id=robot_id, type=type_, severity=severity, payload=payload))
            await db.commit()

    async def _send(self, robot_id: str, cmd: Command) -> None:
        if self.publish is None:
            return
        try:
            await self.publish(robot_id, cmd)
        except Exception as exc:  # broker down: reconciliation / resends try again
            log.warning("could not send %s to %s: %s", cmd.type, robot_id, exc)
