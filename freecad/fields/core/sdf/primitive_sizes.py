# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.sdf.primitive_sizes

Pure functions for extracting dimensions from local primitive points and updating
local primitive points with new dimensions. Used by both interactive creators
and the node graph editor.
"""
import math
import FreeCAD

MIN_PRIMITIVE_DIM_MM = 0.5         # smallest legal drag-created half-dimension
MIN_PRIMITIVE_DIM_TYPED_MM = 0.01  # smallest legal typed-in dimension


def preview_minor_radius(major_r: float) -> float:
    """Fallback minor/tube radius shown before the user's third click sets it explicitly."""
    return max(major_r * 0.15, 1.0)


def default_sizes(sdf_type, s):
    """The sizes a primitive gets when it is made with no drag, from the default length `s` (mm).

    Same keys as `sizes_from_points`; {} for a type with no size panel.
    """
    if sdf_type == "box":
        return {"Length": s, "Width": s, "Height": s}
    if sdf_type == "sphere":
        return {"Radius": s * 0.5}
    if sdf_type == "cylinder":
        return {"Radius": s * 0.5, "Height": s}
    if sdf_type == "torus":
        return {"Major Radius": s * 0.5, "Tube Radius": preview_minor_radius(s * 0.5)}
    return {}


def box_corners_local(center, half_size):
    """Return list of 8 FreeCAD.Vector corners in local space.

    Order: (-,-,-) (+,-,-) (+,+,-) (-,+,-) (-,-,+) (+,-,+) (+,+,+) (-,+,+)
    """
    c, h = center, half_size
    return [
        FreeCAD.Vector(c.x - h.x, c.y - h.y, c.z - h.z),
        FreeCAD.Vector(c.x + h.x, c.y - h.y, c.z - h.z),
        FreeCAD.Vector(c.x + h.x, c.y + h.y, c.z - h.z),
        FreeCAD.Vector(c.x - h.x, c.y + h.y, c.z - h.z),
        FreeCAD.Vector(c.x - h.x, c.y - h.y, c.z + h.z),
        FreeCAD.Vector(c.x + h.x, c.y - h.y, c.z + h.z),
        FreeCAD.Vector(c.x + h.x, c.y + h.y, c.z + h.z),
        FreeCAD.Vector(c.x - h.x, c.y + h.y, c.z + h.z),
    ]


def sizes_from_points(sdf_type, pts):
    """Return dictionary of parameter dimensions from local points `pts`."""
    if not pts:
        return {}

    # If box points has 9 entries (center + 8 corners), use corners [1:9]
    if sdf_type == "box":
        if len(pts) == 9:
            corners = pts[1:9]
        elif len(pts) >= 8:
            corners = pts[:8]
        else:
            return {}
        xs = [p.x for p in corners]
        ys = [p.y for p in corners]
        zs = [p.z for p in corners]
        l = max(xs) - min(xs)
        w = max(ys) - min(ys)
        h = max(zs) - min(zs)
        return {"Length": l, "Width": w, "Height": h}

    elif sdf_type == "sphere":
        if len(pts) < 2:
            return {}
        loc_c = pts[0]
        loc_r = pts[1]
        return {"Radius": (loc_r - loc_c).Length}

    elif sdf_type == "cylinder":
        if len(pts) < 3:
            return {}
        loc_base = pts[0]
        loc_rad = pts[1]
        loc_h = pts[2]
        radius = math.sqrt((loc_rad.x - loc_base.x) ** 2 + (loc_rad.y - loc_base.y) ** 2)
        height = loc_h.z - loc_base.z
        return {"Radius": radius, "Height": height}

    elif sdf_type == "torus":
        if len(pts) < 3:
            return {}
        loc_c, loc_r, loc_t = pts[0], pts[1], pts[2]
        major_r = math.sqrt((loc_r.x - loc_c.x) ** 2 + (loc_r.y - loc_c.y) ** 2)
        dist_t = math.sqrt((loc_t.x - loc_c.x) ** 2 + (loc_t.y - loc_c.y) ** 2)
        tube_r = abs(dist_t - major_r)
        return {"Major Radius": major_r, "Tube Radius": tube_r}

    return {}


def points_with_sizes(sdf_type, pts, sizes):
    """Return new list of local points updated with `sizes`, or None if invalid."""
    if not pts:
        return None

    if sdf_type == "box":
        has_center = (len(pts) == 9)
        corners = pts[1:9] if has_center else pts[:8]
        if len(corners) < 8:
            return None
        l = max(float(sizes.get("Length", 1.0)), MIN_PRIMITIVE_DIM_TYPED_MM)
        w = max(float(sizes.get("Width", 1.0)), MIN_PRIMITIVE_DIM_TYPED_MM)
        h = max(float(sizes.get("Height", 1.0)), MIN_PRIMITIVE_DIM_TYPED_MM)

        xs = [p.x for p in corners]; cx = (max(xs) + min(xs)) / 2.0
        ys = [p.y for p in corners]; cy = (max(ys) + min(ys)) / 2.0
        zs = [p.z for p in corners]; cz = (max(zs) + min(zs)) / 2.0
        loc_center = FreeCAD.Vector(cx, cy, cz)
        half = FreeCAD.Vector(l / 2.0, w / 2.0, h / 2.0)
        new_corners = box_corners_local(loc_center, half)
        if has_center:
            new_ctr = FreeCAD.Vector(
                sum(p.x for p in new_corners) / 8.0,
                sum(p.y for p in new_corners) / 8.0,
                sum(p.z for p in new_corners) / 8.0,
            )
            return [new_ctr] + new_corners
        else:
            return new_corners

    elif sdf_type == "sphere":
        if len(pts) < 2:
            return None
        r = max(float(sizes.get("Radius", 1.0)), MIN_PRIMITIVE_DIM_TYPED_MM)
        loc_c = pts[0]
        return [FreeCAD.Vector(loc_c), loc_c + FreeCAD.Vector(r, 0, 0)]

    elif sdf_type == "cylinder":
        if len(pts) < 3:
            return None
        r = max(float(sizes.get("Radius", 1.0)), MIN_PRIMITIVE_DIM_TYPED_MM)
        h = float(sizes.get("Height", 1.0))
        if abs(h) < MIN_PRIMITIVE_DIM_TYPED_MM:
            h = MIN_PRIMITIVE_DIM_TYPED_MM if h >= 0 else -MIN_PRIMITIVE_DIM_TYPED_MM
        loc_base = pts[0]
        return [
            FreeCAD.Vector(loc_base),
            loc_base + FreeCAD.Vector(r, 0, 0),
            loc_base + FreeCAD.Vector(0, 0, h),
        ]

    elif sdf_type == "torus":
        if len(pts) < 3:
            return None
        R = max(float(sizes.get("Major Radius", 10.0)), MIN_PRIMITIVE_DIM_TYPED_MM)
        r = max(float(sizes.get("Tube Radius", 2.0)), MIN_PRIMITIVE_DIM_TYPED_MM)
        loc_c = pts[0]
        return [
            FreeCAD.Vector(loc_c),
            loc_c + FreeCAD.Vector(R, 0, 0),
            loc_c + FreeCAD.Vector(R + r, 0, 0),
        ]

    return None
