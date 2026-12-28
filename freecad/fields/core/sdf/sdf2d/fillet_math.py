# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Pure-Python 2D corner fillet math (Normal, Dog-bone, T-bone) and arc removal.

No FreeCAD or Qt imports — fully unit-testable headless.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
import math
from typing import Any

FILLET_TYPES: tuple[str, ...] = ("normal", "dog_bone", "t_bone")
DEFAULT_FILLET_TYPE: str = "normal"
DEFAULT_FILLET_RADIUS_MM: float = 5.0
FILLET_RADIUS_MIN_MM: float = 0.1
FILLET_RADIUS_MAX_MM: float = 1000.0

_EPS: float = 1e-7
_MIN_CORNER_ANGLE_RAD: float = math.radians(1.0)
_MAX_CORNER_ANGLE_RAD: float = math.radians(179.0)


@dataclass(frozen=True)
class FilletTarget:
    """Candidate corner or existing fillet arc under the cursor."""

    kind: str  # "corner" | "arc"
    path_index: int
    element_index: int  # node_idx for "corner", span_idx for "arc"
    distance: float
    anchor_xy: tuple[float, float]
    prefer_prev_leg: bool = True  # used by T-bone to pick which leg gets the relief


@dataclass(frozen=True)
class FilletPreview:
    """Result of computing a fillet or fillet-removal preview."""

    valid: bool
    kind: str  # "corner" | "arc"
    path_params: dict[str, Any] | None
    preview_polylines: tuple[tuple[tuple[float, float], ...], ...]
    anchor_xy: tuple[float, float]
    reason: str = ""


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def _point_to_segment_dist(
    px: float,
    py: float,
    ax: float,
    ay: float,
    bx: float,
    by: float,
) -> float:
    dx, dy = bx - ax, by - ay
    seg_len2 = dx * dx + dy * dy
    if seg_len2 <= _EPS * _EPS:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg_len2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _circle_from_3_points(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
) -> tuple[float, float, float] | None:
    """Return ``(cx, cy, radius)`` for the circle through 3 points, or None if collinear."""
    ax, ay = p0
    bx, by = p1
    cx, cy = p2
    d = 2.0 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) <= _EPS:
        return None
    a2 = ax * ax + ay * ay
    b2 = bx * bx + by * by
    c2 = cx * cx + cy * cy
    ux = (a2 * (by - cy) + b2 * (cy - ay) + c2 * (ay - by)) / d
    uy = (a2 * (cx - bx) + b2 * (ax - cx) + c2 * (bx - ax)) / d
    r = math.hypot(ax - ux, ay - uy)
    return (ux, uy, r)


def sample_arc_points(
    p0: tuple[float, float],
    mid: tuple[float, float],
    p1: tuple[float, float],
    segments: int = 24,
) -> tuple[tuple[float, float], ...]:
    """Sample a 3-point circular arc ``p0 -> mid -> p1`` into a polyline."""
    circle = _circle_from_3_points(p0, mid, p1)
    if circle is None:
        return (p0, mid, p1)
    cx, cy, r = circle
    a0 = math.atan2(p0[1] - cy, p0[0] - cx)
    am = math.atan2(mid[1] - cy, mid[0] - cx)
    a1 = math.atan2(p1[1] - cy, p1[0] - cx)

    def _norm(angle: float) -> float:
        return angle % (2.0 * math.pi)

    ccw_m = _norm(am - a0)
    ccw_1 = _norm(a1 - a0)
    if ccw_m < ccw_1:
        sweep = ccw_1
    else:
        sweep = ccw_1 - 2.0 * math.pi

    n = max(4, int(segments))
    pts: list[tuple[float, float]] = []
    for i in range(n + 1):
        ang = a0 + sweep * (i / n)
        pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    return tuple(pts)


def _line_intersection(
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    p4: tuple[float, float],
) -> tuple[float, float] | None:
    """Return the intersection of infinite lines ``(p1, p2)`` and ``(p3, p4)``."""
    x1, y1 = p1
    x2, y2 = p2
    x3, y3 = p3
    x4, y4 = p4
    denom = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    if abs(denom) <= _EPS:
        return None
    det1 = x1 * y2 - y1 * x2
    det2 = x3 * y4 - y3 * x4
    ix = (det1 * (x3 - x4) - (x1 - x2) * det2) / denom
    iy = (det1 * (y3 - y4) - (y1 - y2) * det2) / denom
    return (ix, iy)


def _adjacent_span_indices(
    node_idx: int,
    n_nodes: int,
    closed: bool,
) -> tuple[int | None, int | None]:
    """Return ``(prev_span_idx, next_span_idx)`` meeting at ``node_idx``."""
    if n_nodes < 2:
        return (None, None)
    if closed:
        return ((node_idx - 1) % n_nodes, node_idx % n_nodes)
    prev_span = node_idx - 1 if node_idx > 0 else None
    next_span = node_idx if node_idx < n_nodes - 1 else None
    return (prev_span, next_span)


def _dog_bone_chords(
    u_g: tuple[float, float],
    u_o: tuple[float, float],
    radius: float,
) -> tuple[float, float]:
    """Return ``(grounding_chord, other_chord)`` of a dog-bone grounded on leg ``u_g``.

    The relief circle has radius ``radius``, passes through the corner, and has its centre
    at 45 deg off ``u_g`` toward ``u_o``. ``other_chord <= 0`` means the circle never
    crosses the other leg (the corner opens past 135 deg).
    """
    dot = u_g[0] * u_o[0] + u_g[1] * u_o[1]
    nx, ny = u_o[0] - dot * u_g[0], u_o[1] - dot * u_g[1]
    n_len = math.hypot(nx, ny)
    if n_len <= _EPS:
        return (math.sqrt(2.0) * radius, 0.0)
    nx, ny = nx / n_len, ny / n_len
    inv = 1.0 / math.sqrt(2.0)
    dx, dy = (u_g[0] + nx) * inv, (u_g[1] + ny) * inv
    s_g = 2.0 * radius * (dx * u_g[0] + dy * u_g[1])
    s_o = 2.0 * radius * (dx * u_o[0] + dy * u_o[1])
    return (s_g, s_o)


@dataclass(frozen=True)
class EdgeTarget:
    """A straight span under the cursor (used to pick a dog-bone's grounding edge)."""

    path_index: int
    span_index: int
    distance: float
    p0: tuple[float, float]
    p1: tuple[float, float]


def find_edge_target(
    paths: list[dict[str, Any]],
    px: float,
    py: float,
    *,
    hit_radius: float = 5.0,
) -> EdgeTarget | None:
    """Return the closest straight span to ``(px, py)`` within ``hit_radius``, or None."""
    best: EdgeTarget | None = None
    for path_idx, path in enumerate(paths):
        nodes = path.get("nodes", [])
        spans = path.get("spans", [])
        n_nodes = len(nodes)
        if n_nodes < 2:
            continue
        for span_idx, span in enumerate(spans):
            if span.get("type") != "line":
                continue
            n0 = nodes[span_idx % n_nodes]
            n1 = nodes[(span_idx + 1) % n_nodes]
            p0 = (float(n0["x"]), float(n0["y"]))
            p1 = (float(n1["x"]), float(n1["y"]))
            d = _point_to_segment_dist(px, py, p0[0], p0[1], p1[0], p1[1])
            if d <= hit_radius and (best is None or d < best.distance):
                best = EdgeTarget(path_idx, span_idx, d, p0, p1)
    return best


def corner_between_spans(
    path: dict[str, Any],
    grounding_span: int,
    other_span: int,
) -> tuple[int, bool] | None:
    """Return ``(node_idx, grounding_is_prev_leg)`` where two spans of ``path`` meet, or None.

    Span ``i`` runs from node ``i`` to node ``i + 1``. ``grounding_is_prev_leg`` is the
    ``prefer_prev_leg`` value ``compute_corner_fillet`` needs to ground on ``grounding_span``.
    """
    n_nodes = len(path.get("nodes", []))
    n_spans = len(path.get("spans", []))
    closed = bool(path.get("closed", False))
    if n_nodes < 3 or grounding_span == other_span:
        return None
    if not (0 <= grounding_span < n_spans and 0 <= other_span < n_spans):
        return None

    def _next(span: int) -> int:
        return (span + 1) % n_nodes if closed else span + 1

    if other_span == _next(grounding_span):
        return (other_span, True)
    if grounding_span == _next(other_span):
        return (grounding_span, False)
    return None


def dog_bone_grounding_is_prev(path: dict[str, Any], span_idx: int) -> bool:
    """Guess which leg an existing dog-bone arc at ``span_idx`` was grounded on.

    The grounding chord is ``R * sqrt(2)``; returns True when the previous leg's chord is
    the closer match (also for a symmetric 90 deg dog-bone, where both legs match).
    """
    restored = compute_remove_fillet(path, span_idx)
    if not restored.valid:
        return True
    nodes = path["nodes"]
    n_nodes = len(nodes)
    corner = restored.anchor_xy
    t1 = (float(nodes[span_idx]["x"]), float(nodes[span_idx]["y"]))
    t2 = (float(nodes[(span_idx + 1) % n_nodes]["x"]), float(nodes[(span_idx + 1) % n_nodes]["y"]))
    circle = _circle_from_3_points(t1, corner, t2)
    if circle is None:
        return True
    target = math.sqrt(2.0) * circle[2]
    return abs(_dist(corner, t1) - target) <= abs(_dist(corner, t2) - target)


def find_fillet_target(
    paths: list[dict[str, Any]],
    px: float,
    py: float,
    *,
    hit_radius: float = 5.0,
) -> FilletTarget | None:
    """Find the closest corner or existing fillet arc to ``(px, py)`` within ``hit_radius``."""
    best: FilletTarget | None = None

    for path_idx, path in enumerate(paths):
        nodes = path.get("nodes", [])
        spans = path.get("spans", [])
        closed = bool(path.get("closed", False))
        n_nodes = len(nodes)
        if n_nodes < 3 or not spans:
            continue

        # 1. Check corners
        for node_idx, node in enumerate(nodes):
            prev_s, next_s = _adjacent_span_indices(node_idx, n_nodes, closed)
            if prev_s is None or next_s is None:
                continue
            cx, cy = float(node["x"]), float(node["y"])
            d = math.hypot(px - cx, py - cy)
            if d <= hit_radius and (best is None or d < best.distance):
                prev_node = nodes[(node_idx - 1) % n_nodes]
                next_node = nodes[(node_idx + 1) % n_nodes]
                d_prev = _point_to_segment_dist(
                    px, py, cx, cy, float(prev_node["x"]), float(prev_node["y"])
                )
                d_next = _point_to_segment_dist(
                    px, py, cx, cy, float(next_node["x"]), float(next_node["y"])
                )
                best = FilletTarget(
                    kind="corner",
                    path_index=path_idx,
                    element_index=node_idx,
                    distance=d,
                    anchor_xy=(cx, cy),
                    prefer_prev_leg=(d_prev <= d_next),
                )

        # 2. Check existing arc spans (for click-to-remove)
        for span_idx, span in enumerate(spans):
            if span.get("type") != "arc":
                continue
            mid = span.get("mid")
            if not isinstance(mid, (list, tuple)) or len(mid) != 2:
                continue
            n0 = nodes[span_idx]
            n1 = nodes[(span_idx + 1) % n_nodes]
            p0 = (float(n0["x"]), float(n0["y"]))
            pm = (float(mid[0]), float(mid[1]))
            p1 = (float(n1["x"]), float(n1["y"]))
            pts = sample_arc_points(p0, pm, p1, segments=16)
            d_arc = min(
                _point_to_segment_dist(px, py, pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1])
                for i in range(len(pts) - 1)
            )
            if d_arc <= hit_radius and (best is None or d_arc < best.distance):
                best = FilletTarget(
                    kind="arc",
                    path_index=path_idx,
                    element_index=span_idx,
                    distance=d_arc,
                    anchor_xy=pm,
                )

    return best


def compute_corner_fillet(
    path: dict[str, Any],
    node_idx: int,
    radius: float,
    fillet_type: str = DEFAULT_FILLET_TYPE,
    *,
    prefer_prev_leg: bool = True,
) -> FilletPreview:
    """Compute a fillet at ``node_idx`` of ``path`` without mutating the input."""
    nodes = path.get("nodes", [])
    spans = path.get("spans", [])
    closed = bool(path.get("closed", False))
    n_nodes = len(nodes)

    if node_idx < 0 or node_idx >= n_nodes:
        return FilletPreview(False, "corner", None, (), (0.0, 0.0), "Invalid corner index.")

    c_node = nodes[node_idx]
    c_xy = (float(c_node["x"]), float(c_node["y"]))

    if radius <= _EPS:
        return FilletPreview(False, "corner", None, (), c_xy, "Fillet radius must be greater than zero.")
    if fillet_type not in FILLET_TYPES:
        return FilletPreview(False, "corner", None, (), c_xy, f"Unsupported fillet type: {fillet_type}")

    prev_span_idx, next_span_idx = _adjacent_span_indices(node_idx, n_nodes, closed)
    if prev_span_idx is None or next_span_idx is None:
        return FilletPreview(
            False, "corner", None, (), c_xy, "Cannot fillet an open path endpoint."
        )

    if spans[prev_span_idx].get("type") != "line" or spans[next_span_idx].get("type") != "line":
        return FilletPreview(
            False,
            "corner",
            None,
            (),
            c_xy,
            "Only corners where two straight segments meet can be filleted.",
        )

    prev_idx = (node_idx - 1) % n_nodes
    next_idx = (node_idx + 1) % n_nodes
    p_prev = (float(nodes[prev_idx]["x"]), float(nodes[prev_idx]["y"]))
    p_next = (float(nodes[next_idx]["x"]), float(nodes[next_idx]["y"]))

    vx1, vy1 = p_prev[0] - c_xy[0], p_prev[1] - c_xy[1]
    vx2, vy2 = p_next[0] - c_xy[0], p_next[1] - c_xy[1]
    len1 = math.hypot(vx1, vy1)
    len2 = math.hypot(vx2, vy2)
    if len1 <= _EPS or len2 <= _EPS:
        return FilletPreview(False, "corner", None, (), c_xy, "Adjacent segment is too short.")

    u1 = (vx1 / len1, vy1 / len1)
    u2 = (vx2 / len2, vy2 / len2)
    dot = max(-1.0, min(1.0, u1[0] * u2[0] + u1[1] * u2[1]))
    theta = math.acos(dot)
    if theta < _MIN_CORNER_ANGLE_RAD or theta > _MAX_CORNER_ANGLE_RAD:
        return FilletPreview(
            False, "corner", None, (), c_xy, "Corner is too straight or too sharp to fillet."
        )

    bx, by = u1[0] + u2[0], u1[1] + u2[1]
    b_len = math.hypot(bx, by)
    if b_len <= _EPS:
        return FilletPreview(False, "corner", None, (), c_xy, "Corner is collinear.")
    b = (bx / b_len, by / b_len)

    if fillet_type == "normal":
        half = theta / 2.0
        t = radius / math.tan(half)
        if t >= len1 - _EPS or t >= len2 - _EPS:
            return FilletPreview(
                False,
                "corner",
                None,
                (),
                c_xy,
                "Fillet radius is too large for the adjacent segments.",
            )
        t1 = (c_xy[0] + t * u1[0], c_xy[1] + t * u1[1])
        t2 = (c_xy[0] + t * u2[0], c_xy[1] + t * u2[1])
        center_dist = radius / math.sin(half)
        ox = c_xy[0] + center_dist * b[0]
        oy = c_xy[1] + center_dist * b[1]
        mid = (ox - radius * b[0], oy - radius * b[1])
    elif fillet_type == "dog_bone":
        # Grounded dog-bone: lay the relief out as if the grounding leg met a square wall.
        # The circle passes through the corner with its centre 45 deg off the grounding leg,
        # so the grounding chord is R*sqrt(2) at any corner angle; the other leg is cut
        # wherever the circle crosses it. On a 90 deg corner this is the classic dog-bone.
        u_g, u_o = (u1, u2) if prefer_prev_leg else (u2, u1)
        len_g, len_o = (len1, len2) if prefer_prev_leg else (len2, len1)
        s_g, s_o = _dog_bone_chords(u_g, u_o, radius)
        if s_o <= _EPS:
            return FilletPreview(
                False,
                "corner",
                None,
                (),
                c_xy,
                "Corner is too open for a dog-bone grounded on this edge.",
            )
        if s_g >= len_g - _EPS or s_o >= len_o - _EPS:
            return FilletPreview(
                False,
                "corner",
                None,
                (),
                c_xy,
                "Dog-bone radius is too large for the adjacent segments.",
            )
        t_g = (c_xy[0] + s_g * u_g[0], c_xy[1] + s_g * u_g[1])
        t_o = (c_xy[0] + s_o * u_o[0], c_xy[1] + s_o * u_o[1])
        t1, t2 = (t_g, t_o) if prefer_prev_leg else (t_o, t_g)
        mid = c_xy
    else:  # t_bone
        if prefer_prev_leg:
            if 2.0 * radius >= len1 - _EPS:
                return FilletPreview(
                    False,
                    "corner",
                    None,
                    (),
                    c_xy,
                    "T-bone radius is too large for this segment.",
                )
            t1 = (c_xy[0] + 2.0 * radius * u1[0], c_xy[1] + 2.0 * radius * u1[1])
            t2 = c_xy
            ox = c_xy[0] + radius * u1[0]
            oy = c_xy[1] + radius * u1[1]
            # Perpendicular to u1 pointing away from u2
            px_v = u2[0] - dot * u1[0]
            py_v = u2[1] - dot * u1[1]
            p_len = math.hypot(px_v, py_v)
            mid = (ox - radius * (px_v / p_len), oy - radius * (py_v / p_len))
        else:
            if 2.0 * radius >= len2 - _EPS:
                return FilletPreview(
                    False,
                    "corner",
                    None,
                    (),
                    c_xy,
                    "T-bone radius is too large for this segment.",
                )
            t1 = c_xy
            t2 = (c_xy[0] + 2.0 * radius * u2[0], c_xy[1] + 2.0 * radius * u2[1])
            ox = c_xy[0] + radius * u2[0]
            oy = c_xy[1] + radius * u2[1]
            # Perpendicular to u2 pointing away from u1
            px_v = u1[0] - dot * u2[0]
            py_v = u1[1] - dot * u2[1]
            p_len = math.hypot(px_v, py_v)
            mid = (ox - radius * (px_v / p_len), oy - radius * (py_v / p_len))

    new_path = copy.deepcopy(path)
    new_nodes = list(new_path["nodes"])
    new_spans = list(new_path["spans"])

    node_t1 = {"x": t1[0], "y": t1[1], "smooth": False, "h_in": None, "h_out": None}
    node_t2 = {"x": t2[0], "y": t2[1], "smooth": False, "h_in": None, "h_out": None}
    arc_span = {"type": "arc", "mid": [mid[0], mid[1]]}

    # Replace nodes[node_idx] with [node_t1, node_t2] and insert arc_span between prev and next spans.
    new_nodes[node_idx : node_idx + 1] = [node_t1, node_t2]
    new_spans.insert(node_idx, arc_span)

    new_path["nodes"] = new_nodes
    new_path["spans"] = new_spans

    arc_pts = sample_arc_points(t1, mid, t2, segments=24)
    return FilletPreview(
        valid=True,
        kind="corner",
        path_params=new_path,
        preview_polylines=(arc_pts,),
        anchor_xy=c_xy,
    )


def compute_remove_fillet(
    path: dict[str, Any],
    span_idx: int,
) -> FilletPreview:
    """Remove an existing fillet arc at ``span_idx`` and restore the sharp corner."""
    nodes = path.get("nodes", [])
    spans = path.get("spans", [])
    closed = bool(path.get("closed", False))
    n_nodes = len(nodes)
    n_spans = len(spans)

    if span_idx < 0 or span_idx >= n_spans:
        return FilletPreview(False, "arc", None, (), (0.0, 0.0), "Invalid arc index.")
    if spans[span_idx].get("type") != "arc":
        return FilletPreview(False, "arc", None, (), (0.0, 0.0), "Selected span is not an arc.")

    mid = spans[span_idx].get("mid")
    anchor_xy = (
        (float(mid[0]), float(mid[1]))
        if isinstance(mid, (list, tuple)) and len(mid) == 2
        else (float(nodes[span_idx]["x"]), float(nodes[span_idx]["y"]))
    )

    if closed:
        prev_span_idx = (span_idx - 1) % n_spans
        next_span_idx = (span_idx + 1) % n_spans
    else:
        if span_idx == 0 or span_idx == n_spans - 1:
            return FilletPreview(
                False,
                "arc",
                None,
                (),
                anchor_xy,
                "Cannot remove an arc at the end of an open path.",
            )
        prev_span_idx = span_idx - 1
        next_span_idx = span_idx + 1

    if spans[prev_span_idx].get("type") != "line" or spans[next_span_idx].get("type") != "line":
        return FilletPreview(
            False,
            "arc",
            None,
            (),
            anchor_xy,
            "Only fillet arcs between two straight segments can be removed.",
        )

    i0 = span_idx
    i1 = (span_idx + 1) % n_nodes
    i_prev = (span_idx - 1) % n_nodes
    i_next = (span_idx + 2) % n_nodes

    p_prev = (float(nodes[i_prev]["x"]), float(nodes[i_prev]["y"]))
    p0 = (float(nodes[i0]["x"]), float(nodes[i0]["y"]))
    p1 = (float(nodes[i1]["x"]), float(nodes[i1]["y"]))
    p_next = (float(nodes[i_next]["x"]), float(nodes[i_next]["y"]))

    corner = _line_intersection(p_prev, p0, p1, p_next)
    if corner is None:
        return FilletPreview(
            False,
            "arc",
            None,
            (),
            anchor_xy,
            "Adjacent segments are parallel; cannot restore a sharp corner.",
        )

    new_path = copy.deepcopy(path)
    new_nodes = list(new_path["nodes"])
    new_spans = list(new_path["spans"])

    corner_node = {"x": corner[0], "y": corner[1], "smooth": False, "h_in": None, "h_out": None}
    if i1 > i0:
        new_nodes[i0 : i1 + 1] = [corner_node]
        new_spans.pop(span_idx)
    else:
        # Wrap-around: span n-1 joins the last node to node 0. Node 0 is absorbed into the
        # corner, so nodes become [N1..N(n-2), corner] and spans [S1..S(n-2), S0].
        new_nodes[i0] = corner_node
        new_nodes.pop(i1)
        new_spans = new_spans[1:span_idx] + [new_spans[0]]

    new_path["nodes"] = new_nodes
    new_path["spans"] = new_spans

    preview_lines = ((p0, corner, p1),)
    return FilletPreview(
        valid=True,
        kind="arc",
        path_params=new_path,
        preview_polylines=preview_lines,
        anchor_xy=corner,
    )


def compute_drag_radius(
    corner_xy: tuple[float, float],
    cursor_xy: tuple[float, float],
    *,
    min_radius: float = FILLET_RADIUS_MIN_MM,
    max_radius: float = FILLET_RADIUS_MAX_MM,
) -> float:
    """Compute a clamped fillet radius from the distance between ``corner_xy`` and ``cursor_xy``."""
    dist = _dist(corner_xy, cursor_xy)
    return max(float(min_radius), min(float(max_radius), dist))


def compute_drag_radius_for_corner(
    path: dict[str, Any],
    node_idx: int,
    cursor_xy: tuple[float, float],
    fillet_type: str = DEFAULT_FILLET_TYPE,
    *,
    min_radius: float = FILLET_RADIUS_MIN_MM,
    max_radius: float = FILLET_RADIUS_MAX_MM,
) -> float:
    """Compute the fillet radius so the arc handle tracks ``cursor_xy`` 1:1 during drag."""
    nodes = path.get("nodes", [])
    n_nodes = len(nodes)
    if node_idx < 0 or node_idx >= n_nodes or n_nodes < 3:
        return min_radius

    c_xy = (float(nodes[node_idx]["x"]), float(nodes[node_idx]["y"]))
    p_prev = (float(nodes[(node_idx - 1) % n_nodes]["x"]), float(nodes[(node_idx - 1) % n_nodes]["y"]))
    p_next = (float(nodes[(node_idx + 1) % n_nodes]["x"]), float(nodes[(node_idx + 1) % n_nodes]["y"]))

    vx1, vy1 = p_prev[0] - c_xy[0], p_prev[1] - c_xy[1]
    vx2, vy2 = p_next[0] - c_xy[0], p_next[1] - c_xy[1]
    len1 = math.hypot(vx1, vy1)
    len2 = math.hypot(vx2, vy2)
    if len1 <= _EPS or len2 <= _EPS:
        return compute_drag_radius(c_xy, cursor_xy, min_radius=min_radius, max_radius=max_radius)

    u1 = (vx1 / len1, vy1 / len1)
    u2 = (vx2 / len2, vy2 / len2)
    dot = max(-1.0, min(1.0, u1[0] * u2[0] + u1[1] * u2[1]))
    theta = math.acos(dot)
    bx, by = u1[0] + u2[0], u1[1] + u2[1]
    b_len = math.hypot(bx, by)
    if b_len <= _EPS or theta < _MIN_CORNER_ANGLE_RAD or theta > _MAX_CORNER_ANGLE_RAD:
        return compute_drag_radius(c_xy, cursor_xy, min_radius=min_radius, max_radius=max_radius)
    b = (bx / b_len, by / b_len)

    dx, dy = cursor_xy[0] - c_xy[0], cursor_xy[1] - c_xy[1]
    dist = math.hypot(dx, dy)

    if fillet_type == "normal":
        sin_half = math.sin(theta / 2.0)
        denom = (1.0 / sin_half) - 1.0 if sin_half > _EPS else 0.0
        proj = dx * b[0] + dy * b[1]
        d = proj if proj > _EPS else dist
        radius = d / denom if denom > _EPS else d
    elif fillet_type == "dog_bone":
        # The grounding chord is R*sqrt(2) at any corner angle.
        radius = dist / math.sqrt(2.0)
    else:  # t_bone
        radius = dist / 2.0

    return max(float(min_radius), min(float(max_radius), radius))


def restore_corner_for_drag(
    path: dict[str, Any],
    span_idx: int,
) -> tuple[dict[str, Any], int, tuple[float, float]] | None:
    """Restore an existing fillet arc at ``span_idx`` to a sharp corner for live radius dragging.

    Returns ``(restored_path, corner_node_idx, corner_xy)`` or ``None`` if the arc cannot be restored.
    """
    restored = compute_remove_fillet(path, span_idx)
    if not restored.valid or restored.path_params is None:
        return None
    n_nodes = len(path.get("nodes", []))
    if n_nodes < 2:
        return None
    i0 = span_idx
    i1 = (span_idx + 1) % n_nodes
    corner_idx = i0 if i1 > i0 else i0 - 1
    return (restored.path_params, corner_idx, restored.anchor_xy)
