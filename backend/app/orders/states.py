"""Order status rules, in one place. Every status change goes through `check_transition`,
so a late or duplicated message can't move an order backwards (e.g. completed -> assigned)."""

from __future__ import annotations

RECEIVED = "received"  # stored, waiting for a robot
ASSIGNED = "assigned"  # a robot was chosen and the command sent (or accepted)
PICKING = "picking"  # robot is at the rack slot
DELIVERING = "delivering"  # item on board, driving to the drop-off point
COMPLETED = "completed"
REQUEUED = "requeued"  # the robot failed or never answered; waiting for another robot
FAILED = "failed"
CANCELLED = "cancelled"

ORDER_STATUSES = (RECEIVED, ASSIGNED, PICKING, DELIVERING, COMPLETED, REQUEUED, FAILED, CANCELLED)
WAITING = (RECEIVED, REQUEUED)  # the assignment loop looks at these
IN_PROGRESS = (ASSIGNED, PICKING, DELIVERING)
FINAL = (COMPLETED, FAILED, CANCELLED)

_ALLOWED: dict[str, set[str]] = {
    RECEIVED: {ASSIGNED, CANCELLED, FAILED},
    REQUEUED: {ASSIGNED, CANCELLED, FAILED},
    ASSIGNED: {PICKING, REQUEUED, CANCELLED, FAILED},
    PICKING: {DELIVERING, REQUEUED, CANCELLED, FAILED},
    # Once the item is on the robot, a problem can't simply be handed to another robot:
    # someone has to go and look. So delivering -> failed, never -> requeued.
    DELIVERING: {COMPLETED, CANCELLED, FAILED},
    COMPLETED: set(),
    FAILED: set(),
    CANCELLED: set(),
}


class TransitionError(ValueError):
    pass


def can_transition(current: str, new: str) -> bool:
    return new in _ALLOWED.get(current, set())


def check_transition(current: str, new: str) -> None:
    if not can_transition(current, new):
        raise TransitionError(f"order can't go from {current} to {new}")


def after_task_failure(current: str, attempts: int, max_attempts: int) -> str:
    """Where an order goes when its robot fails, refuses or never answers.
    `attempts` already counts this failure."""
    if current == DELIVERING:
        return FAILED
    return FAILED if attempts >= max_attempts else REQUEUED
