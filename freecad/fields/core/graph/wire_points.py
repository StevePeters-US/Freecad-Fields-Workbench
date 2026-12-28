# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Read a 2D wire back into a point list; exact for polygon wires. FreeCAD-free."""

from __future__ import annotations

from typing import Any

_DISCRETIZE_DEFLECTION = 0.01
_LINE_CURVES = ("Line", "LineSegment")


def wire_to_points(wire: Any) -> tuple[list[tuple[float, float]], bool]:
    """Return ``(points, closed)`` for a 2D wire.

    When every edge is a straight line (``type(edge.Curve).__name__`` in ``("Line", "LineSegment")``), the points
    are the wire's ``OrderedVertexes`` in order; otherwise ``wire.discretize(Deflection=0.01)``. When the wire is
    closed and the first point differs from the last, the first is appended. Raises whatever the wire raises; the
    caller logs.
    """
    closed = bool(wire.isClosed())
    edges = list(wire.Edges)
    if edges and all(type(edge.Curve).__name__ in _LINE_CURVES for edge in edges):
        pts = [(v.X, v.Y) for v in wire.OrderedVertexes]
    else:
        pts = [(p.x, p.y) for p in wire.discretize(Deflection=_DISCRETIZE_DEFLECTION)]
    if closed and pts and pts[0] != pts[-1]:
        pts.append(pts[0])
    return pts, closed
