"""Builds the retained `config` message for every robot from the published layout."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime

from fleet_schemas import MapInfo, Pose, RobotConfig, RobotSettings, ZoneWire


@dataclass
class RobotSpec:
    id: str
    max_speed_mps: float
    payload_kg: float
    battery_warn_pct: float
    battery_return_pct: float
    home_charger_key: str | None


@dataclass
class ZoneSpec:
    key: str
    type: str
    rect: list[float] | None
    points: list[list[float]] | None
    heading_deg: float = 0.0


def _charger_poses(zones: list[ZoneSpec], robots: list[RobotSpec]) -> dict[str, tuple[str | None, Pose | None]]:
    """Each robot gets its home charger, or the first charger when none is set. Robots that
    share a charger area are spread out along its long side so they don't park on top of each other."""
    chargers = {z.key: z for z in sorted(zones, key=lambda z: z.key) if z.type == "charger" and z.rect}
    first = next(iter(chargers), None)
    groups: dict[str, list[str]] = {}
    homes: dict[str, str | None] = {}
    for r in sorted(robots, key=lambda r: r.id):
        key = r.home_charger_key if r.home_charger_key in chargers else first
        homes[r.id] = key
        if key:
            groups.setdefault(key, []).append(r.id)
    out: dict[str, tuple[str | None, Pose | None]] = {}
    for rid, key in homes.items():
        if key is None:
            out[rid] = (None, None)
            continue
        x, y, w, h = chargers[key].rect
        members = groups[key]
        k, n = members.index(rid), len(members)
        if w >= h:
            px, py = x + (k + 0.5) * w / n, y + h / 2
        else:
            px, py = x + w / 2, y + (k + 0.5) * h / n
        out[rid] = (key, Pose(x=round(px, 3), y=round(py, 3), heading_deg=chargers[key].heading_deg % 360))
    return out


def build_configs(
    *,
    layout_version: int,
    published_at: datetime,
    width_m: float,
    height_m: float,
    grid_size_m: float,
    zones: list[ZoneSpec],
    robots: list[RobotSpec],
) -> dict[str, RobotConfig]:
    poses = _charger_poses(zones, robots)
    wire_zones = [
        ZoneWire(key=z.key, type=z.type, rect=z.rect, points=z.points) for z in sorted(zones, key=lambda z: z.key)
    ]
    map_info = MapInfo(width_m=width_m, height_m=height_m, grid_size_m=grid_size_m)
    out: dict[str, RobotConfig] = {}
    for r in robots:
        home_key, pose = poses.get(r.id, (None, None))
        settings = RobotSettings(
            max_speed_mps=r.max_speed_mps,
            payload_kg=r.payload_kg,
            battery_warn_pct=r.battery_warn_pct,
            battery_return_pct=r.battery_return_pct,
            home_charger=home_key,
            home_pose=pose,
        )
        body = {
            "layout_version": layout_version,
            "robot": settings.model_dump(mode="json"),
            "map": map_info.model_dump(mode="json"),
            "zones": [z.model_dump(mode="json") for z in wire_zones],
        }
        config_id = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]
        out[r.id] = RobotConfig(config_id=config_id, layout_version=layout_version, published_at=published_at,
                                robot=settings, map=map_info, zones=wire_zones)
    return out
