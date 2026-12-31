from app.orders.pathfind import Router
from app.orders.planner import Candidate, Job, availability, choose, nearest
from app.setup.validation import LayoutData, ZoneData

RACK = ZoneData("R-A", "rack", "Rack A", rect=[5, 0, 1, 8])  # wall from the top, gap below y=8
ROUTER = Router(LayoutData(width_m=20, height_m=10, grid_size_m=0.5, zones=[RACK]))


def robot(rid, x, y, **kw):
    base = dict(robot_id=rid, x=x, y=y, status="idle", online=True, battery_pct=80, battery_warn_pct=30,
                battery_return_pct=20, home=(1.0, 9.0), layout_ok=True, busy=False)
    base.update(kw)
    return Candidate(**base)


def test_path_distance_beats_straight_line():
    job = Job(order_id=1, pickup=(4.0, 2.0), dropoff=(4.0, 9.0))
    behind_rack = robot("AMR-01", 7.0, 2.0)  # 3 m away in a straight line, but the rack is in between
    far_same_side = robot("AMR-02", 1.0, 5.0)  # ~4.2 m straight line, open floor
    d = choose(job, [behind_rack, far_same_side], ROUTER, battery_pct_per_m=0.1)
    assert d.best.robot_id == "AMR-02"
    costs = {o.robot_id: o.cost_m for o in d.options}
    assert costs["AMR-01"] > costs["AMR-02"]


def test_unavailable_robots_are_skipped_with_a_reason():
    job = Job(order_id=1, pickup=(2.0, 2.0), dropoff=(2.0, 9.0))
    d = choose(job, [
        robot("A", 1, 1, online=False),
        robot("B", 1, 1, busy=True),
        robot("C", 1, 1, layout_ok=False),
        robot("D", 1, 1, battery_pct=19),
        robot("E", 1, 1, status="charging", battery_pct=25),
        robot("F", 1, 1, status="charging", battery_pct=55),  # topping up, but has enough charge
    ], ROUTER, battery_pct_per_m=0.1)
    assert d.best.robot_id == "F"
    assert set(d.skipped) == {"A", "B", "C", "D", "E"}


def test_battery_must_last_for_the_whole_trip_and_the_way_home():
    job = Job(order_id=1, pickup=(18.0, 1.0), dropoff=(18.0, 9.0))
    low = robot("AMR-01", 17.0, 1.0, battery_pct=22)  # close, but would end below 20 %
    ok = robot("AMR-02", 1.0, 9.0, battery_pct=90)
    d = choose(job, [low, ok], ROUTER, battery_pct_per_m=0.1)
    assert d.best.robot_id == "AMR-02"
    assert "battery" in d.skipped["AMR-01"]


def test_excluded_robot_is_not_chosen_again():
    job = Job(order_id=1, pickup=(2.0, 2.0), dropoff=(2.0, 9.0))
    d = choose(job, [robot("AMR-01", 2, 3), robot("AMR-02", 1, 9)], ROUTER, 0.1, exclude={"AMR-01"})
    assert d.best.robot_id == "AMR-02"


def test_ties_go_to_the_first_robot_id():
    job = Job(order_id=1, pickup=(2.0, 2.0), dropoff=(2.0, 9.0))
    d = choose(job, [robot("AMR-02", 3, 2), robot("AMR-01", 3, 2)], ROUTER, 0.1)
    assert d.best.robot_id == "AMR-01"


def test_availability_and_nearest():
    assert availability(robot("A", 0, 0)) is None
    assert availability(robot("A", 0, 0, status="error")) == "error state"
    assert nearest(ROUTER, (7.0, 2.0), {"FAR": (1.0, 1.0), "NEAR": (9.0, 2.0)})[0] == "NEAR"
