import json
from pathlib import Path

from app.setup.slots import generate_slots, slot_code
from app.setup.validation import LayoutData, SlotData, ZoneData, validate

SEED = json.loads((Path(__file__).parents[2] / "shared/layout/warehouse.json").read_text())


def seed_layout(**changes) -> LayoutData:
    zones = [ZoneData(key=z["id"], type=z["type"], name=z["name"], rect=z["rect"]) for z in SEED["zones"]]
    slots, n = [], 0
    for z in zones:
        if z.type == "rack":
            for s in generate_slots(z.rect, bays=11, levels=3, access_side="south"):
                n += 1
                slots.append(SlotData(id=n, rack_key=z.key, bay=s.bay, level=s.level, access_x=s.access_x,
                                      access_y=s.access_y, code=slot_code(z.key[-1], s.bay, s.level)))
    data = LayoutData(width_m=40, height_m=24, grid_size_m=0.5, zones=zones, slots=slots,
                      robot_homes={"AMR-01": "CHG"})
    for k, v in changes.items():
        setattr(data, k, v)
    return data


def failed(result) -> dict:
    return {c["id"]: c for c in result["checks"] if not c["ok"]}


def test_the_demo_warehouse_passes():
    result = validate(seed_layout())
    assert result["ok"], failed(result)


def test_no_charger_blocks_publishing():
    d = seed_layout()
    d.zones = [z for z in d.zones if z.type != "charger"]
    result = validate(d)
    assert not result["ok"]
    assert {"chargers", "reachable"} <= set(failed(result))


def test_unmapped_slot_blocks_publishing():
    d = seed_layout()
    d.slots[5].code = None
    f = failed(validate(d))
    assert "mapping" in f and f["mapping"]["items"] == ["R-A bay 2 level 3"]


def test_many_unmapped_slots_are_summed_up_per_rack():
    d = seed_layout()
    for s in d.slots:
        if s.rack_key == "R-B":
            s.code = None
    assert failed(validate(d))["mapping"]["items"] == ["R-B: 33 slots without a code"]


def test_no_go_over_a_rack_is_reported():
    d = seed_layout()
    d.zones.append(ZoneData(key="NG-9", type="no_go", name="spill", points=[[10, 3], [12, 3], [11, 6]]))
    f = failed(validate(d))
    assert "R-A overlaps NG-9" in f["overlaps"]["items"]


def test_walled_off_rack_is_unreachable():
    d = seed_layout()
    # a no-go band across the whole map below rack C cuts off rack D and pack station 2
    d.zones.append(ZoneData(key="NG-WALL", type="no_go", name="wall", rect=[0, 15.8, 40, 1]))
    f = failed(validate(d))
    unreachable = f["reachable"]["items"]
    assert "PACK-2 (Pack station 2)" in unreachable
    assert any(item.startswith("R-D bay") for item in unreachable)
    assert not any(item.startswith("R-A bay") for item in unreachable)


def test_zone_outside_the_map():
    d = seed_layout()
    d.zones.append(ZoneData(key="DO-9", type="dropoff", name="outside", rect=[39, 1, 3, 2]))
    assert "bounds" in failed(validate(d))


def test_missing_home_charger_is_only_a_warning():
    d = seed_layout(robot_homes={"AMR-01": "CHG-404"})
    result = validate(d)
    assert result["ok"]
    assert failed(result)["robot_homes"]["severity"] == "warning"


def test_floor_plan_without_scale():
    assert "map" in failed(validate(seed_layout(has_image=True, meters_per_px=None)))
