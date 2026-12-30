"""Receives robot messages over MQTT, keeps the latest state in memory and in
PostgreSQL, records events and pushes changes to browsers."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone

import aiomqtt
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from fleet_schemas import RobotEvent, StatusMessage, Telemetry, parse_topic

from .config import Settings
from .db import SessionLocal
from .layout import Layout
from .live import LiveHub
from .models import Event, Robot, RobotState, TelemetrySample
from .state import RobotSnapshot, Verdict, apply, find_silent, judge

log = logging.getLogger("fleet")

LOW_BATTERY_PCT = 30.0


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Fleet:
    def __init__(self, settings: Settings, layout: Layout, hub: LiveHub) -> None:
        self.settings = settings
        self.layout = layout
        self.hub = hub
        self.snapshots: dict[str, RobotSnapshot] = {}
        self.mqtt_connected = False
        self._last_sample: dict[str, datetime] = {}
        self._last_push: dict[str, datetime] = {}
        self._low_battery_warned: set[str] = set()
        self._rejected_counts: dict[tuple[str | None, str], int] = {}

    # ------------------------------------------------------------------ setup
    async def seed_and_load(self) -> None:
        """Register layout robots and load the last known state from the DB."""
        async with SessionLocal() as db:
            for r in self.layout.raw["robots"]:
                stmt = insert(Robot).values(id=r["id"], model=r["model"], max_speed_mps=r["max_speed_mps"])
                stmt = stmt.on_conflict_do_update(
                    index_elements=[Robot.id],
                    set_={"model": stmt.excluded.model, "max_speed_mps": stmt.excluded.max_speed_mps},
                )
                await db.execute(stmt)
            await db.commit()
            rows = (await db.execute(select(RobotState))).scalars().all()
        for row in rows:
            self.snapshots[row.robot_id] = RobotSnapshot(
                robot_id=row.robot_id,
                x=row.x,
                y=row.y,
                heading_deg=row.heading_deg,
                speed_mps=row.speed_mps,
                battery_pct=row.battery_pct,
                status=row.status,
                task_id=row.current_task_id,
                seq=row.seq,
                robot_ts=row.robot_ts,
                last_seen_at=row.last_seen_at,
                online=row.online,
            )

    # ------------------------------------------------------------------ MQTT
    async def run_mqtt(self) -> None:
        s = self.settings
        client = aiomqtt.Client(
            hostname=s.mqtt_host,
            port=s.mqtt_port,
            username=s.mqtt_username,
            password=s.mqtt_backend_password,
            identifier="fleet-backend",
            keepalive=15,
        )
        base = f"wh/{s.site_id}/robots/+"
        while True:
            try:
                async with client:
                    await client.subscribe(f"{base}/telemetry", qos=0)
                    await client.subscribe(f"{base}/status", qos=1)
                    await client.subscribe(f"{base}/events", qos=1)
                    self.mqtt_connected = True
                    log.info("MQTT connected to %s:%s", s.mqtt_host, s.mqtt_port)
                    async for message in client.messages:
                        try:
                            await self.handle(str(message.topic), message.payload)
                        except Exception:  # one bad message must not stop the listener
                            log.exception("failed to handle message on %s", message.topic)
            except aiomqtt.MqttError as exc:
                self.mqtt_connected = False
                log.warning("MQTT connection lost (%s); retrying in 3 s", exc)
                await asyncio.sleep(3)

    async def handle(self, topic: str, payload: bytes | bytearray | str) -> None:
        info = parse_topic(topic)
        if info is None or info.site != self.settings.site_id:
            await self._reject(None, "bad_topic", {"topic": topic[:200]})
            return
        try:
            data = json.loads(payload)
        except (ValueError, TypeError):
            await self._reject(info.robot_id, "bad_json", {"kind": info.kind})
            return

        try:
            if info.kind == "telemetry":
                await self.on_telemetry(info.robot_id, Telemetry.model_validate(data))
            elif info.kind == "status":
                await self.on_status(info.robot_id, StatusMessage.model_validate(data))
            elif info.kind == "events":
                await self.on_robot_event(info.robot_id, RobotEvent.model_validate(data))
        except ValidationError as exc:
            errors = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()[:5]]
            await self._reject(info.robot_id, "invalid_message", {"kind": info.kind, "errors": errors})

    async def on_telemetry(self, robot_id: str, msg: Telemetry) -> None:
        prev = self.snapshots.get(robot_id)
        verdict = judge(msg, robot_id, prev, self.layout.robot_ids, self.layout.contains)
        if verdict is Verdict.STALE:
            return  # old, re-ordered message: ignore quietly
        if verdict is not Verdict.ACCEPT:
            await self._reject(robot_id, verdict.value, {"x": msg.x, "y": msg.y, "seq": msg.seq})
            return

        now = utcnow()
        snap = apply(msg, robot_id, received_at=now)
        came_back = prev is not None and not prev.online
        status_changed = prev is None or prev.status != snap.status or came_back
        self.snapshots[robot_id] = snap

        async with SessionLocal() as db:
            await db.execute(self._upsert_state(snap))
            last = self._last_sample.get(robot_id)
            if last is None or (now - last).total_seconds() >= self.settings.sample_every_s:
                self._last_sample[robot_id] = now
                db.add(TelemetrySample(robot_id=robot_id, ts=msg.ts, x=msg.x, y=msg.y,
                                       battery_pct=msg.battery_pct, status=msg.status))
            if came_back:
                db.add(Event(robot_id=robot_id, type="back_online", severity="info", payload={}))
            alert = self._battery_alert(snap)
            if alert:
                db.add(Event(robot_id=robot_id, type="low_battery", severity="warning",
                             payload={"battery_pct": snap.battery_pct}))
            await db.commit()

        if alert:
            await self.hub.broadcast({"type": "alert", "robot_id": robot_id, "alert": "low_battery",
                                      "severity": "warning", "battery_pct": snap.battery_pct})
        await self._push(snap, force=status_changed)

    async def on_status(self, robot_id: str, msg: StatusMessage) -> None:
        if robot_id not in self.layout.robot_ids:
            await self._reject(robot_id, "unknown_robot", {"kind": "status"})
            return
        # "online" needs no action: the next telemetry message marks the robot online.
        if msg.state == "offline":
            await self._mark_offline(robot_id, reason="lwt_or_disconnect")

    async def on_robot_event(self, robot_id: str, msg: RobotEvent) -> None:
        if robot_id not in self.layout.robot_ids:
            await self._reject(robot_id, "unknown_robot", {"kind": "events"})
            return
        async with SessionLocal() as db:
            db.add(Event(robot_id=robot_id, type=msg.type, severity=msg.severity, payload=msg.detail))
            await db.commit()

    # -------------------------------------------------------------- watchdog
    async def run_watchdog(self) -> None:
        # Grace period after start-up: state loaded from the DB is from before the
        # restart, so give robots time to send fresh telemetry before judging them.
        await asyncio.sleep(self.settings.offline_after_s)
        while True:
            await asyncio.sleep(2)
            try:
                for rid in find_silent(self.snapshots, utcnow(), self.settings.offline_after_s):
                    await self._mark_offline(rid, reason="no_telemetry")
            except Exception:
                log.exception("watchdog failed")

    async def _mark_offline(self, robot_id: str, reason: str) -> None:
        snap = self.snapshots.get(robot_id)
        if snap is None or not snap.online:
            return
        snap.online = False
        snap.speed_mps = 0.0
        async with SessionLocal() as db:
            await db.execute(self._upsert_state(snap))
            db.add(Event(robot_id=robot_id, type="offline", severity="warning", payload={"reason": reason}))
            await db.commit()
        await self.hub.broadcast({"type": "alert", "robot_id": robot_id, "alert": "offline",
                                  "severity": "warning", "reason": reason})
        await self._push(snap, force=True)

    # ---------------------------------------------------------------- helpers
    def _battery_alert(self, snap: RobotSnapshot) -> bool:
        """True once when the battery drops below the warning level."""
        if snap.battery_pct < LOW_BATTERY_PCT and snap.status != "charging":
            if snap.robot_id not in self._low_battery_warned:
                self._low_battery_warned.add(snap.robot_id)
                return True
        elif snap.battery_pct >= LOW_BATTERY_PCT + 5:
            self._low_battery_warned.discard(snap.robot_id)
        return False

    async def _push(self, snap: RobotSnapshot, force: bool) -> None:
        now = utcnow()
        last = self._last_push.get(snap.robot_id)
        if not force and last and (now - last).total_seconds() < self.settings.ws_min_interval_s:
            return
        self._last_push[snap.robot_id] = now
        await self.hub.broadcast({"type": "robot_state", "robot": snap.to_wire()})

    async def _reject(self, robot_id: str | None, kind: str, detail: dict) -> None:
        # Store the first rejection and then every 100th, so a broken robot can't flood the table.
        key = (robot_id, kind)
        n = self._rejected_counts.get(key, 0) + 1
        self._rejected_counts[key] = n
        log.warning("rejected message robot=%s kind=%s detail=%s", robot_id, kind, detail)
        if n == 1 or n % 100 == 0:
            async with SessionLocal() as db:
                db.add(Event(robot_id=robot_id, type=f"rejected_{kind}", severity="error",
                             payload={**detail, "count": n}))
                await db.commit()

    @staticmethod
    def _upsert_state(snap: RobotSnapshot):
        values = dict(
            robot_id=snap.robot_id, x=snap.x, y=snap.y, heading_deg=snap.heading_deg,
            speed_mps=snap.speed_mps, battery_pct=snap.battery_pct, status=snap.status,
            online=snap.online, current_task_id=snap.task_id, seq=snap.seq,
            robot_ts=snap.robot_ts, last_seen_at=snap.last_seen_at,
        )
        stmt = insert(RobotState).values(**values)
        return stmt.on_conflict_do_update(
            index_elements=[RobotState.robot_id],
            set_={k: v for k, v in values.items() if k != "robot_id"},
        )
