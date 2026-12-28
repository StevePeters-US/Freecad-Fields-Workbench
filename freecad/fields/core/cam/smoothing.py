# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/cam/smoothing.py

Operation 2: Ball (or Bullnose / Tapered-Ball) End Mill 3D Surface Smoothing.

Supports scallop-height <-> step-over coupling, 2D part-silhouette boundary clipping,
arbitrary raster/grain angle `raster_angle_deg`, a cross pass over walls the raster
runs along, ridge-safe 3D surface-following row links, chord refinement where the tool
path bends over an edge, and 3D Douglas-Peucker chord simplification.
"""

from dataclasses import dataclass
import math
from typing import List, Optional, Tuple
import numpy as np
from scipy.ndimage import binary_dilation, map_coordinates
from shapely.geometry import LineString, MultiLineString, Polygon

from freecad.fields.core.sdf.sdf_constants import DEFAULT_MODEL_TOLERANCE_MM
from freecad.fields.core.sdf.sdf_contour import _march
from freecad.fields.core.cam.bit_profile import (
    BitProfile, expanded_profile, scallop_to_stepover, stepover_to_scallop,
)
from freecad.fields.core.cam.heightmap import (
    cl_map, cl_neighborhood_bounds, height_map, drop, simplify_polyline_3d,
)
from freecad.fields.core.cam.job_bridge import mm_min_to_path_f

_DROP_BATCH = 32_768
_SAG_FRACTION = 0.25      # of tolerance: how far the surface may rise above a chord
_MIN_CHORD_FRACTION = 0.2  # of tolerance: XY length below which a chord is not split


@dataclass
class SmoothingParams:
    """Parameters for a Ball / Tapered-Ball / Bullnose 3D Smoothing operation."""

    z_top: float
    z_floor: float
    step_over: Optional[float] = None
    scallop_height: Optional[float] = 0.02
    along_step: Optional[float] = None
    pitch: float = 0.5
    raster_angle_deg: float = 0.0
    cut_mode: str = "zigzag"            # "zigzag" | "one_way"
    boundary_mode: str = "silhouette"   # "silhouette" | "stock_box"
    boundary_margin: float = 0.0
    stock_to_leave: float = 0.0
    clearance_z: float = 10.0
    safe_z: float = 3.0
    feed_rate: float = 900.0             # mm/min
    plunge_feed: float = 250.0           # mm/min
    tolerance: float = DEFAULT_MODEL_TOLERANCE_MM
    bounds: Optional[Tuple[float, float, float, float]] = None
    cross_pass: bool = True              # second raster at +90 where the first is coarse

    def resolved_step_over(self, profile: BitProfile) -> float:
        """The given step-over, or the one that leaves `scallop_height` on a flat plane."""
        if self.step_over is not None and self.step_over > 0.0:
            return float(self.step_over)
        step = scallop_to_stepover(_cusp_radius(profile), self.resolved_scallop_height())
        return min(1.95 * profile.radius, max(0.02, step))

    def resolved_scallop_height(self) -> float:
        """`scallop_height`, or 0.02 when it is unset."""
        h = self.scallop_height
        return float(h if (h and h > 0) else 0.02)


def _cusp_radius(profile: BitProfile) -> float:
    """Radius of the rounded part of `profile`, which shapes the cusps."""
    if profile.kind == "tapered_ball":
        return profile.tip_radius
    if profile.kind == "bullnose" and profile.corner_radius > 0:
        return profile.corner_radius
    return profile.radius


def silhouette_polygon(
    H: np.ndarray,
    x0: float,
    y0: float,
    pitch: float,
    z_floor: float,
    grow_radius: float,
    box_bounds: Tuple[float, float, float, float],
    tolerance: float = DEFAULT_MODEL_TOLERANCE_MM,
):
    """Extract 2D Shapely geometry where `H > z_floor + tolerance`, dilated by `grow_radius`."""
    bx0, by0, bx1, by1 = box_bounds
    box_poly = Polygon([(bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1)])
    # Negative inside part silhouette so _march traces closed loops around raised features:
    G = (float(z_floor) + float(tolerance)) - H
    if not np.any(G < 0.0):
        return box_poly

    nx, ny = H.shape
    xs = x0 + np.arange(nx) * pitch
    ys = y0 + np.arange(ny) * pitch
    Gp = np.pad(G, 1, mode="constant", constant_values=1.0)
    xsp = np.concatenate([[xs[0] - pitch], xs, [xs[-1] + pitch]])
    ysp = np.concatenate([[ys[0] - pitch], ys, [ys[-1] + pitch]])

    loops = _march(Gp, xsp, ysp)
    rings = []
    for pts, is_closed in loops:
        if is_closed and len(pts) >= 3:
            p = Polygon(pts).buffer(0)
            if not p.is_empty and p.area >= pitch * pitch * 0.25:
                rings.append(p)
    if not rings:
        return box_poly

    sil = rings[0]
    for r in rings[1:]:
        sil = sil.symmetric_difference(r)
    dilated = sil.buffer(max(0.0, float(grow_radius)), join_style=1).intersection(box_poly).buffer(0)
    return box_poly if dilated.is_empty else dilated


def rotated_scanlines(
    mask_geom,
    step_over: float,
    angle_deg: float,
    zigzag: bool,
    min_len: float = 0.05,
) -> List[Tuple[int, np.ndarray, np.ndarray]]:
    """Intersect lines at `angle_deg` spaced by `step_over` with `mask_geom`.

    Returns list of `(row_index, p_start_xy, p_end_xy)`.
    """
    minx, miny, maxx, maxy = mask_geom.bounds
    cx = 0.5 * (minx + maxx)
    cy = 0.5 * (miny + maxy)
    half_diag = 0.5 * math.hypot(maxx - minx, maxy - miny) + step_over + 1.0

    th = math.radians(angle_deg)
    ux, uy = math.cos(th), math.sin(th)
    vx, vy = -math.sin(th), math.cos(th)

    # Project mask corners onto v-axis to bound scan range tightly:
    corners = np.array([[minx, miny], [maxx, miny], [maxx, maxy], [minx, maxy]], dtype=np.float64)
    v_vals = (corners[:, 0] - cx) * vx + (corners[:, 1] - cy) * vy
    v_min, v_max = float(v_vals.min()), float(v_vals.max())

    vs = np.arange(v_min, v_max + 0.5 * step_over, step_over)
    passes: List[Tuple[int, np.ndarray, np.ndarray]] = []
    for row_idx, vv in enumerate(vs):
        ox = cx + vv * vx
        oy = cy + vv * vy
        line = LineString([
            (ox - half_diag * ux, oy - half_diag * uy),
            (ox + half_diag * ux, oy + half_diag * uy),
        ])
        hit = mask_geom.intersection(line)
        if hit.is_empty:
            continue
        segs = (
            [hit] if isinstance(hit, LineString)
            else [g for g in hit.geoms if isinstance(g, LineString)]
            if isinstance(hit, MultiLineString)
            else [g for g in getattr(hit, "geoms", ()) if isinstance(g, LineString)]
        )
        # Sort segments along +u (or -u on odd rows in zigzag mode):
        rev = bool(zigzag and (row_idx % 2 == 1))
        items = []
        for s in segs:
            c0 = np.array(s.coords[0][:2], dtype=np.float64)
            c1 = np.array(s.coords[-1][:2], dtype=np.float64)
            if float(np.linalg.norm(c1 - c0)) < min_len:
                continue
            u0 = (c0[0] - ox) * ux + (c0[1] - oy) * uy
            u1 = (c1[0] - ox) * ux + (c1[1] - oy) * uy
            if u0 > u1:
                c0, c1, u0, u1 = c1, c0, u1, u0
            if rev:
                c0, c1 = c1, c0
            items.append((u0, c0, c1))
        items.sort(key=lambda t: t[0], reverse=rev)
        for _, p0, p1 in items:
            passes.append((row_idx, p0, p1))
    return passes


def cross_slope_limit(profile: BitProfile, step_over: float, scallop_height: float) -> float:
    """Largest tool-tip height change between lines `step_over` apart that needs no cross pass.

    On a slope across the lines, neighbouring passes are sqrt(step_over^2 + dz^2) apart
    along the surface. That distance may grow to the flat-surface step-over which leaves
    twice the scallop height, so dz <= sqrt(s2^2 - step_over^2). The scallop is
    `scallop_height`, or the cusp `step_over` leaves on a flat plane when that is larger.
    With the step-over taken from the scallop height this is a slope of about 45 degrees.
    """
    r = _cusp_radius(profile)
    h = max(float(scallop_height), stepover_to_scallop(r, step_over))
    s2 = scallop_to_stepover(r, 2.0 * h)
    return math.sqrt(max(0.0, s2 * s2 - step_over * step_over))


def _coarse_map(CL, pitch: float, angle_deg: float, step_over: float, limit: float):
    """Grid points within one step-over of where lines at `angle_deg` are too coarse.

    Too coarse: CL, read bilinearly half a step-over to either side across the lines,
    differs by more than `limit`.
    """
    th = math.radians(angle_deg)
    half = 0.5 * step_over / pitch
    di, dj = -math.sin(th) * half, math.cos(th) * half
    i, j = np.meshgrid(*(np.arange(n, dtype=np.float64) for n in CL.shape), indexing="ij")
    ahead = map_coordinates(CL, [i + di, j + dj], order=1, mode="nearest")
    behind = map_coordinates(CL, [i - di, j - dj], order=1, mode="nearest")
    coarse = np.abs(ahead - behind) > limit

    k = int(math.ceil(step_over / pitch))
    a, b = np.meshgrid(np.arange(-k, k + 1), np.arange(-k, k + 1), indexing="ij")
    return binary_dilation(coarse, structure=np.hypot(a, b) * pitch <= step_over + 1e-9)


def _clip_passes(passes, keep, x0, y0, pitch, along_step, min_len):
    """The parts of `passes` that lie on true points of the grid `keep`."""
    out = []
    for row_idx, p0, p1 in passes:
        px, py = _sample_segment_xy(p0, p1, along_step)
        i = np.clip(np.rint((px - x0) / pitch).astype(int), 0, keep.shape[0] - 1)
        j = np.clip(np.rint((py - y0) / pitch).astype(int), 0, keep.shape[1] - 1)
        edges = np.flatnonzero(np.diff(np.concatenate([[False], keep[i, j], [False]])))
        for a, b in zip(edges[::2], edges[1::2] - 1):
            if math.hypot(px[b] - px[a], py[b] - py[a]) >= min_len:
                out.append((row_idx, np.array([px[a], py[a]]), np.array([px[b], py[b]])))
    return out


def _prune_short(passes, min_len: float, reach: float):
    """Drop passes shorter than `min_len` that lie wholly within `reach` of a longer one."""
    lines = [LineString([tuple(p0), tuple(p1)]) for _, p0, p1 in passes]
    covered = MultiLineString([ln for ln in lines if ln.length >= min_len]).buffer(reach)
    return [p for p, ln in zip(passes, lines) if ln.length >= min_len or not covered.covers(ln)]


def _sample_segment_xy(p0: np.ndarray, p1: np.ndarray, along_step: float
                       ) -> Tuple[np.ndarray, np.ndarray]:
    dist = float(np.hypot(p1[0] - p0[0], p1[1] - p0[1]))
    n = max(2, int(math.ceil(dist / along_step)) + 1)
    t = np.linspace(0.0, 1.0, n)
    return p0[0] + (p1[0] - p0[0]) * t, p0[1] + (p1[1] - p0[1]) * t


def _refine_chords(x, y, z, run, drop_z, tolerance):
    """Insert dropped midpoints where the straight move between two samples would cut.

    `run` numbers the polyline each sample belongs to. A chord is split while the
    surface rises above it by more than the sag limit, or while it is steeper than
    45 degrees (the edge of a wall or an overhang lies somewhere inside it).

    Returns (x, y, z, run), or None when `drop_z` returns None (aborted).
    """
    sag = tolerance * _SAG_FRACTION
    min_xy = tolerance * _MIN_CHORD_FRACTION
    test = np.ones(x.size - 1, dtype=bool)
    while True:
        xy = np.hypot(np.diff(x), np.diff(y))
        idx = np.flatnonzero(test & (run[1:] == run[:-1]) & (xy > min_xy)
                             & (np.abs(np.diff(z)) > sag))
        if not idx.size:
            return x, y, z, run
        mx = 0.5 * (x[idx] + x[idx + 1])
        my = 0.5 * (y[idx] + y[idx + 1])
        mz = drop_z(mx, my)
        if mz is None:
            return None
        rise = mz - 0.5 * (z[idx] + z[idx + 1])
        split = (rise > sag) | (np.abs(z[idx + 1] - z[idx]) > xy[idx])
        if not split.any():
            return x, y, z, run
        idx = idx[split]
        again = np.zeros(test.size, dtype=bool)
        again[idx] = True
        # Each split chord becomes two chords, both to be tested on the next round.
        test = np.repeat(again, 1 + again)
        x = np.insert(x, idx + 1, mx[split])
        y = np.insert(y, idx + 1, my[split])
        z = np.insert(z, idx + 1, mz[split])
        run = np.insert(run, idx + 1, run[idx])


def smoothing_path(field, profile: BitProfile, params: SmoothingParams, progress=None):
    """Generate a 3D Ball / Tapered-Ball / Bullnose Smoothing `Path.Path` (internal F in mm/s).

    Path Z values are tool-tip heights. Returns None when `progress(done, total)`
    returns False.
    """
    import Path as Path_mod

    if params.z_floor >= params.z_top:
        raise ValueError("z_floor must be strictly less than z_top")
    if params.cut_mode not in ("zigzag", "one_way"):
        raise ValueError(f"Unknown cut_mode {params.cut_mode!r}")
    if params.boundary_mode not in ("silhouette", "stock_box"):
        raise ValueError(f"Unknown boundary_mode {params.boundary_mode!r}")

    step_over = params.resolved_step_over(profile)
    eff_profile, z_shift = expanded_profile(profile, params.stock_to_leave)
    pitch = float(params.pitch)
    along_step = float(params.along_step or min(0.5 * pitch, 0.5 * step_over, 0.25))
    drop_tol = min(0.01, params.tolerance * 0.2)
    disc_sp = min(0.25, max(0.05, eff_profile.radius * 0.15))

    if params.bounds is not None:
        bx0, by0, bx1, by1 = params.bounds
    else:
        bmin, bmax = field.bounding_box()
        grow = eff_profile.radius + params.boundary_margin
        bx0, by0 = float(bmin.x - grow), float(bmin.y - grow)
        bx1, by1 = float(bmax.x + grow), float(bmax.y + grow)

    pad = eff_profile.radius + 2.0 * pitch
    x0, y0 = bx0 - pad, by0 - pad
    nx = max(4, int(math.ceil((bx1 + pad - x0) / pitch)) + 1)
    ny = max(4, int(math.ceil((by1 + pad - y0) / pitch)) + 1)

    H = height_map(
        field, x0, y0, nx, ny, pitch,
        params.z_top + z_shift + 1.0, params.z_floor - z_shift,
        tol=min(0.02, params.tolerance * 0.25), progress=progress,
    )
    if H is None:
        return None
    CL_eff = cl_map(H, eff_profile, pitch)

    if params.boundary_mode == "silhouette":
        mask = silhouette_polygon(
            H, x0, y0, pitch, params.z_floor,
            eff_profile.radius + params.boundary_margin + pitch,
            (bx0, by0, bx1, by1), params.tolerance,
        )
    else:
        mask = Polygon([(bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1)])

    zigzag = params.cut_mode == "zigzag"

    def raster(angle_deg):
        return rotated_scanlines(mask, step_over, angle_deg, zigzag=zigzag,
                                 min_len=params.tolerance * 0.5)

    pass_sets = [raster(params.raster_angle_deg)]
    if not pass_sets[0]:
        return Path_mod.Path([])
    if params.cross_pass:
        limit = cross_slope_limit(profile, step_over, params.resolved_scallop_height())
        coarse = _coarse_map(CL_eff, pitch, params.raster_angle_deg, step_over, limit)
        cross = _clip_passes(raster(params.raster_angle_deg + 90.0), coarse,
                             x0, y0, pitch, along_step, params.tolerance * 0.5)
        pass_sets.append(_prune_short(cross, profile.radius, 1.01 * step_over))

    max_link = 2.0 * profile.radius
    mask_buffered = mask.buffer(params.tolerance * 0.5)

    # The expanded tool's tip sits z_shift below the real tip. z_top stays unshifted:
    # a part reaching z_top is touched by the expanded tool with its tip at z_top.
    z_floor_eff = params.z_floor - z_shift

    def drop_z(qx, qy):
        out = np.empty(qx.size, dtype=np.float64)
        for s in range(0, qx.size, _DROP_BATCH):
            e = min(qx.size, s + _DROP_BATCH)
            bx, by = qx[s:e], qy[s:e]
            cmin, cmax = cl_neighborhood_bounds(CL_eff, x0, y0, pitch, bx, by)
            zd = drop(
                field, eff_profile, bx, by, cmax + 0.1, params.z_top, z_floor_eff,
                tol=drop_tol, disc_spacing=disc_sp,
                cl_flat_mask=(cmax - cmin) <= drop_tol * 0.5, cl_exact_z=cmax,
            )
            out[s:e] = np.clip(zd + z_shift, params.z_floor, params.z_top + z_shift)
            if progress is not None and progress(e, qx.size) is False:
                return None
        return out

    simp_eps = params.tolerance * 0.5
    f_cut = mm_min_to_path_f(params.feed_rate)
    f_plunge = mm_min_to_path_f(params.plunge_feed)
    # Rapids cross terrain that may rise to z_top anywhere between their ends.
    travel_z = float(max(params.clearance_z, params.safe_z, params.z_top + z_shift + 1.0))

    cmds = []

    def cut(x, y, z, feed):
        cmds.append(Path_mod.Command(
            "G1", {"X": float(x), "Y": float(y), "Z": float(z), "F": feed}))

    def follow(pts):
        """Cut along `pts` from the first; a descent steeper than 45 degrees is a plunge."""
        for a, b in zip(pts[:-1], pts[1:]):
            steep_down = a[2] - b[2] > math.hypot(b[0] - a[0], b[1] - a[1])
            cut(*b, f_plunge if steep_down else f_cut)

    def cut_passes(passes):
        """Append the moves for `passes`; False when `progress` aborted."""
        # Sample every link and pass first, so drop() runs vectorised across rows:
        records = []  # (link run number or None, pass run number)
        all_x, all_y = [], []
        prev_end_xy = None
        prev_row_idx = None

        for row_idx, p0, p1 in passes:
            link_run = None
            if (
                zigzag
                and prev_end_xy is not None
                and row_idx == prev_row_idx + 1
                and float(np.hypot(*(p0 - prev_end_xy))) <= max_link + 1e-6
                and mask_buffered.contains(LineString([tuple(prev_end_xy), tuple(p0)]))
            ):
                lx, ly = _sample_segment_xy(prev_end_xy, p0, along_step)
                link_run = len(all_x)
                all_x.append(lx)
                all_y.append(ly)

            px, py = _sample_segment_xy(p0, p1, along_step)
            records.append((link_run, len(all_x)))
            all_x.append(px)
            all_y.append(py)
            prev_end_xy = p1
            prev_row_idx = row_idx

        flat_x = np.concatenate(all_x)
        flat_y = np.concatenate(all_y)
        run = np.repeat(np.arange(len(all_x)), [a.size for a in all_x])

        flat_z = drop_z(flat_x, flat_y)
        if flat_z is None:
            return False
        refined = _refine_chords(flat_x, flat_y, flat_z, run, drop_z, params.tolerance)
        if refined is None:
            return False
        flat_x, flat_y, flat_z, run = refined
        starts = np.searchsorted(run, np.arange(len(all_x) + 1))

        def polyline(r):
            sl = slice(starts[r], starts[r + 1])
            return simplify_polyline_3d(
                np.column_stack([flat_x[sl], flat_y[sl], flat_z[sl]]), simp_eps)

        last_xyz = None
        for link_run, pass_run in records:
            pts_pass = polyline(pass_run)

            if link_run is not None:
                link = polyline(link_run)
                z_peak = float(np.max(link[:, 2]))
                if z_peak > max(float(last_xyz[2]), float(pts_pass[0, 2])) + simp_eps:
                    # Rise at the row end, cross at z_peak, descend at the next row start.
                    cut(last_xyz[0], last_xyz[1], z_peak, f_cut)
                    cut(pts_pass[0, 0], pts_pass[0, 1], z_peak, f_cut)
                    cut(*pts_pass[0], f_plunge)
                else:
                    follow(link)
            else:
                cmds.append(Path_mod.Command("G0", {"Z": travel_z}))
                cmds.append(Path_mod.Command("G0", {
                    "X": float(pts_pass[0, 0]), "Y": float(pts_pass[0, 1]),
                }))
                cut(*pts_pass[0], f_plunge)

            follow(pts_pass)
            last_xyz = pts_pass[-1]
        return True

    for passes in pass_sets:
        if passes and not cut_passes(passes):
            return None

    if cmds:
        cmds.append(Path_mod.Command("G0", {"Z": travel_z}))
    return Path_mod.Path(cmds)
