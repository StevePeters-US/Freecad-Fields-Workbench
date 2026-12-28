# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Unified 2D parametric path node (mixed Line and Cubic Bezier spans) at Z=0."""

from __future__ import annotations

import math
from typing import Any

from .. import fld_logger
from ..sdf.sdf2d.path_math import validate_path_data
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

_DEGENERATE_EPS: float = 1e-9


@register_design_node
class Path2DNode(DesignNode):
    """Build a 2D path wire (or face when closed and filled) from Line and Cubic Bezier spans."""

    node_type = "path_2d"
    title = QT_TRANSLATE_NOOP("Path2DNode", "2D Path")
    category = QT_TRANSLATE_NOOP("Path2DNode", "Drawing")
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {
        "nodes": [
            {"x": 0.0, "y": 0.0, "smooth": False, "h_in": None, "h_out": None},
            {"x": 50.0, "y": 0.0, "smooth": False, "h_in": None, "h_out": None},
            {"x": 50.0, "y": 30.0, "smooth": False, "h_in": None, "h_out": None},
        ],
        "spans": [
            {"type": "line"},
            {"type": "line"},
        ],
        "closed": False,
        "filled": False,
    }

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return ``{"Shape": Part.Face | Part.Wire}`` for the 2D path at ``Z=0``."""
        try:
            nodes = params["nodes"]
            spans = params["spans"]
            closed = bool(params["closed"])
            filled = bool(params["filled"])
        except (KeyError, TypeError, ValueError) as exc:
            fld_logger.debug(f"[Path2DNode] Invalid parameters: {exc}")
            raise DesignGraphError(f"Invalid path_2d parameters: {exc}") from exc

        try:
            validate_path_data(nodes, spans, closed)
        except ValueError as exc:
            fld_logger.debug(f"[Path2DNode] Invalid path data: {exc}")
            raise DesignGraphError(f"Invalid path_2d data: {exc}") from exc

        fc, part = _require_freecad_part()
        n_count = len(nodes)
        edges: list[Any] = []

        for idx, span in enumerate(spans):
            n0 = nodes[idx]
            n1 = nodes[(idx + 1) % n_count]
            x0, y0 = float(n0["x"]), float(n0["y"])
            x1, y1 = float(n1["x"]), float(n1["y"])
            v0 = fc.Vector(x0, y0, 0.0)
            v1 = fc.Vector(x1, y1, 0.0)
            span_type = span["type"]

            if span_type == "line":
                if math.hypot(x1 - x0, y1 - y0) <= _DEGENERATE_EPS:
                    fld_logger.debug(f"[Path2DNode] Skipping degenerate line span[{idx}].")
                    continue
                edges.append(part.makeLine(v0, v1))
            elif span_type == "bezier":
                h_out = n0.get("h_out")
                if h_out is None:
                    h_out_vec = fc.Vector(
                        x0 + (x1 - x0) / 3.0,
                        y0 + (y1 - y0) / 3.0,
                        0.0,
                    )
                else:
                    h_out_vec = fc.Vector(float(h_out[0]), float(h_out[1]), 0.0)

                h_in = n1.get("h_in")
                if h_in is None:
                    h_in_vec = fc.Vector(
                        x0 + 2.0 * (x1 - x0) / 3.0,
                        y0 + 2.0 * (y1 - y0) / 3.0,
                        0.0,
                    )
                else:
                    h_in_vec = fc.Vector(float(h_in[0]), float(h_in[1]), 0.0)

                bz = part.BezierCurve()
                bz.setPoles([v0, h_out_vec, h_in_vec, v1])
                edges.append(bz.toShape())
            elif span_type == "arc":
                if math.hypot(x1 - x0, y1 - y0) <= _DEGENERATE_EPS:
                    fld_logger.debug(f"[Path2DNode] Skipping degenerate arc span[{idx}].")
                    continue
                mid = span.get("mid")
                if mid is None or not isinstance(mid, (list, tuple)) or len(mid) != 2:
                    fld_logger.debug(
                        f"[Path2DNode] Arc span[{idx}] missing mid; falling back to line."
                    )
                    edges.append(part.makeLine(v0, v1))
                    continue
                mx, my = float(mid[0]), float(mid[1])
                cross = (mx - x0) * (y1 - y0) - (my - y0) * (x1 - x0)
                if abs(cross) <= _DEGENERATE_EPS:
                    fld_logger.debug(
                        f"[Path2DNode] Arc span[{idx}] is collinear; falling back to line."
                    )
                    edges.append(part.makeLine(v0, v1))
                    continue
                mid_vec = fc.Vector(mx, my, 0.0)
                try:
                    edges.append(part.Arc(v0, mid_vec, v1).toShape())
                except Exception as exc:
                    fld_logger.warn(
                        f"[Path2DNode] Part.Arc failed on span[{idx}] ({exc}); falling back to line."
                    )
                    edges.append(part.makeLine(v0, v1))
            else:
                raise DesignGraphError(
                    f"Unsupported span type {span_type!r} at span[{idx}] in Path2DNode."
                )

        if not edges:
            raise DesignGraphError("Path2DNode produced no non-degenerate edges.")

        wire = part.Wire(edges)
        shape = part.Face(wire) if (closed and filled) else wire
        return {"Shape": shape}


@register_design_node
class Paths2DNode(DesignNode):
    """Several ``path_2d`` paths in one node: what the Fillet and Trim tools edit."""

    node_type = "paths_2d"
    title = QT_TRANSLATE_NOOP("Paths2DNode", "2D Paths")
    category = QT_TRANSLATE_NOOP("Paths2DNode", "Drawing")
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {"paths": []}

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return each path's wire or face (``Path2DNode``), as a compound when there are several."""
        paths = params.get("paths") if isinstance(params, dict) else None
        if not isinstance(paths, list) or not paths:
            raise DesignGraphError("2D Paths has no paths.")
        builder = Path2DNode()
        results = [builder.build({}, p, ctx)["Shape"] for p in paths]
        if len(results) == 1:
            return {"Shape": results[0]}
        _fc, part = _require_freecad_part()
        return {"Shape": part.makeCompound(results)}


def shape_to_line_paths(shape: Any) -> list[dict[str, Any]]:
    """Each wire of ``shape`` as a ``path_2d`` params dict of line spans (curves sampled
    by ``wire_points``). A closed ring's repeated end point is dropped."""
    from ..io.svg_io import extract_shape_paths

    paths: list[dict[str, Any]] = []
    for pts, closed in extract_shape_paths(shape):
        if closed and len(pts) > 1 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= _DEGENERATE_EPS:
            pts = pts[:-1]
        if len(pts) < (3 if closed else 2):
            continue
        nodes = [{"x": x, "y": y, "smooth": False, "h_in": None, "h_out": None} for x, y in pts]
        spans = [{"type": "line"} for _ in range(len(pts) if closed else len(pts) - 1)]
        paths.append({"nodes": nodes, "spans": spans, "closed": closed, "filled": False})
    return paths


@register_design_node
class FitCurves2DNode(DesignNode):
    """Fit Bezier curves, arcs, or simplified lines to every wire of the input shape."""

    node_type = "fit_curves_2d"
    title = QT_TRANSLATE_NOOP("FitCurves2DNode", "Fit Curves 2D")
    category = QT_TRANSLATE_NOOP("FitCurves2DNode", "Modify")
    inputs = (SocketDef("Shape", SocketType.SHAPE),)
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {
        "mode": "bezier",
        "tolerance": 0.25,
        "keep_sharp_corners": True,
        "corner_angle_deg": 45.0,
    }
    param_inputs = ("tolerance",)

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return the fitted wire, or a compound when the input has several wires."""
        from ..sdf.sdf2d.curve_fit_math import fit_path_to_curves

        shape = inputs.get("Shape")
        if shape is None:
            raise DesignGraphError("Fit Curves 2D requires a non-None input Shape.")
        paths = shape_to_line_paths(shape)
        if not paths:
            raise DesignGraphError("Fit Curves 2D input shape contains no wires.")
        p = {**self.default_params, **(params or {})}
        builder = Path2DNode()
        results: list[Any] = []
        for path in paths:
            try:
                fitted = fit_path_to_curves(
                    path,
                    mode=str(p["mode"]),
                    tolerance_mm=float(p["tolerance"]),
                    keep_sharp_corners=bool(p["keep_sharp_corners"]),
                    corner_angle_deg=float(p["corner_angle_deg"]),
                ).path_params
            except ValueError as exc:
                raise DesignGraphError(f"Invalid fit curves parameters: {exc}") from exc
            results.append(builder.build({}, fitted, ctx)["Shape"])
        if len(results) == 1:
            return {"Shape": results[0]}
        _fc, part = _require_freecad_part()
        return {"Shape": part.makeCompound(results)}
