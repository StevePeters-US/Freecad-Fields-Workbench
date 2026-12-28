# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.sdf.sdf.displace

`SdfDisplaceField`: push a part's surface by a spatial value (the Displace node), plus the
combine helpers (`_combine_scalar`, `_combine_grid`, `_glsl_combine_expr`) it uses.

A VALUE moves the surface along the value's frame direction `d`; a VECTOR moves it along all
three frame axes `(u, w, d)`. Only `combine_mode == "Displace"` moves the sample point; the
boolean modes combine the base with the scalar `strength * value - threshold` instead.
"Offset" adds that scalar to the base distance, which moves the surface along its own normal
whatever the noise's direction: grain on a curved side (a barrel stave), where "Displace"
along one fixed direction leaves faces parallel to it untouched.
"""
import math

import FreeCAD
import numpy as np

from freecad.fields.core.sdf.sdf_field import SdfField

NOISE_COMBINE_MODES = ("Displace", "Offset", "Cut", "Intersect", "Union")


def _combine_scalar(a: float, b: float, mode: str, k: float) -> float:
    """Combine base SDF `a` with noise SDF `b` using `mode` and smooth band `k`."""
    if mode == "Cut":
        if k > 0.0:
            h = max(0.0, min(1.0, 0.5 - 0.5 * (a + b) / k))
            return a * (1.0 - h) + (-b) * h + k * h * (1.0 - h)
        return max(a, -b)
    if mode == "Intersect":
        if k > 0.0:
            h = max(0.0, min(1.0, 0.5 - 0.5 * (b - a) / k))
            return b * (1.0 - h) + a * h + k * h * (1.0 - h)
        return max(a, b)
    if mode == "Union":
        if k > 0.0:
            h = max(0.0, min(1.0, 0.5 + 0.5 * (b - a) / k))
            return b * (1.0 - h) + a * h - k * h * (1.0 - h)
        return min(a, b)
    return a + b


def _combine_grid(a: np.ndarray, b: np.ndarray, mode: str, k: float) -> np.ndarray:
    """Vectorized counterpart of `_combine_scalar`."""
    if mode == "Cut":
        if k > 0.0:
            h = np.clip(0.5 - 0.5 * (a + b) / k, 0.0, 1.0)
            return (a * (1.0 - h) + (-b) * h + k * h * (1.0 - h)).astype(np.float32)
        return np.maximum(a, -b).astype(np.float32)
    if mode == "Intersect":
        if k > 0.0:
            h = np.clip(0.5 - 0.5 * (b - a) / k, 0.0, 1.0)
            return (b * (1.0 - h) + a * h + k * h * (1.0 - h)).astype(np.float32)
        return np.maximum(a, b).astype(np.float32)
    if mode == "Union":
        if k > 0.0:
            h = np.clip(0.5 + 0.5 * (b - a) / k, 0.0, 1.0)
            return (b * (1.0 - h) + a * h - k * h * (1.0 - h)).astype(np.float32)
        return np.minimum(a, b).astype(np.float32)
    return (a + b).astype(np.float32)


def _glsl_combine_expr(ctx, a_expr: str, b_expr: str, mode: str, k_expr):
    """Return GLSL expression combining `a_expr` and `b_expr`, registering smooth helpers."""
    from freecad.fields.core.sdf.sdf_composer import (
        _GLSL_SMOOTH_SUBTRACTION, _GLSL_SMOOTH_INTERSECTION, _GLSL_SMOOTH_UNION,
    )
    if mode == "Cut":
        if k_expr is not None:
            ctx.add_custom_helper("smooth_subtraction", _GLSL_SMOOTH_SUBTRACTION)
            return f"smooth_subtraction({a_expr}, {b_expr}, {k_expr})"
        return f"max({a_expr}, -({b_expr}))"
    if mode == "Intersect":
        if k_expr is not None:
            ctx.add_custom_helper("smooth_intersection", _GLSL_SMOOTH_INTERSECTION)
            return f"smooth_intersection({a_expr}, {b_expr}, {k_expr})"
        return f"max({a_expr}, {b_expr})"
    if mode == "Union":
        if k_expr is not None:
            ctx.add_custom_helper("smooth_union", _GLSL_SMOOTH_UNION)
            return f"smooth_union({a_expr}, {b_expr}, {k_expr})"
        return f"min({a_expr}, {b_expr})"
    return f"({a_expr}) + ({b_expr})"


class SdfDisplaceField(SdfField):
    """A base field displaced (or combined) by a VALUE or VECTOR `ValueField`.

    Args:
        base: the `SdfField` to displace.
        value: a 1-component `ValueField` (moves the surface along its frame `d`), or None.
        vector: a 3-component `ValueField` (moves it along `u, w, d`), or None. Wins over
            `value` when both are given. At least one is required.
        strength: scale on the value, dimensionless (the value is already in mm).
        combine_mode: one of `NOISE_COMBINE_MODES`.
        smooth_k: smooth blend radius in mm for the boolean modes (`<= 0` is sharp).
        threshold: bias in mm subtracted from the scalar in the boolean modes.

    Displace: `base(p - strength * (vx*u + vy*w + vz*d))` (a VALUE is `vx = vy = 0`, `vz = v`).
    Offset: `base(p) + strength * v - threshold` (the surface moves inward where that is > 0).
    Cut / Intersect / Union: combine `base(p)` with `strength * v - threshold`, where `v` is the
    VALUE, or the VECTOR's `d` component.
    """

    def __init__(self, base, value=None, vector=None, strength=1.0, combine_mode="Displace",
                 smooth_k=0.0, threshold=0.0):
        super().__init__()
        if value is None and vector is None:
            raise ValueError("SdfDisplaceField: wire a Value or a Vector")
        if vector is not None and vector.components != 3:
            raise ValueError("SdfDisplaceField: vector must be a 3-component value")
        if vector is None and value.components != 1:
            raise ValueError("SdfDisplaceField: value must be a 1-component value")
        if combine_mode not in NOISE_COMBINE_MODES:
            raise ValueError(f"SdfDisplaceField: unknown combine_mode {combine_mode!r}")
        self.base_field = base
        self.source = vector if vector is not None else value
        self.is_vector = vector is not None
        self.strength = float(strength)
        self.combine_mode = combine_mode
        self.smooth_k = max(0.0, float(smooth_k))
        self.threshold = float(threshold)

    # ── CPU ──────────────────────────────────────────────────────────────────

    def _world_disp(self, v):
        """World displacement (x, y, z) of a frame-space value `v` (float or 3-tuple)."""
        _c, u, w, d = self.source.frame()
        vx, vy, vz = v if self.is_vector else (0.0, 0.0, v)
        s = self.strength
        return (s * (vx * u.x + vy * w.x + vz * d.x),
                s * (vx * u.y + vy * w.y + vz * d.y),
                s * (vx * u.z + vy * w.z + vz * d.z))

    def evaluate(self, point):
        v = self.source.evaluate(point)
        if self.combine_mode == "Displace":
            dx, dy, dz = self._world_disp(v)
            return float(self.base_field.evaluate(FreeCAD.Vector(point.x - dx, point.y - dy, point.z - dz)))
        scalar = v[2] if self.is_vector else v
        return float(_combine_scalar(self.base_field.evaluate(point),
                                     self.strength * float(scalar) - self.threshold,
                                     self.combine_mode, self.smooth_k))

    def evaluate_grid(self, points):
        pts = np.asarray(points, dtype=np.float32)
        v = np.asarray(self.source.evaluate_grid(pts), dtype=np.float32)
        if self.combine_mode == "Displace":
            _c, u, w, d = self.source.frame()
            axes = [d] if not self.is_vector else [u, w, d]
            cols = [v[:, None]] if not self.is_vector else [v[:, 0:1], v[:, 1:2], v[:, 2:3]]
            disp = np.zeros_like(pts)
            for col, a in zip(cols, axes):
                disp += col * np.array([a.x, a.y, a.z], dtype=np.float32)
            disp *= np.float32(self.strength)
            return np.asarray(self.base_field.evaluate_grid(pts - disp), dtype=np.float32)
        scalar = v[:, 2] if self.is_vector else v
        b = np.float32(self.strength) * scalar - np.float32(self.threshold)
        a = np.asarray(self.base_field.evaluate_grid(pts), dtype=np.float32)
        return _combine_grid(a, b, self.combine_mode, self.smooth_k)

    def bounding_box(self):
        bb_min, bb_max = self.base_field.bounding_box()
        if self.combine_mode in ("Cut", "Intersect"):
            return (bb_min, bb_max)
        reach = abs(self.strength) * self.source.peak()
        if self.is_vector:
            _c, u, w, d = self.source.frame()
            r = FreeCAD.Vector(*(reach * (abs(getattr(u, a)) + abs(getattr(w, a)) + abs(getattr(d, a)))
                                 for a in "xyz"))
        else:
            r = FreeCAD.Vector(reach, reach, reach)
        return (bb_min - r, bb_max + r)

    def lipschitz(self):
        base = self.base_field.lipschitz()
        s = abs(self.strength) * self.source.slope()
        if self.is_vector:
            s *= math.sqrt(3.0)      # three components, each bounded by `slope`
        if self.combine_mode == "Displace":
            return base * (1.0 + s)
        if self.combine_mode == "Offset":
            return base + s           # a sum's slope is at most the sum of the slopes
        return max(base, s)

    def scan_bound(self, h):
        """Displace is f(p) = base(p - d(p)), so |f(c) - f(t)| <= the base's bound over
        |c - t| + |d(c) - d(t)|. The displacement moves a point at most `A` (so two
        points differ by at most 2A) and by at most slope * h; the shell thickens by the
        amplitude, not by the Lipschitz inflation `lipschitz()` carries."""
        if self.combine_mode != "Displace":
            return super().scan_bound(h)
        amp = abs(self.strength) * self.source.peak()
        slope = abs(self.strength) * self.source.slope()
        if self.is_vector:
            amp *= math.sqrt(3.0)
            slope *= math.sqrt(3.0)
        return self.base_field.scan_bound(h + min(2.0 * amp, slope * h))

    def to_patch_cage(self):
        return self.base_field.to_patch_cage()

    # ── GPU ──────────────────────────────────────────────────────────────────

    def to_glsl_sample(self, ctx, point_var="p"):
        """The displaced distance, carrying the base field's surface id (the surface id is stamped at the registry)."""
        base = self.base_field.to_glsl_sample(ctx, point_var)
        return f"FldSample({self.to_glsl(ctx, point_var)}, ({base}).id)"

    def to_glsl(self, ctx, point_var="p"):
        _c, u, w, d = self.source.frame()
        vec = lambda a: ctx.uniform("vec3", (a.x, a.y, a.z))
        s_u = ctx.uniform("float", self.strength)
        v_expr = self.source.to_glsl(ctx, point_var)
        if self.combine_mode == "Displace":
            base_at = self.base_field.to_glsl(ctx, "dz_pp")
            if self.is_vector:
                name = f"fld_dz_vec_{abs(hash(base_at)) & 0xFFFFFF:06x}"
                ctx.add_custom_helper(name, (
                    f"float {name}(vec3 dz_q, vec3 dz_v, vec3 dz_u, vec3 dz_w, vec3 dz_d, float dz_s) {{\n"
                    f"    vec3 dz_pp = dz_q - dz_s * (dz_v.x * dz_u + dz_v.y * dz_w + dz_v.z * dz_d);\n"
                    f"    return {base_at};\n"
                    f"}}"))
                return f"{name}({point_var}, {v_expr}, {vec(u)}, {vec(w)}, {vec(d)}, {s_u})"
            name = f"fld_dz_val_{abs(hash(base_at)) & 0xFFFFFF:06x}"
            ctx.add_custom_helper(name, (
                f"float {name}(vec3 dz_q, float dz_v, vec3 dz_d, float dz_s) {{\n"
                f"    vec3 dz_pp = dz_q - dz_s * dz_v * dz_d;\n"
                f"    return {base_at};\n"
                f"}}"))
            return f"{name}({point_var}, {v_expr}, {vec(d)}, {s_u})"
        mode = self.combine_mode
        th_u = ctx.uniform("float", self.threshold)
        use_smooth = self.smooth_k > 0.0
        k_u = ctx.uniform("float", self.smooth_k) if use_smooth else None
        base_at = self.base_field.to_glsl(ctx, "dz_q")
        body = _glsl_combine_expr(ctx, "dz_a", "dz_b", mode, "dz_k" if use_smooth else None)
        name = f"fld_dz_cmb_{abs(hash((base_at, mode, use_smooth, self.is_vector))) & 0xFFFFFF:06x}"
        vtype = "vec3" if self.is_vector else "float"
        scalar = "dz_v.z" if self.is_vector else "dz_v"
        k_decl = ", float dz_k" if use_smooth else ""
        k_call = f", {k_u}" if use_smooth else ""
        ctx.add_custom_helper(name, (
            f"float {name}(vec3 dz_q, {vtype} dz_v, float dz_s, float dz_th{k_decl}) {{\n"
            f"    float dz_a = {base_at};\n"
            f"    float dz_b = dz_s * {scalar} - dz_th;\n"
            f"    return {body};\n"
            f"}}"))
        return f"{name}({point_var}, {v_expr}, {s_u}, {th_u}{k_call})"
