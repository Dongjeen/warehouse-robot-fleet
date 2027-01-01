"""The dispatcher: gives waiting orders to robots, follows each task through the robot's
acks and progress events, re-assigns when a robot fails or never answers, and delivers
status changes to the WMS webhook.

    order received ──► assignment loop (every second, and right away on news)
                        │  candidates + A* cost (planner.choose)
                        │  one transaction: lock order (SKIP LOCKED) + robot row, insert task,
                        │  order -> assigned, timeline + webhook outbox
                        ▼
                      cmd assign_task ──► robot ──► cmd/ack ──► events: at_pickup, picked, completed
                        │ no ack after ack_timeout_s: send the same cmd_id again (cmd_resends times)
                        │ still nothing / refused / failed / robot offline: order -> requeued
                        ▼ (or failed after max_attempts, or when the item is already on board)
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from fleet_schemas import Command, CommandAck, RobotEvent, Stop
from fleet_schemas.commands import TASK_AT_PICKUP, TASK_COMPLETED, TASK_FAILED, TASK_PICKED

from fleet_schemas import signing

from .. import audit
from ..config import Settings
from ..db import SessionLocal
from ..models import ACTIVE_TASK_STATUSES, Event, Order, Robot, Task, WebhookOutbox
from ..ops.alerts import CMD_ACK_TIMEOUT, ORDER_FAILED, active_elapsed_s
from . import service, states
from .planner import Candidate, Job, Option, choose
from .site import Site, load_site

WEBHOOK_KEY_ID = "fleet"
log = logging.getLogger("orders")

Publish = Callable[[str, Command], Awaitable[None]]
FORWARD = [states.ASSIGNED, states.PICKING, states.DELIVERING, states.COMPLETED]
TASK_STATUS_FOR = {states.PICKING: "picking", states.DELIVERING: "delivering", states.COMPLETED: "done"}
EVENT_TARGET = {TASK_AT_PICKUP: states.PICKING, TASK_PICKED: states.DELIVERING, TASK_COMPLETED: states.COMPLETED}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Dispatcher:
    def __init__(self, settings: Settings, fleet, hub, publish: Publish | None = None,
                 clock: Callable[[], datetime] = utcnow) -> None:
        self.s = settings
        self.fleet = fleet  # snapshots, configs, layout_version (app.fleet.Fleet)
        self.hub = hub
        self.publish = publish
        self.clock = clock
        self._site: Site | None = None
        self._wake = asyncio.Event()
        self._cooldown: dict[str, datetime] = {}  # robot id -> no new work until
        self._active_by_robot: dict[str, str] = {}  # robot id -> task wire id (mirror of the DB)
        self._orphan_cancelled: dict[str, datetime] = {}
        self.waiting_why: dict[int, dict[str, str]] = {}  # order id -> robot id -> reason (for the UI)
        self.ops = None  # ops.monitor.Operations (phase 6): pause, maintenance, alerts; set in main.py

    # ------------------------------------------------------------------ site
    async def site(self) -> Site | None:
        if self._site is None or self._site.layout_version != self.fleet.layout_version:
            async with SessionLocal() as db:
                self._site = await load_site(db)
        return self._site

    def wake(self) -> None:
        self._wake.set()

    async def load(self) -> None:
        async with SessionLocal() as db:
            rows = (await db.execute(select(Task).where(Task.status.in_(ACTIVE_TASK_STATUSES)))).scalars().all()
        self._active_by_robot = {t.robot_id: t.wire_id for t in rows}

    # ------------------------------------------------------------------ loops
    async def run(self) -> None:
        await self.load()
        while True:
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.s.assign_every_s)
            except TimeoutError:
                pass
            self._wake.clear()
            try:
                await self.tick()
            except Exception:  # keep dispatching even if one round fails
                log.exception("dispatch round failed")

    async def tick(self) -> None:
        await self.check_timeouts()
        await self.assign_waiting()

    # ------------------------------------------------------------------ intake
    async def receive(self, data: service.OrderIn, source: str = "wms") -> tuple[dict, bool]:
        site = await self.site()
        async with SessionLocal() as db:
            order, created = await service.receive(db, site, data, source)
            if created and source == "ui":  # an order typed in by a person; WMS orders have their own timeline
                await audit.record(db, audit.current_actor(), "order.create", f"order:{order.id}",
                                   {"location_code": order.location_code, "priority": order.priority})
            await db.commit()
            wire = service.order_wire(order)
        if created:
            await self._broadcast(wire)
            self.wake()
        return wire, created

    # ------------------------------------------------------------------ assignment
    def candidates(self, robots: dict[str, Robot], busy: set[str], layout_version: int) -> list[Candidate]:
        now = self.clock()
        out = []
        for rid, robot in robots.items():
            snap = self.fleet.snapshots.get(rid)
            cfg = self.fleet.configs.get(rid)
            if snap is None or cfg is None:
                continue
            pose = cfg.robot.home_pose
            cooling = self._cooldown.get(rid)
            ops = self.ops
            out.append(Candidate(
                robot_id=rid, x=snap.x, y=snap.y, status=snap.status,
                online=snap.online and not (cooling and cooling > now),
                battery_pct=snap.battery_pct, battery_warn_pct=robot.battery_warn_pct,
                battery_return_pct=robot.battery_return_pct, home=(pose.x, pose.y) if pose else None,
                layout_ok=robot.applied_layout_version == layout_version,
                busy=rid in busy or snap.task_id is not None,
                mode=ops.mode_of(rid) if ops else "active", held=ops.is_held(rid) if ops else False,
                ops_reason=ops.busy_reason(rid) if ops else None,
            ))
        return out

    async def assign_waiting(self) -> int:
        site = await self.site()
        if site is None:
            return 0
        async with SessionLocal() as db:
            waiting = (await db.execute(
                select(Order).where(Order.status.in_(states.WAITING))
                .order_by(Order.priority.desc(), Order.created_at, Order.id).limit(50)
            )).scalars().all()
            if not waiting:
                self.waiting_why.clear()
                return 0
            if self.ops is not None and self.ops.fleet_paused:
                # orders keep arriving and wait; nothing is handed out until the fleet resumes
                self.waiting_why = {o.id: {"*": "fleet paused"} for o in waiting}
                return 0
            busy = set((await db.execute(select(Task.robot_id).where(Task.status.in_(ACTIVE_TASK_STATUSES)))).scalars())
            robots = {r.id: r for r in (await db.execute(select(Robot))).scalars()}
            tried = (await db.execute(select(Task.order_id, Task.robot_id).where(
                Task.order_id.in_([o.id for o in waiting]), Task.status.in_(("failed", "timed_out"))))).all()
        excluded: dict[int, set[str]] = {}
        for oid, rid in tried:
            excluded.setdefault(oid, set()).add(rid)

        free = self.candidates(robots, busy, site.layout_version)
        assigned = 0
        for order in waiting:
            if order.layout_version != site.layout_version and not await self._re_resolve(order, site):
                continue
            job = Job(order_id=order.id, pickup=(order.pickup_x, order.pickup_y),
                      dropoff=(order.dropoff_x, order.dropoff_y))
            decision = choose(job, free, site.router, self.s.battery_pct_per_m, excluded.get(order.id, set()))
            if decision.best is None:
                self.waiting_why[order.id] = decision.skipped
                if excluded.get(order.id) and len(excluded[order.id]) >= len(robots):
                    await self._give_up(order.id, "every robot failed this order")
                continue
            if await self._assign(order.id, decision.best, site):
                self.waiting_why.pop(order.id, None)
                free = [c for c in free if c.robot_id != decision.best.robot_id]
                assigned += 1
        return assigned

    async def _re_resolve(self, order: Order, site: Site) -> bool:
        """A new layout was published while the order waited: look its location up again."""
        async with SessionLocal() as db:
            o = await db.get(Order, order.id, with_for_update=True)
            if o is None or o.status not in states.WAITING:
                return False
            try:
                fields = service.resolve(site, o.location_code, o.dropoff_key if o.dropoff_requested else None)
            except service.OrderError as exc:
                service.set_status(db, o, states.FAILED, detail={"reason": str(exc)}, now=self.clock())
                await db.commit()
                await self._broadcast(service.order_wire(o))
                return False
            for k, v in fields.items():
                setattr(o, k, v)
                setattr(order, k, v)
            await db.commit()
        return True

    async def _assign(self, order_id: int, best: Option, site: Site) -> bool:
        now = self.clock()
        async with SessionLocal() as db:
            # SKIP LOCKED: if another dispatcher (or a cancel) holds this order, leave it.
            order = (await db.execute(select(Order).where(Order.id == order_id, Order.status.in_(states.WAITING))
                                      .with_for_update(skip_locked=True))).scalar_one_or_none()
            if order is None:
                return False
            # Lock the robot row so two transactions can't both hand it an order.
            await db.execute(select(Robot.id).where(Robot.id == best.robot_id).with_for_update())
            if (await db.execute(select(Task.id).where(Task.robot_id == best.robot_id,
                                                        Task.status.in_(ACTIVE_TASK_STATUSES)))).first():
                return False
            task = Task(order_id=order.id, robot_id=best.robot_id, status="sent",
                        cmd_id=f"C-{uuid.uuid4().hex[:12]}", layout_version=site.layout_version,
                        cost_m=best.cost_m, route={"to_pickup": best.to_pickup.wire(),
                                                   "to_dropoff": best.to_dropoff.wire(),
                                                   "home": best.home.wire() if best.home else None},
                        sends=1, last_sent_at=now, expires_at=now + timedelta(seconds=self.s.cmd_ttl_s),
                        assigned_at=now)
            db.add(task)
            try:
                await db.flush()
            except IntegrityError:  # the partial unique index caught a double assignment
                await db.rollback()
                return False
            service.set_status(db, order, states.ASSIGNED, robot_id=best.robot_id, now=now, detail={
                "task_id": task.wire_id, "cost_m": round(best.cost_m, 1),
                "battery_after_pct": round(best.battery_after_pct, 1)})
            await db.commit()
            cmd = self._assign_command(task, order)
            wire = service.order_wire(order, task)
        self._active_by_robot[best.robot_id] = task.wire_id
        if self.ops is not None:
            self.ops.on_assigned(best.robot_id)
        log.info("order %s -> %s (%.1f m)", order.wms_order_id, best.robot_id, best.cost_m)
        await self._send(best.robot_id, cmd)
        await self._broadcast(wire)
        return True

    def _assign_command(self, task: Task, order: Order) -> Command:
        return Command(
            cmd_id=task.cmd_id, type="assign_task", task_id=task.wire_id, order_id=order.wms_order_id,
            issued_at=task.assigned_at, expires_at=task.expires_at, layout_version=task.layout_version,
            pickup=Stop(x=order.pickup_x, y=order.pickup_y, location_code=order.location_code),
            dropoff=Stop(x=order.dropoff_x, y=order.dropoff_y, zone=order.dropoff_key),
            route_to_pickup=[tuple(p) for p in task.route["to_pickup"]],
            route_to_dropoff=[tuple(p) for p in task.route["to_dropoff"]],
            route_home=[tuple(p) for p in task.route["home"]] if task.route.get("home") else None,
        )

    async def _give_up(self, order_id: int, reason: str) -> None:
        async with SessionLocal() as db:
            o = await db.get(Order, order_id, with_for_update=True)
            if o is None or o.status not in states.WAITING:
                return
            service.set_status(db, o, states.FAILED, detail={"reason": reason}, now=self.clock())
            db.add(Event(robot_id=None, type="order_failed", severity="error",
                         payload={"wms_order_id": o.wms_order_id, "reason": reason}))
            await db.commit()
            wire = service.order_wire(o)
        await self._broadcast(wire)

    # ------------------------------------------------------------------ robot answers
    async def on_cmd_ack(self, robot_id: str, ack: CommandAck) -> None:
        async with SessionLocal() as db:
            task = (await db.execute(select(Task).where(Task.cmd_id == ack.cmd_id).with_for_update())).scalar_one_or_none()
            if task is None or task.robot_id != robot_id:
                return  # an ack for a cancel command, or not this robot's command
            if task.status != "sent":
                return  # duplicate ack (we re-sent the command); already handled
            order = await db.get(Order, task.order_id, with_for_update=True)
            now = self.clock()
            if ack.accepted:
                task.status = "accepted"
                task.acked_at = now
                await db.commit()
                return
            wire = await self._fail_task(db, task, order, f"robot refused: {ack.reason or 'no reason'}")
            await db.commit()
        self._cooldown[robot_id] = now + timedelta(seconds=10)
        await self._broadcast(wire)
        self.wake()

    async def on_task_event(self, robot_id: str, ev: RobotEvent) -> bool:
        """Task progress from a robot. Returns False if the event is not about a task."""
        if ev.type not in EVENT_TARGET and ev.type != TASK_FAILED:
            return False
        task_id = str(ev.detail.get("task_id", ""))
        if not task_id.startswith("T-") or not task_id[2:].isdigit():
            return True
        now = self.clock()
        async with SessionLocal() as db:
            task = await db.get(Task, int(task_id[2:]), with_for_update=True)
            if task is None or task.robot_id != robot_id or task.status not in ACTIVE_TASK_STATUSES:
                return True  # late or repeated event for a task that is already closed
            order = await db.get(Order, task.order_id, with_for_update=True)
            if task.status == "sent":  # progress without an ack: the ack got lost, the robot is working
                task.status = "accepted"
                task.acked_at = now
            if ev.type == TASK_FAILED:
                wire = await self._fail_task(db, task, order, str(ev.detail.get("reason") or "robot reported a failure"))
            else:
                target = EVENT_TARGET[ev.type]
                self._advance(db, order, target, robot_id, now)
                task.status = TASK_STATUS_FOR[target]
                if target == states.COMPLETED:
                    task.finished_at = now
                    self._active_by_robot.pop(robot_id, None)
                wire = service.order_wire(order, task if task.status in ACTIVE_TASK_STATUSES else None)
            await db.commit()
        await self._broadcast(wire)
        if ev.type in (TASK_COMPLETED, TASK_FAILED):
            self.wake()
        return True

    def _advance(self, db, order: Order, target: str, robot_id: str, now: datetime) -> None:
        """Move forward to `target`, through any step whose event we didn't get."""
        if order.status not in FORWARD or FORWARD.index(order.status) >= FORWARD.index(target):
            return
        for step in FORWARD[FORWARD.index(order.status) + 1: FORWARD.index(target) + 1]:
            service.set_status(db, order, step, robot_id=robot_id, now=now)

    async def _fail_task(self, db, task: Task, order: Order, reason: str, task_status: str = "failed") -> dict:
        now = self.clock()
        task.status = task_status
        task.finished_at = now
        task.fail_reason = reason[:120]
        if self._active_by_robot.get(task.robot_id) == task.wire_id:
            del self._active_by_robot[task.robot_id]
        if order.status in states.FINAL:
            return service.order_wire(order)
        order.attempts += 1
        new = states.after_task_failure(order.status, order.attempts, self.s.max_attempts)
        service.set_status(db, order, new, robot_id=task.robot_id, now=now,
                           detail={"reason": reason, "task_id": task.wire_id, "attempt": order.attempts})
        kind = "cmd_ack_timeout" if task_status == "timed_out" else f"order_{new}"  # order_requeued / order_failed
        db.add(Event(robot_id=task.robot_id, type=kind,
                     severity="warning" if new == states.REQUEUED else "error",
                     payload={"task_id": task.wire_id, "wms_order_id": order.wms_order_id, "reason": reason,
                              "order_status": new}))
        return service.order_wire(order)

    # ------------------------------------------------------------------ timeouts
    async def check_timeouts(self) -> None:
        now = self.clock()
        ack_deadline = now - timedelta(seconds=self.s.ack_timeout_s)
        run_deadline = now - timedelta(seconds=self.s.task_timeout_s)
        async with SessionLocal() as db:
            unacked = (await db.execute(select(Task).where(Task.status == "sent", Task.last_sent_at < ack_deadline)
                                        .with_for_update(skip_locked=True))).scalars().all()
            slow = (await db.execute(select(Task).where(Task.status.in_(ACTIVE_TASK_STATUSES), Task.status != "sent",
                                                        Task.assigned_at < run_deadline)
                                     .with_for_update(skip_locked=True))).scalars().all()
            # time the robot was held (paused, fleet paused) doesn't count
            held = self.ops.held_since if self.ops is not None else {}
            slow = [t for t in slow if active_elapsed_s(t.assigned_at, t.paused_s or 0.0, held.get(t.robot_id), now)
                    > self.s.task_timeout_s]
            resend: list[tuple[str, Command]] = []
            cancel: list[tuple[str, str]] = []
            wires: list[dict] = []
            alerts: list[str] = []
            for task in unacked:
                order = await db.get(Order, task.order_id, with_for_update=True)
                if task.sends <= self.s.cmd_resends:
                    task.sends += 1
                    task.last_sent_at = now
                    resend.append((task.robot_id, self._assign_command(task, order)))
                    continue
                wires.append(await self._fail_task(db, task, order, f"no answer to the command after {task.sends} sends",
                                                   task_status="timed_out"))
                cancel.append((task.robot_id, task.wire_id))
                self._cooldown[task.robot_id] = now + timedelta(seconds=self.s.robot_cooldown_s)
                alerts.append(task.robot_id)
            for task in slow:
                order = await db.get(Order, task.order_id, with_for_update=True)
                wires.append(await self._fail_task(db, task, order, "task took too long"))
                cancel.append((task.robot_id, task.wire_id))
            await db.commit()
        for rid, cmd in resend:
            log.info("no ack for %s from %s yet, sending it again", cmd.cmd_id, rid)
            await self._send(rid, cmd)
        for rid, tid in cancel:
            await self.send_cancel(rid, tid)
        for rid in alerts:
            if self.ops is not None:
                await self.ops.raise_alert(CMD_ACK_TIMEOUT, "Did not answer a command (order given to another robot)",
                                           robot_id=rid)
        for w in wires:
            await self._broadcast(w)
        if wires:
            self.wake()

    async def robot_offline(self, robot_id: str) -> None:
        async with SessionLocal() as db:
            task = (await db.execute(select(Task).where(Task.robot_id == robot_id, Task.status.in_(ACTIVE_TASK_STATUSES))
                                     .with_for_update())).scalar_one_or_none()
            if task is None:
                return
            order = await db.get(Order, task.order_id, with_for_update=True)
            wire = await self._fail_task(db, task, order, "robot went offline")
            await db.commit()
        await self._broadcast(wire)
        self.wake()

    async def check_reported_task(self, robot_id: str, reported: str | None) -> None:
        """A robot says it works on a task we already closed (it was offline, or its ack came
        too late): tell it to stop, at most every 10 s."""
        if reported is None or self._active_by_robot.get(robot_id) == reported:
            return
        now = self.clock()
        last = self._orphan_cancelled.get(robot_id)
        if last and (now - last).total_seconds() < 10:
            return
        self._orphan_cancelled[robot_id] = now
        await self.send_cancel(robot_id, reported)

    # ------------------------------------------------------------------ give a job back
    async def release_task(self, robot_id: str, reason: str, refuse_if_carrying: bool = False) -> dict | None:
        """Take the robot's job away without blaming it (maintenance, empty battery): the task is
        cancelled, the order goes back in the queue for another robot and its attempt counter stays
        the same. With the item already on board the order can't go to another robot: then this
        raises OpsError if `refuse_if_carrying`, otherwise it does nothing."""
        from ..ops.monitor import OpsError

        now = self.clock()
        async with SessionLocal() as db:
            task = (await db.execute(select(Task).where(Task.robot_id == robot_id, Task.status.in_(ACTIVE_TASK_STATUSES))
                                     .with_for_update())).scalar_one_or_none()
            if task is None:
                return None
            order = await db.get(Order, task.order_id, with_for_update=True)
            if task.status == "delivering" or order.status == states.DELIVERING:
                if refuse_if_carrying:
                    raise OpsError(f"the robot is carrying the item of order {order.wms_order_id}; "
                                   "wait for the drop-off or cancel that order first")
                return None
            task.status = "cancelled"
            task.finished_at = now
            task.fail_reason = reason[:120]
            self._active_by_robot.pop(robot_id, None)
            service.set_status(db, order, states.REQUEUED, robot_id=robot_id, now=now,
                               detail={"reason": reason, "task_id": task.wire_id})
            db.add(Event(robot_id=robot_id, type="order_released", severity="warning",
                         payload={"task_id": task.wire_id, "wms_order_id": order.wms_order_id, "reason": reason}))
            await db.commit()
            wire = service.order_wire(order)
            tid = task.wire_id
        now = self.clock()
        # no route home: the charging rules (or the pause) decide where the robot goes next
        await self._send(robot_id, Command(
            cmd_id=f"X-{uuid.uuid4().hex[:12]}", type="cancel_task", task_id=tid, issued_at=now,
            expires_at=now + timedelta(seconds=self.s.cmd_ttl_s), layout_version=self.fleet.layout_version or 1))
        await self._broadcast(wire)
        self.wake()
        return wire

    # ------------------------------------------------------------------ cancel
    async def cancel(self, order_id: int, reason: str = "cancelled by operator") -> dict:
        async with SessionLocal() as db:
            order = await db.get(Order, order_id, with_for_update=True)
            if order is None:
                raise service.OrderError("order not found", 404)
            if order.status in states.FINAL:
                raise service.OrderError(f"order is already {order.status}", 409)
            task = (await db.execute(select(Task).where(Task.order_id == order.id, Task.status.in_(ACTIVE_TASK_STATUSES))
                                     .with_for_update())).scalar_one_or_none()
            if task is not None:
                task.status = "cancelled"
                task.finished_at = self.clock()
                task.fail_reason = reason
                self._active_by_robot.pop(task.robot_id, None)
            service.set_status(db, order, states.CANCELLED, now=self.clock(),
                               detail={"reason": reason, "by": audit.current_actor()})
            await audit.record(db, audit.current_actor(), "order.cancel", f"order:{order.id}",
                               {"wms_order_id": order.wms_order_id, "reason": reason})
            await db.commit()
            wire = service.order_wire(order)
        if task is not None:
            await self.send_cancel(task.robot_id, task.wire_id)
        await self._broadcast(wire)
        self.wake()
        return wire

    async def send_cancel(self, robot_id: str, task_id: str) -> None:
        site = await self.site()
        snap = self.fleet.snapshots.get(robot_id)
        cfg = self.fleet.configs.get(robot_id)
        home = None
        if site and snap and cfg and cfg.robot.home_pose:
            r = site.router.route((snap.x, snap.y), (cfg.robot.home_pose.x, cfg.robot.home_pose.y))
            home = [tuple(p) for p in r.wire()] if r else None
        now = self.clock()
        await self._send(robot_id, Command(
            cmd_id=f"X-{uuid.uuid4().hex[:12]}", type="cancel_task", task_id=task_id, issued_at=now,
            expires_at=now + timedelta(seconds=self.s.cmd_ttl_s), layout_version=site.layout_version if site else 1,
            route_home=home))

    # ------------------------------------------------------------------ webhook
    @property
    def _webhook_path(self) -> str:
        u = urlsplit(self.s.wms_webhook_url)
        return u.path + (f"?{u.query}" if u.query else "")

    async def run_webhooks(self) -> None:
        if not self.s.wms_webhook_url:
            log.info("WMS_WEBHOOK_URL is empty: order updates are not sent anywhere")
            return
        if len(self.s.wms_webhook_secret) < 16:
            log.error("WMS_WEBHOOK_SECRET is missing or shorter than 16 characters: webhooks are not sent")
            return
        async with httpx.AsyncClient(timeout=5) as http:
            while True:
                try:
                    sent = await self.deliver_webhooks(http)
                except Exception:
                    log.exception("webhook delivery failed")
                    sent = 0
                if not sent:
                    await asyncio.sleep(1)

    async def deliver_webhooks(self, http: httpx.AsyncClient) -> int:
        """Send waiting outbox rows, oldest first. Per order the WMS never gets a newer status
        before an older one: a row that failed (or waits for its retry) holds back the later
        rows of the same order, but not other orders. Retries back off 1, 2, 4 ... 60 s."""
        now = self.clock()
        sent = 0
        held: set[int] = set()  # order ids with an earlier row still undelivered
        async with SessionLocal() as db:
            rows = (await db.execute(select(WebhookOutbox).where(WebhookOutbox.delivered_at.is_(None))
                                     .order_by(WebhookOutbox.id).limit(100)
                                     .with_for_update(skip_locked=True))).scalars().all()
            for row in rows:
                if row.order_id in held:
                    continue
                if row.next_attempt_at > now:
                    held.add(row.order_id)
                    continue
                try:
                    # Signed like the WMS's own requests (key id "fleet", its own secret), so the WMS
                    # can tell a real status update from someone posting to its webhook URL.
                    body = json.dumps({"event_id": row.id, **row.payload}, separators=(",", ":")).encode()
                    headers = {"Content-Type": "application/json", "X-Fleet-Event-Id": str(row.id),
                               **signing.sign(WEBHOOK_KEY_ID, self.s.wms_webhook_secret, "POST",
                                              self._webhook_path, body)}
                    r = await http.post(self.s.wms_webhook_url, content=body, headers=headers)
                    ok = 200 <= r.status_code < 300
                    error = None if ok else f"HTTP {r.status_code}"
                except httpx.HTTPError as exc:
                    ok, error = False, type(exc).__name__
                if ok:
                    row.delivered_at = now
                    sent += 1
                    continue
                held.add(row.order_id)
                row.attempts += 1
                row.last_error = error
                row.next_attempt_at = now + timedelta(seconds=min(60, 2 ** (row.attempts - 1)))
            await db.commit()
        return sent

    # ------------------------------------------------------------------ helpers
    async def _send(self, robot_id: str, cmd: Command) -> None:
        if self.publish is None:
            return
        try:
            await self.publish(robot_id, cmd)
        except Exception as exc:  # broker down: the ack timeout sends it again later
            log.warning("could not send %s to %s: %s", cmd.cmd_id, robot_id, exc)

    async def _broadcast(self, order_wire: dict) -> None:
        await self.hub.broadcast({"type": "order_update", "order": order_wire})
        if order_wire.get("status") == states.FAILED and self.ops is not None:
            await self.ops.raise_alert(
                ORDER_FAILED, f"Order {order_wire['wms_order_id']} failed: {order_wire.get('fail_reason') or 'no reason'}",
                robot_id=order_wire.get("robot_id"), order_id=order_wire["id"],
                detail={"wms_order_id": order_wire["wms_order_id"], "location_code": order_wire.get("location_code")})
