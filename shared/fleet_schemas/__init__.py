"""Shared message contract between robots (simulator) and the backend.

Both sides import these models, so the MQTT payload format is defined in one place.
Coordinates are in meters. Origin is the top-left corner of the map, x grows to the
right and y grows downward (same as SVG), heading 0 = +x, 90 = +y.
"""

from .commands import TASK_EVENTS, Command, CommandAck, Stop
from .config import ConfigAck, MapInfo, Pose, RobotConfig, RobotSettings, ZoneWire
from .messages import (
    ROBOT_STATUSES,
    RobotEvent,
    RobotStatus,
    StatusMessage,
    Telemetry,
)
from .topics import TopicInfo, parse_topic, robot_topic

__all__ = [
    "TASK_EVENTS",
    "Command",
    "CommandAck",
    "Stop",
    "ConfigAck",
    "MapInfo",
    "Pose",
    "RobotConfig",
    "RobotSettings",
    "ZoneWire",
    "ROBOT_STATUSES",
    "RobotEvent",
    "RobotStatus",
    "StatusMessage",
    "Telemetry",
    "TopicInfo",
    "parse_topic",
    "robot_topic",
]
