# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.sdf.sdf.color_ramp

`SdfColorRampField`: colour a shape by a spatial value (the Color Ramp node). The shape is
unchanged: distances, box, bounds and surface ids are the base's.

A point's tone is `(value - lo) / (hi - lo)` plus the shifts, held in [0, 1]. The bake keeps it in
the normal volume's fourth channel, and the march looks the node's colour stops up with it
(`FieldAppearance.surface_ramps`), so changing a colour bakes nothing.

In GLSL the tone travels beside the sample, in globals: of several ramps in one part, the one
whose own shape is nearest the point sets it. Only the bake's one shape evaluation per voxel
turns it on, so the normal's extra taps don't pay for the noise again.
"""
import numpy as np

from freecad.fields.core.sdf.sdf_field import SdfField

TONE_HELPER = "fld_tone"
_GLSL_TONE = ("bool fld_tone_on = false;\n"
              "float fld_tone = 0.5;\n"
              "float fld_tone_d = 1e30;\n")

#: Colour stops of one ramp; the FieldMeta row has room for this many.
MAX_STOPS = 8


def check_stops(stops):
    """`stops` as a tuple of (position, (r, g, b)), sorted by position.

    Raises:
        ValueError: not 2 to MAX_STOPS entries of a position and three numbers, all in 0..1."""
    num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and 0.0 <= v <= 1.0
    if not isinstance(stops, (list, tuple)) or not 2 <= len(stops) <= MAX_STOPS:
        raise ValueError(f"a ramp needs 2 to {MAX_STOPS} color stops")
    out = []
    for s in stops:
        if (not isinstance(s, (list, tuple)) or len(s) != 2 or not num(s[0])
                or not isinstance(s[1], (list, tuple)) or len(s[1]) != 3 or not all(map(num, s[1]))):
            raise ValueError(f"a color stop is [position, [r, g, b]] with numbers from 0 to 1, got {s!r}")
        out.append((float(s[0]), tuple(float(c) for c in s[1])))
    return tuple(sorted(out, key=lambda s: s[0]))


class SdfColorRampField(SdfField):
    """`base` with a tone.

    Args:
        base: the `SdfField` to colour.
        value: a 1-component `ValueField`.
        lo, hi: the values at the ramp's start and end (`lo < hi`).
        shifts: 1-component `ValueField`s added to the tone (1 is the whole ramp).
    """

    def __init__(self, base, value, lo=-1.0, hi=1.0, shifts=()):
        super().__init__()
        lo, hi = float(lo), float(hi)
        if not lo < hi:
            raise ValueError(f"min must be below max, got {lo} and {hi}")
        for v in (value, *shifts):
            if v.components != 1:
                raise ValueError("wire a Value, not a Vector")
        self.base_field = base
        self.value = value
        self.lo, self.hi = lo, hi
        self.shifts = tuple(shifts)

    def tone_grid(self, points):
        """The tone at each of (N, 3) `points`."""
        t = (np.asarray(self.value.evaluate_grid(points)) - self.lo) / (self.hi - self.lo)
        for s in self.shifts:
            t = t + np.asarray(s.evaluate_grid(points))
        return np.clip(t, 0.0, 1.0).astype(np.float32)

    # ── the base's shape ─────────────────────────────────────────────────────

    def evaluate(self, point):
        return self.base_field.evaluate(point)

    def evaluate_grid(self, points):
        return self.base_field.evaluate_grid(points)

    def gradient(self, point, h: float = 1e-4):
        return self.base_field.gradient(point, h)

    def bounding_box(self):
        return self.base_field.bounding_box()

    def lipschitz(self):
        return self.base_field.lipschitz()

    def scan_bound(self, h):
        return self.base_field.scan_bound(h)

    def max_erosion(self):
        return self.base_field.max_erosion()

    def _eroded_impl(self, distance):
        return self.base_field.eroded(distance)

    def preferred_scene_resolution(self, extent):
        return self.base_field.preferred_scene_resolution(extent)

    def to_patch_cage(self):
        return self.base_field.to_patch_cage()

    # ── GPU ──────────────────────────────────────────────────────────────────

    def to_glsl(self, ctx, point_var="p"):
        return self.base_field.to_glsl(ctx, point_var)

    def to_glsl_sample(self, ctx, point_var="p"):
        ctx.add_custom_helper(TONE_HELPER, _GLSL_TONE)
        base = self.base_field.to_glsl_sample(ctx, "q")
        value = self.value.to_glsl(ctx, "q")
        shifts = "".join(f" + {s.to_glsl(ctx, 'q')}" for s in self.shifts)
        lo = ctx.uniform("float", self.lo)
        scale = ctx.uniform("float", 1.0 / (self.hi - self.lo))
        name = ctx.get_unique_name("color_ramp")
        ctx.add_custom_helper(name, (
            f"FldSample {name}(vec3 q) {{\n"
            f"    FldSample s = {base};\n"
            f"    if (fld_tone_on && s.d < fld_tone_d) {{\n"
            f"        fld_tone_d = s.d;\n"
            f"        fld_tone = clamp(({value} - {lo}) * {scale}{shifts}, 0.0, 1.0);\n"
            f"    }}\n"
            f"    return s;\n"
            f"}}\n"))
        return f"{name}({point_var})"
