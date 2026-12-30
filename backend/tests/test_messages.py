from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from fleet_schemas import Telemetry, parse_topic, robot_topic

GOOD = {
    "ts": "2027-01-05T09:12:03.120Z", "seq": 1, "x": 12.5, "y": 4.0, "heading_deg": 90,
    "speed_mps": 1.2, "battery_pct": 67.4, "status": "moving", "task_id": None,
}


def test_valid_telemetry_parses():
    t = Telemetry.model_validate(GOOD)
    assert t.ts == datetime(2027, 1, 5, 9, 12, 3, 120000, tzinfo=timezone.utc)


@pytest.mark.parametrize("field,value", [
    ("battery_pct", 101), ("battery_pct", -1), ("heading_deg", 360),
    ("speed_mps", 9), ("status", "flying"), ("seq", -5),
])
def test_out_of_range_values_are_rejected(field, value):
    with pytest.raises(ValidationError):
        Telemetry.model_validate({**GOOD, field: value})


def test_unknown_fields_are_rejected():
    with pytest.raises(ValidationError):
        Telemetry.model_validate({**GOOD, "teleport": True})


def test_topic_roundtrip():
    t = robot_topic("site01", "AMR-01", "telemetry")
    assert t == "wh/site01/robots/AMR-01/telemetry"
    info = parse_topic(t)
    assert (info.site, info.robot_id, info.kind) == ("site01", "AMR-01", "telemetry")
    assert parse_topic("wh/site01/robots/AMR-01/cmd/ack").kind == "cmd/ack"


@pytest.mark.parametrize("topic", [
    "wh/site01/robots/AMR-01", "x/site01/robots/AMR-01/telemetry",
    "wh/site01/robots/AMR 01/telemetry", "wh/site01/robots/AMR-01/selfdestruct",
])
def test_bad_topics(topic):
    assert parse_topic(topic) is None
