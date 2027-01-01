"""Packaging lines: PLC tags in, production facts and OEE out.

    MQTT wh/{site}/lines/{id}/tags   -> tracker.step() -> line_state, line_minutes, line_stops
    MQTT wh/{site}/lines/{id}/status -> "offline" (Last Will) closes the open stop, opens "no data"
    every 2 s                        -> silence watchdog + alert rules (oee.evaluate_line)
    REST /api/lines...               -> OEE, stop timeline, Pareto of stop reasons, rejects

The line is only read, never written to: there is no command topic for a line and the broker ACL
gives the gateways nothing to subscribe to. Starting or stopping a machine stays on its own HMI.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import ValidationError
from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from fleet_schemas.demo_credentials import plc_password
from fleet_schemas.plc import DEFECT_KINDS, REASONS, UNKNOWN_REASON, LineStatus, LineTags, parse_line_topic, reason

from .. import audit
from ..db import SessionLocal
from ..models import Event, Line, LineMinute, LineState, LineStop
from ..ops import alerts as A
from . import oee as O
from .tracker import DOWN, NO_DATA, PLANNED, RUNNING, LineSnap, mark_offline, minute_of, step, went_silent

log = logging.getLogger("lines")
LABELS = {code: r.label for code, r in REASONS.items()}
REJECT_WINDOW = timedelta(minutes=10)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class LineError(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


def stop_label(category: str, code: int) -> str:
    if category == NO_DATA:
        return "No PLC data"
    return LABELS.get(code, f"Code {code}")


class Lines:
    def __init__(self, settings, hub, clock=utcnow) -> None:
        self.settings = settings
        self.hub = hub
        self.clock = clock
        self.ops = None  # ops.monitor.Operations, for alerts (set in main.py)
        self.names: dict[str, str] = {}
        self.snaps: dict[str, LineSnap] = {}
        self.open_stops: dict[str, O.StopFacts] = {}
        self._lock = asyncio.Lock()
        self._rejected: dict[tuple[str | None, str], int] = {}
        self._started = clock()
        try:
            self.tz = ZoneInfo(settings.plant_tz)
        except (ZoneInfoNotFoundError, ValueError):
            log.warning("unknown PLANT_TZ %r, using UTC", settings.plant_tz)
            self.tz = timezone.utc
        self.shifts = O.parse_shift_starts(settings.shift_starts)
        self.rules = O.LineRules(down_after_s=settings.line_down_alert_s, silent_after_s=settings.line_silent_alert_s,
                                 reject_pct=settings.line_reject_alert_pct,
                                 reject_close_pct=max(0.0, settings.line_reject_alert_pct - 1.0),
                                 reject_min_units=settings.line_reject_min_units)

    # ------------------------------------------------------------------ start-up
    async def load(self) -> None:
        """Register the demo lines (first start), give their gateways broker passwords, and load
        the last known state and open stops."""
        from ..setup.mqtt_accounts import hash_password, verify_password

        seed = []
        try:
            with open(self.settings.lines_file, encoding="utf-8") as f:
                seed = json.load(f).get("lines", [])
        except FileNotFoundError:
            log.info("no lines file at %s", self.settings.lines_file)
        secret = self.settings.mqtt_demo_plc_secret
        async with SessionLocal() as db:
            for ln in seed:
                await db.execute(insert(Line).values(id=ln["id"], name=ln["name"])
                                 .on_conflict_do_nothing(index_elements=[Line.id]))
            lines = (await db.execute(select(Line))).scalars().all()
            if not secret:
                log.warning("MQTT_DEMO_PLC_SECRET is empty: the PLC gateways can't log in to the broker")
            for line in lines:
                self.names[line.id] = line.name
                if secret:
                    pw = plc_password(secret, line.id)
                    if not (line.mqtt_password_hash and verify_password(pw, line.mqtt_password_hash)):
                        line.mqtt_password_hash = hash_password(pw)
            await db.commit()
            for row in (await db.execute(select(LineState))).scalars().all():
                self.snaps[row.line_id] = LineSnap(
                    line_id=row.line_id, ts=row.ts, seq=row.seq, boot_id=row.boot_id, state=row.state, mode=row.mode,
                    category=row.category, reason_code=row.reason_code, cur_speed_ppm=row.cur_speed_ppm,
                    rated_speed_ppm=row.rated_speed_ppm, processed_count=row.processed_count,
                    defective_count=row.defective_count, defect_counts=dict(row.defect_counts or {}),
                    product=row.product, work_order=row.work_order, last_seen_at=row.last_seen_at, online=row.online)
            for s in (await db.execute(select(LineStop).where(LineStop.ended_at.is_(None)))).scalars().all():
                self.open_stops[s.line_id] = O.StopFacts(s.id, s.category, s.reason_code, s.started_at, None)

    @staticmethod
    async def password_entries(db) -> dict[str, str]:
        rows = (await db.execute(select(Line.id, Line.mqtt_password_hash)
                                 .where(Line.mqtt_password_hash.is_not(None)))).all()
        return {lid: h for lid, h in rows}

    # ------------------------------------------------------------------ MQTT
    async def handle(self, topic: str, payload) -> None:
        info = parse_line_topic(topic)
        if info is None or info.site != self.settings.site_id:
            await self._reject(None, "bad_topic", {"topic": topic[:200]})
            return
        if info.line_id not in self.names:
            await self._reject(info.line_id, "unknown_line", {"kind": info.kind})
            return
        try:
            data = json.loads(payload)
        except (ValueError, TypeError):
            await self._reject(info.line_id, "bad_json", {"kind": info.kind})
            return
        try:
            if info.kind == "tags":
                await self.on_tags(info.line_id, LineTags.model_validate(data))
            elif info.kind == "status":
                msg = LineStatus.model_validate(data)
                if msg.state == "offline":
                    async with self._lock:
                        await self._go_offline(info.line_id, "lwt")
        except ValidationError as exc:
            errors = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()[:5]]
            await self._reject(info.line_id, "invalid_message", {"kind": info.kind, "errors": errors})

    async def on_tags(self, line_id: str, tags: LineTags) -> None:
        async with self._lock:
            now = self.clock()
            prev = self.snaps.get(line_id)
            s = step(prev, line_id, tags, now, max_gap_s=self.settings.line_max_gap_s,
                     max_clock_skew_s=self.settings.line_max_clock_skew_s)
            if s.verdict == "stale":
                return
            if s.verdict != "accept":
                await self._reject(line_id, s.verdict, {"ts": tags.ts.isoformat(), "seq": tags.seq})
                return
            assert s.snap is not None and s.minute is not None
            async with SessionLocal() as db:
                await db.execute(self._upsert_state(s.snap))
                rows: dict[datetime, dict] = {}
                for m, secs in s.run_s.items():
                    rows.setdefault(m, {})["run_s"] = secs
                    rows[m]["ideal"] = s.ideal.get(m, 0.0)
                if s.processed or s.defective:
                    r = rows.setdefault(s.minute, {})
                    r["good"], r["rejects"] = s.good, s.defective
                    for k, n in s.defects.items():
                        r[f"rej_{k}"] = n
                for m, vals in rows.items():
                    await db.execute(self._add_minute(line_id, m, vals))
                if s.counter_reset:
                    db.add(Event(robot_id=None, type="line_counter_reset", severity="info",
                                 payload={"line_id": line_id, "boot_id": tags.boot_id}))
                # stops: coming back from silence ends the "no data" stop
                open_stop = self.open_stops.get(line_id)
                if open_stop is not None and open_stop.category == NO_DATA and (prev is None or not prev.online):
                    await self._close_stop(db, open_stop, tags.ts)
                    open_stop = None
                if s.close_stop_at is not None and open_stop is not None:
                    await self._close_stop(db, open_stop, s.close_stop_at)
                    open_stop = None
                new_stop = None
                if s.open_stop is not None:
                    if open_stop is not None:  # should not happen; never leave two open
                        await self._close_stop(db, open_stop, tags.ts)
                        open_stop = None
                    category, code, start = s.open_stop
                    row = LineStop(line_id=line_id, category=category, reason_code=code,
                                   plc_reason_code=tags.stop_reason or UNKNOWN_REASON, started_at=start,
                                   product=tags.product)
                    db.add(row)
                    await db.flush()
                    new_stop = O.StopFacts(row.id, category, code, start, None)
                await db.commit()
            # memory follows the database only after the commit
            self.snaps[line_id] = s.snap
            if new_stop is not None:
                self.open_stops[line_id] = new_stop
            elif open_stop is None:
                self.open_stops.pop(line_id, None)

    @staticmethod
    async def _close_stop(db, stop: O.StopFacts, at: datetime) -> None:
        await db.execute(update(LineStop).where(LineStop.id == stop.id, LineStop.ended_at.is_(None))
                         .values(ended_at=max(at, stop.started_at)))

    async def _go_offline(self, line_id: str, reason_: str) -> None:
        """Called with the lock held. Ends the open stop at the last data and opens "no data"."""
        snap = self.snaps.get(line_id)
        if snap is None or not snap.online:
            return
        self.snaps[line_id] = off = mark_offline(snap)
        async with SessionLocal() as db:
            await db.execute(self._upsert_state(off))
            stop = self.open_stops.get(line_id)
            if stop is not None:
                await self._close_stop(db, stop, snap.ts)
            row = LineStop(line_id=line_id, category=NO_DATA, reason_code=0, plc_reason_code=0,
                           started_at=snap.ts, product=snap.product)
            db.add(row)
            db.add(Event(robot_id=None, type="line_offline", severity="warning",
                         payload={"line_id": line_id, "reason": reason_}))
            await db.flush()
            await db.commit()
        self.open_stops[line_id] = O.StopFacts(row.id, NO_DATA, 0, snap.ts, None)
        log.info("line %s: no data (%s)", line_id, reason_)

    # ------------------------------------------------------------------ background loop
    async def run(self) -> None:
        while True:
            await asyncio.sleep(self.settings.line_rules_every_s)
            try:
                await self.tick()
            except Exception:
                log.exception("line rules failed")

    async def tick(self) -> None:
        now = self.clock()
        if (now - self._started).total_seconds() >= self.settings.line_offline_after_s:  # start-up grace
            async with self._lock:
                for lid, snap in list(self.snaps.items()):
                    if went_silent(snap, now, self.settings.line_offline_after_s):
                        await self._go_offline(lid, "no_tags")
        await self._alerts(now)

    async def _alerts(self, now: datetime) -> None:
        ops = self.ops
        if ops is None:
            return
        since = minute_of(now - REJECT_WINDOW)
        async with SessionLocal() as db:
            recent = {lid: (g or 0, r or 0) for lid, g, r in (await db.execute(
                select(LineMinute.line_id, func.sum(LineMinute.good), func.sum(LineMinute.rejects))
                .where(LineMinute.minute >= since).group_by(LineMinute.line_id))).all()}
        should: dict[str, A.AlertSpec] = {}
        for lid, name in self.names.items():
            snap = self.snaps.get(lid)
            stop = self.open_stops.get(lid)
            good, rej = recent.get(lid, (0, 0))
            facts = O.LineFacts(line_id=lid, name=name, online=bool(snap and snap.online),
                                last_seen_at=snap.last_seen_at if snap else None, open_stop=stop,
                                open_stop_label=stop_label(stop.category, stop.reason_code) if stop else "",
                                recent_good=int(good), recent_rejects=int(rej))
            if snap is None:
                continue  # never heard of: nothing to say yet (a gateway that never came is in the logs)
            rejects_open = ops.is_open(A.key(O.LINE_REJECTS, lid))
            for a in O.evaluate_line(facts, now, self.rules, rejects_open=rejects_open):
                k = A.key(a.kind, lid)
                should[k] = A.AlertSpec(key=k, kind=a.kind, severity=a.severity, message=a.message[:200],
                                        robot_id=None, order_id=None, detail=a.detail)
        for k in ops.open_keys(O.LINE_ALERT_KINDS):
            if k not in should:
                await ops.resolve(k)
        for k, spec in should.items():
            if not ops.is_open(k):
                await ops.open_condition(spec)

    # ------------------------------------------------------------------ queries
    def window(self, window: str) -> tuple[datetime, datetime]:
        try:
            return O.window_bounds(window, self.clock(), self.tz, self.shifts)
        except ValueError as exc:
            raise LineError(str(exc), 422) from exc

    async def _stops(self, db, line_id: str, start: datetime, end: datetime) -> list[LineStop]:
        q = (select(LineStop).where(LineStop.line_id == line_id, LineStop.started_at < end,
                                    or_(LineStop.ended_at.is_(None), LineStop.ended_at > start))
             .order_by(LineStop.started_at))
        return list((await db.execute(q)).scalars().all())

    async def _minutes(self, db, line_id: str, start: datetime, end: datetime) -> list[LineMinute]:
        q = (select(LineMinute).where(LineMinute.line_id == line_id, LineMinute.minute >= minute_of(start),
                                      LineMinute.minute < end).order_by(LineMinute.minute))
        return list((await db.execute(q)).scalars().all())

    @staticmethod
    def _facts(stops: list[LineStop]) -> list[O.StopFacts]:
        return [O.StopFacts(s.id, s.category, s.reason_code, s.started_at, s.ended_at) for s in stops]

    @staticmethod
    def _totals(minutes: list[LineMinute], facts: list[O.StopFacts], start: datetime, end: datetime) -> O.Totals:
        secs = O.stop_seconds(facts, start, end)
        return O.Totals(run_s=sum(m.run_s for m in minutes), down_s=secs[DOWN], planned_s=secs[PLANNED],
                        no_data_s=secs[NO_DATA], good=sum(m.good for m in minutes),
                        rejects=sum(m.rejects for m in minutes), ideal=sum(m.ideal for m in minutes))

    def _state_wire(self, line_id: str, now: datetime) -> dict:
        snap = self.snaps.get(line_id)
        stop = self.open_stops.get(line_id)
        base = {"line_id": line_id, "name": self.names.get(line_id, line_id)}
        if snap is None:
            return {**base, "online": False, "category": NO_DATA, "state": None, "seen": False}
        category = snap.category if snap.online else NO_DATA
        return {
            **base, "seen": True, "online": snap.online, "state": snap.state, "mode": snap.mode, "category": category,
            "reason_code": snap.reason_code if category in (DOWN, PLANNED) else None,
            "reason_label": stop_label(stop.category, stop.reason_code) if stop and category != RUNNING else None,
            "stop_id": stop.id if stop and category != RUNNING else None,
            "since": (stop.started_at if stop and category != RUNNING else None),
            "cur_speed_ppm": round(snap.cur_speed_ppm, 1) if snap.online else 0.0,
            "rated_speed_ppm": snap.rated_speed_ppm, "product": snap.product, "work_order": snap.work_order,
            "last_seen_at": snap.last_seen_at.isoformat(),
        }

    async def summary(self, window: str) -> dict:
        start, end = self.window(window)
        out = []
        async with SessionLocal() as db:
            for lid in sorted(self.names):
                minutes = await self._minutes(db, lid, start, end)
                stops = await self._stops(db, lid, start, end)
                facts = self._facts(stops)
                state = self._state_wire(lid, end)
                if state.get("since"):
                    state["since"] = state["since"].isoformat()
                out.append({"line": state, "oee": O.oee(self._totals(minutes, facts, start, end)),
                            "unclassified": sum(1 for s in stops if s.category == DOWN and s.reason_code == UNKNOWN_REASON)})
        return {"window": window, "start": start.isoformat(), "end": end.isoformat(), "plant_tz": str(self.tz),
                "lines": out}

    async def detail(self, line_id: str, window: str) -> dict:
        if line_id not in self.names:
            raise LineError("line not found", 404)
        start, end = self.window(window)
        async with SessionLocal() as db:
            minutes = await self._minutes(db, line_id, start, end)
            stops = await self._stops(db, line_id, start, end)
        facts = self._facts(stops)
        state = self._state_wire(line_id, end)
        if state.get("since"):
            state["since"] = state["since"].isoformat()

        size = O.bucket_size(start, end)
        epoch = datetime(2000, 1, 1, tzinfo=timezone.utc)
        first = epoch + ((start - epoch) // size) * size
        buckets = []
        t = first
        while t < end:
            b_end = t + size
            ms = [m for m in minutes if t <= m.minute < b_end]
            lo, hi = max(t, start), min(b_end, end)
            tot = self._totals(ms, facts, lo, hi)
            o = O.oee(tot)
            buckets.append({"start": t.isoformat(), "end": b_end.isoformat(), "good": tot.good, "rejects": tot.rejects,
                            "run_s": round(tot.run_s), "down_s": round(tot.down_s), "planned_s": round(tot.planned_s),
                            "oee": o["oee"], "availability": o["availability"]})
            t = b_end

        defects = {k: sum(getattr(m, f"rej_{k}") for m in minutes) for k in DEFECT_KINDS}
        first_data = min([m.minute for m in minutes] + [max(s.started_at, start) for s in stops], default=None)
        return {
            "window": window, "start": start.isoformat(), "end": end.isoformat(), "plant_tz": str(self.tz),
            "bucket_s": int(size.total_seconds()), "line": state,
            "oee": O.oee(self._totals(minutes, facts, start, end)),
            "buckets": buckets,
            "pareto": O.pareto(facts, start, end, LABELS),
            "defects": defects,
            "data_from": first_data.isoformat() if first_data else None,
            "stops": [self._stop_wire(s, end) for s in reversed(stops)][:200],
        }

    @staticmethod
    def _stop_wire(s: LineStop, now: datetime) -> dict:
        end = s.ended_at or now
        return {"id": s.id, "category": s.category, "reason_code": s.reason_code,
                "label": stop_label(s.category, s.reason_code), "plc_reason_code": s.plc_reason_code,
                "plc_label": stop_label(s.category, s.plc_reason_code) if s.category != NO_DATA else None,
                "started_at": s.started_at.isoformat(), "ended_at": s.ended_at.isoformat() if s.ended_at else None,
                "duration_s": round((end - s.started_at).total_seconds()), "product": s.product,
                "classified_by": s.classified_by, "classified_at": s.classified_at.isoformat() if s.classified_at else None,
                "note": s.note}

    # ------------------------------------------------------------------ operator: stop reasons
    async def classify(self, line_id: str, stop_id: int, code: int, note: str | None, role: str) -> dict:
        """Give a stop its real reason (the PLC said 900 "unknown", or the wrong one).
        Operators may move an unplanned stop to another unplanned reason. Turning a stop into a
        planned one (or back) changes the availability figure, so only an admin may do that."""
        actor = audit.current_actor()
        target = REASONS.get(code)
        if target is None or code == UNKNOWN_REASON:
            raise LineError("unknown reason code", 422)
        async with self._lock:
            async with SessionLocal() as db:
                s = await db.get(LineStop, stop_id, with_for_update=True)
                if s is None or s.line_id != line_id:
                    raise LineError("stop not found", 404)
                if s.category == NO_DATA:
                    raise LineError("a time without PLC data has no reason to give")
                if role != "admin" and (s.category != DOWN or target.category != DOWN):
                    raise LineError("only an admin may mark a stop as planned (or planned as unplanned): "
                                    "it changes the availability figure", 403)
                before = {"category": s.category, "reason_code": s.reason_code}
                s.category, s.reason_code = target.category, code
                s.classified_by, s.classified_at = actor, self.clock()
                s.note = (note or "").strip()[:200] or None
                await audit.record(db, actor, "line.stop_reason", f"line:{line_id}:stop:{stop_id}",
                                   {"from": before, "to": {"category": target.category, "reason_code": code},
                                    "label": target.label, "note": s.note})
                await db.commit()
                wire = self._stop_wire(s, self.clock())
            open_stop = self.open_stops.get(line_id)
            if open_stop is not None and open_stop.id == stop_id:
                self.open_stops[line_id] = O.StopFacts(stop_id, target.category, code, open_stop.started_at, None)
        return wire

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _upsert_state(snap: LineSnap):
        values = dict(line_id=snap.line_id, ts=snap.ts, seq=snap.seq, boot_id=snap.boot_id, state=snap.state,
                      mode=snap.mode, category=snap.category, reason_code=snap.reason_code,
                      cur_speed_ppm=snap.cur_speed_ppm, rated_speed_ppm=snap.rated_speed_ppm,
                      processed_count=snap.processed_count, defective_count=snap.defective_count,
                      defect_counts=snap.defect_counts, product=snap.product, work_order=snap.work_order,
                      last_seen_at=snap.last_seen_at, online=snap.online)
        stmt = insert(LineState).values(**values)
        return stmt.on_conflict_do_update(index_elements=[LineState.line_id],
                                          set_={k: v for k, v in values.items() if k != "line_id"})

    @staticmethod
    def _add_minute(line_id: str, minute: datetime, vals: dict):
        stmt = insert(LineMinute).values(line_id=line_id, minute=minute, **vals)
        t = LineMinute.__table__.c
        return stmt.on_conflict_do_update(index_elements=[LineMinute.line_id, LineMinute.minute],
                                          set_={k: t[k] + stmt.excluded[k] for k in vals})

    async def _reject(self, line_id: str | None, kind: str, detail: dict) -> None:
        key = (line_id, kind)
        n = self._rejected.get(key, 0) + 1
        self._rejected[key] = n
        log.warning("rejected line message line=%s kind=%s detail=%s", line_id, kind, detail)
        if n == 1 or n % 100 == 0:
            async with SessionLocal() as db:
                db.add(Event(robot_id=None, type=f"line_rejected_{kind}", severity="error",
                             payload={"line_id": line_id, **detail, "count": n}))
                await db.commit()


def reasons_wire() -> list[dict]:
    return [{"code": r.code, "label": r.label, "category": r.category, "group": r.group} for r in REASONS.values()]


__all__ = ["Lines", "LineError", "reasons_wire", "reason"]
