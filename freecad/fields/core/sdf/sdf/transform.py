# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import copy

import FreeCAD
import numpy as np
from freecad.fields.core.sdf.affine import Affine
from freecad.fields.core.sdf.sdf_field import SdfField, _GLSL_APPLY_INV_MAT

_GLSL_FLD_SCALE = """
FldSample fld_scale(FldSample s, float k) {
    s.d *= k;
    return s;
}
"""


def local_corners(field):
    """(affine or None, corners): the 8 corners of `field`'s bounding box in the shape's own frame,
    and the map from there to `field`'s frame. Unlike `bounding_box`, the box stays tight on a
    turned shape."""
    affine = None
    while type(field) is SdfTransformField:
        affine = field.affine if affine is None else affine.compose(field.affine)
        field = field.source
    placement = getattr(field, "placement", None)
    if placement is not None:
        own = Affine.from_placement(placement)
        affine = own if affine is None else affine.compose(own)
        field = copy.copy(field)
        field.placement = None
    lo, hi = field.bounding_box()
    return affine, [FreeCAD.Vector(x, y, z) for x in (lo.x, hi.x) for y in (lo.y, hi.y)
                    for z in (lo.z, hi.z)]


def box_corners(field):
    """The 8 corners of `local_corners`, in `field`'s frame."""
    affine, corners = local_corners(field)
    return corners if affine is None else [affine.apply(c) for c in corners]


class SdfTransformField(SdfField):
    """A field moved by an Affine map A: x -> L x + t.

    Value: sigma * S(A^-1 p), sigma = A.min_scale(). Exact for a rigid or uniform map
    (sigma is then the scale); for an uneven map the surface is exact and the distance a
    safe underestimate.
    """

    #: True on the wrapper `sdf_parts.to_world` puts a part's Placement in. `live_csg.lift`
    #: tells it from a transform that belongs to the shape (a primitive's own placement).
    is_part_placement = False

    def __init__(self, source: SdfField, affine):
        super().__init__()
        self.source = source
        self.affine = affine
        self._sigma = affine.min_scale()
        g = self._sigma * affine.inverse_matrix()[:3, :3].T
        self._grad_m = FreeCAD.Matrix(g[0, 0], g[0, 1], g[0, 2], 0.0,
                                      g[1, 0], g[1, 1], g[1, 2], 0.0,
                                      g[2, 0], g[2, 1], g[2, 2], 0.0,
                                      0.0, 0.0, 0.0, 1.0)
        self._inv_matrix32 = affine.inverse_matrix().astype(np.float32)

    def evaluate(self, point: FreeCAD.Vector) -> float:
        return self._sigma * self.source.evaluate(self.affine.apply_inverse(point))

    def evaluate_grid(self, points: np.ndarray) -> np.ndarray:
        local = self.affine.apply_inverse_grid(points)
        return (self._sigma * self.source.evaluate_grid(local)).astype(np.float32)

    def gradient(self, point: FreeCAD.Vector, h: float = 1e-4) -> FreeCAD.Vector:
        # d/dp of sigma * S(A^-1 p) = sigma * L^-T grad S. For a rigid or uniform map that
        # is R grad S (the scale cancels), today's value.
        return self._grad_m.multVec(self.source.gradient(self.affine.apply_inverse(point), h))

    def _glsl_point(self, ctx, point_var):
        ctx.add_custom_helper("apply_inv_mat", _GLSL_APPLY_INV_MAT)
        m = ctx.uniform("mat4", self._inv_matrix32.tolist())
        s = ctx.uniform("float", self._sigma)
        return f"apply_inv_mat({m}, {point_var})", s

    def to_glsl(self, ctx, point_var="p"):
        p, s = self._glsl_point(ctx, point_var)
        return f"(({self.source.to_glsl(ctx, p)}) * {s})"

    def to_glsl_sample(self, ctx, point_var="p"):
        p, s = self._glsl_point(ctx, point_var)
        ctx.add_custom_helper("fld_scale", _GLSL_FLD_SCALE)
        return f"fld_scale({self.source.to_glsl_sample(ctx, p)}, {s})"

    # max_erosion / _eroded_impl / scan_bound: this field's value is sigma * S(A^-1 p), so
    # {value <= -d} is {S(A^-1 p) <= -d / sigma}: the same map applied to the source's own
    # erosion by d / sigma. Exact for the value as defined, so conservative for the true
    # (larger) distance of an uneven map.
    def max_erosion(self) -> float:
        return self._sigma * self.source.max_erosion()

    def _eroded_impl(self, distance: float):
        d = float(distance)
        if d <= 0.0:
            return None
        core = self.source.eroded(d / self._sigma)
        if core is None:
            return None
        return SdfTransformField(core, self.affine)

    def bounding_box(self):
        return self.affine.bounds_of(*self.source.bounding_box())

    def lipschitz(self) -> float:
        return self.source.lipschitz()

    def scan_bound(self, h: float) -> float:
        return self._sigma * self.source.scan_bound(h / self._sigma)

    def changed_region(self, prev):
        """Box (in this field's frame) where this differs from `prev`, `no_region()` if
        nothing does, None if unknown. Answered for the same affine: the source's own
        changed_region, carried through the transform to the parent frame."""
        from freecad.fields.core.sdf.sdf_composer import no_region
        if type(prev) is not SdfTransformField or prev.affine != self.affine:
            return None
        if prev.source is self.source:
            return no_region()
        sub = getattr(self.source, "changed_region", None)
        box = None if sub is None else sub(prev.source)
        if box is None or box[0].x > box[1].x:
            return box
        return self.affine.bounds_of(*box)
