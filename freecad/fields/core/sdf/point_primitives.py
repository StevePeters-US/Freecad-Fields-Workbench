# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.sdf.point_primitives

Build the six analytic primitive fields from their stored local points.

A primitive's construction is a list of local points (`Points` on a primitive
object, `points` on a graph Primitive node) plus a placement. This module is the
one place that turns those into an SdfField, so a reloaded primitive object and
a Primitive node holding the same points get the same field. `points[0]` is the
primitive's origin.
"""
import math

import FreeCAD

# SdfTypes this module builds: the six analytic primitive creators. Their cached
# field must follow Points and Placement when something other than the editor
# writes them.
POINT_BUILT_SDF_TYPES = frozenset(("box", "sphere", "cylinder", "torus"))


def build_point_primitive_field(sdf_type, pts, placement, edge_blends=None):
    """Return the SdfField for `sdf_type` built from local points `pts`, or None.

    None means the points cannot describe that primitive: too few of them.
    `edge_blends` is the Primitive node's list of edge blends (`sdf_edge_blend`); only a
    box or a cylinder has edges.

    Raises:
        ValueError: `sdf_type` is not in POINT_BUILT_SDF_TYPES; `edge_blends` is non-empty
            for a sphere or torus; or an `edge_blends` entry is invalid (from the field).
    """
    if sdf_type not in POINT_BUILT_SDF_TYPES:
        raise ValueError(f"not a point-built primitive type: {sdf_type!r}")
    if edge_blends and sdf_type not in ("box", "cylinder"):
        raise ValueError(f"a {sdf_type} has no edges to blend")

    if sdf_type == "box" and pts:
        from freecad.fields.core.sdf.sdf.box import SdfBoxField
        min_v = FreeCAD.Vector(min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts))
        max_v = FreeCAD.Vector(max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts))
        center = (min_v + max_v) / 2.0
        size = max_v - min_v
        return SdfBoxField(center, size, placement=placement, blends=edge_blends)

    elif sdf_type == "sphere" and len(pts) >= 2:
        from freecad.fields.core.sdf.sdf.sphere import SdfSphereField
        radius = (pts[1] - pts[0]).Length
        return SdfSphereField(pts[0], radius, placement=placement)

    elif sdf_type == "cylinder" and len(pts) >= 3:
        from freecad.fields.core.sdf.sdf.cylinder import SdfCylinderField
        base, r_pt, h_pt = pts[0], pts[1], pts[2]
        radius = math.sqrt((r_pt.x - base.x)**2 + (r_pt.y - base.y)**2)
        height = (h_pt - base).z
        return SdfCylinderField(base, FreeCAD.Vector(0, 0, 1), radius, height,
                                placement=placement, blends=edge_blends)

    elif sdf_type == "torus" and len(pts) >= 3:
        from freecad.fields.core.sdf.sdf.torus import SdfTorusField
        from freecad.fields.tools.primitive_creator_base import MIN_PRIMITIVE_DIM_MM
        loc_c, loc_r, loc_t = pts[0], pts[1], pts[2]
        major_r = math.sqrt((loc_r.x - loc_c.x)**2 + (loc_r.y - loc_c.y)**2)
        dist_t = math.sqrt((loc_t.x - loc_c.x)**2 + (loc_t.y - loc_c.y)**2)
        tube_r = max(abs(dist_t - major_r), MIN_PRIMITIVE_DIM_MM)
        # pts[0] is the torus centre.
        centre = FreeCAD.Vector(loc_c)
        return SdfTorusField(centre, major_r, tube_r, placement=placement)

    return None
