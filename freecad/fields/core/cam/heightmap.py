# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/cam/heightmap.py

2D top-contact height map H(x, y), tool-centre height map CL(x, y), two-stage
adaptive cutter clearance, plateau-verified drop() refinement, and 3D polyline
simplification. No 3D grids are ever allocated.
"""

import math
import numpy as np

_COLUMN_CHUNK = 262_144
_SAMPLE_BUDGET = 400_000
_CONTACT_EPS = 1e-6      # field value at or below which a column is touching the part
_ARC_FRACTION = 0.2      # arc step along a curved profile, as a fraction of the disc spacing


def height_map(field, x0, y0, nx, ny, pitch, z_top, z_floor, tol=0.02, progress=None):
    """Top-contact Z height per column -> (nx, ny) float64, indexed [ix, iy].

    Column (ix, iy) sits at (x0 + ix*pitch, y0 + iy*pitch). Marches down from z_top by
    max(d / lipschitz, tol) until the column touches or penetrates, or z <= z_floor;
    overshoots (d < 0) bisect back between the last clear height and the penetrating
    height. Passing near a surface is not a hit: a column beside a wall goes on down.
    If `progress(done, total)` returns False, aborts and returns None.
    """
    if nx <= 0 or ny <= 0 or pitch <= 0.0 or tol <= 0.0:
        raise ValueError("nx, ny, pitch and tol must be positive")
    lip = max(float(field.lipschitz()), 1.0)
    H = np.empty(nx * ny, dtype=np.float64)
    ix, iy = np.meshgrid(np.arange(nx), np.arange(ny), indexing="ij")
    xs = float(x0) + ix.ravel() * float(pitch)
    ys = float(y0) + iy.ravel() * float(pitch)

    for s in range(0, xs.size, _COLUMN_CHUNK):
        e = min(xs.size, s + _COLUMN_CHUNK)
        x = xs[s:e]
        y = ys[s:e]
        z = np.full(e - s, float(z_top), dtype=np.float64)
        z_prev = z.copy()
        act = np.arange(e - s)

        while act.size:
            pts = np.column_stack([x[act], y[act], z[act]])
            d = np.asarray(field.evaluate_grid(pts), dtype=np.float64)
            pen = d < 0.0
            if pen.any():
                ip = act[pen]
                lo = z[ip].copy()
                hi = z_prev[ip].copy()
                # When z_top itself is already inside the part, lo == hi == z_top; keep z_top.
                need_bisect = (hi - lo) > tol * 0.5
                if need_bisect.any():
                    ib = ip[need_bisect]
                    blo = lo[need_bisect]
                    bhi = hi[need_bisect]
                    # No iteration cap: the step that overshot can be the whole march.
                    while np.max(bhi - blo) > tol * 0.5:
                        mid = 0.5 * (blo + bhi)
                        dm = np.asarray(
                            field.evaluate_grid(np.column_stack([x[ib], y[ib], mid])),
                            dtype=np.float64,
                        )
                        clear_mid = dm >= 0.0
                        bhi = np.where(clear_mid, mid, bhi)
                        blo = np.where(clear_mid, blo, mid)
                    z[ib] = bhi
            touch = (d >= 0.0) & (d <= _CONTACT_EPS)
            done = pen | touch
            keep = ~done
            if not keep.any():
                break
            ak = act[keep]
            dk = d[keep]
            z_prev[ak] = z[ak]
            z[ak] = z[ak] - np.maximum(dk / lip, tol)
            low = z[ak] <= z_floor
            z[ak[low]] = float(z_floor)
            act = ak[~low]

        H[s:e] = z
        if progress is not None and progress(e, xs.size) is False:
            return None
    return H.reshape(nx, ny)


def cl_map(H, profile, pitch):
    """Lowest tip height per column keeping `profile` above `H` -> same shape as `H`."""
    di, dj, p = profile.footprint(pitch)
    k = int(max(np.abs(di).max(), np.abs(dj).max()))
    Hp = np.pad(H, k, mode="edge")
    nx, ny = H.shape
    CL = np.full_like(H, -np.inf)
    for a, b, pv in zip(di, dj, p):
        np.maximum(CL, Hp[k + a:k + a + nx, k + b:k + b + ny] - pv, out=CL)
    return CL


def cl_neighborhood_bounds(CL, x0, y0, pitch, px, py):
    """Return (cl_min, cl_max) over the 4x4 CL cells surrounding each (px, py)."""
    nx, ny = CL.shape
    i0 = np.clip(np.floor((px - x0) / pitch).astype(int), 0, nx - 1)
    j0 = np.clip(np.floor((py - y0) / pitch).astype(int), 0, ny - 1)
    CLp = np.pad(CL, ((1, 2), (1, 2)), mode="edge")
    z_max = np.full(px.shape, -np.inf, dtype=np.float64)
    z_min = np.full(px.shape, np.inf, dtype=np.float64)
    for a in range(4):
        for b in range(4):
            cell = CLp[i0 + a, j0 + b]
            z_max = np.maximum(z_max, cell)
            z_min = np.minimum(z_min, cell)
    return z_min, z_max


def cl_start(CL, x0, y0, pitch, px, py, margin=0.1):
    """Safe drop start height at or above true CL for each (px, py)."""
    _, z_max = cl_neighborhood_bounds(CL, x0, y0, pitch, px, py)
    return z_max + float(margin)


def disc_samples(radius: float, spacing: float) -> np.ndarray:
    """Concentric-ring (u, v) samples covering disc of `radius`, centre & outer rim included."""
    pts = [(0.0, 0.0)]
    rings = max(1, int(math.ceil(radius / spacing)))
    for a in range(1, rings + 1):
        r = radius * a / rings
        n = max(6, int(math.ceil(2.0 * math.pi * r / spacing)))
        t = np.arange(n) * (2.0 * math.pi / n)
        pts.extend(zip(r * np.cos(t), r * np.sin(t)))
    return np.asarray(pts, dtype=np.float64)


def _profile_rings(profile, spacing: float) -> np.ndarray:
    """(u, v) rings spaced by arc length up the curved or conical part of `profile`.

    Rings evenly spaced in radius leave large height steps where the profile is steep,
    and a sharp part edge between two of them is missed by that whole step.
    """
    R = profile.radius
    # Dense near the rim, where a corner radius turns vertical.
    r = R * np.sin(np.linspace(0.0, 0.5 * math.pi, 4097))
    p = profile.height(r)
    arc = np.concatenate([[0.0], np.cumsum(np.hypot(np.diff(r), np.diff(p)))])
    radii = np.interp(np.arange(0.0, arc[-1], spacing * _ARC_FRACTION), arc, r)
    radii = radii[profile.height(radii) > 0.0]
    pts = []
    for a in radii:
        # A multiple of 4, so walls along X and Y are sampled exactly.
        n = 4 * max(2, int(math.ceil(0.5 * math.pi * a / spacing)))
        t = np.arange(n) * (2.0 * math.pi / n)
        pts.extend(zip(a * np.cos(t), a * np.sin(t)))
    return np.asarray(pts, dtype=np.float64).reshape(-1, 2)


def _adaptive_surface_samples(profile, fine_spacing: float):
    """Build (guard_uv, guard_dz, fine_interior_uv, fine_interior_dz, trigger_thresh_factor).

    Stage 1 (`guard`) always includes (0, 0), the full fine-spaced outer perimeter ring at
    r = profile.radius (where wall contact occurs), plus coarse interior rings at 4*fine_spacing
    (plus the bullnose/vbit flat-to-curved transition ring if present).
    Stage 2 (`fine_interior`) holds the remaining fine interior points and the profile
    rings, evaluated only for query points whose minimum Stage-1 value is within reach
    of zero.
    """
    R = profile.radius
    coarse_sp = max(fine_spacing * 4.0, 1e-6)
    if R <= coarse_sp * 1.5:
        uv = np.vstack([disc_samples(R, fine_spacing), _profile_rings(profile, fine_spacing)])
        return uv, profile.height(np.hypot(uv[:, 0], uv[:, 1])), None, None, 0.0

    guard = [(0.0, 0.0)]
    # Full fine outer ring at r = R
    n_rim = max(12, int(math.ceil(2.0 * math.pi * R / fine_spacing)))
    t_rim = np.arange(n_rim) * (2.0 * math.pi / n_rim)
    guard.extend(zip(R * np.cos(t_rim), R * np.sin(t_rim)))

    # Transition radius ring (bullnose flat edge, vbit tip edge, tapered_ball tangency)
    trans_r = 0.0
    if profile.kind == "bullnose":
        trans_r = max(0.0, R - profile.corner_radius)
    elif profile.kind == "vbit":
        trans_r = profile.tip_radius
    elif profile.kind == "tapered_ball":
        trans_r = profile.tip_radius * math.cos(math.radians(profile.half_angle_deg))
    if fine_spacing < trans_r < R - fine_spacing * 0.5:
        n_tr = max(8, int(math.ceil(2.0 * math.pi * trans_r / fine_spacing)))
        t_tr = np.arange(n_tr) * (2.0 * math.pi / n_tr)
        guard.extend(zip(trans_r * np.cos(t_tr), trans_r * np.sin(t_tr)))

    # Coarse interior rings
    n_c_rings = max(1, int(math.floor((R - fine_spacing) / coarse_sp)))
    for a in range(1, n_c_rings + 1):
        r = R * a / (n_c_rings + 1)
        n = max(6, int(math.ceil(2.0 * math.pi * r / coarse_sp)))
        t = np.arange(n) * (2.0 * math.pi / n)
        guard.extend(zip(r * np.cos(t), r * np.sin(t)))

    guard_uv = np.asarray(guard, dtype=np.float64)
    guard_dz = profile.height(np.hypot(guard_uv[:, 0], guard_uv[:, 1]))

    all_fine = np.vstack([disc_samples(max(fine_spacing, R - fine_spacing), fine_spacing),
                          _profile_rings(profile, fine_spacing)])
    fine_dz = profile.height(np.hypot(all_fine[:, 0], all_fine[:, 1]))
    return guard_uv, guard_dz, all_fine, fine_dz, 2.5 * coarse_sp


def _eval_surface_min(field, x, y, z, uv, dz):
    """Chunked min_{k} field(x + u_k, y + v_k, z + dz_k) for 1D arrays x, y, z."""
    out = np.empty(x.size, dtype=np.float64)
    step = max(1, _SAMPLE_BUDGET // len(uv))
    for s in range(0, x.size, step):
        e = min(x.size, s + step)
        P = np.empty((e - s, len(uv), 3), dtype=np.float64)
        P[:, :, 0] = x[s:e, None] + uv[None, :, 0]
        P[:, :, 1] = y[s:e, None] + uv[None, :, 1]
        P[:, :, 2] = z[s:e, None] + dz[None, :]
        vals = np.asarray(field.evaluate_grid(P.reshape(-1, 3)), dtype=np.float64)
        out[s:e] = vals.reshape(e - s, len(uv)).min(axis=1)
    return out


def make_clearance(field, profile, disc_spacing=0.25, adaptive=True):
    """Return clear(x, y, z_tip) -> signed field clearance (>= 0 means non-penetrating)."""
    R = profile.radius
    lip = max(float(field.lipschitz()), 1.0)
    true_distance = lip <= 1.0 + 1e-6

    if profile.kind == "ball" and true_distance:
        def clear_ball(x, y, z):
            pts = np.column_stack([x, y, z + R])
            return np.asarray(field.evaluate_grid(pts), dtype=np.float64) - R
        return clear_ball

    if not adaptive:
        uv = np.vstack([disc_samples(R, disc_spacing), _profile_rings(profile, disc_spacing)])
        dz = profile.height(np.hypot(uv[:, 0], uv[:, 1]))
        return lambda x, y, z: _eval_surface_min(field, x, y, z, uv, dz)

    g_uv, g_dz, f_uv, f_dz, reach = _adaptive_surface_samples(profile, disc_spacing)
    thresh = reach * lip

    def clear_adaptive(x, y, z):
        c = _eval_surface_min(field, x, y, z, g_uv, g_dz)
        if f_uv is not None:
            need = np.flatnonzero(c < thresh)
            if need.size:
                cf = _eval_surface_min(field, x[need], y[need], z[need], f_uv, f_dz)
                c[need] = np.minimum(c[need], cf)
        return c

    return clear_adaptive


def drop(field, profile, px, py, z_start, z_top, z_floor,
         tol=0.01, hmin=0.05, disc_spacing=0.25, cl_flat_mask=None, cl_exact_z=None):
    """Exact tip height at first contact from above, per point (px, py)."""
    px = np.asarray(px, dtype=np.float64)
    py = np.asarray(py, dtype=np.float64)
    clear = make_clearance(field, profile, disc_spacing)
    lip = max(float(field.lipschitz()), 1.0)
    z = np.array(z_start, dtype=np.float64, copy=True)

    # Single-eval plateau shortcut where 4x4 CL cells are flat within tol/2:
    settled = np.zeros(px.size, dtype=bool)
    if cl_flat_mask is not None and cl_exact_z is not None:
        flat_idx = np.flatnonzero(cl_flat_mask)
        if flat_idx.size:
            zf = np.asarray(cl_exact_z, dtype=np.float64)[flat_idx]
            cf = clear(px[flat_idx], py[flat_idx], zf)
            ok_flat = ((cf >= 0.0) & (cf < tol)) | ((zf <= z_floor + 1e-9) & (cf >= 0.0))
            good_idx = flat_idx[ok_flat]
            z[good_idx] = np.maximum(zf[ok_flat], z_floor)
            settled[good_idx] = True

    rem = np.flatnonzero(~settled)
    if not rem.size:
        return np.maximum(z, z_floor)

    c = np.zeros(px.size, dtype=np.float64)
    c[rem] = clear(px[rem], py[rem], z[rem])

    bad = rem[c[rem] < 0.0]
    if bad.size:
        z[bad] = float(z_top)
        c[bad] = clear(px[bad], py[bad], z[bad])
        still = bad[c[bad] < 0.0]
        if still.size:
            i = int(still[0])
            raise ValueError(
                f"z_top={z_top} is inside the part at ({px[i]:.3f}, {py[i]:.3f}); raise Start Depth"
            )

    act = rem[(c[rem] >= tol) & (z[rem] > z_floor)]
    while act.size:
        zt = z[act] - np.maximum(c[act] / lip, hmin)
        ct = clear(px[act], py[act], zt)
        pen = ct < 0.0
        ok = act[~pen]
        z[ok] = zt[~pen]
        c[ok] = ct[~pen]
        if pen.any():
            ip = act[pen]
            lo = zt[pen]
            hi = z[ip].copy()
            while np.max(hi - lo) > tol * 0.5:
                mid = 0.5 * (lo + hi)
                good = clear(px[ip], py[ip], mid) >= 0.0
                hi = np.where(good, mid, hi)
                lo = np.where(good, lo, mid)
            z[ip] = hi
            c[ip] = 0.0
        act = act[(c[act] >= tol) & (z[act] > z_floor)]

    return np.maximum(z, float(z_floor))


def simplify_polyline_3d(pts: np.ndarray, eps: float) -> np.ndarray:
    """Iterative 3D Ramer-Douglas-Peucker on (N, 3) float64 array with tolerance `eps`."""
    pts = np.asarray(pts, dtype=np.float64)
    n = len(pts)
    if n <= 2 or eps <= 0.0:
        return pts.copy()
    keep = np.zeros(n, dtype=bool)
    keep[0] = True
    keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        i0, i1 = stack.pop()
        if i1 - i0 <= 1:
            continue
        a = pts[i0]
        ab = pts[i1] - a
        seg_len2 = float(np.dot(ab, ab))
        sub = pts[i0 + 1:i1] - a
        if seg_len2 <= 1e-18:
            d2 = np.einsum("ij,ij->i", sub, sub)
        else:
            t = np.clip((sub @ ab) / seg_len2, 0.0, 1.0)
            proj = sub - t[:, None] * ab[None, :]
            d2 = np.einsum("ij,ij->i", proj, proj)
        rel = int(np.argmax(d2))
        if d2[rel] > eps * eps:
            mid = i0 + 1 + rel
            keep[mid] = True
            stack.append((mid, i1))
            stack.append((i0, mid))
    return pts[keep]
