"""Commands from the backend to one robot, the robot's answer, and task progress.

    wh/{site}/robots/{robot_id}/cmd      backend -> robot, QoS 1 (only the backend may write)
    wh/{site}/robots/{robot_id}/cmd/ack  robot -> backend, QoS 1
    wh/{site}/robots/{robot_id}/events   robot -> backend, QoS 1 (task progress, see TASK_EVENTS)

A command is handled once per `cmd_id`: if the backend sends the same command again
(because the ack got lost), the robot answers with the same ack and does nothing else.
A command whose `expires_at` has passed is refused.

Command types:
    assign_task   do an order: pickup, drop-off, then drive home (phase 4)
    cancel_task   drop the job, drive `route_home` (phase 4)
    go_to         drive `route` without an order: to a charger (purpose "charge": charge until
                  full on arrival) or to a waiting point (purpose "park"); `task_id` is the trip id
    pause         stop where you are, keep the job and the route; report status "paused"
    resume        carry on with whatever was paused
For go_to, pause and resume `task_id` names the trip or the hold (e.g. G-1a2b3c, H-1a2b3c).
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# Route = list of [x, y] points in meters. The first point is where the leg starts.
RoutePoints = list[tuple[float, float]]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Stop(_Strict):
    x: float
    y: float
    location_code: str | None = Field(default=None, max_length=32)  # pickup: WMS code, e.g. A-03-02
    zone: str | None = Field(default=None, max_length=32)  # drop-off zone key, e.g. PACK-1


class Command(_Strict):
    cmd_id: str = Field(min_length=4, max_length=40)
    type: Literal["assign_task", "cancel_task", "go_to", "pause", "resume"]
    task_id: str = Field(min_length=2, max_length=64)
    issued_at: datetime
    expires_at: datetime
    layout_version: int = Field(ge=1)
    # assign_task only
    order_id: str | None = Field(default=None, max_length=64)  # the WMS order id, for logs
    pickup: Stop | None = None
    dropoff: Stop | None = None
    route_to_pickup: RoutePoints | None = None
    route_to_dropoff: RoutePoints | None = None
    # both: where to go afterwards (home charger). For cancel_task it starts at the robot.
    route_home: RoutePoints | None = None
    # go_to only
    route: RoutePoints | None = None
    purpose: Literal["charge", "park"] | None = None
    # pause / resume: why (fleet pause, maintenance, operator), for the robot's log
    reason: str | None = Field(default=None, max_length=120)


class CommandAck(_Strict):
    cmd_id: str = Field(min_length=4, max_length=40)
    task_id: str = Field(min_length=2, max_length=64)
    ts: datetime
    accepted: bool
    reason: str | None = Field(default=None, max_length=120)  # why it was refused: busy, expired, ...


# Task progress events (RobotEvent.type), each with detail={"task_id": ...}
TASK_AT_PICKUP = "task_at_pickup"  # robot stopped in front of the slot and is picking
TASK_PICKED = "task_picked"  # item on board, driving to the drop-off point
TASK_COMPLETED = "task_completed"  # item delivered
TASK_FAILED = "task_failed"  # detail.reason says why
TASK_EVENTS = (TASK_AT_PICKUP, TASK_PICKED, TASK_COMPLETED, TASK_FAILED)

# Trip events (phase 6), detail={"trip_id": ..., "purpose": "charge" | "park"}
TRIP_ARRIVED = "trip_arrived"  # reached the end of a go_to route
