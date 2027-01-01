"""Alert and charging rules (pure functions, no database)."""

from datetime import datetime, timedelta, timezone

from app.ops import alerts as A
from app.ops import charging as C
from app.orders.planner import Candidate, availability

NOW = datetime(2027, 1, 5, 9, 0, tzinfo=timezone.utc)


def facts(rid="AMR-01", **kw):
    base = dict(robot_id=rid, online=True, status="idle", battery_pct=80, battery_warn_pct=30,
                battery_return_pct=20, last_seen_at=NOW)
    base.update(kw)
    return A.RobotFacts(**base)


def kinds(found):
    return sorted(a.kind for a in found.values())


# ---------------------------------------------------------------------- alerts
def test_battery_alerts_follow_the_robots_own_levels():
    assert kinds(A.evaluate([facts(battery_pct=31)], [], NOW)) == []
    assert kinds(A.evaluate([facts(battery_pct=29)], [], NOW)) == ["battery_low"]
    # at the return level the stronger alert replaces the weaker one
    assert kinds(A.evaluate([facts(battery_pct=20)], [], NOW)) == ["battery_critical"]
    # a robot on the charger is doing the right thing: no alert
    assert kinds(A.evaluate([facts(battery_pct=10, status="charging")], [], NOW)) == []
    # levels come from the robot's settings, not a fixed 30 %
    assert kinds(A.evaluate([facts(battery_pct=45, battery_warn_pct=50, battery_return_pct=25)], [], NOW)) == ["battery_low"]


def test_battery_alert_closes_only_a_little_above_its_level():
    open_keys = {A.key(A.BATTERY_LOW, "AMR-01")}
    assert kinds(A.evaluate([facts(battery_pct=32)], [], NOW, open_keys=open_keys)) == ["battery_low"]
    assert kinds(A.evaluate([facts(battery_pct=36)], [], NOW, open_keys=open_keys)) == []
    assert kinds(A.evaluate([facts(battery_pct=32)], [], NOW)) == []  # not open before: not opened


def test_no_response_after_30_seconds_but_not_in_maintenance():
    assert kinds(A.evaluate([facts(last_seen_at=NOW - timedelta(seconds=29))], [], NOW)) == []
    assert kinds(A.evaluate([facts(online=False, last_seen_at=NOW - timedelta(seconds=31))], [], NOW)) == ["no_response"]
    silent_in_maintenance = facts(online=False, mode="maintenance", last_seen_at=NOW - timedelta(minutes=5))
    assert kinds(A.evaluate([silent_in_maintenance], [], NOW)) == []


def test_error_state_and_full_chargers():
    assert kinds(A.evaluate([facts(status="error")], [], NOW)) == ["robot_error"]
    assert kinds(A.evaluate([facts(battery_pct=25, waiting_for_charger=True)], [], NOW)) == ["battery_low", "charger_full"]


def task(assigned_s_ago, cost_m=24.0, paused_s=0.0, held_s=None):
    return A.TaskFacts(task_id="T-7", order_id=7, wms_order_id="WMS-7", robot_id="AMR-01",
                       assigned_at=NOW - timedelta(seconds=assigned_s_ago), cost_m=cost_m, max_speed_mps=1.2,
                       paused_s=paused_s, held_since=NOW - timedelta(seconds=held_s) if held_s else None)


def test_task_delay_uses_the_route_and_ignores_paused_time():
    rules = A.Rules()
    expected = A.expected_task_s(24.0, 1.2, rules.dwell_s)  # 20 s driving + 15 s at the stops
    limit = A.delay_limit_s(expected, rules)  # 1.5 x 35 + 30 = 82.5 s
    assert expected == 35 and limit == 82.5
    assert kinds(A.evaluate([], [task(80)], NOW)) == []
    late = A.evaluate([], [task(90)], NOW)
    assert kinds(late) == ["task_delayed"]
    alert = next(iter(late.values()))
    assert alert.order_id == 7 and alert.robot_id == "AMR-01" and "WMS-7" in alert.message
    # 90 s since assignment, but 20 s of it paused (earlier) or held right now: not late
    assert kinds(A.evaluate([], [task(90, paused_s=20)], NOW)) == []
    assert kinds(A.evaluate([], [task(90, held_s=20)], NOW)) == []


def test_diff_opens_new_and_closes_only_condition_alerts():
    should = A.evaluate([facts(battery_pct=25)], [], NOW)
    open_now = {A.key(A.NO_RESPONSE, "AMR-01"): A.NO_RESPONSE, A.key(A.ORDER_FAILED, None, 3): A.ORDER_FAILED}
    to_open, to_close = A.diff(should, open_now)
    assert [a.kind for a in to_open] == ["battery_low"]
    assert to_close == [A.key(A.NO_RESPONSE, "AMR-01")]  # the failed order waits for an acknowledgement


# ---------------------------------------------------------------------- charging
HOMES = {"AMR-01": ("CHG", (2.0, 2.0)), "AMR-02": ("CHG", (2.0, 4.0)), "AMR-03": ("CHG", (2.0, 6.0))}
CHARGERS = {"CHG": [0.8, 1.0, 2.4, 6.2], "CHG-2": [30.0, 20.0, 2.0, 2.0]}
SPOTS = C.spots_from(HOMES, CHARGERS)


def view(rid, x, y, battery=80, **kw):
    base = dict(robot_id=rid, x=x, y=y, status="idle", online=True, battery_pct=battery, battery_warn_pct=30,
                battery_return_pct=20)
    base.update(kw)
    return C.RobotView(**base)


def test_spots_are_the_home_spots_plus_one_spare_per_charger():
    keys = {s.key: s for s in SPOTS}
    assert set(keys) == {"CHG#AMR-01", "CHG#AMR-02", "CHG#AMR-03", "CHG-2#spare"}  # CHG is full of homes
    assert (keys["CHG-2#spare"].x, keys["CHG-2#spare"].y) == (31.0, 21.0)
    roomy = C.spots_from({"AMR-01": ("CHG", (2.0, 2.0))}, {"CHG": [0.8, 1.0, 2.4, 6.2]})
    assert [s.key for s in roomy] == ["CHG#AMR-01", "CHG#spare"]  # room left at the end of the row


def test_low_battery_robot_goes_to_its_own_charger_after_its_job():
    busy = view("AMR-01", 20, 10, battery=25, task_status="delivering")
    assert C.plan([busy], SPOTS).actions == []  # finishes first
    idle = view("AMR-01", 20, 10, battery=25)
    p = C.plan([idle], SPOTS)
    assert p.actions == [C.SendToCharger("AMR-01", next(s for s in SPOTS if s.key == "CHG#AMR-01"))]
    on_the_way = view("AMR-01", 15, 10, battery=25, trip=C.TripView("charge", (2.0, 2.0), "CHG#AMR-01"))
    assert C.plan([on_the_way], SPOTS).actions == []
    home = view("AMR-01", 2.1, 2.0, battery=25)  # already on its spot: the robot charges by itself
    assert C.plan([home], SPOTS).actions == []


def test_empty_battery_gives_the_job_back_unless_the_item_is_on_board():
    before = view("AMR-01", 20, 10, battery=18, task_status="accepted")
    acts = C.plan([before], SPOTS).actions
    assert isinstance(acts[0], C.ReleaseTask) and isinstance(acts[1], C.SendToCharger)
    carrying = view("AMR-01", 20, 10, battery=18, task_status="delivering")
    assert C.plan([carrying], SPOTS).actions == []


def test_held_offline_and_maintenance_robots_are_left_alone():
    for r in (view("AMR-01", 20, 10, battery=10, held=True), view("AMR-01", 20, 10, battery=10, online=False),
              view("AMR-01", 20, 10, battery=10, mode="maintenance")):
        assert C.plan([r], SPOTS).actions == []


def test_taken_home_spot_means_a_spare_one_or_waiting():
    intruder = view("AMR-02", 2.0, 2.0, battery=90, held=True)  # stopped on AMR-01's spot
    low = view("AMR-01", 20, 10, battery=25)
    p = C.plan([intruder, low], SPOTS)
    assert p.actions == [C.SendToCharger("AMR-01", next(s for s in SPOTS if s.key == "CHG-2#spare"))]
    # the spare one is taken too: wait next to the chargers
    squatter = view("AMR-03", 31.0, 21.0, battery=90, held=True)
    p = C.plan([intruder, squatter, low], SPOTS)
    assert p.actions == [C.Park("AMR-01")] and p.waiting == {"AMR-01"}
    parked = view("AMR-01", 4, 3, battery=25, parked=True)
    p = C.plan([intruder, squatter, parked], SPOTS)
    assert p.actions == [] and p.waiting == {"AMR-01"}  # don't send it again
    # the intruder leaves: the parked robot gets its own spot
    p = C.plan([squatter, parked], SPOTS)
    assert p.actions == [C.SendToCharger("AMR-01", next(s for s in SPOTS if s.key == "CHG#AMR-01"))]


def test_emptiest_battery_chooses_first_and_never_takes_another_robots_home():
    spots = C.spots_from({"AMR-01": ("CHG", (2.0, 2.0))}, {"CHG": [0.8, 1.0, 2.4, 6.2]})  # home + spare
    a = view("AMR-01", 2.0, 2.0, battery=80, held=True)  # at home, not leaving
    b = view("AMR-02", 20, 10, battery=28)
    c = view("AMR-03", 20, 12, battery=15)
    p = C.plan([a, b, c], spots)
    assert p.actions == [C.SendToCharger("AMR-03", next(s for s in spots if s.key == "CHG#spare")), C.Park("AMR-02")]


def test_waiting_points_are_next_to_the_chargers_and_away_from_robots():
    cells = [(x + 0.25, y + 0.25) for x in range(0, 10) for y in range(0, 10)]
    pts = C.waiting_points(cells, [[0.8, 1.0, 2.4, 6.2]])
    on_charger = [p for p in pts if 0.8 <= p[0] <= 3.2 and 1.0 <= p[1] <= 7.2]
    assert pts and not on_charger
    assert all(p[0] < 6.3 for p in pts)  # within 3 m of it
    best = C.pick_waiting_point(pts, (9.0, 4.0), others=[(4.25, 4.25)])
    assert best is not None and abs(best[0] - 4.25) + abs(best[1] - 4.25) >= 1.2


# ---------------------------------------------------------------------- planner (phase 6 reasons)
def cand(**kw):
    base = dict(robot_id="AMR-01", x=1, y=1, status="idle", online=True, battery_pct=80, battery_warn_pct=30,
                battery_return_pct=20, home=(1.0, 1.0), layout_ok=True, busy=False)
    base.update(kw)
    return Candidate(**base)


def test_no_orders_for_robots_in_maintenance_paused_or_below_the_warning_level():
    assert availability(cand()) is None
    assert availability(cand(mode="maintenance")) == "in maintenance"
    assert availability(cand(held=True)) == "paused"
    assert availability(cand(status="paused")) == "paused"
    assert "warning level" in availability(cand(battery_pct=25))
    assert availability(cand(battery_pct=25, status="charging")) == "charging"
    assert availability(cand(battery_pct=45, status="charging")) == "charging"  # not enough for more work yet
    assert availability(cand(battery_pct=55, status="charging")) is None  # warning level + 20 %: topped up enough
