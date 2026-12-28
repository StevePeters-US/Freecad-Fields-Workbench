# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""2D planar drawing nodes (Polyline, Arc 2D, Smooth Curve) on the XY plane (Z=0)."""

from __future__ import annotations

from typing import Any

from .. import fld_logger
from ..sdf.sdf2d.drawing_math import arc_from_three_points
from .design_node import QT_TRANSLATE_NOOP
from .design_node import (
    DesignGraphContext,
    DesignGraphError,
    DesignNode,
    SocketDef,
    SocketType,
    register_design_node,
)
from .primitive_nodes import _require_freecad_part


def _parse_point_2d(raw: Any, label: str) -> tuple[float, float]:
    """Validate and convert a single ``[x, y]`` sequence to ``(float, float)``."""
    if isinstance(raw, (str, bytes)) or not isinstance(raw, (list, tuple)) or len(raw) != 2:
        raise DesignGraphError(f"{label} must be a [x, y] pair.")
    try:
        return (float(raw[0]), float(raw[1]))
    except (TypeError, ValueError) as exc:
        fld_logger.debug(f"[DrawingNodes] Invalid {label}: {exc}")
        raise DesignGraphError(f"Invalid {label}: {exc}") from exc


def _parse_points_2d(
    raw_points: Any,
    min_count: int,
    label: str,
) -> list[tuple[float, float]]:
    """Validate a list of ``[x, y]`` pairs with at least ``min_count`` entries."""
    if isinstance(raw_points, (str, bytes)) or not isinstance(raw_points, (list, tuple)):
        raise DesignGraphError(f"{label} points must be a list of [x, y] pairs.")
    if len(raw_points) < min_count:
        raise DesignGraphError(
            f"{label} requires at least {min_count} points, got {len(raw_points)}."
        )
    return [_parse_point_2d(pt, f"{label} point[{idx}]") for idx, pt in enumerate(raw_points)]


@register_design_node
class PolylineNode(DesignNode):
    """Build a 2D open or closed polyline wire (or face when closed and filled) at ``Z=0``."""

    node_type = "polyline"
    title = QT_TRANSLATE_NOOP("PolylineNode", "Polyline")
    category = QT_TRANSLATE_NOOP("PolylineNode", "Drawing")
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {
        "points": [[0.0, 0.0], [50.0, 0.0], [50.0, 30.0]],
        "closed": False,
        "filled": False,
    }

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return ``{"Shape": Part.Face | Part.Wire}`` for the polyline at ``Z=0``."""
        try:
            closed = bool(params["closed"])
            filled = bool(params["filled"])
            raw_points = params["points"]
        except (KeyError, TypeError, ValueError) as exc:
            fld_logger.debug(f"[PolylineNode] Invalid parameters: {exc}")
            raise DesignGraphError(f"Invalid polyline parameters: {exc}") from exc

        min_pts = 3 if closed else 2
        pts = _parse_points_2d(raw_points, min_pts, "Polyline")

        fc, part = _require_freecad_part()
        vecs = [fc.Vector(x, y, 0.0) for x, y in pts]
        if closed and vecs[0] != vecs[-1]:
            vecs.append(vecs[0])
        wire = part.makePolygon(vecs)
        shape = part.Face(wire) if (closed and filled) else wire
        return {"Shape": shape}


@register_design_node
class Arc2DNode(DesignNode):
    """Build a 2D 3-point circular arc wire at ``Z=0``."""

    node_type = "arc_2d"
    title = QT_TRANSLATE_NOOP("Arc2DNode", "Arc 2D")
    category = QT_TRANSLATE_NOOP("Arc2DNode", "Drawing")
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {
        "p1": [0.0, 0.0],
        "p2": [25.0, 15.0],
        "p3": [50.0, 0.0],
    }

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return ``{"Shape": Part.Wire}`` for the 3-point arc at ``Z=0``."""
        try:
            raw_p1 = params["p1"]
            raw_p2 = params["p2"]
            raw_p3 = params["p3"]
        except (KeyError, TypeError, ValueError) as exc:
            fld_logger.debug(f"[Arc2DNode] Invalid parameters: {exc}")
            raise DesignGraphError(f"Invalid arc_2d parameters: {exc}") from exc

        p1 = _parse_point_2d(raw_p1, "Arc2D p1")
        p2 = _parse_point_2d(raw_p2, "Arc2D p2")
        p3 = _parse_point_2d(raw_p3, "Arc2D p3")

        try:
            arc_from_three_points(p1, p2, p3)
        except ValueError as exc:
            fld_logger.debug(f"[Arc2DNode] Degenerate arc points: {exc}")
            raise DesignGraphError(f"Invalid arc_2d geometry: {exc}") from exc

        fc, part = _require_freecad_part()
        v1 = fc.Vector(p1[0], p1[1], 0.0)
        v2 = fc.Vector(p2[0], p2[1], 0.0)
        v3 = fc.Vector(p3[0], p3[1], 0.0)
        wire = part.Wire([part.Arc(v1, v2, v3).toShape()])
        return {"Shape": wire}


@register_design_node
class Curve2DNode(DesignNode):
    """Build a 2D smooth B-Spline curve wire (or face when closed and filled) at ``Z=0``."""

    node_type = "curve_2d"
    title = QT_TRANSLATE_NOOP("Curve2DNode", "Smooth Curve")
    category = QT_TRANSLATE_NOOP("Curve2DNode", "Drawing")
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {
        "points": [[0.0, 0.0], [20.0, 25.0], [50.0, 0.0]],
        "closed": False,
        "filled": False,
    }

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return ``{"Shape": Part.Face | Part.Wire}`` for the smooth curve at ``Z=0``."""
        try:
            closed = bool(params["closed"])
            filled = bool(params["filled"])
            raw_points = params["points"]
        except (KeyError, TypeError, ValueError) as exc:
            fld_logger.debug(f"[Curve2DNode] Invalid parameters: {exc}")
            raise DesignGraphError(f"Invalid curve_2d parameters: {exc}") from exc

        min_pts = 3 if closed else 2
        pts = _parse_points_2d(raw_points, min_pts, "Smooth Curve")

        fc, part = _require_freecad_part()
        vecs = [fc.Vector(x, y, 0.0) for x, y in pts]
        bspline = part.BSplineCurve()
        bspline.interpolate(vecs, PeriodicFlag=closed)
        wire = part.Wire([bspline.toShape()])
        shape = part.Face(wire) if (closed and filled) else wire
        return {"Shape": shape}
