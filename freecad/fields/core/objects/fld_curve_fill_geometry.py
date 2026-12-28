# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Curve-fill / patch geometry helpers.

Fitting a height field over a curve's best-fit plane (`solve_height_field`, used by the
`fill` graph node and the SDF extrusion), and extracting Coons-patch corner/handle data
from a pool of boundary curves for the cage.
"""
import numpy as np
import FreeCAD

from freecad.fields.core import fld_logger


def _curve_plane_and_local_points(spline, n_samples=64):
    """(best-fit plane, boundary points in that plane's frame) for a closed spline.

    Both the height-field solve and the picking mesh need exactly this, and neither
    the curve sampling nor the PCA fit is free, so it lives in one place rather than
    being repeated per rebuild. The fallback plane is the world plane.
    """
    if spline is None:
        return FreeCAD.Placement(), []

    from freecad.fields.core.sdf.curve_sampler import (
        spline_world_pts, compute_best_fit_placement)
    world_pts = spline_world_pts(spline, n_samples=n_samples)

    fallback = FreeCAD.Placement()
    best_fit = compute_best_fit_placement(world_pts, fallback_placement=fallback)
    plane = best_fit if best_fit is not None else fallback

    # The best-fit plane minimises out-of-plane deviation, which is not the
    # same as being a projection the boundary is simple on. Settle that here, once,
    # because this plane is what the height solve, the disk mesh and
    # `_to_local_frame` all work in -- they must not disagree about it.
    from freecad.fields.core.sdf.sdf_curve_fill_extrusion import simple_projection_placement
    simple = simple_projection_placement(world_pts, plane, label=spline.label or None)
    if simple is not None:
        plane = simple

    m_inv = plane.inverse()
    return plane, [m_inv.multVec(p) for p in world_pts]


# How far off its own best-fit plane a boundary may sit and still be filled as flat,
# as a fraction of the boundary's in-plane extent. ~7um on a 70mm curve.
PLANARITY_REL_TOL = 1e-4


def fill_is_planar(lp_pts):
    """Does this boundary's fill take the planar fast path?

    One answer, because three callers need it: `solve_height_field`,
    the SDF extrusion's choice between an exact plane cap and a heightmap cap, and the
    face task panel, which greys Tension out on exactly the curves whose fill ignores
    it. The first two were carrying their own copy of the threshold. A fourth copy in
    the panel would be the one that drifts, and a control greyed out while the solver
    still reads it -- or live while it does not -- is worse than never greying it.

    `lp_pts` are the boundary points in the frame of their own best-fit plane, so z IS
    the out-of-plane deviation. An empty boundary is planar; there is nothing to be out
    of plane.
    """
    if not lp_pts:
        return True
    xs = [p.x for p in lp_pts]
    ys = [p.y for p in lp_pts]
    extent = max(max(xs) - min(xs), max(ys) - min(ys), 1.0)
    return max(abs(p.z) for p in lp_pts) < (PLANARITY_REL_TOL * extent)


def curve_fill_is_planar(spline):
    """`fill_is_planar` for a caller holding only the spline -- i.e. the task panel.

    Returns False if the curve cannot be sampled or fitted: the panel uses this to
    decide whether to grey a control out, and leaving a live control enabled is the
    harmless failure.
    """
    if spline is None:
        return True
    try:
        _, lp_pts = _curve_plane_and_local_points(spline)
    except Exception as e:
        fld_logger.debug(f"curve_fill_is_planar: no plane for "
                         f"{getattr(spline, 'label', '?')}: {e}")
        return False
    return fill_is_planar(lp_pts)


# Solved height fields, keyed by (boundary, resolution, tension, plane); bounded so a
# document of many fills cannot grow it without limit.
_HEIGHT_FIELD_CACHE = {}
_HEIGHT_FIELD_CACHE_MAX = 16


def solve_height_field(spline, tension, resolution=256):
    """Solve, or fetch from the cache, the boundary height field of a closed spline.

    Returns (grid, bounds, is_planar). A planar boundary, and one with no height
    field on any plane, return (None, None, True).
    """
    plane, lp_pts = _curve_plane_and_local_points(spline)
    if fill_is_planar(lp_pts):
        fld_logger.info("SDF face: planar fast path")
        return (None, None, True)

    tension = float(tension)
    # Tension picks the operator the fill is solved with, so it belongs in the key:
    # left out, the first solve would be handed back for every later value.
    m = plane
    b_key = tuple((round(p.x, 6), round(p.y, 6), round(p.z, 6)) for p in lp_pts)
    # The projection axis lives in the plane's ROTATION, and two projections
    # of one curve share a Base, so the rotation is part of the key.
    axes = [m.Rotation.multVec(FreeCAD.Vector(*a)) for a in ((1, 0, 0), (0, 1, 0), (0, 0, 1))]
    axes_key = tuple(round(c, 6) for w in axes for c in (w.x, w.y, w.z))
    key = (b_key, int(resolution), round(tension, 6),
           (round(m.Base.x, 6), round(m.Base.y, 6), round(m.Base.z, 6)), axes_key)
    if key in _HEIGHT_FIELD_CACHE:
        return _HEIGHT_FIELD_CACHE[key]

    from freecad.fields.core.sdf.sdf_curve_fill_extrusion import solve_boundary_height_field
    try:
        grid, bounds = solve_boundary_height_field(
            spline, plane, resolution=resolution, tension=tension)
        fld_logger.info(f"SDF face: solved height field grid {grid.shape}")
        res = (grid, bounds, False)
    except ValueError as ve:
        # A knotted boundary has no height field; name it, take the
        # planar fill, and cache that like a success.
        fld_logger.warn(f"SDF face {spline.label or '?'}: {ve}")
        res = (None, None, True)

    if len(_HEIGHT_FIELD_CACHE) >= _HEIGHT_FIELD_CACHE_MAX:
        _HEIGHT_FIELD_CACHE.pop(next(iter(_HEIGHT_FIELD_CACHE)))
    _HEIGHT_FIELD_CACHE[key] = res
    return res


def is_cage_member(obj) -> bool:
    """True for an object Cage from Surfaces accepts: a curve."""
    from freecad.fields.core.graph.curve_access import is_curve_object
    return is_curve_object(obj)


def _curve_name(spline):
    """A spline's name in messages: its label, which patch_specs_from_splines fills in."""
    return spline.label or "curve"


def _segments_of(spline):
    """The spline's cubic Bezier segments in world space."""
    return list(spline.segments)


def _reverse_segments(segs):
    """The same path walked backwards: segment order flipped, each segment flipped."""
    return [(s[3], s[2], s[1], s[0]) for s in reversed(segs)]


def _dist(a, b):
    return float(np.linalg.norm(np.asarray(a, dtype=np.float64) - np.asarray(b, dtype=np.float64)))


def _spec_from_segments(name, segs):
    """One Coons patch spec from 3 or 4 end-to-end segments.

    The corners are the segment start points; the handles are each segment's two inner
    control points.

    Raises:
        ValueError: any other segment count, naming `name` and the count.
    """
    if len(segs) not in (3, 4):
        raise ValueError(f"{name}: {len(segs)} segments, needs 3 or 4 segments")
    return {
        "corners": np.array([s[0] for s in segs], dtype=np.float64),
        "handles": np.array([p for s in segs for p in (s[1], s[2])], dtype=np.float64),
    }


def _chain_curves(curves, tol=1e-3):
    """Order and direct 2-4 open curves into a closed loop, or None.

    Returns [(curve, is_reversed), ...]. Joints are compared within `tol` on the curves'
    world-space segment end points.
    """
    import itertools
    n = len(curves)
    if n < 2 or n > 4:
        return None
    segs = {id(c): _segments_of(c) for c in curves}
    if any(not s for s in segs.values()):
        return None

    def start(c, rev):
        s = segs[id(c)]
        return s[-1][3] if rev else s[0][0]

    def end(c, rev):
        s = segs[id(c)]
        return s[0][0] if rev else s[-1][3]

    for p in itertools.permutations(curves):
        for dirs in itertools.product([False, True], repeat=n):
            if all(_dist(end(p[i], dirs[i]), start(p[(i + 1) % n], dirs[(i + 1) % n])) <= tol
                   for i in range(n)):
                return list(zip(p, dirs))
    return None


def _find_curve_loops(curves, tol=1e-3):
    """Find all closed loops of 2-4 open curves in a pool of curves."""
    import itertools
    pool = list(curves)
    loops = []

    while len(pool) >= 2:
        found_loop = False
        for k in [2, 3, 4]:
            if k > len(pool):
                continue
            for subset in itertools.combinations(pool, k):
                chained = _chain_curves(subset, tol=tol)
                if chained:
                    loops.append(chained)
                    for c, _ in chained:
                        pool[:] = [x for x in pool if x is not c]
                    found_loop = True
                    break
            if found_loop:
                break
        if not found_loop:
            break
    return loops


def _unchained_error(leftover):
    """A ValueError naming the open curves that join no loop, and the closest gap."""
    ends = {}
    for c in leftover:
        s = _segments_of(c)
        if s:
            ends[id(c)] = [s[0][0], s[-1][3]]
    best = None
    for i, a in enumerate(leftover):
        for b in leftover[i + 1:]:
            if id(a) in ends and id(b) in ends:
                (a0, a1), (b0, b1) = ends[id(a)], ends[id(b)]
                # Closing a loop needs both joints; the pairing with the smaller worst joint
                # is the closest the two curves come to closing.
                gap = min(max(_dist(a1, b0), _dist(b1, a0)), max(_dist(a1, b1), _dist(b0, a0)))
                if best is None or gap < best[0]:
                    best = (gap, a, b)
    if best is not None:
        gap, a, b = best
        return ValueError(f"{_curve_name(a)} and {_curve_name(b)}: ends are "
                          f"{gap:.3g} mm apart, so they do not close a loop")
    return ValueError(f"{_curve_name(leftover[0])}: open curve does not close into a loop")


def patch_specs_from_splines(splines, tol=1e-3):
    """Patch specs for a cage from `Spline` values, in the shape `SdfCageField.from_patches` takes.

    A closed spline is one patch (3 or 4 segments). Open splines are chained end to end into
    loops of 2-4 splines that total 3 or 4 segments. A spline with no label is named
    "curve <i>" (1-based, in the order given) in messages.

    Raises:
        ValueError: a wrong segment count, or an open spline that joins no loop (naming the
            closest pair and the gap).
    """
    import dataclasses
    splines = [sp if sp.label else dataclasses.replace(sp, label=f"curve {i}")
               for i, sp in enumerate(splines or [], 1)]

    specs = []
    open_curves = []
    for spline in splines:
        if spline.closed:
            specs.append(_spec_from_segments(_curve_name(spline), _segments_of(spline)))
        else:
            open_curves.append(spline)

    loops = _find_curve_loops(open_curves, tol=tol)
    for chained in loops:
        segs = []
        for spline, rev in chained:
            seg = _segments_of(spline)
            segs.extend(_reverse_segments(seg) if rev else seg)
        specs.append(_spec_from_segments(" + ".join(_curve_name(c) for c, _ in chained), segs))

    used = {id(c) for chained in loops for c, _ in chained}
    leftover = [c for c in open_curves if id(c) not in used]
    if leftover:
        raise _unchained_error(leftover)
    return specs
