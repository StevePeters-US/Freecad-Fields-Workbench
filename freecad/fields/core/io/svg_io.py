# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Layer-independent 2D SVG import and export helpers."""

from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .. import fld_logger
from ..graph.layer_stack import LayerStack
from ..graph.shape_2d_value import Shape2DValue
from ..graph.wire_points import wire_to_points
from ..sdf.sdf2d.curve_fit_math import fit_path_to_curves
from ..sdf.sdf2d.svg_parser import parse_svg_file
from ..sdf.sdf2d.svg_writer import SvgExportLayer, SvgExportPath, write_svg_file


def extract_shape_paths(shape: Any) -> list[tuple[list[tuple[float, float]], bool]]:
    """Extract ``[(points, closed), ...]`` from a ``Shape2DValue``, ``LayerStack``, or ``Part.Shape``."""
    if isinstance(shape, Shape2DValue):
        shape = shape.shape
    if isinstance(shape, LayerStack):
        shape = shape.flat
    if shape is None:
        return []
    wires = getattr(shape, "Wires", None)
    if not wires:
        wires = [shape] if hasattr(shape, "Edges") or hasattr(shape, "OrderedVertexes") else []
    paths: list[tuple[list[tuple[float, float]], bool]] = []
    for w in wires:
        pts, closed = wire_to_points(w)
        if len(pts) >= 2:
            paths.append(([(float(x), float(y)) for x, y in pts], closed))
    return paths


def export_shapes_to_svg(
    layers: Sequence[tuple[str, Sequence[Any]]],
    output_path: Path | str,
    *,
    stroke_width: float = 0.2,
) -> Path:
    """Export ``[(layer_name, shapes), ...]`` to an SVG file and return its ``Path``."""
    export_layers: list[SvgExportLayer] = []
    for layer_name, shapes in layers:
        svg_paths: list[SvgExportPath] = []
        for shape in shapes:
            for pts, closed in extract_shape_paths(shape):
                svg_paths.append(SvgExportPath(points=pts, closed=closed))
        export_layers.append(
            SvgExportLayer(
                name=layer_name,
                paths=svg_paths,
            )
        )
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    write_svg_file(out, export_layers)
    return out


_FIT_TOL_MM = 0.02          # how far an imported curve may be from the drawing,
_FIT_TOL_SHARE = 0.0005     # and at most this share of the path's size (small icons)
_CURVE_SEGMENTS = 32        # points per curve the fit works from


def _straight(a: Any, b: Any, c: Any, d: Any) -> bool:
    """Whether the cubic ``a b c d`` is the straight line from ``a`` to ``d``."""
    dx, dy = d[0] - a[0], d[1] - a[1]
    size = math.hypot(dx, dy)
    return size > 0.0 and all(
        abs((p[0] - a[0]) * dy - (p[1] - a[1]) * dx) <= 1e-6 * size * size for p in (b, c))


def _path_of(polyline: Any) -> dict[str, Any] | None:
    """``polyline`` as ``path_2d`` params: smooth runs as Bezier curves, straight ones as lines.
    None when its points are all in one place."""
    points: list[tuple[float, float]] = []
    for p in polyline.points:
        if not points or math.dist(p, points[-1]) > 1e-6:
            points.append((float(p[0]), float(p[1])))
    if polyline.closed and len(points) > 1 and math.dist(points[0], points[-1]) <= 1e-6:
        points.pop()
    if len(points) < 2:
        return None
    closed = bool(polyline.closed) and len(points) > 2
    path = {
        "nodes": [{"x": x, "y": y, "smooth": False, "h_in": None, "h_out": None} for x, y in points],
        "spans": [{"type": "line"} for _ in range(len(points) if closed else len(points) - 1)],
        "closed": closed,
        "filled": False,
    }
    xs, ys = zip(*points)
    size = math.hypot(max(xs) - min(xs), max(ys) - min(ys))
    try:
        path = fit_path_to_curves(path, tolerance_mm=min(_FIT_TOL_MM, _FIT_TOL_SHARE * size)).path_params
    except ValueError as exc:
        fld_logger.debug(f"[svg_io] a path keeps its line segments: {exc}")
    nodes = path["nodes"]
    for i, span in enumerate(path["spans"]):
        a, d = nodes[i], nodes[(i + 1) % len(nodes)]
        if span["type"] == "bezier" and a["h_out"] and d["h_in"] and _straight(
                (a["x"], a["y"]), a["h_out"], d["h_in"], (d["x"], d["y"])):
            span["type"] = "line"
            a["h_out"] = d["h_in"] = None
    return path


def read_svg_paths(svg_path: Path | str) -> list[tuple[str, list[dict[str, Any]]]]:
    """Each layer of an SVG file as ``(layer name, [path_2d params, ...])``, in mm with Y up.

    Raises:
        ValueError: not an SVG file, or nothing in it is drawn as a path or basic shape.
    """
    layers = []
    for layer in parse_svg_file(svg_path, curve_segments=_CURVE_SEGMENTS).layers:
        paths = [p for p in map(_path_of, layer.polylines) if p is not None]
        if paths:
            layers.append((layer.name, paths))
    if not layers:
        raise ValueError("no paths or shapes in the file; convert text to paths and unlink clones first")
    return layers
