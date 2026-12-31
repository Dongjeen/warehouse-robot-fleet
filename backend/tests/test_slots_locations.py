import pytest

from app.setup.locations import parse_locations_csv, valid_code
from app.setup.slots import default_access_side, default_bays, generate_slots, slot_code


def test_slots_along_a_horizontal_rack_open_to_the_south():
    slots = generate_slots([8, 3.4, 22, 1.2], bays=11, levels=3, access_side="south")
    assert len(slots) == 33
    first = slots[0]
    assert (first.bay, first.level) == (1, 1)
    assert first.access_x == pytest.approx(9.0)  # middle of the first 2 m bay
    assert first.access_y == pytest.approx(4.6 + 0.6)  # 0.6 m in front of the rack face
    assert {s.access_x for s in slots if s.bay == 1} == {9.0}  # all levels share the stop point


def test_slots_on_a_vertical_rack_open_to_the_west():
    slots = generate_slots([10, 0, 1, 6], bays=3, levels=1, access_side="west")
    assert [(s.access_x, s.access_y) for s in slots] == [(9.4, 1.0), (9.4, 3.0), (9.4, 5.0)]


def test_defaults_follow_the_long_side():
    assert default_access_side([0, 0, 10, 1]) == "south"
    assert default_access_side([0, 0, 1, 10]) == "east"
    assert default_bays([0, 0, 22, 1.2]) == 11


def test_slot_code_format():
    assert slot_code("A", 3, 2) == "A-03-02"
    assert valid_code("A-03-02")
    for bad in ("a-03-02", "A-3-2", "AA-03-02", "A-03-02-1", ""):
        assert not valid_code(bad)


def test_csv_import_reports_each_bad_row_and_keeps_the_good_ones():
    text = (
        "location_code,rack,bay,level\n"
        "A-01-01,R-A,1,1\n"
        "a-01-02,R-A,1,2\n"      # lower case is accepted and upper-cased
        "A-1-3,R-A,1,3\n"        # bad format
        "A-01-01,R-A,2,1\n"      # duplicate code
        "A-02-02,R-A,two,2\n"    # bad number
        "\n"
    )
    r = parse_locations_csv(text)
    assert [row.code for row in r.rows] == ["A-01-01", "A-01-02"]
    assert [e["line"] for e in r.errors] == [4, 5, 6]


def test_csv_needs_its_columns():
    r = parse_locations_csv("code,rack\nA-01-01,R-A\n")
    assert r.rows == [] and "missing column" in r.errors[0]["error"]
