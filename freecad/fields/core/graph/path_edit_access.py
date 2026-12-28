# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Point edits on a 2D shape's paths: the Fillet and Trim tools' graph work.

A 2D shape graph is a source node, then single-input ops, then ``out`` (shape_2d_output).
An edit turns the source into a ``paths_2d`` node (silently, from a ``path_2d`` or any
primitive ``primitive_to_path_params`` knows) and edits its paths. Ops after the source stay.
Coordinates are the source's: the shape object's local 2D frame. Pure: no FreeCAD imports.
"""

from __future__ import annotations

import copy
from typing import Any, Sequence

PATHS_NODE = "paths_2d"
OUT_ID = "out"


def source_node_id(graph: dict[str, Any]) -> str:
    """The id of the node at the head of the chain feeding ``out.Shape2D``.

    Raises:
        ValueError: nothing feeds ``out.Shape2D``, or the chain loops.
    """
    wires = graph.get("wires", [])

    def feeder(node_id: str, socket: str) -> str | None:
        for w in wires:
            if w.get("to_node") == node_id and w.get("to_socket") == socket:
                return w.get("from_node")
        return None

    cur = feeder(OUT_ID, "Shape2D")
    if cur is None:
        raise ValueError("The shape's graph has no wire feeding out.Shape2D.")
    seen = set()
    while True:
        if cur in seen:
            raise ValueError("The shape's graph loops.")
        seen.add(cur)
        up = feeder(cur, "Shape")
        if up is None:
            return cur
        cur = up


def _node(graph: dict[str, Any], node_id: str) -> dict[str, Any]:
    return next(n for n in graph.get("nodes", []) if n.get("id") == node_id)


def editable_paths(graph: dict[str, Any]) -> tuple[dict[str, Any], str, list[dict[str, Any]]]:
    """``(new graph, source id, paths)``: ``graph`` with its source turned into a ``paths_2d``
    node (same id and wires), and a copy of that node's paths. ``graph`` is not changed.

    Raises:
        ValueError: the source is a node that has no path form (text, vine, ...).
    """
    from freecad.fields.core.sdf.sdf2d.path_math import primitive_to_path_params

    new = copy.deepcopy(graph)
    sid = source_node_id(new)
    node = _node(new, sid)
    ntype, params = node.get("type"), node.get("params") or {}
    if ntype == PATHS_NODE:
        paths = params.get("paths") or []
    elif ntype == "path_2d":
        paths = [dict(params)]
    else:
        try:
            paths = [primitive_to_path_params(ntype, params)]
        except ValueError as exc:
            raise ValueError(f"A {ntype!r} shape can't be edited as a path: {exc}") from exc
    paths = [{"filled": False, **p} for p in copy.deepcopy(paths)]
    node["type"] = PATHS_NODE
    node["params"] = {"paths": copy.deepcopy(paths)}
    return new, sid, paths


def with_paths(graph: dict[str, Any], node_id: str, paths: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """A copy of ``graph`` whose ``paths_2d`` node ``node_id`` holds ``paths``."""
    new = copy.deepcopy(graph)
    _node(new, node_id)["params"] = {"paths": copy.deepcopy(list(paths))}
    return new


def fillet_at(
    paths: Sequence[dict[str, Any]],
    x: float,
    y: float,
    radius: float,
    fillet_type: str = "normal",
    hit_radius: float = 5.0,
) -> tuple[list[dict[str, Any]] | None, str]:
    """Fillet the corner nearest ``(x, y)``, or remove the fillet arc there.

    Returns ``(new paths, "")``, or ``(None, reason)`` when nothing there can be filleted.
    """
    from freecad.fields.core.sdf.sdf2d import fillet_math

    target = fillet_math.find_fillet_target(list(paths), x, y, hit_radius=hit_radius)
    if target is None:
        return None, "No corner or fillet near the cursor."
    path = paths[target.path_index]
    if target.kind == "arc":
        res = fillet_math.compute_remove_fillet(path, target.element_index)
    else:
        res = fillet_math.compute_corner_fillet(
            path, target.element_index, float(radius), fillet_type,
            prefer_prev_leg=target.prefer_prev_leg)
    if not res.valid or res.path_params is None:
        return None, res.reason or "That corner can't be filleted."
    out = [copy.deepcopy(p) for p in paths]
    out[target.path_index] = {**path, **res.path_params}
    return out, ""


def fillet_preview(
    paths: Sequence[dict[str, Any]],
    x: float,
    y: float,
    radius: float,
    fillet_type: str = "normal",
    hit_radius: float = 5.0,
) -> list[tuple[float, float]]:
    """The polyline to highlight under ``(x, y)``: the fillet's preview arc, or []."""
    from freecad.fields.core.sdf.sdf2d import fillet_math

    target = fillet_math.find_fillet_target(list(paths), x, y, hit_radius=hit_radius)
    if target is None:
        return []
    path = paths[target.path_index]
    if target.kind == "arc":
        res = fillet_math.compute_remove_fillet(path, target.element_index)
    else:
        res = fillet_math.compute_corner_fillet(
            path, target.element_index, float(radius), fillet_type,
            prefer_prev_leg=target.prefer_prev_leg)
    if not res.valid or not res.preview_polylines:
        return []
    return [tuple(p) for p in res.preview_polylines[0]]


def corner_at(paths: Sequence[dict[str, Any]], x: float, y: float, hit_radius: float = 5.0):
    """``(path index, node index)`` of the sharp corner nearest ``(x, y)``, or None."""
    from freecad.fields.core.sdf.sdf2d import fillet_math

    target = fillet_math.find_fillet_target(list(paths), x, y, hit_radius=hit_radius)
    if target is None or target.kind != "corner":
        return None
    return target.path_index, target.element_index


def drag_radius(
    paths: Sequence[dict[str, Any]], corner: tuple[int, int], x: float, y: float, fillet_type: str = "normal",
) -> float:
    """The radius whose arc passes under ``(x, y)`` for the corner ``corner``."""
    from freecad.fields.core.sdf.sdf2d import fillet_math

    p_idx, n_idx = corner
    return fillet_math.compute_drag_radius_for_corner(paths[p_idx], n_idx, (x, y), fillet_type)


def trim_at(
    paths: Sequence[dict[str, Any]],
    x: float,
    y: float,
    cutters: Sequence[dict[str, Any]] = (),
    auto_rejoin: bool = True,
    hit_radius: float = 3.0,
) -> tuple[list[dict[str, Any]] | None, str]:
    """Trim the span of ``paths`` nearest ``(x, y)`` back to where it crosses ``paths`` or
    ``cutters``; the cutters are never changed. With ``auto_rejoin`` the trimmed paths' touching
    ends are joined again. Returns ``(new paths, "")``, or ``(None, reason)``.
    """
    from freecad.fields.core.sdf.sdf2d import trim_math

    n = len(paths)
    result, did = trim_math.trim_span_at_point(
        list(paths) + list(cutters), x, y, hit_radius=hit_radius, auto_rejoin=False, targets=n)
    if not did:
        return None, "No segment near the cursor."
    kept = result[: len(result) - len(cutters)]
    if auto_rejoin:
        kept, _ = trim_math.join_open_paths(kept, tolerance=0.05, mode="move")
    if not kept:
        return None, "Trimming that segment would leave nothing; delete the shape instead."
    return kept, ""


def _nearest_span(paths, x, y, hit_radius):
    """``(distance, path idx, span idx, t, geom)`` of the span nearest ``(x, y)`` within
    ``hit_radius``, or None (the same search ``trim_span_at_point`` makes)."""
    from freecad.fields.core.sdf.sdf2d import trim_math

    best = None
    for p_idx, path in enumerate(paths):
        closed = bool(path.get("closed", False))
        for s_idx in range(len(path["spans"])):
            geom = trim_math.span_geom_from_path(path["nodes"], path["spans"], s_idx, closed)
            d, t = trim_math._closest_point_on_geom(geom, x, y)
            if d <= hit_radius and (best is None or d < best[0]):
                best = (d, p_idx, s_idx, t, geom)
    return best


def trim_distance(paths, x, y, hit_radius=3.0):
    """How far ``(x, y)`` is from the nearest span of ``paths``, or None beyond ``hit_radius``."""
    best = _nearest_span(paths, x, y, hit_radius)
    return None if best is None else best[0]


def fillet_distance(paths, x, y, hit_radius=5.0):
    """How far ``(x, y)`` is from the nearest corner or fillet arc, or None beyond ``hit_radius``."""
    from freecad.fields.core.sdf.sdf2d import fillet_math

    target = fillet_math.find_fillet_target(list(paths), x, y, hit_radius=hit_radius)
    return None if target is None else target.distance


def trim_preview(
    paths: Sequence[dict[str, Any]],
    x: float,
    y: float,
    cutters: Sequence[dict[str, Any]] = (),
    hit_radius: float = 3.0,
) -> list[tuple[float, float]]:
    """The piece of span a click at ``(x, y)`` would remove, as a polyline, or []."""
    from freecad.fields.core.sdf.sdf2d import trim_math

    best = _nearest_span(paths, x, y, hit_radius)
    if best is None:
        return []
    _, p_idx, s_idx, t_click, geom = best
    ts = trim_math.find_all_span_intersections(list(paths) + list(cutters), p_idx, s_idx)
    t0 = max((t for t in ts if t < t_click), default=0.0)
    t1 = min((t for t in ts if t > t_click), default=1.0)
    piece = trim_math._subspan(geom, t0, t1)
    return [tuple(pt) for _t, pt in trim_math._sample_geom_polyline(piece, 0.05)]
