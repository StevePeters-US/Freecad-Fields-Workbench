# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.sdf.sdf.noise_kernels.perlin

Perlin gradient noise and its four octave combinations, as kernels of the v2 contract:
Perlin (plain fBM), Ridged, Hybrid and Hetero (Blender's multifractals). All four share ONE
base, the single-octave 3D gradient noise below; they differ only in `combine`, which the
shared driver in `base.py` turns into the octave recurrence (three languages, written once).

The base is classic gradient noise on the integer lattice: each lattice corner has a
gradient with components in [-1, 1] from the PCG integer hash (`noise_utils.py`), the
value is the quintic-faded trilinear blend of `gradient . (point - corner)`. It is NOT
normalised: measured over 10^5 samples `abs(base) < 0.75` and the gradient norm stays
below 2.7, so the declared factors are those plus 15 %, as the old Perlin3D did.
"""
import math

import numpy as np

from freecad.fields.core.sdf.sdf.noise_utils import (
    _U32, _HASH_SCALE, _fade, _lerp, _fade_np, _lerp_np,
    _pcg3d_py, _pcg3d_np, _u2f, _PCG3D_GLSL,
)
from freecad.fields.core.sdf.sdf.noise_kernels.base import NoiseKernel


def _ghash3_py(ix, iy, iz):
    hx, hy, hz = _pcg3d_py(int(ix) & _U32, int(iy) & _U32, int(iz) & _U32)
    return (-1.0 + 2.0 * ((hx >> 8) * _HASH_SCALE),
            -1.0 + 2.0 * ((hy >> 8) * _HASH_SCALE),
            -1.0 + 2.0 * ((hz >> 8) * _HASH_SCALE))


def perlin_py(x, y, z, P=None):
    """Single-octave gradient noise at one noise-space point. `P` is unused."""
    ix = math.floor(x); iy = math.floor(y); iz = math.floor(z)
    fx = x - ix; fy = y - iy; fz = z - iz
    ux = _fade(fx); uy = _fade(fy); uz = _fade(fz)

    def n(dx, dy, dz):
        gx, gy, gz = _ghash3_py(ix + dx, iy + dy, iz + dz)
        return gx * (fx - dx) + gy * (fy - dy) + gz * (fz - dz)

    return _lerp(
        _lerp(_lerp(n(0, 0, 0), n(1, 0, 0), ux), _lerp(n(0, 1, 0), n(1, 1, 0), ux), uy),
        _lerp(_lerp(n(0, 0, 1), n(1, 0, 1), ux), _lerp(n(0, 1, 1), n(1, 1, 1), ux), uy), uz)


def _ghash3_np(ix, iy, iz):
    hx, hy, hz = _pcg3d_np(ix, iy, iz)
    return (-1.0 + 2.0 * _u2f(hx), -1.0 + 2.0 * _u2f(hy), -1.0 + 2.0 * _u2f(hz))


def perlin_np(x, y, z, P=None):
    """`perlin_py` over equal-shaped arrays; no Python loop over points."""
    ix = np.floor(x); iy = np.floor(y); iz = np.floor(z)
    fx = x - ix; fy = y - iy; fz = z - iz
    ux = _fade_np(fx); uy = _fade_np(fy); uz = _fade_np(fz)

    def n(dx, dy, dz):
        gx, gy, gz = _ghash3_np(ix + dx, iy + dy, iz + dz)
        return gx * (fx - dx) + gy * (fy - dy) + gz * (fz - dz)

    return _lerp_np(
        _lerp_np(_lerp_np(n(0, 0, 0), n(1, 0, 0), ux), _lerp_np(n(0, 1, 0), n(1, 1, 0), ux), uy),
        _lerp_np(_lerp_np(n(0, 0, 1), n(1, 0, 1), ux), _lerp_np(n(0, 1, 1), n(1, 1, 1), ux), uy), uz)


_GHASH3_GLSL = """vec3 fld_nz_ghash3(vec3 p) {
    uvec3 h = fld_pcg3d(uvec3(ivec3(p))) >> 8u;
    return -1.0 + 2.0 * (vec3(h) * (1.0 / 16777216.0));
}"""

_PERLIN_GLSL = """float fld_nz_perlin_base(vec3 q) {
    vec3 i = floor(q);
    vec3 f = q - i;
    vec3 u = f * f * f * (f * (f * 6.0 - 15.0) + 10.0);
    float n000 = dot(fld_nz_ghash3(i),                f);
    float n100 = dot(fld_nz_ghash3(i + vec3(1., 0., 0.)), f - vec3(1., 0., 0.));
    float n010 = dot(fld_nz_ghash3(i + vec3(0., 1., 0.)), f - vec3(0., 1., 0.));
    float n110 = dot(fld_nz_ghash3(i + vec3(1., 1., 0.)), f - vec3(1., 1., 0.));
    float n001 = dot(fld_nz_ghash3(i + vec3(0., 0., 1.)), f - vec3(0., 0., 1.));
    float n101 = dot(fld_nz_ghash3(i + vec3(1., 0., 1.)), f - vec3(1., 0., 1.));
    float n011 = dot(fld_nz_ghash3(i + vec3(0., 1., 1.)), f - vec3(0., 1., 1.));
    float n111 = dot(fld_nz_ghash3(i + vec3(1., 1., 1.)), f - vec3(1., 1., 1.));
    return mix(
        mix(mix(n000, n100, u.x), mix(n010, n110, u.x), u.y),
        mix(mix(n001, n101, u.x), mix(n011, n111, u.x), u.y), u.z);
}"""

#: Shared by the four kernels. A shader that holds several of them emits each helper once, by name.
_DEPS = (("fld_pcg3d", _PCG3D_GLSL), ("fld_nz_ghash3", _GHASH3_GLSL),
         ("fld_nz_perlin_base", _PERLIN_GLSL))


def _entry(name):
    return f"float {name}(vec3 q, NoiseParams P) {{\n    return fld_nz_perlin_base(q);\n}}"


class _PerlinBase(NoiseKernel):
    # Measured max |base| 0.7424 and max gradient norm 2.6211 per noise unit (the
    # same hash and blend); declared = ceil(1.15 * measured / 0.05) * 0.05.
    peak_factor = 0.9
    lip_factor = 3.05
    dep_helpers = _DEPS
    python_fn = staticmethod(perlin_py)
    numpy_fn = staticmethod(perlin_np)


class Perlin(_PerlinBase):
    name = "Perlin"
    combine = "fbm"
    main_fn_name = "fld_nz_perlin"
    main_fn_code = _entry(main_fn_name)


class Ridged(_PerlinBase):
    name = "Ridged"
    combine = "ridged"
    main_fn_name = "fld_nz_ridged"
    main_fn_code = _entry(main_fn_name)


class Hybrid(_PerlinBase):
    name = "Hybrid"
    combine = "hybrid"
    main_fn_name = "fld_nz_hybrid"
    main_fn_code = _entry(main_fn_name)


class Hetero(_PerlinBase):
    name = "Hetero"
    combine = "hetero"
    main_fn_name = "fld_nz_hetero"
    main_fn_code = _entry(main_fn_name)


KERNELS = (Perlin, Ridged, Hybrid, Hetero)
