# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.sdf.sdf.noise_kernels.simplex_value

Simplex and Value noise kernels (contract v2): the single-octave base only. The fBM octave
loop, the domain warp, the seed offset and `dims == 2` (z forced to 0) are the shared driver's
(`base.py`).

* Simplex: Gustavson's skewed-simplex gradient noise. `P.dims == 2` takes the 2D simplex on
  (x, y); otherwise the 3D one. The corner gradients are the PCG lattice hash, as Perlin's.
* Value: trilinear interpolation, with the quintic fade, of a hashed value in [-1, 1] at each
  lattice corner. Always 3D (the driver's z = 0 makes a slice of it for `dims == 2`).

Hashing is the integer PCG shared with Perlin (`noise_utils`), never `sin()`.
"""
import math

import numpy as np

from freecad.fields.core.sdf.sdf.noise_kernels.base import NoiseKernel
from freecad.fields.core.sdf.sdf.noise_utils import (
    _U32, _HASH_SCALE, _fade, _lerp, _fade_np, _lerp_np,
    _pcg2d_py, _pcg3d_py, _pcg2d_np, _pcg3d_np, _u2f, _PCG2D_GLSL, _PCG3D_GLSL,
)

_F2 = 0.5 * (math.sqrt(3.0) - 1.0)
_G2 = (3.0 - math.sqrt(3.0)) / 6.0
_F3 = 1.0 / 3.0
_G3 = 1.0 / 6.0

# Output scales that bring the raw corner sums to about [-1, 1] (measured, see the tests).
_SCALE2 = 70.0
_SCALE3 = 25.0


# ── Simplex: hashed corner gradients ──────────────────────────────────────────

def _grad2_py(i, j):
    hx, hy = _pcg2d_py(int(i) & _U32, int(j) & _U32)
    return (-1.0 + 2.0 * ((hx >> 8) * _HASH_SCALE), -1.0 + 2.0 * ((hy >> 8) * _HASH_SCALE))


def _grad3_py(i, j, k):
    hx, hy, hz = _pcg3d_py(int(i) & _U32, int(j) & _U32, int(k) & _U32)
    return (-1.0 + 2.0 * ((hx >> 8) * _HASH_SCALE),
            -1.0 + 2.0 * ((hy >> 8) * _HASH_SCALE),
            -1.0 + 2.0 * ((hz >> 8) * _HASH_SCALE))


def _simplex2d_py(x, y):
    s = (x + y) * _F2
    i = math.floor(x + s); j = math.floor(y + s)
    t = (i + j) * _G2
    x0 = x - (i - t); y0 = y - (j - t)
    i1 = 1 if x0 > y0 else 0
    j1 = 1 - i1
    total = 0.0
    for di, dj, cx, cy in ((0, 0, x0, y0),
                           (i1, j1, x0 - i1 + _G2, y0 - j1 + _G2),
                           (1, 1, x0 - 1.0 + 2.0 * _G2, y0 - 1.0 + 2.0 * _G2)):
        a = 0.5 - cx * cx - cy * cy
        if a > 0.0:
            gx, gy = _grad2_py(i + di, j + dj)
            a *= a
            total += a * a * (gx * cx + gy * cy)
    return _SCALE2 * total


def _simplex3d_py(x, y, z):
    s = (x + y + z) * _F3
    i = math.floor(x + s); j = math.floor(y + s); k = math.floor(z + s)
    t = (i + j + k) * _G3
    x0 = x - (i - t); y0 = y - (j - t); z0 = z - (k - t)
    i1 = 1 if (x0 >= y0 and x0 >= z0) else 0
    j1 = 1 if (y0 > x0 and y0 >= z0) else 0
    k1 = 1 if (z0 > x0 and z0 > y0) else 0
    i2 = 1 if (x0 >= y0 or x0 >= z0) else 0
    j2 = 1 if (y0 > x0 or y0 >= z0) else 0
    k2 = 1 if (z0 > x0 or z0 > y0) else 0
    total = 0.0
    for di, dj, dk, cx, cy, cz in (
            (0, 0, 0, x0, y0, z0),
            (i1, j1, k1, x0 - i1 + _G3, y0 - j1 + _G3, z0 - k1 + _G3),
            (i2, j2, k2, x0 - i2 + 2.0 * _G3, y0 - j2 + 2.0 * _G3, z0 - k2 + 2.0 * _G3),
            (1, 1, 1, x0 - 1.0 + 3.0 * _G3, y0 - 1.0 + 3.0 * _G3, z0 - 1.0 + 3.0 * _G3)):
        a = 0.6 - cx * cx - cy * cy - cz * cz
        if a > 0.0:
            gx, gy, gz = _grad3_py(i + di, j + dj, k + dk)
            a *= a
            total += a * a * (gx * cx + gy * cy + gz * cz)
    return _SCALE3 * total


def _simplex_py(x, y, z, P):
    if P.dims == 2:
        return _simplex2d_py(x, y)
    return _simplex3d_py(x, y, z)


def _grad2_np(i, j):
    hx, hy = _pcg2d_np(i, j)
    return -1.0 + 2.0 * _u2f(hx), -1.0 + 2.0 * _u2f(hy)


def _grad3_np(i, j, k):
    hx, hy, hz = _pcg3d_np(i, j, k)
    return -1.0 + 2.0 * _u2f(hx), -1.0 + 2.0 * _u2f(hy), -1.0 + 2.0 * _u2f(hz)


def _simplex2d_np(x, y):
    s = (x + y) * _F2
    i = np.floor(x + s); j = np.floor(y + s)
    t = (i + j) * _G2
    x0 = x - (i - t); y0 = y - (j - t)
    i1 = (x0 > y0).astype(np.float64)
    j1 = 1.0 - i1
    total = np.zeros_like(x0)
    for di, dj, cx, cy in ((0.0, 0.0, x0, y0),
                           (i1, j1, x0 - i1 + _G2, y0 - j1 + _G2),
                           (1.0, 1.0, x0 - 1.0 + 2.0 * _G2, y0 - 1.0 + 2.0 * _G2)):
        a = np.maximum(0.5 - cx * cx - cy * cy, 0.0)
        gx, gy = _grad2_np(i + di, j + dj)
        a = a * a
        total = total + a * a * (gx * cx + gy * cy)
    return _SCALE2 * total


def _simplex3d_np(x, y, z):
    s = (x + y + z) * _F3
    i = np.floor(x + s); j = np.floor(y + s); k = np.floor(z + s)
    t = (i + j + k) * _G3
    x0 = x - (i - t); y0 = y - (j - t); z0 = z - (k - t)
    i1 = ((x0 >= y0) & (x0 >= z0)).astype(np.float64)
    j1 = ((y0 > x0) & (y0 >= z0)).astype(np.float64)
    k1 = ((z0 > x0) & (z0 > y0)).astype(np.float64)
    i2 = ((x0 >= y0) | (x0 >= z0)).astype(np.float64)
    j2 = ((y0 > x0) | (y0 >= z0)).astype(np.float64)
    k2 = ((z0 > x0) | (z0 > y0)).astype(np.float64)
    total = np.zeros_like(x0)
    for di, dj, dk, cx, cy, cz in (
            (0.0, 0.0, 0.0, x0, y0, z0),
            (i1, j1, k1, x0 - i1 + _G3, y0 - j1 + _G3, z0 - k1 + _G3),
            (i2, j2, k2, x0 - i2 + 2.0 * _G3, y0 - j2 + 2.0 * _G3, z0 - k2 + 2.0 * _G3),
            (1.0, 1.0, 1.0, x0 - 1.0 + 3.0 * _G3, y0 - 1.0 + 3.0 * _G3, z0 - 1.0 + 3.0 * _G3)):
        a = np.maximum(0.6 - cx * cx - cy * cy - cz * cz, 0.0)
        gx, gy, gz = _grad3_np(i + di, j + dj, k + dk)
        a = a * a
        total = total + a * a * (gx * cx + gy * cy + gz * cz)
    return _SCALE3 * total


def _simplex_np(x, y, z, P):
    if P.dims == 2:
        return _simplex2d_np(x, y)
    return _simplex3d_np(x, y, z)


_SIMPLEX_GRAD_GLSL = """vec2 fld_sx_grad2(vec2 c) {
    uvec2 h = fld_pcg2d(uvec2(ivec2(c))) >> 8u;
    return -1.0 + 2.0 * (vec2(h) * (1.0 / 16777216.0));
}
vec3 fld_sx_grad3(vec3 c) {
    uvec3 h = fld_pcg3d(uvec3(ivec3(c))) >> 8u;
    return -1.0 + 2.0 * (vec3(h) * (1.0 / 16777216.0));
}"""

_SIMPLEX2D_GLSL = """float fld_simplex2d(vec2 p) {
    float s = (p.x + p.y) * %r;
    vec2 c = floor(p + s);
    float t = (c.x + c.y) * %r;
    vec2 v0 = p - (c - t);
    vec2 o = (v0.x > v0.y) ? vec2(1.0, 0.0) : vec2(0.0, 1.0);
    vec2 v1 = v0 - o + %r;
    vec2 v2 = v0 - 1.0 + 2.0 * %r;
    float total = 0.0;
    float a = 0.5 - dot(v0, v0);
    if (a > 0.0) { a *= a; total += a * a * dot(fld_sx_grad2(c), v0); }
    a = 0.5 - dot(v1, v1);
    if (a > 0.0) { a *= a; total += a * a * dot(fld_sx_grad2(c + o), v1); }
    a = 0.5 - dot(v2, v2);
    if (a > 0.0) { a *= a; total += a * a * dot(fld_sx_grad2(c + 1.0), v2); }
    return %r * total;
}""" % (_F2, _G2, _G2, _G2, _SCALE2)

_SIMPLEX3D_GLSL = """float fld_simplex3d(vec3 p) {
    float s = (p.x + p.y + p.z) * %r;
    vec3 c = floor(p + s);
    float t = (c.x + c.y + c.z) * %r;
    vec3 v0 = p - (c - t);
    vec3 o1 = vec3((v0.x >= v0.y && v0.x >= v0.z) ? 1.0 : 0.0,
                   (v0.y > v0.x && v0.y >= v0.z) ? 1.0 : 0.0,
                   (v0.z > v0.x && v0.z > v0.y) ? 1.0 : 0.0);
    vec3 o2 = vec3((v0.x >= v0.y || v0.x >= v0.z) ? 1.0 : 0.0,
                   (v0.y > v0.x || v0.y >= v0.z) ? 1.0 : 0.0,
                   (v0.z > v0.x || v0.z > v0.y) ? 1.0 : 0.0);
    vec3 v1 = v0 - o1 + %r;
    vec3 v2 = v0 - o2 + 2.0 * %r;
    vec3 v3 = v0 - 1.0 + 3.0 * %r;
    float total = 0.0;
    float a = 0.6 - dot(v0, v0);
    if (a > 0.0) { a *= a; total += a * a * dot(fld_sx_grad3(c), v0); }
    a = 0.6 - dot(v1, v1);
    if (a > 0.0) { a *= a; total += a * a * dot(fld_sx_grad3(c + o1), v1); }
    a = 0.6 - dot(v2, v2);
    if (a > 0.0) { a *= a; total += a * a * dot(fld_sx_grad3(c + o2), v2); }
    a = 0.6 - dot(v3, v3);
    if (a > 0.0) { a *= a; total += a * a * dot(fld_sx_grad3(c + 1.0), v3); }
    return %r * total;
}""" % (_F3, _G3, _G3, _G3, _G3, _SCALE3)

_SIMPLEX_MAIN_GLSL = """float fld_simplex(vec3 q, NoiseParams P) {
    if (P.dims == 2) return fld_simplex2d(q.xy);
    return fld_simplex3d(q);
}"""


class SimplexKernel(NoiseKernel):
    """fBM of simplex gradient noise."""
    name = "Simplex"
    # Measured over 2e6 points on +-50 noise units (dims 2 / dims 3): max |v| 0.957 / 0.907,
    # max |grad| 6.79 / 24.2. Declared = 1.15 * measured, rounded up, of the larger of the two
    # (one factor serves both dims).
    peak_factor = 1.1
    lip_factor = 28.0
    dep_helpers = (("fld_pcg2d", _PCG2D_GLSL), ("fld_pcg3d", _PCG3D_GLSL),
                   ("fld_sx_grad", _SIMPLEX_GRAD_GLSL),
                   ("fld_simplex2d", _SIMPLEX2D_GLSL), ("fld_simplex3d", _SIMPLEX3D_GLSL))
    main_fn_name = "fld_simplex"
    main_fn_code = _SIMPLEX_MAIN_GLSL
    python_fn = staticmethod(_simplex_py)
    numpy_fn = staticmethod(_simplex_np)


# ── Value noise ───────────────────────────────────────────────────────────────

def _corner_py(i, j, k):
    hx, _hy, _hz = _pcg3d_py(int(i) & _U32, int(j) & _U32, int(k) & _U32)
    return -1.0 + 2.0 * ((hx >> 8) * _HASH_SCALE)


def _value_py(x, y, z, P):
    ix = math.floor(x); iy = math.floor(y); iz = math.floor(z)
    ux = _fade(x - ix); uy = _fade(y - iy); uz = _fade(z - iz)
    c = _corner_py
    return _lerp(
        _lerp(_lerp(c(ix, iy, iz), c(ix + 1, iy, iz), ux),
              _lerp(c(ix, iy + 1, iz), c(ix + 1, iy + 1, iz), ux), uy),
        _lerp(_lerp(c(ix, iy, iz + 1), c(ix + 1, iy, iz + 1), ux),
              _lerp(c(ix, iy + 1, iz + 1), c(ix + 1, iy + 1, iz + 1), ux), uy), uz)


def _corner_np(i, j, k):
    hx, _hy, _hz = _pcg3d_np(i, j, k)
    return -1.0 + 2.0 * _u2f(hx)


def _value_np(x, y, z, P):
    ix = np.floor(x); iy = np.floor(y); iz = np.floor(z)
    ux = _fade_np(x - ix); uy = _fade_np(y - iy); uz = _fade_np(z - iz)
    c = _corner_np
    return _lerp_np(
        _lerp_np(_lerp_np(c(ix, iy, iz), c(ix + 1, iy, iz), ux),
                 _lerp_np(c(ix, iy + 1, iz), c(ix + 1, iy + 1, iz), ux), uy),
        _lerp_np(_lerp_np(c(ix, iy, iz + 1), c(ix + 1, iy, iz + 1), ux),
                 _lerp_np(c(ix, iy + 1, iz + 1), c(ix + 1, iy + 1, iz + 1), ux), uy), uz)


_VALUE_CORNER_GLSL = """float fld_vn_corner(vec3 c) {
    uvec3 h = fld_pcg3d(uvec3(ivec3(c)));
    return -1.0 + 2.0 * (float(h.x >> 8u) * (1.0 / 16777216.0));
}"""

_VALUE_MAIN_GLSL = """float fld_value(vec3 q, NoiseParams P) {
    vec3 i = floor(q);
    vec3 f = q - i;
    vec3 u = f * f * f * (f * (f * 6.0 - 15.0) + 10.0);
    float c000 = fld_vn_corner(i);
    float c100 = fld_vn_corner(i + vec3(1.0, 0.0, 0.0));
    float c010 = fld_vn_corner(i + vec3(0.0, 1.0, 0.0));
    float c110 = fld_vn_corner(i + vec3(1.0, 1.0, 0.0));
    float c001 = fld_vn_corner(i + vec3(0.0, 0.0, 1.0));
    float c101 = fld_vn_corner(i + vec3(1.0, 0.0, 1.0));
    float c011 = fld_vn_corner(i + vec3(0.0, 1.0, 1.0));
    float c111 = fld_vn_corner(i + vec3(1.0, 1.0, 1.0));
    return mix(mix(mix(c000, c100, u.x), mix(c010, c110, u.x), u.y),
               mix(mix(c001, c101, u.x), mix(c011, c111, u.x), u.y), u.z);
}"""


class ValueKernel(NoiseKernel):
    """fBM of value (lattice) noise."""
    name = "Value"
    # |corner| < 1, and the interpolation is a convex combination, so |base| < 1.
    peak_factor = 1.0
    # Measured max |grad| 3.71 over 2e6 points; declared = 1.15 * measured, rounded up. (The
    # per-axis worst case, 1.875 * 2, is 3.75, so this is above any single axis.)
    lip_factor = 4.3
    dep_helpers = (("fld_pcg3d", _PCG3D_GLSL), ("fld_vn_corner", _VALUE_CORNER_GLSL))
    main_fn_name = "fld_value"
    main_fn_code = _VALUE_MAIN_GLSL
    python_fn = staticmethod(_value_py)
    numpy_fn = staticmethod(_value_np)


KERNELS = (SimplexKernel, ValueKernel)
