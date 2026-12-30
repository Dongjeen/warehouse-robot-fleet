"""Shared message contract between robots (simulator) and the backend.

Both sides import these models, so the MQTT payload format is defined in one place.
Coordinates are in meters. Origin is the top-left corner of the map, x grows to the
right and y grows downward (same as SVG), heading 0 = +x, 90 = +y.
"""

from .messages import (
    ROBOT_STATUSES,
    RobotEvent,
    RobotStatus,
    StatusMessage,
    Telemetry,
)
from .topics import TopicInfo, parse_topic, robot_topic

__all__ = [
    "ROBOT_STATUSES",
    "RobotEvent",
    "RobotStatus",
    "StatusMessage",
    "Telemetry",
    "TopicInfo",
    "parse_topic",
    "robot_topic",
]
