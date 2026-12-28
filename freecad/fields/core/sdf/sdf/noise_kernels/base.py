# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.sdf.sdf.noise_kernels.base

The noise kernel contract (v2): one kernel, declared once, executed three ways.

A kernel writes only its SINGLE-OCTAVE BASE, in noise coordinates (lattice cells of size
1). Everything around it lives here once, in all three languages (Python scalar, NumPy,
GLSL), so no kernel can disagree with another about it:

    frame point (mm) -> / scale -> dims==2 drops z -> + seed offset
                     -> domain warp (distortion) -> fractal octave loop (detail)

The output is NOT normalised and NOT multiplied by the amplitude: the octave sum
`sum(roughness^i * base(q * lacunarity^i))` is returned raw, and the caller multiplies by
the amplitude. `peak_bound` / `slope_bound` give the matching honest bounds.

`dims == 2` forces `z = 0` in the driver, never in a kernel. A kernel therefore always
takes three coordinates.
"""
import math
import re
from dataclasses import dataclass

import numpy as np

from freecad.fields.core.sdf.sdf.noise_utils import _U32, _HASH_SCALE, _pcg3d_py

#: The valid `metric` names, in `NoiseParams.metric` index order.
METRICS = ("Euclidean", "Manhattan", "Chebyshev", "Minkowski")

#: The octave combinations a kernel may select with `combine`. `fbm` is the plain sum
#: `sum(roughness^i * base)`; the other three are Blender's multifractals, driven by
#: `offset` and `gain` (see `_fractal` for the exact recurrences).
COMBINES = ("fbm", "ridged", "hybrid", "hetero")

#: Largest `detail` (extra octaves beyond the first). The GLSL loop is unrolled to this.
MAX_DETAIL = 15


@dataclass(frozen=True)
class NoiseParams:
    """Everything a kernel may read besides the point. `mode` indexes the kernel's `modes`,
    `metric` indexes `METRICS`; both are ints so the GLSL struct is the same record."""
    seed: int = 0
    scale: float = 10.0
    detail: float = 2.0
    roughness: float = 0.5
    lacunarity: float = 2.0
    distortion: float = 0.0
    randomness: float = 1.0
    offset: float = 0.0
    gain: float = 1.0
    exponent: float = 2.0
    mode: int = 0
    metric: int = 0
    dims: int = 3

    def __post_init__(self):
        if not self.scale > 0.0:
            raise ValueError(f"NoiseParams: scale must be > 0, got {self.scale}")
        if not 0.0 <= self.detail <= MAX_DETAIL:
            raise ValueError(f"NoiseParams: detail must be in 0..{MAX_DETAIL}, got {self.detail}")
        if self.dims not in (2, 3):
            raise ValueError(f"NoiseParams: dims must be 2 or 3, got {self.dims}")
        if not 0 <= self.metric < len(METRICS):
            raise ValueError(f"NoiseParams: metric must be 0..{len(METRICS) - 1}, got {self.metric}")
        if self.mode < 0:
            raise ValueError(f"NoiseParams: mode must be >= 0, got {self.mode}")


# ── Seed offset and warp offsets (noise units) ────────────────────────────────

#: The seed offset spans [0, SEED_RANGE) noise units per axis. Bounded so the noise-space
#: point stays small in float32 whatever the seed (a linear seed step reached |q| ~ 640).
SEED_RANGE = 32.0
# Hash salts for the y and z offsets (x uses the seed itself): the three come out decorrelated.
_SEED_SALT = (0x68E31DA4, 0xB5297A4D)
# Fixed, distinct offsets for the three domain-warp samples (decorrelate x, y, z).
_WARP_OFFSETS = ((19.19, 7.41, 33.27), (41.83, 29.17, 5.53), (13.37, 47.71, 23.09))


def seed_offset(seed):
    """Deterministic lattice translation, in noise units, for integer `seed`: three values in
    [0, 32) from the PCG integer hash. Seed 0 is exactly zero. Each value is `(h >> 8) * 2^-24 * 32`,
    exact in float32, so Python, NumPy and the shader (which receives it in `NoiseParams`
    instead of hashing again) hold the same bits."""
    s = int(seed)
    if s == 0:
        return (0.0, 0.0, 0.0)
    hx, hy, hz = _pcg3d_py(s & _U32, _SEED_SALT[0], _SEED_SALT[1])
    k = SEED_RANGE * _HASH_SCALE
    return ((hx >> 8) * k, (hy >> 8) * k, (hz >> 8) * k)


def _octave_split(P):
    """(n, rmd): `n + 1` full octaves, then one octave weighted by the fraction `rmd` (as
    in Blender, `detail` counts octaves beyond the first)."""
    n = int(math.floor(P.detail))
    return n, P.detail - n


def _octave_weights(P):
    """One weight per octave: 1.0 for the `n + 1` full octaves, then `rmd` for the partial one."""
    n, rmd = _octave_split(P)
    return [1.0] * (n + 1) + ([rmd] if rmd != 0.0 else [])


# ── Bounds ────────────────────────────────────────────────────────────────────

def _octave_sum(P, ratio, fractal):
    if not fractal:
        return 1.0
    n, rmd = _octave_split(P)
    total = sum(ratio ** i for i in range(n + 1))
    if rmd != 0.0:
        total += rmd * ratio ** (n + 1)
    return total


def fbm_peak(P, fractal=True):
    """`sum(roughness^i)` over the octaves: what the octave sum multiplies a base's peak by."""
    return _octave_sum(P, P.roughness, fractal)


def fbm_slope(P, fractal=True):
    """`sum((roughness * lacunarity)^i)`: what the octave sum multiplies a base's slope by."""
    return _octave_sum(P, P.roughness * P.lacunarity, fractal)


def combine_bounds(kernel, P):
    """`(peak, slope)` of the octave sum, per unit amplitude, in noise units: a bound on
    `abs(value)` and on `abs(d value / d q)`. `kernel.peak_factor` / `lip_factor` bound ONE
    base octave; each combination then composes them octave by octave, using `offset` and
    `gain`, exactly as `_fractal` composes the values (a clamp is 1-Lipschitz, so the
    weight derivatives below are upper bounds, not estimates)."""
    own = kernel.bounds(P)
    if own is not None:
        return own
    pk, lip = kernel.peak_factor, kernel.lip_factor
    if not kernel.fractal:
        return pk, lip
    mode = kernel.combine
    if mode == "fbm":
        return pk * fbm_peak(P), lip * fbm_slope(P)
    weights = _octave_weights(P)
    r, lam, g = P.roughness, P.lacunarity, abs(P.gain)
    a = abs(P.offset) + pk                      # bound on abs(offset + base) and abs(offset - abs(base))
    peak = slope = 0.0
    if mode == "ridged":
        d_prev = 0.0                            # bound on d(weight) / d(signal) chain
        for k, w in enumerate(weights):
            d = 2.0 * a * lip * lam ** k + a * a * g * d_prev
            peak += w * r ** k * a * a
            slope += w * r ** k * d
            d_prev = d
    elif mode == "hybrid":
        dw = 0.0                                # bound on the running weight's derivative
        for k, w in enumerate(weights):
            sig, dsig = a * r ** k, lip * lam ** k * r ** k
            term = dw * sig + dsig
            peak += w * sig
            slope += w * term
            dw = g * term
    else:                                       # hetero: value *= (1 + (base + offset) * r^k)
        peak, slope = a, lip
        for k in range(1, len(weights)):
            w, grow = weights[k], a * r ** k
            slope = slope * (1.0 + w * grow) + w * peak * lip * lam ** k * r ** k
            peak = peak * (1.0 + w * grow)
    return peak, slope


def peak_bound(kernel, P, amplitude=1.0):
    """Upper bound of `abs(amplitude * evaluated value)`. Too low and the bake culls live regions."""
    return abs(amplitude) * combine_bounds(kernel, P)[0]


def slope_bound(kernel, P, amplitude=1.0):
    """Lipschitz bound of `amplitude * evaluated value` per mm. The domain warp stretches the
    sampling point by at most `1 + distortion * lip_factor`. Too low and the marcher oversteps."""
    warp = 1.0 + P.distortion * kernel.lip_factor if kernel.warps else 1.0
    return (abs(amplitude) * combine_bounds(kernel, P)[1] * warp) / P.scale


# ── The kernel declaration ────────────────────────────────────────────────────

class NoiseKernel:
    """Base class for a noise kernel. Subclasses are never instantiated; the registry maps a
    display name to the class itself.

    `python_fn` / `numpy_fn` / `main_fn_code` are the single-octave base and must agree to
    float32 rounding. Their `x, y, z` are noise coordinates; `P` is the NoiseParams.
    """

    #: Display name (the Noise node's `noise_type`).
    name = ""
    #: Mode names, in `NoiseParams.mode` index order; empty when the kernel has none.
    modes = ()
    #: Upper bound on `abs(base)` per unit amplitude.
    peak_factor = 1.0
    #: Upper bound on `abs(d base / d q)` per noise unit (the node's amplitude/scale scales it).
    lip_factor = 1.0
    #: True: the driver sums `detail` octaves. False: one evaluation; `detail` is ignored.
    fractal = True
    #: True: the driver domain-warps by `distortion`. False: the kernel warps itself (Wave).
    warps = True
    #: How the driver combines octaves; one of `COMBINES`. Ignored when `fractal` is False.
    combine = "fbm"
    #: `[(helper_name, glsl_source), ...]` emitted before `main_fn_code`, in order.
    dep_helpers = ()
    #: GLSL entry name, defined by `main_fn_code`.
    main_fn_name = ""
    #: GLSL source; the entry is exactly `float <main_fn_name>(vec3 q, NoiseParams P)`.
    main_fn_code = ""

    @classmethod
    def bounds(cls, P):
        """`(peak, slope)` per unit amplitude in noise units, or None to use the factors with
        the driver's octave and warp rules. A kernel whose bound depends on `P` in a way the
        driver cannot see (Wave: its steepness and its own warp) returns the bound itself;
        `slope_bound` still stretches it by the driver's warp when `warps` is True."""
        return None

    @staticmethod
    def python_fn(x, y, z, P):
        """Scalar single-octave base. Returns a float."""
        raise NotImplementedError

    @staticmethod
    def numpy_fn(x, y, z, P):
        """Vectorised single-octave base over equal-shaped arrays; no Python loop over points."""
        raise NotImplementedError

    @classmethod
    def validate(cls):
        """Raise ValueError if the declaration is incomplete or malformed. Run by the
        registry at import time, so a bad kernel fails on `import freecad.fields`."""
        for attr in ("name", "main_fn_name", "main_fn_code"):
            if not getattr(cls, attr, ""):
                raise ValueError(f"{cls.__name__}: {attr} is required")
        sig = f"float {cls.main_fn_name}(vec3 q, NoiseParams P)"
        if sig not in re.sub(r"\s+", " ", cls.main_fn_code):
            raise ValueError(
                f"{cls.__name__}: main_fn_code must define exactly `{sig}`; "
                f"every kernel takes the noise-space point and the params record")
        if cls.combine not in COMBINES:
            raise ValueError(f"{cls.__name__}: combine must be one of {COMBINES}, got {cls.combine!r}")
        if not cls.peak_factor > 0.0 or not cls.lip_factor > 0.0:
            raise ValueError(f"{cls.__name__}: lip_factor/peak_factor must be > 0")
        if not isinstance(cls.modes, tuple) or not all(isinstance(m, str) and m for m in cls.modes):
            raise ValueError(f"{cls.__name__}: modes must be a tuple of non-empty names")
        for entry in cls.dep_helpers:
            if not (isinstance(entry, tuple) and len(entry) == 2 and all(isinstance(s, str) and s for s in entry)):
                raise ValueError(f"{cls.__name__}: dep_helpers entries are (name, glsl_source)")
        if cls.python_fn is NoiseKernel.python_fn or cls.numpy_fn is NoiseKernel.numpy_fn:
            raise ValueError(f"{cls.__name__}: python_fn and numpy_fn must both be implemented")


# ── The shared driver: Python scalar ──────────────────────────────────────────

def evaluate_py(kernel, x, y, z, P):
    """The kernel's full value at frame point (x, y, z) in mm. Not multiplied by amplitude."""
    inv = 1.0 / P.scale
    qx, qy = x * inv, y * inv
    qz = 0.0 if P.dims == 2 else z * inv
    ox, oy, oz = seed_offset(P.seed)
    qx += ox; qy += oy; qz += oz
    fn = kernel.python_fn
    if kernel.warps and P.distortion != 0.0:
        w = [fn(qx + a, qy + b, qz + c, P) for a, b, c in _WARP_OFFSETS]
        qx += P.distortion * w[0]; qy += P.distortion * w[1]; qz += P.distortion * w[2]
    if not kernel.fractal:
        return fn(qx, qy, qz, P)
    return _fractal(kernel.combine, fn, qx, qy, qz, P, abs, _clamp01)


def _clamp01(w):
    return min(1.0, max(0.0, w))


def _fractal(combine, fn, qx, qy, qz, P, absf, clamp01):
    """The octave sum, written once for scalars and arrays (`absf` / `clamp01` are the only
    difference). `s` is the base at the octave's point, `r` = roughness, `w` = the octave
    weight (1, or `rmd` for the last fractional octave). The GLSL driver mirrors every line.

    fbm     total += w * r^k * s
    ridged  sig = (offset - |s|)^2 * wt;  wt = clamp(sig * gain);  total += w * r^k * sig   (wt starts 1)
    hybrid  sig = (s + offset) * r^k;  total += w * wt * sig;  wt = clamp(wt * gain * sig)  (wt starts 1)
    hetero  total = offset + s;  then per octave k>=1: total += w * (s + offset) * r^k * total
    """
    weights = _octave_weights(P)
    r, lam = P.roughness, P.lacunarity
    pwr = 1.0
    if combine == "hetero":
        total = P.offset + fn(qx, qy, qz, P)
        pwr = r
        qx = qx * lam; qy = qy * lam; qz = qz * lam
        for w in weights[1:]:
            total = total + w * (fn(qx, qy, qz, P) + P.offset) * pwr * total
            pwr *= r
            qx = qx * lam; qy = qy * lam; qz = qz * lam
        return total
    total, wt = 0.0, 1.0
    for w in weights:
        s = fn(qx, qy, qz, P)
        if combine == "fbm":
            total = total + w * pwr * s
        elif combine == "ridged":
            sig = P.offset - absf(s)
            sig = sig * sig * wt
            wt = clamp01(sig * P.gain)
            total = total + w * pwr * sig
        else:                                   # hybrid
            sig = (s + P.offset) * pwr
            total = total + w * wt * sig
            wt = clamp01(wt * P.gain * sig)
        pwr *= r
        qx = qx * lam; qy = qy * lam; qz = qz * lam
    return total


# ── The shared driver: NumPy ──────────────────────────────────────────────────

def evaluate_np(kernel, x, y, z, P):
    """`evaluate_py` over equal-shaped arrays (float64 arithmetic)."""
    inv = 1.0 / P.scale
    x = np.asarray(x, dtype=np.float64); y = np.asarray(y, dtype=np.float64)
    qx = x * inv
    qy = y * inv
    qz = np.zeros_like(x) if P.dims == 2 else np.asarray(z, dtype=np.float64) * inv
    ox, oy, oz = seed_offset(P.seed)
    qx = qx + ox; qy = qy + oy; qz = qz + oz
    fn = kernel.numpy_fn
    if kernel.warps and P.distortion != 0.0:
        w = [fn(qx + a, qy + b, qz + c, P) for a, b, c in _WARP_OFFSETS]
        qx = qx + P.distortion * w[0]; qy = qy + P.distortion * w[1]; qz = qz + P.distortion * w[2]
    if not kernel.fractal:
        return fn(qx, qy, qz, P)
    return _fractal(kernel.combine, fn, qx, qy, qz, P, np.abs, lambda w: np.clip(w, 0.0, 1.0))


# ── The shared driver: GLSL ───────────────────────────────────────────────────

#: The params record and the seed offset. Emit ONCE per shader, before any kernel.
GLSL_COMMON = """struct NoiseParams {
    float scale;
    float detail;
    float roughness;
    float lacunarity;
    float distortion;
    float randomness;
    float offset;
    float gain;
    float exponent;
    int mode;
    int metric;
    int dims;
    vec3 seed_offset;
};"""


def driver_name(kernel):
    """GLSL name of the generated driver: `float <name>(vec3 p, NoiseParams P)`, `p` in mm."""
    return f"{kernel.main_fn_name}_fbm"


def _glsl_fractal(combine, base):
    """The GLSL octave loop for `combine`; the same recurrences as `_fractal`. Full octaves run
    in a loop unrolled to MAX_DETAIL, then the fractional octave runs once weighted by `rmd`."""
    # `{w}` is "" in the loop and "rmd * " in the fractional tail. `step` is the lines of one
    # octave; hetero's octave 0 is hoisted into `state`, so its loop starts at 1.
    start, state = 0, "    float total = 0.0;\n    float amp = 1.0;\n"
    if combine == "fbm":
        step = [f"total += {{w}}amp * {base}(q, P);"]
    elif combine == "ridged":
        state += "    float wt = 1.0;\n"
        step = [f"float sig = P.offset - abs({base}(q, P));",
                "sig = sig * sig * wt;",
                "wt = clamp(sig * P.gain, 0.0, 1.0);",
                "total += {w}amp * sig;"]
    elif combine == "hybrid":
        state += "    float wt = 1.0;\n"
        step = [f"float sig = ({base}(q, P) + P.offset) * amp;",
                "total += {w}wt * sig;",
                "wt = clamp(wt * P.gain * sig, 0.0, 1.0);"]
    else:                                       # hetero
        start = 1
        state = (f"    float total = P.offset + {base}(q, P);\n"
                 f"    float amp = P.roughness;\n"
                 f"    q *= P.lacunarity;\n")
        step = [f"total += {{w}}({base}(q, P) + P.offset) * amp * total;"]
    body = "".join(f"        {s.format(w='')}\n" for s in step)
    advance = "        q *= P.lacunarity;\n        amp *= P.roughness;\n"
    if len(step) == 1:                          # one statement: no braces
        tail = f"    if (rmd != 0.0) {step[0].format(w='rmd * ')}\n"
    else:
        tail = ("    if (rmd != 0.0) {\n"
                + "".join(f"        {s.format(w='rmd * ')}\n" for s in step) + "    }\n")
    return ("    int n = int(floor(P.detail));\n"
            "    float rmd = P.detail - floor(P.detail);\n" + state +
            f"    for (int i = {start}; i <= {MAX_DETAIL}; i++) {{\n"
            f"        if (i > n) break;\n" + body + advance +
            f"    }}\n" + tail + "    return total;\n")


def glsl_kernel_source(kernel):
    """The kernel's helpers, its base, and its generated driver `<main_fn_name>_fbm`. Needs
    `GLSL_COMMON` and the PCG helpers the kernel's `dep_helpers` name to be emitted before it."""
    base = kernel.main_fn_name
    wx, wy, wz = (f"vec3({a!r}, {b!r}, {c!r})" for a, b, c in _WARP_OFFSETS)
    warp = ""
    if kernel.warps:
        warp = (f"    if (P.distortion != 0.0) {{\n"
                f"        q += P.distortion * vec3({base}(q + {wx}, P), "
                f"{base}(q + {wy}, P), {base}(q + {wz}, P));\n"
                f"    }}\n")
    if kernel.fractal:
        loop = _glsl_fractal(kernel.combine, base)
    else:
        loop = f"    return {base}(q, P);\n"
    driver = (f"float {driver_name(kernel)}(vec3 p, NoiseParams P) {{\n"
              f"    vec3 q = p / P.scale;\n"
              f"    if (P.dims == 2) q.z = 0.0;\n"
              f"    q += P.seed_offset;\n"
              f"{warp}{loop}}}")
    parts = [src for _name, src in kernel.dep_helpers]
    parts.append(kernel.main_fn_code)
    parts.append(driver)
    return "\n".join(parts)


def glsl_source(kernel):
    """`GLSL_COMMON` plus `glsl_kernel_source`: a complete unit for one kernel."""
    return GLSL_COMMON + "\n" + glsl_kernel_source(kernel)


def glsl_params(ctx, P):
    """A GLSL constructor expression for the NoiseParams `P`. The numbers are uniforms of `ctx`,
    so noises that differ in them only share one program and a slider drag compiles nothing.
    What picks a branch stays in the text, so the compiler drops the dead ones: mode, metric,
    dims, and a distortion of zero (no domain warp, a quarter of the kernel calls)."""
    a = ctx.uniform("vec3", (float(P.scale), float(P.detail), float(P.roughness)))
    b = ctx.uniform("vec3", (float(P.lacunarity), float(P.distortion), float(P.randomness)))
    c = ctx.uniform("vec3", (float(P.offset), float(P.gain), float(P.exponent)))
    s = ctx.uniform("vec3", seed_offset(P.seed))
    warp = f"{b}.y" if P.distortion != 0.0 else "0.0"
    return (f"NoiseParams({a}.x, {a}.y, {a}.z, {b}.x, {warp}, {b}.z, {c}.x, {c}.y, {c}.z, "
            f"{int(P.mode)}, {int(P.metric)}, {int(P.dims)}, {s})")
