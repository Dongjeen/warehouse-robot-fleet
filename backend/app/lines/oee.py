"""OEE (overall equipment effectiveness) and the line alert rules. Pure functions, unit tested.

    planned production time  = running time + unplanned stop time      (planned stops left out)
    Availability  A = running time / planned production time
    Performance   P = packs made / ideal packs for the running time     (ideal = rated speed x time)
    Quality       Q = good packs / packs made
    OEE           = A x P x Q

The same numbers as lost time, which is what the loss chart shows: availability loss is the
stop time, performance loss is running time minus the time the packs would have taken at the
rated speed (slow running, short hiccups), quality loss is the time spent making rejects.
Time without PLC data is neither running nor stopped; it is reported on its own.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, tzinfo

from .tracker import DOWN, NO_DATA, PLANNED

WINDOWS = ("shift", "1h", "8h", "24h")


@dataclass
class Totals:
    run_s: float = 0.0
    down_s: float = 0.0
    planned_s: float = 0.0
    no_data_s: float = 0.0
    good: int = 0
    rejects: int = 0
    ideal: float = 0.0  # ideal packs for the running time

    @property
    def total(self) -> int:
        return self.good + self.rejects


def _ratio(a: float, b: float) -> float | None:
    return a / b if b > 0 else None


def oee(t: Totals) -> dict:
    planned_production_s = t.run_s + t.down_s
    a = _ratio(t.run_s, planned_production_s)
    p_raw = _ratio(t.total, t.ideal)
    p = min(1.0, p_raw) if p_raw is not None else None  # above 1 = the rated speed is set too low
    q = _ratio(t.good, t.total)
    value = a * p * q if a is not None and p is not None and q is not None else None
    if a is not None and t.run_s == 0:
        value = 0.0  # stopped the whole time: nothing productive
    rate = t.ideal / t.run_s if t.run_s > 0 else 0.0  # ideal packs per second while running
    ideal_time_s = t.total / rate if rate else 0.0
    perf_loss_s = max(0.0, t.run_s - ideal_time_s)
    quality_loss_s = t.rejects / rate if rate else 0.0
    return {
        "oee": value, "availability": a, "performance": p, "performance_raw": p_raw, "quality": q,
        "run_s": round(t.run_s), "down_s": round(t.down_s), "planned_s": round(t.planned_s),
        "no_data_s": round(t.no_data_s), "planned_production_s": round(planned_production_s),
        "good": t.good, "rejects": t.rejects, "total": t.total, "ideal": round(t.ideal, 1),
        "reject_pct": (100.0 * t.rejects / t.total) if t.total else None,
        "losses_s": {
            "availability": round(t.down_s),
            "performance": round(perf_loss_s),
            "quality": round(min(quality_loss_s, max(0.0, t.run_s - perf_loss_s))),
            "productive": round(max(0.0, t.run_s - perf_loss_s - quality_loss_s)),
        },
    }


# ------------------------------------------------------------------ windows
def parse_shift_starts(spec: str) -> list[time]:
    """'06:00,14:00,22:00' -> sorted times. Empty or invalid -> one shift starting at midnight."""
    out = []
    for part in filter(None, (p.strip() for p in spec.split(","))):
        try:
            hh, mm = part.split(":")
            out.append(time(int(hh), int(mm)))
        except ValueError:
            continue
    return sorted(out) or [time(0, 0)]


def shift_start(now: datetime, tz: tzinfo, starts: list[time]) -> datetime:
    """Start of the shift `now` is in, in the plant's time zone (DST-aware via zoneinfo)."""
    local = now.astimezone(tz)
    best: datetime | None = None
    for day in (local.date() - timedelta(days=1), local.date()):
        for st in starts:
            cand = datetime.combine(day, st, tzinfo=tz)
            if cand <= local and (best is None or cand > best):
                best = cand
    assert best is not None
    return best.astimezone(now.tzinfo)


def window_bounds(window: str, now: datetime, tz: tzinfo, starts: list[time]) -> tuple[datetime, datetime]:
    if window == "shift":
        return shift_start(now, tz, starts), now
    hours = {"1h": 1, "8h": 8, "24h": 24}.get(window)
    if hours is None:
        raise ValueError(f"window must be one of {', '.join(WINDOWS)}")
    return now - timedelta(hours=hours), now


def bucket_size(start: datetime, end: datetime) -> timedelta:
    """About 12-24 bars for any window."""
    span = (end - start).total_seconds()
    for minutes in (5, 10, 15, 30, 60):
        if span / (minutes * 60) <= 24:
            return timedelta(minutes=minutes)
    return timedelta(hours=2)


# ------------------------------------------------------------------ stops
@dataclass(frozen=True)
class StopFacts:
    id: int
    category: str
    reason_code: int
    started_at: datetime
    ended_at: datetime | None


def overlap_s(a0: datetime, a1: datetime, b0: datetime, b1: datetime) -> float:
    return max(0.0, (min(a1, b1) - max(a0, b0)).total_seconds())


def stop_seconds(stops: list[StopFacts], start: datetime, end: datetime) -> dict[str, float]:
    """Seconds of each stop category inside [start, end); an open stop lasts until `end`."""
    out = {DOWN: 0.0, PLANNED: 0.0, NO_DATA: 0.0}
    for s in stops:
        out[s.category] = out.get(s.category, 0.0) + overlap_s(s.started_at, s.ended_at or end, start, end)
    return out


def pareto(stops: list[StopFacts], start: datetime, end: datetime, labels: dict[int, str]) -> list[dict]:
    """Unplanned stop time by reason inside the window, longest first."""
    acc: dict[int, dict] = {}
    for s in stops:
        if s.category != DOWN:
            continue
        secs = overlap_s(s.started_at, s.ended_at or end, start, end)
        if secs <= 0:
            continue
        row = acc.setdefault(s.reason_code, {"reason_code": s.reason_code,
                                             "label": labels.get(s.reason_code, str(s.reason_code)),
                                             "seconds": 0.0, "stops": 0})
        row["seconds"] += secs
        row["stops"] += 1
    rows = sorted(acc.values(), key=lambda r: (-r["seconds"], r["reason_code"]))
    total = sum(r["seconds"] for r in rows) or 1.0
    run = 0.0
    for r in rows:
        run += r["seconds"]
        r["seconds"] = round(r["seconds"])
        r["cumulative_pct"] = round(100.0 * run / total, 1)
    return rows


# ------------------------------------------------------------------ alert rules
LINE_DOWN = "line_down"
LINE_NO_DATA = "line_no_data"
LINE_REJECTS = "line_rejects"
LINE_ALERT_KINDS = (LINE_DOWN, LINE_NO_DATA, LINE_REJECTS)


@dataclass(frozen=True)
class LineRules:
    down_after_s: float = 180.0  # an unplanned stop longer than this opens an alert
    silent_after_s: float = 30.0  # no PLC data for this long
    reject_pct: float = 3.0  # reject rate over the recent window that opens an alert
    reject_close_pct: float = 2.0  # ... and the rate it has to fall under to close (hysteresis)
    reject_min_units: int = 100  # don't judge the rate on a handful of packs


@dataclass(frozen=True)
class LineFacts:
    line_id: str
    name: str
    online: bool
    last_seen_at: datetime | None
    open_stop: StopFacts | None
    open_stop_label: str = ""
    recent_good: int = 0  # over the reject window (10 min)
    recent_rejects: int = 0


@dataclass(frozen=True)
class LineAlert:
    kind: str
    line_id: str
    severity: str
    message: str
    detail: dict = field(default_factory=dict)


def _mins(s: float) -> str:
    return f"{int(s // 60)} min" if s >= 60 else f"{int(s)} s"


def evaluate_line(f: LineFacts, now: datetime, rules: LineRules = LineRules(),
                  rejects_open: bool = False) -> list[LineAlert]:
    out: list[LineAlert] = []
    silent = f.last_seen_at is None or (now - f.last_seen_at).total_seconds() >= rules.silent_after_s
    if silent:
        out.append(LineAlert(LINE_NO_DATA, f.line_id, "error",
                             f"{f.name}: no PLC data for {rules.silent_after_s:.0f} s or more",
                             {"line_id": f.line_id, "last_seen_at": f.last_seen_at.isoformat() if f.last_seen_at else None}))
    s = f.open_stop
    if s is not None and s.category == DOWN:
        held = (now - s.started_at).total_seconds()
        if held >= rules.down_after_s:
            out.append(LineAlert(LINE_DOWN, f.line_id, "warning",
                                 f"{f.name} stopped for {_mins(held)}: {f.open_stop_label}",
                                 {"line_id": f.line_id, "stop_id": s.id, "reason_code": s.reason_code}))
    total = f.recent_good + f.recent_rejects
    if total >= rules.reject_min_units:
        pct = 100.0 * f.recent_rejects / total
        if pct >= rules.reject_pct or (rejects_open and pct >= rules.reject_close_pct):
            out.append(LineAlert(LINE_REJECTS, f.line_id, "warning",
                                 f"{f.name}: {pct:.1f}% rejects in the last 10 min",
                                 {"line_id": f.line_id, "reject_pct": round(pct, 2), "rejects": f.recent_rejects,
                                  "total": total}))
    return out
