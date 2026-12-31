from datetime import datetime, timezone

from app.setup.robot_config import RobotSpec, ZoneSpec, build_configs

T = datetime(2027, 1, 5, tzinfo=timezone.utc)
ZONES = [ZoneSpec("CHG", "charger", [0.8, 1, 2.4, 6.2], None), ZoneSpec("R-A", "rack", [8, 3.4, 22, 1.2], None)]


def robot(rid, **kw):
    base = dict(id=rid, max_speed_mps=1.2, payload_kg=100, battery_warn_pct=30, battery_return_pct=20,
                home_charger_key="CHG")
    return RobotSpec(**{**base, **kw})


def configs(robots, version=2, zones=ZONES):
    return build_configs(layout_version=version, published_at=T, width_m=40, height_m=24, grid_size_m=0.5,
                         zones=zones, robots=robots)


def test_robots_sharing_a_charger_get_separate_spots():
    out = configs([robot("AMR-01"), robot("AMR-02"), robot("AMR-03")])
    ys = [out[r].robot.home_pose.y for r in ("AMR-01", "AMR-02", "AMR-03")]
    assert ys == sorted(ys) and len(set(ys)) == 3
    assert all(out[r].robot.home_pose.x == 2.0 for r in out)


def test_config_id_changes_only_when_something_the_robot_uses_changes():
    a = configs([robot("AMR-01")])["AMR-01"]
    assert configs([robot("AMR-01")])["AMR-01"].config_id == a.config_id
    assert configs([robot("AMR-01", max_speed_mps=0.8)])["AMR-01"].config_id != a.config_id
    assert configs([robot("AMR-01")], version=3)["AMR-01"].config_id != a.config_id


def test_unknown_home_charger_falls_back_to_the_first_charger():
    out = configs([robot("AMR-09", home_charger_key="CHG-404")])
    assert out["AMR-09"].robot.home_charger == "CHG"


def test_no_charger_means_no_home_pose():
    out = configs([robot("AMR-01")], zones=[ZONES[1]])
    assert out["AMR-01"].robot.home_pose is None
