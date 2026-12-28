# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.sdf.sdf.noise_kernels.wave

The Wave kernel (Blender's Wave texture): bands along the frame's x axis, or rings around the
frame centre, with a sine, square or sawtooth profile. One period is one noise unit, i.e.
`scale` mm. Modes (`NoiseParams.mode`): 0 Waves (sine bands), 1 Square, 2 Sawtooth, 3 Rings
(sine rings in `length(q)`; with `dims == 2` the driver has zeroed z, so they are circles).
Any other mode index behaves as Waves, in all three implementations.

The kernel warps itself (`warps = False`, `fractal = False`): the phase gains
`distortion * fBM` of Perlin noise at `detail` octaves, `roughness` gain and `lacunarity`,
the same octave sum the shared driver uses. Rings are measured from `q - seed_offset`, so the
seed moves the pattern's phase noise but not the ring centre.

Square and Sawtooth stay Lipschitz: a true square wave has an infinite slope, so the square is
`tanh(k sin(2 pi t))` and the sawtooth's falling edge is a linear ramp of width `1/k`, with the
steepness `k = 2 + 30 * clamp(roughness, 0, 1)`. Their slope is `2 pi k` and `2 k` per noise
unit, up to 201 -- steep, but finite and declared (`bounds`), so the marcher steps for it.
"""
import math

import numpy as np

from freecad.fields.core.sdf.sdf.noise_kernels.base import (
    NoiseKernel, _fractal, _glsl_fractal, fbm_slope, seed_offset,
)
from freecad.fields.core.sdf.sdf.noise_kernels.perlin import (
    Perlin, perlin_py, perlin_np, _DEPS as _PERLIN_DEPS,
)

TWO_PI = 2.0 * math.pi
#: Steepness range of the Square / Sawtooth edges, from `roughness` in [0, 1].
STEEP_MIN, STEEP_SPAN = 2.0, 30.0


def steepness(roughness):
    """`k`: edge sharpness from `roughness`. 2 (soft) .. 32 (near a true square)."""
    return STEEP_MIN + STEEP_SPAN * min(1.0, max(0.0, roughness))


def _saw(f, k):
    """Piecewise-linear sawtooth of the phase fraction `f` in [0, 1): -1 rising to +1 over
    `1 - 1/k`, then a steep falling edge back to -1 over `1/k`. Continuous, Lipschitz 2k."""
    w = 1.0 / k
    if f < 1.0 - w:
        return -1.0 + 2.0 * f / (1.0 - w)
    return 1.0 - 2.0 * (f - (1.0 - w)) / w


def wave_py(x, y, z, P):
    """Wave value at one noise-space point (seed offset and `dims` already applied)."""
    if P.mode == 3:
        ox, oy, oz = seed_offset(P.seed)
        t = math.sqrt((x - ox) ** 2 + (y - oy) ** 2 + (z - oz) ** 2)
    else:
        t = x
    if P.distortion != 0.0:
        t += P.distortion * _fractal("fbm", perlin_py, x, y, z, P, abs, lambda w: min(1.0, max(0.0, w)))
    f = t - math.floor(t)
    k = steepness(P.roughness)
    if P.mode == 1:
        return math.tanh(k * math.sin(TWO_PI * f))
    if P.mode == 2:
        return _saw(f, k)
    return math.sin(TWO_PI * f)


def wave_np(x, y, z, P):
    """`wave_py` over equal-shaped arrays; no Python loop over points."""
    x = np.asarray(x, dtype=np.float64)
    y = np.asarray(y, dtype=np.float64)
    z = np.asarray(z, dtype=np.float64)
    if P.mode == 3:
        ox, oy, oz = seed_offset(P.seed)
        t = np.sqrt((x - ox) ** 2 + (y - oy) ** 2 + (z - oz) ** 2)
    else:
        t = x
    if P.distortion != 0.0:
        t = t + P.distortion * _fractal("fbm", perlin_np, x, y, z, P, np.abs, lambda w: np.clip(w, 0.0, 1.0))
    f = t - np.floor(t)
    k = steepness(P.roughness)
    if P.mode == 1:
        return np.tanh(k * np.sin(TWO_PI * f))
    if P.mode == 2:
        w = 1.0 / k
        return np.where(f < 1.0 - w, -1.0 + 2.0 * f / (1.0 - w), 1.0 - 2.0 * (f - (1.0 - w)) / w)
    return np.sin(TWO_PI * f)


# ── GLSL ──────────────────────────────────────────────────────────────────────

_PBASE_GLSL = """float fld_nz_wave_pbase(vec3 q, NoiseParams P) {
    return fld_nz_perlin_base(q);
}"""

# The phase warp: the shared fBM octave loop (generated, so it can't drift from `_fractal`),
# over the Perlin base.
_WARP_GLSL = ("float fld_nz_wave_warp(vec3 q, NoiseParams P) {\n"
              + _glsl_fractal("fbm", "fld_nz_wave_pbase") + "}")

_WAVE_GLSL = """float fld_nz_wave(vec3 q, NoiseParams P) {
    float t = q.x;
    if (P.mode == 3) t = length(q - P.seed_offset);
    if (P.distortion != 0.0) t += P.distortion * fld_nz_wave_warp(q, P);
    float f = t - floor(t);
    float k = 2.0 + 30.0 * clamp(P.roughness, 0.0, 1.0);
    if (P.mode == 1) return tanh(k * sin(6.283185307179586 * f));
    if (P.mode == 2) {
        float w = 1.0 / k;
        return f < 1.0 - w ? -1.0 + 2.0 * f / (1.0 - w) : 1.0 - 2.0 * (f - (1.0 - w)) / w;
    }
    return sin(6.283185307179586 * f);
}"""


class Wave(NoiseKernel):
    name = "Wave"
    modes = ("Waves", "Square", "Sawtooth", "Rings")
    fractal = False
    warps = False
    # Declared worst case over every mode, roughness and distortion = 0: the steepest edge
    # (2 pi * 32). The honest per-parameter bound is `bounds`; this is what a consumer that
    # cannot know `P` must assume.
    peak_factor = 1.0
    lip_factor = TWO_PI * (STEEP_MIN + STEEP_SPAN)
    dep_helpers = _PERLIN_DEPS + (("fld_nz_wave_pbase", _PBASE_GLSL), ("fld_nz_wave_warp", _WARP_GLSL))
    main_fn_name = "fld_nz_wave"
    main_fn_code = _WAVE_GLSL
    python_fn = staticmethod(wave_py)
    numpy_fn = staticmethod(wave_np)

    @classmethod
    def bounds(cls, P):
        """`(1, slope)`: every profile is within [-1, 1]. The slope of the profile in the
        phase (sine 2 pi, square 2 pi k, sawtooth 2 k) times the phase's slope in `q`: 1 for
        bands and for rings (a unit radial gradient) plus the warp's `distortion * Perlin lip *
        sum((roughness * lacunarity)^i)`."""
        k = steepness(P.roughness)
        profile = TWO_PI * k if P.mode == 1 else 2.0 * k if P.mode == 2 else TWO_PI
        phase = 1.0 + P.distortion * Perlin.lip_factor * fbm_slope(P) if P.distortion != 0.0 else 1.0
        return 1.0, profile * phase


KERNELS = (Wave,)
