# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Pure-Python 2D path & cubic Bezier math helpers (zero FreeCAD/Qt imports)."""

from __future__ import annotations

import copy
import math
from typing import Any, Sequence

ALLOWED_SPAN_TYPES: tuple[str, ...] = ("line", "bezier", "arc")

# Standard 4-segment cubic Bezier circle approximation constant: 4 * (sqrt(2) - 1) / 3
KAPPA: float = 0.5522847498307936


def _is_finite_number(value: Any) -> bool:
    """Return True if ``value`` is a finite int or float (excluding bool)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _validate_handle(handle: Any, label: str) -> None:
    """Validate an optional ``[hx, hy]`` Bezier handle."""
    if handle is None:
        return
    if isinstance(handle, (str, bytes)) or not isinstance(handle, (list, tuple)) or len(handle) != 2:
        raise ValueError(f"{label} must be None or a [x, y] pair.")
    if not (_is_finite_number(handle[0]) and _is_finite_number(handle[1])):
        raise ValueError(f"{label} coordinates must be finite numbers.")


def _clone_nodes(nodes: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return a deep-enough copy of a node list so callers' dicts are never mutated."""
    cloned: list[dict[str, Any]] = []
    for node in nodes:
        item = dict(node)
        if item.get("h_in") is not None:
            item["h_in"] = [float(item["h_in"][0]), float(item["h_in"][1])]
        if item.get("h_out") is not None:
            item["h_out"] = [float(item["h_out"][0]), float(item["h_out"][1])]
        cloned.append(item)
    return cloned


def validate_path_data(
    nodes: list[dict[str, Any]],
    spans: list[dict[str, Any]],
    closed: bool,
) -> None:
    """Validate ``path_2d`` nodes, spans, and closed flag.

    Raises ``ValueError`` on invalid node count (``< 2`` open, ``< 3`` closed),
    mismatched ``len(spans)`` (``N - 1`` open, ``N`` closed), unknown span type,
    or non-numeric coordinates.
    """
    if not isinstance(nodes, (list, tuple)):
        raise ValueError("nodes must be a list of node dicts.")
    if not isinstance(spans, (list, tuple)):
        raise ValueError("spans must be a list of span dicts.")

    min_nodes = 3 if closed else 2
    if len(nodes) < min_nodes:
        kind = "closed" if closed else "open"
        raise ValueError(
            f"A {kind} path requires at least {min_nodes} nodes, got {len(nodes)}."
        )

    expected_spans = len(nodes) if closed else len(nodes) - 1
    if len(spans) != expected_spans:
        raise ValueError(
            f"Expected {expected_spans} spans for {len(nodes)} nodes "
            f"(closed={closed}), got {len(spans)}."
        )

    for idx, node in enumerate(nodes):
        if not isinstance(node, dict):
            raise ValueError(f"Node[{idx}] must be a dict.")
        if "x" not in node or "y" not in node:
            raise ValueError(f"Node[{idx}] must contain 'x' and 'y'.")
        if not (_is_finite_number(node["x"]) and _is_finite_number(node["y"])):
            raise ValueError(f"Node[{idx}] coordinates must be finite numbers.")
        _validate_handle(node.get("h_in"), f"Node[{idx}].h_in")
        _validate_handle(node.get("h_out"), f"Node[{idx}].h_out")

    for idx, span in enumerate(spans):
        if not isinstance(span, dict):
            raise ValueError(f"Span[{idx}] must be a dict.")
        span_type = span.get("type")
        if span_type not in ALLOWED_SPAN_TYPES:
            raise ValueError(
                f"Span[{idx}] has unknown type {span_type!r}; "
                f"allowed: {ALLOWED_SPAN_TYPES}."
            )


def eval_cubic_bezier(
    p0: Sequence[float],
    p1: Sequence[float],
    p2: Sequence[float],
    p3: Sequence[float],
    t: float,
) -> tuple[float, float]:
    """Evaluate a 2D cubic Bezier curve at parameter ``t`` in ``[0.0, 1.0]``."""
    tf = float(t)
    u = 1.0 - tf
    u2 = u * u
    t2 = tf * tf
    b0 = u2 * u
    b1 = 3.0 * u2 * tf
    b2 = 3.0 * u * t2
    b3 = t2 * tf
    x = b0 * p0[0] + b1 * p1[0] + b2 * p2[0] + b3 * p3[0]
    y = b0 * p0[1] + b1 * p1[1] + b2 * p2[1] + b3 * p3[1]
    return (float(x), float(y))


def sample_cubic_bezier(
    p0: Sequence[float],
    p1: Sequence[float],
    p2: Sequence[float],
    p3: Sequence[float],
    steps: int = 16,
) -> list[tuple[float, float]]:
    """Sample a 2D cubic Bezier curve into ``steps + 1`` points.

    Raises ``ValueError`` if ``steps < 1``.
    """
    if isinstance(steps, bool) or not isinstance(steps, int) or steps < 1:
        raise ValueError(f"steps must be an integer >= 1, got {steps!r}.")
    return [eval_cubic_bezier(p0, p1, p2, p3, i / steps) for i in range(steps + 1)]


def hit_test_bezier_handle(
    nodes: list[dict[str, Any]],
    px: float,
    py: float,
    radius: float,
) -> tuple[int, str] | None:
    """Return ``(node_index, "h_in" | "h_out")`` for the closest handle within ``radius``.

    Distance check is inclusive (``<= radius``). Returns ``None`` if no handle hits.
    """
    if not _is_finite_number(radius) or radius < 0.0:
        raise ValueError(f"radius must be a non-negative finite number, got {radius!r}.")

    best: tuple[int, str] | None = None
    best_dist = float("inf")
    for idx, node in enumerate(nodes):
        for which in ("h_in", "h_out"):
            handle = node.get(which)
            if handle is None:
                continue
            dist = math.hypot(float(handle[0]) - px, float(handle[1]) - py)
            if dist <= radius and dist < best_dist:
                best = (idx, which)
                best_dist = dist
    return best


def move_path_vertex(
    nodes: list[dict[str, Any]],
    idx: int,
    new_x: float,
    new_y: float,
) -> list[dict[str, Any]]:
    """Translate ``nodes[idx]`` to ``(new_x, new_y)`` and shift its handles by ``(dx, dy)``.

    Returns a new list of node dicts. Raises ``IndexError`` on invalid ``idx``.
    """
    if idx < 0 or idx >= len(nodes):
        raise IndexError(f"Node index {idx} out of range for {len(nodes)} nodes.")

    result = _clone_nodes(nodes)
    node = result[idx]
    nx = float(new_x)
    ny = float(new_y)
    dx = nx - float(node["x"])
    dy = ny - float(node["y"])
    node["x"] = nx
    node["y"] = ny
    for which in ("h_in", "h_out"):
        handle = node.get(which)
        if handle is not None:
            node[which] = [handle[0] + dx, handle[1] + dy]
    return result


def move_path_handle(
    nodes: list[dict[str, Any]],
    idx: int,
    which: str,
    new_x: float,
    new_y: float,
) -> list[dict[str, Any]]:
    """Move ``"h_in"`` or ``"h_out"`` on ``nodes[idx]``.

    If ``nodes[idx]["smooth"]`` is ``True`` and the opposite handle exists (not ``None``),
    mirrors the opposite handle collinearly across ``(x, y)`` preserving the opposite
    handle's length. Raises ``ValueError`` if ``which`` is not ``"h_in"`` or ``"h_out"``,
    and ``IndexError`` on invalid ``idx``.
    """
    if which not in ("h_in", "h_out"):
        raise ValueError(f"Handle must be 'h_in' or 'h_out', got {which!r}.")
    if idx < 0 or idx >= len(nodes):
        raise IndexError(f"Node index {idx} out of range for {len(nodes)} nodes.")

    result = _clone_nodes(nodes)
    node = result[idx]
    nx = float(new_x)
    ny = float(new_y)
    node[which] = [nx, ny]

    if node.get("smooth", False):
        other = "h_out" if which == "h_in" else "h_in"
        other_handle = node.get(other)
        if other_handle is not None:
            vx = float(node["x"])
            vy = float(node["y"])
            dx = nx - vx
            dy = ny - vy
            dist = math.hypot(dx, dy)
            if dist > 1e-12:
                other_len = math.hypot(other_handle[0] - vx, other_handle[1] - vy)
                node[other] = [
                    vx - (dx / dist) * other_len,
                    vy - (dy / dist) * other_len,
                ]
    return result


def set_node_continuity(
    nodes: list[dict[str, Any]],
    idx: int,
    smooth: bool,
) -> list[dict[str, Any]]:
    """Set ``nodes[idx]["smooth"] = smooth``.

    When switching to ``True`` and both ``h_in`` and ``h_out`` are present, aligns
    ``h_in`` opposite ``h_out`` preserving ``h_in``'s length.
    """
    if idx < 0 or idx >= len(nodes):
        raise IndexError(f"Node index {idx} out of range for {len(nodes)} nodes.")

    result = _clone_nodes(nodes)
    node = result[idx]
    is_smooth = bool(smooth)
    node["smooth"] = is_smooth

    if is_smooth and node.get("h_in") is not None and node.get("h_out") is not None:
        vx = float(node["x"])
        vy = float(node["y"])
        ho = node["h_out"]
        hi = node["h_in"]
        dx = ho[0] - vx
        dy = ho[1] - vy
        out_len = math.hypot(dx, dy)
        if out_len > 1e-12:
            in_len = math.hypot(hi[0] - vx, hi[1] - vy)
            node["h_in"] = [
                vx - (dx / out_len) * in_len,
                vy - (dy / out_len) * in_len,
            ]
    return result


def convert_span_to_bezier(
    nodes: list[dict[str, Any]],
    spans: list[dict[str, Any]],
    span_idx: int,
    closed: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Convert ``spans[span_idx]`` to ``"bezier"`` and initialize missing handles at 1/3 and 2/3."""
    if span_idx < 0 or span_idx >= len(spans):
        raise IndexError(f"Span index {span_idx} out of range for {len(spans)} spans.")
    if not closed and span_idx + 1 >= len(nodes):
        raise IndexError(f"Span index {span_idx} has no end node in open path.")

    new_nodes = _clone_nodes(nodes)
    new_spans = [copy.deepcopy(s) for s in spans]

    start_idx = span_idx
    end_idx = (span_idx + 1) % len(new_nodes)

    new_spans[span_idx]["type"] = "bezier"
    start_node = new_nodes[start_idx]
    end_node = new_nodes[end_idx]

    sx, sy = float(start_node["x"]), float(start_node["y"])
    ex, ey = float(end_node["x"]), float(end_node["y"])

    if start_node.get("h_out") is None:
        start_node["h_out"] = [sx + (ex - sx) / 3.0, sy + (ey - sy) / 3.0]
    if end_node.get("h_in") is None:
        end_node["h_in"] = [sx + (ex - sx) * (2.0 / 3.0), sy + (ey - sy) * (2.0 / 3.0)]

    return (new_nodes, new_spans)


def convert_span_to_line(
    nodes: list[dict[str, Any]],
    spans: list[dict[str, Any]],
    span_idx: int,
    closed: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Convert ``spans[span_idx]`` to ``"line"`` and clear ``start.h_out`` and ``end.h_in``."""
    if span_idx < 0 or span_idx >= len(spans):
        raise IndexError(f"Span index {span_idx} out of range for {len(spans)} spans.")
    if not closed and span_idx + 1 >= len(nodes):
        raise IndexError(f"Span index {span_idx} has no end node in open path.")

    new_nodes = _clone_nodes(nodes)
    new_spans = [copy.deepcopy(s) for s in spans]

    start_idx = span_idx
    end_idx = (span_idx + 1) % len(new_nodes)

    new_spans[span_idx]["type"] = "line"
    new_nodes[start_idx]["h_out"] = None
    new_nodes[end_idx]["h_in"] = None

    return (new_nodes, new_spans)


def convert_span_to_arc(
    nodes: list[dict[str, Any]],
    spans: list[dict[str, Any]],
    span_idx: int,
    closed: bool,
    bulge: float = 0.25,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Convert ``spans[span_idx]`` to ``"arc"`` with a perpendicular midpoint offset.

    Sets ``spans[span_idx] = {"type": "arc", "mid": [mx, my]}`` where ``mid`` is
    offset perpendicular to the chord by ``bulge * chord_len``, and clears
    ``start["h_out"]`` and ``end["h_in"]``. Raises ``IndexError`` on invalid
    ``span_idx``.
    """
    if span_idx < 0 or span_idx >= len(spans):
        raise IndexError(f"Span index {span_idx} out of range for {len(spans)} spans.")
    if not closed and span_idx + 1 >= len(nodes):
        raise IndexError(f"Span index {span_idx} has no end node in open path.")

    new_nodes = _clone_nodes(nodes)
    new_spans = [copy.deepcopy(s) for s in spans]

    start_idx = span_idx
    end_idx = (span_idx + 1) % len(new_nodes)

    sx, sy = float(new_nodes[start_idx]["x"]), float(new_nodes[start_idx]["y"])
    ex, ey = float(new_nodes[end_idx]["x"]), float(new_nodes[end_idx]["y"])
    dx = ex - sx
    dy = ey - sy
    bf = float(bulge)
    mx = 0.5 * (sx + ex) - dy * bf
    my = 0.5 * (sy + ey) + dx * bf

    new_spans[span_idx] = {"type": "arc", "mid": [mx, my]}
    new_nodes[start_idx]["h_out"] = None
    new_nodes[end_idx]["h_in"] = None

    return (new_nodes, new_spans)


def move_arc_span_midpoint(
    spans: list[dict[str, Any]],
    span_idx: int,
    new_x: float,
    new_y: float,
) -> list[dict[str, Any]]:
    """Update ``spans[span_idx]["mid"]`` to ``[float(new_x), float(new_y)]``.

    Raises ``IndexError`` on invalid ``span_idx`` and ``ValueError`` if the
    target span is not of type ``"arc"``.
    """
    if span_idx < 0 or span_idx >= len(spans):
        raise IndexError(f"Span index {span_idx} out of range for {len(spans)} spans.")
    if spans[span_idx].get("type") != "arc":
        raise ValueError(
            f"Span[{span_idx}] has type {spans[span_idx].get('type')!r}, expected 'arc'."
        )

    new_spans = [copy.deepcopy(s) for s in spans]
    new_spans[span_idx]["mid"] = [float(new_x), float(new_y)]
    return new_spans


def hit_test_arc_midpoint(
    spans: list[dict[str, Any]],
    px: float,
    py: float,
    radius: float,
) -> int | None:
    """Return the index of the closest ``"arc"`` span whose ``"mid"`` is within ``radius``."""
    if not _is_finite_number(radius) or radius < 0.0:
        raise ValueError(f"radius must be a non-negative finite number, got {radius!r}.")

    best_idx: int | None = None
    best_dist = float("inf")
    for idx, span in enumerate(spans):
        if span.get("type") != "arc":
            continue
        mid = span.get("mid")
        if mid is None or not isinstance(mid, (list, tuple)) or len(mid) != 2:
            continue
        dist = math.hypot(float(mid[0]) - px, float(mid[1]) - py)
        if dist <= radius and dist < best_dist:
            best_idx = idx
            best_dist = dist
    return best_idx


def sample_arc_span(
    p0: Sequence[float],
    mid: Sequence[float],
    p1: Sequence[float],
    steps: int = 16,
) -> list[tuple[float, float]]:
    """Sample ``steps + 1`` points along the circular arc through ``(p0, mid, p1)``.

    Falls back to ``[(x0, y0), (x1, y1)]`` if the three points are collinear.
    Raises ``ValueError`` if ``steps < 1``.
    """
    if isinstance(steps, bool) or not isinstance(steps, int) or steps < 1:
        raise ValueError(f"steps must be an integer >= 1, got {steps!r}.")

    x1, y1 = float(p0[0]), float(p0[1])
    x2, y2 = float(mid[0]), float(mid[1])
    x3, y3 = float(p1[0]), float(p1[1])

    denom = 2.0 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(denom) <= 1e-12:
        return [(x1, y1), (x3, y3)]

    s1 = x1 * x1 + y1 * y1
    s2 = x2 * x2 + y2 * y2
    s3 = x3 * x3 + y3 * y3
    ux = (s1 * (y2 - y3) + s2 * (y3 - y1) + s3 * (y1 - y2)) / denom
    uy = (s1 * (x3 - x2) + s2 * (x1 - x3) + s3 * (x2 - x1)) / denom
    radius = math.hypot(x1 - ux, y1 - uy)
    if radius <= 1e-12:
        return [(x1, y1), (x3, y3)]

    a0 = math.atan2(y1 - uy, x1 - ux)
    am = math.atan2(y2 - uy, x2 - ux)
    a1 = math.atan2(y3 - uy, x3 - ux)

    two_pi = 2.0 * math.pi
    ccw_m = (am - a0) % two_pi
    ccw_1 = (a1 - a0) % two_pi
    sweep = ccw_1 if ccw_m < ccw_1 else (ccw_1 - two_pi)

    pts: list[tuple[float, float]] = []
    for i in range(steps + 1):
        if i == 0:
            pts.append((x1, y1))
        elif i == steps:
            pts.append((x3, y3))
        else:
            ang = a0 + sweep * (i / steps)
            pts.append((ux + radius * math.cos(ang), uy + radius * math.sin(ang)))
    return pts


def set_path_start_node(
    nodes: list[dict[str, Any]],
    spans: list[dict[str, Any]],
    closed: bool,
    new_start_idx: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Rotate ``nodes`` and ``spans`` on a closed path so ``new_start_idx`` becomes index 0.

    Raises ``ValueError`` if ``not closed`` and ``IndexError`` if ``new_start_idx``
    is out of range.
    """
    if not closed:
        raise ValueError("Cannot set start node on an open path.")
    if new_start_idx < 0 or new_start_idx >= len(nodes):
        raise IndexError(
            f"Start node index {new_start_idx} out of range for {len(nodes)} nodes."
        )

    new_nodes = _clone_nodes(nodes)
    new_spans = [copy.deepcopy(s) for s in spans]
    rotated_nodes = new_nodes[new_start_idx:] + new_nodes[:new_start_idx]
    rotated_spans = new_spans[new_start_idx:] + new_spans[:new_start_idx]
    return (rotated_nodes, rotated_spans)


def split_path_at_node(
    nodes: list[dict[str, Any]],
    spans: list[dict[str, Any]],
    closed: bool,
    split_idx: int,
) -> list[dict[str, Any]]:
    """Split a path at vertex ``split_idx``.

    - If ``closed``: opens the path at ``split_idx``, returning a single open
      path dict with ``len(nodes) == N + 1`` and ``len(spans) == N``.
    - If open: splits at interior vertex ``0 < split_idx < len(nodes) - 1``
      into ``[left_path, right_path]``.

    Raises ``IndexError`` if ``split_idx`` is out of range, or ``ValueError``
    if ``split_idx`` is an endpoint of an open path.
    """
    if split_idx < 0 or split_idx >= len(nodes):
        raise IndexError(
            f"Split node index {split_idx} out of range for {len(nodes)} nodes."
        )

    if closed:
        rot_nodes, rot_spans = set_path_start_node(nodes, spans, True, split_idx)
        end_node = copy.deepcopy(rot_nodes[0])
        rot_nodes[0]["h_in"] = None
        end_node["h_out"] = None
        rot_nodes.append(end_node)
        return [
            {
                "nodes": rot_nodes,
                "spans": rot_spans,
                "closed": False,
                "filled": False,
            }
        ]

    if split_idx == 0 or split_idx == len(nodes) - 1:
        raise ValueError(
            f"Cannot split an open path at endpoint index {split_idx}."
        )

    left_nodes = _clone_nodes(nodes[: split_idx + 1])
    left_nodes[-1]["h_out"] = None
    left_spans = [copy.deepcopy(s) for s in spans[:split_idx]]

    right_nodes = _clone_nodes(nodes[split_idx:])
    right_nodes[0]["h_in"] = None
    right_spans = [copy.deepcopy(s) for s in spans[split_idx:]]

    return [
        {
            "nodes": left_nodes,
            "spans": left_spans,
            "closed": False,
            "filled": False,
        },
        {
            "nodes": right_nodes,
            "spans": right_spans,
            "closed": False,
            "filled": False,
        },
    ]


def _make_corner_node(x: float, y: float) -> dict[str, Any]:
    """Build a corner node dict with no Bezier handles."""
    return {
        "x": float(x),
        "y": float(y),
        "smooth": False,
        "h_in": None,
        "h_out": None,
    }


def _ellipse_path_params(
    cx: float,
    cy: float,
    rx: float,
    ry: float,
    filled: bool,
) -> dict[str, Any]:
    """Build a 4-arc cubic Bezier approximation of an axis-aligned ellipse/circle."""
    if rx <= 0.0 or ry <= 0.0:
        raise ValueError("Ellipse/circle radii must be positive.")
    kx = KAPPA * rx
    ky = KAPPA * ry
    nodes = [
        {
            "x": cx + rx,
            "y": cy,
            "smooth": True,
            "h_in": [cx + rx, cy - ky],
            "h_out": [cx + rx, cy + ky],
        },
        {
            "x": cx,
            "y": cy + ry,
            "smooth": True,
            "h_in": [cx + kx, cy + ry],
            "h_out": [cx - kx, cy + ry],
        },
        {
            "x": cx - rx,
            "y": cy,
            "smooth": True,
            "h_in": [cx - rx, cy + ky],
            "h_out": [cx - rx, cy - ky],
        },
        {
            "x": cx,
            "y": cy - ry,
            "smooth": True,
            "h_in": [cx - kx, cy - ry],
            "h_out": [cx + kx, cy - ry],
        },
    ]
    spans = [{"type": "bezier"} for _ in range(4)]
    return {
        "nodes": nodes,
        "spans": spans,
        "closed": True,
        "filled": bool(filled),
    }


def _smooth_bezier_path_from_points(
    pts: list[tuple[float, float]],
    closed: bool,
    filled: bool,
) -> dict[str, Any]:
    """Build a smooth cubic Bezier ``path_2d`` params dict from control points."""
    n = len(pts)
    nodes: list[dict[str, Any]] = []
    for i, (x, y) in enumerate(pts):
        if closed:
            prev_pt = pts[(i - 1) % n]
            next_pt = pts[(i + 1) % n]
            tx = (next_pt[0] - prev_pt[0]) / 6.0
            ty = (next_pt[1] - prev_pt[1]) / 6.0
            nodes.append(
                {
                    "x": x,
                    "y": y,
                    "smooth": True,
                    "h_in": [x - tx, y - ty],
                    "h_out": [x + tx, y + ty],
                }
            )
        else:
            if i == 0:
                nx, ny = pts[1]
                h_in = None
                h_out = [x + (nx - x) / 3.0, y + (ny - y) / 3.0]
                smooth = False
            elif i == n - 1:
                px, py = pts[n - 2]
                h_in = [x - (x - px) / 3.0, y - (y - py) / 3.0]
                h_out = None
                smooth = False
            else:
                prev_pt = pts[i - 1]
                next_pt = pts[i + 1]
                tx = (next_pt[0] - prev_pt[0]) / 6.0
                ty = (next_pt[1] - prev_pt[1]) / 6.0
                h_in = [x - tx, y - ty]
                h_out = [x + tx, y + ty]
                smooth = True
            nodes.append(
                {
                    "x": x,
                    "y": y,
                    "smooth": smooth,
                    "h_in": h_in,
                    "h_out": h_out,
                }
            )

    span_count = n if closed else n - 1
    spans = [{"type": "bezier"} for _ in range(span_count)]
    return {
        "nodes": nodes,
        "spans": spans,
        "closed": bool(closed),
        "filled": bool(filled),
    }


def primitive_to_path_params(node_type: str, params: dict[str, Any]) -> dict[str, Any]:
    """Convert a primitive or drawing node's params into a ``path_2d`` params dict.

    Supported ``node_type`` values: ``"rectangle"``, ``"circle"``, ``"ellipse"``,
    ``"polygon"``, ``"star"``, ``"polyline"``, ``"arc_2d"``, ``"curve_2d"``.
    Raises ``ValueError`` for unsupported ``node_type`` or invalid parameters.
    """
    if node_type == "rectangle":
        width = float(params.get("width", 100.0))
        height = float(params.get("height", 60.0))
        if width <= 0.0 or height <= 0.0:
            raise ValueError("Rectangle width and height must be positive.")
        cx = float(params.get("center_x", 0.0))
        cy = float(params.get("center_y", 0.0))
        filled = bool(params.get("filled", True))
        hw = width * 0.5
        hh = height * 0.5
        nodes = [
            _make_corner_node(cx - hw, cy - hh),
            _make_corner_node(cx + hw, cy - hh),
            _make_corner_node(cx + hw, cy + hh),
            _make_corner_node(cx - hw, cy + hh),
        ]
        spans = [{"type": "line"} for _ in range(4)]
        return {"nodes": nodes, "spans": spans, "closed": True, "filled": filled}

    if node_type == "circle":
        radius = float(params.get("radius", 25.0))
        cx = float(params.get("center_x", 0.0))
        cy = float(params.get("center_y", 0.0))
        filled = bool(params.get("filled", True))
        return _ellipse_path_params(cx, cy, radius, radius, filled)

    if node_type == "ellipse":
        rx = float(params.get("rx", 50.0))
        ry = float(params.get("ry", 30.0))
        cx = float(params.get("center_x", 0.0))
        cy = float(params.get("center_y", 0.0))
        filled = bool(params.get("filled", True))
        return _ellipse_path_params(cx, cy, rx, ry, filled)

    if node_type == "polygon":
        radius = float(params.get("radius", 30.0))
        sides = int(params.get("sides", 6))
        if radius <= 0.0:
            raise ValueError("Polygon radius must be positive.")
        if sides < 3:
            raise ValueError("Polygon sides must be at least 3.")
        cx = float(params.get("center_x", 0.0))
        cy = float(params.get("center_y", 0.0))
        angle_deg = float(params.get("angle_deg", 0.0))
        filled = bool(params.get("filled", True))
        base_rad = math.radians(angle_deg)
        step = (2.0 * math.pi) / sides
        nodes = [
            _make_corner_node(
                cx + radius * math.cos(base_rad + i * step),
                cy + radius * math.sin(base_rad + i * step),
            )
            for i in range(sides)
        ]
        spans = [{"type": "line"} for _ in range(sides)]
        return {"nodes": nodes, "spans": spans, "closed": True, "filled": filled}

    if node_type == "star":
        outer_r = float(params.get("outer_radius", 35.0))
        inner_r = float(params.get("inner_radius", 15.0))
        points = int(params.get("points", 5))
        if outer_r <= 0.0 or inner_r <= 0.0:
            raise ValueError("Star outer_radius and inner_radius must be positive.")
        if points < 3:
            raise ValueError("Star points must be at least 3.")
        cx = float(params.get("center_x", 0.0))
        cy = float(params.get("center_y", 0.0))
        angle_deg = float(params.get("angle_deg", 90.0))
        filled = bool(params.get("filled", True))
        base_rad = math.radians(angle_deg)
        total = points * 2
        step = (2.0 * math.pi) / total
        nodes = []
        for i in range(total):
            r = outer_r if (i % 2 == 0) else inner_r
            ang = base_rad + i * step
            nodes.append(_make_corner_node(cx + r * math.cos(ang), cy + r * math.sin(ang)))
        spans = [{"type": "line"} for _ in range(total)]
        return {"nodes": nodes, "spans": spans, "closed": True, "filled": filled}

    if node_type == "polyline":
        raw_pts = params.get("points", [])
        closed = bool(params.get("closed", False))
        filled = bool(params.get("filled", False))
        min_pts = 3 if closed else 2
        if len(raw_pts) < min_pts:
            raise ValueError(f"Polyline requires at least {min_pts} points.")
        nodes = [_make_corner_node(float(p[0]), float(p[1])) for p in raw_pts]
        span_count = len(nodes) if closed else len(nodes) - 1
        spans = [{"type": "line"} for _ in range(span_count)]
        return {"nodes": nodes, "spans": spans, "closed": closed, "filled": filled}

    if node_type == "arc_2d":
        p1 = params.get("p1")
        p2 = params.get("p2")
        p3 = params.get("p3")
        if p1 is None or p2 is None or p3 is None:
            raise ValueError("arc_2d requires 'p1', 'p2', and 'p3'.")
        pts = [
            (float(p1[0]), float(p1[1])),
            (float(p2[0]), float(p2[1])),
            (float(p3[0]), float(p3[1])),
        ]
        return _smooth_bezier_path_from_points(pts, closed=False, filled=False)

    if node_type == "curve_2d":
        raw_pts = params.get("points", [])
        closed = bool(params.get("closed", False))
        filled = bool(params.get("filled", False))
        min_pts = 3 if closed else 2
        if len(raw_pts) < min_pts:
            raise ValueError(f"curve_2d requires at least {min_pts} points.")
        pts = [(float(p[0]), float(p[1])) for p in raw_pts]
        return _smooth_bezier_path_from_points(pts, closed=closed, filled=filled)

    raise ValueError(f"Unsupported node_type for path_2d conversion: {node_type!r}")
