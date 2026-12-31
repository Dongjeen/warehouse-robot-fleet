"""What the order logic needs from the published layout, loaded once per layout version:
the router (A* grid), WMS location code -> stop point, and the drop-off points."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Layout, RackSlot, WmsLocation, Zone
from ..setup.geometry import zone_points
from ..setup.validation import LayoutData, ZoneData
from .pathfind import Point, Router


@dataclass(frozen=True)
class Location:
    code: str
    rack_key: str
    bay: int
    level: int
    stop: Point  # where the robot stops in the aisle


@dataclass
class Site:
    layout_version: int
    width_m: float
    height_m: float
    router: Router
    locations: dict[str, Location]
    dropoffs: dict[str, Point]  # zone key -> centre


def _centre(rect, points) -> Point:
    pts = zone_points(rect, points)
    return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))


async def load_site(db: AsyncSession) -> Site | None:
    layout = (await db.execute(select(Layout).where(Layout.status == "published"))).scalar_one_or_none()
    if layout is None:
        return None
    zones = (await db.execute(select(Zone).where(Zone.layout_id == layout.id))).scalars().all()
    rows = (await db.execute(
        select(WmsLocation.code, Zone.key, RackSlot.bay, RackSlot.level, RackSlot.access_x, RackSlot.access_y)
        .join(RackSlot, RackSlot.id == WmsLocation.rack_slot_id)
        .join(Zone, Zone.id == RackSlot.zone_id)
        .where(WmsLocation.layout_id == layout.id)
    )).all()
    data = LayoutData(width_m=layout.width_m, height_m=layout.height_m, grid_size_m=layout.grid_size_m,
                      zones=[ZoneData(key=z.key, type=z.type, name=z.name, rect=z.rect, points=z.points) for z in zones])
    return Site(
        layout_version=layout.version,
        width_m=layout.width_m,
        height_m=layout.height_m,
        router=Router(data),
        locations={code: Location(code=code, rack_key=rack, bay=bay, level=level, stop=(ax, ay))
                   for code, rack, bay, level, ax, ay in rows},
        dropoffs={z.key: _centre(z.rect, z.points) for z in zones if z.type == "dropoff"},
    )
