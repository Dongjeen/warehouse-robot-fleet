"""Turns the PLC's tags into production facts. Pure functions, so every rule is unit tested.

For each new tags message `step()` answers four questions:

  1. Is the message usable?  A repeated or re-ordered `seq` from the same PLC boot is stale; a
     timestamp far from the server clock is refused (a PLC with a wrong clock would put its
     production into the wrong hour).
  2. How much time was production time?  The time since the previous message belongs to the
     state the line was in during that time. Running time is split into calendar minutes, with
     the *ideal* output for that time (rated speed x time), which the performance rate needs.
     A gap longer than `max_gap_s` counts as nothing: it is "no data", not "running".
  3. How many packs?  The PLC's counters are cumulative, so the difference between two messages
     is what was made in between: a lost message loses nothing. A new `boot_id` means the PLC
     restarted and its counters began again at 0. The first message ever only sets the baseline.
  4. Did a stop start or end?  A stop is any time the line is not running. It changes when the
     category changes (down / planned) or, while stopped, when the reason changes (an unknown
     stop that becomes a film break is a new stop with its own reason).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from fleet_schemas.plc import DEFECT_KINDS, UNKNOWN_REASON, LineTags, REASONS

RUNNING = "running"
DOWN = "down"  # unplanned stop: counts against availability
PLANNED = "planned"  # planned stop: not part of planned production time
NO_DATA = "no_data"  # the PLC went silent: neither (shown separately)


def classify(tags: LineTags) -> tuple[str, int]:
    """(category, reason code). Producing is running whatever the reason tag still says; any
    other state is a stop with the PLC's stop reason, or 900 (unknown) when it gives none or one
    we don't know."""
    if tags.state == "execute":
        return RUNNING, 0
    r = REASONS.get(tags.stop_reason) if tags.stop_reason else None
    if r is None or r.code == UNKNOWN_REASON:
        return DOWN, UNKNOWN_REASON
    return r.category, r.code


@dataclass
class LineSnap:
    """Latest known state of one line (also stored in line_state)."""

    line_id: str
    ts: datetime  # the PLC's timestamp of the last accepted message
    seq: int
    boot_id: str
    state: str
    mode: str
    category: str
    reason_code: int
    cur_speed_ppm: float
    rated_speed_ppm: float
    processed_count: int
    defective_count: int
    defect_counts: dict[str, int]
    product: str
    work_order: str | None
    last_seen_at: datetime  # server time
    online: bool = True


@dataclass
class Step:
    verdict: str  # accept | stale | clock_skew
    snap: LineSnap | None = None
    run_s: dict[datetime, float] = field(default_factory=dict)  # minute -> running seconds
    ideal: dict[datetime, float] = field(default_factory=dict)  # minute -> ideal packs
    minute: datetime | None = None  # where the counts below go
    processed: int = 0
    defective: int = 0
    defects: dict[str, int] = field(default_factory=dict)
    counter_reset: bool = False
    close_stop_at: datetime | None = None  # end the open stop here
    open_stop: tuple[str, int, datetime] | None = None  # (category, reason, start)

    @property
    def good(self) -> int:
        return max(0, self.processed - self.defective)


def minute_of(ts: datetime) -> datetime:
    return ts.replace(second=0, microsecond=0)


def split_by_minute(start: datetime, end: datetime) -> dict[datetime, float]:
    """Seconds of [start, end) in each calendar minute."""
    out: dict[datetime, float] = {}
    t = start
    while t < end:
        nxt = min(end, minute_of(t) + timedelta(minutes=1))
        out[minute_of(t)] = out.get(minute_of(t), 0.0) + (nxt - t).total_seconds()
        t = nxt
    return out


def _delta(new: int, old: int | None, same_boot: bool) -> tuple[int, bool]:
    """(packs since the previous message, was it a counter reset)."""
    if old is None:
        return 0, False  # first message: only the baseline
    if not same_boot:
        return new, True  # PLC restarted: its counters started again at 0
    if new < old:
        return new, True  # counter went back on the same boot (reset on the HMI, wrap)
    return new - old, False


def step(prev: LineSnap | None, line_id: str, tags: LineTags, now: datetime, *,
         max_gap_s: float = 5.0, max_clock_skew_s: float = 120.0) -> Step:
    if abs((tags.ts - now).total_seconds()) > max_clock_skew_s:
        return Step(verdict="clock_skew")
    same_boot = prev is not None and prev.boot_id == tags.boot_id
    if same_boot and (tags.seq <= prev.seq or tags.ts < prev.ts):
        return Step(verdict="stale")

    category, reason_code = classify(tags)
    snap = LineSnap(
        line_id=line_id, ts=tags.ts, seq=tags.seq, boot_id=tags.boot_id, state=tags.state, mode=tags.mode,
        category=category, reason_code=reason_code, cur_speed_ppm=tags.cur_speed_ppm,
        rated_speed_ppm=tags.rated_speed_ppm, processed_count=tags.processed_count,
        defective_count=tags.defective_count, defect_counts={k: tags.defect_counts.get(k, 0) for k in DEFECT_KINDS},
        product=tags.product, work_order=tags.work_order, last_seen_at=now, online=True,
    )
    out = Step(verdict="accept", snap=snap, minute=minute_of(tags.ts))

    # 2. time since the previous message
    if prev is not None and prev.online:
        gap = (tags.ts - prev.ts).total_seconds()
        if 0 < gap <= max_gap_s and prev.category == RUNNING:
            out.run_s = split_by_minute(prev.ts, tags.ts)
            out.ideal = {m: s * prev.rated_speed_ppm / 60.0 for m, s in out.run_s.items()}

    # 3. counts
    out.processed, r1 = _delta(tags.processed_count, prev.processed_count if prev else None, same_boot)
    out.defective, r2 = _delta(tags.defective_count, prev.defective_count if prev else None, same_boot)
    out.defective = min(out.defective, out.processed)
    for k in DEFECT_KINDS:
        d, _ = _delta(snap.defect_counts[k], prev.defect_counts.get(k, 0) if prev else None, same_boot)
        if d:
            out.defects[k] = d
    out.counter_reset = r1 or r2

    # 4. stops. A line coming back from silence: the caller closes the "no data" stop.
    was_stopped = prev is not None and prev.online and prev.category != RUNNING
    changed = (prev is None or not prev.online or prev.category != category
               or (category != RUNNING and prev.reason_code != reason_code))
    if changed:
        if was_stopped:
            out.close_stop_at = tags.ts
        if category != RUNNING:
            out.open_stop = (category, reason_code, tags.ts)
    return out


def went_silent(snap: LineSnap, now: datetime, offline_after_s: float) -> bool:
    return snap.online and (now - snap.last_seen_at).total_seconds() >= offline_after_s


def mark_offline(snap: LineSnap) -> LineSnap:
    return replace(snap, online=False, cur_speed_ppm=0.0)
