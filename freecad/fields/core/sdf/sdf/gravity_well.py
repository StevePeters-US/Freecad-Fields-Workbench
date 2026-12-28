# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import FreeCAD
from freecad.fields.core.sdf.sdf_field import SdfField
import numpy as np


class SdfGravityWellField(SdfField):
    """Radial pull (strength > 0) or push (strength < 0) of a source field about `center`.

    The effect fades linearly to nothing at `radius`. The query point is warped by the
    inverse map, so it moves the opposite way to the solid:

        t = clamp(1 - r / radius, 0, 1)        r = |p - center|
        p_source = center + (p - center) * (1 + strength * t)

    Along a ray from `center` that is g(r) = r (1 + k - k r / radius) for r <= radius,
    with g'(r) = 1 + k - 2 k r / radius running linearly from 1 + k to 1 - k, and the
    tangential stretch 1 + k t. Both are at most 1 + |k| in size (the Lipschitz bound,
    for any k). g is one-to-one only while g' >= 0, that is |k| <= 1: beyond it the warp
    folds and the solid repeats. `radius` must be > 0.
    """

    def __init__(self, source: SdfField, center=(0.0, 0.0, 0.0), radius: float = 50.0,
                 strength: float = 0.5):
        super().__init__()
        self.source = source
        self.center = (float(center[0]), float(center[1]), float(center[2]))
        self.radius = float(radius)
        self.strength = float(strength)

    def bounding_box(self):
        """The source box grown by radius * |strength| on every side.

        |p_source - p| = |strength| * r * t <= radius * |strength|, so a point of the
        deformed solid is at most that far from the source solid.
        """
        bb_min, bb_max = self.source.bounding_box()
        margin = self.radius * abs(self.strength)
        grow = FreeCAD.Vector(margin, margin, margin)
        return bb_min - grow, bb_max + grow

    def lipschitz(self) -> float:
        return self.source.lipschitz() * (1.0 + abs(self.strength))

    def evaluate(self, point: FreeCAD.Vector) -> float:
        cx, cy, cz = self.center
        dx, dy, dz = point.x - cx, point.y - cy, point.z - cz
        r = (dx * dx + dy * dy + dz * dz) ** 0.5
        scale = 1.0 + self.strength * max(0.0, min(1.0, 1.0 - r / self.radius))
        return self.source.evaluate(
            FreeCAD.Vector(cx + dx * scale, cy + dy * scale, cz + dz * scale))

    def evaluate_grid(self, points: np.ndarray) -> np.ndarray:
        center = np.array(self.center)
        d = points[:, :3] - center
        r = np.linalg.norm(d, axis=1)
        scale = 1.0 + self.strength * np.clip(1.0 - r / self.radius, 0.0, 1.0)
        warped = (center + d * scale[:, None]).astype(points.dtype)
        return self.source.evaluate_grid(warped).astype(np.float32)

    def _deformed_var(self, ctx, point_var="p") -> str:
        center_u = ctx.uniform("vec3", list(self.center))
        radius_u = ctx.uniform("float", self.radius)
        strength_u = ctx.uniform("float", self.strength)
        ctx.add_custom_helper("gravity_well", _GLSL_GRAVITY_WELL)
        return f"gravity_well({point_var}, {center_u}, {radius_u}, {strength_u})"

    def to_glsl(self, ctx, point_var="p"):
        deformed = self._deformed_var(ctx, point_var)
        body = self.source.to_glsl(ctx, "p")
        fn = ctx.get_unique_name("fld_gravity_well_eval")
        ctx.add_custom_helper(fn, f"float {fn}(vec3 p) {{\n    return {body};\n}}")
        return f"{fn}({deformed})"

    def to_glsl_sample(self, ctx, point_var="p"):
        deformed = self._deformed_var(ctx, point_var)
        body = self.source.to_glsl_sample(ctx, "p")
        fn = ctx.get_unique_name("fld_gravity_well_sample")
        ctx.add_custom_helper(fn, f"FldSample {fn}(vec3 p) {{\n    return {body};\n}}")
        return f"{fn}({deformed})"


_GLSL_GRAVITY_WELL = """
vec3 gravity_well(vec3 p, vec3 center, float radius, float strength) {
    vec3 d = p - center;
    float t = clamp(1.0 - length(d) / radius, 0.0, 1.0);
    float scale = 1.0 + strength * t;
    return center + d * scale;
}
"""
