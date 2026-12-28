# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import math

import FreeCAD
import numpy as np

from freecad.fields.core import fld_logger
from freecad.fields.core.sdf import sdf_edge_blend as eb
from freecad.fields.core.sdf.sdf_field import SdfField, _GLSL_APPLY_INV_MAT

_INV_SQRT2 = 1.0 / math.sqrt(2.0)

_GLSL_SDF_BOX = """
float sdf_box(vec3 p, vec3 center, vec3 half_size) {
    vec3 d = abs(p - center) - half_size;
    return length(max(d, 0.0)) + min(max(d.x, max(d.y, d.z)), 0.0);
}
"""

_AXES = "XYZ"
_COMP = "xyz"


def _side(s):
    return "+" if s > 0 else "-"


# One row per edge: (name, i, si, j, sj, k). The edge joins face (axis i, side si) and
# face (axis j, side sj), i < j, and runs along axis k. The name is the two face names in
# axis order, e.g. "X+/Y-": it depends only on which faces meet, so a resize keeps it.
_BOX_EDGES = tuple(
    (f"{_AXES[i]}{_side(si)}/{_AXES[j]}{_side(sj)}", i, si, j, sj, 3 - i - j)
    for (i, j) in ((0, 1), (0, 2), (1, 2))
    for si in (1, -1)
    for sj in (1, -1))
BOX_EDGE_NAMES = tuple(row[0] for row in _BOX_EDGES)
_EDGE_INDEX = {row[0]: n for n, row in enumerate(_BOX_EDGES)}

# One row per corner: ((sx, sy, sz), (indices of the three edges meeting there)).
_BOX_VERTICES = tuple(
    ((sx, sy, sz),
     (_EDGE_INDEX[f"X{_side(sx)}/Y{_side(sy)}"],
      _EDGE_INDEX[f"X{_side(sx)}/Z{_side(sz)}"],
      _EDGE_INDEX[f"Y{_side(sy)}/Z{_side(sz)}"]))
    for sx in (1, -1) for sy in (1, -1) for sz in (1, -1))


def _face_glsl(axis, side):
    """GLSL for the one-sided distance to face (axis, side), from `q` and `h` in scope."""
    c = _COMP[axis]
    return f"(q.{c} - h.{c})" if side > 0 else f"(-q.{c} - h.{c})"


def _build_glsl_box_blend():
    """`sdf_box_blend`, generated from the same tables the CPU path loops over."""
    lines = ["float sdf_box_blend(vec3 p, vec3 c, vec3 h, float fr[12], float bc[12], float vr[8]) {",
             "    vec3 q = p - c;",
             "    vec3 d = abs(q) - h;",
             "    float r = length(max(d, 0.0)) + min(max(d.x, max(d.y, d.z)), 0.0);"]
    for n, (_name, i, si, j, sj, k) in enumerate(_BOX_EDGES):
        a, b = _face_glsl(i, si), _face_glsl(j, sj)
        lines.append(f"    r = max(r, fld_blend_extrude(fld_blend_corner2({a}, {b}, fr[{n}]), d.{_COMP[k]}));")
        lines.append(f"    r = max(r, fld_blend_bevel2({a}, {b}, bc[{n}]));")
    for v, ((sx, sy, sz), _edges) in enumerate(_BOX_VERTICES):
        lines.append(f"    r = max(r, fld_blend_corner3({_face_glsl(0, sx)}, {_face_glsl(1, sy)}, "
                     f"{_face_glsl(2, sz)}, vr[{v}]));")
    lines += ["    return r;", "}"]
    return "\n" + "\n".join(lines) + "\n"


_GLSL_SDF_BOX_BLEND = _build_glsl_box_blend()


class SdfBoxField(SdfField):
    """An axis-aligned box SDF, optionally placed arbitrarily in space.

    `blends` is a Primitive node's `edge_blends` list (`sdf_edge_blend`): a fillet or a
    bevel on any of the 12 edges in BOX_EDGE_NAMES.
    """
    def __init__(self, center: FreeCAD.Vector, size: FreeCAD.Vector,
                 placement: FreeCAD.Placement = None, blends=None):
        self.center = center
        self.half_size = FreeCAD.Vector(abs(size.x)/2, abs(size.y)/2, abs(size.z)/2)
        self.placement = placement
        self.inv_matrix = self._compute_inv_matrix(self.placement)
        # The edge list is only needed to check entries: a shape without blends skips it
        # (a gizmo hover builds the field per call; measured).
        self.blends = eb.parse_edge_blends(blends, self.blend_edges()) if blends else {}

    def blend_edges(self):
        c, h = self.center, self.half_size
        cv = (c.x, c.y, c.z)
        hv = (h.x, h.y, h.z)
        out = []
        for name, i, si, j, sj, k in _BOX_EDGES:
            ends = []
            for sk in (-1, 1):
                p = list(cv)
                p[i] += si * hv[i]
                p[j] += sj * hv[j]
                p[k] += sk * hv[k]
                ends.append(tuple(p))
            mid = list(cv)
            mid[i] += si * hv[i]
            mid[j] += sj * hv[j]
            hdir = [0.0, 0.0, 0.0]
            hdir[i] = si * _INV_SQRT2
            hdir[j] = sj * _INV_SQRT2
            out.append(eb.EdgeInfo(name, tuple(name.split("/")), tuple(ends),
                                   min(hv[i], hv[j]), tuple(mid), tuple(hdir)))
        return out

    def _blend_arrays(self):
        """(fr[12], bc[12], vr[8]): fillet radius and bevel leg per edge, sphere radius per
        corner; 0 means none. A corner gets a sphere only when its three edges are fillets
        of one radius (mixed corners)."""
        fr = [0.0] * 12
        bc = [0.0] * 12
        for name, (kind, size) in self.blends.items():
            n = _EDGE_INDEX[name]
            if kind == eb.FILLET:
                fr[n] = size
            else:
                bc[n] = size
        vr = [0.0] * 8
        for v, (_signs, (e0, e1, e2)) in enumerate(_BOX_VERTICES):
            if fr[e0] > 0.0 and abs(fr[e0] - fr[e1]) <= 1e-9 and abs(fr[e0] - fr[e2]) <= 1e-9:
                vr[v] = fr[e0]
        return fr, bc, vr

    def evaluate(self, point: FreeCAD.Vector) -> float:
        if self.blends:
            pts = np.array([[point.x, point.y, point.z]], dtype=np.float64)
            return float(self.evaluate_grid(pts)[0])
        local_pt = self._to_local_point(point)

        dx = abs(local_pt.x - self.center.x) - self.half_size.x
        dy = abs(local_pt.y - self.center.y) - self.half_size.y
        dz = abs(local_pt.z - self.center.z) - self.half_size.z

        out_dist = FreeCAD.Vector(max(dx, 0), max(dy, 0), max(dz, 0)).Length
        in_dist = min(max(dx, max(dy, dz)), 0.0)
        return out_dist + in_dist

    def evaluate_grid(self, points: np.ndarray) -> np.ndarray:
        """Vectorized SDF evaluation over (N,3) array of points."""
        local_pts = np.asarray(self._to_local_grid(points), dtype=np.float64)

        c = np.array([self.center.x, self.center.y, self.center.z])
        h = np.array([self.half_size.x, self.half_size.y, self.half_size.z])
        q = local_pts - c
        d = np.abs(q) - h
        out_dist = np.linalg.norm(np.maximum(d, 0.0), axis=1)
        in_dist = np.minimum(np.max(d, axis=1), 0.0)
        res = out_dist + in_dist
        if self.blends:
            fr, bc, vr = self._blend_arrays()

            def face(axis, side):
                return side * q[:, axis] - h[axis]

            for n, (_name, i, si, j, sj, k) in enumerate(_BOX_EDGES):
                a, b = face(i, si), face(j, sj)
                if fr[n] > 0.0:
                    res = np.maximum(res, eb.extrude(eb.corner2(a, b, fr[n]), d[:, k]))
                if bc[n] > 0.0:
                    res = np.maximum(res, eb.bevel2(a, b, bc[n]))
            for v, ((sx, sy, sz), _edges) in enumerate(_BOX_VERTICES):
                if vr[v] > 0.0:
                    res = np.maximum(res, eb.corner3(face(0, sx), face(1, sy), face(2, sz), vr[v]))
        return res.astype(np.float32)

    def to_glsl(self, ctx, point_var="p"):
        c = ctx.uniform("vec3", (self.center.x, self.center.y, self.center.z))
        h = ctx.uniform("vec3", (self.half_size.x, self.half_size.y, self.half_size.z))
        p = point_var
        if self.inv_matrix is not None:
            ctx.add_custom_helper("apply_inv_mat", _GLSL_APPLY_INV_MAT)
            m = ctx.uniform("mat4", self.inv_matrix.tolist())
            p = f"apply_inv_mat({m}, {point_var})"
        if not self.blends:
            ctx.add_custom_helper("sdf_box", _GLSL_SDF_BOX)
            return f"sdf_box({p}, {c}, {h})"
        ctx.add_custom_helper("fld_blend_helpers", eb.GLSL_BLEND_HELPERS)
        ctx.add_custom_helper("sdf_box_blend", _GLSL_SDF_BOX_BLEND)
        fr, bc, vr = self._blend_arrays()
        ufr = ctx.uniform("float[12]", fr)
        ubc = ctx.uniform("float[12]", bc)
        uvr = ctx.uniform("float[8]", vr)
        return f"sdf_box_blend({p}, {c}, {h}, {ufr}, {ubc}, {uvr})"

    def max_erosion(self) -> float:
        return min(self.half_size.x, self.half_size.y, self.half_size.z)

    def _eroded_impl(self, distance: float):
        d = float(distance)
        if d <= 0.0 or d > self.max_erosion():
            return None
        h = self.half_size
        return SdfBoxField(self.center,
                           FreeCAD.Vector((h.x - d) * 2.0, (h.y - d) * 2.0, (h.z - d) * 2.0),
                           self.placement,
                           blends=eb.blend_entries(eb.eroded_blends(self.blends, d)))

    def to_patch_cage(self):
        from freecad.fields.core.sdf.sdf.cage import SdfCageField
        if self.blends:
            # The cage has no blends yet; convert the sharp box.
            fld_logger.warn(
                f"Convert to cage: the box's {len(self.blends)} edge blend(s) are dropped; "
                "the cage follows the sharp box.")
            h = self.half_size
            sharp = SdfBoxField(self.center, FreeCAD.Vector(h.x * 2.0, h.y * 2.0, h.z * 2.0),
                                self.placement)
            return SdfCageField.from_box(sharp)
        return SdfCageField.from_box(self)

    # to_deform_cage() is inherited from SdfField (derived from to_patch_cage()).

    def bounding_box(self):
        c = self.center
        h = self.half_size
        corners_local = [
            c + FreeCAD.Vector(-h.x, -h.y, -h.z),
            c + FreeCAD.Vector( h.x, -h.y, -h.z),
            c + FreeCAD.Vector(-h.x,  h.y, -h.z),
            c + FreeCAD.Vector( h.x,  h.y, -h.z),
            c + FreeCAD.Vector(-h.x, -h.y,  h.z),
            c + FreeCAD.Vector( h.x, -h.y,  h.z),
            c + FreeCAD.Vector(-h.x,  h.y,  h.z),
            c + FreeCAD.Vector( h.x,  h.y,  h.z)
        ]

        return self._bbox_from_local_corners(corners_local)
