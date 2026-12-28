# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Parametric ``vine_2d`` node generating decorative 2D Z=0 vines along a guide path."""

from __future__ import annotations

import sys
from typing import Any

from .. import fld_logger
from .vine_math import (
    Point2D,
    Polyline2D,
    generate_vine_geometry,
    preset_defaults,
    validate_vine_params,
)
from .design_node import QT_TRANSLATE_NOOP
from .design_node import (
    DesignGraphContext,
    DesignGraphError,
    DesignNode,
    SocketDef,
    SocketType,
    register_design_node,
)


def _require_part_and_vector(ctx: DesignGraphContext) -> tuple[Any, Any]:
    """Return ``(Part, Vector_ctor)`` or raise ``DesignGraphError``."""
    part = getattr(ctx, "part_module", None) or sys.modules.get("Part")
    if part is None:
        try:
            import Part as part  # type: ignore[import-not-found]
        except ImportError as exc:
            fld_logger.error(f"[Vine2DNode] Part import failed: {exc}")
            raise DesignGraphError("Part module is not available") from exc

    fc = sys.modules.get("FreeCAD")
    if fc is None:
        try:
            import FreeCAD as fc  # type: ignore[import-not-found]
        except ImportError as exc:
            fld_logger.debug(f"[Vine2DNode] FreeCAD module unavailable: {exc}")
            fc = None

    vector_ctor = getattr(fc, "Vector", None) if fc is not None else None
    if vector_ctor is None:
        vector_ctor = getattr(part, "Vector", None)
    if vector_ctor is None:
        vector_ctor = lambda x, y, z=0.0: (float(x), float(y), float(z))  # noqa: E731
    return part, vector_ctor


def _extract_polylines_from_shape(
    shape: Any,
    deflection: float = 0.25,
    sub_element: str = "",
) -> list[Polyline2D]:
    """Discretize a FreeCAD shape's wires/edges (or a single ``sub_element``) into 2D Z=0 polylines."""
    if shape is None:
        return []

    if sub_element:
        target = None
        if hasattr(shape, "getElement"):
            try:
                target = shape.getElement(sub_element)
            except Exception as exc:
                fld_logger.debug(f"[Vine2DNode] getElement('{sub_element}') failed: {exc}")
        if target is not None:
            # If the user clicked a single Edge or Vertex of a multi-edge Wire (e.g. a node on
            # a curve/polyline on a layer), find the parent Wire containing that sub-element.
            wires = list(getattr(shape, "Wires", []) or [])
            matched_wire = None
            for w in wires:
                sub_items = list(getattr(w, "Edges", []) or []) + list(
                    getattr(w, "Vertexes", []) or []
                )
                for item in sub_items:
                    if item is target or (hasattr(item, "isSame") and item.isSame(target)):
                        matched_wire = w
                        break
                if matched_wire is not None:
                    break
            shape = matched_wire if matched_wire is not None else target

    polylines: list[Polyline2D] = []
    wires = list(getattr(shape, "Wires", []) or [])
    if wires:
        for wire in wires:
            pts: Polyline2D = []
            if hasattr(wire, "discretize"):
                try:
                    raw = wire.discretize(Deflection=deflection)
                    pts = [(float(p.x), float(p.y)) for p in raw]
                except Exception as exc:
                    fld_logger.debug(f"[Vine2DNode] wire.discretize failed: {exc}")
            if not pts:
                for edge in getattr(wire, "Edges", []) or []:
                    pts.extend(_discretize_edge(edge, deflection))
            if len(pts) >= 2:
                polylines.append(pts)
        return polylines

    for edge in getattr(shape, "Edges", []) or []:
        pts = _discretize_edge(edge, deflection)
        if len(pts) >= 2:
            polylines.append(pts)
    return polylines


def _discretize_edge(edge: Any, deflection: float) -> Polyline2D:
    if hasattr(edge, "discretize"):
        try:
            raw = edge.discretize(Deflection=deflection)
            return [(float(p.x), float(p.y)) for p in raw]
        except Exception as exc:
            fld_logger.debug(f"[Vine2DNode] edge.discretize failed: {exc}")
    verts = list(getattr(edge, "Vertexes", []) or [])
    pts: Polyline2D = []
    for v in verts:
        pt = getattr(v, "Point", v)
        pts.append((float(getattr(pt, "x", 0.0)), float(getattr(pt, "y", 0.0))))
    return pts


def _same_point(a: Point2D, b: Point2D) -> bool:
    return abs(a[0] - b[0]) <= 1e-6 and abs(a[1] - b[1]) <= 1e-6


def _polygon_wires(part: Any, vector_ctor: Any, polys: list[Polyline2D], closed: bool) -> list[Any]:
    """One wire per polyline after dropping consecutive coincident points (and, closed, the
    repeated start); skips any left with fewer than 2 points open or 3 closed."""
    wires = []
    for poly in polys:
        pts: list[Point2D] = []
        for p in poly:
            if not pts or not _same_point(pts[-1], p):
                pts.append(p)
        if closed and len(pts) > 1 and _same_point(pts[0], pts[-1]):
            pts.pop()
        if len(pts) < (3 if closed else 2):
            continue
        vecs = [vector_ctor(float(x), float(y), 0.0) for x, y in pts]
        if closed:
            vecs.append(vector_ctor(float(pts[0][0]), float(pts[0][1]), 0.0))
        wires.append(part.makePolygon(vecs))
    return wires


def _fuse_planar_cut_wires(
    part: Any,
    vector_ctor: Any,
    polygons: list[Polyline2D],
) -> list[Any]:
    """Build closed cut wires and planar-fuse overlapping faces when OCCT ``Part.Face`` exists."""
    wires = _polygon_wires(part, vector_ctor, polygons, closed=True)
    if len(wires) <= 1 or not hasattr(part, "Face"):
        return wires
    faces: list[Any] = []
    for wire in wires:
        try:
            face = part.Face(wire)
            if not getattr(face, "isNull", lambda: False)():
                faces.append(face)
        except Exception as exc:
            fld_logger.debug(f"[Vine2DNode] Face creation skipped during laser_weld: {exc}")
    if len(faces) <= 1 or not hasattr(faces[0], "fuse"):
        return wires
    try:
        fused = faces[0].fuse(faces[1:])
        fused_wires = list(getattr(fused, "Wires", ()) or ())
        if fused_wires:
            return fused_wires
    except Exception as exc:
        fld_logger.debug(f"[Vine2DNode] Planar fuse fallback to closed wires: {exc}")
    return wires


@register_design_node
class Vine2DNode(DesignNode):
    """Generate a decorative 2D Z=0 vine along an input guide path."""

    node_type = "vine_2d"
    title = QT_TRANSLATE_NOOP("Vine2DNode", "Vine Along Path 2D")
    label = QT_TRANSLATE_NOOP("Vine2DNode", "Vine Along Path 2D")
    category = QT_TRANSLATE_NOOP("Vine2DNode", "Generators")
    inputs = (SocketDef("Guide", SocketType.SHAPE),)
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params: dict[str, Any] = {
        **preset_defaults("classic_ivy"),
        "output_mode": "silhouette",
        "seed": 0,
    }

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Compile ``guide`` + ``params`` into a 2D Z=0 ``Part`` shape."""
        guide_shape = inputs.get("Guide")
        if guide_shape is None:
            raise DesignGraphError("Vine2DNode requires a connected Guide shape")

        merged = dict(self.default_params)
        if params:
            merged.update(params)

        try:
            spec = validate_vine_params(merged)
        except ValueError as exc:
            fld_logger.debug(f"[Vine2DNode] Invalid parameters: {exc}")
            raise DesignGraphError(str(exc)) from exc

        guide_polylines = _extract_polylines_from_shape(
            guide_shape, sub_element=spec.guide_sub_element
        )
        if not guide_polylines:
            raise DesignGraphError("Guide shape has no usable edges or wires")

        part, vector_ctor = _require_part_and_vector(ctx)

        try:
            geom = generate_vine_geometry(guide_polylines, spec)

            if spec.output_mode == "single_line":
                wires = _polygon_wires(part, vector_ctor, geom["polylines"], closed=False)
                if not wires:
                    raise DesignGraphError("Vine generator produced no strokes")
                if len(wires) == 1:
                    return {"Shape": wires[0]}
                return {"Shape": part.makeCompound(wires)}

            if spec.output_mode == "laser_weld":
                warning = geom.get("stem_width_warning")
                if warning:
                    fld_logger.warn(f"[Vine2DNode] {warning}")
                geometry_role = str(merged.get("geometry_role", "all") or "all").strip().lower()
                if geometry_role not in ("all", "cut", "score"):
                    raise DesignGraphError(
                        f"geometry_role must be 'all', 'cut', or 'score', got {geometry_role!r}."
                    )
                wires: list[Any] = []
                if geometry_role in ("all", "cut"):
                    wires.extend(_fuse_planar_cut_wires(part, vector_ctor, geom["polygons"]))
                if geometry_role in ("all", "score"):
                    wires.extend(_polygon_wires(part, vector_ctor, geom["polylines"], closed=False))
                if not wires:
                    raise DesignGraphError("Vine laser_weld produced no geometry")
                if len(wires) == 1:
                    return {"Shape": wires[0]}
                return {"Shape": part.makeCompound(wires)}

            # Silhouette mode: emit hidden-line-clipped outlines (berries > leaves > tendrils > stems)
            clipped = geom.get("clipped_wires") or []
            if clipped:
                wires = _polygon_wires(part, vector_ctor, clipped, closed=False)
            else:
                wires = _polygon_wires(part, vector_ctor, geom["polygons"], closed=True)
            if not wires:
                raise DesignGraphError("Vine generator produced no silhouette polygons")
            if len(wires) == 1:
                return {"Shape": wires[0]}
            return {"Shape": part.makeCompound(wires)}
        except DesignGraphError:
            raise
        except Exception as exc:
            fld_logger.error(f"[Vine2DNode] Failed to build vine shape: {exc}")
            raise DesignGraphError(f"Failed to build vine shape: {exc}") from exc
