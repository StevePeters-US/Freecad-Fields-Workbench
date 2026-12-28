# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Curve sampling helpers for Fields spline values.

- `spline_world_pts`: samples a `Spline` in world space (open stays open).
- `spline_control_points`: the spline's world-space points.
- `spline_segments_in_placement`: its Beziers projected into a placement's local XY.
- `compute_best_fit_placement`, `compute_curve_rmf_frames`: plane fit and sweep frames.
"""
import FreeCAD
import math
from freecad.fields.core import fld_logger
from freecad.fields.core.graph.geometry_values import segments_from_lists


def spline_world_pts(spline, n_samples=256):
    """World-space FreeCAD.Vectors sampled along `spline`.

    One Part.BezierCurve edge per non-degenerate segment, joined in a wire and
    discretized. An open spline is sampled open; it is never closed here.
    """
    import Part
    from freecad.fields.core.graph.geometry_values import _is_degenerate
    edges = []
    for seg in spline.segments:
        if _is_degenerate(seg):
            continue
        bc = Part.BezierCurve()
        bc.setPoles([FreeCAD.Vector(*p) for p in seg])
        edges.append(Part.Edge(bc))
    if not edges:
        return []
    return list(Part.Wire(edges).discretize(Number=n_samples))


def spline_control_points(spline):
    """The world-space points of `spline` (FreeCAD.Vectors): p0 of every segment, plus p3 of
    the last segment when the spline is open."""
    segs = spline.segments
    pts = [FreeCAD.Vector(*s[0]) for s in segs]
    if segs and not spline.closed:
        pts.append(FreeCAD.Vector(*segs[-1][3]))
    return pts


def spline_segments_in_placement(spline, placement):
    """`spline`'s segments projected into `placement`'s local XY: (p0, p1, p2, p3) of (x, y).

    A Bezier is affine-invariant, so each control point is projected on its own. An open
    spline gets the straight closing span from its last p3 back to its first p0, so the
    result is always a closed loop.
    """
    inv = placement.inverse()

    def to_2d(p):
        v = inv.multVec(FreeCAD.Vector(*p))
        return (v.x, v.y)

    segs = [tuple(to_2d(p) for p in seg) for seg in spline.segments]
    if segs and not spline.closed:
        a, b = segs[-1][3], segs[0][0]
        segs.append((a,
                     (a[0] + (b[0] - a[0]) / 3.0, a[1] + (b[1] - a[1]) / 3.0),
                     (a[0] + 2.0 * (b[0] - a[0]) / 3.0, a[1] + 2.0 * (b[1] - a[1]) / 3.0),
                     b))
    return segs


def as_loops(splines) -> list:
    """`splines` (one Spline or a sequence of them) as a list.

    Raises:
        ValueError: none, or several of which one is open (an open curve alone is closed by
            a straight span).
    """
    loops = [splines] if hasattr(splines, "segments") else list(splines)
    if not loops:
        raise ValueError("there is no curve")
    if len(loops) > 1 and not all(s.closed for s in loops):
        raise ValueError("every loop of a shape with several loops must be closed")
    return loops


def largest_loop_points(loops, n_samples=64) -> list:
    """The sampled points of the loop enclosing the largest area: the one whose plane the
    other loops are projected into."""
    def area(pts):
        total = FreeCAD.Vector()
        for a, b in zip(pts, pts[1:] + pts[:1]):
            total = total + a.cross(b)
        return total.Length

    sampled = [spline_world_pts(s, n_samples=n_samples) for s in loops]
    return sampled[0] if len(sampled) == 1 else max(sampled, key=area)


def even_odd_segments(loops_2d) -> list:
    """The segments of closed 2D loops in one list, wound so that a loop inside another is a
    hole (even-odd): counter-clockwise at an even nesting depth, clockwise at an odd one.
    Sdf2dBezierCurve fills where the winding number is not zero, which then agrees."""
    if len(loops_2d) == 1:
        return list(loops_2d[0])

    def polygon(segs):
        out = []
        for p0, p1, p2, p3 in segs:
            for i in range(16):
                t = i / 16.0
                s = 1.0 - t
                w = (s * s * s, 3 * s * s * t, 3 * s * t * t, t * t * t)
                out.append(tuple(sum(c * p[k] for c, p in zip(w, (p0, p1, p2, p3)))
                                 for k in (0, 1)))
        return out

    def inside(pt, poly):
        hit = False
        for a, b in zip(poly, poly[1:] + poly[:1]):
            if (a[1] > pt[1]) != (b[1] > pt[1]):
                if pt[0] < a[0] + (pt[1] - a[1]) * (b[0] - a[0]) / (b[1] - a[1]):
                    hit = not hit
        return hit

    polys = [polygon(segs) for segs in loops_2d]
    out = []
    for i, (segs, poly) in enumerate(zip(loops_2d, polys)):
        # a point in the middle of the first segment, not a corner two loops may share
        depth = sum(inside(poly[8], other) for j, other in enumerate(polys) if j != i)
        ccw = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(poly, poly[1:] + poly[:1])) > 0
        if ccw != (depth % 2 == 0):
            segs = [tuple(reversed(s)) for s in reversed(segs)]
        out.extend(segs)
    return out


def compute_best_fit_placement(pts_world, fallback_placement=None):
    """
    Compute a FreeCAD.Placement whose Z axis is the best-fit plane normal
    for the given world-space points, using the Newell method.

    The X/Y axes are chosen to be consistent with fallback_placement's X
    axis (projected onto the fit plane) when provided, or a standard
    perpendicular otherwise.

    Returns a FreeCAD.Placement with Base = centroid of points, or
    fallback_placement if the fit fails.

    There are four ways the fit can fail -- too few points, a degenerate Newell
    normal, and a collapsed X or Y axis. All four are logged and all four return
    `fallback_placement` unchanged, so the caller receives its own input back and
    cannot distinguish a fitted plane from an unfitted one except from the log.
    """
    n = len(pts_world)
    if n < 3:
        fld_logger.debug(
            f"compute_best_fit_placement: only {n} point(s); returning the "
            f"fallback placement unfitted."
        )
        return fallback_placement

    cx = sum(p.x for p in pts_world) / n
    cy = sum(p.y for p in pts_world) / n
    cz = sum(p.z for p in pts_world) / n
    centroid = FreeCAD.Vector(cx, cy, cz)

    # Newell's method: area-weighted polygon normal
    nx, ny, nz = 0.0, 0.0, 0.0
    for i in range(n):
        j = (i + 1) % n
        pi, pj = pts_world[i], pts_world[j]
        nx += (pi.y - pj.y) * (pi.z + pj.z)
        ny += (pi.z - pj.z) * (pi.x + pj.x)
        nz += (pi.x - pj.x) * (pi.y + pj.y)

    length = math.sqrt(nx * nx + ny * ny + nz * nz)
    if length < 1e-10:
        fld_logger.debug(
            f"compute_best_fit_placement: Newell normal degenerate "
            f"(|n|={length:.3e}) over {n} points -- the curve is collinear or "
            f"a point cloud. Returning the fallback placement unfitted."
        )
        return fallback_placement

    normal = FreeCAD.Vector(nx / length, ny / length, nz / length)

    # Ensure normal is in the same hemisphere as the fallback Z axis
    if fallback_placement is not None:
        wp_z = fallback_placement.Rotation.multVec(FreeCAD.Vector(0, 0, 1))
        if normal.dot(wp_z) < 0:
            normal = FreeCAD.Vector(-normal.x, -normal.y, -normal.z)

    # Build X axis: project fallback X axis onto the fit plane, or use a default
    if fallback_placement is not None:
        wp_x = fallback_placement.Rotation.multVec(FreeCAD.Vector(1, 0, 0))
        dot_nx = wp_x.dot(normal)
        x_axis = FreeCAD.Vector(
            wp_x.x - normal.x * dot_nx,
            wp_x.y - normal.y * dot_nx,
            wp_x.z - normal.z * dot_nx,
        )
        if x_axis.Length < 1e-6:
            x_axis = None
    else:
        x_axis = None

    if x_axis is None:
        # Default: pick a vector not parallel to normal
        if abs(normal.z) < 0.9:
            candidate = FreeCAD.Vector(0, 0, 1)
        else:
            candidate = FreeCAD.Vector(1, 0, 0)
        x_axis = normal.cross(candidate)

    x_len = x_axis.Length
    if x_len < 1e-10:
        fld_logger.debug(
            f"compute_best_fit_placement: X axis collapsed (|x|={x_len:.3e}) "
            f"after projecting onto the fit plane. Returning the fallback "
            f"placement unfitted."
        )
        return fallback_placement
    x_axis = x_axis / x_len

    y_axis = normal.cross(x_axis)
    y_len = y_axis.Length
    if y_len < 1e-10:
        fld_logger.warn(
            f"compute_best_fit_placement: Y axis collapsed (|y|={y_len:.3e}). "
            f"normal and x_axis are parallel, which cannot happen for valid "
            f"inputs after the projection above -- the arithmetic went wrong, "
            f"not the input. Returning the fallback placement unfitted."
        )
        return fallback_placement
    y_axis = y_axis / y_len

    # Build 4x4 rotation+translation matrix (column-major rotation: columns = axes)
    m = FreeCAD.Matrix(
        x_axis.x, y_axis.x, normal.x, centroid.x,
        x_axis.y, y_axis.y, normal.y, centroid.y,
        x_axis.z, y_axis.z, normal.z, centroid.z,
        0.0,      0.0,      0.0,      1.0,
    )
    return FreeCAD.Placement(m)


def closed_spline_profile_2d(spline):
    """Closed `spline` as a 2D sweep profile: an Sdf2dBezierCurve of its segments in its
    best-fit plane, whose Base is the centroid of its control points, so the profile is
    centred on the path it is swept along. (Centroid of the samples would be off-centre by
    the sampling's asymmetry: 0.016 mm on a 4 x 2 rectangle.)

    Raises:
        ValueError: the spline is open, does not span a plane, or no segments project.
    """
    from freecad.fields.core.sdf.sdf2d.bezier_curve import Sdf2dBezierCurve
    if not spline.closed:
        raise ValueError("must be closed")
    plane = compute_best_fit_placement(spline_world_pts(spline, n_samples=64),
                                       fallback_placement=None)
    if plane is None:
        raise ValueError("does not span a plane")
    ctrl = spline_control_points(spline)
    if ctrl:
        n = len(ctrl)
        centre = FreeCAD.Vector(sum(p.x for p in ctrl) / n, sum(p.y for p in ctrl) / n,
                                sum(p.z for p in ctrl) / n)
        plane = FreeCAD.Placement(centre, plane.Rotation)
    segs = spline_segments_in_placement(spline, plane)
    if not segs:
        raise ValueError("has no usable segments")
    return Sdf2dBezierCurve(segs)


def compute_curve_rmf_frames(segments_3d, is_closed=False):
    """Compute Rotation-Minimizing Frames (RMF) at segment endpoints for a 3D Bezier curve.

    Returns list of dicts per segment with keys 't0', 'n0', 'b0', 't1', 'n1', 'b1',
    representing unit tangent, normal, and binormal at the segment start (t=0) and end (t=1).

    `is_closed` only matters for genuinely non-planar curves. A parallel-transported
    frame carried once around a closed space curve comes back rotated by the holonomy
    angle, so the profile at the seam would not meet itself; the correction spreads
    that angle evenly over the arc length (Wang et al. 2008, sec. 5). Planar curves
    have zero holonomy -- the binormal is the constant plane normal -- so the planar
    fast path needs no correction and ignores the flag.
    """
    import numpy as np

    if not segments_3d:
        return []

    # Check if curve is planar
    pts = np.array([pt for seg in segments_3d for pt in seg], dtype=np.float64)
    centroid = pts.mean(axis=0)
    shifted = pts - centroid
    _, s_vals, vh = np.linalg.svd(shifted)
    is_planar = len(s_vals) >= 3 and s_vals[2] < 1e-4

    if is_planar:
        normal_plane = vh[2]
        frames = []
        for p0, p1, p2, p3 in segments_3d:
            p0, p1, p2, p3 = np.array(p0), np.array(p1), np.array(p2), np.array(p3)
            t0 = 3.0 * (p1 - p0)
            len_t0 = np.linalg.norm(t0)
            if len_t0 <= 1e-9:
                t0 = p2 - p0
                len_t0 = np.linalg.norm(t0)
                if len_t0 <= 1e-9:
                    t0 = p3 - p0
                    len_t0 = np.linalg.norm(t0)
            t0 = t0 / len_t0 if len_t0 > 1e-9 else np.array([0.0, 0.0, 1.0])
            b0 = normal_plane / np.linalg.norm(normal_plane)
            n0 = np.cross(b0, t0)
            len_n0 = np.linalg.norm(n0)
            n0 = n0 / len_n0 if len_n0 > 1e-9 else np.array([1.0, 0.0, 0.0])

            t1 = 3.0 * (p3 - p2)
            len_t1 = np.linalg.norm(t1)
            if len_t1 <= 1e-9:
                t1 = p3 - p1
                len_t1 = np.linalg.norm(t1)
                if len_t1 <= 1e-9:
                    t1 = p3 - p0
                    len_t1 = np.linalg.norm(t1)
            t1 = t1 / len_t1 if len_t1 > 1e-9 else t0
            b1 = b0
            n1 = np.cross(b1, t1)
            len_n1 = np.linalg.norm(n1)
            n1 = n1 / len_n1 if len_n1 > 1e-9 else n0
            frames.append({'t0': t0, 'n0': n0, 'b0': b0, 't1': t1, 'n1': n1, 'b1': b1})
        return frames

    # General 3D Space Curve: Double Reflection Method
    frames = []
    p0_first = np.array(segments_3d[0][0])
    p1_first = np.array(segments_3d[0][1])
    t_start = p1_first - p0_first
    len_t = np.linalg.norm(t_start)
    if len_t <= 1e-9:
        t_start = np.array(segments_3d[0][2]) - p0_first
        len_t = np.linalg.norm(t_start)
    t_curr = t_start / len_t if len_t > 1e-9 else np.array([0.0, 0.0, 1.0])

    seed = np.array([0.0, 0.0, 1.0]) if abs(t_curr[2]) < 0.9 else np.array([0.0, 1.0, 0.0])
    n_curr = np.cross(t_curr, seed)
    len_n = np.linalg.norm(n_curr)
    n_curr = n_curr / len_n if len_n > 1e-9 else np.array([1.0, 0.0, 0.0])

    for seg in segments_3d:
        p0, p1, p2, p3 = (np.array(pt) for pt in seg)
        t0 = 3.0 * (p1 - p0)
        len_t0 = np.linalg.norm(t0)
        if len_t0 <= 1e-9:
            t0 = p2 - p0
            len_t0 = np.linalg.norm(t0)
        t0 = t0 / len_t0 if len_t0 > 1e-9 else t_curr
        n0 = n_curr - np.dot(n_curr, t0) * t0
        len_n0 = np.linalg.norm(n0)
        n0 = n0 / len_n0 if len_n0 > 1e-9 else n_curr
        b0 = np.cross(t0, n0)

        t1 = 3.0 * (p3 - p2)
        len_t1 = np.linalg.norm(t1)
        if len_t1 <= 1e-9:
            t1 = p3 - p1
            len_t1 = np.linalg.norm(t1)
        t1 = t1 / len_t1 if len_t1 > 1e-9 else t0

        v1 = p3 - p0
        c1 = np.dot(v1, v1)
        if c1 > 1e-12:
            n0_refl = n0 - (2.0 / c1) * np.dot(v1, n0) * v1
            t0_refl = t0 - (2.0 / c1) * np.dot(v1, t0) * v1
            v2 = t1 - t0_refl
            c2 = np.dot(v2, v2)
            if c2 > 1e-12:
                n1 = n0_refl - (2.0 / c2) * np.dot(v2, n0_refl) * v2
            else:
                n1 = n0_refl
        else:
            n1 = n0
        n1 = n1 - np.dot(n1, t1) * t1
        len_n1 = np.linalg.norm(n1)
        n1 = n1 / len_n1 if len_n1 > 1e-9 else n0
        b1 = np.cross(t1, n1)

        frames.append({'t0': t0, 'n0': n0, 'b0': b0, 't1': t1, 'n1': n1, 'b1': b1})
        n_curr = n1
        t_curr = t1

    if is_closed:
        _close_rmf_frames(frames, segments_3d)

    return frames


def _close_rmf_frames(frames, segments_3d):
    """Spread the parallel-transport holonomy of a closed space curve over its length.

    Rotates every frame about its own tangent by angle * s/L, where `angle` is the
    mismatch between the frame arriving back at the seam and the frame that left it.
    The start frame (s=0) is untouched and the end frame (s=L) lands exactly on it,
    so the swept profile meets itself at the seam. Modifies `frames` in place.
    """
    import numpy as np

    last, first = frames[-1], frames[0]
    seam_gap = np.linalg.norm(np.array(segments_3d[-1][3]) - np.array(segments_3d[0][0]))
    if seam_gap > 1e-6:
        return  # caller claims closed but the curve does not actually meet; leave alone

    t_end, n_end, b_end = last['t1'], last['n1'], last['b1']
    ref = first['n0'] - np.dot(first['n0'], t_end) * t_end
    len_ref = np.linalg.norm(ref)
    if len_ref <= 1e-9:
        return  # start normal is parallel to the seam tangent; no meaningful angle
    ref = ref / len_ref

    angle = math.atan2(float(np.dot(ref, b_end)), float(np.dot(ref, n_end)))
    if abs(angle) < 1e-12:
        return

    seg_lengths = []
    for p0, p1, p2, p3 in segments_3d:
        p0a, p1a, p2a, p3a = np.array(p0), np.array(p1), np.array(p2), np.array(p3)
        chord = np.linalg.norm(p3a - p0a)
        poly = (np.linalg.norm(p1a - p0a) + np.linalg.norm(p2a - p1a)
                + np.linalg.norm(p3a - p2a))
        seg_lengths.append(0.5 * (chord + poly))
    total = sum(seg_lengths)
    if total <= 1e-9:
        return

    accum = 0.0
    for fr, seg_len in zip(frames, seg_lengths):
        for suffix, s in (('0', accum), ('1', accum + seg_len)):
            phi = angle * (s / total)
            c, sn = math.cos(phi), math.sin(phi)
            n, b = fr['n' + suffix], fr['b' + suffix]
            fr['n' + suffix] = c * n + sn * b
            fr['b' + suffix] = c * b - sn * n
        accum += seg_len
