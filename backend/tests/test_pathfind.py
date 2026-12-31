import math

from app.orders.pathfind import Router
from app.setup.validation import LayoutData, ZoneData


def router(*zones, w=20.0, h=10.0):
    return Router(LayoutData(width_m=w, height_m=h, grid_size_m=0.5, zones=list(zones)))


def test_open_floor_is_a_straight_line():
    r = router().route((1.0, 1.0), (15.0, 1.0))
    assert r is not None
    assert r.points == [(1.0, 1.0), (15.0, 1.0)]  # string pulling removes every grid corner
    assert math.isclose(r.length_m, 14.0)


def test_goes_around_a_rack_not_through_it():
    rack = ZoneData("R-A", "rack", "Rack A", rect=[5, 0, 1, 8])  # wall from the top, gap below y=8
    r = router(rack).route((2.0, 2.0), (9.0, 2.0))
    assert r is not None
    assert r.length_m > 14.0  # must drive down past the rack end (y > 8) and back up; straight line is 7 m
    for (x1, y1), (x2, y2) in zip(r.points, r.points[1:]):
        for k in range(21):  # no point of the route is inside the rack
            x, y = x1 + (x2 - x1) * k / 20, y1 + (y2 - y1) * k / 20
            assert not (5 <= x <= 6 and 0 <= y <= 8)


def test_unreachable_goal_gives_none():
    wall = ZoneData("NG-1", "no_go", "Wall", rect=[9, 0, 1, 10])
    assert router(wall).route((2.0, 2.0), (15.0, 2.0)) is None


def test_start_inside_the_clearance_margin_still_routes():
    rack = ZoneData("R-A", "rack", "Rack A", rect=[5, 4, 6, 1])
    # a rack stop point sits close to the rack face; the robot starts there
    r = router(rack).route((8.0, 5.35), (8.0, 9.0))
    assert r is not None and r.points[0] == (8.0, 5.35)


def test_demo_warehouse_routes_are_longer_than_the_straight_line():
    import json, os
    seed = json.load(open(os.path.join(os.path.dirname(__file__), "../../shared/layout/warehouse.json")))
    zones = [ZoneData(z["id"], z["type"], z["name"], rect=z.get("rect")) for z in seed["zones"]]
    r = Router(LayoutData(width_m=40, height_m=24, grid_size_m=0.5, zones=zones))
    # from the charger to a stop point in the aisle between rack B and rack C
    route = r.route((2.0, 4.0), (20.0, 11.2))
    assert route is not None
    assert route.length_m >= math.dist((2.0, 4.0), (20.0, 11.2))
