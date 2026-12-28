# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Pure-Python 2D geometry and hit-testing math for interactive drawing tools.

This module intentionally has zero FreeCAD or Qt imports so it can be unit-tested
directly in any headless Python environment.
"""

from __future__ import annotations

import math

Point2D = tuple[float, float]

_EPSILON = 1e-9


def distance_2d(p0: Point2D, p1: Point2D) -> float:
    """Return the Euclidean distance between two 2D points."""
    return math.hypot(p1[0] - p0[0], p1[1] - p0[1])


def angle_deg_2d(p0: Point2D, p1: Point2D) -> float:
    """Return the angle in degrees in ``[-180, 180]`` from ``p0`` to ``p1``."""
    return math.degrees(math.atan2(p1[1] - p0[1], p1[0] - p0[0]))


def point_from_polar(origin: Point2D, length: float, angle_deg: float) -> Point2D:
    """Return the 2D point offset from ``origin`` by ``length`` at ``angle_deg``."""
    rad = math.radians(angle_deg)
    return (origin[0] + length * math.cos(rad), origin[1] + length * math.sin(rad))


def is_close_point(p0: Point2D, p1: Point2D, tol: float = 2.0) -> bool:
    """Return ``True`` if ``p0`` and ``p1`` are within ``tol`` distance.

    Raises:
        ValueError: If ``tol < 0``.
    """
    if tol < 0:
        raise ValueError(f"tol must be non-negative, got {tol}")
    return distance_2d(p0, p1) <= tol


def arc_from_three_points(
    p1: Point2D, p2: Point2D, p3: Point2D
) -> tuple[Point2D, float, float, float, bool]:
    """Compute a 2D circular arc passing from ``p1`` through ``p2`` to ``p3``.

    Returns:
        ``((cx, cy), radius, start_deg, end_deg, ccw)`` where ``start_deg`` and
        ``end_deg`` are in ``[-180, 180]`` and ``ccw`` is ``True`` when the arc
        sweeps counter-clockwise from ``p1`` through ``p2`` to ``p3``.

    Raises:
        ValueError: If any two points are coincident (distance < 1e-9) or all
            three points are collinear (``abs(det) < 1e-9``).
    """
    if (
        distance_2d(p1, p2) < _EPSILON
        or distance_2d(p2, p3) < _EPSILON
        or distance_2d(p1, p3) < _EPSILON
    ):
        raise ValueError("Arc points must be distinct (non-coincident)")

    x1, y1 = p1
    x2, y2 = p2
    x3, y3 = p3

    det = (x2 - x1) * (y3 - y1) - (y2 - y1) * (x3 - x1)
    if abs(det) < _EPSILON:
        raise ValueError("Arc points must not be collinear")

    d = 2.0 * det
    s1 = x1 * x1 + y1 * y1
    s2 = x2 * x2 + y2 * y2
    s3 = x3 * x3 + y3 * y3

    cx = (s1 * (y2 - y3) + s2 * (y3 - y1) + s3 * (y1 - y2)) / d
    cy = (s1 * (x3 - x2) + s2 * (x1 - x3) + s3 * (x2 - x1)) / d

    center = (cx, cy)
    radius = distance_2d(center, p1)
    start_deg = angle_deg_2d(center, p1)
    end_deg = angle_deg_2d(center, p3)
    ccw = det > 0.0

    return (center, radius, start_deg, end_deg, ccw)


def sample_arc_points(
    center: Point2D,
    radius: float,
    start_deg: float,
    end_deg: float,
    ccw: bool = True,
    segments: int = 32,
) -> list[Point2D]:
    """Sample ``segments + 1`` points along a circular arc.

    Raises:
        ValueError: If ``radius <= 0`` or ``segments < 2``.
    """
    if radius <= 0:
        raise ValueError(f"radius must be positive, got {radius}")
    if segments < 2:
        raise ValueError(f"segments must be >= 2, got {segments}")

    if ccw:
        sweep = (end_deg - start_deg) % 360.0
        if sweep == 0.0:
            sweep = 360.0
    else:
        sweep = -((start_deg - end_deg) % 360.0)
        if sweep == 0.0:
            sweep = -360.0

    cx, cy = center
    result: list[Point2D] = []
    for i in range(segments + 1):
        angle_rad = math.radians(start_deg + sweep * (i / segments))
        result.append((cx + radius * math.cos(angle_rad), cy + radius * math.sin(angle_rad)))
    return result


def sample_catmull_rom_curve(
    points: list[Point2D],
    closed: bool = False,
    samples_per_segment: int = 16,
) -> list[Point2D]:
    """Sample a uniform Catmull-Rom spline passing through ``points``.

    Raises:
        ValueError: If ``len(points) < 2`` (or ``< 3`` when ``closed=True``)
            or ``samples_per_segment < 1``.
    """
    min_pts = 3 if closed else 2
    if len(points) < min_pts:
        raise ValueError(
            f"At least {min_pts} points required for {'closed' if closed else 'open'} curve, "
            f"got {len(points)}"
        )
    if samples_per_segment < 1:
        raise ValueError(f"samples_per_segment must be >= 1, got {samples_per_segment}")

    n = len(points)
    num_segments = n if closed else n - 1
    sampled: list[Point2D] = []

    for i in range(num_segments):
        if closed:
            p0 = points[(i - 1) % n]
            p1 = points[i]
            p2 = points[(i + 1) % n]
            p3 = points[(i + 2) % n]
        else:
            p0 = points[i - 1] if i > 0 else points[0]
            p1 = points[i]
            p2 = points[i + 1]
            p3 = points[i + 2] if i + 2 < n else points[-1]

        for step in range(samples_per_segment):
            t = step / samples_per_segment
            t2 = t * t
            t3 = t2 * t
            x = 0.5 * (
                (2.0 * p1[0])
                + (-p0[0] + p2[0]) * t
                + (2.0 * p0[0] - 5.0 * p1[0] + 4.0 * p2[0] - p3[0]) * t2
                + (-p0[0] + 3.0 * p1[0] - 3.0 * p2[0] + p3[0]) * t3
            )
            y = 0.5 * (
                (2.0 * p1[1])
                + (-p0[1] + p2[1]) * t
                + (2.0 * p0[1] - 5.0 * p1[1] + 4.0 * p2[1] - p3[1]) * t2
                + (-p0[1] + 3.0 * p1[1] - 3.0 * p2[1] + p3[1]) * t3
            )
            sampled.append((x, y))

    sampled.append((float(points[0][0]), float(points[0][1])) if closed else (float(points[-1][0]), float(points[-1][1])))
    return sampled


def hit_test_vertex(
    points: list[Point2D], cursor: Point2D, radius: float = 3.0
) -> int | None:
    """Return the index of the closest vertex within ``radius``, or ``None``.

    Raises:
        ValueError: If ``radius < 0``.
    """
    if radius < 0:
        raise ValueError(f"radius must be non-negative, got {radius}")

    best_idx: int | None = None
    best_dist = float("inf")
    for idx, pt in enumerate(points):
        dist = distance_2d(pt, cursor)
        if dist <= radius and dist < best_dist:
            best_dist = dist
            best_idx = idx
    return best_idx


def hit_test_segment(
    points: list[Point2D],
    cursor: Point2D,
    radius: float = 2.5,
    closed: bool = False,
) -> tuple[int, Point2D] | None:
    """Return ``(segment_index, projected_xy)`` for the closest segment within ``radius``.

    Returns ``None`` if fewer than 2 points are given or no segment is within ``radius``.

    Raises:
        ValueError: If ``radius < 0``.
    """
    if radius < 0:
        raise ValueError(f"radius must be non-negative, got {radius}")

    n = len(points)
    if n < 2:
        return None

    num_segments = n if (closed and n >= 3) else n - 1
    best_result: tuple[int, Point2D] | None = None
    best_dist = float("inf")

    for i in range(num_segments):
        a = points[i]
        b = points[(i + 1) % n]
        dx = b[0] - a[0]
        dy = b[1] - a[1]
        len_sq = dx * dx + dy * dy
        if len_sq == 0.0:
            proj = (float(a[0]), float(a[1]))
        else:
            t = ((cursor[0] - a[0]) * dx + (cursor[1] - a[1]) * dy) / len_sq
            t = max(0.0, min(1.0, t))
            proj = (a[0] + t * dx, a[1] + t * dy)

        dist = distance_2d(cursor, proj)
        if dist <= radius and dist < best_dist:
            best_dist = dist
            best_result = (i, proj)

    return best_result
