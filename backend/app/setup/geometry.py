"""Small 2D geometry helpers in meters. Rect = [x, y, w, h], polygon = [[x, y], ...]."""

from __future__ import annotations

from collections.abc import Sequence

Point = tuple[float, float]
EPS = 1e-9


def rect_points(rect: Sequence[float]) -> list[Point]:
    x, y, w, h = rect
    return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]


def zone_points(rect: Sequence[float] | None, points: Sequence[Sequence[float]] | None) -> list[Point]:
    if rect is not None:
        return rect_points(rect)
    return [(float(p[0]), float(p[1])) for p in points or []]


def bbox(pts: Sequence[Point]) -> tuple[float, float, float, float]:
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def point_in_polygon(p: Point, poly: Sequence[Point]) -> bool:
    """Ray casting. Points exactly on an edge count as outside (touching is allowed)."""
    x, y = p
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if _on_segment(p, (x1, y1), (x2, y2)):
            return False
        if (y1 > y) != (y2 > y):
            xi = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < xi:
                inside = not inside
    return inside


def _cross(o: Point, a: Point, b: Point) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _on_segment(p: Point, a: Point, b: Point) -> bool:
    if abs(_cross(a, b, p)) > EPS:
        return False
    return min(a[0], b[0]) - EPS <= p[0] <= max(a[0], b[0]) + EPS and min(a[1], b[1]) - EPS <= p[1] <= max(a[1], b[1]) + EPS


def segments_cross(a: Point, b: Point, c: Point, d: Point) -> bool:
    """True when the two segments cross at a single interior point (not just touch)."""
    d1, d2 = _cross(c, d, a), _cross(c, d, b)
    d3, d4 = _cross(a, b, c), _cross(a, b, d)
    return ((d1 > EPS and d2 < -EPS) or (d1 < -EPS and d2 > EPS)) and (
        (d3 > EPS and d4 < -EPS) or (d3 < -EPS and d4 > EPS)
    )


def polygons_overlap(p: Sequence[Point], q: Sequence[Point]) -> bool:
    """True when the interiors of two simple polygons overlap. Shared edges don't count."""
    ax0, ay0, ax1, ay1 = bbox(p)
    bx0, by0, bx1, by1 = bbox(q)
    if ax1 <= bx0 + EPS or bx1 <= ax0 + EPS or ay1 <= by0 + EPS or by1 <= ay0 + EPS:
        return False
    for i in range(len(p)):
        for j in range(len(q)):
            if segments_cross(p[i], p[(i + 1) % len(p)], q[j], q[(j + 1) % len(q)]):
                return True
    # no crossing edges: either one is inside the other, or they are apart / identical
    if any(point_in_polygon(v, q) for v in p) or any(point_in_polygon(v, p) for v in q):
        return True
    # identical or edge-aligned shapes: test the centre of one inside the other
    return point_in_polygon(_centroid(p), q) or point_in_polygon(_centroid(q), p)


def _centroid(pts: Sequence[Point]) -> Point:
    return sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)


def is_simple_polygon(pts: Sequence[Point]) -> bool:
    """At least 3 points, non-zero area and no edges crossing each other."""
    n = len(pts)
    if n < 3 or abs(polygon_area(pts)) < 1e-6:
        return False
    for i in range(n):
        for j in range(i + 1, n):
            if abs(i - j) <= 1 or (i == 0 and j == n - 1):
                continue  # neighbouring edges share a point
            if segments_cross(pts[i], pts[(i + 1) % n], pts[j], pts[(j + 1) % n]):
                return False
    return True


def polygon_area(pts: Sequence[Point]) -> float:
    s = 0.0
    for i in range(len(pts)):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % len(pts)]
        s += x1 * y2 - x2 * y1
    return s / 2


def inflate_contains(p: Point, poly: Sequence[Point], margin: float) -> bool:
    """Point inside the polygon, or closer than `margin` to one of its edges."""
    if point_in_polygon(p, poly):
        return True
    return any(_dist_to_segment(p, poly[i], poly[(i + 1) % len(poly)]) < margin for i in range(len(poly)))


def _dist_to_segment(p: Point, a: Point, b: Point) -> float:
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L2))
    cx, cy = ax + t * dx, ay + t * dy
    return ((p[0] - cx) ** 2 + (p[1] - cy) ** 2) ** 0.5
