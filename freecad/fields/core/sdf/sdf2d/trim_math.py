# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Pure-Python 2D intersection, scissor-trim, and open-vector join math.

Zero FreeCAD or Qt imports — fully unit-testable headless.
Operates on ``path_2d`` dicts: ``{"nodes": [...], "spans": [...], "closed": bool, "filled": bool}``.
"""

from __future__ import annotations

import copy
import math
from typing import Any, Sequence

from .path_math import eval_cubic_bezier, validate_path_data

ALLOWED_JOIN_MODES: tuple[str, ...] = ("line", "smooth", "move", "move_center", "move_first", "move_last")


def _dist(a: Sequence[float], b: Sequence[float]) -> float:
    return math.hypot(float(b[0]) - float(a[0]), float(b[1]) - float(a[1]))


def _lerp_pt(a: Sequence[float], b: Sequence[float], t: float) -> tuple[float, float]:
    return (
        float(a[0]) + (float(b[0]) - float(a[0])) * t,
        float(a[1]) + (float(b[1]) - float(a[1])) * t,
    )


def _circle_from_three_points(
    a0: Sequence[float],
    a_mid: Sequence[float],
    a1: Sequence[float],
    eps: float = 1e-9,
) -> tuple[float, float, float] | None:
    """Return ``(cx, cy, r)`` for the circle through 3 points, or ``None`` if collinear."""
    x1, y1 = float(a0[0]), float(a0[1])
    x2, y2 = float(a_mid[0]), float(a_mid[1])
    x3, y3 = float(a1[0]), float(a1[1])
    d = 2.0 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) <= eps:
        return None
    s1 = x1 * x1 + y1 * y1
    s2 = x2 * x2 + y2 * y2
    s3 = x3 * x3 + y3 * y3
    cx = (s1 * (y2 - y3) + s2 * (y3 - y1) + s3 * (y1 - y2)) / d
    cy = (s1 * (x3 - x2) + s2 * (x1 - x3) + s3 * (x2 - x1)) / d
    r = math.hypot(x1 - cx, y1 - cy)
    if r <= eps:
        return None
    return (cx, cy, r)


def _arc_sweep_info(
    a0: Sequence[float],
    a_mid: Sequence[float],
    a1: Sequence[float],
    eps: float = 1e-9,
) -> tuple[float, float, float, float, float] | None:
    """Return ``(cx, cy, r, start_angle, sweep)`` where ``a_mid`` lies along ``sweep``."""
    circ = _circle_from_three_points(a0, a_mid, a1, eps=eps)
    if circ is None:
        return None
    cx, cy, r = circ
    ang0 = math.atan2(float(a0[1]) - cy, float(a0[0]) - cx)
    ang_m = math.atan2(float(a_mid[1]) - cy, float(a_mid[0]) - cx)
    ang1 = math.atan2(float(a1[1]) - cy, float(a1[0]) - cx)

    ccw_m = (ang_m - ang0) % (2.0 * math.pi)
    ccw_1 = (ang1 - ang0) % (2.0 * math.pi)
    if ccw_m < ccw_1:
        sweep = ccw_1
    else:
        sweep = ccw_1 - 2.0 * math.pi
    return (cx, cy, r, ang0, sweep)


def _angle_to_arc_t(
    angle: float,
    start_angle: float,
    sweep: float,
    eps: float = 1e-7,
) -> float | None:
    """Map ``angle`` to ``t in [0.0, 1.0]`` along the arc, or ``None`` if outside."""
    if abs(sweep) <= 1e-12:
        return None
    if sweep > 0.0:
        delta = (angle - start_angle) % (2.0 * math.pi)
        if delta > sweep + eps:
            if abs(delta - 2.0 * math.pi) <= eps:
                delta = 0.0
            else:
                return None
        t = delta / sweep
    else:
        delta = (start_angle - angle) % (2.0 * math.pi)
        abs_sweep = -sweep
        if delta > abs_sweep + eps:
            if abs(delta - 2.0 * math.pi) <= eps:
                delta = 0.0
            else:
                return None
        t = delta / abs_sweep
    return max(0.0, min(1.0, t))


def intersect_line_line(
    p0: Sequence[float],
    p1: Sequence[float],
    q0: Sequence[float],
    q1: Sequence[float],
    eps: float = 1e-9,
) -> list[tuple[float, float, tuple[float, float]]]:
    """Return ``[(t_a, t_b, (x, y))]`` if line segments ``p0-p1`` and ``q0-q1`` intersect."""
    ax, ay = float(p0[0]), float(p0[1])
    bx, by = float(p1[0]), float(p1[1])
    cx, cy = float(q0[0]), float(q0[1])
    dx, dy = float(q1[0]), float(q1[1])

    rx, ry = bx - ax, by - ay
    sx, sy = dx - cx, dy - cy
    denom = rx * sy - ry * sx
    if abs(denom) <= eps:
        return []

    qpx, qpy = cx - ax, cy - ay
    t_a = (qpx * sy - qpy * sx) / denom
    t_b = (qpx * ry - qpy * rx) / denom
    if -eps <= t_a <= 1.0 + eps and -eps <= t_b <= 1.0 + eps:
        ta_c = max(0.0, min(1.0, t_a))
        tb_c = max(0.0, min(1.0, t_b))
        return [(ta_c, tb_c, (ax + ta_c * rx, ay + ta_c * ry))]
    return []


def intersect_line_arc(
    p0: Sequence[float],
    p1: Sequence[float],
    a0: Sequence[float],
    a_mid: Sequence[float],
    a1: Sequence[float],
    eps: float = 1e-9,
) -> list[tuple[float, float, tuple[float, float]]]:
    """Return ``[(t_line, t_arc, (x, y)), ...]`` for line segment vs circular arc."""
    info = _arc_sweep_info(a0, a_mid, a1, eps=eps)
    if info is None:
        return intersect_line_line(p0, p1, a0, a1, eps=eps)
    cx, cy, r, ang0, sweep = info

    x0, y0 = float(p0[0]), float(p0[1])
    dx, dy = float(p1[0]) - x0, float(p1[1]) - y0
    fx, fy = x0 - cx, y0 - cy

    a = dx * dx + dy * dy
    if a <= eps * eps:
        return []
    b = 2.0 * (fx * dx + fy * dy)
    c = fx * fx + fy * fy - r * r
    disc = b * b - 4.0 * a * c
    if disc < -eps:
        return []
    disc = max(0.0, disc)
    sqrt_d = math.sqrt(disc)

    candidates = [(-b - sqrt_d) / (2.0 * a)]
    if sqrt_d > eps:
        candidates.append((-b + sqrt_d) / (2.0 * a))

    hits: list[tuple[float, float, tuple[float, float]]] = []
    for t_line in candidates:
        if -eps <= t_line <= 1.0 + eps:
            tl = max(0.0, min(1.0, t_line))
            ix = x0 + tl * dx
            iy = y0 + tl * dy
            ang = math.atan2(iy - cy, ix - cx)
            t_arc = _angle_to_arc_t(ang, ang0, sweep)
            if t_arc is not None:
                hits.append((tl, t_arc, (ix, iy)))
    return hits


def intersect_arc_arc(
    a0: Sequence[float],
    a_mid: Sequence[float],
    a1: Sequence[float],
    b0: Sequence[float],
    b_mid: Sequence[float],
    b1: Sequence[float],
    eps: float = 1e-9,
) -> list[tuple[float, float, tuple[float, float]]]:
    """Return ``[(t_a, t_b, (x, y)), ...]`` for circular arc vs circular arc."""
    info_a = _arc_sweep_info(a0, a_mid, a1, eps=eps)
    info_b = _arc_sweep_info(b0, b_mid, b1, eps=eps)
    if info_a is None and info_b is None:
        return intersect_line_line(a0, a1, b0, b1, eps=eps)
    if info_a is None:
        return intersect_line_arc(a0, a1, b0, b_mid, b1, eps=eps)
    if info_b is None:
        return [
            (t_arc, t_line, pt)
            for (t_line, t_arc, pt) in intersect_line_arc(b0, b1, a0, a_mid, a1, eps=eps)
        ]

    cx1, cy1, r1, ang1, sweep1 = info_a
    cx2, cy2, r2, ang2, sweep2 = info_b
    d = math.hypot(cx2 - cx1, cy2 - cy1)
    if d <= eps or d > r1 + r2 + eps or d < abs(r1 - r2) - eps:
        return []

    a = (r1 * r1 - r2 * r2 + d * d) / (2.0 * d)
    h_sq = r1 * r1 - a * a
    if h_sq < -eps:
        return []
    h = math.sqrt(max(0.0, h_sq))

    ux, uy = (cx2 - cx1) / d, (cy2 - cy1) / d
    px, py = cx1 + a * ux, cy1 + a * uy
    pts = [(px + h * (-uy), py + h * ux)]
    if h > eps:
        pts.append((px - h * (-uy), py - h * ux))

    hits: list[tuple[float, float, tuple[float, float]]] = []
    for ix, iy in pts:
        ta = _angle_to_arc_t(math.atan2(iy - cy1, ix - cx1), ang1, sweep1)
        tb = _angle_to_arc_t(math.atan2(iy - cy2, ix - cx2), ang2, sweep2)
        if ta is not None and tb is not None:
            hits.append((ta, tb, (ix, iy)))
    return hits


def span_geom_from_path(
    nodes: Sequence[dict[str, Any]],
    spans: Sequence[dict[str, Any]],
    span_idx: int,
    closed: bool,
) -> dict[str, Any]:
    """Build a self-contained geometry dict for ``spans[span_idx]``."""
    n = len(nodes)
    start_node = nodes[span_idx]
    end_node = nodes[(span_idx + 1) % n] if closed else nodes[span_idx + 1]
    span = spans[span_idx]
    p0 = (float(start_node["x"]), float(start_node["y"]))
    p1 = (float(end_node["x"]), float(end_node["y"]))
    stype = span.get("type", "line")
    if stype == "arc" and span.get("mid") is not None:
        mid = (float(span["mid"][0]), float(span["mid"][1]))
        return {"type": "arc", "p0": p0, "p1": p1, "mid": mid}
    if stype == "bezier":
        h_out = start_node.get("h_out")
        h_in = end_node.get("h_in")
        c1 = (float(h_out[0]), float(h_out[1])) if h_out is not None else p0
        c2 = (float(h_in[0]), float(h_in[1])) if h_in is not None else p1
        return {"type": "bezier", "p0": p0, "p1": p1, "c1": c1, "c2": c2}
    return {"type": "line", "p0": p0, "p1": p1}


def _bezier_flatness(
    p0: tuple[float, float],
    c1: tuple[float, float],
    c2: tuple[float, float],
    p1: tuple[float, float],
) -> float:
    """Upper bound on cubic Bezier deviation from chord ``p0-p1``."""
    ux = 3.0 * c1[0] - 2.0 * p0[0] - p1[0]
    uy = 3.0 * c1[1] - 2.0 * p0[1] - p1[1]
    vx = 3.0 * c2[0] - 2.0 * p1[0] - p0[0]
    vy = 3.0 * c2[1] - 2.0 * p1[1] - p0[1]
    return math.sqrt(max(ux * ux + uy * uy, vx * vx + vy * vy)) / 4.0


def _sample_bezier_adaptive(
    p0: tuple[float, float],
    c1: tuple[float, float],
    c2: tuple[float, float],
    p1: tuple[float, float],
    t0: float,
    t1: float,
    tol: float,
    depth: int,
    out: list[tuple[float, tuple[float, float]]],
) -> None:
    if depth <= 0 or _bezier_flatness(p0, c1, c2, p1) <= tol:
        out.append((t1, p1))
        return
    # de Casteljau at 0.5
    m01 = _lerp_pt(p0, c1, 0.5)
    m12 = _lerp_pt(c1, c2, 0.5)
    m23 = _lerp_pt(c2, p1, 0.5)
    m012 = _lerp_pt(m01, m12, 0.5)
    m123 = _lerp_pt(m12, m23, 0.5)
    mid = _lerp_pt(m012, m123, 0.5)
    tm = 0.5 * (t0 + t1)
    _sample_bezier_adaptive(p0, m01, m012, mid, t0, tm, tol, depth - 1, out)
    _sample_bezier_adaptive(mid, m123, m23, p1, tm, t1, tol, depth - 1, out)


def _sample_geom_polyline(
    geom: dict[str, Any],
    tol: float = 0.01,
) -> list[tuple[float, tuple[float, float]]]:
    """Return ``[(t, (x, y)), ...]`` sampling ``geom`` within ``tol``."""
    stype = geom["type"]
    p0, p1 = geom["p0"], geom["p1"]
    if stype == "line":
        return [(0.0, p0), (1.0, p1)]
    if stype == "arc":
        info = _arc_sweep_info(p0, geom["mid"], p1)
        if info is None:
            return [(0.0, p0), (1.0, p1)]
        cx, cy, r, ang0, sweep = info
        if r <= 1e-9:
            return [(0.0, p0), (1.0, p1)]
        # Sagitta error <= tol => dtheta <= 2 * acos(1 - tol/r)
        ratio = max(0.0, min(1.0, 1.0 - tol / r))
        max_step = max(2.0 * math.acos(ratio), 1e-3)
        steps = max(8, min(128, int(math.ceil(abs(sweep) / max_step))))
        pts: list[tuple[float, tuple[float, float]]] = []
        for i in range(steps + 1):
            t = i / steps
            ang = ang0 + sweep * t
            pts.append((t, (cx + r * math.cos(ang), cy + r * math.sin(ang))))
        return pts
    # bezier
    out: list[tuple[float, tuple[float, float]]] = [(0.0, p0)]
    _sample_bezier_adaptive(p0, geom["c1"], geom["c2"], p1, 0.0, 1.0, max(tol, 1e-5), 10, out)
    return out


def intersect_spans(
    geom_a: dict[str, Any],
    geom_b: dict[str, Any],
    tol: float = 0.01,
) -> list[tuple[float, float, tuple[float, float]]]:
    """Intersect two span geometry dicts, returning ``[(t_a, t_b, (x, y)), ...]``."""
    ta, tb = geom_a["type"], geom_b["type"]
    if ta == "line" and tb == "line":
        return intersect_line_line(geom_a["p0"], geom_a["p1"], geom_b["p0"], geom_b["p1"])
    if ta == "line" and tb == "arc":
        return intersect_line_arc(
            geom_a["p0"], geom_a["p1"], geom_b["p0"], geom_b["mid"], geom_b["p1"]
        )
    if ta == "arc" and tb == "line":
        return [
            (t_arc, t_line, pt)
            for (t_line, t_arc, pt) in intersect_line_arc(
                geom_b["p0"], geom_b["p1"], geom_a["p0"], geom_a["mid"], geom_a["p1"]
            )
        ]
    if ta == "arc" and tb == "arc":
        return intersect_arc_arc(
            geom_a["p0"], geom_a["mid"], geom_a["p1"],
            geom_b["p0"], geom_b["mid"], geom_b["p1"],
        )

    # At least one span is a cubic Bezier: adaptive polyline subdivision.
    poly_a = _sample_geom_polyline(geom_a, tol=tol)
    poly_b = _sample_geom_polyline(geom_b, tol=tol)
    raw_hits: list[tuple[float, float, tuple[float, float]]] = []
    for i in range(len(poly_a) - 1):
        ta0, pa0 = poly_a[i]
        ta1, pa1 = poly_a[i + 1]
        for j in range(len(poly_b) - 1):
            tb0, pb0 = poly_b[j]
            tb1, pb1 = poly_b[j + 1]
            for local_a, local_b, pt in intersect_line_line(pa0, pa1, pb0, pb1):
                u_a = ta0 + local_a * (ta1 - ta0)
                u_b = tb0 + local_b * (tb1 - tb0)
                raw_hits.append((u_a, u_b, pt))

    # Deduplicate hits within 1e-4 in parameter space.
    deduped: list[tuple[float, float, tuple[float, float]]] = []
    for hit in raw_hits:
        if not any(abs(hit[0] - prev[0]) < 1e-4 and abs(hit[1] - prev[1]) < 1e-4 for prev in deduped):
            deduped.append(hit)
    return deduped


def split_span_at_t(
    geom: dict[str, Any],
    t: float,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split ``geom`` at parameter ``t`` in ``(0, 1)`` into ``(left_geom, right_geom)``."""
    if not (0.0 < t < 1.0):
        raise ValueError(f"Split parameter t must be strictly in (0, 1), got {t}.")
    stype = geom["type"]
    p0, p1 = geom["p0"], geom["p1"]
    if stype == "line":
        mid = _lerp_pt(p0, p1, t)
        return (
            {"type": "line", "p0": p0, "p1": mid},
            {"type": "line", "p0": mid, "p1": p1},
        )
    if stype == "arc":
        info = _arc_sweep_info(p0, geom["mid"], p1)
        if info is None:
            mid = _lerp_pt(p0, p1, t)
            return (
                {"type": "line", "p0": p0, "p1": mid},
                {"type": "line", "p0": mid, "p1": p1},
            )
        cx, cy, r, ang0, sweep = info
        ang_split = ang0 + sweep * t
        ang_ml = ang0 + sweep * (0.5 * t)
        ang_mr = ang0 + sweep * (0.5 * (1.0 + t))
        split_pt = (cx + r * math.cos(ang_split), cy + r * math.sin(ang_split))
        mid_l = (cx + r * math.cos(ang_ml), cy + r * math.sin(ang_ml))
        mid_r = (cx + r * math.cos(ang_mr), cy + r * math.sin(ang_mr))
        return (
            {"type": "arc", "p0": p0, "p1": split_pt, "mid": mid_l},
            {"type": "arc", "p0": split_pt, "p1": p1, "mid": mid_r},
        )
    # Exact de Casteljau subdivision for cubic Bezier
    c1, c2 = geom["c1"], geom["c2"]
    q0 = _lerp_pt(p0, c1, t)
    q1 = _lerp_pt(c1, c2, t)
    q2 = _lerp_pt(c2, p1, t)
    r0 = _lerp_pt(q0, q1, t)
    r1 = _lerp_pt(q1, q2, t)
    s0 = _lerp_pt(r0, r1, t)
    return (
        {"type": "bezier", "p0": p0, "p1": s0, "c1": q0, "c2": r0},
        {"type": "bezier", "p0": s0, "p1": p1, "c1": r1, "c2": q2},
    )


def _subspan(geom: dict[str, Any], t0: float, t1: float) -> dict[str, Any]:
    """Extract sub-span of ``geom`` on ``[t0, t1]``."""
    cur = geom
    if t0 > 1e-6:
        _, cur = split_span_at_t(cur, t0)
        rem = 1.0 - t0
        t1_scaled = (t1 - t0) / rem if rem > 1e-9 else 1.0
    else:
        t1_scaled = t1
    if t1_scaled < 1.0 - 1e-6:
        cur, _ = split_span_at_t(cur, max(1e-6, min(1.0 - 1e-6, t1_scaled)))
    return cur


def _path_from_geoms(geoms: Sequence[dict[str, Any]], closed: bool = False) -> dict[str, Any]:
    """Reconstruct a valid ``path_2d`` dict from a contiguous sequence of span geoms."""
    if not geoms:
        raise ValueError("Cannot construct a path from zero spans.")
    nodes: list[dict[str, Any]] = []
    spans: list[dict[str, Any]] = []
    for idx, g in enumerate(geoms):
        if idx == 0:
            nodes.append({"x": g["p0"][0], "y": g["p0"][1], "h_in": None, "h_out": None, "smooth": False})
        if not (closed and idx == len(geoms) - 1):
            nodes.append({"x": g["p1"][0], "y": g["p1"][1], "h_in": None, "h_out": None, "smooth": False})
        end_idx = 0 if (closed and idx == len(geoms) - 1) else idx + 1
        stype = g["type"]
        if stype == "bezier":
            nodes[idx]["h_out"] = [g["c1"][0], g["c1"][1]]
            nodes[end_idx]["h_in"] = [g["c2"][0], g["c2"][1]]
            spans.append({"type": "bezier"})
        elif stype == "arc":
            spans.append({"type": "arc", "mid": [g["mid"][0], g["mid"][1]]})
        else:
            spans.append({"type": "line"})
    return {"nodes": nodes, "spans": spans, "closed": closed, "filled": False}


def _path_to_geoms(path: dict[str, Any]) -> list[dict[str, Any]]:
    nodes = path["nodes"]
    spans = path["spans"]
    closed = bool(path.get("closed", False))
    return [span_geom_from_path(nodes, spans, i, closed) for i in range(len(spans))]


def find_all_span_intersections(
    paths: Sequence[dict[str, Any]],
    target_path_idx: int,
    target_span_idx: int,
    tol: float = 0.01,
) -> list[float]:
    """Return sorted unique intersection ``t`` values in ``(0, 1)`` on the target span."""
    target_path = paths[target_path_idx]
    target_geom = span_geom_from_path(
        target_path["nodes"],
        target_path["spans"],
        target_span_idx,
        bool(target_path.get("closed", False)),
    )
    ts: list[float] = []
    for p_idx, path in enumerate(paths):
        closed = bool(path.get("closed", False))
        n_spans = len(path["spans"])
        for s_idx in range(n_spans):
            if p_idx == target_path_idx and s_idx == target_span_idx:
                continue
            other_geom = span_geom_from_path(path["nodes"], path["spans"], s_idx, closed)
            for t_a, _t_b, _pt in intersect_spans(target_geom, other_geom, tol=tol):
                if 1e-5 < t_a < 1.0 - 1e-5:
                    ts.append(t_a)
    ts.sort()
    deduped: list[float] = []
    for t in ts:
        if not deduped or abs(t - deduped[-1]) > 1e-4:
            deduped.append(t)
    return deduped


def _closest_point_on_geom(
    geom: dict[str, Any],
    px: float,
    py: float,
    tol: float = 0.05,
) -> tuple[float, float]:
    """Return ``(distance, t_param)`` for the closest point on ``geom`` to ``(px, py)``."""
    poly = _sample_geom_polyline(geom, tol=tol)
    best_dist = float("inf")
    best_t = 0.0
    for i in range(len(poly) - 1):
        t0, a = poly[i]
        t1, b = poly[i + 1]
        vx, vy = b[0] - a[0], b[1] - a[1]
        len_sq = vx * vx + vy * vy
        if len_sq <= 1e-12:
            u = 0.0
        else:
            u = max(0.0, min(1.0, ((px - a[0]) * vx + (py - a[1]) * vy) / len_sq))
        cx, cy = a[0] + u * vx, a[1] + u * vy
        d = math.hypot(px - cx, py - cy)
        if d < best_dist:
            best_dist = d
            best_t = t0 + u * (t1 - t0)
    return (best_dist, best_t)


def trim_span_at_point(
    paths: Sequence[dict[str, Any]],
    px: float,
    py: float,
    hit_radius: float = 3.0,
    auto_rejoin: bool = True,
    tol: float = 0.01,
    targets: int | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Trim the span closest to ``(px, py)`` back to its nearest intersections.

    Only ``paths[:targets]`` (all when ``None``) can be trimmed; the rest are cutters: their
    spans cut the target's but are never picked. Returns ``(new_paths, did_trim)``.
    """
    best_hit: tuple[float, int, int, float] | None = None
    for p_idx, path in enumerate(paths[:targets]):
        closed = bool(path.get("closed", False))
        for s_idx in range(len(path["spans"])):
            geom = span_geom_from_path(path["nodes"], path["spans"], s_idx, closed)
            d, t_click = _closest_point_on_geom(geom, px, py)
            if d <= hit_radius and (best_hit is None or d < best_hit[0]):
                best_hit = (d, p_idx, s_idx, t_click)

    if best_hit is None:
        return ([copy.deepcopy(p) for p in paths], False)

    _, p_idx, s_idx, t_click = best_hit
    target_path = paths[p_idx]
    closed = bool(target_path.get("closed", False))
    geoms = _path_to_geoms(target_path)
    target_geom = geoms[s_idx]

    ts = find_all_span_intersections(paths, p_idx, s_idx, tol=tol)
    t_left = max((t for t in ts if t < t_click), default=0.0)
    t_right = min((t for t in ts if t > t_click), default=1.0)

    prefix_sub = [_subspan(target_geom, 0.0, t_left)] if t_left > 1e-5 else []
    suffix_sub = [_subspan(target_geom, t_right, 1.0)] if t_right < 1.0 - 1e-5 else []

    replacement_paths: list[dict[str, Any]] = []
    if closed:
        # Removing [t_left, t_right] from a closed path opens it into one continuous open path
        # starting at suffix_sub -> geoms[s_idx+1:] -> geoms[:s_idx] -> prefix_sub.
        new_geoms = suffix_sub + geoms[s_idx + 1 :] + geoms[:s_idx] + prefix_sub
        if new_geoms:
            replacement_paths.append(_path_from_geoms(new_geoms, closed=False))
    else:
        left_geoms = geoms[:s_idx] + prefix_sub
        right_geoms = suffix_sub + geoms[s_idx + 1 :]
        if left_geoms:
            replacement_paths.append(_path_from_geoms(left_geoms, closed=False))
        if right_geoms:
            replacement_paths.append(_path_from_geoms(right_geoms, closed=False))

    result = [copy.deepcopy(p) for i, p in enumerate(paths) if i != p_idx]
    result[p_idx:p_idx] = replacement_paths

    if auto_rejoin:
        result, _ = join_open_paths(result, tolerance=max(tol * 2.0, 0.05), mode="move")

    return (result, True)


def _reverse_path_geoms(geoms: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    rev: list[dict[str, Any]] = []
    for g in reversed(geoms):
        stype = g["type"]
        if stype == "bezier":
            rev.append({"type": "bezier", "p0": g["p1"], "p1": g["p0"], "c1": g["c2"], "c2": g["c1"]})
        elif stype == "arc":
            rev.append({"type": "arc", "p0": g["p1"], "p1": g["p0"], "mid": g["mid"]})
        else:
            rev.append({"type": "line", "p0": g["p1"], "p1": g["p0"]})
    return rev


def _span_tangent_at_end(geom: dict[str, Any], at_start: bool) -> tuple[float, float]:
    """Return an approximate unit tangent vector pointing outward at the span endpoint."""
    p0, p1 = geom["p0"], geom["p1"]
    if geom["type"] == "bezier":
        a, b = (geom["c1"], p0) if at_start else (geom["c2"], p1)
        dx, dy = b[0] - a[0], b[1] - a[1]
    else:
        dx, dy = (p0[0] - p1[0], p0[1] - p1[1]) if at_start else (p1[0] - p0[0], p1[1] - p0[1])
    length = math.hypot(dx, dy)
    if length <= 1e-9:
        return (1.0, 0.0)
    return (dx / length, dy / length)


def _connector_geom(
    geoms_a: list[dict[str, Any]],
    geoms_b: list[dict[str, Any]],
    mode: str,
) -> list[dict[str, Any]]:
    """Return 0 or 1 connecting span geom between end of ``geoms_a`` and start of ``geoms_b``."""
    end_a = geoms_a[-1]["p1"]
    start_b = geoms_b[0]["p0"]
    gap = _dist(end_a, start_b)
    if gap <= 1e-6 or mode in ("move", "move_center", "move_first", "move_last"):
        if mode == "move_first":
            target = end_a
        elif mode == "move_last":
            target = start_b
        else:
            target = _lerp_pt(end_a, start_b, 0.5)
        geoms_a[-1] = dict(geoms_a[-1], p1=target)
        geoms_b[0] = dict(geoms_b[0], p0=target)
        return []
    if mode == "smooth":
        tx_a, ty_a = _span_tangent_at_end(geoms_a[-1], at_start=False)
        tx_b, ty_b = _span_tangent_at_end(geoms_b[0], at_start=True)
        handle_len = gap / 3.0
        c1 = (end_a[0] + tx_a * handle_len, end_a[1] + ty_a * handle_len)
        c2 = (start_b[0] + tx_b * handle_len, start_b[1] + ty_b * handle_len)
        return [{"type": "bezier", "p0": end_a, "p1": start_b, "c1": c1, "c2": c2}]
    return [{"type": "line", "p0": end_a, "p1": start_b}]


def count_joinable_open_paths(
    paths: Sequence[dict[str, Any]],
    tolerance: float | None = 0.5,
) -> tuple[int, int]:
    """Return ``(open_path_count, joinable_pair_count)`` for Task Panel display."""
    open_paths = [p for p in paths if not bool(p.get("closed", False)) and len(p.get("nodes", [])) >= 2]
    open_count = len(open_paths)
    if open_count == 0 or (tolerance is not None and tolerance < 0.0):
        return (open_count, 0)
    _, joins = join_open_paths(open_paths, tolerance=tolerance, mode="line")
    return (open_count, joins)


def join_open_paths(
    paths: Sequence[dict[str, Any]],
    tolerance: float | None = 0.5,
    mode: str = "move_center",
) -> tuple[list[dict[str, Any]], int]:
    """Join open ``path_2d`` dicts whose endpoints are within ``tolerance`` (or any distance if ``None``).

    ``mode`` must be one of ``"move_center"`` (alias ``"move"``), ``"move_first"``,
    ``"move_last"``, ``"line"``, or ``"smooth"``.
    Returns ``(new_paths, joins_performed)``.
    """
    if mode not in ALLOWED_JOIN_MODES:
        raise ValueError(f"Unknown join mode {mode!r}; expected one of {ALLOWED_JOIN_MODES}.")
    if tolerance is not None and tolerance < 0.0:
        raise ValueError(f"Tolerance must be >= 0, got {tolerance}.")
    max_dist = float("inf") if tolerance is None else float(tolerance)

    closed_out: list[dict[str, Any]] = []
    open_geoms: list[list[dict[str, Any]]] = []
    for p in paths:
        if bool(p.get("closed", False)):
            closed_out.append(copy.deepcopy(p))
        elif len(p.get("spans", [])) >= 1:
            open_geoms.append(_path_to_geoms(p))

    joins = 0
    while True:
        best_pair: tuple[float, int, int, bool, bool] | None = None
        for i in range(len(open_geoms)):
            s_i = open_geoms[i][0]["p0"]
            e_i = open_geoms[i][-1]["p1"]
            for j in range(i + 1, len(open_geoms)):
                s_j = open_geoms[j][0]["p0"]
                e_j = open_geoms[j][-1]["p1"]
                combos = [
                    (_dist(e_i, s_j), False, False),
                    (_dist(e_i, e_j), False, True),
                    (_dist(s_i, s_j), True, False),
                    (_dist(s_i, e_j), True, True),
                ]
                for d, rev_i, rev_j in combos:
                    if d <= max_dist and (best_pair is None or d < best_pair[0]):
                        best_pair = (d, i, j, rev_i, rev_j)

        if best_pair is None:
            break

        _, i, j, rev_i, rev_j = best_pair
        ga = _reverse_path_geoms(open_geoms[i]) if rev_i else list(open_geoms[i])
        gb = _reverse_path_geoms(open_geoms[j]) if rev_j else list(open_geoms[j])
        conn = _connector_geom(ga, gb, mode)
        merged = ga + conn + gb
        open_geoms[i] = merged
        open_geoms.pop(j)
        joins += 1

    # Check if any remaining open paths can now be closed onto themselves.
    # When tolerance is None (any distance), only self-close if no multi-path joins happened
    # (i.e. user clicked Join on a single open path to close it).
    allow_self_close = (tolerance is not None) or (joins == 0)
    final_open: list[dict[str, Any]] = []
    for geoms in open_geoms:
        start_pt = geoms[0]["p0"]
        end_pt = geoms[-1]["p1"]
        if allow_self_close and len(geoms) >= 2 and _dist(start_pt, end_pt) <= max_dist:
            if _dist(start_pt, end_pt) <= 1e-6 or mode in ("move", "move_center", "move_first", "move_last"):
                if mode == "move_first":
                    target = start_pt
                elif mode == "move_last":
                    target = end_pt
                else:
                    target = _lerp_pt(start_pt, end_pt, 0.5)
                geoms[0] = dict(geoms[0], p0=target)
                geoms[-1] = dict(geoms[-1], p1=target)
                closed_out.append(_path_from_geoms(geoms, closed=True))
            else:
                conn = _connector_geom(geoms, geoms, mode)
                closed_out.append(_path_from_geoms(geoms + conn, closed=True))
            joins += 1
        else:
            final_open.append(_path_from_geoms(geoms, closed=False))

    return (closed_out + final_open, joins)
