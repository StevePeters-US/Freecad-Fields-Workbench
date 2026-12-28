# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""2D vector offset/inset node."""

from __future__ import annotations

import math
import sys
from typing import Any

from .. import fld_logger
from ..sdf.sdf2d import offset_math
from .design_node import QT_TRANSLATE_NOOP
from .design_node import (
    DesignGraphContext,
    DesignGraphError,
    DesignNode,
    SocketDef,
    SocketType,
    register_design_node,
)


def _require_part() -> Any:
    """Return the ``Part`` module or raise ``DesignGraphError``."""
    part = sys.modules.get("Part")
    if part is None:
        try:
            import Part as part  # type: ignore[import-not-found]
        except ImportError as exc:
            fld_logger.error(f"[Offset2DNode] Part import failed: {exc}")
            raise DesignGraphError("FreeCAD Part module is not available.") from exc
    return part


def _offset_collinear_wire_xy(wire: Any, distance: float, open_mode: str) -> Any:
    """Fallback 2D XY offset for collinear/single-segment wires where OCC cannot infer a plane."""
    part = _require_part()
    fc = sys.modules.get("FreeCAD")
    if fc is None:
        try:
            import FreeCAD as fc  # type: ignore[import-not-found]
        except ImportError as exc:
            fld_logger.debug(f"[Offset2DNode] FreeCAD unavailable for collinear fallback: {exc}")
            return None

    verts = list(getattr(wire, "Vertexes", None) or [])
    if len(verts) < 2:
        return None
    p0 = getattr(verts[0], "Point", None)
    p1 = getattr(verts[-1], "Point", None)
    if p0 is None or p1 is None:
        return None

    x0, y0 = float(p0.x), float(p0.y)
    x1, y1 = float(p1.x), float(p1.y)
    dx, dy = x1 - x0, y1 - y0
    length = math.hypot(dx, dy)
    if length <= 1e-9:
        return None
    nx, ny = -dy / length, dx / length

    if open_mode == "capsule":
        r = abs(float(distance))
        if r <= 1e-9:
            return None
        ux, uy = dx / length, dy / length
        a0 = fc.Vector(x0 + nx * r, y0 + ny * r, 0.0)
        a1 = fc.Vector(x1 + nx * r, y1 + ny * r, 0.0)
        b1 = fc.Vector(x1 - nx * r, y1 - ny * r, 0.0)
        b0 = fc.Vector(x0 - nx * r, y0 - ny * r, 0.0)
        m1 = fc.Vector(x1 + ux * r, y1 + uy * r, 0.0)
        m0 = fc.Vector(x0 - ux * r, y0 - uy * r, 0.0)
        edges = [
            part.LineSegment(a0, a1).toShape(),
            part.Arc(a1, m1, b1).toShape(),
            part.LineSegment(b1, b0).toShape(),
            part.Arc(b0, m0, a0).toShape(),
        ]
        return part.Wire(edges)

    pts = [
        fc.Vector(float(v.Point.x) + nx * float(distance), float(v.Point.y) + ny * float(distance), 0.0)
        for v in verts
        if getattr(v, "Point", None) is not None
    ]
    if len(pts) < 2:
        return None
    return part.makePolygon(pts)


def _is_valid_offset_shape(shape: Any) -> bool:
    """Return True if ``shape`` is non-None, non-null, and has wires/edges when inspected."""
    if shape is None:
        return False
    if hasattr(shape, "isNull") and shape.isNull():
        return False
    if hasattr(shape, "Wires") or hasattr(shape, "Edges"):
        return bool(getattr(shape, "Wires", None) or getattr(shape, "Edges", None))
    return True


def _signed_area_xy(pts: list[tuple[float, float]]) -> float:
    """Return the shoelace signed area of a closed XY polygon (counter-clockwise positive)."""
    return 0.5 * sum(
        pts[i - 1][0] * pts[i][1] - pts[i][0] * pts[i - 1][1] for i in range(len(pts))
    )


def _reversed_edge_fraction_xy(
    src: list[tuple[float, float]], out: list[tuple[float, float]]
) -> float:
    """Return the fraction of closed-polygon edges whose offset edge points against its source edge.

    ``src`` and ``out`` are vertex-for-vertex (``out[i]`` is ``src[i]`` moved along its normal). A
    collapsed offset reverses its edges (fraction near 1); a shallow one reverses none.
    """
    n = len(src)
    if n == 0 or len(out) != n:
        return 0.0
    reversed_count = 0
    for i in range(n):
        sx, sy = src[i][0] - src[i - 1][0], src[i][1] - src[i - 1][1]
        ox, oy = out[i][0] - out[i - 1][0], out[i][1] - out[i - 1][1]
        if sx * ox + sy * oy < 0.0:
            reversed_count += 1
    return reversed_count / n


def _point_in_polygon_xy(point: tuple[float, float], poly: list[tuple[float, float]]) -> bool:
    """Return True when ``point`` is strictly inside closed XY polygon ``poly`` (even-odd ray cast)."""
    x, y = point
    inside = False
    for i in range(len(poly)):
        x1, y1 = poly[i - 1]
        x2, y2 = poly[i]
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def _wire_xy(wire: Any) -> list[tuple[float, float]] | None:
    """Return ``wire`` discretized to a closed-polygon XY list, or None when it can't be."""
    if not hasattr(wire, "discretize"):
        return None
    try:
        raw = list(wire.discretize(Deflection=0.2))
    except Exception as exc:
        fld_logger.debug(f"[Offset2DNode] discretize for collapse check failed: {exc}")
        return None
    pts: list[tuple[float, float]] = []
    for p in raw:
        xy = (float(p.x), float(p.y))
        if not pts or math.hypot(xy[0] - pts[-1][0], xy[1] - pts[-1][1]) > 1e-6:
            pts.append(xy)
    if len(pts) >= 2 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= 1e-6:
        pts.pop()
    return pts if len(pts) >= 3 else None


def _offset_result_collapsed(src_wire: Any, result: Any, distance: float) -> bool:
    """Return True when a closed offset ``result`` is an inverted (collapsed) copy of ``src_wire``.

    OCC returns a small flipped outline when an inset passes the inradius: its signed area has
    the opposite sign to the source, or (for an inset) it doesn't lie inside the source.
    """
    if distance < 0.0:
        # A true inset lies at least |distance| from the source outline. OCC can return a small,
        # same-orientation wire inside it when the inset passed the inradius (polygon, star).
        tol = 1e-3 * max(1.0, abs(distance))
        for out_wire in list(getattr(result, "Wires", None) or []):
            if not hasattr(out_wire, "distToShape"):
                continue
            try:
                gap = float(out_wire.distToShape(src_wire)[0])
            except Exception as exc:
                fld_logger.debug(f"[Offset2DNode] distToShape for collapse check failed: {exc}")
                continue
            if gap < abs(distance) - tol:
                return True
    src = _wire_xy(src_wire)
    if src is None:
        return False
    src_area = _signed_area_xy(src)
    for out_wire in list(getattr(result, "Wires", None) or []):
        if hasattr(out_wire, "isClosed") and not out_wire.isClosed():
            continue
        out = _wire_xy(out_wire)
        if out is None:
            continue
        if _signed_area_xy(out) * src_area <= 0.0:
            return True
        if distance < 0.0 and not all(_point_in_polygon_xy(xy, src) for xy in out):
            return True
    return False


def _offset_discretized_wire_xy(wire: Any, distance: float, is_closed: bool) -> Any:
    """Fallback 2D XY normal-offset polyline for wires where OCC ``makeOffset2D`` fails."""
    if not hasattr(wire, "discretize"):
        return None
    part = _require_part()
    fc = sys.modules.get("FreeCAD")
    if fc is None:
        try:
            import FreeCAD as fc  # type: ignore[import-not-found]
        except ImportError as exc:
            fld_logger.debug(f"[Offset2DNode] FreeCAD unavailable for discretized fallback: {exc}")
            return None

    try:
        raw_pts = list(wire.discretize(Deflection=0.2))
    except Exception as exc:
        fld_logger.debug(f"[Offset2DNode] discretize(Deflection=0.2) failed: {exc}")
        try:
            raw_pts = list(wire.discretize(32))
        except Exception as exc2:
            fld_logger.debug(f"[Offset2DNode] discretize(32) failed: {exc2}")
            return None

    pts: list[tuple[float, float]] = []
    for p in raw_pts:
        xy = (float(p.x), float(p.y))
        if not pts or math.hypot(xy[0] - pts[-1][0], xy[1] - pts[-1][1]) > 1e-6:
            pts.append(xy)
    if is_closed and len(pts) >= 2 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= 1e-6:
        pts.pop()
    if len(pts) < 2:
        return None

    n = len(pts)
    # Match makeOffset2D's sign convention for closed wires: positive grows, negative shrinks.
    # The left normal of a counter-clockwise outline points inward, so flip it for those.
    src_area = _signed_area_xy(pts) if (is_closed and n >= 3) else 0.0
    normal_sign = -1.0 if src_area > 0.0 else 1.0
    offset_vecs: list[Any] = []
    for i in range(n):
        if is_closed:
            p_prev = pts[(i - 1) % n]
            p_next = pts[(i + 1) % n]
            tx, ty = p_next[0] - p_prev[0], p_next[1] - p_prev[1]
        elif i == 0:
            tx, ty = pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]
        elif i == n - 1:
            tx, ty = pts[-1][0] - pts[-2][0], pts[-1][1] - pts[-2][1]
        else:
            tx, ty = pts[i + 1][0] - pts[i - 1][0], pts[i + 1][1] - pts[i - 1][1]
        tlen = math.hypot(tx, ty)
        if tlen <= 1e-9:
            nx, ny = 0.0, 1.0
        else:
            nx, ny = normal_sign * -ty / tlen, normal_sign * tx / tlen
        offset_vecs.append(
            fc.Vector(pts[i][0] + nx * float(distance), pts[i][1] + ny * float(distance), 0.0)
        )
    if is_closed and n >= 3:
        out_xy = [(float(v.x), float(v.y)) for v in offset_vecs]
        # The area sign alone misses a point-reflected result (a circle pushed past its centre
        # keeps its orientation), so also test for reversed edges; a shallow offset, sharp
        # corners included, reverses none. An inset lies inside the source outline, so any
        # vertex outside it means the inset collapsed.
        is_inset = float(distance) < 0.0
        if (
            _reversed_edge_fraction_xy(pts, out_xy) > 0.5
            or _signed_area_xy(out_xy) * src_area <= 0.0
            or (is_inset and not all(_point_in_polygon_xy(xy, pts) for xy in out_xy))
        ):
            fld_logger.debug(
                f"[Offset2DNode] Discretized offset distance={distance} inverts the wire; treating as collapsed"
            )
            return None
    if is_closed and offset_vecs:
        offset_vecs.append(offset_vecs[0])
    return part.makePolygon(offset_vecs)


@register_design_node
class Offset2DNode(DesignNode):
    """Create inward, outward, or concentric 2D offsets of a ``Part.Shape``."""

    node_type = "offset_2d"
    title = QT_TRANSLATE_NOOP("Offset2DNode", "Offset 2D")
    display_name = QT_TRANSLATE_NOOP("Offset2DNode", "Offset 2D")
    category = QT_TRANSLATE_NOOP("Offset2DNode", "Modify")
    inputs = (SocketDef("Shape", SocketType.SHAPE),)
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {
        "distance": 5.0,
        "direction": "outward",
        "corner_style": "sharp",
        "count": 1,
        "keep_original": False,
        "open_mode": "parallel",
    }
    param_inputs = ("distance",)

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return the offset ``Part.Shape`` (or compound when multiple results)."""
        shape = inputs.get("Shape")
        if shape is None:
            raise DesignGraphError("Offset2D requires a non-None input Shape.")

        try:
            spec = offset_math.validate_offset_params(
                distance=params.get("distance", self.default_params["distance"]),
                direction=params.get("direction", self.default_params["direction"]),
                corner_style=params.get("corner_style", self.default_params["corner_style"]),
                count=params.get("count", self.default_params["count"]),
                keep_original=params.get("keep_original", self.default_params["keep_original"]),
                open_mode=params.get("open_mode", self.default_params["open_mode"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            fld_logger.debug(f"[Offset2DNode] Invalid parameters: {exc}")
            raise DesignGraphError(f"Invalid offset parameters: {exc}") from exc

        distances = offset_math.compute_offset_distances(
            spec.distance, spec.direction, spec.count
        )
        join_code = offset_math.corner_style_to_occ_join(spec.corner_style)

        wires = list(getattr(shape, "Wires", None) or [])
        if not wires:
            edges = list(getattr(shape, "Edges", None) or [])
            if edges:
                part = _require_part()
                try:
                    wires = [part.Wire(edges)]
                except Exception as exc:
                    fld_logger.error(f"[Offset2DNode] Failed to wrap edges into wire: {exc}")
                    raise DesignGraphError(f"Failed to wrap edges into wire: {exc}") from exc

        if not wires:
            raise DesignGraphError("Offset2D input shape contains no wires or edges.")

        results: list[Any] = []
        for wire in wires:
            is_closed = bool(wire.isClosed()) if hasattr(wire, "isClosed") else True
            for d in distances:
                if not is_closed and spec.open_mode == "capsule" and spec.direction == "both" and d < 0.0:
                    continue
                open_res = (not is_closed) and (spec.open_mode != "capsule")
                eff_d = abs(d) if (not is_closed and spec.open_mode == "capsule") else d

                offset_shape: Any = None
                last_exc: Exception | None = None
                try:
                    offset_shape = wire.makeOffset2D(
                        eff_d,
                        join=join_code,
                        fill=False,
                        openResult=open_res,
                        intersection=False,
                    )
                except Exception as exc:
                    last_exc = exc
                    fld_logger.debug(
                        f"[Offset2DNode] makeOffset2D(distance={eff_d}, join={join_code}, openResult={open_res}) failed: {exc}"
                    )

                if not _is_valid_offset_shape(offset_shape) and join_code != 0:
                    fld_logger.debug(
                        f"[Offset2DNode] Retrying makeOffset2D(distance={eff_d}, openResult={open_res}) with join=0 (arc)"
                    )
                    try:
                        offset_shape = wire.makeOffset2D(
                            eff_d,
                            join=0,
                            fill=False,
                            openResult=open_res,
                            intersection=False,
                        )
                    except Exception as retry_exc:
                        last_exc = retry_exc
                        offset_shape = None
                        fld_logger.debug(
                            f"[Offset2DNode] makeOffset2D join=0 retry failed: {retry_exc}"
                        )

                if not _is_valid_offset_shape(offset_shape):
                    msg = str(last_exc).lower() if last_exc is not None else ""
                    if not is_closed and ("nonplanar" in msg or "noncoplanar" in msg):
                        try:
                            offset_shape = _offset_collinear_wire_xy(wire, d, spec.open_mode)
                        except Exception as fb_exc:
                            fld_logger.warn(
                                f"[Offset2DNode] Collinear fallback failed for distance={d}: {fb_exc}"
                            )
                            offset_shape = None

                if not _is_valid_offset_shape(offset_shape):
                    try:
                        offset_shape = _offset_discretized_wire_xy(wire, d, is_closed=is_closed)
                    except Exception as disc_exc:
                        fld_logger.warn(
                            f"[Offset2DNode] Discretized fallback failed for distance={d}: {disc_exc}"
                        )
                        offset_shape = None

                if is_closed and _is_valid_offset_shape(offset_shape):
                    if _offset_result_collapsed(wire, offset_shape, d):
                        fld_logger.debug(f"[Offset2DNode] distance={d} collapses the wire; dropping it")
                        offset_shape = None

                if not _is_valid_offset_shape(offset_shape):
                    if last_exc is not None:
                        fld_logger.warn(
                            f"[Offset2DNode] makeOffset2D(distance={d}, join={join_code}) failed: {last_exc}"
                        )
                    continue
                results.append(offset_shape)

        if not results and spec.keep_original:
            fld_logger.warn(
                "[Offset2DNode] Offset collapses the shape; keeping the original only"
            )
            return {"Shape": shape}

        if not results:
            raise DesignGraphError(
                "Offset2D produced no valid geometry (distance may collapse the shape)"
            )

        if spec.keep_original:
            results = [shape, *results]

        if len(results) == 1:
            return {"Shape": results[0]}

        part = _require_part()
        return {"Shape": part.makeCompound(results)}
