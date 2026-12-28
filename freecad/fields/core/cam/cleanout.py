# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/cam/cleanout.py

Operation 1: Flat (or Bullnose) End Mill 2.5D Level Cleanout directly from an SdfField.

Extracts each Z level's 2D reachable pocket domain Omega(L) from the tool-centre map,
refines obstacle boundaries by batched 2D bisection against the analytic SDF, and
generates contour-parallel offset pocket rings (inside-out with ramp entry and
keep-down links) or zigzag + perimeter cleanup passes.

The tool is its cutting profile plus everything above it (shank and holder), so a
position is blocked by any part material over the footprint, overhangs included.
"""

from dataclasses import dataclass
import math
from typing import Callable, List, Optional, Tuple
import numpy as np
from shapely.geometry import LineString, Polygon
from shapely.geometry.polygon import orient
from shapely.validation import make_valid

from freecad.fields.core import fld_logger
from freecad.fields.core.sdf.sdf_cam import compute_depth_levels
from freecad.fields.core.sdf.sdf_constants import DEFAULT_MODEL_TOLERANCE_MM
from freecad.fields.core.sdf.sdf_contour import _march
from freecad.fields.core.cam.bit_profile import BitProfile, expanded_profile
from freecad.fields.core.cam.heightmap import cl_map, disc_samples, height_map
from freecad.fields.core.cam.job_bridge import mm_min_to_path_f

_SAMPLE_BUDGET = 200_000
# Shortest step of a refinement march. A column running down beside a wall would
# otherwise crawl; a shelf thinner than this can be stepped over.
_MARCH_MIN_STEP = 0.2


@dataclass
class CleanoutParams:
    """Parameters for a Flat / Bullnose End Mill Cleanout operation."""

    z_top: float
    z_floor: float
    step_down: float
    step_over: float
    stock_to_leave: float = 0.5
    pattern: str = "offset"          # "offset" | "zigzag_perimeter"
    cut_direction: str = "climb"     # "climb" | "conventional"
    ramp_angle_deg: float = 3.0      # 0.0 disables ramping (vertical plunge)
    clearance_z: float = 10.0        # every rapid traverse; must clear the stock and part
    safe_z: float = 3.0              # not used by cleanout
    feed_rate: float = 600.0         # mm/min
    plunge_feed: float = 150.0       # mm/min
    ramp_feed: float = 300.0         # mm/min
    tolerance: float = DEFAULT_MODEL_TOLERANCE_MM
    pitch: Optional[float] = None
    stock_bounds: Optional[Tuple[float, float, float, float]] = None
    enforce_flute_length: bool = False


def _height_tol(tolerance: float) -> float:
    """Vertical resolution of the column marches."""
    return min(0.02, tolerance * 0.25)


def _default_stock_bounds(field, eff_radius: float) -> Tuple[float, float, float, float]:
    bmin, bmax = field.bounding_box()
    pad = eff_radius + 1.0
    return (float(bmin.x - pad), float(bmin.y - pad), float(bmax.x + pad), float(bmax.y + pad))


def _footprint_samples(profile: BitProfile) -> Tuple[np.ndarray, np.ndarray]:
    """(u, v) samples of the tool footprint, and the profile height at each."""
    R = profile.radius
    flat_r = max(0.0, R - profile.corner_radius) if profile.kind == "bullnose" else R
    if profile.kind == "ball":
        flat_r = 0.0

    def ring(r, spacing):
        # A multiple of 8, so walls along X, Y and the diagonals are touched exactly.
        n = 8 * max(1, int(math.ceil(0.25 * math.pi * r / spacing)))
        t = np.arange(n) * (2.0 * math.pi / n)
        return np.column_stack([r * np.cos(t), r * np.sin(t)])

    # A sharp part corner can sit between two rim samples by half their spacing.
    parts = [disc_samples(R, 1.0), ring(R, 0.1)]
    if flat_r < R:
        parts.extend(ring(flat_r + (R - flat_r) * math.sin(a), 0.12)
                     for a in np.linspace(0.0, 0.5 * math.pi, 7)[:-1]
                     if flat_r + (R - flat_r) * math.sin(a) > 0.0)
    uv = np.vstack(parts)
    return uv, profile.height(np.minimum(np.hypot(uv[:, 0], uv[:, 1]), R))


def _make_reach(field, profile: BitProfile, z_march: float, h_tol: float,
                columns: Optional[Tuple[np.ndarray, float, float, float]] = None) -> Callable:
    """Return clear(x, y, level) -> bool array: can the tool tip reach (x, y, level)?

    Marches the column under every footprint sample down from `z_march` to the
    profile's height there, so material above the cutting surface blocks too.
    `columns` = (H, x0, y0, pitch), when given, skips the march for a sample
    whose surrounding 4 x 4 grid columns all end at or below that height.
    """
    near = None
    if columns is not None:
        H, gx0, gy0, gp = columns
        Hp = np.pad(H, ((1, 2), (1, 2)), mode="edge")
        near = np.full_like(H, -np.inf)
        for a in range(4):
            for b in range(4):
                np.maximum(near, Hp[a:a + H.shape[0], b:b + H.shape[1]], out=near)
    uv, dz = _footprint_samples(profile)
    k = len(uv)
    lip = max(float(field.lipschitz()), 1.0)
    batch = max(1, _SAMPLE_BUDGET // k)

    def clear_batch(x, y, level):
        px = (x[:, None] + uv[None, :, 0]).ravel()
        py = (y[:, None] + uv[None, :, 1]).ravel()
        target = np.tile(level + dz + h_tol, x.size)
        owner = np.repeat(np.arange(x.size), k)
        z = np.maximum(float(z_march), target)
        blocked = np.zeros(x.size, dtype=bool)
        act = np.arange(px.size)
        if near is not None:
            i = np.floor((px - gx0) / gp).astype(int)
            j = np.floor((py - gy0) / gp).astype(int)
            inside = (i >= 0) & (i < near.shape[0]) & (j >= 0) & (j < near.shape[1])
            top = np.full(px.size, np.inf)
            top[inside] = near[i[inside], j[inside]]
            act = act[top > target]
        while act.size:
            d = np.asarray(field.evaluate_grid(np.column_stack([px[act], py[act], z[act]])),
                           dtype=np.float64)
            hit = d < -1e-7
            blocked[owner[act[hit]]] = True
            keep = ~hit & (z[act] > target[act]) & ~blocked[owner[act]]
            act = act[keep]
            z[act] = np.maximum(target[act],
                                z[act] - np.maximum(d[keep] / lip, _MARCH_MIN_STEP))
        return ~blocked

    def clear(x, y, level):
        out = np.empty(x.size, dtype=bool)
        for s in range(0, x.size, batch):
            out[s:s + batch] = clear_batch(x[s:s + batch], y[s:s + batch], level)
        return out

    return clear


def _refine_boundary_vertices(
    pts_xy: np.ndarray,
    CL: np.ndarray,
    x0: float,
    y0: float,
    pitch: float,
    clear_fn: Callable,
    level_eff: float,
    tol: float,
) -> np.ndarray:
    """Bisect 2D loop vertices along grad(CL) onto the reachable boundary.

    Every returned vertex passes `clear_fn`; one that no nearby position can
    satisfy is dropped.
    """
    out = pts_xy.copy()
    gx, gy = np.gradient(CL, pitch, pitch)
    nx, ny = CL.shape
    fi = np.clip(np.round((out[:, 0] - x0) / pitch).astype(int), 0, nx - 1)
    fj = np.clip(np.round((out[:, 1] - y0) / pitch).astype(int), 0, ny - 1)
    vx = gx[fi, fj]
    vy = gy[fi, fj]
    nrm = np.hypot(vx, vy)
    idx = np.flatnonzero(nrm > 1e-9)
    done = np.zeros(len(out), dtype=bool)

    span = 1.5 * pitch
    if idx.size:
        # The gradient points into the obstacle; -u points into the pocket.
        ux = vx[idx] / nrm[idx]
        uy = vy[idx] / nrm[idx]
        px = out[idx, 0]
        py = out[idx, 1]
        c_clear = clear_fn(px - span * ux, py - span * uy, level_eff)
        c_obs = clear_fn(px + span * ux, py + span * uy, level_eff)
        ib = np.flatnonzero(c_clear & ~c_obs)
        if ib.size:
            px, py, ux, uy = px[ib], py[ib], ux[ib], uy[ib]
            lo = np.full(ib.size, -span)
            hi = np.full(ib.size, span)
            n_rounds = max(1, int(math.ceil(math.log2(max(2.0 * span / (tol * 0.25), 2.0)))))
            for _ in range(min(n_rounds, 10)):
                mid = 0.5 * (lo + hi)
                ok = clear_fn(px + mid * ux, py + mid * uy, level_eff)
                lo = np.where(ok, mid, lo)
                hi = np.where(ok, hi, mid)
            # `lo`, the clear side of the bracket, never steps inside the wall.
            out[idx[ib], 0] = px + lo * ux
            out[idx[ib], 1] = py + lo * uy
            done[idx[ib]] = True

    bad = np.flatnonzero(~done)
    if bad.size:
        bad = bad[~clear_fn(out[bad, 0], out[bad, 1], level_eff)]
    angles = np.arange(16) * (2.0 * math.pi / 16)
    for r in (0.25, 0.5, 0.75, 1.0, 1.5, 2.0):
        if not bad.size:
            break
        cx = out[bad, 0][:, None] + r * pitch * np.cos(angles)[None, :]
        cy = out[bad, 1][:, None] + r * pitch * np.sin(angles)[None, :]
        ok = clear_fn(cx.ravel(), cy.ravel(), level_eff).reshape(cx.shape)
        found = ok.any(axis=1)
        pick = np.argmax(ok, axis=1)
        rows = np.flatnonzero(found)
        out[bad[rows], 0] = cx[rows, pick[rows]]
        out[bad[rows], 1] = cy[rows, pick[rows]]
        bad = bad[~found]
    return np.delete(out, bad, axis=0)


def _polygons(geom) -> List[Polygon]:
    """Every Polygon inside any shapely geometry."""
    if isinstance(geom, Polygon):
        return [] if geom.is_empty else [geom]
    out: List[Polygon] = []
    for g in getattr(geom, "geoms", ()):
        out.extend(_polygons(g))
    return out


def level_domain_polygons(
    field,
    eff_profile: BitProfile,
    CL_eff: np.ndarray,
    x0: float,
    y0: float,
    pitch: float,
    level_eff: float,
    stock_bounds: Tuple[float, float, float, float],
    tolerance: float = DEFAULT_MODEL_TOLERANCE_MM,
    H: Optional[np.ndarray] = None,
) -> List[Polygon]:
    """Return machinable 2D Shapely Polygons (with island holes) at effective tip Z `level_eff`.

    `H`, the height map `CL_eff` came from, only makes the refinement faster.
    """
    bx0, by0, bx1, by1 = stock_bounds
    nx, ny = CL_eff.shape
    xs = x0 + np.arange(nx) * pitch
    ys = y0 + np.arange(ny) * pitch
    h_tol = _height_tol(tolerance)

    # G < 0 where machinable. h_tol lets a level lying on a flat floor cut it.
    G = CL_eff - float(level_eff) - h_tol
    X, Y = np.meshgrid(xs, ys, indexing="ij")
    # One node past the box stays open, so the clip below puts the outer wall exactly on it.
    outside_box = ((X < bx0 - pitch) | (X > bx1 + pitch)
                   | (Y < by0 - pitch) | (Y > by1 + pitch))
    G = np.where(outside_box, np.maximum(G, 1.0), G)
    # A positive 1-cell frame makes every negative region a closed loop.
    Gp = np.pad(G, 1, mode="constant", constant_values=1.0)
    xsp = np.concatenate([[xs[0] - pitch], xs, [xs[-1] + pitch]])
    ysp = np.concatenate([[ys[0] - pitch], ys, [ys[-1] + pitch]])

    if not np.any(Gp < 0.0):
        return []

    z_march = float(field.bounding_box()[1].z) + 1.0
    clear_fn = _make_reach(field, eff_profile, z_march, h_tol,
                           None if H is None else (H, x0, y0, pitch))
    stock_box_poly = Polygon([(bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1)])

    domain = None
    for loop_pts, is_closed in _march(Gp, xsp, ysp):
        if not is_closed or len(loop_pts) < 3:
            continue
        arr = np.asarray(loop_pts, dtype=np.float64)
        refined = _refine_boundary_vertices(
            arr, CL_eff, x0, y0, pitch, clear_fn, level_eff, tolerance)
        if len(refined) < 3:
            continue
        for ring in _polygons(make_valid(Polygon(refined))):
            if ring.area >= tolerance * tolerance:
                # Even-odd: outer boundaries minus island holes.
                domain = ring if domain is None else domain.symmetric_difference(ring)

    if domain is None:
        return []
    domain = domain.intersection(stock_box_poly)
    return [orient(p, sign=1.0) for p in _polygons(domain) if p.area >= tolerance * tolerance]


def _ring_coords_2d(ring, climb: bool, is_hole: bool, tol: float) -> np.ndarray:
    """Return closed (M, 2) polyline (first == last) with Climb/Conventional winding."""
    # For CW spindle looking down -Z: Climb = CCW outer cavity wall, CW inner island hole.
    want_ccw = climb if not is_hole else (not climb)
    coords = list(ring.simplify(tol * 0.25, preserve_topology=True).coords)
    if len(coords) < 4:
        coords = list(ring.coords)
    arr = np.asarray(coords, dtype=np.float64)[:, :2]
    # Signed shoelace area > 0 <=> CCW
    x, y = arr[:-1, 0], arr[:-1, 1]
    area2 = float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))
    if (area2 > 0.0) != want_ccw:
        arr = arr[::-1].copy()
    return arr


def _boundary_loops(poly: Polygon, climb: bool, tol: float) -> List[np.ndarray]:
    """The exterior and every island of `poly` as oriented closed polylines."""
    poly_o = orient(poly, sign=1.0)
    out = [_ring_coords_2d(poly_o.exterior, climb=climb, is_hole=False, tol=tol)]
    out.extend(_ring_coords_2d(i, climb=climb, is_hole=True, tol=tol)
               for i in poly_o.interiors if Polygon(i).area >= tol * tol)
    return out


def _offset_loops_for_polygon(poly: Polygon, step_over: float, climb: bool,
                              tol: float) -> List[np.ndarray]:
    """Concentric offset rings ordered INSIDE-OUT so centre opens first, wall pass last."""
    levels_loops: List[List[np.ndarray]] = []
    for k in range(10_000):
        cur = poly if k == 0 else poly.buffer(-k * step_over, join_style=1)
        step_rings: List[np.ndarray] = []
        for sp in _polygons(cur):
            if sp.area >= tol * tol:
                step_rings.extend(_boundary_loops(sp, climb, tol))
        if not step_rings:
            break
        levels_loops.append(step_rings)

    ordered: List[np.ndarray] = []
    for step_rings in reversed(levels_loops):
        ordered.extend(step_rings)
    return ordered


def _zigzag_plus_perimeter_loops(poly: Polygon, step_over: float, climb: bool,
                                 tol: float) -> List[Tuple[np.ndarray, bool]]:
    """Return list of (polyline_2d, is_closed_ring): core scanlines, then perimeter loops."""
    out: List[Tuple[np.ndarray, bool]] = []
    core = poly.buffer(-0.5 * step_over, join_style=1)
    if not core.is_empty:
        minx, miny, maxx, maxy = core.bounds
        ys = np.arange(miny + 0.25 * step_over, maxy + 1e-9, step_over)
        rev = False
        for yv in ys:
            hit = core.intersection(LineString([(minx - 1.0, float(yv)), (maxx + 1.0, float(yv))]))
            if hit.is_empty:
                continue
            segs = [hit] if isinstance(hit, LineString) else [
                g for g in getattr(hit, "geoms", ()) if isinstance(g, LineString)
            ]
            segs.sort(key=lambda s: s.coords[0][0], reverse=rev)
            for s in segs:
                pts = np.asarray(s.coords, dtype=np.float64)[:, :2]
                if len(pts) >= 2 and float(np.linalg.norm(pts[-1] - pts[0])) >= tol:
                    if rev:
                        pts = pts[::-1].copy()
                    out.append((pts, False))
            rev = not rev

    out.extend((loop, True) for loop in _boundary_loops(poly, climb, tol))
    return out


def _emit_ring_with_optional_ramp(
    cmds: list,
    Path_mod,
    pts_2d: np.ndarray,
    is_closed: bool,
    z_level: float,
    z_ramp_top: float,
    ramp_angle_deg: float,
    f_cut: float,
    f_plunge: float,
    f_ramp: float,
    already_at_depth: bool,
):
    """Emit entry (ramp or plunge if not already_at_depth) + cutting moves along `pts_2d`.

    Returns the (x, y) the tool ends at.
    """
    def move(p, z, f):
        cmds.append(Path_mod.Command("G1", {
            "X": float(p[0]), "Y": float(p[1]), "Z": float(z), "F": f,
        }))

    if not already_at_depth:
        dz_total = max(0.0, z_ramp_top - z_level)
        ramping = ramp_angle_deg > 0.05 and dz_total > 1e-4
        if ramping and not is_closed:
            # An open scanline ramps there and back, ending where it started.
            pts_2d = np.concatenate([pts_2d, pts_2d[-2::-1]])
        diffs = np.diff(pts_2d, axis=0)
        seg_lens = np.hypot(diffs[:, 0], diffs[:, 1])
        perim = float(np.sum(seg_lens))
        if ramping and perim > 1e-3:
            slope = math.tan(math.radians(ramp_angle_deg))
            needed_dist = dz_total / slope
            cmds.append(Path_mod.Command("G1", {"Z": float(z_ramp_top), "F": f_plunge}))
            traveled = 0.0
            max_laps = min(20, int(math.ceil(needed_dist / perim)) + 1)
            for _ in range(max_laps):
                for idx in range(1, len(pts_2d)):
                    step_d = float(seg_lens[idx - 1])
                    if step_d <= 1e-9:
                        continue
                    rem_d = needed_dist - traveled
                    if step_d < rem_d - 1e-9:
                        traveled += step_d
                        move(pts_2d[idx], z_ramp_top - traveled * slope, f_ramp)
                        continue
                    frac = max(0.0, min(1.0, rem_d / step_d))
                    move(pts_2d[idx - 1] + frac * diffs[idx - 1], z_level, f_ramp)
                    # Finish this ring flat, then one full wipe lap.
                    for p in pts_2d[idx:]:
                        move(p, z_level, f_cut)
                    for p in pts_2d[1:]:
                        move(p, z_level, f_cut)
                    return pts_2d[-1]
        # Controlled vertical plunge at the start.
        move(pts_2d[0], z_level, f_plunge)

    for p in pts_2d[1:]:
        move(p, z_level, f_cut)
    return pts_2d[-1]


def cleanout_path(field, profile: BitProfile, params: CleanoutParams, progress=None):
    """Generate a 2.5D Flat/Bullnose End Mill Cleanout `Path.Path` (internal F in mm/s).

    `stock_to_leave` applies to floors too: with it set, one extra level at
    `z_floor + stock_to_leave` clears a floor lying at `z_floor`. Returns None
    if `progress(done, total)` returns False.
    """
    import Path as Path_mod

    if profile.kind not in ("flat", "bullnose", "ball"):
        raise ValueError(f"Cleanout requires flat, bullnose, or ball profile, got {profile.kind!r}")
    if params.z_floor >= params.z_top:
        raise ValueError("z_floor must be strictly less than z_top")
    if params.step_down <= 0.0 or params.step_over <= 0.0:
        raise ValueError("step_down and step_over must be positive")
    if params.pattern not in ("offset", "zigzag_perimeter"):
        raise ValueError(f"Unknown cleanout pattern {params.pattern!r}")
    if params.cut_direction not in ("climb", "conventional"):
        raise ValueError(f"Unknown cut_direction {params.cut_direction!r}")
    if profile.cutting_edge_height > 0.0 and params.step_down > profile.cutting_edge_height + 1e-6:
        if params.enforce_flute_length:
            raise ValueError(
                f"step_down ({params.step_down} mm) exceeds tool CuttingEdgeHeight "
                f"({profile.cutting_edge_height} mm)"
            )
        fld_logger.warn(
            f"[CAM] Cleanout step_down ({params.step_down:.2f} mm) exceeds tool CuttingEdgeHeight "
            f"({profile.cutting_edge_height:.2f} mm)."
        )

    eff_profile, z_shift = expanded_profile(profile, params.stock_to_leave)
    stock_bounds = params.stock_bounds or _default_stock_bounds(field, eff_profile.radius)
    bx0, by0, bx1, by1 = stock_bounds
    pitch = float(params.pitch or min(0.5, max(0.2, eff_profile.radius * 0.25)))
    pad = eff_profile.radius + 2.0 * pitch
    x0, y0 = bx0 - pad, by0 - pad
    nx = max(4, int(math.ceil((bx1 + pad - x0) / pitch)) + 1)
    ny = max(4, int(math.ceil((by1 + pad - y0) / pitch)) + 1)

    # March from above the whole part: the tool's shank reaches up past z_top.
    z_march = max(params.z_top + z_shift, float(field.bounding_box()[1].z)) + 1.0
    H = height_map(field, x0, y0, nx, ny, pitch, z_march,
                   params.z_floor - z_shift - 1.0, tol=_height_tol(params.tolerance),
                   progress=progress)
    if H is None:
        return None
    lowest_clear = max(params.z_top, float(H.max()) + z_shift)
    if params.clearance_z < lowest_clear:
        raise ValueError(
            f"clearance_z ({params.clearance_z}) is below the stock or part; "
            f"it must be at least {lowest_clear:.3f}"
        )
    CL_eff = cl_map(H, eff_profile, pitch)

    levels = compute_depth_levels(params.z_top, params.z_floor, params.step_down)
    floor_level = params.z_floor + params.stock_to_leave
    if params.stock_to_leave > 0.0 and floor_level < params.z_top:
        if all(abs(v - floor_level) > 1e-6 for v in levels):
            levels = sorted(levels + [floor_level], reverse=True)

    climb = params.cut_direction == "climb"
    f_cut = mm_min_to_path_f(params.feed_rate)
    f_plunge = mm_min_to_path_f(params.plunge_feed)
    f_ramp = mm_min_to_path_f(params.ramp_feed)
    max_keepdown = 2.0 * profile.radius
    clearance = float(params.clearance_z)

    def retract():
        return Path_mod.Command("G0", {"Z": clearance})

    cmds = []
    for li, level in enumerate(levels):
        if progress is not None and progress(li, len(levels)) is False:
            return None
        polys = level_domain_polygons(
            field, eff_profile, CL_eff, x0, y0, pitch, float(level) - z_shift,
            stock_bounds, params.tolerance, H
        )
        prev_top = levels[li - 1] if li > 0 else params.z_top
        z_ramp_top = min(clearance, prev_top + 0.5)

        for poly in polys:
            if params.pattern == "offset":
                items = [(pts, True) for pts in _offset_loops_for_polygon(
                    poly, params.step_over, climb, params.tolerance)]
            else:
                items = _zigzag_plus_perimeter_loops(poly, params.step_over, climb, params.tolerance)

            link_area = poly.buffer(params.tolerance * 0.25)
            last_xy = None
            for pts_2d, is_closed in items:
                if len(pts_2d) < 2:
                    continue
                p_start = pts_2d[0]
                keep_down = False
                if last_xy is not None:
                    link_dist = float(np.hypot(p_start[0] - last_xy[0], p_start[1] - last_xy[1]))
                    if link_dist <= max_keepdown + 1e-6:
                        keep_down = link_dist <= 1e-9 or link_area.contains(LineString(
                            [(float(last_xy[0]), float(last_xy[1])),
                             (float(p_start[0]), float(p_start[1]))]))

                if keep_down:
                    cmds.append(Path_mod.Command("G1", {
                        "X": float(p_start[0]), "Y": float(p_start[1]),
                        "Z": float(level), "F": f_cut,
                    }))
                else:
                    # Rapids only ever traverse at clearance_z.
                    if last_xy is not None or not cmds:
                        cmds.append(retract())
                    cmds.append(Path_mod.Command(
                        "G0", {"X": float(p_start[0]), "Y": float(p_start[1])}))
                last_xy = _emit_ring_with_optional_ramp(
                    cmds, Path_mod, pts_2d, is_closed, float(level), z_ramp_top,
                    params.ramp_angle_deg, f_cut, f_plunge, f_ramp, already_at_depth=keep_down,
                )
            if last_xy is not None:
                cmds.append(retract())

    if not cmds:
        cmds.append(retract())
    return Path_mod.Path(cmds)
