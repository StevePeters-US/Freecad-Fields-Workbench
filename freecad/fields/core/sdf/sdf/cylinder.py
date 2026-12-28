# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import math

import FreeCAD
import numpy as np

from freecad.fields.core import fld_logger
from freecad.fields.core.sdf import sdf_edge_blend as eb
from freecad.fields.core.sdf.sdf_field import SdfField, _GLSL_APPLY_INV_MAT

_GLSL_SDF_CYLINDER = """
float sdf_cylinder(vec3 p, vec3 base_center, vec3 axis, float radius, float height) {
    vec3 pa = p - base_center;
    float h = dot(pa, axis);
    vec3 radial = pa - axis * h;
    float d_radial = length(radial) - radius;
    float h_center = h - height * 0.5;
    float d_axial = abs(h_center) - abs(height) * 0.5;
    float d_r_pos = max(d_radial, 0.0);
    float d_a_pos = max(d_axial, 0.0);
    return sqrt(d_r_pos * d_r_pos + d_a_pos * d_a_pos) + min(max(d_radial, d_axial), 0.0);
}
"""

# bl = [top fillet, top bevel, bottom fillet, bottom bevel]; 0 = none. Every term is folded
# in whatever its size (a 0 term never exceeds the sharp cylinder), so sizes are uniforms.
_GLSL_SDF_CYLINDER_BLEND = """
float sdf_cylinder_blend(vec3 p, vec3 base_center, vec3 axis, float radius, float height, float bl[4]) {
    float r = sdf_cylinder(p, base_center, axis, radius, height);
    vec3 pa = p - base_center;
    float h = dot(pa, axis);
    float d_radial = length(pa - axis * h) - radius;
    float d_top = h - max(height, 0.0);
    float d_bot = min(height, 0.0) - h;
    r = max(r, fld_blend_corner2(d_radial, d_top, bl[0]));
    r = max(r, fld_blend_bevel2(d_radial, d_top, bl[1]));
    r = max(r, fld_blend_corner2(d_radial, d_bot, bl[2]));
    r = max(r, fld_blend_bevel2(d_radial, d_bot, bl[3]));
    return r;
}
"""

CYLINDER_EDGE_NAMES = ("Side/Top", "Side/Bottom")
_EDGE_SEGMENTS = 64     # polyline segments per cap circle (65 points, last == first)


class SdfCylinderField(SdfField):
    """A finite cylinder exact SDF.

    `blends` is a Primitive node's `edge_blends` list (`sdf_edge_blend`): a fillet or a
    bevel on either cap edge in CYLINDER_EDGE_NAMES.
    """
    def __init__(self, base_center: FreeCAD.Vector, axis: FreeCAD.Vector, radius: float,
                 height: float, placement: FreeCAD.Placement = None, blends=None):
        super().__init__()
        self.base_center = base_center
        self.axis = FreeCAD.Vector(axis)
        self.axis.normalize()
        self.radius = radius
        self.height = height
        self.placement = placement
        self.inv_matrix = self._compute_inv_matrix(self.placement)
        # The edge list is only needed to check entries: a shape without blends skips it
        # (a gizmo hover builds the field per call; measured).
        self.blends = eb.parse_edge_blends(blends, self.blend_edges()) if blends else {}

    def _radial_basis(self):
        """Two unit vectors perpendicular to the axis and to each other."""
        v = self.axis
        ref = FreeCAD.Vector(1, 0, 0) if abs(v.x) < 0.9 else FreeCAD.Vector(0, 1, 0)
        u = v.cross(ref).normalize()
        w = v.cross(u).normalize()
        return u, w

    def blend_edges(self):
        u, w = self._radial_basis()
        r = self.radius
        max_size = min(abs(r), abs(self.height) * 0.5)
        out = []
        for name, h_cap, s in (("Side/Top", max(self.height, 0.0), 1.0),
                               ("Side/Bottom", min(self.height, 0.0), -1.0)):
            centre = self.base_center + self.axis * h_cap
            pts = []
            for n in range(_EDGE_SEGMENTS + 1):
                t = 2.0 * math.pi * (n % _EDGE_SEGMENTS) / _EDGE_SEGMENTS
                p = centre + u * (r * math.cos(t)) + w * (r * math.sin(t))
                pts.append((p.x, p.y, p.z))
            hp = centre + u * r
            hd = (u + self.axis * s) * (1.0 / math.sqrt(2.0))
            out.append(eb.EdgeInfo(name, tuple(name.split("/")), tuple(pts), max_size,
                                   (hp.x, hp.y, hp.z), (hd.x, hd.y, hd.z)))
        return out

    def _blend_values(self):
        """[top fillet, top bevel, bottom fillet, bottom bevel]; 0 means none."""
        bl = [0.0, 0.0, 0.0, 0.0]
        for name, (kind, size) in self.blends.items():
            base = 0 if name == "Side/Top" else 2
            bl[base + (0 if kind == eb.FILLET else 1)] = size
        return bl

    def evaluate(self, point: FreeCAD.Vector) -> float:
        if self.blends:
            pts = np.array([[point.x, point.y, point.z]], dtype=np.float64)
            return float(self.evaluate_grid(pts)[0])
        local_pt = self._to_local_point(point)

        pa = local_pt - self.base_center
        h = pa.dot(self.axis)
        radial_vec = pa - self.axis * h
        d_radial = radial_vec.Length - self.radius
        h_center = h - (self.height / 2.0)
        d_axial = abs(h_center) - (abs(self.height) / 2.0)
        out_dist = FreeCAD.Vector(max(d_radial, 0.0), max(d_axial, 0.0), 0).Length
        in_dist = min(max(d_radial, d_axial), 0.0)
        return out_dist + in_dist

    def evaluate_grid(self, points: np.ndarray) -> np.ndarray:
        """Vectorized cylinder SDF over (N, 3) points."""
        local_pts = np.asarray(self._to_local_grid(points), dtype=np.float64)

        c = np.array([self.base_center.x, self.base_center.y, self.base_center.z])
        ax = np.array([self.axis.x, self.axis.y, self.axis.z])

        pa = local_pts - c                          # (N, 3) vectors from base center
        h = pa @ ax                                 # (N,) projection along axis
        radial = pa - np.outer(h, ax)              # (N, 3) radial component
        d_radial = np.linalg.norm(radial, axis=1) - self.radius  # (N,)

        h_center = h - self.height / 2.0
        d_axial = np.abs(h_center) - np.abs(self.height) / 2.0            # (N,)

        d_r_pos = np.maximum(d_radial, 0.0)
        d_a_pos = np.maximum(d_axial, 0.0)
        out_dist = np.sqrt(d_r_pos**2 + d_a_pos**2)
        in_dist = np.minimum(np.maximum(d_radial, d_axial), 0.0)
        res = out_dist + in_dist
        if self.blends:
            fr_t, bc_t, fr_b, bc_b = self._blend_values()
            d_top = h - max(self.height, 0.0)
            d_bot = min(self.height, 0.0) - h
            if fr_t > 0.0:
                res = np.maximum(res, eb.corner2(d_radial, d_top, fr_t))
            if bc_t > 0.0:
                res = np.maximum(res, eb.bevel2(d_radial, d_top, bc_t))
            if fr_b > 0.0:
                res = np.maximum(res, eb.corner2(d_radial, d_bot, fr_b))
            if bc_b > 0.0:
                res = np.maximum(res, eb.bevel2(d_radial, d_bot, bc_b))
        return res.astype(np.float32)

    def to_glsl(self, ctx, point_var="p"):
        ctx.add_custom_helper("sdf_cylinder", _GLSL_SDF_CYLINDER)
        c = ctx.uniform("vec3", (self.base_center.x, self.base_center.y, self.base_center.z))
        ax = ctx.uniform("vec3", (self.axis.x, self.axis.y, self.axis.z))
        r  = ctx.uniform("float", self.radius)
        h  = ctx.uniform("float", self.height)
        p = point_var
        if self.inv_matrix is not None:
            ctx.add_custom_helper("apply_inv_mat", _GLSL_APPLY_INV_MAT)
            m = ctx.uniform("mat4", self.inv_matrix.tolist())
            p = f"apply_inv_mat({m}, {point_var})"
        if not self.blends:
            return f"sdf_cylinder({p}, {c}, {ax}, {r}, {h})"
        ctx.add_custom_helper("fld_blend_helpers", eb.GLSL_BLEND_HELPERS)
        ctx.add_custom_helper("sdf_cylinder_blend", _GLSL_SDF_CYLINDER_BLEND)
        bl = ctx.uniform("float[4]", self._blend_values())
        return f"sdf_cylinder_blend({p}, {c}, {ax}, {r}, {h}, {bl})"

    def max_erosion(self) -> float:
        return min(self.radius, abs(self.height) * 0.5)

    def _eroded_impl(self, distance: float):
        d = float(distance)
        if d <= 0.0 or d > self.max_erosion():
            return None
        # Both end caps move inward along the axis, so the base slides by +d and
        # the height loses 2d. A negative height runs the other way down the axis.
        sign = 1.0 if self.height >= 0.0 else -1.0
        return SdfCylinderField(self.base_center + self.axis * (d * sign),
                                FreeCAD.Vector(self.axis),
                                self.radius - d,
                                self.height - 2.0 * d * sign,
                                self.placement,
                                blends=eb.blend_entries(eb.eroded_blends(self.blends, d)))

    def to_patch_cage(self):
        from freecad.fields.core.sdf.sdf.cage import SdfCageField
        if self.blends:
            # The cage has no blends yet; convert the sharp cylinder.
            fld_logger.warn(
                f"Convert to cage: the cylinder's {len(self.blends)} edge blend(s) are "
                "dropped; the cage follows the sharp cylinder.")
            sharp = SdfCylinderField(self.base_center, FreeCAD.Vector(self.axis),
                                     self.radius, self.height, self.placement)
            return SdfCageField.from_cylinder(sharp)
        return SdfCageField.from_cylinder(self)

    # to_deform_cage() is inherited from SdfField (derived from to_patch_cage()).

    def bounding_box(self):
        # Tight AABB from the local corners of the cylinder's bounding box. The cylinder
        # extends along self.axis from 0 to height (relative to base_center).
        r = self.radius
        v = self.axis
        u, w = self._radial_basis()

        p0 = self.base_center
        p1 = self.base_center + v * self.height

        corners_local = []
        for p in (p0, p1):
            for su in (-1, 1):
                for sw in (-1, 1):
                    corners_local.append(p + u * (su * r) + w * (sw * r))

        return self._bbox_from_local_corners(corners_local)
