# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.sdf.sdf_edge_blend

Edge blends -- fillets and bevels on a shape's own edges: the edge contract a shape
implements, the blend record a shape node stores, and the corner maths every shape shares.

Contract: a shape lists its edges with `SdfField.blend_edges()` -> [EdgeInfo] and takes a
`blends` list in its constructor. Record: the Primitive node's `edge_blends` param, a list
of {"edge": <EdgeInfo.name>, "kind": "fillet" | "bevel", "size": <mm>}.

The maths works on one-sided signed distances to the two faces an edge joins (positive
outside that face's plane or surface). Each term is the distance to a region that CONTAINS
the blended shape, so it never exceeds the shape's true distance, and a shape folds every
term in with max(). A term of size 0 is never above the sharp shape either, so the GPU can
fold in all edges with their sizes as uniforms and keep one shader. NumPy and GLSL twins
share names: corner2 <-> fld_blend_corner2, and so on.
"""
import math
from dataclasses import dataclass

import numpy as np

FILLET = "fillet"
BEVEL = "bevel"
BLEND_KINDS = (FILLET, BEVEL)

_INV_SQRT2 = 1.0 / math.sqrt(2.0)
# Eroding by d moves both faces of a 45-degree bevel in by d and the bevel plane in by d,
# so each leg shortens by (2 - sqrt 2) d.
BEVEL_ERODE_FACTOR = 2.0 - math.sqrt(2.0)


@dataclass(frozen=True)
class EdgeInfo:
    """One blendable edge of a shape.

    name: stable across parameter edits (a resize keeps it); the record stores it.
    faces: the two face names the edge joins, as a tuple.
    polyline: tuple of (x, y, z) points along the edge in the field's local frame
        (before the field's own placement), for drawing and picking.
    max_size: the largest fillet radius or bevel leg this edge allows, in mm.
    handle_point: (x, y, z) on the edge, local frame, where the size handle sits.
    handle_dir: unit (x, y, z), local frame: the outward bisector of the edge's two faces at
        handle_point (the direction a blend cuts in from is its reverse).
    """
    name: str
    faces: tuple
    polyline: tuple
    max_size: float
    handle_point: tuple
    handle_dir: tuple


def parse_edge_blends(entries, edges):
    """Return {edge name: (kind, size)} from a node's `edge_blends` list.

    A size above the edge's max_size is clamped to it. A size of 0 leaves the edge sharp
    (no entry). A later entry for the same edge replaces an earlier one.

    Raises:
        ValueError: an entry is not a dict, names an edge not in `edges`, has a kind not in
            BLEND_KINDS, or a size that is not a finite number >= 0.
    """
    by_name = {e.name: e for e in edges}
    out = {}
    for entry in entries or ():
        if not isinstance(entry, dict):
            raise ValueError(f"edge blend {entry!r} is not a dict")
        name = entry.get("edge")
        if name not in by_name:
            raise ValueError(f"edge blend names an unknown edge {name!r}")
        kind = entry.get("kind")
        if kind not in BLEND_KINDS:
            raise ValueError(f"edge blend on {name}: kind {kind!r} is not fillet or bevel")
        try:
            size = float(entry.get("size"))
        except (TypeError, ValueError):
            raise ValueError(f"edge blend on {name}: size {entry.get('size')!r} is not a number")
        if not math.isfinite(size) or size < 0.0:
            raise ValueError(f"edge blend on {name}: size {size} must be >= 0")
        size = min(size, by_name[name].max_size)
        if size > 0.0:
            out[name] = (kind, size)
        else:
            out.pop(name, None)
    return out


def blend_entries(blends):
    """The `edge_blends` list for a {name: (kind, size)} dict, sorted by edge name."""
    return [{"edge": n, "kind": k, "size": float(s)} for n, (k, s) in sorted(blends.items())]


def eroded_blends(blends, distance):
    """`blends` after an inward offset of `distance` mm: a fillet loses `distance`, a
    bevel's leg loses BEVEL_ERODE_FACTOR * `distance`; a size that reaches 0 drops out."""
    out = {}
    for name, (kind, size) in blends.items():
        s = size - distance if kind == FILLET else size - BEVEL_ERODE_FACTOR * distance
        if s > 0.0:
            out[name] = (kind, s)
    return out


def corner2(a, b, r):
    """Distance to the quadrant {a <= 0, b <= 0} with its corner rounded by radius r.
    Exact. r = 0 gives the sharp quadrant."""
    ar = a + r
    br = b + r
    return (np.sqrt(np.maximum(ar, 0.0) ** 2 + np.maximum(br, 0.0) ** 2)
            + np.minimum(np.maximum(ar, br), 0.0) - r)


def bevel2(a, b, c):
    """Signed distance to the 45-degree plane cutting legs of length c off the quadrant's
    corner. Fold in with max(). At c = 0 it never exceeds the sharp quadrant."""
    return (a + b + c) * _INV_SQRT2


def extrude(d2, dz):
    """Exact distance of a 2-D region (distance d2) extruded between two caps (distance dz)."""
    return (np.sqrt(np.maximum(d2, 0.0) ** 2 + np.maximum(dz, 0.0) ** 2)
            + np.minimum(np.maximum(d2, dz), 0.0))


def corner3(a, b, c, r):
    """Distance to the octant {a, b, c <= 0} with its corner and three edges rounded by r
    (a sphere at the vertex). Exact. r = 0 gives the sharp octant."""
    ar = a + r
    br = b + r
    cr = c + r
    return (np.sqrt(np.maximum(ar, 0.0) ** 2 + np.maximum(br, 0.0) ** 2
                    + np.maximum(cr, 0.0) ** 2)
            + np.minimum(np.maximum(ar, np.maximum(br, cr)), 0.0) - r)


# Registered once per shader under the helper name "fld_blend_helpers".
GLSL_BLEND_HELPERS = """
float fld_blend_corner2(float a, float b, float r) {
    float ar = a + r;
    float br = b + r;
    return length(max(vec2(ar, br), 0.0)) + min(max(ar, br), 0.0) - r;
}
float fld_blend_bevel2(float a, float b, float c) {
    return (a + b + c) * 0.70710678118654752;
}
float fld_blend_extrude(float d2, float dz) {
    return length(max(vec2(d2, dz), 0.0)) + min(max(d2, dz), 0.0);
}
float fld_blend_corner3(float a, float b, float c, float r) {
    vec3 w = vec3(a, b, c) + r;
    return length(max(w, 0.0)) + min(max(w.x, max(w.y, w.z)), 0.0) - r;
}
"""
