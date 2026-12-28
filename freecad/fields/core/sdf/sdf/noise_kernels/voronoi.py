# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.sdf.sdf.noise_kernels.voronoi

Voronoi cellular noise (contract v2). One feature point per lattice cell, jittered by
`randomness`; the 3x3x3 neighbourhood of the cell holding the sample is searched (3x3 with
`dims == 2`, where the feature points lie in the sample's own plane: a true 2D Voronoi).

Modes (`NoiseParams.mode`):
    0 F1               distance to the nearest feature point
    1 F2               distance to the second nearest
    2 Smooth F1        log-sum-exp soft minimum of the distances; width = 0.05 * `roughness`
    3 Distance to Edge distance to the nearest cell wall (always Euclidean)

`metric` indexes base.METRICS. Minkowski's exponent is `NoiseParams.exponent` (default 2.0),
clamped to [1, 8]: for an exponent below 1 the norm is not Lipschitz (its gradient is unbounded
on the axes), and a marcher cannot be given an honest bound for it. An exponent of 1 is
Manhattan, and larger values sweep it through Euclidean (2) toward Chebyshev.

The kernel is a single octave: `detail` is ignored (`fractal = False`). `distortion` still warps.

Bounds, per noise unit. Every distance is a norm of `r` with |grad| <= sqrt(3) (p >= 1); order
statistics and a soft minimum (a convex combination of gradients) keep that, and the edge
distance is 1-Lipschitz, so `lip_factor` 1.75. The sample's own cell is always searched, its
point within 1 per axis, and one neighbour within 2 on one axis and 1 on the others: F2 <= 4 in
the largest norm (Manhattan, |r| = (2, 1, 1)), F1 <= 3. Smooth F1 lies in [F1 - s ln 27, F1],
at most 0.17 below. So `peak_factor` 4.

Window: F1 and Smooth F1 under the Euclidean metric search 3x3x3 (3x3 in 2D); every other
mode x metric searches 5x5x5 (5x5), because the true nearest or second-nearest point can lie two
cells away. Smooth F1 can still miss a point just outside its window, a jump below ~0.005.
"""
import math

import numpy as np

from freecad.fields.core.sdf.sdf.noise_kernels.base import NoiseKernel
from freecad.fields.core.sdf.sdf.noise_utils import (
    _U32, _HASH_SCALE, _pcg3d_py, _pcg3d_np, _u2f, _PCG3D_GLSL,
)

F1, F2, SMOOTH_F1, EDGE = 0, 1, 2, 3
_METRIC_EUCLIDEAN, _METRIC_MANHATTAN, _METRIC_CHEBYSHEV = 0, 1, 2

#: Smooth F1's width in noise units is `_SMOOTH_WIDTH * clamp(roughness, _SMOOTH_MIN, 1)`. The
#: soft minimum only sees the searched cells; the cells it misses are at least 1 away, so a
#: wide blend would jump where the window moves. At most 0.05 keeps that jump under ~0.005.
_SMOOTH_WIDTH, _SMOOTH_MIN = 0.05, 0.02
_EDGE_START = 8.0
_EDGE_MIN_LEN = 1e-6


def _exponent(P):
    return min(max(P.exponent, 1.0), 8.0)


def _smoothness(P):
    return _SMOOTH_WIDTH * min(max(P.roughness, _SMOOTH_MIN), 1.0)


def _randomness(P):
    return min(max(P.randomness, 0.0), 1.0)


def _radius(P):
    """Search radius in cells: 1 (3x3x3) only for F1 and Smooth F1 under the Euclidean metric,
    else 2 (5x5x5). The sampled-slope check found a 3x3 window misses the true point for F2 and
    Edge under every metric (rare, in 2D) and for F1/Smooth F1 under Manhattan/Minkowski."""
    return 1 if (P.mode in (F1, SMOOTH_F1) and P.metric == _METRIC_EUCLIDEAN) else 2


def _offsets(P):
    """(xi, yi, zi) of the searched cells, in the loop order every implementation shares."""
    r = _radius(P)
    rng = range(-r, r + 1)
    zs = (0,) if P.dims == 2 else rng
    return [(i, j, k) for i in rng for j in rng for k in zs]


# ── Scalar ────────────────────────────────────────────────────────────────────

def _hash_py(px, py, pz):
    hx, hy, hz = _pcg3d_py(int(px) & _U32, int(py) & _U32, int(pz) & _U32)
    return ((hx >> 8) * _HASH_SCALE, (hy >> 8) * _HASH_SCALE, (hz >> 8) * _HASH_SCALE)


def _norm_py(rx, ry, rz, metric, e):
    ax, ay, az = abs(rx), abs(ry), abs(rz)
    if metric == _METRIC_EUCLIDEAN:
        return math.sqrt(rx * rx + ry * ry + rz * rz)
    if metric == _METRIC_MANHATTAN:
        return ax + ay + az
    if metric == _METRIC_CHEBYSHEV:
        return max(ax, ay, az)
    return (ax ** e + ay ** e + az ** e) ** (1.0 / e)


def _voronoi_py(x, y, z, P):
    ix, iy, iz = math.floor(x), math.floor(y), math.floor(z)
    fx, fy, fz = x - ix, y - iy, z - iz
    rnd, e = _randomness(P), _exponent(P)
    rs = []
    for xi, yi, zi in _offsets(P):
        hx, hy, hz = _hash_py(ix + xi, iy + yi, iz + zi)
        rx = xi + 0.5 + (hx - 0.5) * rnd - fx
        ry = yi + 0.5 + (hy - 0.5) * rnd - fy
        rz = 0.0 if P.dims == 2 else zi + 0.5 + (hz - 0.5) * rnd - fz
        rs.append((rx, ry, rz))
    if P.mode == EDGE:
        ci = 0
        cd = 1e9
        for m, (rx, ry, rz) in enumerate(rs):
            dd = rx * rx + ry * ry + rz * rz
            if dd < cd:
                cd, ci = dd, m
        cx, cy, cz = rs[ci]
        edge = _EDGE_START
        for m, (rx, ry, rz) in enumerate(rs):
            if m == ci:
                continue
            dx, dy, dz = rx - cx, ry - cy, rz - cz
            ln = math.sqrt(dx * dx + dy * dy + dz * dz)
            if ln > _EDGE_MIN_LEN:
                edge = min(edge, (0.5 * (cx + rx) * dx + 0.5 * (cy + ry) * dy
                                  + 0.5 * (cz + rz) * dz) / ln)
        return edge
    ds = [_norm_py(rx, ry, rz, P.metric, e) for rx, ry, rz in rs]
    d1 = d2 = 1e9
    for d in ds:
        if d < d1:
            d1, d2 = d, d1
        elif d < d2:
            d2 = d
    if P.mode == F2:
        return d2
    if P.mode == SMOOTH_F1:
        s = _smoothness(P)
        return d1 - s * math.log(sum(math.exp(-(d - d1) / s) for d in ds))
    return d1


# ── NumPy ─────────────────────────────────────────────────────────────────────

def _norm_np(rx, ry, rz, metric, e):
    ax, ay, az = np.abs(rx), np.abs(ry), np.abs(rz)
    if metric == _METRIC_EUCLIDEAN:
        return np.sqrt(rx * rx + ry * ry + rz * rz)
    if metric == _METRIC_MANHATTAN:
        return ax + ay + az
    if metric == _METRIC_CHEBYSHEV:
        return np.maximum(np.maximum(ax, ay), az)
    return (ax ** e + ay ** e + az ** e) ** (1.0 / e)


def _voronoi_np(x, y, z, P):
    x = np.asarray(x, dtype=np.float64)
    y = np.asarray(y, dtype=np.float64)
    z = np.asarray(z, dtype=np.float64)
    ix, iy, iz = np.floor(x), np.floor(y), np.floor(z)
    fx, fy, fz = x - ix, y - iy, z - iz
    rnd, e = _randomness(P), _exponent(P)
    rx, ry, rz = [], [], []
    for xi, yi, zi in _offsets(P):
        hx, hy, hz = _pcg3d_np(ix + xi, iy + yi, iz + zi)
        rx.append(xi + 0.5 + (_u2f(hx) - 0.5) * rnd - fx)
        ry.append(yi + 0.5 + (_u2f(hy) - 0.5) * rnd - fy)
        rz.append(np.zeros_like(x) if P.dims == 2 else zi + 0.5 + (_u2f(hz) - 0.5) * rnd - fz)
    rx, ry, rz = np.stack(rx), np.stack(ry), np.stack(rz)         # (cells, points)
    if P.mode == EDGE:
        ci = np.argmin(rx * rx + ry * ry + rz * rz, axis=0)       # first minimum, as the loops do
        cx, cy, cz = (np.take_along_axis(a, ci[None], 0)[0] for a in (rx, ry, rz))
        dx, dy, dz = rx - cx, ry - cy, rz - cz
        ln = np.sqrt(dx * dx + dy * dy + dz * dz)
        ok = (ln > _EDGE_MIN_LEN) & (np.arange(rx.shape[0])[:, None] != ci[None])
        safe = np.where(ok, ln, 1.0)
        dist = (0.5 * (cx + rx) * dx + 0.5 * (cy + ry) * dy + 0.5 * (cz + rz) * dz) / safe
        return np.min(np.where(ok, dist, _EDGE_START), axis=0)
    ds = _norm_np(rx, ry, rz, P.metric, e)
    d1 = ds.min(axis=0)
    if P.mode == F2:
        return np.partition(ds, 1, axis=0)[1]
    if P.mode == SMOOTH_F1:
        s = _smoothness(P)
        return d1 - s * np.log(np.exp(-(ds - d1) / s).sum(axis=0))
    return d1


# ── GLSL ──────────────────────────────────────────────────────────────────────

_HASH_GLSL = """vec3 fld_vor_hash(vec3 p) {
    uvec3 h = fld_pcg3d(uvec3(ivec3(p))) >> 8u;
    return vec3(h) * (1.0 / 16777216.0);
}"""

_METRIC_GLSL = """float fld_vor_metric(vec3 r, int metric, float e) {
    vec3 a = abs(r);
    if (metric == 0) return length(r);
    if (metric == 1) return a.x + a.y + a.z;
    if (metric == 2) return max(a.x, max(a.y, a.z));
    return pow(pow(a.x, e) + pow(a.y, e) + pow(a.z, e), 1.0 / e);
}"""

_VORONOI_GLSL = """float fld_voronoi(vec3 q, NoiseParams P) {
    vec3 ip = floor(q);
    vec3 fp = q - ip;
    float rnd = clamp(P.randomness, 0.0, 1.0);
    float e = clamp(P.exponent, 1.0, 8.0);
    int wr = ((P.mode == 0 || P.mode == 2) && P.metric == 0) ? 1 : 2;
    int zr = (P.dims == 2) ? 0 : wr;
    // No array of the points: one of 125 is more than a shader's fast memory holds. Distance to
    // Edge needs the nearest point first, so it walks the cells twice; Smooth F1 keeps its sum
    // of exp(-(d - d1) / s) relative to the nearest distance so far.
    float s = 0.05 * clamp(P.roughness, 0.02, 1.0);
    float d1 = 1e9, d2 = 1e9, cd = 1e9, sum = 0.0, edge = 8.0;
    vec3 rc = vec3(0.0);
    int side = 2 * wr + 1, deep = 2 * zr + 1;
    int cells = side * side * deep;
    int steps = (P.mode == 3) ? 2 * cells : cells;
    for (int m = 0; m < steps; m++) {
        int c = m % cells;
        vec3 b = vec3(float(c / (side * deep) - wr), float((c / deep) % side - wr), float(c % deep - zr));
        vec3 r = b + 0.5 + (fld_vor_hash(ip + b) - 0.5) * rnd - fp;
        if (P.dims == 2) r.z = 0.0;
        if (P.mode == 3) {
            if (m < cells) {
                float dd = dot(r, r);
                if (dd < cd) { cd = dd; rc = r; }
            } else {
                vec3 dv = r - rc;
                float ln = length(dv);
                if (ln > 1e-6) edge = min(edge, dot(0.5 * (rc + r), dv / ln));
            }
            continue;
        }
        float d = fld_vor_metric(r, P.metric, e);
        if (d < d1) { sum = sum * exp((d - d1) / s) + 1.0; d2 = d1; d1 = d; }
        else { sum += exp((d1 - d) / s); d2 = min(d2, d); }
    }
    if (P.mode == 3) return edge;
    if (P.mode == 1) return d2;
    if (P.mode == 2) return d1 - s * log(sum);
    return d1;
}"""


class VoronoiKernel(NoiseKernel):
    name = "Voronoi"
    modes = ("F1", "F2", "Smooth F1", "Distance to Edge")
    peak_factor = 4.0
    lip_factor = 1.75
    fractal = False
    dep_helpers = (("fld_pcg3d", _PCG3D_GLSL), ("fld_vor_hash", _HASH_GLSL),
                   ("fld_vor_metric", _METRIC_GLSL))
    main_fn_name = "fld_voronoi"
    main_fn_code = _VORONOI_GLSL
    python_fn = staticmethod(_voronoi_py)
    numpy_fn = staticmethod(_voronoi_np)


KERNELS = (VoronoiKernel,)
