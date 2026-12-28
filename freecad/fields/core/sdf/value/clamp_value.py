# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.sdf.value.clamp_value

`ClampValueField`: a spatial value held between a floor and a ceiling (the Clamp node).

`clamp(x, lo, hi) = max(lo, min(hi, x))`, per component for a VECTOR. With `smooth > 0` both
corners are rounded by the quadratic smooth min / max the boolean code uses
(`smooth_union`: `h = clamp(0.5 + 0.5 (b - a) / k, 0, 1); mix(b, a, h) - k h (1 - h)`), so the
result keeps the input's Lipschitz bound. Scalar, NumPy and GLSL run the same formula.
"""
import numpy as np

from freecad.fields.core.sdf.value.value_field import ValueField

_GLSL_SMIN = """float fld_clamp_smin(float a, float b, float k) {
    float h = clamp(0.5 + 0.5 * (b - a) / k, 0.0, 1.0);
    return mix(b, a, h) - k * h * (1.0 - h);
}"""

_GLSL_SMOOTH = """float fld_clamp_smooth(float x, float lo, float hi, float k) {
    float y = fld_clamp_smin(hi, x, k);
    return -fld_clamp_smin(-lo, -y, k);
}"""

_GLSL_SMOOTH3 = """vec3 fld_clamp_smooth3(vec3 x, float lo, float hi, float k) {
    return vec3(fld_clamp_smooth(x.x, lo, hi, k),
                fld_clamp_smooth(x.y, lo, hi, k),
                fld_clamp_smooth(x.z, lo, hi, k));
}"""


def _smin(a, b, k):
    """Quadratic smooth minimum of two floats (k > 0)."""
    h = min(1.0, max(0.0, 0.5 + 0.5 * (b - a) / k))
    return b * (1.0 - h) + a * h - k * h * (1.0 - h)


def _smin_grid(a, b, k):
    """Vectorised `_smin` in float32 (`a`, `b` arrays or float32 scalars)."""
    h = np.clip(np.float32(0.5) + np.float32(0.5) * (b - a) / k, np.float32(0.0), np.float32(1.0))
    return b * (np.float32(1.0) - h) + a * h - k * h * (np.float32(1.0) - h)


class ClampValueField(ValueField):
    """`source` clamped to `[lo, hi]`, rounded by `smooth` (mm of value) when it is above 0.

    Args:
        source: a `ValueField`, 1 or 3 components; the result has the same count and frame.
        lo, hi: floor and ceiling (`lo <= hi`).
        smooth: corner rounding in value units; 0 is a hard clamp.

    Bounds: `peak()` is `min(source.peak(), max(|lo|, |hi|))` for a window containing 0 (the
    general case is in the method), plus `smooth / 4` when smoothed (the most a rounded corner
    lies outside the hard clamp). `slope() = source.slope()`: clamping, hard or smooth, never
    steepens.
    """

    def __init__(self, source, lo=-1.0, hi=1.0, smooth=0.0):
        if not isinstance(source, ValueField):
            raise ValueError("ClampValueField: source must be a ValueField")
        lo, hi, smooth = float(lo), float(hi), float(smooth)
        if lo > hi:
            raise ValueError(f"ClampValueField: min must not exceed max, got min {lo} > max {hi}")
        if smooth < 0.0:
            raise ValueError(f"ClampValueField: smooth must be >= 0, got {smooth}")
        self.source = source
        self.lo, self.hi, self.smooth = lo, hi, smooth

    @property
    def components(self):
        return self.source.components

    def frame(self):
        return self.source.frame()

    # ── CPU ──────────────────────────────────────────────────────────────────

    def _clamp(self, x):
        if self.smooth > 0.0:
            y = _smin(self.hi, x, self.smooth)
            return -_smin(-self.lo, -y, self.smooth)
        return max(self.lo, min(self.hi, x))

    def evaluate(self, p):
        v = self.source.evaluate(p)
        if self.components == 1:
            return self._clamp(float(v))
        return tuple(self._clamp(float(c)) for c in v)

    def evaluate_grid(self, points):
        v = np.asarray(self.source.evaluate_grid(points), dtype=np.float32)
        lo, hi = np.float32(self.lo), np.float32(self.hi)
        if self.smooth > 0.0:
            k = np.float32(self.smooth)
            y = _smin_grid(hi, v, k)
            return (-_smin_grid(-lo, -y, k)).astype(np.float32)
        return np.clip(v, lo, hi).astype(np.float32)

    def peak(self):
        # The clamp is monotone, so the output lies between clamp(-P) and clamp(P) for an input
        # in [-P, P]. For min <= 0 <= max that is min(P, max(|min|, |max|)). A clamp window that
        # excludes the input's range (min > 0) outputs its floor even where the input is zero.
        P = self.source.peak()
        hard = max(abs(min(self.hi, max(self.lo, P))), abs(min(self.hi, max(self.lo, -P))))
        return hard + 0.25 * self.smooth

    def slope(self):
        return self.source.slope()

    # ── GPU ──────────────────────────────────────────────────────────────────

    def to_glsl(self, ctx, point_var):
        inner = self.source.to_glsl(ctx, point_var)
        lo = ctx.uniform("float", self.lo)
        hi = ctx.uniform("float", self.hi)
        if self.smooth <= 0.0:
            return f"clamp({inner}, {lo}, {hi})"
        k = ctx.uniform("float", self.smooth)
        ctx.add_custom_helper("fld_clamp_smin", _GLSL_SMIN)
        ctx.add_custom_helper("fld_clamp_smooth", _GLSL_SMOOTH)
        if self.components == 1:
            return f"fld_clamp_smooth({inner}, {lo}, {hi}, {k})"
        ctx.add_custom_helper("fld_clamp_smooth3", _GLSL_SMOOTH3)
        return f"fld_clamp_smooth3({inner}, {lo}, {hi}, {k})"
