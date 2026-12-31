"""Rack slots: a rack is split into bays along its long side and levels up the height.
Every slot gets an access point: where a robot stops in the aisle in front of it."""

from __future__ import annotations

from dataclasses import dataclass

ACCESS_OFFSET_M = 0.6  # distance from the rack face to the robot's stop point
SIDES = ("north", "south", "east", "west")


@dataclass(frozen=True)
class SlotSpec:
    bay: int
    level: int
    access_x: float
    access_y: float


def default_access_side(rect: list[float]) -> str:
    _, _, w, h = rect
    return "south" if w >= h else "east"


def default_bays(rect: list[float]) -> int:
    _, _, w, h = rect
    return max(1, int(max(w, h) // 2))  # one bay per 2 m of rack


def generate_slots(rect: list[float], bays: int, levels: int, access_side: str) -> list[SlotSpec]:
    """Bays are numbered from the left (north/south racks) or top (east/west racks), from 1.
    All levels of a bay share the same access point."""
    if access_side not in SIDES:
        raise ValueError(f"access_side must be one of {SIDES}")
    if bays < 1 or levels < 1:
        raise ValueError("bays and levels must be at least 1")
    x, y, w, h = rect
    out: list[SlotSpec] = []
    for b in range(bays):
        if access_side in ("north", "south"):
            ax = x + (b + 0.5) * w / bays
            ay = y - ACCESS_OFFSET_M if access_side == "north" else y + h + ACCESS_OFFSET_M
        else:
            ay = y + (b + 0.5) * h / bays
            ax = x + w + ACCESS_OFFSET_M if access_side == "east" else x - ACCESS_OFFSET_M
        for lv in range(levels):
            out.append(SlotSpec(bay=b + 1, level=lv + 1, access_x=round(ax, 3), access_y=round(ay, 3)))
    return out


def slot_code(prefix: str, bay: int, level: int) -> str:
    """WMS code in the format the design uses: A-03-02 = rack A, bay 03, level 02."""
    return f"{prefix}-{bay:02d}-{level:02d}"
