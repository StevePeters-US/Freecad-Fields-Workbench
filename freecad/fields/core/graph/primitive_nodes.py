# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""2D planar primitive nodes (Rectangle, Circle) on the XY plane (Z=0)."""

from __future__ import annotations

import math
import sys
from typing import Any

from .. import fld_logger
from .design_node import QT_TRANSLATE_NOOP
from .design_node import (
    DesignGraphContext,
    DesignGraphError,
    DesignNode,
    SocketDef,
    SocketType,
    register_design_node,
)


def _require_freecad_part() -> tuple[Any, Any]:
    """Return ``(FreeCAD, Part)`` modules or raise ``DesignGraphError``."""
    fc = sys.modules.get("FreeCAD")
    part = sys.modules.get("Part")
    if fc is None:
        try:
            import FreeCAD as fc  # type: ignore[import-not-found]
        except ImportError as exc:
            fld_logger.error(f"[PrimitiveNodes] FreeCAD import failed: {exc}")
            raise DesignGraphError("FreeCAD is not available.") from exc
    if part is None:
        try:
            import Part as part  # type: ignore[import-not-found]
        except ImportError as exc:
            fld_logger.error(f"[PrimitiveNodes] Part import failed: {exc}")
            raise DesignGraphError("FreeCAD Part module is not available.") from exc
    return fc, part


@register_design_node
class RectangleNode(DesignNode):
    """Build a 2D axis-aligned rectangle wire or face at ``Z=0``."""

    node_type = "rectangle"
    title = QT_TRANSLATE_NOOP("RectangleNode", "Rectangle")
    category = QT_TRANSLATE_NOOP("RectangleNode", "Primitives")
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {
        "width": 100.0,
        "height": 60.0,
        "center_x": 0.0,
        "center_y": 0.0,
        "filled": True,
    }
    param_inputs = ("width", "height", "center_x", "center_y", "filled")

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return ``{"Shape": Part.Face | Part.Wire}`` for the rectangle at ``Z=0``."""
        try:
            width = float(params["width"])
            height = float(params["height"])
            cx = float(params["center_x"])
            cy = float(params["center_y"])
            filled = bool(params["filled"])
        except (KeyError, TypeError, ValueError) as exc:
            fld_logger.debug(f"[RectangleNode] Invalid parameters: {exc}")
            raise DesignGraphError(f"Invalid rectangle parameters: {exc}") from exc

        if width <= 0.0 or height <= 0.0:
            raise DesignGraphError("Rectangle width and height must be positive.")

        fc, part = _require_freecad_part()
        hw = width * 0.5
        hh = height * 0.5
        p0 = fc.Vector(cx - hw, cy - hh, 0.0)
        p1 = fc.Vector(cx + hw, cy - hh, 0.0)
        p2 = fc.Vector(cx + hw, cy + hh, 0.0)
        p3 = fc.Vector(cx - hw, cy + hh, 0.0)
        wire = part.makePolygon([p0, p1, p2, p3, p0])
        shape = part.Face(wire) if filled else wire
        return {"Shape": shape}


@register_design_node
class CircleNode(DesignNode):
    """Build a 2D circle wire or face at ``Z=0``."""

    node_type = "circle"
    title = QT_TRANSLATE_NOOP("CircleNode", "Circle")
    category = QT_TRANSLATE_NOOP("CircleNode", "Primitives")
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {
        "radius": 25.0,
        "center_x": 0.0,
        "center_y": 0.0,
        "filled": True,
    }
    param_inputs = ("radius", "center_x", "center_y", "filled")

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return ``{"Shape": Part.Face | Part.Wire}`` for the circle at ``Z=0``."""
        try:
            radius = float(params["radius"])
            cx = float(params["center_x"])
            cy = float(params["center_y"])
            filled = bool(params["filled"])
        except (KeyError, TypeError, ValueError) as exc:
            fld_logger.debug(f"[CircleNode] Invalid parameters: {exc}")
            raise DesignGraphError(f"Invalid circle parameters: {exc}") from exc

        if radius <= 0.0:
            raise DesignGraphError("Circle radius must be positive.")

        fc, part = _require_freecad_part()
        edge = part.makeCircle(
            radius,
            fc.Vector(cx, cy, 0.0),
            fc.Vector(0.0, 0.0, 1.0),
        )
        wire = part.Wire([edge])
        shape = part.Face(wire) if filled else wire
        return {"Shape": shape}



@register_design_node
class EllipseNode(DesignNode):
    """Build a 2D axis-aligned ellipse wire or face at ``Z=0``."""

    node_type = "ellipse"
    title = QT_TRANSLATE_NOOP("EllipseNode", "Ellipse")
    category = QT_TRANSLATE_NOOP("EllipseNode", "Primitives")
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {
        "rx": 50.0,
        "ry": 30.0,
        "center_x": 0.0,
        "center_y": 0.0,
        "filled": True,
    }
    param_inputs = ("rx", "ry", "center_x", "center_y", "filled")

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return ``{"Shape": Part.Face | Part.Wire}`` for the ellipse at ``Z=0``."""
        try:
            rx = float(params["rx"])
            ry = float(params["ry"])
            cx = float(params["center_x"])
            cy = float(params["center_y"])
            filled = bool(params["filled"])
        except (KeyError, TypeError, ValueError) as exc:
            fld_logger.debug(f"[EllipseNode] Invalid parameters: {exc}")
            raise DesignGraphError(f"Invalid ellipse parameters: {exc}") from exc

        if rx <= 0.0 or ry <= 0.0:
            raise DesignGraphError("Ellipse rx and ry must be positive.")

        fc, part = _require_freecad_part()
        center = fc.Vector(cx, cy, 0.0)
        major = max(rx, ry)
        minor = min(rx, ry)
        ellipse = part.Ellipse(center, major, minor)
        edge = ellipse.toShape()
        if ry > rx and hasattr(edge, "rotate"):
            edge.rotate(center, fc.Vector(0.0, 0.0, 1.0), 90.0)
        wire = part.Wire([edge])
        shape = part.Face(wire) if filled else wire
        return {"Shape": shape}


@register_design_node
class PolygonNode(DesignNode):
    """Build a regular 2D N-sided polygon wire or face at ``Z=0``."""

    node_type = "polygon"
    title = QT_TRANSLATE_NOOP("PolygonNode", "Polygon")
    category = QT_TRANSLATE_NOOP("PolygonNode", "Primitives")
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {
        "radius": 30.0,
        "sides": 6,
        "center_x": 0.0,
        "center_y": 0.0,
        "angle_deg": 0.0,
        "filled": True,
    }
    param_inputs = ("radius", "sides", "center_x", "center_y", "angle_deg", "filled")

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return ``{"Shape": Part.Face | Part.Wire}`` for the polygon at ``Z=0``."""
        try:
            radius = float(params["radius"])
            sides = int(params["sides"])
            cx = float(params["center_x"])
            cy = float(params["center_y"])
            angle_deg = float(params["angle_deg"])
            filled = bool(params["filled"])
        except (KeyError, TypeError, ValueError) as exc:
            fld_logger.debug(f"[PolygonNode] Invalid parameters: {exc}")
            raise DesignGraphError(f"Invalid polygon parameters: {exc}") from exc

        if radius <= 0.0:
            raise DesignGraphError("Polygon radius must be positive.")
        if sides < 3:
            raise DesignGraphError("Polygon sides must be at least 3.")

        fc, part = _require_freecad_part()
        base_rad = math.radians(angle_deg)
        step = (2.0 * math.pi) / sides
        pts = [
            fc.Vector(
                cx + radius * math.cos(base_rad + i * step),
                cy + radius * math.sin(base_rad + i * step),
                0.0,
            )
            for i in range(sides)
        ]
        pts.append(pts[0])
        wire = part.makePolygon(pts)
        shape = part.Face(wire) if filled else wire
        return {"Shape": shape}


@register_design_node
class StarNode(DesignNode):
    """Build a 2D N-pointed star wire or face at ``Z=0``."""

    node_type = "star"
    title = QT_TRANSLATE_NOOP("StarNode", "Star")
    category = QT_TRANSLATE_NOOP("StarNode", "Primitives")
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {
        "outer_radius": 35.0,
        "inner_radius": 15.0,
        "points": 5,
        "center_x": 0.0,
        "center_y": 0.0,
        "angle_deg": 90.0,
        "filled": True,
    }
    param_inputs = ("outer_radius", "inner_radius", "points", "center_x", "center_y", "angle_deg", "filled")

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return ``{"Shape": Part.Face | Part.Wire}`` for the star at ``Z=0``."""
        try:
            outer_r = float(params["outer_radius"])
            inner_r = float(params["inner_radius"])
            points = int(params["points"])
            cx = float(params["center_x"])
            cy = float(params["center_y"])
            angle_deg = float(params["angle_deg"])
            filled = bool(params["filled"])
        except (KeyError, TypeError, ValueError) as exc:
            fld_logger.debug(f"[StarNode] Invalid parameters: {exc}")
            raise DesignGraphError(f"Invalid star parameters: {exc}") from exc

        if outer_r <= 0.0 or inner_r <= 0.0:
            raise DesignGraphError("Star outer_radius and inner_radius must be positive.")
        if points < 3:
            raise DesignGraphError("Star points must be at least 3.")

        fc, part = _require_freecad_part()
        base_rad = math.radians(angle_deg)
        total = points * 2
        step = (2.0 * math.pi) / total
        pts = []
        for i in range(total):
            r = outer_r if (i % 2 == 0) else inner_r
            ang = base_rad + i * step
            pts.append(fc.Vector(cx + r * math.cos(ang), cy + r * math.sin(ang), 0.0))
        pts.append(pts[0])
        wire = part.makePolygon(pts)
        shape = part.Face(wire) if filled else wire
        return {"Shape": shape}


@register_design_node
class RoundedRectangle2DNode(DesignNode):
    """Build a 2D axis-aligned rounded rectangle wire or face at ``Z=0``.

    Corners are true circular arcs (four lines and four arcs) unless ``faceted`` is set,
    which replaces each arc with ``arc_steps`` straight segments.
    """

    node_type = "rounded_rectangle_2d"
    title = QT_TRANSLATE_NOOP("RoundedRectangle2DNode", "Rounded Rectangle")
    category = QT_TRANSLATE_NOOP("RoundedRectangle2DNode", "Primitives")
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {
        "width": 100.0,
        "height": 60.0,
        "corner_radius": 8.0,
        "center_x": 0.0,
        "center_y": 0.0,
        "faceted": False,
        "arc_steps": 6,
        "filled": True,
    }
    param_inputs = ("width", "height", "corner_radius", "center_x", "center_y", "arc_steps", "filled")

    @classmethod
    def param_specs(cls) -> dict[str, dict[str, Any]]:
        return {
            "width": {"kind": "float", "label": "Width", "min": 0.001, "max": 1e6, "step": 1.0},
            "height": {"kind": "float", "label": "Height", "min": 0.001, "max": 1e6, "step": 1.0},
            "corner_radius": {"kind": "float", "label": "Corner Radius", "min": 0.0, "max": 1e6, "step": 0.5},
            "center_x": {"kind": "float", "label": "Center X", "min": -1e6, "max": 1e6, "step": 1.0},
            "center_y": {"kind": "float", "label": "Center Y", "min": -1e6, "max": 1e6, "step": 1.0},
            "faceted": {"kind": "bool", "label": "Faceted Corners"},
            "arc_steps": {"kind": "int", "label": "Arc Steps", "min": 2, "max": 64, "step": 1},
            "filled": {"kind": "bool", "label": "Filled"},
        }

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return ``{"Shape": Part.Wire | Part.Face}`` for the rounded rectangle at ``Z=0``."""
        try:
            width = float(params["width"])
            height = float(params["height"])
            corner_radius = float(params["corner_radius"])
            cx = float(params.get("center_x", 0.0))
            cy = float(params.get("center_y", 0.0))
            faceted = bool(params.get("faceted", False))
            arc_steps = max(2, int(params.get("arc_steps", 6)))
            filled = bool(params.get("filled", True))
        except (KeyError, TypeError, ValueError) as exc:
            fld_logger.debug(f"[RoundedRectangle2DNode] Invalid parameters: {exc}")
            raise DesignGraphError(f"Invalid rounded rectangle parameters: {exc}") from exc

        if width <= 0.0 or height <= 0.0:
            raise DesignGraphError("Rounded rectangle width and height must be positive.")
        if corner_radius < 0.0:
            raise DesignGraphError("Rounded rectangle corner_radius must be non-negative.")

        from .generator_node import _require_part_and_vector

        part, vec = _require_part_and_vector(ctx)

        hw = width * 0.5
        hh = height * 0.5
        rr = min(corner_radius, hw * 0.98, hh * 0.98)
        if rr <= 1e-6:
            wire = part.makePolygon(
                [
                    vec(cx - hw, cy - hh, 0.0),
                    vec(cx + hw, cy - hh, 0.0),
                    vec(cx + hw, cy + hh, 0.0),
                    vec(cx - hw, cy + hh, 0.0),
                    vec(cx - hw, cy - hh, 0.0),
                ]
            )
        else:
            corners = (
                (cx + hw - rr, cy + hh - rr, 0.0, 0.5 * math.pi),
                (cx - hw + rr, cy + hh - rr, 0.5 * math.pi, math.pi),
                (cx - hw + rr, cy - hh + rr, math.pi, 1.5 * math.pi),
                (cx + hw - rr, cy - hh + rr, 1.5 * math.pi, 2.0 * math.pi),
            )
            # A Part without arc support (headless test fakes) gets the faceted outline.
            if faceted or not (hasattr(part, "Arc") and hasattr(part, "LineSegment")):
                pts = []
                for ccx, ccy, a0, a1 in corners:
                    for i in range(arc_steps + 1):
                        a = a0 + (a1 - a0) * (i / arc_steps)
                        pts.append(vec(ccx + rr * math.cos(a), ccy + rr * math.sin(a), 0.0))
                pts.append(pts[0])
                wire = part.makePolygon(pts)
            else:
                wire = _rounded_rect_arc_wire(part, vec, corners, rr)

        shape = part.Face(wire) if filled else wire
        return {"Shape": shape}


def _rounded_rect_arc_wire(
    part: Any, vec: Any, corners: tuple[tuple[float, float, float, float], ...], rr: float
) -> Any:
    """Return a closed wire of four ``Part.ArcOfCircle`` corners joined by straight lines.

    ``corners`` are ``(centre_x, centre_y, start_angle, end_angle)`` counter-clockwise.
    """

    def _at(ccx: float, ccy: float, a: float) -> Any:
        return vec(ccx + rr * math.cos(a), ccy + rr * math.sin(a), 0.0)

    edges = []
    n = len(corners)
    for idx, (ccx, ccy, a0, a1) in enumerate(corners):
        mid = 0.5 * (a0 + a1)
        arc = part.Arc(_at(ccx, ccy, a0), _at(ccx, ccy, mid), _at(ccx, ccy, a1))
        edges.append(arc.toShape())
        nx, ny, na0, _ = corners[(idx + 1) % n]
        ex, ey = ccx + rr * math.cos(a1), ccy + rr * math.sin(a1)
        sx, sy = nx + rr * math.cos(na0), ny + rr * math.sin(na0)
        if math.hypot(ex - sx, ey - sy) > 1e-9:
            edges.append(part.LineSegment(vec(ex, ey, 0.0), vec(sx, sy, 0.0)).toShape())
    return part.Wire(edges)
