"""A* on the layout's occupancy grid (the same grid the setup screen uses for its
"reachable from a charger" check), so the assignment cost is the distance a robot really
drives around racks and no-go areas, not the straight line.

Pure code, no I/O. Coordinates are meters, origin top-left.
"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass

from ..setup.validation import Grid, LayoutData

Cell = tuple[int, int]
Point = tuple[float, float]

SQRT2 = math.sqrt(2)
# 8 neighbours: (di, dj, cost in cells)
_STEPS = [(1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0),
          (1, 1, SQRT2), (1, -1, SQRT2), (-1, 1, SQRT2), (-1, -1, SQRT2)]


@dataclass(frozen=True)
class Route:
    points: list[Point]  # start, corners..., goal
    length_m: float

    def wire(self) -> list[list[float]]:
        return [[round(x, 2), round(y, 2)] for x, y in self.points]


class Router:
    """Shortest paths on one published layout. Build once per layout version."""

    def __init__(self, data: LayoutData) -> None:
        self.grid = Grid(data)
        self.g = self.grid.g
        self._cache: dict[tuple[Cell, Cell], list[Cell] | None] = {}

    # ------------------------------------------------------------ public
    def route(self, start: Point, goal: Point) -> Route | None:
        """Path from `start` to `goal`, or None when the goal can't be reached."""
        s = self._free_cell_near(start)
        t = self._free_cell_near(goal)
        if s is None or t is None:
            return None
        cells = self._astar(s, t)
        if cells is None:
            return None
        pts = [start] + [self.grid.center(c) for c in cells[1:-1]] + [goal]
        pts = self._smooth(pts)
        return Route(points=pts, length_m=_length(pts))

    def distance(self, start: Point, goal: Point) -> float | None:
        r = self.route(start, goal)
        return None if r is None else r.length_m

    # ------------------------------------------------------------ A*
    def _astar(self, s: Cell, t: Cell) -> list[Cell] | None:
        key = (s, t)
        if key in self._cache:
            return self._cache[key]
        grid = self.grid
        open_heap: list[tuple[float, float, Cell]] = [(_octile(s, t), 0.0, s)]
        g_cost: dict[Cell, float] = {s: 0.0}
        came: dict[Cell, Cell] = {}
        result: list[Cell] | None = None
        while open_heap:
            _, g, cur = heapq.heappop(open_heap)
            if cur == t:
                result = [cur]
                while cur in came:
                    cur = came[cur]
                    result.append(cur)
                result.reverse()
                break
            if g > g_cost.get(cur, math.inf):
                continue  # an older, longer entry for this cell
            i, j = cur
            for di, dj, step in _STEPS:
                n = (i + di, j + dj)
                if not (0 <= n[0] < grid.nx and 0 <= n[1] < grid.ny) or grid.blocked(n):
                    continue
                # no cutting corners: a diagonal step needs both side cells free
                if di and dj and (grid.blocked((i + di, j)) or grid.blocked((i, j + dj))):
                    continue
                ng = g + step
                if ng < g_cost.get(n, math.inf):
                    g_cost[n] = ng
                    came[n] = cur
                    heapq.heappush(open_heap, (ng + _octile(n, t), ng, n))
        if len(self._cache) > 20_000:
            self._cache.clear()
        self._cache[key] = result
        return result

    # ------------------------------------------------------------ helpers
    def _free_cell_near(self, p: Point) -> Cell | None:
        """The cell under `p`, or the nearest free cell (a robot can stand a little inside a
        clearance margin, e.g. right at a rack's stop point)."""
        c = self.grid.cell_of(*p)
        if c is None:
            x = min(max(p[0], 0.0), self.grid.nx * self.g - 1e-6)
            y = min(max(p[1], 0.0), self.grid.ny * self.g - 1e-6)
            c = self.grid.cell_of(x, y)
            if c is None:
                return None
        if not self.grid.blocked(c):
            return c
        for r in range(1, 6):
            ring = [(c[0] + di, c[1] + dj) for di in range(-r, r + 1) for dj in range(-r, r + 1)
                    if max(abs(di), abs(dj)) == r]
            free = [n for n in ring if 0 <= n[0] < self.grid.nx and 0 <= n[1] < self.grid.ny
                    and not self.grid.blocked(n)]
            if free:
                return min(free, key=lambda n: math.dist(self.grid.center(n), p))
        return None

    def _clear(self, a: Point, b: Point) -> bool:
        """True when the straight segment a-b stays out of blocked cells."""
        steps = max(1, int(math.dist(a, b) / (self.g / 4)))
        for k in range(1, steps):
            t = k / steps
            c = self.grid.cell_of(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
            if c is None or self.grid.blocked(c):
                return False
        return True

    def _smooth(self, pts: list[Point]) -> list[Point]:
        """String pulling: from each kept point jump to the farthest point still in a straight
        line of sight. Turns the grid staircase into a few straight legs."""
        if len(pts) <= 2:
            return pts
        out = [pts[0]]
        i = 0
        while i < len(pts) - 1:
            j = len(pts) - 1
            while j > i + 1 and not self._clear(pts[i], pts[j]):
                j -= 1
            out.append(pts[j])
            i = j
        return out


def _octile(a: Cell, b: Cell) -> float:
    dx, dy = abs(a[0] - b[0]), abs(a[1] - b[1])
    return max(dx, dy) + (SQRT2 - 1) * min(dx, dy)


def _length(pts: list[Point]) -> float:
    return sum(math.dist(pts[k], pts[k + 1]) for k in range(len(pts) - 1))
