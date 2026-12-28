# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/sdf/sdf/sculpt_brush.py

A sculpt brush: a shape in a unit box, plus its parameters. The built-in brushes stamp from
their formula (`shape`); one made from another shape (`SculptBrush.from_field`) from a voxel
grid of it.
"""
import numpy as np
import FreeCAD
from freecad.fields.core.sdf.sdf import brush_shapes
from freecad.fields.core.sdf.sdf_field import SdfField, _GLSL_APPLY_INV_MAT, _transform_grid
from freecad.fields.core.sdf.sdf.voxel_field import SdfVoxelField


class SdfStampField(SdfField):
    """The stamp of a built-in brush: its formula in a box `width` wide at `placement`, eroded by
    `erode`."""

    def __init__(self, shape, placement, width, erode):
        super().__init__()
        self.shape, self.placement, self.width, self.erode = shape, placement, width, erode

    def evaluate_grid(self, points):
        local = _transform_grid(np.asarray(points, dtype=np.float64), self.placement, inverse=True)
        return (brush_shapes.distance(self.shape, local / self.width) * self.width
                + self.erode).astype(np.float32)

    def evaluate(self, point):
        return float(self.evaluate_grid(np.array([[point.x, point.y, point.z]]))[0])

    def bounding_box(self):
        r = max(brush_shapes.circumradius(self.shape) * self.width - self.erode, 0.0)
        c, r = self.placement.Base, FreeCAD.Vector(r, r, r)
        return c - r, c + r

    def to_glsl(self, ctx, point_var="p"):
        ctx.add_custom_helper("apply_inv_mat", _GLSL_APPLY_INV_MAT)
        fn = brush_shapes.add_glsl(ctx, self.shape)
        m = ctx.uniform("mat4", self._compute_inv_matrix(self.placement).tolist())
        width, erode = ctx.uniform("float", self.width), ctx.uniform("float", self.erode)
        return f"({fn}(apply_inv_mat({m}, {point_var}) / {width}) * {width} + {erode})"


class SculptBrush:
    """Normalized brush stamp. `grid` spans [-0.5, 0.5]^3 in brush space; `shape` names the
    formula of a built-in brush (brush_shapes.BUILTIN_SHAPES), None for one that is only voxels."""

    def __init__(self, name, grid, strength=1.0, falloff=1.0, spacing=0.35,
                 follow=False, jitter=0.0, carve=False, shape=None, depth=None, loft=None):
        self.shape = shape if shape in brush_shapes.BUILTIN_SHAPES else None
        # The marks of a stroke are one body, swept along it; None: what suits the shape.
        self.loft = self.shape in brush_shapes.LOFTED if loft is None else bool(loft) and self.exact
        self.follow = bool(follow)      # +Z along the surface normal, +X along the stroke
        self.jitter = float(jitter)     # 0..1, random turn about the normal and random size
        self.carve = bool(carve)        # the mode the brush panel switches to on choosing it
        self.name = str(name)
        self.grid = grid                # SdfVoxelField, size == (1,1,1)
        self.strength = float(strength) # 0..1, erodes the stamp shape by (1 - strength) * size * radius
        self.falloff = float(falloff)   # 0.1..4.0, dab smooth-union width via dab_smooth_k
        self.spacing = float(spacing)   # dab spacing as a fraction of radius
        self.depth = None if depth is None else float(depth)    # fraction of radius; None: its middle's
        self._reach = {}

    @property
    def exact(self):
        """True for a brush stamped from a formula, False for one that is voxels."""
        return self.shape is not None

    def reach(self, direction):
        """How far the shape goes from the box's middle along unit `direction` (brush space), in
        box widths. A grid point p by the surface has a surface point within its distance d(p), so
        the largest p . direction - d(p) is it. Far from the surface a drawn shape's distances are
        only rough, so those points are left out."""
        n = tuple(round(float(c), 4) for c in direction)
        if n not in self._reach:
            if len(self._reach) > 64:
                self._reach.clear()
            axes = [np.linspace(-0.5, 0.5, r, dtype=np.float32) for r in self.grid.resolution]
            along = (axes[0][:, None, None] * n[0] + axes[1][None, :, None] * n[1]
                     + axes[2][None, None, :] * n[2])
            near = np.abs(self.grid.data) <= 0.75 / min(self.grid.resolution)
            self._reach[n] = float((along - self.grid.data)[near].max()) if near.any() else 0.0
        return self._reach[n]

    def depths(self, radius, size=0.5, strength=1.0, carve=False, out=(0.0, 0.0, 1.0)):
        """(how deep a dab goes with its middle on the surface, how deep one goes that is wholly past
        it), mm. The first is negative when the brush stands clear of the surface then. `out` is the
        surface's normal in brush space."""
        width, erode = _stamp_scale(radius, size, strength)
        up, down = (self.reach([s * c for c in out]) * width - erode for s in (1.0, -1.0))
        return (down if carve else up), max(up + down, 0.0)

    def dab_place(self, centre, radius, rotation=None, size=0.5, strength=1.0,
                  depth=None, normal=None, carve=False):
        """(middle, width of the box, erosion) of a dab at the surface point `centre`, mm.

        `depth` (mm; needs the surface's outward unit `normal`): the brush keeps its shape and is
        moved along the normal until it stands that far out of the surface, or with `carve`
        goes that far in, at most until all of it is past the surface. None leaves its middle
        on the surface.
        """
        width, erode = _stamp_scale(radius, size, strength)
        if depth is None or normal is None:
            return centre, width, erode
        out = FreeCAD.Vector(*(float(c) for c in normal))
        inside = rotation.inverted().multVec(out) if rotation is not None else out
        own, most = self.depths(radius, size, strength, carve, tuple(inside))
        step = min(max(float(depth), 0.0), most) - own
        return centre + out * (-step if carve else step), width, erode

    @classmethod
    def from_field(cls, field, name, resolution=32):
        """Discretize any SdfField into a unit-box brush.

        The field's own bounding box is mapped onto the unit box, and distances are
        divided by the box's longest side so the stamp scales linearly with Radius.
        """
        bb_min, bb_max = field.bounding_box()
        centre = (bb_min + bb_max) * 0.5
        extent = bb_max - bb_min
        longest = max(extent.x, extent.y, extent.z, 1e-6)
        pl = FreeCAD.Placement(centre, FreeCAD.Rotation())
        raw = SdfVoxelField.from_field(
            field, size=(longest, longest, longest),
            resolution=(resolution,) * 3, placement=pl)
        unit = SdfVoxelField(size=(1.0, 1.0, 1.0), resolution=raw.resolution,
                             data=(raw.data / longest).astype(np.float32))
        return cls(name, unit)

    def stamp_field(self, centre, radius, rotation=None, size=0.5, strength=1.0,
                    depth=None, normal=None, carve=False):
        """This brush placed in the world: an SdfStampField (a built-in) or an SdfVoxelField.

        `size` scales the stamp: its box is 4 * radius * size wide, so the default 0.5 is
        2 * radius (the built-in Sphere deposits a sphere of radius size * radius).
        `strength` (clamped to 0..1) erodes the shape by (1 - strength) * size * radius;
        1.0 stamps the whole shape.

        `depth`, `normal` and `carve`: see `dab_place`.
        """
        centre, width, erode = self.dab_place(centre, radius, rotation, size, strength, depth, normal, carve)
        placement = FreeCAD.Placement(centre, rotation or FreeCAD.Rotation())
        if self.shape is not None:
            return SdfStampField(self.shape, placement, width, erode)
        return SdfVoxelField(
            size=(width,) * 3,
            resolution=self.grid.resolution,
            data=(self.grid.data * width + erode).astype(np.float32),
            interpolation=self.grid.interpolation,
            placement=placement)


def _stamp_scale(radius, size, strength):
    """(width of the stamp's box, how much the shape is eroded), mm."""
    s = min(max(float(strength), 0.0), 1.0)
    return 4.0 * float(radius) * float(size), (1.0 - s) * float(size) * float(radius)


FALLOFF_MIN, FALLOFF_MAX = 0.1, 4.0


def dab_smooth_k(radius, size, falloff, depth=None):
    """Smooth-union width of one dab: 0 at the hardest falloff (FALLOFF_MIN), rising
    linearly to size * radius / 2 at the softest (FALLOFF_MAX), or to half a smaller `depth`:
    a wider blend would pile a shallow stroke up."""
    f = min(max(float(falloff), FALLOFF_MIN), FALLOFF_MAX)
    height = float(size) * float(radius)
    if depth is not None:
        height = min(height, float(depth))
    return 0.5 * height * (f - FALLOFF_MIN) / (FALLOFF_MAX - FALLOFF_MIN)


def dab_profile(brush, size, strength, falloff, n=48):
    """Return list of n floats h(x) over linspace(0, 1, n).

    Places the stamp at origin with radius 1.0, composes with half-space z <= 0
    using the smooth union from _smooth_union_np, and scans 256 steps along z in [0, 1]
    for the highest z where the composed value is <= 0.
    """
    from freecad.fields.core.sdf.sdf_composer import _smooth_union_np
    stamp = brush.stamp_field(FreeCAD.Vector(0, 0, 0), 1.0, size=size, strength=strength,
                              depth=brush.depth, normal=(0.0, 0.0, 1.0))
    k = dab_smooth_k(1.0, size, falloff, brush.depth)

    xs = np.linspace(0.0, 1.0, int(n))
    z_steps = 256
    zs = np.linspace(0.0, 1.0, z_steps)

    # For each x, evaluate along z at (x, 0, z)
    # Vectorized: create grid of (n * z_steps, 3) points
    x_mesh, z_mesh = np.meshgrid(xs, zs, indexing="ij")
    pts = np.column_stack((x_mesh.ravel(), np.zeros(x_mesh.size, dtype=np.float64), z_mesh.ravel()))

    stamp_vals = stamp.evaluate_grid(pts).reshape((int(n), z_steps))
    # half-space z <= 0 has sdf value z (distance to plane z=0, >0 for z>0)
    # Note: in stamp_local for operation="add", existing solid was sub and stamp was other.
    # When sub is half-space z <= 0, sub distance at (x, 0, z) for z >= 0 is z.
    sub_vals = z_mesh
    if k > 0.0:
        composed = _smooth_union_np(sub_vals, stamp_vals, k)
    else:
        composed = np.minimum(sub_vals, stamp_vals)

    res = []
    for i in range(int(n)):
        inside = np.where(composed[i] <= 0.0)[0]
        if len(inside) > 0:
            res.append(float(zs[inside[-1]]))
        else:
            res.append(0.0)
    return res


