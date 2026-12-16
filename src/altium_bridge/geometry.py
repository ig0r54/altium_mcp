"""Planar geometry helpers for PCB clearance checking (all units in mils).

Copper objects are reduced to polygons (tracks become capsules, vias/pads become
polygons). Clearance between two objects is then the minimum polygon-to-polygon
distance, which is 0 when they overlap and negative-safe (clamped to 0) when they
intersect. This is a conservative, dependency-free approximation good enough to
flag routing mistakes; it is not a substitute for Altium's own DRC.
"""

from __future__ import annotations

import math
from typing import Iterable, Sequence

Point = tuple[float, float]
Polygon = list[Point]


def _dist(a: Point, b: Point) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def point_to_segment(p: Point, a: Point, b: Point) -> float:
    """Shortest distance from point ``p`` to segment ``ab``."""
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq == 0.0:
        return _dist(p, a)
    t = ((p[0] - ax) * dx + (p[1] - ay) * dy) / seg_len_sq
    t = max(0.0, min(1.0, t))
    proj = (ax + t * dx, ay + t * dy)
    return _dist(p, proj)


def segment_to_segment(a1: Point, a2: Point, b1: Point, b2: Point) -> float:
    """Shortest distance between two segments."""
    if _segments_intersect(a1, a2, b1, b2):
        return 0.0
    return min(
        point_to_segment(a1, b1, b2),
        point_to_segment(a2, b1, b2),
        point_to_segment(b1, a1, a2),
        point_to_segment(b2, a1, a2),
    )


def _orientation(p: Point, q: Point, r: Point) -> float:
    return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])


def _on_segment(p: Point, q: Point, r: Point) -> bool:
    return (
        min(p[0], r[0]) <= q[0] <= max(p[0], r[0])
        and min(p[1], r[1]) <= q[1] <= max(p[1], r[1])
    )


def _segments_intersect(p1: Point, q1: Point, p2: Point, q2: Point) -> bool:
    o1 = _orientation(p1, q1, p2)
    o2 = _orientation(p1, q1, q2)
    o3 = _orientation(p2, q2, p1)
    o4 = _orientation(p2, q2, q1)
    if (o1 > 0) != (o2 > 0) and (o3 > 0) != (o4 > 0):
        return True
    if o1 == 0 and _on_segment(p1, p2, q1):
        return True
    if o2 == 0 and _on_segment(p1, q2, q1):
        return True
    if o3 == 0 and _on_segment(p2, p1, q2):
        return True
    if o4 == 0 and _on_segment(p2, q1, q2):
        return True
    return False


def point_in_polygon(p: Point, poly: Polygon) -> bool:
    """Ray-casting point-in-polygon test."""
    inside = False
    n = len(poly)
    if n < 3:
        return False
    x, y = p
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi) + xi):
            inside = not inside
        j = i
    return inside


def polygon_to_polygon(a: Polygon, b: Polygon) -> float:
    """Minimum distance between two polygons; 0 when they intersect or nest."""
    if not a or not b:
        return float("inf")
    for p in a:
        if point_in_polygon(p, b):
            return 0.0
    for p in b:
        if point_in_polygon(p, a):
            return 0.0
    best = float("inf")
    for i in range(len(a)):
        a1, a2 = a[i], a[(i + 1) % len(a)]
        for j in range(len(b)):
            b1, b2 = b[j], b[(j + 1) % len(b)]
            d = segment_to_segment(a1, a2, b1, b2)
            if d < best:
                best = d
    return best


def circle_polygon(cx: float, cy: float, radius: float, segments: int = 24) -> Polygon:
    return [
        (cx + radius * math.cos(2 * math.pi * i / segments),
         cy + radius * math.sin(2 * math.pi * i / segments))
        for i in range(segments)
    ]


def capsule_polygon(x1: float, y1: float, x2: float, y2: float, radius: float) -> Polygon:
    """A thick line segment (track) as a polygon: rect body + rounded caps."""
    dx, dy = x2 - x1, y2 - y1
    length = math.hypot(dx, dy)
    if length == 0.0:
        return circle_polygon(x1, y1, radius)
    ux, uy = dx / length, dy / length
    px, py = -uy, ux  # perpendicular
    body = [
        (x1 + px * radius, y1 + py * radius),
        (x2 + px * radius, y2 + py * radius),
        (x2 - px * radius, y2 - py * radius),
        (x1 - px * radius, y1 - py * radius),
    ]
    cap_end = [
        (x2 + radius * math.cos(math.pi * i / 8), y2 + radius * math.sin(math.pi * i / 8))
        for i in range(0, 9)
    ]
    cap_start = [
        (x1 - radius * math.cos(math.pi * i / 8), y1 - radius * math.sin(math.pi * i / 8))
        for i in range(0, 9)
    ]
    return cap_end + [body[1], body[2]] + cap_start + [body[3], body[0]]


def rect_polygon(cx: float, cy: float, w: float, h: float, rotation_deg: float = 0.0) -> Polygon:
    """Axis-aligned or rotated rectangle centered at (cx, cy)."""
    hw, hh = w / 2.0, h / 2.0
    corners = [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]
    if rotation_deg:
        rad = math.radians(rotation_deg)
        cos_r, sin_r = math.cos(rad), math.sin(rad)
        corners = [(x * cos_r - y * sin_r, x * sin_r + y * cos_r) for x, y in corners]
    return [(cx + x, cy + y) for x, y in corners]


def polygon_bbox(poly: Polygon) -> tuple[float, float, float, float]:
    """Return (min_x, min_y, max_x, max_y) for a polygon."""
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def bbox_gap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    """Lower bound on the distance between two axis-aligned boxes.

    Returns 0 when boxes overlap. Since the true object distance is always >=
    this lower bound, a pair can be skipped when this value already exceeds the
    clearance gap.
    """
    dx = max(0.0, max(a[0], b[0]) - min(a[2], b[2]))
    dy = max(0.0, max(a[1], b[1]) - min(a[3], b[3]))
    return math.hypot(dx, dy)
