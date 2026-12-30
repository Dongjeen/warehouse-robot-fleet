from datetime import datetime, timedelta, timezone

from fleet_schemas import Telemetry

from app.state import Verdict, apply, find_silent, judge

T0 = datetime(2027, 1, 5, 9, 0, 0, tzinfo=timezone.utc)
KNOWN = {"AMR-01", "AMR-02"}


def inside(x, y):
    return 0 <= x <= 40 and 0 <= y <= 24


def tel(seq, ts, x=5.0, y=5.0):
    return Telemetry(ts=ts, seq=seq, x=x, y=y, heading_deg=0, speed_mps=1, battery_pct=50, status="moving")


def test_first_message_is_accepted():
    assert judge(tel(1, T0), "AMR-01", None, KNOWN, inside) is Verdict.ACCEPT


def test_unknown_robot_is_rejected():
    assert judge(tel(1, T0), "AMR-99", None, KNOWN, inside) is Verdict.UNKNOWN_ROBOT


def test_position_outside_map_is_rejected():
    assert judge(tel(1, T0, x=55), "AMR-01", None, KNOWN, inside) is Verdict.OUT_OF_MAP


def test_older_message_is_stale():
    prev = apply(tel(10, T0), "AMR-01", received_at=T0)
    late = tel(9, T0 - timedelta(seconds=1))
    assert judge(late, "AMR-01", prev, KNOWN, inside) is Verdict.STALE


def test_robot_restart_resets_seq_but_is_accepted():
    prev = apply(tel(500, T0), "AMR-01", received_at=T0)
    after_restart = tel(1, T0 + timedelta(seconds=30))
    assert judge(after_restart, "AMR-01", prev, KNOWN, inside) is Verdict.ACCEPT


def test_find_silent_only_returns_online_robots_past_the_limit():
    a = apply(tel(1, T0), "AMR-01", received_at=T0)
    b = apply(tel(1, T0), "AMR-02", received_at=T0 + timedelta(seconds=8))
    c = apply(tel(1, T0), "AMR-03", received_at=T0)
    c.online = False
    now = T0 + timedelta(seconds=12)
    assert find_silent({"AMR-01": a, "AMR-02": b, "AMR-03": c}, now, after_s=10) == ["AMR-01"]


def test_offline_robot_is_reported_as_offline_on_the_wire():
    s = apply(tel(1, T0), "AMR-01", received_at=T0)
    s.online = False
    assert s.to_wire()["status"] == "offline"
