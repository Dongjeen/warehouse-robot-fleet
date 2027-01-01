from datetime import datetime
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

# "paused": stopped by the backend (fleet pause, operator, maintenance); the job is kept.
RobotStatus = Literal["idle", "moving", "working", "charging", "error", "paused"]
ROBOT_STATUSES: tuple[str, ...] = get_args(RobotStatus)


class _Strict(BaseModel):
    # Unknown fields are rejected so a typo on the robot side shows up as an event
    # instead of being silently ignored.
    model_config = ConfigDict(extra="forbid")


class Telemetry(_Strict):
    """wh/{site}/robots/{robot_id}/telemetry  (QoS 0, every second)"""

    ts: datetime
    seq: int = Field(ge=0)
    x: float
    y: float
    heading_deg: float = Field(ge=0, lt=360)
    speed_mps: float = Field(ge=0, le=5)
    battery_pct: float = Field(ge=0, le=100)
    status: RobotStatus
    task_id: str | None = Field(default=None, max_length=64)


class StatusMessage(_Strict):
    """wh/{site}/robots/{robot_id}/status  (QoS 1, retained, also the LWT)"""

    state: Literal["online", "offline"]
    ts: datetime | None = None


class RobotEvent(_Strict):
    """wh/{site}/robots/{robot_id}/events  (QoS 1)"""

    ts: datetime
    type: str = Field(min_length=1, max_length=64)
    severity: Literal["info", "warning", "error"] = "info"
    detail: dict = Field(default_factory=dict)
