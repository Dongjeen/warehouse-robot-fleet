"""Layout config sent from the backend to each robot, and the robot's answer.

    wh/{site}/robots/{robot_id}/config      backend -> robot, QoS 1, retained
    wh/{site}/robots/{robot_id}/config/ack  robot -> backend, QoS 1

The config is retained, so a robot that starts (or reconnects) after a layout was
published still receives the latest version straight away.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Pose(_Strict):
    x: float
    y: float
    heading_deg: float = Field(default=0, ge=0, lt=360)


class RobotSettings(_Strict):
    max_speed_mps: float = Field(gt=0, le=5)
    payload_kg: float = Field(ge=0, le=5000)
    battery_warn_pct: float = Field(ge=0, le=100)
    battery_return_pct: float = Field(ge=0, le=100)
    home_charger: str | None = None
    home_pose: Pose | None = None  # where the robot parks / charges


class MapInfo(_Strict):
    width_m: float = Field(gt=0)
    height_m: float = Field(gt=0)
    grid_size_m: float = Field(gt=0)


class ZoneWire(_Strict):
    key: str
    type: Literal["rack", "pickup", "dropoff", "charger", "no_go"]
    rect: list[float] | None = None  # [x, y, width, height]
    points: list[list[float]] | None = None  # polygon (no-go zones)


class RobotConfig(_Strict):
    """Everything a robot needs to work in the published layout."""

    config_id: str = Field(min_length=6, max_length=64)  # changes whenever any value below changes
    layout_version: int = Field(ge=1)
    published_at: datetime
    robot: RobotSettings
    map: MapInfo
    zones: list[ZoneWire]


class ConfigAck(_Strict):
    config_id: str = Field(min_length=6, max_length=64)
    layout_version: int = Field(ge=1)
    ts: datetime
    ok: bool = True
    error: str | None = Field(default=None, max_length=200)
