# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Fields-native graph access helpers for 2D Shape graphs, and their outlines as curves."""

from __future__ import annotations

import copy
import json
import math
from typing import Any

import FreeCAD


def is_shape_2d(obj: Any) -> bool:
    """True when `obj` is a 2D Design shape object (its graph ends in ``shape_2d_output``)."""
    return '"shape_2d_output"' in (getattr(obj, "FieldGraphJson", "") or "")


def hide_used(sources):
    """Hide the 2D shapes among `sources`: a solid was just made from them. A curve stays, with
    its points to drag."""
    for obj in sources:
        if is_shape_2d(obj):
            obj.Visibility = False


#: A converted outline stays this close (mm) to the 2D shape's own wire.
SPLINE_TOL_MM = 0.01

_LINE_EDGES = ("Line", "LineSegment")
_ARC_EDGES = ("Circle", "Ellipse")
_MAX_SPLITS = 10        # halvings of one span before the fit is taken as it is


def _xyz(v) -> tuple:
    return (float(v.x), float(v.y), float(v.z))


def _lerp(a, b, t) -> tuple:
    return tuple(a[k] + (b[k] - a[k]) * t for k in range(3))


def _span(edge, t0, t1, arc) -> tuple:
    """The cubic over the parameters t0..t1 of `edge`: end points and end tangents. An arc
    (circle or ellipse) takes the handle length that puts the middle on the arc."""
    p0, p3 = _xyz(edge.valueAt(t0)), _xyz(edge.valueAt(t1))
    d0, d1 = _xyz(edge.derivative1At(t0)), _xyz(edge.derivative1At(t1))
    k = 4.0 / 3.0 * math.tan((t1 - t0) / 4.0) if arc else (t1 - t0) / 3.0
    return (p0, tuple(p0[i] + d0[i] * k for i in range(3)),
            tuple(p3[i] - d1[i] * k for i in range(3)), p3)


def _deviation(edge, span, t0, t1) -> float:
    """The largest distance of sampled points of `span` from `edge` between t0 and t1."""
    worst = 0.0
    for u in (0.125, 0.25, 0.375, 0.5, 0.625, 0.75, 0.875):
        a, b, c, d = ((1 - u) ** 3, 3 * u * (1 - u) ** 2, 3 * u * u * (1 - u), u ** 3)
        q = tuple(a * span[0][i] + b * span[1][i] + c * span[2][i] + d * span[3][i]
                  for i in range(3))
        t = t0 + (t1 - t0) * u
        for _ in range(4):      # Newton: the nearest point of the edge
            off = [p - q[i] for i, p in enumerate(_xyz(edge.valueAt(t)))]
            der = _xyz(edge.derivative1At(t))
            den = sum(x * x for x in der)
            if den <= 0.0:
                break
            t = min(t1, max(t0, t - sum(o * x for o, x in zip(off, der)) / den))
        worst = max(worst, math.dist(q, _xyz(edge.valueAt(t))))
    return worst


def _fit(edge, t0, t1, arc, tol, depth=0) -> list:
    """Cubics over t0..t1 of `edge`, halved until within `tol` (None: one cubic)."""
    span = _span(edge, t0, t1, arc)
    if tol is None or depth >= _MAX_SPLITS or _deviation(edge, span, t0, t1) <= tol:
        return [span]
    mid = 0.5 * (t0 + t1)
    return (_fit(edge, t0, mid, arc, tol, depth + 1)
            + _fit(edge, mid, t1, arc, tol, depth + 1))


def _edge_spans(edge, tol) -> list:
    """Cubic Bezier segments of one edge, in its own parameter direction. `tol` None keeps a
    circle or ellipse at one cubic per quarter turn."""
    kind = type(edge.Curve).__name__
    t0, t1 = edge.FirstParameter, edge.LastParameter
    if kind in _LINE_EDGES:
        p0, p3 = _xyz(edge.valueAt(t0)), _xyz(edge.valueAt(t1))
        return [(p0, _lerp(p0, p3, 1.0 / 3.0), _lerp(p0, p3, 2.0 / 3.0), p3)]
    if kind in _ARC_EDGES:
        n = max(1, int(math.ceil((t1 - t0) / (0.5 * math.pi) - 1e-6)))
        step = (t1 - t0) / n
        return [s for i in range(n)
                for s in _fit(edge, t0 + i * step, t0 + (i + 1) * step, True, tol)]
    # A Bezier comes out exact in one cubic; a B-spline is halved as often as it needs.
    return _fit(edge, t0, t1, False, SPLINE_TOL_MM if tol is None else tol)


def _wire_segments(wire, tol) -> list:
    """The cubic segments of `wire`, head to tail."""
    edges = list(getattr(wire, "OrderedEdges", None) or wire.Edges)
    runs = [_edge_spans(e, tol) for e in edges]
    out: list = []
    for i, run in enumerate(runs):
        ends = (run[0][0], run[-1][3])
        if out:
            turn = math.dist(ends[1], out[-1][3]) < math.dist(ends[0], out[-1][3])
        elif len(runs) > 1:
            near = lambda p: min(math.dist(p, runs[1][0][0]), math.dist(p, runs[1][-1][3]))
            turn = near(ends[0]) < near(ends[1])
        else:
            turn = False
        if turn:
            run = [tuple(reversed(s)) for s in reversed(run)]
        out.extend(run)
    return out


def _graph_of(obj) -> dict[str, Any] | None:
    raw = getattr(obj, "FieldGraphJson", "") or ""
    if not raw:
        return None
    try:
        graph = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return graph if isinstance(graph, dict) else None


def _built_shape(graph, ctx, label):
    """The Part shape a 2D graph builds, its layers merged. ValueError when it builds none."""
    from freecad.fields.core.graph.design_field_bridge import (
        register_design_nodes_in_field_registry)
    from freecad.fields.core.graph.field_compiler import compile_field_graph
    from freecad.fields.core.graph.layer_stack import LayerStack

    register_design_nodes_in_field_registry()
    res = compile_field_graph(graph, ctx, output_type="shape_2d_output")
    if res.error or res.field is None:
        raise ValueError(f"{label}: {res.error or 'the 2D shape is empty'}")
    shape = res.field.shape
    return shape.flat if isinstance(shape, LayerStack) else shape


_PREVIEW_STEPS = 8      # points per curved piece (a quarter of a circle)


def _sampled(span) -> list:
    """Points along one cubic, without its first: the end alone when it is straight."""
    a, b, c, d = span
    chord = [d[k] - a[k] for k in range(3)]
    size = math.sqrt(sum(x * x for x in chord))
    if size > 0.0:
        off = 0.0
        for p in (b, c):
            v = [p[k] - a[k] for k in range(3)]
            t = sum(x * y for x, y in zip(v, chord)) / (size * size)
            off = max(off, math.dist(v, [x * t for x in chord]))
        if off < 1e-6 * size:
            return [d]
    out = []
    for i in range(1, _PREVIEW_STEPS + 1):
        u = i / _PREVIEW_STEPS
        w = ((1 - u) ** 3, 3 * u * (1 - u) ** 2, 3 * u * u * (1 - u), u ** 3)
        out.append(tuple(sum(k * p[j] for k, p in zip(w, span)) for j in range(3)))
    return out


def outline_points_2d(node_type: str, params: dict[str, Any], document=None) -> list:
    """The outline a 2D node of `node_type` draws with `params`: one [(u, v), ...] per wire, on
    its own plane. For a preview: nothing is added to `document`. ValueError when it draws none."""
    from freecad.fields.core.graph.field_node import FieldGraphContext

    if "filled" in params:
        params = {**params, "filled": False}    # the same outline, without building a face
    shape = _built_shape(create_shape_2d_graph(node_type, params),
                         FieldGraphContext(document=document), node_type)
    out = []
    for wire in (getattr(shape, "Wires", None) or []):
        spans = _wire_segments(wire, None)
        if spans:
            points = [spans[0][0]] + [p for s in spans for p in _sampled(s)]
            out.append([(p[0], p[1]) for p in points])
    return out


def shape_2d_splines(obj, tol: float | None = SPLINE_TOL_MM, visited=None) -> list:
    """One world-space Spline per wire of the 2D shape `obj`, labelled with its Label.

    Built from the graph, not from `obj.Shape`, so it is current before a recompute. Lines,
    arcs and Beziers become cubics within `tol` mm of the wire; `tol` None keeps arcs at one
    cubic per quarter turn (as few points as the shape needs).

    Raises:
        ValueError: the graph does not build, or it draws no outline.
    """
    from freecad.fields.core.graph.field_node import FieldGraphContext
    from freecad.fields.core.graph.geometry_values import Spline, TransformValue

    label = getattr(obj, "Label", "?")
    graph = _graph_of(obj)
    if graph is None:
        raise ValueError(f"{label!r} is not a 2D shape")
    placement = getattr(obj, "Placement", None)
    ctx = FieldGraphContext(
        frame=None if placement is None else TransformValue.of(placement),
        document=getattr(obj, "Document", None), owner=obj,
        visited_objects=set(visited or ()) | {obj.Name})
    shape = _built_shape(graph, ctx, label)

    def world(p):
        if placement is None:
            return p
        return _xyz(placement.multVec(FreeCAD.Vector(*p)))

    splines = []
    for wire in (getattr(shape, "Wires", None) or []):
        segments = tuple(tuple(world(p) for p in s) for s in _wire_segments(wire, tol))
        if segments:
            splines.append(Spline(segments, bool(wire.isClosed()), label))
    if not splines:
        raise ValueError(f"{label}: the 2D shape has no outline")
    return splines


def create_shape_2d_graph(
    node_type: str,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a minimal Fields graph with one 2D node wired into ``shape_2d_output``."""
    return {
        "nodes": [
            {"id": "n1", "type": node_type, "params": dict(params or {})},
            {"id": "out", "type": "shape_2d_output", "params": {}},
        ],
        "wires": [
            {
                "from_node": "n1",
                "from_socket": "Shape",
                "to_node": "out",
                "to_socket": "Shape2D",
            }
        ],
    }


def _next_id(graph: dict[str, Any], prefix: str) -> str:
    existing = {n.get("id") for n in graph.get("nodes", []) if isinstance(n, dict)}
    idx = 1
    while f"{prefix}_{idx}" in existing:
        idx += 1
    return f"{prefix}_{idx}"


def add_2d_op_to_graph(
    graph: dict[str, Any],
    op_type: str,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Insert ``op_type`` between whatever feeds ``out.Shape2D`` and ``out.Shape2D``."""
    updated = copy.deepcopy(graph)
    wires = updated.setdefault("wires", [])
    incoming = [w for w in wires if w.get("to_node") == "out" and w.get("to_socket") == "Shape2D"]
    if not incoming:
        raise ValueError("Graph has no wire feeding out.Shape2D")
    last_wire = incoming[-1]
    src_node = last_wire["from_node"]
    src_sock = last_wire["from_socket"]
    wires.remove(last_wire)

    op_id = _next_id(updated, op_type)
    updated.setdefault("nodes", []).append(
        {"id": op_id, "type": op_type, "params": dict(params or {})}
    )
    wires.append(
        {
            "from_node": src_node,
            "from_socket": src_sock,
            "to_node": op_id,
            "to_socket": "Shape",
        }
    )
    wires.append(
        {
            "from_node": op_id,
            "from_socket": "Shape",
            "to_node": "out",
            "to_socket": "Shape2D",
        }
    )
    return updated
