"""Receives robot messages over MQTT, keeps the latest state in memory and in
PostgreSQL, records events and pushes changes to browsers."""

from __future__ import annotations

import asyncio
import json
import logging
import ssl
from datetime import datetime, timezone

import aiomqtt
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from fleet_schemas import (
    Command,
    CommandAck,
    ConfigAck,
    RobotConfig,
    RobotEvent,
    StatusMessage,
    Telemetry,
    parse_topic,
    robot_topic,
)

from .config import Settings
from .db import SessionLocal
from .layout import Layout
from .live import LiveHub
from .models import Event, Robot, RobotState, TelemetrySample
from .setup import service as setup_service
from .setup.bootstrap import bootstrap, ensure_demo_passwords
from .setup.mqtt_accounts import write_password_file
from .state import RobotSnapshot, Verdict, apply, find_silent, judge

log = logging.getLogger("fleet")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def tls_context(ca_file: str) -> ssl.SSLContext | None:
    """TLS 1.2+ that trusts only our own CA and checks the broker's host name (mqtt).
    The system's public CAs are not trusted: nobody but our CA can sign a broker certificate."""
    if not ca_file:
        return None
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # verify_mode=CERT_REQUIRED, check_hostname=True
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_verify_locations(cafile=ca_file)
    return ctx


class Fleet:
    def __init__(self, settings: Settings, seed_layout: Layout, hub: LiveHub) -> None:
        self.settings = settings
        self.seed_layout = seed_layout  # only used to bootstrap an empty database
        self.hub = hub
        self.snapshots: dict[str, RobotSnapshot] = {}
        self.mqtt_connected = False
        self.robot_ids: set[str] = set()
        self.map_size: tuple[float, float] = (seed_layout.width_m, seed_layout.height_m)
        self.layout_version: int | None = None
        self.configs: dict[str, RobotConfig] = {}
        self._client: aiomqtt.Client | None = None
        self._published_configs: dict[str, str] = {}  # robot id -> config_id last sent
        self._last_sample: dict[str, datetime] = {}
        self._last_push: dict[str, datetime] = {}
        self._rejected_counts: dict[tuple[str | None, str], int] = {}
        self.dispatcher = None  # orders.engine.Dispatcher, set in main.py
        self.ops = None  # ops.monitor.Operations (pause, maintenance, charging rules, alerts), set in main.py
        self.lines = None  # lines.service.Lines (packaging-line PLC tags, phase 8), set in main.py

    def contains(self, x: float, y: float) -> bool:
        w, h = self.map_size
        return 0 <= x <= w and 0 <= y <= h

    # ------------------------------------------------------------------ setup
    async def seed_and_load(self) -> None:
        """Bootstrap an empty database, then load the registry and last known robot states."""
        async with SessionLocal() as db:
            await bootstrap(db, self.seed_layout)
            demo_ids = [r["id"] for r in self.seed_layout.raw["robots"]]
            if changed := await ensure_demo_passwords(db, self.settings.mqtt_demo_robot_secret, demo_ids):
                log.info("demo robots got their own broker passwords: %s", ", ".join(changed))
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
        await self.reload()

    async def reload(self) -> None:
        """Re-read robots and the published layout after a setup change, write the broker's
        robot password file and send any changed config to the robots."""
        async with SessionLocal() as db:
            self.robot_ids = set((await db.execute(select(Robot.id))).scalars().all())
            layout = await setup_service.published_layout(db)
            if layout is not None:
                self.map_size = (layout.width_m, layout.height_m)
                self.layout_version = layout.version
            self.configs = await setup_service.current_configs(db)
            entries = await setup_service.password_entries(db)
            if self.lines is not None:  # PLC gateways of the packaging lines (user name = line id)
                entries.update(await self.lines.password_entries(db))
        if not write_password_file(self.settings.mqtt_accounts_file, entries):
            log.info("no shared MQTT accounts directory (%s); skipping password file", self.settings.mqtt_accounts_file)
        for rid in [r for r in self.snapshots if r not in self.robot_ids]:
            del self.snapshots[rid]  # robot was deleted from the registry
            await self.hub.broadcast({"type": "robot_removed", "robot_id": rid})
        await self.publish_configs()
        if self.ops is not None:
            await self.ops.refresh()
        if self.dispatcher is not None:
            self.dispatcher.wake()

    async def publish_cmd(self, robot_id: str, cmd: Command) -> None:
        """Command to one robot (QoS 1, not retained: a command is only valid for a short time)."""
        client = self._client
        if client is None:
            raise aiomqtt.MqttError("not connected to the broker")
        await client.publish(robot_topic(self.settings.site_id, robot_id, "cmd"), cmd.model_dump_json(), qos=1)

    async def publish_configs(self, force: bool = False) -> None:
        """Retained config per robot. Only changed configs are sent unless `force`
        (after every (re)connect). Deleted robots get an empty retained message, which clears it."""
        client = self._client
        if client is None:
            return  # sent on the next connect
        site = self.settings.site_id
        try:
            for rid, cfg in self.configs.items():
                if force or self._published_configs.get(rid) != cfg.config_id:
                    await client.publish(robot_topic(site, rid, "config"), cfg.model_dump_json(), qos=1, retain=True)
                    self._published_configs[rid] = cfg.config_id
            for rid in [r for r in self._published_configs if r not in self.configs]:
                await client.publish(robot_topic(site, rid, "config"), b"", qos=1, retain=True)
                del self._published_configs[rid]
        except aiomqtt.MqttError as exc:
            log.warning("could not publish configs (%s); will retry on reconnect", exc)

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
            tls_context=tls_context(s.mqtt_ca_file),
        )
        base = f"wh/{s.site_id}/robots/+"
        while True:
            try:
                async with client:
                    await client.subscribe(f"{base}/telemetry", qos=0)
                    await client.subscribe(f"{base}/status", qos=1)
                    await client.subscribe(f"{base}/events", qos=1)
                    await client.subscribe(f"{base}/config/ack", qos=1)
                    await client.subscribe(f"{base}/cmd/ack", qos=1)
                    await client.subscribe(f"wh/{s.site_id}/lines/+/tags", qos=0)  # packaging lines (phase 8)
                    await client.subscribe(f"wh/{s.site_id}/lines/+/status", qos=1)
                    self.mqtt_connected = True
                    self._client = client
                    log.info("MQTT connected to %s:%s", s.mqtt_host, s.mqtt_port)
                    await self.publish_configs(force=True)
                    async for message in client.messages:
                        try:
                            await self.handle(str(message.topic), message.payload)
                        except Exception:  # one bad message must not stop the listener
                            log.exception("failed to handle message on %s", message.topic)
            except aiomqtt.MqttError as exc:
                self.mqtt_connected = False
                self._client = None
                log.warning("MQTT connection lost (%s); retrying in 3 s", exc)
                await asyncio.sleep(3)

    async def handle(self, topic: str, payload: bytes | bytearray | str) -> None:
        if self.lines is not None and topic.startswith(f"wh/{self.settings.site_id}/lines/"):
            await self.lines.handle(topic, payload)
            return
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
            elif info.kind == "config/ack":
                await self.on_config_ack(info.robot_id, ConfigAck.model_validate(data))
            elif info.kind == "cmd/ack":
                await self.on_cmd_ack(info.robot_id, CommandAck.model_validate(data))
        except ValidationError as exc:
            errors = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()[:5]]
            await self._reject(info.robot_id, "invalid_message", {"kind": info.kind, "errors": errors})

    async def on_telemetry(self, robot_id: str, msg: Telemetry) -> None:
        prev = self.snapshots.get(robot_id)
        verdict = judge(msg, robot_id, prev, self.robot_ids, self.contains)
        if verdict is Verdict.STALE:
            return  # old, re-ordered message: ignore quietly
        if verdict is not Verdict.ACCEPT:
            await self._reject(robot_id, verdict.value, {"x": msg.x, "y": msg.y, "seq": msg.seq})
            return

        now = utcnow()
        snap = apply(msg, robot_id, received_at=now)
        if prev is not None:  # operations flags are ours, not the robot's
            snap.mode, snap.paused, snap.held = prev.mode, prev.paused, prev.held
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
            await db.commit()

        if self.ops is not None:
            await self.ops.on_telemetry(robot_id)  # battery alerts are opened by its rules loop
        await self._push(snap, force=status_changed)
        if self.dispatcher is not None:
            if status_changed:
                self.dispatcher.wake()  # a robot became free (or busy): look at the waiting orders
            await self.dispatcher.check_reported_task(robot_id, msg.task_id)

    async def on_status(self, robot_id: str, msg: StatusMessage) -> None:
        if robot_id not in self.robot_ids:
            await self._reject(robot_id, "unknown_robot", {"kind": "status"})
            return
        # "online" needs no action: the next telemetry message marks the robot online.
        if msg.state == "offline":
            await self._mark_offline(robot_id, reason="lwt_or_disconnect")

    async def on_robot_event(self, robot_id: str, msg: RobotEvent) -> None:
        if robot_id not in self.robot_ids:
            await self._reject(robot_id, "unknown_robot", {"kind": "events"})
            return
        async with SessionLocal() as db:
            db.add(Event(robot_id=robot_id, type=msg.type, severity=msg.severity, payload=msg.detail))
            await db.commit()
        if self.ops is not None and await self.ops.on_robot_event(robot_id, msg):
            return
        if self.dispatcher is not None:
            await self.dispatcher.on_task_event(robot_id, msg)

    async def on_cmd_ack(self, robot_id: str, msg: CommandAck) -> None:
        if robot_id not in self.robot_ids:
            await self._reject(robot_id, "unknown_robot", {"kind": "cmd/ack"})
            return
        if self.ops is not None and await self.ops.on_cmd_ack(robot_id, msg):
            return  # a pause / resume / go_to
        if self.dispatcher is not None:
            await self.dispatcher.on_cmd_ack(robot_id, msg)

    async def on_config_ack(self, robot_id: str, msg: ConfigAck) -> None:
        if robot_id not in self.robot_ids:
            await self._reject(robot_id, "unknown_robot", {"kind": "config/ack"})
            return
        async with SessionLocal() as db:
            robot = await db.get(Robot, robot_id)
            robot.applied_config_id = msg.config_id
            robot.applied_layout_version = msg.layout_version
            robot.applied_at = utcnow()
            robot.config_error = None if msg.ok else (msg.error or "robot refused the config")
            if not msg.ok:
                db.add(Event(robot_id=robot_id, type="config_rejected", severity="error",
                             payload={"layout_version": msg.layout_version, "error": robot.config_error}))
            await db.commit()
        if self.ops is not None:
            from .ops import alerts as A
            if msg.ok:
                await self.ops.resolve(A.key(A.CONFIG_REJECTED, robot_id))
            else:
                await self.ops.raise_alert(A.CONFIG_REJECTED, f"Refused layout v{msg.layout_version}: {robot.config_error}",
                                           robot_id=robot_id)
        expected = self.configs.get(robot_id)
        await self.hub.broadcast({
            "type": "config_ack", "robot_id": robot_id, "layout_version": msg.layout_version, "ok": msg.ok,
            "current": expected is not None and expected.config_id == msg.config_id,
        })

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
        # the "no response" alert comes from the alert rules (after 30 s of silence)
        await self.hub.broadcast({"type": "event", "robot_id": robot_id, "event": "offline"})
        await self._push(snap, force=True)
        if self.dispatcher is not None:
            await self.dispatcher.robot_offline(robot_id)

    # ---------------------------------------------------------------- helpers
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
