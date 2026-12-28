# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""SDF boolean tree composition: Fuse/Cut/Common field-building and dependency tracking.

Split out of commands/cmd_boolean.py -- the composition math has no UI or
command-dispatch dependency, and was already being reached from core/ and tools/ code
(the former fld_object_proxy.py, sdf_csg_convert.py, fld_sdf_tool_base.py, primitive_creator_base.py)
through a commands/ import, which is backwards layering for a `core/` package to depend
on. Moving it here makes those imports core->core / tools->core instead of ->commands.
"""
from freecad.fields.core import fld_logger


def _fold_union(fields, k=0.0):
    """Left-associative union fold. Uses SmoothUnionField when k > 0."""
    from freecad.fields.core.sdf.sdf_composer import UnionField, SmoothUnionField
    if not fields:
        return None
    result = fields[0]
    for f in fields[1:]:
        result = SmoothUnionField(result, f, k) if k > 0.0 else UnionField(result, f)
    return result


def _round_cutters(fields, k, operation):
    """Round each subtractive cutter's own convex edges to k mm.

    A difference never creates a concave edge where the two surfaces meet: the
    material there is the intersection of two half-spaces, which is convex from
    every direction. So every internal edge of a cavity belongs to the cutter,
    and filleting the inside of a cut means rounding the cutter -- not blending
    the operation, which would only round the rim off on the outside.
    """
    from freecad.fields.core.sdf.sdf_composer import round_convex_edges
    if k <= 0.0:
        return list(fields)
    rounded = []
    for f in fields:
        rf = round_convex_edges(f, k)
        if rf is None:
            fld_logger.error(f"Fld_{operation}: {type(f).__name__} has no exact rounded "
                            "form, so that cutter's edges stay sharp.")
            rf = f
        rounded.append(rf)
    return rounded


def build_boolean_field(operation, orange_fields, blue_fields, k, bevels=None):
    """Compose the result field for `operation` from the two colour groups at
    blend parameter `k` (mm, 0 = sharp). Returns None (and logs) when the groups
    cannot supply it, or for "XOR" with bevels.

    "XOR" (symmetric difference) is always sharp: `k` has no effect.

    `k` rounds internal edges only, with two different mechanisms:
    - Cut: `k` is an exact circular cutter-edge fillet radius (mm) applied
      via `round_convex_edges()` (clamped to `field.max_erosion()`) followed by
      a sharp `SubtractionField`, so cavity corners are filleted and outer rims
      stay sharp and within A's bounding box.
    - Fuse / Common: `k` is the polynomial smooth-min/max distance-band
      width (mm), active where `|b - a| < k` (`d = min/max(a, b) -/+ (k - |b - a|)^2 / (4*k)`,
      max seam shift `k / 4` at `a == b`). For Add (`SmoothUnionField`), the
      union bounding box is preserved when `k <= d_ext` (the minimum distance
      from each operand's bounding-box extreme surface points to the other
      operand); larger `k` widens outer faces across the blend.
    """
    from freecad.fields.core.sdf.sdf_composer import (
        SubtractionField, IntersectionField, SmoothIntersectionField, XorField)

    if operation == "XOR":
        if bevels:
            fld_logger.error("Fields_XOR: an XOR Boolean cannot be bevelled; remove its bevels.")
            return None
        k = 0.0

    tree = None
    if operation == "Fuse":
        all_fields = orange_fields + blue_fields
        if not all_fields:
            fld_logger.error("Fields_Fuse: no fields selected.")
            return None
        tree = _fold_union(all_fields, k)

    elif operation not in ("Cut", "Common", "XOR"):
        return None

    elif not orange_fields:
        fld_logger.error(f"Fld_{operation}: no orange (additive) fields selected.")
        return None
    elif not blue_fields:
        fld_logger.error(f"Fld_{operation}: no blue (subtractive) fields selected.")
        return None
    else:
        orange = _fold_union(orange_fields, k)

        if operation == "Cut":
            blue = _fold_union(_round_cutters(blue_fields, k, operation), k)
            tree = SubtractionField(orange, blue)
        elif operation == "XOR":
            tree = XorField(orange, _fold_union(blue_fields, k))
        else:
            blue = _fold_union(blue_fields, k)
            tree = SmoothIntersectionField(orange, blue, k) if k > 0.0 else IntersectionField(orange, blue)

    if tree is not None and bevels:
        from freecad.fields.core.sdf.sdf_rewriter import apply_bevels
        tree = apply_bevels(tree, bevels)

    return tree
