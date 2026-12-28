# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Pure-Python 2D curve fitting algorithms (Bezier, Circular Arc, Straight Line).

Converts dense/jagged ``path_2d`` polylines into smooth ``"bezier"``, ``"arc"``,
or simplified ``"line"`` spans within a tolerance while optionally preserving
sharp corners.

No FreeCAD or Qt imports — fully unit-testable headless.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Sequence

from .path_math import eval_cubic_bezier, sample_cubic_bezier, validate_path_data

FIT_MODES: tuple[str, ...] = ("bezier", "arc", "line")
DEFAULT_FIT_MODE: str = "bezier"
DEFAULT_TOLERANCE_MM: float = 0.25
TOLERANCE_MIN_MM: float = 0.01
TOLERANCE_MAX_MM: float = 50.0
DEFAULT_CORNER_ANGLE_DEG: float = 45.0
CORNER_ANGLE_MIN_DEG: float = 5.0
CORNER_ANGLE_MAX_DEG: float = 175.0

_EPS: float = 1e-9
_MAX_ARC_RADIUS: float = 1e7
_FLATTEN_STEPS: int = 16
_MAX_NR_ITERATIONS: int = 4

Point2D = tuple[float, float]


@dataclass(frozen=True)
class FitResult:
    """Result of fitting curves to a 2D path."""

    path_params: dict[str, Any]
    before_spans: int
    after_spans: int


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _dist(a: Point2D, b: Point2D) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def _sub(a: Point2D, b: Point2D) -> Point2D:
    return (a[0] - b[0], a[1] - b[1])


def _add(a: Point2D, b: Point2D) -> Point2D:
    return (a[0] + b[0], a[1] + b[1])


def _scale(v: Point2D, s: float) -> Point2D:
    return (v[0] * s, v[1] * s)


def _dot(a: Point2D, b: Point2D) -> float:
    return a[0] * b[0] + a[1] * b[1]


def _normalize(v: Point2D) -> Point2D:
    length = math.hypot(v[0], v[1])
    if length <= _EPS:
        return (0.0, 0.0)
    return (v[0] / length, v[1] / length)


def _point_to_segment_dist(p: Point2D, a: Point2D, b: Point2D) -> float:
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    seg_len2 = dx * dx + dy * dy
    if seg_len2 <= _EPS * _EPS:
        return _dist(p, a)
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / seg_len2))
    return math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))


def _circle_from_3_points(
    p0: Point2D,
    p1: Point2D,
    p2: Point2D,
) -> tuple[float, float, float] | None:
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
    if not (math.isfinite(ux) and math.isfinite(uy) and math.isfinite(r)):
        return None
    return (ux, uy, r)


def _sample_arc(
    p0: Point2D,
    mid: Point2D,
    p1: Point2D,
    steps: int = _FLATTEN_STEPS,
) -> list[Point2D]:
    circle = _circle_from_3_points(p0, mid, p1)
    if circle is None:
        return [p0, mid, p1]
    cx, cy, r = circle
    a0 = math.atan2(p0[1] - cy, p0[0] - cx)
    am = math.atan2(mid[1] - cy, mid[0] - cx)
    a1 = math.atan2(p1[1] - cy, p1[0] - cx)

    two_pi = 2.0 * math.pi
    ccw_m = (am - a0) % two_pi
    ccw_1 = (a1 - a0) % two_pi
    sweep = ccw_1 if ccw_m < ccw_1 else (ccw_1 - two_pi)

    n = max(4, int(steps))
    return [
        (cx + r * math.cos(a0 + sweep * (i / n)), cy + r * math.sin(a0 + sweep * (i / n)))
        for i in range(n + 1)
    ]


def _flatten_path(
    nodes: Sequence[dict[str, Any]],
    spans: Sequence[dict[str, Any]],
    closed: bool,
) -> list[Point2D]:
    """Flatten all spans of a ``path_2d`` into an ordered list of unique consecutive 2D points."""
    n_nodes = len(nodes)
    raw: list[Point2D] = []

    for idx, span in enumerate(spans):
        n0 = nodes[idx]
        n1 = nodes[(idx + 1) % n_nodes]
        p0: Point2D = (float(n0["x"]), float(n0["y"]))
        p1: Point2D = (float(n1["x"]), float(n1["y"]))
        span_type = span.get("type", "line")

        if span_type == "bezier":
            h_out = n0.get("h_out")
            h_in = n1.get("h_in")
            c1: Point2D = (
                (float(h_out[0]), float(h_out[1]))
                if h_out is not None
                else (p0[0] + (p1[0] - p0[0]) / 3.0, p0[1] + (p1[1] - p0[1]) / 3.0)
            )
            c2: Point2D = (
                (float(h_in[0]), float(h_in[1]))
                if h_in is not None
                else (p0[0] + 2.0 * (p1[0] - p0[0]) / 3.0, p0[1] + 2.0 * (p1[1] - p0[1]) / 3.0)
            )
            pts = sample_cubic_bezier(p0, c1, c2, p1, steps=_FLATTEN_STEPS)
        elif span_type == "arc":
            mid = span.get("mid")
            if mid is not None and isinstance(mid, (list, tuple)) and len(mid) == 2:
                pts = _sample_arc(p0, (float(mid[0]), float(mid[1])), p1, steps=_FLATTEN_STEPS)
            else:
                pts = [p0, p1]
        else:
            pts = [p0, p1]

        if not raw:
            raw.extend(pts)
        else:
            raw.extend(pts[1:])

    # Deduplicate consecutive coincident points
    cleaned: list[Point2D] = []
    for pt in raw:
        if not cleaned or _dist(cleaned[-1], pt) > _EPS:
            cleaned.append(pt)

    # For closed paths, strip trailing point if it duplicates the first point
    if closed and len(cleaned) > 1 and _dist(cleaned[0], cleaned[-1]) <= _EPS:
        cleaned.pop()

    return cleaned


def _turning_angle_deg(prev_pt: Point2D, curr_pt: Point2D, next_pt: Point2D) -> float:
    """Return the turning angle in degrees [0, 180] at ``curr_pt``."""
    v_in = _sub(curr_pt, prev_pt)
    v_out = _sub(next_pt, curr_pt)
    len_in = math.hypot(v_in[0], v_in[1])
    len_out = math.hypot(v_out[0], v_out[1])
    if len_in <= _EPS or len_out <= _EPS:
        return 0.0
    cos_val = max(-1.0, min(1.0, _dot(v_in, v_out) / (len_in * len_out)))
    return math.degrees(math.acos(cos_val))


def _split_at_corners(
    pts: list[Point2D],
    closed: bool,
    keep_sharp_corners: bool,
    corner_angle_deg: float,
) -> list[list[Point2D]]:
    """Split a point chain into sub-chains at sharp corners."""
    n = len(pts)
    if n < 2:
        return [pts]

    if not keep_sharp_corners:
        if closed:
            return [pts + [pts[0]]]
        return [pts]

    if not closed:
        corners: list[int] = [0]
        for i in range(1, n - 1):
            if _turning_angle_deg(pts[i - 1], pts[i], pts[i + 1]) >= corner_angle_deg:
                corners.append(i)
        corners.append(n - 1)
        return [pts[corners[k] : corners[k + 1] + 1] for k in range(len(corners) - 1)]

    # Closed path
    corner_indices: list[int] = []
    for i in range(n):
        prev_pt = pts[(i - 1) % n]
        curr_pt = pts[i]
        next_pt = pts[(i + 1) % n]
        if _turning_angle_deg(prev_pt, curr_pt, next_pt) >= corner_angle_deg:
            corner_indices.append(i)

    if not corner_indices:
        return [pts + [pts[0]]]

    # Rotate so the first corner is at index 0
    start = corner_indices[0]
    rotated = pts[start:] + pts[:start] + [pts[start]]
    shifted_corners = [(c - start) % n for c in corner_indices]
    shifted_corners.append(n)

    return [
        rotated[shifted_corners[k] : shifted_corners[k + 1] + 1]
        for k in range(len(shifted_corners) - 1)
    ]


# ---------------------------------------------------------------------------
# Mode 1: Ramer-Douglas-Peucker ("line")
# ---------------------------------------------------------------------------


def _rdp_open(pts: list[Point2D], tol: float) -> list[Point2D]:
    if len(pts) <= 2:
        return list(pts)
    a = pts[0]
    b = pts[-1]
    max_dist = -1.0
    max_idx = 0
    for i in range(1, len(pts) - 1):
        d = _point_to_segment_dist(pts[i], a, b)
        if d > max_dist:
            max_dist = d
            max_idx = i
    if max_dist > tol:
        left = _rdp_open(pts[: max_idx + 1], tol)
        right = _rdp_open(pts[max_idx:], tol)
        return left[:-1] + right
    return [a, b]


def _fit_line_chain(pts: list[Point2D], tol: float) -> list[tuple[Any, ...]]:
    if len(pts) < 2:
        return []
    # Handle closed loop with no sharp corners (pts[0] == pts[-1])
    if len(pts) >= 4 and _dist(pts[0], pts[-1]) <= _EPS:
        # Split at farthest point from pts[0]
        far_idx = max(range(1, len(pts) - 1), key=lambda i: _dist(pts[0], pts[i]))
        left = _rdp_open(pts[: far_idx + 1], tol)
        right = _rdp_open(pts[far_idx:], tol)
        simplified = left[:-1] + right
    else:
        simplified = _rdp_open(pts, tol)
    return [("line", simplified[i], simplified[i + 1]) for i in range(len(simplified) - 1)]


# ---------------------------------------------------------------------------
# Mode 2: Schneider least-squares cubic Bezier fitting ("bezier")
# ---------------------------------------------------------------------------


def _chord_length_parameterize(pts: Sequence[Point2D]) -> list[float]:
    u = [0.0]
    for i in range(1, len(pts)):
        u.append(u[-1] + _dist(pts[i], pts[i - 1]))
    total = u[-1]
    if total <= _EPS:
        n = len(pts) - 1
        return [i / max(1, n) for i in range(len(pts))]
    return [val / total for val in u]


def _generate_bezier(
    pts: Sequence[Point2D],
    u: Sequence[float],
    t_hat1: Point2D,
    t_hat2: Point2D,
) -> tuple[Point2D, Point2D, Point2D, Point2D]:
    p0 = pts[0]
    p3 = pts[-1]
    n = len(pts)

    c00 = 0.0
    c01 = 0.0
    c11 = 0.0
    x0 = 0.0
    x1 = 0.0

    for i in range(n):
        t = u[i]
        mt = 1.0 - t
        b0 = mt * mt * mt
        b1 = 3.0 * mt * mt * t
        b2 = 3.0 * mt * t * t
        b3 = t * t * t

        a1 = _scale(t_hat1, b1)
        a2 = _scale(t_hat2, b2)

        c00 += _dot(a1, a1)
        c01 += _dot(a1, a2)
        c11 += _dot(a2, a2)

        tmp_x = pts[i][0] - (p0[0] * (b0 + b1) + p3[0] * (b2 + b3))
        tmp_y = pts[i][1] - (p0[1] * (b0 + b1) + p3[1] * (b2 + b3))
        tmp = (tmp_x, tmp_y)

        x0 += _dot(a1, tmp)
        x1 += _dot(a2, tmp)

    det_c0_c1 = c00 * c11 - c01 * c01
    det_c0_x = c00 * x1 - c01 * x0
    det_x_c1 = x0 * c11 - x1 * c01

    if abs(det_c0_c1) > 1e-12:
        alpha_l = det_x_c1 / det_c0_c1
        alpha_r = det_c0_x / det_c0_c1
    else:
        alpha_l = 0.0
        alpha_r = 0.0

    seg_len = _dist(p0, p3)
    eps = 1e-6 * seg_len
    if alpha_l < eps or alpha_r < eps:
        dist = seg_len / 3.0
        c1 = _add(p0, _scale(t_hat1, dist))
        c2 = _add(p3, _scale(t_hat2, dist))
        return (p0, c1, c2, p3)

    c1 = _add(p0, _scale(t_hat1, alpha_l))
    c2 = _add(p3, _scale(t_hat2, alpha_r))
    return (p0, c1, c2, p3)


def _bezier_eval_deriv1(
    p0: Point2D, p1: Point2D, p2: Point2D, p3: Point2D, t: float
) -> Point2D:
    mt = 1.0 - t
    dx = 3.0 * mt * mt * (p1[0] - p0[0]) + 6.0 * mt * t * (p2[0] - p1[0]) + 3.0 * t * t * (p3[0] - p2[0])
    dy = 3.0 * mt * mt * (p1[1] - p0[1]) + 6.0 * mt * t * (p2[1] - p1[1]) + 3.0 * t * t * (p3[1] - p2[1])
    return (dx, dy)


def _bezier_eval_deriv2(
    p0: Point2D, p1: Point2D, p2: Point2D, p3: Point2D, t: float
) -> Point2D:
    mt = 1.0 - t
    dx = 6.0 * mt * (p2[0] - 2.0 * p1[0] + p0[0]) + 6.0 * t * (p3[0] - 2.0 * p2[0] + p1[0])
    dy = 6.0 * mt * (p2[1] - 2.0 * p1[1] + p0[1]) + 6.0 * t * (p3[1] - 2.0 * p2[1] + p1[1])
    return (dx, dy)


def _newton_raphson_root_find(
    bez: tuple[Point2D, Point2D, Point2D, Point2D],
    pt: Point2D,
    u: float,
) -> float:
    p0, p1, p2, p3 = bez
    q = eval_cubic_bezier(p0, p1, p2, p3, u)
    q1 = _bezier_eval_deriv1(p0, p1, p2, p3, u)
    q2 = _bezier_eval_deriv2(p0, p1, p2, p3, u)
    diff = _sub(q, pt)
    numerator = _dot(diff, q1)
    denominator = _dot(q1, q1) + _dot(diff, q2)
    if abs(denominator) <= 1e-12:
        return u
    return max(0.0, min(1.0, u - numerator / denominator))


def _reparameterize(
    pts: Sequence[Point2D],
    u: Sequence[float],
    bez: tuple[Point2D, Point2D, Point2D, Point2D],
) -> list[float]:
    return [_newton_raphson_root_find(bez, pts[i], u[i]) for i in range(len(pts))]


def _compute_max_bezier_error(
    pts: Sequence[Point2D],
    bez: tuple[Point2D, Point2D, Point2D, Point2D],
    u: Sequence[float],
) -> tuple[float, int]:
    p0, p1, p2, p3 = bez
    max_dist = 0.0
    split_point = len(pts) // 2
    for i in range(1, len(pts) - 1):
        q = eval_cubic_bezier(p0, p1, p2, p3, u[i])
        d = _dist(q, pts[i])
        if d >= max_dist:
            max_dist = d
            split_point = i
    return (max_dist, split_point)


def _fit_cubic_recursive(
    pts: Sequence[Point2D],
    t_hat1: Point2D,
    t_hat2: Point2D,
    tol: float,
) -> list[tuple[Any, ...]]:
    n = len(pts)
    if n == 2:
        p0, p3 = pts[0], pts[1]
        dist = _dist(p0, p3) / 3.0
        c1 = _add(p0, _scale(t_hat1, dist))
        c2 = _add(p3, _scale(t_hat2, dist))
        return [("bezier", p0, c1, c2, p3)]

    u = _chord_length_parameterize(pts)
    bez = _generate_bezier(pts, u, t_hat1, t_hat2)
    max_err, split_idx = _compute_max_bezier_error(pts, bez, u)

    if max_err <= tol:
        return [("bezier", bez[0], bez[1], bez[2], bez[3])]

    if max_err <= tol * 4.0:
        for _ in range(_MAX_NR_ITERATIONS):
            u_prime = _reparameterize(pts, u, bez)
            bez = _generate_bezier(pts, u_prime, t_hat1, t_hat2)
            max_err, split_idx = _compute_max_bezier_error(pts, bez, u_prime)
            if max_err <= tol:
                return [("bezier", bez[0], bez[1], bez[2], bez[3])]
            u = u_prime

    # Split at max error point
    split_idx = max(1, min(n - 2, split_idx))
    v1 = _sub(pts[split_idx - 1], pts[split_idx])
    v2 = _sub(pts[split_idx], pts[split_idx + 1])
    t_hat_center = _normalize(_scale(_add(v1, v2), 0.5))
    if t_hat_center == (0.0, 0.0):
        t_hat_center = _normalize(_sub(pts[split_idx - 1], pts[split_idx + 1]))

    left = _fit_cubic_recursive(pts[: split_idx + 1], t_hat1, t_hat_center, tol)
    right = _fit_cubic_recursive(
        pts[split_idx:], (-t_hat_center[0], -t_hat_center[1]), t_hat2, tol
    )
    return left + right


def _fit_bezier_chain(pts: list[Point2D], tol: float) -> list[tuple[Any, ...]]:
    n = len(pts)
    if n < 2:
        return []
    if n == 2:
        p0, p1 = pts[0], pts[1]
        c1 = (p0[0] + (p1[0] - p0[0]) / 3.0, p0[1] + (p1[1] - p0[1]) / 3.0)
        c2 = (p0[0] + 2.0 * (p1[0] - p0[0]) / 3.0, p0[1] + 2.0 * (p1[1] - p0[1]) / 3.0)
        return [("bezier", p0, c1, c2, p1)]

    # Closed loop with no sharp corners: split at midpoint first
    if n >= 4 and _dist(pts[0], pts[-1]) <= _EPS:
        mid = n // 2
        t_start = _normalize(_sub(pts[1], pts[-2]))
        t_mid = _normalize(_sub(pts[mid - 1], pts[mid + 1]))
        left = _fit_cubic_recursive(pts[: mid + 1], t_start, t_mid, tol)
        right = _fit_cubic_recursive(
            pts[mid:], (-t_mid[0], -t_mid[1]), (-t_start[0], -t_start[1]), tol
        )
        return left + right

    t_hat1 = _normalize(_sub(pts[1], pts[0]))
    t_hat2 = _normalize(_sub(pts[-2], pts[-1]))
    return _fit_cubic_recursive(pts, t_hat1, t_hat2, tol)


# ---------------------------------------------------------------------------
# Mode 3: Circular Arc fitting ("arc")
# ---------------------------------------------------------------------------


def _kasa_circle_fit(pts: Sequence[Point2D]) -> tuple[float, float, float] | None:
    """Fit a circle ``(cx, cy, r)`` using Kåsa algebraic least squares."""
    n = len(pts)
    if n < 3:
        return None
    mx = sum(p[0] for p in pts) / n
    my = sum(p[1] for p in pts) / n

    s_uu = 0.0
    s_uv = 0.0
    s_vv = 0.0
    s_uuu = 0.0
    s_vvv = 0.0
    s_uvv = 0.0
    s_vuu = 0.0

    for x, y in pts:
        u = x - mx
        v = y - my
        u2 = u * u
        v2 = v * v
        s_uu += u2
        s_uv += u * v
        s_vv += v2
        s_uuu += u2 * u
        s_vvv += v2 * v
        s_uvv += u * v2
        s_vuu += v * u2

    det = s_uu * s_vv - s_uv * s_uv
    if abs(det) <= 1e-12:
        return None

    rhs1 = 0.5 * (s_uuu + s_uvv)
    rhs2 = 0.5 * (s_vvv + s_vuu)
    uc = (rhs1 * s_vv - rhs2 * s_uv) / det
    vc = (s_uu * rhs2 - s_uv * rhs1) / det

    cx = mx + uc
    cy = my + vc
    r = math.sqrt(uc * uc + vc * vc + (s_uu + s_vv) / n)
    if not (math.isfinite(cx) and math.isfinite(cy) and math.isfinite(r)):
        return None
    if r <= _EPS or r > _MAX_ARC_RADIUS:
        return None
    return (cx, cy, r)


def _evaluate_arc_fit(
    pts: Sequence[Point2D],
    cx: float,
    cy: float,
    r: float,
) -> tuple[float, int, Point2D] | None:
    """Evaluate radial and angular fit of ``pts`` against circle ``(cx, cy, r)``.

    Returns ``(max_error, worst_index, mid_point)`` or ``None`` if degenerate.
    """
    p0 = pts[0]
    p1 = pts[-1]
    p_mid_sample = pts[len(pts) // 2]

    # Ensure endpoints are close to the circle
    if abs(_dist(p0, (cx, cy)) - r) > r * 0.5 or abs(_dist(p1, (cx, cy)) - r) > r * 0.5:
        return None

    a0 = math.atan2(p0[1] - cy, p0[0] - cx)
    am = math.atan2(p_mid_sample[1] - cy, p_mid_sample[0] - cx)
    a1 = math.atan2(p1[1] - cy, p1[0] - cx)

    two_pi = 2.0 * math.pi
    ccw_m = (am - a0) % two_pi
    ccw_1 = (a1 - a0) % two_pi
    if ccw_m < ccw_1:
        sweep = ccw_1
    else:
        sweep = ccw_1 - two_pi

    if abs(sweep) <= 1e-6 or abs(sweep) >= two_pi - 1e-6:
        return None

    mid_angle = a0 + 0.5 * sweep
    mid_pt: Point2D = (cx + r * math.cos(mid_angle), cy + r * math.sin(mid_angle))

    # Check collinearity of p0, mid_pt, p1
    cross = (mid_pt[0] - p0[0]) * (p1[1] - p0[1]) - (mid_pt[1] - p0[1]) * (p1[0] - p0[0])
    if abs(cross) <= _EPS:
        return None

    max_err = 0.0
    worst_idx = len(pts) // 2
    for i, pt in enumerate(pts):
        radial_err = abs(_dist(pt, (cx, cy)) - r)
        # Check angular containment
        ai = math.atan2(pt[1] - cy, pt[0] - cx)
        if sweep > 0.0:
            rel = (ai - a0) % two_pi
            if rel > sweep + 0.05 and (two_pi - rel) > 0.05:
                # Point lies outside the arc sweep; penalize with distance to nearest endpoint
                err = min(_dist(pt, p0), _dist(pt, p1))
            else:
                err = radial_err
        else:
            rel = (a0 - ai) % two_pi
            abs_sweep = -sweep
            if rel > abs_sweep + 0.05 and (two_pi - rel) > 0.05:
                err = min(_dist(pt, p0), _dist(pt, p1))
            else:
                err = radial_err

        if err > max_err:
            max_err = err
            worst_idx = i

    return (max_err, worst_idx, mid_pt)


def _fit_arc_recursive(pts: Sequence[Point2D], tol: float) -> list[tuple[Any, ...]]:
    n = len(pts)
    if n < 2:
        return []
    if n == 2:
        return [("line", pts[0], pts[1])]

    # Near-collinear fallback: if a straight line already fits within tolerance, use line
    max_line_err = 0.0
    for i in range(1, n - 1):
        d = _point_to_segment_dist(pts[i], pts[0], pts[-1])
        if d > max_line_err:
            max_line_err = d
    if max_line_err <= tol:
        return [("line", pts[0], pts[-1])]

    # Try Kåsa fit, then 3-point circle fit
    circle = _kasa_circle_fit(pts)
    if circle is None:
        circle = _circle_from_3_points(pts[0], pts[n // 2], pts[-1])

    split_idx = n // 2
    if circle is not None:
        cx, cy, r = circle
        if _EPS < r <= _MAX_ARC_RADIUS:
            eval_res = _evaluate_arc_fit(pts, cx, cy, r)
            if eval_res is not None:
                max_err, worst_idx, mid_pt = eval_res
                if max_err <= tol:
                    return [("arc", pts[0], mid_pt, pts[-1])]
                split_idx = worst_idx

    split_idx = max(1, min(n - 2, split_idx))
    left = _fit_arc_recursive(pts[: split_idx + 1], tol)
    right = _fit_arc_recursive(pts[split_idx:], tol)
    return left + right


def _fit_arc_chain(pts: list[Point2D], tol: float) -> list[tuple[Any, ...]]:
    n = len(pts)
    if n < 2:
        return []
    # Closed loop with no sharp corners: split into 3 open sub-chains
    if n >= 4 and _dist(pts[0], pts[-1]) <= _EPS:
        i1 = max(1, n // 3)
        i2 = max(i1 + 1, (2 * n) // 3)
        if i2 >= n - 1:
            return _fit_arc_recursive(pts[: n // 2 + 1], tol) + _fit_arc_recursive(pts[n // 2 :], tol)
        return (
            _fit_arc_recursive(pts[: i1 + 1], tol)
            + _fit_arc_recursive(pts[i1 : i2 + 1], tol)
            + _fit_arc_recursive(pts[i2:], tol)
        )
    return _fit_arc_recursive(pts, tol)


# ---------------------------------------------------------------------------
# Path assembly & public API
# ---------------------------------------------------------------------------


def _subdivide_segment(seg: tuple[Any, ...]) -> tuple[tuple[Any, ...], tuple[Any, ...]]:
    """Split a single fitted segment in half (used to guarantee >= 3 nodes on closed paths)."""
    kind = seg[0]
    if kind == "line":
        p0, p1 = seg[1], seg[2]
        mid = (0.5 * (p0[0] + p1[0]), 0.5 * (p0[1] + p1[1]))
        return (("line", p0, mid), ("line", mid, p1))
    if kind == "bezier":
        p0, c1, c2, p3 = seg[1], seg[2], seg[3], seg[4]
        m01 = (0.5 * (p0[0] + c1[0]), 0.5 * (p0[1] + c1[1]))
        m12 = (0.5 * (c1[0] + c2[0]), 0.5 * (c1[1] + c2[1]))
        m23 = (0.5 * (c2[0] + p3[0]), 0.5 * (c2[1] + p3[1]))
        m012 = (0.5 * (m01[0] + m12[0]), 0.5 * (m01[1] + m12[1]))
        m123 = (0.5 * (m12[0] + m23[0]), 0.5 * (m12[1] + m23[1]))
        mid = (0.5 * (m012[0] + m123[0]), 0.5 * (m012[1] + m123[1]))
        return (("bezier", p0, m01, m012, mid), ("bezier", mid, m123, m23, p3))
    # arc
    p0, mid, p1 = seg[1], seg[2], seg[3]
    pts = _sample_arc(p0, mid, p1, steps=4)
    return (("arc", p0, pts[1], pts[2]), ("arc", pts[2], pts[3], p1))


def _assemble_path(
    segments: list[tuple[Any, ...]],
    closed: bool,
    template_params: dict[str, Any],
) -> dict[str, Any]:
    segs = list(segments)
    while closed and len(segs) < 3:
        # Subdivide the segment with largest chord length
        longest_idx = max(range(len(segs)), key=lambda i: _dist(segs[i][1], segs[i][-1]))
        s1, s2 = _subdivide_segment(segs[longest_idx])
        segs[longest_idx : longest_idx + 1] = [s1, s2]

    n_segs = len(segs)
    n_nodes = n_segs if closed else n_segs + 1

    nodes: list[dict[str, Any]] = []
    for i in range(n_nodes):
        pt = segs[i][1] if i < n_segs else segs[-1][-1]
        nodes.append(
            {
                "x": float(pt[0]),
                "y": float(pt[1]),
                "smooth": False,
                "h_in": None,
                "h_out": None,
            }
        )

    spans: list[dict[str, Any]] = []
    for i, seg in enumerate(segs):
        next_i = (i + 1) % n_nodes
        kind = seg[0]
        if kind == "line":
            spans.append({"type": "line"})
        elif kind == "bezier":
            c1, c2 = seg[2], seg[3]
            nodes[i]["h_out"] = [float(c1[0]), float(c1[1])]
            nodes[next_i]["h_in"] = [float(c2[0]), float(c2[1])]
            spans.append({"type": "bezier"})
        elif kind == "arc":
            mid = seg[2]
            spans.append({"type": "arc", "mid": [float(mid[0]), float(mid[1])]})
        else:
            spans.append({"type": "line"})

    # Mark smooth nodes where h_in and h_out are collinear and opposite
    for node in nodes:
        hi = node["h_in"]
        ho = node["h_out"]
        if hi is not None and ho is not None:
            v_in = _normalize((hi[0] - node["x"], hi[1] - node["y"]))
            v_out = _normalize((ho[0] - node["x"], ho[1] - node["y"]))
            if _dot(v_in, v_out) < -0.995:
                node["smooth"] = True

    validate_path_data(nodes, spans, closed)

    out = dict(template_params)
    out["nodes"] = nodes
    out["spans"] = spans
    out["closed"] = closed
    return out


def fit_path_to_curves(
    path_params: dict[str, Any],
    *,
    mode: str = DEFAULT_FIT_MODE,
    tolerance_mm: float = DEFAULT_TOLERANCE_MM,
    keep_sharp_corners: bool = True,
    corner_angle_deg: float = DEFAULT_CORNER_ANGLE_DEG,
) -> FitResult:
    """Fit smooth Bezier curves, circular arcs, or simplified lines to a ``path_2d`` dict.

    Parameters
    ----------
    path_params:
        A ``path_2d`` parameter dictionary containing ``"nodes"``, ``"spans"``, and ``"closed"``.
    mode:
        One of ``"bezier"``, ``"arc"``, or ``"line"``.
    tolerance_mm:
        Maximum allowed deviation in millimetres (must be finite and ``> 0``).
    keep_sharp_corners:
        When ``True``, split the path at vertices whose turning angle is
        ``>= corner_angle_deg`` so sharp corners are preserved.
    corner_angle_deg:
        Turning angle threshold in degrees ``(0, 180]`` for sharp corner detection.

    Returns
    -------
    FitResult
        Contains the fitted ``path_params``, ``before_spans``, and ``after_spans``.
    """
    if mode not in FIT_MODES:
        raise ValueError(f"Unknown fit mode {mode!r}; expected one of {FIT_MODES}.")
    if not _is_finite_number(tolerance_mm) or float(tolerance_mm) <= 0.0:
        raise ValueError(f"tolerance_mm must be a finite number > 0, got {tolerance_mm!r}.")
    if not _is_finite_number(corner_angle_deg) or not (0.0 < float(corner_angle_deg) <= 180.0):
        raise ValueError(
            f"corner_angle_deg must be a finite number in (0, 180], got {corner_angle_deg!r}."
        )
    if not isinstance(path_params, dict):
        raise ValueError("path_params must be a dict.")

    nodes = path_params.get("nodes")
    spans = path_params.get("spans")
    closed = bool(path_params.get("closed", False))
    validate_path_data(nodes, spans, closed)

    before_spans = len(spans)
    tol = float(tolerance_mm)
    angle_deg = float(corner_angle_deg)

    pts = _flatten_path(nodes, spans, closed)
    if len(pts) < (3 if closed else 2):
        # Degenerate input; return a safe copy unchanged
        out_params = dict(path_params)
        return FitResult(path_params=out_params, before_spans=before_spans, after_spans=before_spans)

    chains = _split_at_corners(pts, closed, bool(keep_sharp_corners), angle_deg)

    fitted_segments: list[tuple[Any, ...]] = []
    for chain in chains:
        if mode == "line":
            fitted_segments.extend(_fit_line_chain(chain, tol))
        elif mode == "bezier":
            fitted_segments.extend(_fit_bezier_chain(chain, tol))
        elif mode == "arc":
            fitted_segments.extend(_fit_arc_chain(chain, tol))

    out_params = _assemble_path(fitted_segments, closed, path_params)
    return FitResult(
        path_params=out_params,
        before_spans=before_spans,
        after_spans=len(out_params["spans"]),
    )
