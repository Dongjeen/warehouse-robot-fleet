"""Packaging lines (phase 8): tag handling, OEE and the line alert rules, without a database."""

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from app.lines import oee as O
from app.lines.tracker import DOWN, NO_DATA, PLANNED, RUNNING, classify, split_by_minute, step
from fleet_schemas.demo_credentials import demo_password, plc_password
from fleet_schemas.plc import LineTags, line_topic, parse_line_topic

T0 = datetime(2027, 1, 5, 9, 0, 30, tzinfo=timezone.utc)


def tags(dt_s: float = 0, seq: int = 1, state: str = "execute", reason: int = 0, processed: int = 0,
         defective: int = 0, boot: str = "b1", defects: dict | None = None, rated: float = 120) -> LineTags:
    return LineTags(ts=T0 + timedelta(seconds=dt_s), seq=seq, boot_id=boot, state=state, stop_reason=reason,
                    cur_speed_ppm=110 if state == "execute" else 0, rated_speed_ppm=rated,
                    processed_count=processed, defective_count=defective, defect_counts=defects or {},
                    product="SUP-250G-ZIP", work_order="WO-1")


def run(msgs):
    """Feed messages in order; returns every Step."""
    prev, out = None, []
    for m in msgs:
        s = step(prev, "PKG-L1", m, m.ts)
        out.append(s)
        if s.verdict == "accept":
            prev = s.snap
    return out


# ------------------------------------------------------------------ classification
@pytest.mark.parametrize("state,reason,expected", [
    ("execute", 0, (RUNNING, 0)),
    ("execute", 101, (RUNNING, 0)),  # producing again, even if the reason tag lags behind
    ("aborted", 101, (DOWN, 101)),
    ("suspended", 201, (DOWN, 201)),
    ("stopped", 301, (DOWN, 301)),  # changeover is an availability loss, not planned
    ("idle", 401, (PLANNED, 401)),
    ("stopped", 0, (DOWN, 900)),  # no reason -> unknown, someone has to classify it
    ("held", 555, (DOWN, 900)),  # a code we don't know
])
def test_classify(state, reason, expected):
    assert classify(tags(state=state, reason=reason)) == expected


# ------------------------------------------------------------------ time and counts
def test_first_message_only_sets_the_baseline():
    s = run([tags(processed=5000, defective=40)])[0]
    assert s.verdict == "accept" and s.processed == 0 and s.defective == 0 and s.run_s == {}


def test_running_time_is_split_by_minute_with_ideal_output():
    s = run([tags(0, 1, processed=100), tags(2, 2, processed=104)])[1]
    minute = T0.replace(second=0)
    assert s.run_s == {minute: 2.0}
    assert s.ideal == {minute: pytest.approx(4.0)}  # 120 packs/min x 2 s
    assert s.processed == 4 and s.good == 4
    across = split_by_minute(T0.replace(second=59), T0.replace(second=59) + timedelta(seconds=2))
    assert list(across.values()) == [1.0, 1.0]


def test_a_long_gap_is_no_data_not_running():
    s = run([tags(0, 1), tags(30, 2, processed=60)])[1]
    assert s.run_s == {} and s.processed == 60  # the counters still tell what was made


def test_time_belongs_to_the_state_before_the_message():
    steps = run([tags(0, 1, state="held", reason=103), tags(1, 2, state="execute"), tags(2, 3)])
    assert steps[1].run_s == {}  # 0..1 s the line was held
    assert sum(steps[2].run_s.values()) == 1.0


def test_counter_reset_and_plc_restart():
    steps = run([tags(0, 1, processed=1000), tags(1, 2, processed=3),  # reset on the same boot
                 tags(2, 1, processed=10, boot="b2")])  # new boot, seq starts again
    assert steps[1].processed == 3 and steps[1].counter_reset
    assert steps[2].verdict == "accept" and steps[2].processed == 10 and steps[2].counter_reset


def test_defects_by_kind_and_never_more_rejects_than_packs():
    steps = run([tags(0, 1, processed=100, defective=1, defects={"seal": 1}),
                 tags(1, 2, processed=103, defective=3, defects={"seal": 2, "print": 1})])
    assert steps[1].defective == 2 and steps[1].good == 1 and steps[1].defects == {"seal": 1, "print": 1}
    weird = run([tags(0, 1, processed=10, defective=0), tags(1, 2, processed=11, defective=5)])[1]
    assert weird.defective == 1 and weird.good == 0


def test_stale_and_skewed_messages():
    steps = run([tags(0, 5), tags(1, 5), tags(2, 4)])
    assert [s.verdict for s in steps] == ["accept", "stale", "stale"]
    far = step(None, "PKG-L1", tags(0), T0 + timedelta(minutes=10))
    assert far.verdict == "clock_skew"


def test_stops_open_change_reason_and_close():
    steps = run([tags(0, 1), tags(1, 2, state="stopped"), tags(2, 3, state="stopped"),
                 tags(3, 4, state="aborted", reason=101), tags(4, 5)])
    assert steps[1].open_stop == (DOWN, 900, T0 + timedelta(seconds=1)) and steps[1].close_stop_at is None
    assert steps[2].open_stop is None and steps[2].close_stop_at is None  # same stop goes on
    assert steps[3].close_stop_at == T0 + timedelta(seconds=3) and steps[3].open_stop[:2] == (DOWN, 101)
    assert steps[4].close_stop_at == T0 + timedelta(seconds=4) and steps[4].open_stop is None


def test_first_message_of_a_stopped_line_opens_a_stop():
    s = run([tags(state="idle", reason=401)])[0]
    assert s.open_stop[:2] == (PLANNED, 401)


# ------------------------------------------------------------------ OEE
def test_oee_math():
    t = O.Totals(run_s=3000, down_s=600, planned_s=300, good=5300, rejects=100, ideal=6000)
    r = O.oee(t)
    assert r["availability"] == pytest.approx(3000 / 3600)
    assert r["performance"] == pytest.approx(0.9)
    assert r["quality"] == pytest.approx(5300 / 5400)
    assert r["oee"] == pytest.approx(3000 / 3600 * 0.9 * 5300 / 5400)
    assert r["planned_production_s"] == 3600 and r["planned_s"] == 300  # planned stops left out
    losses = r["losses_s"]  # 2 packs/s ideal: 5400 packs = 2700 s; 100 rejects = 50 s
    assert losses == {"availability": 600, "performance": 300, "quality": 50, "productive": 2650}


def test_oee_edge_cases():
    assert O.oee(O.Totals())["oee"] is None  # no data at all
    stopped = O.oee(O.Totals(down_s=900))
    assert stopped["oee"] == 0.0 and stopped["availability"] == 0.0
    fast = O.oee(O.Totals(run_s=60, good=130, ideal=120))
    assert fast["performance"] == 1.0 and fast["performance_raw"] > 1  # rated speed set too low
    only_planned = O.oee(O.Totals(planned_s=600))
    assert only_planned["availability"] is None


def test_shift_start_in_the_plant_time_zone():
    seoul = ZoneInfo("Asia/Seoul")
    starts = O.parse_shift_starts("06:00,14:00,22:00")
    # 2027-01-05 09:00 UTC = 18:00 in Seoul -> the 14:00 shift (05:00 UTC)
    assert O.shift_start(datetime(2027, 1, 5, 9, tzinfo=timezone.utc), seoul, starts) == \
        datetime(2027, 1, 5, 5, tzinfo=timezone.utc)
    # 02:00 in Seoul -> the night shift that started 22:00 the day before
    assert O.shift_start(datetime(2027, 1, 4, 17, tzinfo=timezone.utc), seoul, starts) == \
        datetime(2027, 1, 4, 13, tzinfo=timezone.utc)
    assert O.parse_shift_starts("nonsense") == [time(0, 0)]
    with pytest.raises(ValueError):
        O.window_bounds("2w", T0, timezone.utc, starts)
    assert O.window_bounds("8h", T0, timezone.utc, starts) == (T0 - timedelta(hours=8), T0)
    assert O.bucket_size(T0 - timedelta(hours=1), T0) == timedelta(minutes=5)
    assert O.bucket_size(T0 - timedelta(hours=8), T0) == timedelta(minutes=30)


def test_stop_seconds_and_pareto():
    start, end = T0, T0 + timedelta(hours=1)
    stops = [
        O.StopFacts(1, DOWN, 101, start - timedelta(minutes=5), start + timedelta(minutes=5)),  # clipped to 5 min
        O.StopFacts(2, DOWN, 103, start + timedelta(minutes=10), start + timedelta(minutes=11)),
        O.StopFacts(3, DOWN, 103, start + timedelta(minutes=20), start + timedelta(minutes=22)),
        O.StopFacts(4, PLANNED, 401, start + timedelta(minutes=30), start + timedelta(minutes=40)),
        O.StopFacts(5, NO_DATA, 0, start + timedelta(minutes=50), None),  # open: until the end
    ]
    secs = O.stop_seconds(stops, start, end)
    assert secs == {DOWN: 480.0, PLANNED: 600.0, NO_DATA: 600.0}
    p = O.pareto(stops, start, end, {101: "Film break", 103: "Cutter jam"})
    assert [(r["reason_code"], r["seconds"], r["stops"]) for r in p] == [(101, 300, 1), (103, 180, 2)]
    assert p[-1]["cumulative_pct"] == 100.0


# ------------------------------------------------------------------ alerts
def facts(**kw) -> O.LineFacts:
    base = dict(line_id="PKG-L1", name="Line 1", online=True, last_seen_at=T0, open_stop=None)
    return O.LineFacts(**{**base, **kw})


def kinds(alerts):
    return sorted(a.kind for a in alerts)


def test_line_alert_rules():
    down = O.StopFacts(7, DOWN, 101, T0 - timedelta(minutes=4), None)
    assert kinds(O.evaluate_line(facts(open_stop=down, open_stop_label="Film break"), T0)) == [O.LINE_DOWN]
    short = O.StopFacts(7, DOWN, 101, T0 - timedelta(minutes=2), None)
    assert O.evaluate_line(facts(open_stop=short), T0) == []
    brk = O.StopFacts(8, PLANNED, 401, T0 - timedelta(minutes=14), None)
    assert O.evaluate_line(facts(open_stop=brk), T0) == []  # a break is not a problem
    silent = facts(last_seen_at=T0 - timedelta(seconds=31), online=False)
    assert kinds(O.evaluate_line(silent, T0)) == [O.LINE_NO_DATA]


def test_reject_alert_needs_enough_packs_and_has_hysteresis():
    assert O.evaluate_line(facts(recent_good=40, recent_rejects=5), T0) == []  # too few packs to judge
    assert kinds(O.evaluate_line(facts(recent_good=960, recent_rejects=40), T0)) == [O.LINE_REJECTS]  # 4 %
    calmer = facts(recent_good=975, recent_rejects=25)  # 2.5 %: stays open, doesn't open
    assert kinds(O.evaluate_line(calmer, T0, rejects_open=True)) == [O.LINE_REJECTS]
    assert O.evaluate_line(calmer, T0, rejects_open=False) == []


# ------------------------------------------------------------------ contract
def test_topics_and_message_contract():
    assert line_topic("site01", "PKG-L1", "tags") == "wh/site01/lines/PKG-L1/tags"
    assert parse_line_topic("wh/site01/lines/PKG-L1/tags").line_id == "PKG-L1"
    assert parse_line_topic("wh/site01/lines/AMR-01/tags") is None  # not a line id
    assert parse_line_topic("wh/site01/lines/PKG-L1/cmd") is None  # lines have no command topic
    with pytest.raises(ValidationError):
        LineTags.model_validate({**tags().model_dump(mode="json"), "defect_counts": {"smell": 1}})
    with pytest.raises(ValidationError):
        LineTags.model_validate({**tags().model_dump(mode="json"), "extra": 1})


def test_gateway_passwords_are_separate_from_robot_passwords():
    assert plc_password("s", "PKG-L1") != plc_password("s", "PKG-L2")
    assert plc_password("s", "PKG-L1") != demo_password("s", "PKG-L1")
