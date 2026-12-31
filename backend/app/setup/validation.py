"""Step 5 checks. A layout can only be published when no check reports an error.

Works on plain data (no database), so every rule is unit tested."""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

from .geometry import Point, inflate_contains, is_simple_polygon, point_in_polygon, polygons_overlap, zone_points
from .locations import valid_code

ROBOT_CLEARANCE_M = 0.25  # cells closer than this to a rack or no-go area are blocked
MAX_GRID_CELLS = 250_000
BLOCKING = ("rack", "no_go")
STANDING = ("charger", "pickup", "dropoff")  # robots stand inside these


@dataclass
class ZoneData:
    key: str
    type: str
    name: str
    rect: list[float] | None = None
    points: list[list[float]] | None = None

    @property
    def poly(self) -> list[Point]:
        return zone_points(self.rect, self.points)


@dataclass
class SlotData:
    id: int
    rack_key: str
    bay: int
    level: int
    access_x: float
    access_y: float
    code: str | None = None


@dataclass
class LayoutData:
    width_m: float
    height_m: float
    grid_size_m: float
    has_image: bool = False
    meters_per_px: float | None = None
    zones: list[ZoneData] = field(default_factory=list)
    slots: list[SlotData] = field(default_factory=list)
    robot_homes: dict[str, str | None] = field(default_factory=dict)  # robot id -> home charger key


@dataclass
class Check:
    id: str
    title: str
    severity: str  # error | warning
    ok: bool
    detail: str = ""
    items: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"id": self.id, "title": self.title, "severity": self.severity, "ok": self.ok,
                "detail": self.detail, "items": self.items[:20], "more": max(0, len(self.items) - 20)}


def validate(data: LayoutData) -> dict:
    checks = [
        _check_map(data),
        _check_bounds(data),
        _check_shapes(data),
        _check_chargers(data),
        _check_dropoffs(data),
        _check_overlaps(data),
        _check_mapping(data),
        _check_reachable(data),
        _check_robot_homes(data),
    ]
    ok = all(c.ok or c.severity == "warning" for c in checks)
    return {"ok": ok, "checks": [c.to_dict() for c in checks]}


# ---------------------------------------------------------------- checks
def _check_map(d: LayoutData) -> Check:
    c = Check("map", "Map size and scale are set", "error", True)
    if d.width_m <= 0 or d.height_m <= 0 or d.grid_size_m <= 0:
        c.ok, c.detail = False, "Width, height and grid size must be above 0."
    elif d.has_image and not d.meters_per_px:
        c.ok, c.detail = False, "A floor plan is uploaded but its scale is not set (step 1)."
    else:
        c.detail = f"{d.width_m:g} × {d.height_m:g} m, grid {d.grid_size_m:g} m"
    return c


def _check_bounds(d: LayoutData) -> Check:
    c = Check("bounds", "Every zone is inside the map", "error", True)
    for z in d.zones:
        if any(not (-1e-6 <= x <= d.width_m + 1e-6 and -1e-6 <= y <= d.height_m + 1e-6) for x, y in z.poly):
            c.items.append(f"{z.key} ({z.name})")
    c.ok = not c.items
    return c


def _check_shapes(d: LayoutData) -> Check:
    c = Check("shapes", "Shapes are valid", "error", True)
    for z in d.zones:
        if z.rect is not None:
            if z.rect[2] <= 0 or z.rect[3] <= 0:
                c.items.append(f"{z.key}: width and height must be above 0")
        elif not is_simple_polygon(z.poly):
            c.items.append(f"{z.key}: polygon needs 3+ points and edges that don't cross")
    c.ok = not c.items
    return c


def _check_chargers(d: LayoutData) -> Check:
    n = sum(z.type == "charger" for z in d.zones)
    return Check("chargers", "At least one charger", "error", n > 0, f"{n} charger(s)")


def _check_dropoffs(d: LayoutData) -> Check:
    n = sum(z.type == "dropoff" for z in d.zones)
    return Check("dropoffs", "At least one drop-off point", "warning", n > 0,
                 f"{n} drop-off point(s)" + ("" if n else " — orders (phase 4) need one"))


def _check_overlaps(d: LayoutData) -> Check:
    c = Check("overlaps", "Racks, no-go areas and stop points don't overlap", "error", True)
    zs = d.zones
    for i in range(len(zs)):
        for j in range(i + 1, len(zs)):
            a, b = zs[i], zs[j]
            relevant = (a.type in BLOCKING and b.type in BLOCKING) or (
                (a.type in BLOCKING) != (b.type in BLOCKING)  # a stop point touching a blocked area
            )
            if relevant and polygons_overlap(a.poly, b.poly):
                c.items.append(f"{a.key} overlaps {b.key}")
    c.ok = not c.items
    return c


def _check_mapping(d: LayoutData) -> Check:
    c = Check("mapping", "Every rack slot has a WMS location code", "error", True)
    if not d.slots:
        c.detail = "No rack slots yet."
        return c
    unmapped = [s for s in d.slots if not s.code]
    bad = [s for s in d.slots if s.code and not valid_code(s.code)]
    by_rack: dict[str, list[SlotData]] = {}
    for s in unmapped:
        by_rack.setdefault(s.rack_key, []).append(s)
    for rack, missing in by_rack.items():
        if len(missing) <= 3:
            c.items += [f"{rack} bay {s.bay} level {s.level}" for s in missing]
        else:
            c.items.append(f"{rack}: {len(missing)} slots without a code")
    c.items += [f"{s.code}: bad format" for s in bad]
    c.ok = not c.items
    c.detail = f"{len(d.slots) - len(unmapped)} of {len(d.slots)} slots mapped"
    return c


def _check_reachable(d: LayoutData) -> Check:
    c = Check("reachable", "Every slot and stop point can be reached from a charger", "error", True)
    if d.grid_size_m <= 0 or d.width_m <= 0 or d.height_m <= 0:
        c.ok, c.detail = False, "Map size is not set."
        return c
    grid = Grid(d)
    if grid.too_big:
        c.ok, c.detail = False, f"Grid is too fine (over {MAX_GRID_CELLS} cells). Use a larger grid size."
        return c
    starts = [cell for z in d.zones if z.type == "charger" for cell in grid.cells_in(z)]
    if not starts:
        c.ok, c.detail = False, "No free cell inside any charger."
        return c
    seen = grid.flood(starts)

    targets: list[tuple[str, list[tuple[int, int]]]] = []
    for z in d.zones:
        if z.type in ("pickup", "dropoff"):
            targets.append((f"{z.key} ({z.name})", grid.cells_in(z)))
    by_bay: dict[tuple[str, int], SlotData] = {}
    for s in d.slots:
        by_bay.setdefault((s.rack_key, s.bay), s)  # levels of a bay share one stop point
    for (rack, bay), s in sorted(by_bay.items()):
        cell = grid.cell_of(s.access_x, s.access_y)
        targets.append((f"{rack} bay {bay} stop point", [cell] if cell and not grid.blocked(cell) else []))

    c.items = [name for name, cells in targets if not any(cell in seen for cell in cells)]
    c.ok = not c.items
    c.detail = f"{len(targets) - len(c.items)} of {len(targets)} reachable on a {grid.nx}×{grid.ny} grid"
    return c


def _check_robot_homes(d: LayoutData) -> Check:
    c = Check("robot_homes", "Each robot's home charger exists", "warning", True)
    chargers = {z.key for z in d.zones if z.type == "charger"}
    for rid, home in sorted(d.robot_homes.items()):
        if home is None:
            c.items.append(f"{rid}: no home charger (will use the first charger)")
        elif home not in chargers:
            c.items.append(f"{rid}: charger {home} is not in this layout")
    c.ok = not c.items
    return c


# ---------------------------------------------------------------- grid
class Grid:
    """Occupancy grid used for the reachability check (and later for A* in phase 4)."""

    def __init__(self, d: LayoutData) -> None:
        self.g = d.grid_size_m
        self.nx = max(1, math.ceil(d.width_m / self.g))
        self.ny = max(1, math.ceil(d.height_m / self.g))
        self.too_big = self.nx * self.ny > MAX_GRID_CELLS
        self._blocked: set[tuple[int, int]] = set()
        if self.too_big:
            return
        for z in d.zones:
            if z.type not in BLOCKING:
                continue
            poly = z.poly
            x0, y0, x1, y1 = _bbox_cells(poly, self.g, ROBOT_CLEARANCE_M, self.nx, self.ny)
            for i in range(x0, x1 + 1):
                for j in range(y0, y1 + 1):
                    if inflate_contains(self.center((i, j)), poly, ROBOT_CLEARANCE_M):
                        self._blocked.add((i, j))

    def center(self, cell: tuple[int, int]) -> Point:
        return ((cell[0] + 0.5) * self.g, (cell[1] + 0.5) * self.g)

    def cell_of(self, x: float, y: float) -> tuple[int, int] | None:
        i, j = int(x // self.g), int(y // self.g)
        return (i, j) if 0 <= i < self.nx and 0 <= j < self.ny else None

    def blocked(self, cell: tuple[int, int]) -> bool:
        return cell in self._blocked

    def cells_in(self, z: ZoneData) -> list[tuple[int, int]]:
        poly = z.poly
        x0, y0, x1, y1 = _bbox_cells(poly, self.g, 0, self.nx, self.ny)
        out = [(i, j) for i in range(x0, x1 + 1) for j in range(y0, y1 + 1)
               if point_in_polygon(self.center((i, j)), poly) and not self.blocked((i, j))]
        if not out:  # zone smaller than a cell: use the cell under its centre
            cx = sum(p[0] for p in poly) / len(poly)
            cy = sum(p[1] for p in poly) / len(poly)
            cell = self.cell_of(cx, cy)
            if cell and not self.blocked(cell):
                out = [cell]
        return out

    def flood(self, starts: list[tuple[int, int]]) -> set[tuple[int, int]]:
        seen = set(starts)
        queue = deque(starts)
        while queue:
            i, j = queue.popleft()
            for n in ((i + 1, j), (i - 1, j), (i, j + 1), (i, j - 1)):
                if 0 <= n[0] < self.nx and 0 <= n[1] < self.ny and n not in seen and n not in self._blocked:
                    seen.add(n)
                    queue.append(n)
        return seen


def _bbox_cells(poly, g, margin, nx, ny):
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return (max(0, int((min(xs) - margin) // g)), max(0, int((min(ys) - margin) // g)),
            min(nx - 1, int((max(xs) + margin) // g)), min(ny - 1, int((max(ys) + margin) // g)))
