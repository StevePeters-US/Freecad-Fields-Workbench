# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import FreeCAD
from freecad.fields.core import fld_logger
from .sdf_field import SdfField, _GLSL_APPLY_INV_MAT
from .sdf2d.sdf2d_field import Sdf2dField
import math
import numpy as np



class SdfRevolutionField(SdfField):
    """
    Revolves a 2D profile around the local Z axis.

    The profile lives in the (r, z) half-plane where r = length(p.xy).
    An optional radial offset shifts the profile outward — use this to make
    toroid shapes (offset = major radius).

    `both_sides`: the profile reaches across the axis and is not the same on both sides, so the
    solid is what either side sweeps.

    IQ opRevolution formula:
        q = vec2(length(p.xy) - offset, p.z)
        return profile.evaluate_2d(q.x, q.y)

    Examples:
        Sphere:   Sdf2dCircle(radius=r),  offset=0
        Torus:    Sdf2dCircle(radius=tube_r), offset=major_r
        Cylinder: Sdf2dBox(hx=r, hy=h/2),  offset=0
    """

    def __init__(self, profile: Sdf2dField, offset: float = 0.0, placement: FreeCAD.Placement = None,
                 both_sides: bool = False):
        self.profile = profile
        self.offset = offset
        self.both_sides = both_sides
        self.placement = placement
        self.inv_matrix = self._compute_inv_matrix(self.placement)

    def evaluate(self, point: FreeCAD.Vector) -> float:
        lp = self._to_local_point(point)
        r = math.sqrt(lp.x * lp.x + lp.y * lp.y)
        d = self.profile.evaluate_2d(r - self.offset, lp.z)
        return min(d, self.profile.evaluate_2d(-r - self.offset, lp.z)) if self.both_sides else d

    def evaluate_grid(self, points: np.ndarray) -> np.ndarray:
        lp = self._to_local_grid(points)

        r = np.linalg.norm(lp[:, :2], axis=1)
        side = lambda x: self.profile.evaluate_2d_grid(
            np.stack([x - self.offset, lp[:, 2]], axis=1).astype(np.float32))
        return np.minimum(side(r), side(-r)) if self.both_sides else side(r)

    def to_glsl(self, ctx, point_var: str = "p") -> str:
        func_name = ctx.get_unique_name("sdf_revolve")

        offset_u = ctx.uniform("float", self.offset)
        sub_p = f"{func_name}_rq"
        expr_2d = self.profile.to_glsl_2d(ctx, sub_p)

        if self.inv_matrix is not None:
            ctx.add_custom_helper("apply_inv_mat", _GLSL_APPLY_INV_MAT)
            m = ctx.uniform("mat4", self.inv_matrix.tolist())
            lp_expr = f"apply_inv_mat({m}, p)"
        else:
            lp_expr = "p"

        other = (f"    float d = {expr_2d};\n"
                 f"    {sub_p}.x = -length(lp.xy) - {offset_u};\n"
                 f"    return min(d, {expr_2d});\n") if self.both_sides else f"    return {expr_2d};\n"
        body = (
            f"float {func_name}(vec3 p) {{\n"
            f"    vec3 lp = {lp_expr};\n"
            f"    vec2 {sub_p} = vec2(length(lp.xy) - {offset_u}, lp.z);\n"
            f"{other}"
            f"}}"
        )
        ctx.add_custom_helper(func_name, body)
        return f"{func_name}({point_var})"


    def bounding_box(self):
        # Profile coordinates are (length(p.xy) - offset, p.z), so radius = x + offset.
        from .sdf2d.bezier_curve import Sdf2dBezierCurve
        if isinstance(self.profile, Sdf2dBezierCurve) and self.profile.segments:
            pts = [pt for seg in self.profile.segments for pt in seg]
            max_r = max(abs(x + self.offset) for x, _ in pts)
            z_lo = min(y for _, y in pts)
            z_hi = max(y for _, y in pts)
        else:
            # The searches bisect outward from the 2-D origin: right only when the profile
            # contains it (circle, box). Revolve profiles never do.
            try:
                from .sdf_extrusion import _profile_radial_extent
                r_profile = _profile_radial_extent(self.profile)
            except Exception as e:
                fld_logger.debug(f"SdfRevolutionField.bounding_box radial extent estimation failed, defaulting to 1000.0: {e}")
                r_profile = 1000.0
            max_r = r_profile + abs(self.offset)
            z_lo, z_hi = _profile_z_extent(self.profile, max_r)

        corners_local = [
            FreeCAD.Vector(-max_r, -max_r, z_lo),
            FreeCAD.Vector( max_r,  max_r, z_hi),
        ]
        if self.placement is not None:
            all_corners = [
                FreeCAD.Vector(sx * max_r, sy * max_r, sz)
                for sx in (-1, 1) for sy in (-1, 1) for sz in (z_lo, z_hi)
            ]
            world = [self.placement.multVec(c) for c in all_corners]
            return (
                FreeCAD.Vector(min(p.x for p in world), min(p.y for p in world), min(p.z for p in world)),
                FreeCAD.Vector(max(p.x for p in world), max(p.y for p in world), max(p.z for p in world)),
            )
        return (FreeCAD.Vector(-max_r, -max_r, z_lo), FreeCAD.Vector(max_r, max_r, z_hi))


#: Below this (mm) a curve point counts as on the axis.
_AXIS_TOL = 1e-6


def revolve_curve_field(splines, axis_base, axis_dir):
    """The solid a closed spline, or several (a loop inside another is a hole), sweeps in one full turn about the axis through `axis_base`
    along `axis_dir` (world FreeCAD.Vectors). Both are projected into the curve's best-fit
    plane first, so the axis always lies in that plane. A curve wholly on
    the negative side of the axis is mirrored onto the positive side, its winding kept. One the
    axis runs through sweeps with both its sides: a circle about its middle is a sphere.

    Raises:
        ValueError: the spline is open, does not span a plane, the axis is perpendicular to
            that plane, or no segments project.
    """
    from .curve_sampler import (spline_world_pts, compute_best_fit_placement,
                                spline_segments_in_placement, as_loops,
                                largest_loop_points, even_odd_segments)
    from .sdf2d.bezier_curve import Sdf2dBezierCurve
    loops = as_loops(splines)
    if not all(s.closed for s in loops):
        raise ValueError("the curve must be closed")
    pts = [p for s in loops for p in spline_world_pts(s, n_samples=64)]
    plane = compute_best_fit_placement(largest_loop_points(loops), fallback_placement=None)
    if plane is None:
        raise ValueError("the curve does not span a plane")
    n = plane.Rotation.multVec(FreeCAD.Vector(0, 0, 1))
    axis = FreeCAD.Vector(axis_dir)
    axis = axis - n * axis.dot(n)
    if axis.Length < _AXIS_TOL:
        raise ValueError("the axis is perpendicular to the curve's plane")
    axis.normalize()
    base = FreeCAD.Vector(axis_base)
    base = base - n * (base - plane.Base).dot(n)
    across = axis.cross(n)
    us = [(p - base).dot(across) for p in pts]
    frame = FreeCAD.Placement(base, FreeCAD.Rotation(across, axis, n, "ZXY"))
    segs = even_odd_segments([spline_segments_in_placement(s, frame) for s in loops])
    if not segs:
        raise ValueError("the curve has no usable segments")
    if max(us) <= _AXIS_TOL:
        # Mirror u -> -u, and reverse the loop so its winding is kept.
        segs = [tuple((-x, y) for (x, y) in reversed(seg)) for seg in reversed(segs)]
    crosses = min(us) < -_AXIS_TOL and max(us) > _AXIS_TOL
    rotation = FreeCAD.Rotation(across, axis.cross(across), axis, "ZXY")
    return SdfRevolutionField(Sdf2dBezierCurve(segs), offset=0.0,
                              placement=FreeCAD.Placement(base, rotation),
                              both_sides=crosses and not _is_mirrored(segs, 0.0))


def _is_mirrored(segs, x):
    """True when the closed 2D outline `segs` is the same on both sides of the line at `x`, to
    about a thousandth of its size."""
    from .sdf2d.bezier_curve import Sdf2dBezierCurve
    t = np.linspace(0.0, 1.0, 9)[:, None]
    pts = np.concatenate([(1 - t) ** 3 * a + 3 * (1 - t) ** 2 * t * b + 3 * (1 - t) * t ** 2 * c + t ** 3 * d
                          for a, b, c, d in np.asarray(segs, dtype=np.float64)])
    size = float(np.ptp(pts, axis=0).max())
    pts[:, 0] = 2.0 * x - pts[:, 0]
    off = Sdf2dBezierCurve(segs).evaluate_2d_grid(pts.astype(np.float32))
    return bool(np.abs(off).max() <= max(0.02, 1e-3 * size))


def default_revolve_axis(splines, curve_placement):
    """(base, direction) world Vectors of the axis a new Revolve starts with: the Y axis of
    `curve_placement` through its Base. When the curve crosses that line and
    is the same on both sides of it, or else of the one through its middle, the axis goes there: a
    circle gives a sphere, a rectangle a cylinder. Any other curve that crosses
    it gets the axis at its lowest X, so the whole curve lies on one side."""
    from .curve_sampler import spline_segments_in_placement, spline_world_pts
    loops = [splines] if hasattr(splines, "segments") else list(splines)
    base = FreeCAD.Vector(curve_placement.Base)
    axis = curve_placement.Rotation.multVec(FreeCAD.Vector(0, 1, 0))
    across = curve_placement.Rotation.multVec(FreeCAD.Vector(1, 0, 0))
    us = [(p - base).dot(across) for s in loops for p in spline_world_pts(s, n_samples=64)]
    if us and min(us) < -_AXIS_TOL and max(us) > _AXIS_TOL:
        frame = FreeCAD.Placement(base, curve_placement.Rotation)
        segs = [seg for s in loops for seg in spline_segments_in_placement(s, frame)]
        about = [x for x in (0.0, (min(us) + max(us)) / 2.0) if segs and _is_mirrored(segs, x)]
        base = base + across * (about[0] if about else min(us))
    return base, axis


def _profile_z_extent(profile: Sdf2dField, r_range: float, samples: int = 64, search_range: float = 2000.0) -> tuple:
    """Estimate z-axis bounds of the 2D profile by searching along z at r=0."""
    # Search upward
    lo, hi = 0.0, search_range
    for _ in range(32):
        mid = (lo + hi) * 0.5
        if profile.evaluate_2d(0.0, mid) < 0:
            lo = mid
        else:
            hi = mid
    z_hi = hi

    lo, hi = -search_range, 0.0
    for _ in range(32):
        mid = (lo + hi) * 0.5
        if profile.evaluate_2d(0.0, mid) < 0:
            hi = mid
        else:
            lo = mid
    z_lo = lo

    # Fallback: if profile doesn't cross z-axis at all, use radial extent as estimate
    if z_hi < 1e-3 and z_lo > -1e-3:
        z_hi = r_range
        z_lo = -r_range

    return z_lo, z_hi
