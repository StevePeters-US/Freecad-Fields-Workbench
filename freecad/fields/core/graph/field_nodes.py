# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.field_nodes

The first field nodes: Primitive, Boolean and Field Output.
"""
import collections
import json
import math
import FreeCAD
import numpy as np

from freecad.fields.core import fld_logger
from freecad.fields.core.document_paths import is_file_key
from freecad.fields.core.gui.node_editor.nodes.base import SocketDef, SocketType
from freecad.fields.core.npz_io import MAX_GRID_SIDE
from freecad.fields.core.sdf.point_primitives import (
    POINT_BUILT_SDF_TYPES, build_point_primitive_field)
from .field_node import (
    FIELD_NODE_REGISTRY, FieldGraphContext, FieldGraphError, FieldNode, register_field_node)
from .geometry_values import CurveSet, TransformValue


#: Most voxels per side a stored grid may ask for. Higher values in a document would use up all
#: memory while it opens.
MAX_GRID_RESOLUTION = MAX_GRID_SIDE


def _resolution(values, title):
    """(x, y, z) voxel counts from a node's `resolution` param; FieldGraphError unless each is
    2..MAX_GRID_RESOLUTION."""
    try:
        counts = (int(values[0]), int(values[1]), int(values[2]))
        if any(isinstance(v, bool) for v in values) or not all(
                2 <= c <= MAX_GRID_RESOLUTION for c in counts):
            raise ValueError(f"resolution must be integer >= 2 and <= {MAX_GRID_RESOLUTION}, got {values!r}")
    except Exception as e:
        raise FieldGraphError(f"{title}: malformed resolution: {e}")
    return counts


def _check_storage_key(key, title):
    """FieldGraphError when a node's stored grid name could reach outside the document's files."""
    if key and not is_file_key(key):
        raise FieldGraphError(f"{title}: malformed storage key {key!r}")


def placement_from_param(data, label="Primitive"):
    """A FreeCAD.Placement from {"base": [x, y, z], "rotation": [q0, q1, q2, q3]}.

    `label` starts the error text, naming the node type that read the placement.

    Raises:
        FieldGraphError: `data` is malformed.
    """
    try:
        base, rot = data["base"], data["rotation"]
        if len(base) != 3 or len(rot) != 4:
            raise ValueError("wrong length")
        return FreeCAD.Placement(
            FreeCAD.Vector(*[float(v) for v in base]),
            FreeCAD.Rotation(*[float(v) for v in rot]))
    except (TypeError, KeyError, ValueError) as e:
        raise FieldGraphError(f"{label}: malformed placement {data!r} ({e})")


def placement_to_param(placement):
    """The inverse of placement_from_param."""
    q = placement.Rotation.Q
    return {"base": [float(placement.Base.x), float(placement.Base.y), float(placement.Base.z)],
            "rotation": [float(q[0]), float(q[1]), float(q[2]), float(q[3])]}


# Node operation -> build_boolean_field's operation name.
_BOOLEAN_OPERATIONS = {"union": "Fuse", "subtract": "Cut", "intersect": "Common",
                       "xor": "XOR"}

# The Primitive card's type list, in menu order.
PRIMITIVE_TYPES = ("box", "sphere", "cylinder", "torus")

# Points a Primitive node added in the graph editor starts with: about 10 mm across,
# around the object's origin, in the layout each creator stores (box: its 8 corners).
DEFAULT_PRIMITIVE_POINTS = {
    "box": [[-5.0, -5.0, -5.0], [5.0, -5.0, -5.0], [5.0, 5.0, -5.0], [-5.0, 5.0, -5.0],
            [-5.0, -5.0, 5.0], [5.0, -5.0, 5.0], [5.0, 5.0, 5.0], [-5.0, 5.0, 5.0]],
    "sphere": [[0.0, 0.0, 0.0], [5.0, 0.0, 0.0]],
    "cylinder": [[0.0, 0.0, 0.0], [5.0, 0.0, 0.0], [0.0, 0.0, 10.0]],
    "torus": [[0.0, 0.0, 0.0], [5.0, 0.0, 0.0], [7.0, 0.0, 0.0]],
}


def default_primitive_points(sdf_type):
    """A fresh copy of DEFAULT_PRIMITIVE_POINTS[sdf_type].

    Raises:
        KeyError: `sdf_type` is not one of PRIMITIVE_TYPES.
    """
    return [list(p) for p in DEFAULT_PRIMITIVE_POINTS[sdf_type]]


def ypr_to_quaternion(yaw, pitch, roll):
    """[x, y, z, w] of FreeCAD.Rotation(yaw, pitch, roll): degrees, about Z, then Y, then X."""
    cy, sy = math.cos(math.radians(yaw) / 2.0), math.sin(math.radians(yaw) / 2.0)
    cp, sp = math.cos(math.radians(pitch) / 2.0), math.sin(math.radians(pitch) / 2.0)
    cr, sr = math.cos(math.radians(roll) / 2.0), math.sin(math.radians(roll) / 2.0)
    return [sr * cp * cy - cr * sp * sy,
            cr * sp * cy + sr * cp * sy,
            cr * cp * sy - sr * sp * cy,
            cr * cp * cy + sr * sp * sy]


def quaternion_to_ypr(q):
    """(yaw, pitch, roll) in degrees for a quaternion [x, y, z, w]; yaw in [-180, 180).

    The inverse of ypr_to_quaternion up to the rotation: at pitch +-90 only yaw - roll
    (or yaw + roll) is defined, and roll is returned as 0.
    """
    x, y, z, w = (float(v) for v in q)
    n = math.sqrt(x * x + y * y + z * z + w * w) or 1.0
    x, y, z, w = x / n, y / n, z / n, w / n
    sinp = 2.0 * (w * y - z * x)
    if abs(sinp) >= 1.0 - 1e-12:
        pitch = math.copysign(90.0, sinp)
        yaw = math.degrees(-2.0 * math.atan2(x, w) if sinp > 0 else 2.0 * math.atan2(x, w))
        roll = 0.0
    else:
        pitch = math.degrees(math.asin(sinp))
        yaw = math.degrees(math.atan2(2.0 * (w * z + x * y), 1.0 - 2.0 * (y * y + z * z)))
        roll = math.degrees(math.atan2(2.0 * (w * x + y * z), 1.0 - 2.0 * (x * x + y * y)))
    yaw = (yaw + 180.0) % 360.0 - 180.0
    return yaw, pitch, roll


@register_field_node
class PrimitiveNode(FieldNode):
    """One analytic primitive, built from its local points like a primitive object."""
    node_type = "primitive"
    output_domain = "analytic"
    title = "Primitive"
    category = "Primitives"
    doc = ("Box, sphere, cylinder or torus,\n"
           "built from its points in its own frame; its placement\n"
           "moves the whole branch to its right, up to the first Boolean.")

    def __init__(self):
        super().__init__()
        # Transform in: applied after the card (card, then wire); Transform out: the card
        # composed with that wire, so a chain A -> B -> C stacks.
        self.inputs = [SocketDef("Transform", SocketType.TRANSFORM, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None),
                        SocketDef("Transform", SocketType.TRANSFORM, None)]
        self.default_params = {"sdf_type": "box", "points": default_primitive_points("box")}
        # Optional params: "placement" (relative to the part frame; carried by the branch,
        # not applied in build), "scale" (uniform, > 0, about the node's own origin, carried
        # with the placement), "surface_id", "edge_blends" (box and cylinder: a list of
        # {"edge", "kind", "size"}, `core/sdf/sdf_edge_blend.py`).

    def build(self, inputs, params, ctx):
        sdf_type = params.get("sdf_type", "")
        if sdf_type not in POINT_BUILT_SDF_TYPES:
            raise FieldGraphError(f"Primitive: unknown type {sdf_type!r}")
        pts = []
        for p in params.get("points", []):
            if not isinstance(p, (list, tuple)) or len(p) != 3:
                raise FieldGraphError(f"Primitive {sdf_type}: point {p!r} is not [x, y, z]")
            pts.append(FreeCAD.Vector(float(p[0]), float(p[1]), float(p[2])))
        # The field is built in the primitive's own coordinates. Its `placement` param is
        # applied at the top of its branch (field_compiler.branch_carries), so the nodes
        # to its right move with it. The param is checked here so a bad one names this node.
        transform = primitive_transform(params, inputs.get("Transform"))
        try:
            field = build_point_primitive_field(
                sdf_type, pts, None, edge_blends=params.get("edge_blends") or None)
        except ValueError as e:
            raise FieldGraphError(f"Primitive {sdf_type}: {e}")
        if field is None:
            raise FieldGraphError(
                f"Primitive {sdf_type}: {len(pts)} points do not describe one")
        sid = params.get("surface_id")
        if sid is not None:
            from freecad.fields.core.objects.fld_surface_id import set_surface_id
            set_surface_id(field, sid)
        return {"Field": field, "Transform": transform}


def primitive_transform(params, wire=None):
    """The Primitive's TransformValue: its card placement and scale composed with `wire`
    (a TransformValue or None), via geometry_values.compose_transform.

    Raises:
        FieldGraphError: a malformed placement or a scale not > 0.
    """
    from .geometry_values import TransformValue, compose_transform
    card = (placement_from_param(params["placement"])
            if params.get("placement") is not None else FreeCAD.Placement())
    return TransformValue(compose_transform(card, scale_from_param(params), wire))


def scale_from_param(params, label="Primitive") -> tuple:
    """The `scale` param as (sx, sy, sz): a number gives (s, s, s), a 3-list or 3-tuple is per
    axis, absent gives (1, 1, 1).

    Raises:
        FieldGraphError: a component is a bool, not a number or not > 0, or the list is not 3 long.
    """
    scale = params.get("scale", 1.0)
    items = (scale, scale, scale) if not isinstance(scale, (list, tuple)) else scale
    ok = len(items) == 3 and all(
        not isinstance(v, bool) and isinstance(v, (int, float)) and v > 0 for v in items)
    if not ok:
        raise FieldGraphError(f"{label}: scale must be > 0, got {scale!r}")
    return tuple(float(v) for v in items)


@register_field_node
class BooleanNode(FieldNode):
    """Fuse, Cut (A minus B), Common or XOR of two fields, rounded as the boolean tools are. The stored
    `operation` is `union`, `subtract`, `intersect` or `xor`; the user sees the names above
    (`_BOOLEAN_OPERATIONS`). XOR is always sharp (`k` ignored) and refuses bevels."""
    node_type = "boolean"
    title = "Boolean"
    category = "Combine"
    doc = ("Fuse, Cut (A minus B), Common or XOR.\n"
           "k (mm, 0 = sharp): polynomial blend band width (|b - a| < k, seam offset k/4)\n"
           "for Fuse and Common, or cutter-edge fillet radius for Cut. XOR is always sharp.\n"
           "Fuse preserves outer bounds while k <= pole-to-operand distance d_ext.")

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("A", SocketType.FIELD, None),
                       SocketDef("B", SocketType.FIELD, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {"operation": "union", "k": 0.0, "bevels": []}

    multi_inputs = frozenset(("A", "B"))

    def build(self, inputs, params, ctx):
        op = params.get("operation", "union")
        if op not in _BOOLEAN_OPERATIONS:
            raise FieldGraphError(f"Boolean: unknown operation {op!r}")
        a, b = list(inputs.get("A") or []), list(inputs.get("B") or [])
        if op != "union" and (not a or not b):
            raise FieldGraphError(f"Boolean: input {'A' if not a else 'B'} is not connected")
        k = float(params.get("k", 0.0))
        if k < 0.0:
            raise FieldGraphError(f"Boolean: k must be >= 0, got {k}")
        if op == "xor" and params.get("bevels"):
            raise FieldGraphError("Boolean xor: an XOR cannot be bevelled; remove its bevels")
        from freecad.fields.core.sdf.sdf_rewriter import Bevel
        bevels = []
        for entry in params.get("bevels", []) or []:
            try:
                bevels.append(Bevel(id_a=int(entry["id_a"]), id_b=int(entry["id_b"]),
                                    radius=float(entry["radius"]),
                                    chamfer=float(entry["chamfer"])))
            except (KeyError, TypeError, ValueError, AttributeError) as e:
                raise FieldGraphError(f"Boolean: bad bevel {entry!r} ({type(e).__name__}: {e})")
        from freecad.fields.core.sdf.sdf_boolean_compose import build_boolean_field
        field = build_boolean_field(_BOOLEAN_OPERATIONS[op], a, b, k, bevels=bevels)
        if field is None:
            raise FieldGraphError(f"Boolean {op}: the inputs could not be combined")
        return {"Field": field}


@register_field_node
class TransformNode(FieldNode):
    """Move, rotate and scale a field (per axis), in the object's frame."""
    node_type = "transform"
    title = "Transform"
    category = "Modify"
    doc = ("Move, rotate and scale a field, evenly or per axis.\n"
           "The placement is in the object's frame; scale must be > 0.")

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {"placement": {"base": [0, 0, 0], "rotation": [0, 0, 0, 1]},
                               "scale": 1.0}

    def build(self, inputs, params, ctx):
        src = inputs.get("Field")
        if src is None:
            raise FieldGraphError("Transform: input Field is not connected")
        scale = scale_from_param(params, "Transform")
        placement = placement_from_param(
            params.get("placement", self.default_params["placement"]), "Transform")
        # The part's frame is the identity here: no builder sets ctx.frame on a
        # Transform's build, and to_world puts the part's Placement on the way out.
        from freecad.fields.core.sdf.affine import Affine
        from freecad.fields.core.sdf.sdf.transform import SdfTransformField
        return {"Field": SdfTransformField(src, Affine.from_placement(placement, scale))}


@register_field_node
class OffsetNode(FieldNode):
    """Grow (positive) or shrink (negative) a field by a distance in mm."""
    node_type = "offset"
    title = "Offset"
    category = "Modify"
    doc = "Grow a field by a distance in mm; negative shrinks it."

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {"distance": 0.0}

    def build(self, inputs, params, ctx):
        src = inputs.get("Field")
        if src is None:
            raise FieldGraphError("Offset: input Field is not connected")
        dist = params.get("distance", 0.0)
        if isinstance(dist, bool) or not isinstance(dist, (int, float)):
            raise FieldGraphError(f"Offset: distance must be a number, got {dist!r}")
        from freecad.fields.core.sdf.sdf.offset import SdfOffsetField
        return {"Field": SdfOffsetField(src, float(dist))}


@register_field_node
class TwistNode(FieldNode):
    """Twist deformation wrapping an SDF field around an axis."""
    node_type = "twist"
    title = "Twist"
    category = "Modify"
    doc = ("Twist deformation around an axis.\n"
           "angle_per_unit is in degrees per mm along axis.\n"
           "pivot is a point on the axis, in mm.")

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {"axis": "Z", "angle_per_unit": 1.0, "pivot": [0.0, 0.0, 0.0]}

    def build(self, inputs, params, ctx):
        src = inputs.get("Field")
        if src is None:
            raise FieldGraphError("Twist: input Field is not connected")
        axis = params.get("axis", "Z")
        if axis not in ("X", "Y", "Z"):
            raise FieldGraphError(f"Twist: unknown axis {axis!r}")
        rate = params.get("angle_per_unit", 1.0)
        if isinstance(rate, bool) or not isinstance(rate, (int, float)):
            raise FieldGraphError(f"Twist: angle_per_unit must be a number, got {rate!r}")
        pivot = params.get("pivot", [0.0, 0.0, 0.0])
        if (not isinstance(pivot, (list, tuple)) or len(pivot) != 3
                or any(isinstance(c, bool) or not isinstance(c, (int, float)) for c in pivot)):
            raise FieldGraphError(f"Twist: pivot must be three numbers, got {pivot!r}")
        from freecad.fields.core.sdf.sdf.twist import SdfTwistField
        return {"Field": SdfTwistField(src, axis=axis, angle_per_unit=float(rate), pivot=pivot)}


@register_field_node
class GravityWellNode(FieldNode):
    """Pulls a field toward a point, or pushes it away, fading to nothing at a radius."""
    node_type = "gravity_well"
    title = "Gravity Well"
    category = "Modify"
    doc = ("Pull toward a point (strength > 0) or push away from it (strength < 0).\n"
           "center and radius in mm; the effect fades to nothing at radius.\n"
           "strength is from -1 to 1.")

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {"center": [0.0, 0.0, 0.0], "radius": 50.0, "strength": 0.5}

    def build(self, inputs, params, ctx):
        src = inputs.get("Field")
        if src is None:
            raise FieldGraphError("Gravity Well: input Field is not connected")
        center = params.get("center", [0.0, 0.0, 0.0])
        if (not isinstance(center, (list, tuple)) or len(center) != 3
                or any(isinstance(c, bool) or not isinstance(c, (int, float)) for c in center)):
            raise FieldGraphError(f"Gravity Well: center must be three numbers, got {center!r}")
        radius = params.get("radius", 50.0)
        if isinstance(radius, bool) or not isinstance(radius, (int, float)) or not radius > 0:
            raise FieldGraphError(f"Gravity Well: radius must be a number above 0, got {radius!r}")
        strength = params.get("strength", 0.5)
        if (isinstance(strength, bool) or not isinstance(strength, (int, float))
                or not -1 <= strength <= 1):       # beyond this the warp folds (gravity_well.py)
            raise FieldGraphError(
                f"Gravity Well: strength must be a number from -1 to 1, got {strength!r}")
        from freecad.fields.core.sdf.sdf.gravity_well import SdfGravityWellField
        return {"Field": SdfGravityWellField(src, center=center, radius=float(radius),
                                             strength=float(strength))}


@register_field_node
class BendNode(FieldNode):
    """Bend deformation wrapping an SDF field around an axis."""
    node_type = "bend"
    title = "Bend"
    category = "Modify"
    doc = ("Bend deformation around an axis.\n"
           "bend_angle in degrees; bend_origin along axis in mm.")

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {"axis": "Z", "bend_angle": 45.0, "bend_origin": 0.0}

    def build(self, inputs, params, ctx):
        src = inputs.get("Field")
        if src is None:
            raise FieldGraphError("Bend: input Field is not connected")
        axis = params.get("axis", "Z")
        if axis not in ("X", "Y", "Z"):
            raise FieldGraphError(f"Bend: unknown axis {axis!r}")
        angle = params.get("bend_angle", 45.0)
        if isinstance(angle, bool) or not isinstance(angle, (int, float)):
            raise FieldGraphError(f"Bend: bend_angle must be a number, got {angle!r}")
        origin = params.get("bend_origin", 0.0)
        if isinstance(origin, bool) or not isinstance(origin, (int, float)):
            raise FieldGraphError(f"Bend: bend_origin must be a number, got {origin!r}")
        from freecad.fields.core.sdf.sdf.bend import SdfBendField
        return {"Field": SdfBendField(src, axis=axis, bend_angle=float(angle), bend_origin=float(origin))}


@register_field_node
class LatticeNode(FieldNode):
    """Free-form lattice deformation on a 3D control-point grid."""
    node_type = "lattice"
    title = "Lattice"
    category = "Modify"
    doc = ("Free-form lattice deformation on a 3D control-point grid.\n"
           "resolution >= 2; displacements per control point.")

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {"resolution": 2, "displacements": None}

    def build(self, inputs, params, ctx):
        src = inputs.get("Field")
        if src is None:
            raise FieldGraphError("Lattice: input Field is not connected")
        res = params.get("resolution", 2)
        if isinstance(res, bool) or not isinstance(res, int) or res < 2:
            raise FieldGraphError(f"Lattice: resolution must be an integer >= 2, got {res!r}")

        disps = params.get("displacements")
        if disps is not None:
            if not isinstance(disps, (list, tuple)):
                raise FieldGraphError(f"Lattice: displacements must be a list, got {type(disps).__name__}")
            expected_n = res ** 3
            if len(disps) != expected_n:
                raise FieldGraphError(
                    f"Lattice: expected {expected_n} displacements for resolution {res}, got {len(disps)}")
            for d in disps:
                if not isinstance(d, (list, tuple)) or len(d) != 3:
                    raise FieldGraphError(f"Lattice: displacement {d!r} is not [x, y, z]")
            import numpy as np
            disps_np = np.array(disps, dtype=np.float32)
        else:
            disps_np = None

        has_bounds = any(k in params and params[k] is not None for k in ("origin", "extent", "placement"))
        if has_bounds:
            try:
                bbox = src.bounding_box()
                default_orig, default_ext = bbox[0], bbox[1] - bbox[0]
            except Exception as e:
                fld_logger.debug_throttled("lattice.node", f"Lattice: the source has no bounds, a 100 mm box stands in: {e}", category="sdf")
                default_orig = FreeCAD.Vector(-50.0, -50.0, -50.0)
                default_ext = FreeCAD.Vector(100.0, 100.0, 100.0)

            orig = params.get("origin")
            if orig is not None:
                if not isinstance(orig, (list, tuple)) or len(orig) != 3:
                    raise FieldGraphError(f"Lattice: origin {orig!r} is not [x, y, z]")
                origin_v = FreeCAD.Vector(float(orig[0]), float(orig[1]), float(orig[2]))
            else:
                origin_v = default_orig

            ext = params.get("extent")
            if ext is not None:
                if not isinstance(ext, (list, tuple)) or len(ext) != 3:
                    raise FieldGraphError(f"Lattice: extent {ext!r} is not [x, y, z]")
                extent_v = FreeCAD.Vector(float(ext[0]), float(ext[1]), float(ext[2]))
            else:
                extent_v = default_ext

            pl = params.get("placement")
            pl_v = placement_from_param(pl, "Lattice") if pl is not None else None

            desc = {"origin": origin_v, "extent": extent_v, "placement": pl_v}
        else:
            desc = None

        from freecad.fields.core.sdf.sdf.lattice import SdfLatticeField
        return {"Field": SdfLatticeField(
            source=src, resolution=res, displacements=disps_np, descriptor=desc)}


@register_field_node
class ArrayNode(FieldNode):
    """Parametric Array repetition (Grid or Step mode) using a domain fold."""
    node_type = "array"
    title = "Array"
    category = "Modify"
    doc = ("Parametric Array repetition (Grid or Step mode).\n"
           "Domain-folded O(1) evaluation.")

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {
            "mode": "Grid",
            "counts": [2, 1, 1],
            "spacing": [20.0, 20.0, 20.0],
            "step_count": 6,
            "step_offset": [0.0, 0.0, 0.0],
            "step_axis": "Z",
            "step_angle": 60.0,
            "step_center": [0.0, 0.0, 0.0],
            "step_scale": 1.0,
            "angle_formula": "",
            "radius_formula": "",
            "rise_formula": "",
            "scale_formula": "",
            "skipped": [],
            "overlap_mode": "Auto",
        }

    def build(self, inputs, params, ctx):
        src = inputs.get("Field")
        if src is None:
            raise FieldGraphError("Array: input Field is not connected")
        mode = str(params.get("mode", "Grid"))
        if mode.lower() not in ("grid", "step"):
            raise FieldGraphError(f"Array: unknown mode {mode!r}")

        # counts
        raw_counts = params.get("counts")
        if raw_counts is not None:
            if not isinstance(raw_counts, (list, tuple)) or len(raw_counts) != 3:
                raise FieldGraphError(f"Array: counts must be [cx, cy, cz], got {raw_counts!r}")
            for c in raw_counts:
                if isinstance(c, bool) or not isinstance(c, int) or c < 1:
                    raise FieldGraphError(f"Array: count must be an integer >= 1, got {c!r}")
            counts = tuple(raw_counts)
        else:
            counts = (
                int(params.get("count_x", 2)),
                int(params.get("count_y", 1)),
                int(params.get("count_z", 1)),
            )

        # spacing
        raw_spacing = params.get("spacing")
        if raw_spacing is not None:
            if not isinstance(raw_spacing, (list, tuple)) or len(raw_spacing) != 3:
                raise FieldGraphError(f"Array: spacing must be [sx, sy, sz], got {raw_spacing!r}")
            for s in raw_spacing:
                if isinstance(s, bool) or not isinstance(s, (int, float)):
                    raise FieldGraphError(f"Array: spacing must be a number, got {s!r}")
            spacing = tuple(float(s) for s in raw_spacing)
        else:
            spacing = (
                float(params.get("spacing_x", 20.0)),
                float(params.get("spacing_y", 20.0)),
                float(params.get("spacing_z", 20.0)),
            )

        step_count = params.get("step_count", 6)
        if isinstance(step_count, bool) or not isinstance(step_count, int) or step_count < 1:
            raise FieldGraphError(f"Array: step_count must be an integer >= 1, got {step_count!r}")

        raw_offset = params.get("step_offset", [0.0, 0.0, 0.0])
        if not isinstance(raw_offset, (list, tuple)) or len(raw_offset) != 3:
            raise FieldGraphError(f"Array: step_offset must be [x, y, z], got {raw_offset!r}")
        step_offset = tuple(float(v) for v in raw_offset)

        step_axis = params.get("step_axis", "Z")
        if step_axis not in ("X", "Y", "Z"):
            raise FieldGraphError(f"Array: unknown step_axis {step_axis!r}")

        step_angle = params.get("step_angle", 60.0)
        if isinstance(step_angle, bool) or not isinstance(step_angle, (int, float)):
            raise FieldGraphError(f"Array: step_angle must be a number, got {step_angle!r}")

        raw_center = params.get("step_center", [0.0, 0.0, 0.0])
        if not isinstance(raw_center, (list, tuple)) or len(raw_center) != 3:
            raise FieldGraphError(f"Array: step_center must be [x, y, z], got {raw_center!r}")
        step_center = tuple(float(v) for v in raw_center)

        step_scale = params.get("step_scale", 1.0)
        if isinstance(step_scale, bool) or not isinstance(step_scale, (int, float)) or step_scale <= 0:
            raise FieldGraphError(f"Array: step_scale must be > 0, got {step_scale!r}")

        angle_formula = str(params.get("angle_formula", ""))
        radius_formula = str(params.get("radius_formula", ""))
        rise_formula = str(params.get("rise_formula", ""))
        scale_formula = str(params.get("scale_formula", ""))

        skipped = params.get("skipped", ())
        if not isinstance(skipped, (list, tuple, set)):
            raise FieldGraphError(f"Array: skipped must be a list/tuple of indices, got {type(skipped).__name__}")

        overlap_mode = str(params.get("overlap_mode", "Auto"))
        if overlap_mode.lower() not in ("auto", "always", "never"):
            raise FieldGraphError(f"Array: unknown overlap_mode {overlap_mode!r}")

        from freecad.fields.core.sdf.sdf.array import SdfArrayField
        return {"Field": SdfArrayField(
            source=src,
            mode=mode,
            counts=counts,
            spacing=spacing,
            step_count=int(step_count),
            step_offset=step_offset,
            step_axis=step_axis,
            step_angle=float(step_angle),
            step_center=step_center,
            step_scale=float(step_scale),
            angle_formula=angle_formula,
            radius_formula=radius_formula,
            rise_formula=rise_formula,
            scale_formula=scale_formula,
            skipped=tuple(skipped),
            overlap_mode=overlap_mode,
        )}


@register_field_node
class PanelNode(FieldNode):
    """Slice profiles stacked along an axis as flat panels using a domain fold."""
    node_type = "panel"
    title = "Panel"
    category = "Modify"
    doc = ("Slice profiles stacked along an axis as flat panels.\n"
           "Domain-folded O(1) evaluation.")

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {
            "axis": "Z",
            "thickness": 19.0,
            "count": 6,
            "spacing": 19.0,
            "layout_lock": "Spacing",
        }

    def build(self, inputs, params, ctx):
        src = inputs.get("Field")
        if src is None:
            raise FieldGraphError("Panel: input Field is not connected")
        axis = params.get("axis", "Z")
        if axis not in ("X", "Y", "Z"):
            raise FieldGraphError(f"Panel: unknown axis {axis!r}")
        thickness = params.get("thickness", 19.0)
        if isinstance(thickness, bool) or not isinstance(thickness, (int, float)) or thickness <= 0:
            raise FieldGraphError(f"Panel: thickness must be > 0, got {thickness!r}")
        count = params.get("count", 6)
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise FieldGraphError(f"Panel: count must be an integer >= 1, got {count!r}")
        spacing = params.get("spacing", 19.0)
        if isinstance(spacing, bool) or not isinstance(spacing, (int, float)) or spacing < 0:
            raise FieldGraphError(f"Panel: spacing must be >= 0, got {spacing!r}")
        lock = params.get("layout_lock", "Spacing")
        if lock not in ("Spacing", "Count"):
            raise FieldGraphError(f"Panel: unknown layout_lock {lock!r}")

        if "offset" in params and "pitch" in params:
            offset = float(params["offset"])
            pitch = float(params["pitch"])
            clip_lo = float(params.get("clip_lo", -1e30))
            clip_hi = float(params.get("clip_hi", 1e30))
        else:
            lo = params.get("clip_lo")
            hi = params.get("clip_hi")
            if lo is None or hi is None:
                from freecad.fields.core.sdf.sdf.panel import measured_extent
                lo, hi = measured_extent(src, axis)
            else:
                lo, hi = float(lo), float(hi)
            from freecad.fields.core.sdf.sdf.panel import board_layout
            offset, pitch, count, _gap = board_layout(
                lo, hi, float(thickness), lock, int(count), float(spacing))
            clip_lo, clip_hi = lo, hi

        from freecad.fields.core.sdf.sdf.panel import SdfPanelField
        return {"Field": SdfPanelField(
            source=src, axis=axis, offset=offset, pitch=pitch, count=count,
            thickness=float(thickness), clip_lo=clip_lo, clip_hi=clip_hi)}


def _noise_names(params=None):
    """The noise types, or with `params` the modes of its type (none for most)."""
    from freecad.fields.core.sdf.sdf.noise_kernels import NOISE_MODES, NOISE_TYPES
    return tuple(NOISE_TYPES) if params is None else NOISE_MODES.get(params.get("noise_type"), ())


class _NoiseValueNode(FieldNode):
    """Shared build of Noise 2D / Noise 3D: a noise kernel as VALUE and VECTOR wires.

    The two differ only in `dims`, which decides whether the kernel sees the frame's depth
    axis. The optional Shift input moves the pattern, by another amount in each copy of an
    Array when it comes from Random per Copy. (Not "Offset": that is a noise setting.)
    """
    category = "Noise"
    output_domain = "analytic"
    dims = 3
    # What the card's drop-downs offer, by param: names, or a function of the params.
    choices = {"noise_type": lambda params: _noise_names(), "mode": lambda params: _noise_names(params)}

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Shift", SocketType.VECTOR, None)]
        self.outputs = [SocketDef("Value", SocketType.VALUE, None),
                        SocketDef("Vector", SocketType.VECTOR, None)]
        self.default_params = {
            "noise_type": "Perlin", "mode": None, "metric": "Euclidean", "seed": 0,
            "scale": 10.0, "amplitude": 1.0, "detail": 2.0, "roughness": 0.5,
            "lacunarity": 2.0, "distortion": 0.0, "randomness": 1.0,
            "offset": 0.0, "gain": 1.0, "exponent": 2.0,
            "center": [0.0, 0.0, 0.0], "direction": [0.0, 0.0, -1.0], "roll": 0.0,
        }

    def build(self, inputs, params, ctx):
        from freecad.fields.core.sdf.sdf.noise_kernels import NOISE_TYPES
        from freecad.fields.core.sdf.sdf.noise_kernels.base import METRICS, NoiseParams
        from freecad.fields.core.sdf.value.noise_value import NoiseValueField

        label = self.title
        p = {**self.default_params, **params}

        def number(key):
            v = p[key]
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise FieldGraphError(f"{label}: {key} must be a number, got {v!r}")
            return float(v)

        noise_type = p["noise_type"]
        if noise_type not in NOISE_TYPES:
            raise FieldGraphError(
                f"{label}: unknown noise type {noise_type!r}; expected one of {tuple(NOISE_TYPES)}")
        kernel = NOISE_TYPES[noise_type]

        mode = p["mode"]
        if mode in (None, ""):
            mode_index = 0                      # the kernel's first mode (0 for a kernel with none)
        elif mode in kernel.modes:
            mode_index = kernel.modes.index(mode)
        else:
            raise FieldGraphError(
                f"{label}: unknown mode {mode!r} for {noise_type}; expected one of {kernel.modes}")

        if p["metric"] not in METRICS:
            raise FieldGraphError(f"{label}: unknown metric {p['metric']!r}; expected one of {METRICS}")

        seed = p["seed"]
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise FieldGraphError(f"{label}: seed must be an integer, got {seed!r}")
        scale = number("scale")
        if scale <= 0:
            raise FieldGraphError(f"{label}: scale must be > 0, got {scale}")

        try:
            noise = NoiseParams(
                seed=seed, scale=scale, detail=number("detail"), roughness=number("roughness"),
                lacunarity=number("lacunarity"), distortion=number("distortion"),
                randomness=number("randomness"), offset=number("offset"), gain=number("gain"),
                exponent=number("exponent"), mode=mode_index, metric=METRICS.index(p["metric"]),
                dims=self.dims)
            center = _vec3_param(p["center"], f"{label}: center")
            direction = _vec3_param(p["direction"], f"{label}: direction")
            fields = {
                out: NoiseValueField(kernel, noise, amplitude=number("amplitude"), center=center,
                                     direction=direction, roll=number("roll"), components=n,
                                     shift=inputs.get("Shift"))
                for out, n in (("Value", 1), ("Vector", 3))}
        except ValueError as e:
            raise FieldGraphError(f"{label}: {e}") from e
        return fields


@register_field_node
class Noise2DNode(_NoiseValueNode):
    """Noise sampled on the frame's plane: constant along the direction, a stamp through the part."""
    node_type = "noise_2d_field"
    title = "Noise 2D"
    dims = 2
    doc = ("Spatial noise value, sampled in a plane.\n"
           "Constant along Direction: a stamped pattern. Wire Value or Vector into Displace or Clamp.")


@register_field_node
class Noise3DNode(_NoiseValueNode):
    """Noise sampled in depth too: wraps curved surfaces."""
    node_type = "noise_3d_field"
    title = "Noise 3D"
    dims = 3
    doc = ("Spatial noise value, sampled in 3D.\n"
           "Varies with depth: wraps curved surfaces. Wire Value or Vector into Displace or Clamp.")


@register_field_node
class CopyIndexNode(FieldNode):
    """The number of the Array copy being built, as a Value."""
    node_type = "copy_index"
    output_domain = "analytic"
    title = "Copy Index"
    category = "Noise"
    doc = ("The number of each copy of an Array, counting from 0.\n"
           "Use it before the Array in the graph. It is 0 everywhere else.")

    def __init__(self):
        super().__init__()
        self.outputs = [SocketDef("Value", SocketType.VALUE, None)]

    def build(self, inputs, params, ctx):
        from freecad.fields.core.sdf.value.per_copy_value import CopyIndexValue
        return {"Value": CopyIndexValue()}


@register_field_node
class RandomPerCopyNode(FieldNode):
    """One of a few random values for each copy of an Array."""
    node_type = "random_per_copy"
    output_domain = "analytic"
    title = "Random per Copy"
    category = "Noise"
    doc = ("Gives each copy of an Array one of a few random values.\n"
           "Use it before the Array in the graph: wire Vector into the Shift of a Noise node "
           "to give the copies different grain, or Value into Displace. "
           "Variants is how many different copies there are; Seed shuffles them. "
           "Variant is the number of the chosen variant.")

    def __init__(self):
        super().__init__()
        self.outputs = [SocketDef("Value", SocketType.VALUE, None),
                        SocketDef("Vector", SocketType.VECTOR, None),
                        SocketDef("Variant", SocketType.VALUE, None)]
        # The range suits a noise Shift in mm: far enough apart that no two variants look alike.
        self.default_params = {"variants": 4, "seed": 0, "min": 0.0, "max": 1000.0}

    def build(self, inputs, params, ctx):
        from freecad.fields.core.sdf.value.per_copy_value import RandomPerCopyValue
        p = {**self.default_params, **params}
        for key in ("variants", "seed"):
            if isinstance(p[key], bool) or not isinstance(p[key], int):
                raise FieldGraphError(f"Random per Copy: {key} must be an integer, got {p[key]!r}")
        for key in ("min", "max"):
            if isinstance(p[key], bool) or not isinstance(p[key], (int, float)):
                raise FieldGraphError(f"Random per Copy: {key} must be a number, got {p[key]!r}")
        try:
            return {out: RandomPerCopyValue(p["variants"], p["seed"], p["min"], p["max"], output=out.lower())
                    for out in ("Value", "Vector", "Variant")}
        except ValueError as e:
            raise FieldGraphError(f"Random per Copy: {e}") from e


@register_field_node
class ClampNode(FieldNode):
    """Hold a spatial Value (or Vector, per component) between a floor and a ceiling."""
    node_type = "clamp"
    output_domain = "analytic"
    title = "Clamp"
    category = "Noise"
    doc = ("Clamp a noise value between Min and Max.\n"
           "Wire a Value or a Vector in; the matching output is clamped (a Vector per component). "
           "Smooth rounds the corners so the result stays smooth. Plateaus and floors for Displace; "
           "Displace with Cut or Intersect on a clamped value carves foam and caves.")

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Value", SocketType.VALUE, None),
                       SocketDef("Vector", SocketType.VECTOR, None)]
        self.outputs = [SocketDef("Value", SocketType.VALUE, None),
                        SocketDef("Vector", SocketType.VECTOR, None)]
        self.default_params = {"min": -1.0, "max": 1.0, "smooth": 0.0}

    def build(self, inputs, params, ctx):
        from freecad.fields.core.sdf.value.clamp_value import ClampValueField

        value, vector = inputs.get("Value"), inputs.get("Vector")
        if value is None and vector is None:
            raise FieldGraphError("Clamp: wire a Value or a Vector")
        p = {**self.default_params, **params}
        for key in ("min", "max", "smooth"):
            v = p[key]
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise FieldGraphError(f"Clamp: {key} must be a number, got {v!r}")
        out = {}
        try:
            for name, src in (("Value", value), ("Vector", vector)):
                if src is not None:
                    out[name] = ClampValueField(src, lo=p["min"], hi=p["max"], smooth=p["smooth"])
        except ValueError as e:
            raise FieldGraphError(str(e)) from e
        return out


@register_field_node
class DisplaceNode(FieldNode):
    """Push a part's surface by a spatial Value (along its direction) or Vector (all three axes)."""
    node_type = "displace"
    output_domain = "analytic"
    title = "Displace"
    category = "Modify"
    doc = ("Push the surface of a field by a spatial value.\n"
           "Value moves it along the noise direction; Vector moves it along all three axes "
           "(Vector wins when both are wired).")

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Field", SocketType.FIELD, None),
                       SocketDef("Value", SocketType.VALUE, None),
                       SocketDef("Vector", SocketType.VECTOR, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {"strength": 1.0, "combine_mode": "Displace",
                               "smooth_k": 0.0, "threshold": 0.0}

    def build(self, inputs, params, ctx):
        from freecad.fields.core.sdf.sdf.displace import NOISE_COMBINE_MODES, SdfDisplaceField

        src = inputs.get("Field")
        if src is None:
            raise FieldGraphError("Displace: input Field is not connected")
        value, vector = inputs.get("Value"), inputs.get("Vector")
        if value is None and vector is None:
            raise FieldGraphError("Displace: wire a Value or a Vector")
        p = {**self.default_params, **params}
        for key in ("strength", "smooth_k", "threshold"):
            v = p[key]
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise FieldGraphError(f"Displace: {key} must be a number, got {v!r}")
        if p["combine_mode"] not in NOISE_COMBINE_MODES:
            raise FieldGraphError(
                f"Displace: unknown combine_mode {p['combine_mode']!r}; expected one of {NOISE_COMBINE_MODES}")
        try:
            field = SdfDisplaceField(
                src, value=value, vector=vector, strength=float(p["strength"]),
                combine_mode=p["combine_mode"], smooth_k=float(p["smooth_k"]),
                threshold=float(p["threshold"]))
        except ValueError as e:
            raise FieldGraphError(str(e)) from e
        return {"Field": field}


@register_field_node
class ColorRampNode(FieldNode):
    """Colour a shape by a spatial Value; the shape itself does not change."""
    node_type = "color_ramp"
    title = "Color Ramp"
    category = "Modify"
    multi_inputs = frozenset(("Shift",))
    doc = ("Colors the surface by a value, such as a noise.\n"
           "On the color bar, click to add a color, drag to move one, double-click to change it, and "
           "drag it off the bar to remove it. Min and Max are the values at the ends of the bar. "
           "The colors multiply the material's base color; its shine stays the same. Shift moves the color along the ramp (1 is the whole ramp) and takes "
           "several wires: a finer noise, or Random per Copy for a different shade per copy.")

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Field", SocketType.FIELD, None),
                       SocketDef("Value", SocketType.VALUE, None),
                       SocketDef("Shift", SocketType.VALUE, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {"min": -1.0, "max": 1.0,
                               "stops": [[0.0, [0.25, 0.25, 0.25]], [1.0, [1.0, 1.0, 1.0]]]}

    def build(self, inputs, params, ctx):
        from freecad.fields.core.sdf.sdf.color_ramp import SdfColorRampField, check_stops
        src, value = inputs.get("Field"), inputs.get("Value")
        if src is None:
            raise FieldGraphError("Color Ramp: input Field is not connected")
        if value is None:
            raise FieldGraphError("Color Ramp: wire a Value")
        p = {**self.default_params, **params}
        for key in ("min", "max"):
            if isinstance(p[key], bool) or not isinstance(p[key], (int, float)):
                raise FieldGraphError(f"Color Ramp: {key} must be a number, got {p[key]!r}")
        shifts = inputs.get("Shift") or ()
        if not isinstance(shifts, (list, tuple)):
            shifts = (shifts,)
        try:
            check_stops(p["stops"])         # the renderer reads them from the graph
            return {"Field": SdfColorRampField(src, value, lo=p["min"], hi=p["max"],
                                               shifts=[s for s in shifts if s is not None])}
        except ValueError as e:
            raise FieldGraphError(f"Color Ramp: {e}") from e


def _into_part_frame(value, owner):
    """`value` (a CurveSet or PointSet, world-space) in `owner`'s part frame (D1).

    A branch built from a curve then stays on its curve when the part moves: the part's
    Placement is applied once more on the way out (sdf_parts.to_world). Maps every point
    and handle of every segment, or every point of a PointSet, by `owner.Placement.inverse()`.
    `owner` that is not an SDF part, or whose Placement is identity: `value` unchanged.
    To make a curve-fed branch move with the part instead, make this return `value`.
    """
    import dataclasses
    from freecad.fields.core.graph.modifier_access import is_graph_object
    from freecad.fields.core.graph.geometry_values import PointSet
    if owner is None or not is_graph_object(owner) or owner.Placement.isIdentity():
        return value
    inv = owner.Placement.inverse()

    def to_local(p):
        q = inv.multVec(FreeCAD.Vector(*p))
        return (q.x, q.y, q.z)

    if isinstance(value, PointSet):
        return PointSet(tuple(to_local(p) for p in value.points))
    return CurveSet(tuple(
        dataclasses.replace(s, segments=tuple(tuple(to_local(p) for p in seg)
                                              for seg in s.segments))
        for s in value.splines))


@register_field_node
class ObjectInputNode(FieldNode):
    """Pulls in another SDF object's field as an input."""
    reads_document = True
    node_type = "object_input"
    output_domain = "param"
    title = "Object Input"
    category = "Input"
    doc = ("Pulls in another object: its curve or its points. A 2D shape comes in as\n"
           "curves. They come in where they are, in world space.")

    def __init__(self):
        super().__init__()
        self.inputs = []
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {
            "object_name": "",
        }
        # The editor's document; the card sets it. None falls back to the active document.
        self.document = None

    _SOCKETS = {"curve": ("Curve", SocketType.CURVE), "points": ("Points", SocketType.POINTS),
                "shape_2d": ("Curve", SocketType.CURVE)}

    def get_outputs(self, params):
        """One output, typed by the named object's kind (Field when unknown).

        The editor's card (node_items.py:457) and the compiler read this.
        """
        import FreeCAD
        from .field_compiler import object_kind
        doc = self.document if self.document is not None else FreeCAD.ActiveDocument
        kind = object_kind(doc, (params or {}).get("object_name"))
        name, stype = self._SOCKETS.get(kind, ("Field", SocketType.FIELD))
        return [SocketDef(name, stype, None)]

    def domain_for(self, params, document, _visited=None):
        """Output domain of the object this node names (analytic when none)."""
        from .field_domain import object_output_domain
        name = params.get("object_name")
        return object_output_domain(document, name, _visited) if name else "analytic"

    def build(self, inputs, params, ctx):
        obj_name = params.get("object_name") or params.get("target") or ""
        if not obj_name and params.get("source_deleted"):
            raise FieldGraphError(f"Object Input: source deleted ({params['source_deleted']})")
        if not obj_name:
            raise FieldGraphError("Object Input: no object specified")

        doc = getattr(ctx, "document", None)
        if doc is None and getattr(ctx, "owner", None) is not None:
            doc = getattr(ctx.owner, "Document", None)
        if doc is None:
            import FreeCAD
            doc = FreeCAD.activeDocument()
        if doc is None:
            raise FieldGraphError(f"Object Input: cannot find document to resolve '{obj_name}'")

        target_obj = doc.getObject(obj_name)
        if target_obj is None:
            raise FieldGraphError(f"Object Input: object '{obj_name}' not found")

        owner = getattr(ctx, "owner", None)
        owner_name = getattr(owner, "Name", None)
        visited = set(getattr(ctx, "visited_objects", None) or ())
        if owner_name:
            visited.add(owner_name)

        if target_obj.Name in visited:
            target_label = getattr(target_obj, "Label", target_obj.Name)
            raise FieldGraphError(f"Object Input: cycle detected involving '{target_label}'")

        from freecad.fields.core.objects.fld_geometry_graph_object import (
            FldGeometryGraphProxy, OUTPUT_TYPES)
        if isinstance(getattr(target_obj, "Proxy", None), FldGeometryGraphProxy):
            from .field_compiler import compile_field_graph, graph_kind
            import dataclasses
            import json
            try:
                graph = json.loads(getattr(target_obj, "FieldGraphJson", "") or "{}")
            except ValueError:
                graph = None
            kind = graph_kind(graph) if isinstance(graph, dict) else None
            if kind not in OUTPUT_TYPES:
                raise FieldGraphError(f"Object Input: '{target_obj.Label}' has no curve or points output")
            if kind == "shape_2d":
                from .shape_2d_access import shape_2d_splines
                try:
                    splines = shape_2d_splines(target_obj, visited=visited)
                except ValueError as e:
                    raise FieldGraphError(f"Object Input: {e}") from e
                return {"Curve": _into_part_frame(CurveSet(tuple(splines)), owner)}
            sub_ctx = FieldGraphContext(
                frame=(TransformValue.of(target_obj.Placement)
                       if getattr(target_obj, "Placement", None) is not None else None),
                document=doc,
                owner=target_obj, visited_objects=visited | {target_obj.Name})
            res = compile_field_graph(graph, sub_ctx, output_type=OUTPUT_TYPES[kind])
            if res.error:
                raise FieldGraphError(f"Object Input: '{target_obj.Label}' build failed: {res.error}")
            if kind == "curve":
                value = CurveSet(tuple(dataclasses.replace(s, label=target_obj.Label)
                                       for s in res.field.splines))
                return {"Curve": _into_part_frame(value, owner)}
            return {"Points": _into_part_frame(res.field, owner)}

        raise FieldGraphError(f"Object Input: '{target_obj.Label}' is not a curve or points object")


@register_field_node
class CageNode(FieldNode):
    """B-Rep / SubD cage surface primitive node."""
    reads_document = True
    node_type = "cage"
    output_domain = "param"
    title = "Cage"
    category = "Primitives"
    doc = ("Cage surface primitive defined by vertices, edge handles, and face topology.\n"
           "Wire curves into Curves instead and each closed curve (3 or 4 segments), or each "
           "loop of open curves, becomes one patch.")

    multi_inputs = frozenset(("Curves",))

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Curves", SocketType.CURVE, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {
            "vertices": [],
            "handles": [],
            "face_verts": [],
            "face_sizes": [],
            "edges": None,
            "handle_types": None,
            "edge_straight": None,
            "edge_sharpness": None,
            "sign_mode": "closest",
            "placement": None,
            "source_mesh": None,
        }

    @staticmethod
    def _out(field, params):
        """{"Field": field}, with the node's own surface id when it has one."""
        sid = params.get("surface_id")
        if sid is not None:
            from freecad.fields.core.objects.fld_surface_id import set_surface_id
            set_surface_id(field, sid)
        return {"Field": field}

    def domain_for(self, params, document, _visited=None):
        """A cage's mesh / a shape source names a mesh or Part shape, never a part
        (converting is destructive), so the output is analytic."""
        return "analytic"

    def reads_outside(self, params):
        return bool(params.get("source_mesh"))

    def build(self, inputs, params, ctx):
        verts = params.get("vertices") or []
        handles = params.get("handles") or []
        face_verts = params.get("face_verts") or []
        face_sizes = params.get("face_sizes") or []

        curves = inputs.get("Curves") or []
        if curves:
            from freecad.fields.core.objects.fld_curve_fill_geometry import (
                patch_specs_from_splines)
            splines = [sp for curve_set in curves for sp in curve_set.splines]
            try:
                specs = patch_specs_from_splines(splines)
            except ValueError as e:
                raise FieldGraphError(f"Cage: {e}")
            if not specs:
                raise FieldGraphError("Cage: curves give no patches")
            from freecad.fields.core.sdf.sdf.cage import SdfCageField
            try:
                field = SdfCageField.from_patches(
                    specs, sign_mode=params.get("sign_mode", "winding"))
            except Exception as e:
                raise FieldGraphError(f"Cage: build failed: {e}")
            return self._out(field, params)

        if not verts and not params.get("source_mesh") and params.get("source_deleted"):
            raise FieldGraphError(f"Cage: source deleted ({params['source_deleted']})")
        if not verts and params.get("source_mesh") and ctx and ctx.document:
            mesh_obj = ctx.document.getObject(params["source_mesh"])
            if mesh_obj is not None:
                proxy = getattr(mesh_obj, "Proxy", None)
                if hasattr(proxy, "get_sdf_field"):
                    f = proxy.get_sdf_field(mesh_obj)
                    if hasattr(f, "to_cage_field"):
                        f = f.to_cage_field()
                    if f is not None:
                        return self._out(f, params)

        if not verts or not face_verts or not face_sizes:
            raise FieldGraphError("Cage: vertices, face_verts, and face_sizes must not be empty")

        import numpy as np
        try:
            v_arr = np.array([[float(p[0]), float(p[1]), float(p[2])] for p in verts], dtype=np.float64)
        except Exception as e:
            raise FieldGraphError(f"Cage: malformed vertices: {e}")

        try:
            h_arr = np.array([[float(p[0]), float(p[1]), float(p[2])] for p in handles], dtype=np.float64)
        except Exception as e:
            raise FieldGraphError(f"Cage: malformed handles: {e}")

        try:
            fv = [int(i) for i in face_verts]
            fs = [int(i) for i in face_sizes]
        except Exception as e:
            raise FieldGraphError(f"Cage: malformed face indexing: {e}")

        edges = params.get("edges")
        if edges is not None:
            try:
                edges = [(int(e[0]), int(e[1])) for e in edges]
            except Exception as e:
                raise FieldGraphError(f"Cage: malformed edges: {e}")

        handle_types = params.get("handle_types")
        if handle_types is not None:
            try:
                handle_types = [int(ht) for ht in handle_types]
            except Exception as e:
                raise FieldGraphError(f"Cage: malformed handle_types: {e}")

        edge_straight = params.get("edge_straight")
        if edge_straight is not None:
            edge_straight = [bool(es) for es in edge_straight]

        edge_sharpness = params.get("edge_sharpness")
        if edge_sharpness is not None:
            try:
                edge_sharpness = [float(es) for es in edge_sharpness]
            except Exception as e:
                raise FieldGraphError(f"Cage: malformed edge_sharpness: {e}")

        pl = params.get("placement")
        pl_obj = None
        if pl is not None:
            try:
                pl_obj = pl if isinstance(pl, FreeCAD.Placement) else placement_from_param(pl)
            except Exception as e:
                raise FieldGraphError(f"Cage: malformed placement: {e}")

        from freecad.fields.core.sdf.sdf.cage import SdfCageField
        try:
            field = SdfCageField(
                v_arr, h_arr, fv, fs,
                edges=edges, placement=pl_obj,
                handle_types=handle_types,
                edge_straight=edge_straight,
                edge_sharpness=edge_sharpness,
            )
            field.sign_mode = params.get("sign_mode", "closest")
        except Exception as e:
            raise FieldGraphError(f"Cage: build failed: {e}")

        return self._out(field, params)


def _vec3_param(value, label):
    """A FreeCAD.Vector from a three-number list.

    Raises:
        FieldGraphError: `value` is not three numbers.
    """
    try:
        if len(value) != 3:
            raise ValueError("needs exactly three numbers")
        return FreeCAD.Vector(*[float(v) for v in value])
    except (TypeError, ValueError) as e:
        raise FieldGraphError(f"{label}: must be three numbers, got {value!r} ({e})")


@register_field_node
class PlaneNode(FieldNode):
    """Half-space divided by an infinite plane through `origin` with `normal`."""
    node_type = "plane"
    output_domain = "analytic"
    title = "Plane"
    category = "Primitives"
    doc = "Half-space field divided by an infinite plane (origin and normal)."

    def __init__(self):
        super().__init__()
        self.inputs = []
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {"origin": [0, 0, 0], "normal": [0, 0, 1]}

    def build(self, inputs, params, ctx):
        from freecad.fields.core.sdf.sdf.plane import SdfPlaneField
        origin = _vec3_param(params.get("origin", [0, 0, 0]), "Plane: origin")
        normal = _vec3_param(params.get("normal", [0, 0, 1]), "Plane: normal")
        if normal.Length == 0:
            raise FieldGraphError("Plane: normal must not be zero")
        return {"Field": SdfPlaneField(normal=normal, origin=origin)}


@register_field_node
class ShapeSourceNode(FieldNode):
    """A FreeCAD shape converted to a field by convert_csg_to_sdf, named by its `source`."""
    reads_document = True
    node_type = "shape_source"
    output_domain = "param"
    title = "Shape Source"
    category = "Primitives"
    doc = "A FreeCAD shape, converted to a field each time it changes."

    def __init__(self):
        super().__init__()
        self.inputs = []
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {"source": ""}

    def domain_for(self, params, document, _visited=None):
        """A cage's mesh / a shape source names a mesh or Part shape, never a part
        (converting is destructive), so the output is analytic."""
        return "analytic"

    def build(self, inputs, params, ctx):
        from freecad.fields.core.sdf.sdf_csg_convert import convert_csg_to_sdf
        source = params.get("source") or ""
        if not source and params.get("source_deleted"):
            raise FieldGraphError(f"Shape Source: source deleted ({params['source_deleted']})")
        doc = getattr(ctx, "document", None) if ctx else None
        obj = doc.getObject(source) if (source and doc) else None
        if obj is None:
            raise FieldGraphError(f"Shape Source: object {source!r} not found")
        field = convert_csg_to_sdf(obj)
        if field is None:
            raise FieldGraphError(f"Shape Source: {source!r} could not be converted")
        sid = params.get("surface_id")
        if sid is not None:
            from freecad.fields.core.objects.fld_surface_id import set_surface_id
            set_surface_id(field, sid)
        return {"Field": field}


@register_field_node
class ImportNode(FieldNode):
    """The top of an imported branch: passes its Field input through. `source` names
    the shape it came from, `follow` says whether a shape_source (True) or a snapshot of
    nodes (False) feeds it, and `baked_key` is import_access.snapshot_key of the snapshot as
    it was written ("" while following)."""
    node_type = "import"
    title = "Import"
    category = "Input"
    doc = "An imported FreeCAD shape: a snapshot of nodes, or the live shape when following."

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {"source": "", "follow": False, "baked_key": ""}

    def build(self, inputs, params, ctx):
        field = inputs.get("Field")
        if field is None:
            raise FieldGraphError("Import: nothing is wired into Field")
        return {"Field": field}


@register_field_node
class CageDeformNode(FieldNode):
    """Mean Value Coordinates (MVC) cage deformation modifier."""
    node_type = "cage_deform"
    title = "Cage Deform"
    category = "Modify"
    doc = "Deforms an SDF field using a cage net with Mean Value Coordinates."

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {
            "vertices": [],
            "handles": [],
            "face_verts": [],
            "edges": [],
            "handle_types": None,
            "edge_straight": None,
            "edge_sharpness": None,
            "rest_vertices": None,
            "rest_handles": None,
            "displacements": None,
            "extrusions": [],
        }

    @staticmethod
    def _extrusion_records(extrusions):
        """[(base_ring, top_ring, base_handles)] as (k,3) arrays; a bad record raises."""
        import numpy as np

        if extrusions is None:
            return []
        if not isinstance(extrusions, (list, tuple)):
            raise FieldGraphError("Cage Deform: extrusions must be a list of records")

        def ring(rec, key, i):
            try:
                arr = np.array(rec[key], dtype=np.float64)
            except Exception as e:
                raise FieldGraphError(f"Cage Deform: extrusions[{i}] {key} is malformed: {e}")
            if arr.ndim != 2 or arr.shape[1] != 3:
                raise FieldGraphError(
                    f"Cage Deform: extrusions[{i}] {key} must be a list of [x, y, z] points")
            return arr

        out = []
        for i, rec in enumerate(extrusions):
            if not isinstance(rec, dict) or "base_ring" not in rec or "top_ring" not in rec:
                raise FieldGraphError(
                    f"Cage Deform: extrusions[{i}] needs base_ring and top_ring")
            base = ring(rec, "base_ring", i)
            top = ring(rec, "top_ring", i)
            if len(base) != len(top):
                raise FieldGraphError(
                    f"Cage Deform: extrusions[{i}] base_ring and top_ring differ in length")
            if len(base) < 3:
                raise FieldGraphError(
                    f"Cage Deform: extrusions[{i}] needs at least 3 ring points")
            handles = None
            if rec.get("base_handles") is not None:
                handles = ring(rec, "base_handles", i)
                if len(handles) != 2 * len(base):
                    raise FieldGraphError(
                        f"Cage Deform: extrusions[{i}] base_handles must hold 2 per ring point")
            out.append((base, top, handles))
        return out

    @staticmethod
    def _caches(ctx):
        """This node's cache dict on the owning object's proxy, or None without an owner."""
        proxy = getattr(getattr(ctx, "owner", None), "Proxy", None) if ctx else None
        node_id = getattr(ctx, "current_node", None) if ctx else None
        if proxy is None or node_id is None:
            return None
        store = getattr(proxy, "_cage_deform_caches", None)
        if store is None:
            store = proxy._cage_deform_caches = {}
        return store.setdefault(node_id, {})

    @staticmethod
    def _upstream_fingerprint(ctx):
        """What this node's input depends on, or None when it can't be called unchanged.

        Read from the owner's `FieldGraphJson` (the compiler passes no graph): the id,
        type and params of every node that reaches this node's `Field` input, the wires
        between them, and the Placement matrix. None when there is no owner, the JSON
        does not parse, or any node in that closure reads document state.
        """
        import json
        import numpy as np
        owner = getattr(ctx, "owner", None) if ctx else None
        node_id = getattr(ctx, "current_node", None) if ctx else None
        if owner is None or node_id is None:
            return None
        try:
            graph = json.loads(getattr(owner, "FieldGraphJson", "") or "{}")
            nodes = {n["id"]: n for n in graph.get("nodes", [])}
            wires = graph.get("wires", [])
            closure, todo = set(), [node_id]
            while todo:
                nid = todo.pop()
                for w in wires:
                    src = w.get("from_node")
                    if w.get("to_node") == nid and src in nodes and src not in closure:
                        closure.add(src)
                        todo.append(src)
            from .param_expressions import expressions_of
            for nid in closure:
                cls = FIELD_NODE_REGISTRY.get(nodes[nid].get("type"))
                if cls is None or cls.reads_document or expressions_of(nodes[nid].get("params")):
                    return None
            frame = ctx.frame
            matrix = None if frame is None else frame.matrix().tolist()
            return json.dumps({
                "nodes": [[nid, nodes[nid].get("type"), nodes[nid].get("params", {})]
                          for nid in sorted(closure)],
                "wires": sorted([w.get("from_node"), w.get("from_socket"),
                                 w.get("to_node"), w.get("to_socket")]
                                for w in wires
                                if w.get("to_node") in closure or w.get("to_node") == node_id),
                "placement": matrix,
            }, sort_keys=True, default=str)
        except (ValueError, TypeError, KeyError, AttributeError) as e:
            fld_logger.debug(f"Cage Deform: no upstream fingerprint: {e}")
            return None

    def build(self, inputs, params, ctx):
        src = inputs.get("Field")
        if src is None:
            raise FieldGraphError("Cage Deform: input Field is not connected")

        # The node's coordinates are in the object's local frame; the field is built
        # in world space (the source is built in ctx.frame), so convert once here.
        from freecad.fields.core.graph.cage_access import params_to_world, mesh_to_local, mesh_to_world
        local_params = params
        params = params_to_world(local_params, ctx.frame if ctx else None)

        verts = params.get("vertices") or []
        handles = params.get("handles") or []
        face_verts = params.get("face_verts") or []
        edges = params.get("edges") or []

        if not verts or not face_verts:
            raise FieldGraphError("Cage Deform: vertices and face_verts must not be empty")

        import numpy as np
        try:
            v_arr = np.array([[float(p[0]), float(p[1]), float(p[2])] for p in verts], dtype=np.float64)
            h_arr = np.array([[float(p[0]), float(p[1]), float(p[2])] for p in handles], dtype=np.float64) if handles else np.zeros((0, 3), dtype=np.float64)
        except Exception as e:
            raise FieldGraphError(f"Cage Deform: malformed vertices or handles: {e}")

        # face_verts must be list of lists
        if not isinstance(face_verts, (list, tuple)) or not all(isinstance(f, (list, tuple)) for f in face_verts):
            raise FieldGraphError("Cage Deform: face_verts must be a list of vertex index lists")

        try:
            ed_list = [(int(e[0]), int(e[1])) for e in edges]
        except Exception as e:
            raise FieldGraphError(f"Cage Deform: malformed edges: {e}")

        rest_v = params.get("rest_vertices")
        if rest_v is not None:
            try:
                rest_v = np.array([[float(p[0]), float(p[1]), float(p[2])] for p in rest_v], dtype=np.float64)
            except Exception as e:
                raise FieldGraphError(f"Cage Deform: malformed rest_vertices: {e}")

        rest_h = params.get("rest_handles")
        if rest_h is not None:
            try:
                rest_h = np.array([[float(p[0]), float(p[1]), float(p[2])] for p in rest_h], dtype=np.float64)
            except Exception as e:
                raise FieldGraphError(f"Cage Deform: malformed rest_handles: {e}")

        from freecad.fields.core import fld_perf
        from freecad.fields.core.sdf.sdf.cage_deform import SdfCageDeformField
        from freecad.fields.core.sdf.sdf_face_extrude import ExtrusionCache, extruded_source

        records = self._extrusion_records(params.get("extrusions"))
        cache = self._caches(ctx)
        if cache is None:
            cache = {}   # no owner: nothing survives this build
        # A recompile builds every upstream node afresh, so an unchanged upstream hands
        # over a new object each time and extruded_source would rebuild every lobe.
        # When the upstream is provably the same, keep the previous input field.
        fingerprint = self._upstream_fingerprint(ctx)
        kept = cache.get("input")
        if fingerprint is not None and kept is not None and kept[0] == fingerprint:
            src = kept[1]
        cache["input"] = (fingerprint, src) if fingerprint is not None else None
        ext_cache = cache.setdefault("extrusions", ExtrusionCache())
        with fld_perf.phase("  cage_deform extruded_source", category="cage"):
            src = extruded_source(src, records, ext_cache)

        # Reuse the MVC binding only while rest vertices, rest handles and faces are equal.
        # Compared in the LOCAL frame, so moving the object does not rebind; the cached
        # rest mesh is kept local and carried to world by the current Placement.
        try:
            lv = local_params.get("vertices") or []
            lh = local_params.get("handles") or []
            lrv = local_params.get("rest_vertices")
            lrh = local_params.get("rest_handles")
            eff_rv = np.array(lrv if lrv is not None else lv, dtype=np.float64).reshape((-1, 3))
            eff_rh = np.array(lrh if lrh is not None else lh, dtype=np.float64).reshape((-1, 3))
        except Exception as e:
            raise FieldGraphError(f"Cage Deform: malformed rest arrays: {e}")
        face_lists = [list(f) for f in face_verts]
        mvc_rv, mvc_tr = None, None
        mvc = cache.get("mvc")
        if mvc is not None:
            c_rv, c_rh, c_fv, c_res_v, c_tris = mvc
            if (c_fv == face_lists and c_rv.shape == eff_rv.shape
                    and c_rh.shape == eff_rh.shape
                    and np.array_equal(c_rv, eff_rv) and np.array_equal(c_rh, eff_rh)):
                mvc_rv, mvc_tr = mesh_to_world(c_res_v, ctx.frame if ctx else None), c_tris
        try:
            field = SdfCageDeformField(
                src, v_arr, h_arr, face_verts, ed_list,
                mvc_rest_verts=mvc_rv, mvc_tris=mvc_tr,
                handle_types=params.get("handle_types"),
                edge_straight=params.get("edge_straight"),
                edge_sharpness=params.get("edge_sharpness"),
                rest_vertices=rest_v,
                rest_handles=rest_h,
                displacements=params.get("displacements"),
            )
        except Exception as e:
            raise FieldGraphError(f"Cage Deform: build failed: {e}")

        cache["mvc"] = (eff_rv.copy(), eff_rh.copy(), face_lists,
                        mesh_to_local(field._mvc_rest_verts, ctx.frame if ctx else None),
                        field._mvc_tris)
        return {"Field": field}


@register_field_node
class HeightmapNode(FieldNode):
    """Grayscale image heightmap displacement modifier."""
    node_type = "heightmap"
    title = "Heightmap"
    category = "Modify"
    doc = "Displaces an SDF surface along direction using a grayscale image heightmap."
    reads_document = True   # loads image_path from disk on every build; the file can change

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {
            "image_path": "",
            "amplitude": 5.0,
            "size_x": 100.0,
            "size_y": 100.0,
            "direction": [0.0, 0.0, 1.0],
            "origin": [0.0, 0.0, 0.0],
            "facing_cutoff": 0.0,
            "tile": True,
        }

    def build(self, inputs, params, ctx):
        src = inputs.get("Field")
        if src is None:
            raise FieldGraphError("Heightmap: input Field is not connected")

        amp = params.get("amplitude", 5.0)
        if isinstance(amp, bool) or not isinstance(amp, (int, float)):
            raise FieldGraphError(f"Heightmap: amplitude must be a number, got {amp!r}")

        sx = params.get("size_x", 100.0)
        sy = params.get("size_y", 100.0)
        if isinstance(sx, bool) or not isinstance(sx, (int, float)) or sx <= 0:
            raise FieldGraphError(f"Heightmap: size_x must be > 0, got {sx!r}")
        if isinstance(sy, bool) or not isinstance(sy, (int, float)) or sy <= 0:
            raise FieldGraphError(f"Heightmap: size_y must be > 0, got {sy!r}")

        d = params.get("direction", [0.0, 0.0, 1.0])
        try:
            dir_vec = FreeCAD.Vector(float(d[0]), float(d[1]), float(d[2]))
            if dir_vec.Length < 1e-8:
                dir_vec = FreeCAD.Vector(0, 0, 1)
        except Exception as e:
            raise FieldGraphError(f"Heightmap: malformed direction: {e}")

        orig = params.get("origin", [0.0, 0.0, 0.0])
        try:
            orig_vec = FreeCAD.Vector(float(orig[0]), float(orig[1]), float(orig[2]))
        except Exception as e:
            raise FieldGraphError(f"Heightmap: malformed origin: {e}")

        from freecad.fields.core.sdf.sdf.heightmap import SdfHeightmapField, resolve_heightmap_path
        # The stored path is relative to the document's folder; the field, its CPU sampler and
        # the GPU texture all get the absolute one.
        img_path = resolve_heightmap_path(params.get("image_path", ""), getattr(ctx, "document", None))
        cutoff = float(params.get("facing_cutoff", 0.0))
        tile = bool(params.get("tile", True))

        field = SdfHeightmapField(
            src, image_path=img_path,
            amplitude=float(amp), size_x=float(sx), size_y=float(sy),
            direction=dir_vec, origin=orig_vec,
            facing_cutoff=cutoff, tile=tile,
        )
        return {"Field": field}


@register_field_node
class VoxelFieldNode(FieldNode):
    """Discrete 3D voxel signed distance field primitive."""
    reads_document = True
    node_type = "voxel_field"
    output_domain = "voxel"
    title = "Voxel Field"
    category = "Primitives"
    doc = "Discrete 3D voxel signed distance field stored in sidecar or initialized from size/res."

    def __init__(self):
        super().__init__()
        self.inputs = []
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {
            "size": [100.0, 100.0, 100.0],
            "resolution": [32, 32, 32],
            "interpolation": "cubic",
            "storage_key": None,
            "placement": None,
            "grid_version": 0,
        }

    def build(self, inputs, params, ctx):
        sz = params.get("size", [100.0, 100.0, 100.0])
        res = params.get("resolution", [32, 32, 32])
        try:
            size_tuple = (float(sz[0]), float(sz[1]), float(sz[2]))
            if any(s <= 0 for s in size_tuple):
                raise ValueError("size must be positive")
        except Exception as e:
            raise FieldGraphError(f"Voxel Field: malformed size: {e}")

        res_tuple = _resolution(res, "Voxel Field")

        interp = str(params.get("interpolation", "cubic")).lower()
        if interp not in ("cubic", "trilinear", "nearest"):
            interp = "cubic"

        pl = params.get("placement")
        pl_obj = None
        if pl is not None:
            try:
                pl_obj = pl if isinstance(pl, FreeCAD.Placement) else placement_from_param(pl)
            except Exception as e:
                raise FieldGraphError(f"Voxel Field: malformed placement: {e}")

        storage_key = params.get("storage_key")
        doc = getattr(ctx, "document", None) if ctx else None
        version = params.get("grid_version", 0)
        _check_storage_key(storage_key, "Voxel Field")
        if storage_key and doc:
            from freecad.fields.core.objects import sculpt_store
            field = sculpt_store.voxel_grid(doc, storage_key, version) if version is not None else None
            if field is None:
                field = sculpt_store.grid_for(
                    doc, storage_key, size_tuple, res_tuple,
                    default_fill="box", interpolation=interp, placement=pl_obj
                )
                sculpt_store.put_voxel_grid(doc, storage_key, int(version or 0), field, dirty=False)
            else:
                if field.placement != pl_obj:
                    field.placement = pl_obj
                if field.interpolation != interp:
                    field.interpolation = interp
                doc_name = getattr(doc, "Name", "") if doc else ""
                sculpt_store._cached_grids[(doc_name, storage_key)] = field
        else:
            from freecad.fields.core.sdf.sdf.voxel_field import SdfVoxelField
            field = SdfVoxelField(
                size=size_tuple,
                resolution=res_tuple,
                interpolation=interp,
                placement=pl_obj,
            )
        sid = params.get("surface_id")
        if sid is not None:
            from freecad.fields.core.objects.fld_surface_id import set_surface_id
            set_surface_id(field, sid)
        return {"Field": field}


@register_field_node
class SculptLayerNode(FieldNode):
    """Sculpt layer modifier composing a sculpted voxel delta grid onto an SDF field."""
    reads_document = True
    node_type = "sculpt_layer"
    output_domain = "voxel"
    title = "Sculpt Layer"
    category = "Modify"
    doc = "Composes a sculpted voxel delta grid onto the base field."

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {
            "sculpt_mode": "Additive",
            "smooth_k": 0.0,
            "size": [100.0, 100.0, 100.0],
            "resolution": [64, 64, 64],
            "storage_key": None,
            "placement": None,
            "stroke_count": 0,
        }

    def build(self, inputs, params, ctx):
        src = inputs.get("Field")
        if src is None:
            raise FieldGraphError("Sculpt Layer: input Field is not connected")

        sz = params.get("size", [100.0, 100.0, 100.0])
        res = params.get("resolution", [64, 64, 64])
        try:
            size_tuple = (float(sz[0]), float(sz[1]), float(sz[2]))
            if any(s <= 0 for s in size_tuple):
                raise ValueError("size must be positive")
        except Exception as e:
            raise FieldGraphError(f"Sculpt Layer: malformed size: {e}")

        res_tuple = _resolution(res, "Sculpt Layer")

        k = params.get("smooth_k", 0.0)
        if isinstance(k, bool) or not isinstance(k, (int, float)) or k < 0:
            raise FieldGraphError(f"Sculpt Layer: smooth_k must be a number >= 0, got {k!r}")

        pl = params.get("placement")
        pl_obj = None
        if pl is not None:
            try:
                pl_obj = pl if isinstance(pl, FreeCAD.Placement) else placement_from_param(pl)
            except Exception as e:
                raise FieldGraphError(f"Sculpt Layer: malformed placement: {e}")

        storage_key = params.get("storage_key")
        doc = getattr(ctx, "document", None) if ctx else None
        target_stroke_count = int(params.get("stroke_count", 0))
        _check_storage_key(storage_key, "Sculpt Layer")

        frozen = (getattr(ctx, "frozen_grids", None) or {}).get(storage_key)
        if frozen is not None:
            voxel_layer = frozen
        elif storage_key and doc:
            from freecad.fields.core.objects.sculpt_store import grid_for, apply_stroke_count
            voxel_layer = grid_for(
                doc, storage_key, size_tuple, res_tuple,
                default_fill="far", interpolation="trilinear", placement=pl_obj,
                has_saved_data=target_stroke_count > 0,
            )
            voxel_layer, _, _, _ = apply_stroke_count(doc, storage_key, voxel_layer, target_stroke_count)
        else:
            import numpy as np
            from freecad.fields.core.sdf.sdf.voxel_field import SdfVoxelField, VOXEL_FAR
            data = np.full(res_tuple, VOXEL_FAR, dtype=np.float32)
            voxel_layer = SdfVoxelField(
                size=size_tuple,
                resolution=res_tuple,
                data=data,
                interpolation="trilinear",
                placement=pl_obj,
            )

        _inherit_surface_id(voxel_layer, src)
        mode = params.get("sculpt_mode", "Additive")
        from freecad.fields.core.sdf.sdf_composer import (
            UnionField, SmoothUnionField, SubtractionField, SmoothSubtractionField
        )
        if mode == "Subtractive":
            field = SmoothSubtractionField(src, voxel_layer, k=float(k)) if float(k) > 0.0 else SubtractionField(src, voxel_layer)
        else:
            field = SmoothUnionField(src, voxel_layer, k=float(k)) if float(k) > 0.0 else UnionField(src, voxel_layer)

        return {"Field": field}


#: Strokes being painted: {(document name, part name, node id): (the node's `dabs` param, what it
#: builds from instead)} until the stroke is written into its params (`sculpt_strokes`).
live_dabs = {}


def _being_painted(params):
    """True when a node with these params may be the one a stroke is adding to."""
    return any(text == (params.get("dabs") or "") for text, _live in live_dabs.values())


@register_field_node
class SculptStrokesNode(FieldNode):
    """The strokes of analytic brushes on an SDF field, each dab from its brush's formula."""
    node_type = "sculpt_strokes"
    title = "Sculpt Strokes"
    category = "Modify"
    doc = "Adds and carves the strokes of analytic sculpt brushes. Made by the Sculpt Brush."

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {"dabs": ""}

    def reads_outside(self, params):
        return _being_painted(params)

    def build(self, inputs, params, ctx):
        from freecad.fields.core.sdf.sdf.dab_layer import SdfDabLayerField, rows_and_index
        src = inputs.get("Field")
        if src is None:
            raise FieldGraphError("Sculpt Strokes: input Field is not connected")
        live = live_dabs.get(live_dabs_key(ctx.owner, ctx.current_node)) if ctx and live_dabs else None
        try:
            rows, index = live[1] if live else rows_and_index(params.get("dabs") or "")
        except ValueError as e:
            raise FieldGraphError(f"Sculpt Strokes: {e}")
        return {"Field": SdfDabLayerField(src, rows, index) if len(rows) else src}


@register_field_node
class SculptSmoothNode(FieldNode):
    """Places on an SDF field relaxed by the Sculpt Brush's Smooth mode."""
    node_type = "sculpt_smooth"
    title = "Sculpt Smooth"
    category = "Modify"
    doc = "Smooths places on a shape: its strokes, the shape and the joins between. Made by the Sculpt Brush."

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {"dabs": "", "voxel": 0.0}

    def reads_outside(self, params):
        return _being_painted(params)

    def build(self, inputs, params, ctx):
        from freecad.fields.core.sdf.sdf.dab_layer import decode_rows
        from freecad.fields.core.sdf.sdf.smooth_layer import COLUMNS, SdfSmoothedField, SmoothGrid
        src = inputs.get("Field")
        if src is None:
            raise FieldGraphError("Sculpt Smooth: input Field is not connected")
        live = live_dabs.get(live_dabs_key(ctx.owner, ctx.current_node)) if ctx and live_dabs else None
        if live:
            return {"Field": SdfSmoothedField(src, live[1])}
        try:
            rows = decode_rows(params.get("dabs") or "", COLUMNS)
            voxel = float(params.get("voxel") or 0.0)
            if len(rows) and not (np.isfinite(voxel) and voxel > 0.0 and (rows[:, 3] > 0.0).all()
                                  and voxel > 0.02 * float(rows[:, 3].max())):
                raise ValueError("a size that can't be")
        except (TypeError, ValueError) as e:
            raise FieldGraphError(f"Sculpt Smooth: {e}")
        if not len(rows):
            return {"Field": src}
        key = smoothed_key(ctx.owner, ctx.current_node) if ctx else None
        grid = _smoothed.get(key) if key else None
        if grid is None:
            grid = SmoothGrid(src, rows, voxel)
            keep_smoothed(key, grid)
        return {"Field": SdfSmoothedField(src, grid)}


#: The last smoothed grids, {smoothed_key: SmoothGrid}: making one means asking the shape at every
#: voxel, and undo, a pick and every new stroke build the same node again.
_smoothed = collections.OrderedDict()
_SMOOTHED_KEPT = 6


def smoothed_key(owner, node_id, graph=None):
    """What the grid of the `sculpt_smooth` node `node_id` of part `owner` depends on: the node and
    all that feeds it. None when that can't be told, or is more than the graph says."""
    from .branch_graph import branch_key
    try:
        key = branch_key(graph or json.loads(getattr(owner, "FieldGraphJson", "") or "{}"), node_id)
    except (ValueError, TypeError, KeyError) as e:
        fld_logger.debug(f"Sculpt Smooth: no key for {node_id}: {e}")
        return None
    return None if key is None else hash((getattr(getattr(owner, "Document", None), "Name", ""), key))


def keep_smoothed(key, grid):
    """Keep `grid` for `key` (smoothed_key); None keeps nothing."""
    if key is None:
        return
    _smoothed[key] = grid
    _smoothed.move_to_end(key)
    while len(_smoothed) > _SMOOTHED_KEPT:
        _smoothed.popitem(last=False)


def live_dabs_key(owner, node_id):
    """The key of node `node_id` of part `owner` in `live_dabs`."""
    return getattr(getattr(owner, "Document", None), "Name", ""), getattr(owner, "Name", ""), node_id


@register_field_node
class BakeNode(FieldNode):
    """Bakes an analytic SDF field into a discrete 3D voxel grid, real-time or on-demand."""
    reads_document = True
    node_type = "bake"
    input_domains = {"Field": "analytic"}
    output_domain = "voxel"
    title = "Bake"
    category = "Modify"
    doc = "Discretizes an analytic SDF field into a discrete 3D voxel grid."

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {
            "mode": "realtime",
            "storage_key": None,
            "size": None,
            "resolution": [64, 64, 64],
            "placement": None,
            "interpolation": "trilinear",
        }

    def build(self, inputs, params, ctx):
        """_build, then the grid takes its source's surface id (_inherit_surface_id)."""
        out = self._build(inputs, params, ctx)
        _inherit_surface_id(out.get("Field"), inputs.get("Field"))
        return out

    def _build(self, inputs, params, ctx):
        src = inputs.get("Field")
        if src is None:
            raise FieldGraphError("Bake: input Field is not connected")

        mode = params.get("mode", "realtime")
        if mode not in ("realtime", "on_demand"):
            raise FieldGraphError(f"Bake: mode must be 'realtime' or 'on_demand', got {mode!r}")

        res = params.get("resolution", [64, 64, 64])
        res_tuple = _resolution(res, "Bake")

        interp = str(params.get("interpolation", "trilinear")).lower()
        storage_key = params.get("storage_key")
        doc = getattr(ctx, "document", None) if ctx else None
        if not storage_key and ctx and getattr(ctx, "owner", None) and getattr(ctx, "current_node", None):
            storage_key = f"{ctx.owner.Name}_{ctx.current_node}"
        _check_storage_key(storage_key, "Bake")

        from freecad.fields.core.objects import sculpt_store

        if mode == "realtime":
            # Realtime mode: always sample current input; nothing is kept per version
            return {"Field": sample_bake(src, params)}

        # On-demand mode: the grid baked for this node's bake_version, else the saved one,
        # else bake once. Each version's grid is kept, so Undo/Redo move between them.
        version = int(params.get("bake_version", 0))
        if not (doc and storage_key):
            return {"Field": sample_bake(src, params)}
        grid = sculpt_store.bake_grid(doc, storage_key, version)
        if grid is None:
            loaded = sculpt_store.load_grid(doc, storage_key)
            if loaded is not None:
                from freecad.fields.core.sdf.sdf.voxel_field import SdfVoxelField
                data, l_size, l_res = loaded
                grid = SdfVoxelField(
                    size=l_size,
                    resolution=l_res,
                    data=data,
                    interpolation=interp,
                    placement=sample_bake_placement(src, params),
                )
                sculpt_store.put_bake(doc, storage_key, version, grid, dirty=False)
            else:
                grid = sample_bake(src, params)
                sculpt_store.put_bake(doc, storage_key, version, grid)
        elif sculpt_store.cached_grid(doc, storage_key) is not grid:
            # Undo/Redo brought back another version: it is the one a save must write
            sculpt_store.put_bake(doc, storage_key, version, grid)
        return {"Field": grid}


def fitted_voxel_geometry(field):
    """(size, placement) of a voxel grid fitted to `field`: its bounding box plus a margin of
    10 % of the box's diagonal (at least 5 mm) on every side, each side at least 10 mm,
    centred on the box and unrotated. The bake's fit and the sculpt brush's new layer."""
    bb_min, bb_max = field.bounding_box()
    extent = bb_max - bb_min
    margin = max(5.0, extent.Length * 0.10)
    size_tuple = (
        max(float(extent.x + 2 * margin), 10.0),
        max(float(extent.y + 2 * margin), 10.0),
        max(float(extent.z + 2 * margin), 10.0),
    )
    return size_tuple, FreeCAD.Placement((bb_min + bb_max) * 0.5, FreeCAD.Rotation())


def _inherit_surface_id(voxel, src):
    """Give the voxel grid `voxel` the first surface id `src` carries (first_surface_id), so a
    baked or sculpted branch keeps its primitive's colour and pick. Leaves `voxel` alone when
    `src` carries none. Returns `voxel`."""
    from freecad.fields.core.objects.fld_surface_id import first_surface_id, set_surface_id
    from freecad.fields.core.sdf.sdf_constants import SURFACE_ID_UNSET
    if voxel is None or src is None:
        return voxel
    sid = first_surface_id(src)
    if sid < SURFACE_ID_UNSET:
        set_surface_id(voxel, sid)
    return voxel


def _bake_geometry(src, params):
    """(size, placement) of a bake: the node's own when both are set, else fitted to `src`."""
    sz = params.get("size")
    pl_param = params.get("placement")
    if params.get("mode", "realtime") == "realtime" or sz is None or pl_param is None:
        return fitted_voxel_geometry(src)
    try:
        size_tuple = (float(sz[0]), float(sz[1]), float(sz[2]))
    except Exception as e:
        raise FieldGraphError(f"Bake: malformed size: {e}")
    try:
        pl_obj = pl_param if isinstance(pl_param, FreeCAD.Placement) else placement_from_param(pl_param)
    except Exception as e:
        raise FieldGraphError(f"Bake: malformed placement: {e}")
    return size_tuple, pl_obj


def sample_bake_placement(src, params):
    """The placement a bake of `src` under `params` gets."""
    return _bake_geometry(src, params)[1]


def sample_bake(src, params):
    """Sample `src` into a new voxel grid with the bake node's `params`."""
    from freecad.fields.core.sdf.sdf.voxel_field import SdfVoxelField
    res_tuple = _resolution(params.get("resolution", [64, 64, 64]), "Bake")
    size_tuple, pl_obj = _bake_geometry(src, params)
    return SdfVoxelField.from_field(
        source=src,
        size=size_tuple,
        resolution=res_tuple,
        interpolation=str(params.get("interpolation", "trilinear")).lower(),
        placement=pl_obj,
    )


def branch_section_frame(sdf, node_id):
    """The frame a branch is sectioned through: the placement of `param_transform` of the
    branch's first node (`branch_stack(...)[0]`): the Primitive's drawn placement when that is
    a Primitive, else `sdf.Placement`. A copy, orientation only: no scale,
    because `branch_field` is already world-sized."""
    from freecad.fields.core.graph.branch_graph import branch_stack
    graph = json.loads(getattr(sdf, "FieldGraphJson", "") or "{}")
    frame = None
    try:
        from freecad.fields.core.graph.primitive_access import param_transform
        t = param_transform(sdf, branch_stack(graph, node_id)[0])
        frame = None if t is None else t.rigid_placement()
    except ValueError:
        frame = None
    if frame is None:
        p = sdf.Placement
        frame = FreeCAD.Placement(FreeCAD.Vector(p.Base), p.Rotation)
    return frame


def branch_field(sdf, node_id, visited=()):
    """The field of the branch of SDF part `sdf` that starts at `node_id`: its last node
    (`branch_stack(...)[-1]`) built as the document builds it, in world coordinates; None when the branch is empty.
    `visited` seeds the build's `visited_objects`, so a section cycle stops.

    Raises:
        FieldGraphError: `node_id` is not in the graph, or the branch does not build.
    """
    from freecad.fields.core.graph.field_compiler import compile_branch
    from freecad.fields.core.graph.branch_graph import branch_stack
    graph = json.loads(getattr(sdf, "FieldGraphJson", "") or "{}")
    try:
        last = branch_stack(graph, node_id)[-1]
    except ValueError as e:
        raise FieldGraphError(f"branch {node_id!r}: {e}")
    from freecad.fields.core.graph.sdf_parts import part_context, to_world
    result = compile_branch(graph, last, part_context(sdf, visited))
    if result.error:
        raise FieldGraphError(f"branch {node_id!r}: {result.error}")
    return to_world(sdf, result.field)


def finished_field(sdf, node_id, visited=(), frozen_grids=None, graph=None):
    """The shape `node_id` of SDF part `sdf` as it is drawn, in world coordinates: its whole root
    branch (`branch_graph.branch_of`), so with what is cut from it and fused to it, where
    `branch_field` stops below the first Boolean. A part whose branches can't be told apart gives
    the whole part, as `ROOT_ID` does. None when there is no field. `frozen_grids`: see
    `FieldGraphContext`. `graph`: build this graph instead of the part's.

    Raises:
        FieldGraphError: `node_id` draws nothing in the part, or the branch does not build.
    """
    from freecad.fields.core.graph.branch_graph import ROOT_ID, branch_of
    from freecad.fields.core.graph.field_compiler import compile_branch, compile_field_graph
    from freecad.fields.core.graph.sdf_parts import part_context, to_world
    own = graph is None
    if own:
        graph = json.loads(getattr(sdf, "FieldGraphJson", "") or "{}")
    top = ROOT_ID if node_id == ROOT_ID else branch_of(graph, node_id)
    if top is None:
        raise FieldGraphError(f"shape {node_id!r} is not part of what {sdf.Label!r} draws")
    if top == ROOT_ID and own and not frozen_grids:
        return sdf.Proxy.get_sdf_field(sdf)
    ctx = part_context(sdf, visited)
    ctx.frozen_grids = frozen_grids
    result = compile_field_graph(graph, ctx) if top == ROOT_ID else compile_branch(graph, top, ctx)
    if result.error:
        raise FieldGraphError(f"shape {node_id!r}: {result.error}")
    return to_world(sdf, result.field)


def section_profile_of_branch(sdf, node_id, visited=()):
    """The 2D cross-section of the branch of SDF part `sdf` that holds `node_id`, or None
    when the branch has no field.

    The branch is built by branch_field and sectioned through branch_section_frame (see
    Sdf2dSectionOfField for why a world-origin slice cannot work).

    Raises:
        FieldGraphError: the branch does not build.
    """
    from freecad.fields.core.sdf.sdf2d.section_of_field import Sdf2dSectionOfField
    field = branch_field(sdf, node_id, visited)
    if field is None or not hasattr(field, "evaluate_grid"):
        return None
    if hasattr(field, "evaluate_2d_grid"):
        return field  # already a 2D profile
    frame = branch_section_frame(sdf, node_id)
    rot = frame.Rotation
    return Sdf2dSectionOfField(field, origin=frame.Base,
                               ex=rot.multVec(FreeCAD.Vector(1, 0, 0)),
                               ey=rot.multVec(FreeCAD.Vector(0, 1, 0)))


@register_field_node
class FillNode(FieldNode):
    """A closed curve filled to a thin slab: a flat or height-field patch with thickness."""
    reads_document = False
    node_type = "fill"
    output_domain = "analytic"
    title = "Fill"
    category = "Primitives"
    doc = ("Fills a closed curve with a patch and gives it thickness.\n"
           "The curve comes in on the Curve input.\n"
           "tension runs from 0 (thin plate, bulges) to 1 (membrane, taut).\n"
           "centred puts the slab half either side of the patch instead of all on one side.\n"
           "Evaluated in world space from the curve, so a curve edit rebuilds it.")

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Curve", SocketType.CURVE, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {"tension": 1.0, "thickness": 0.1, "centred": False}

    def build(self, inputs, params, ctx):
        curve = inputs.get("Curve")
        if curve is None:
            raise FieldGraphError("Fill: no curve connected")
        if len(curve.splines) != 1:
            raise FieldGraphError(f"Fill: needs one curve, got {len(curve.splines)}; "
                                  "use a shape with one loop")
        spline = curve.splines[0]
        if not spline.closed:
            raise FieldGraphError(f"Fill: '{spline.label or 'the curve'}' is not a closed curve")
        try:
            tension = float(params.get("tension", 1.0))
            thickness = float(params.get("thickness", 0.1))
        except (ValueError, TypeError):
            raise FieldGraphError("Fill: tension and thickness must be numbers")
        if not 0.0 <= tension <= 1.0:
            raise FieldGraphError(f"Fill: tension must be in 0..1, got {tension}")
        if thickness <= 0:
            raise FieldGraphError(f"Fill: thickness must be > 0, got {thickness}")
        node_pl = params.get("placement")
        frame = placement_from_param(node_pl, "Fill") if node_pl is not None else None
        from freecad.fields.core.sdf.sdf_curve_fill_extrusion import SdfCurveFillExtrusionField
        field = SdfCurveFillExtrusionField(
            spline, tension=tension, height=thickness, placement=frame,
            centred=bool(params.get("centred", False)))
        sid = params.get("surface_id")
        if sid is not None:
            from freecad.fields.core.objects.fld_surface_id import set_surface_id
            set_surface_id(field, sid)
        return {"Field": field}


@register_field_node
class ExtrudeNode(FieldNode):
    """Extruded 3D SDF field from a curve: a linear extrusion, a pipe, or a swept profile."""
    reads_document = True
    node_type = "extrude"
    output_domain = "analytic"
    title = "Extrude"
    category = "Primitives"
    doc = ("Extrudes a curve into a 3D solid: linear, pipe, revolve, a swept profile, or a loft.\n"
           "The curve comes in on the Curve input; a loft's curves on the Sections input, in order.\n"
           "A sweep's profile can be a closed curve on the Profile input (profile 'Curve').\n"
           "Evaluated in world space from the curve, ignoring ctx.frame.\n"
           "Placement is the creator's frame (pipe: the curve's centroid; linear: "
           "the profile plane); the field ignores it; modifiers such as Twist "
           "take their frame from it.")

    multi_inputs = frozenset(("Sections",))

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Curve", SocketType.CURVE, None),
                       SocketDef("Profile", SocketType.CURVE, None),
                       SocketDef("Sections", SocketType.CURVE, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {
            "mode": "linear",
            "smooth": False,
            "section_node": "",
            "height": 10.0,
            "centered": False,
            "radius": 5.0,
            "profile": "Rectangle",
            "width": 10.0,
            "profile_height": 6.0,
            "start_scale": 1.0,
            "end_scale": 1.0,
            "twist": 0.0,
            "cap_type": "Flat",
            "axis_base": [0.0, 0.0, 0.0],
            "axis_dir": [0.0, 1.0, 0.0],
        }

    @staticmethod
    def _out(field, params):
        """{"Field": field}, with the node's own surface id when it has one."""
        sid = params.get("surface_id")
        if sid is not None:
            from freecad.fields.core.objects.fld_surface_id import set_surface_id
            set_surface_id(field, sid)
        return {"Field": field}

    def reads_outside(self, params):
        """Only a section profile is read from the owner's graph; curves come in by wire."""
        return params.get("mode") == "sweep" and params.get("profile") == "Section"

    def build(self, inputs, params, ctx):
        mode = params.get("mode", "linear")
        if mode not in ("linear", "pipe", "sweep", "revolve", "loft"):
            raise FieldGraphError(f"Extrude: unknown mode '{mode}'")

        if mode == "loft":
            from freecad.fields.core.sdf.sdf_loft import loft_field
            try:
                field = loft_field([s.splines for s in inputs.get("Sections") or ()],
                                   bool(params.get("smooth", False)))
            except ValueError as e:
                raise FieldGraphError(f"Loft: {e}")
            return self._out(field, params)

        curve = inputs.get("Curve")
        if curve is None:
            raise FieldGraphError("Extrude: no curve connected")
        if not curve.splines:
            raise FieldGraphError("Extrude: the curve is empty")
        if mode in ("pipe", "sweep") and len(curve.splines) != 1:
            raise FieldGraphError(f"Extrude: a {mode} needs one curve, got {len(curve.splines)}; "
                                  "use a shape with one loop")
        spline = curve.splines[0]
        name = spline.label or "the curve"
        doc = getattr(ctx, "document", None) if ctx else None

        if mode == "linear":
            val = params.get("height", 10.0)
            try:
                height = float(val)
            except (ValueError, TypeError):
                raise FieldGraphError(f"Extrude: height must be a number, got {val!r}")
            if height == 0:
                raise FieldGraphError("Extrude: height must not be 0")

            from freecad.fields.core.sdf.sdf_extrusion import linear_extrude_field
            try:
                field = linear_extrude_field(curve.splines, height,
                                             bool(params.get("centered", False)))
            except ValueError as e:
                raise FieldGraphError(f"Extrude: {e} ('{name}')")
            return self._out(field, params)

        elif mode == "pipe":
            val = params.get("radius", 5.0)
            try:
                radius = float(val)
            except (ValueError, TypeError):
                raise FieldGraphError(f"Extrude: radius must be a number, got {val!r}")
            if radius <= 0:
                raise FieldGraphError(f"Extrude: radius must be > 0, got {radius}")

            from freecad.fields.core.sdf.sdf_pipe import SdfPipeField
            segs = list(spline.segments)
            if not segs:
                raise FieldGraphError(f"Extrude: curve '{name}' has no usable 3D segments")
            field = SdfPipeField(segs, radius)
            return self._out(field, params)

        elif mode == "revolve":
            def vec3(key, default):
                val = params.get(key, default)
                try:
                    xs = [float(v) for v in val]
                except (ValueError, TypeError):
                    xs = []
                if len(xs) != 3:
                    raise FieldGraphError(f"Extrude: {key} must be three numbers, got {val!r}")
                return FreeCAD.Vector(*xs)
            base = vec3("axis_base", (0.0, 0.0, 0.0))
            axis = vec3("axis_dir", (0.0, 1.0, 0.0))
            from freecad.fields.core.sdf.sdf_revolution import revolve_curve_field
            try:
                field = revolve_curve_field(curve.splines, base, axis)
            except ValueError as e:
                raise FieldGraphError(f"Revolve '{name}': {e}")
            return self._out(field, params)

        elif mode == "sweep":
            segs = list(spline.segments)
            if not segs:
                raise FieldGraphError(f"Extrude: curve '{name}' has no usable 3D segments")

            profile_type = params.get("profile", "Rectangle")
            from freecad.fields.core.sdf.sdf2d.circle import Sdf2dCircle
            from freecad.fields.core.sdf.sdf2d.box import Sdf2dBox

            if profile_type == "Rectangle":
                w = float(params.get("width", 10.0))
                h = float(params.get("profile_height", params.get("height", 6.0)))
                if w <= 0 or h <= 0:
                    raise FieldGraphError("Extrude: width and profile_height must be > 0")
                profile = Sdf2dBox(size=(w, h))
            elif profile_type == "Circle":
                r = float(params.get("radius", 5.0))
                if r <= 0:
                    raise FieldGraphError("Extrude: radius must be > 0")
                profile = Sdf2dCircle(radius=r)
            elif profile_type == "Section":
                sec_id = params.get("section_node")
                owner = getattr(ctx, "owner", None) if ctx else None
                try:
                    graph = json.loads(getattr(owner, "FieldGraphJson", "") or "{}")
                except ValueError:
                    graph = {}
                from freecad.fields.core.graph.branch_graph import branch_of
                known = {n.get("id") for n in graph.get("nodes", []) if isinstance(n, dict)}
                if not sec_id or sec_id not in known:
                    raise FieldGraphError(
                        f"Extrude: section_node {sec_id!r} is missing from the SDF")
                cur = getattr(ctx, "current_node", None)
                if cur is not None and branch_of(graph, sec_id) == branch_of(graph, cur):
                    raise FieldGraphError(
                        f"Extrude: section_node {sec_id!r} is in the branch this node builds")
                key = f"section:{sec_id}"
                visited = set(getattr(ctx, "visited_objects", None) or ())
                if key in visited:
                    raise FieldGraphError(
                        f"Extrude: section_node {sec_id!r} sections this branch back (a cycle)")
                profile = section_profile_of_branch(owner, sec_id, visited | {key})
                if profile is None:
                    raise FieldGraphError(
                        f"Extrude: section_node {sec_id!r} has no field to section")
            elif profile_type == "Curve":
                prof = inputs.get("Profile")
                if prof is None or len(prof.splines) != 1:
                    raise FieldGraphError(
                        "Extrude: profile 'Curve' needs one closed curve on the Profile input; "
                        "use a shape with one loop")
                from freecad.fields.core.sdf.curve_sampler import closed_spline_profile_2d
                label = prof.splines[0].label or "the profile"
                try:
                    profile = closed_spline_profile_2d(prof.splines[0])
                except ValueError as e:
                    raise FieldGraphError(f"Extrude: profile curve '{label}' {e}")
            else:
                raise FieldGraphError(f"Extrude: unknown profile '{profile_type}'")

            s_scale = float(params.get("start_scale", 1.0))
            e_scale = float(params.get("end_scale", 1.0))
            twist = float(params.get("twist", 0.0))
            cap = str(params.get("cap_type", "Flat"))

            from freecad.fields.core.sdf.sdf_curve_sweep import SdfCurveSweepField
            field = SdfCurveSweepField(
                profile, segs,
                start_scale=s_scale, end_scale=e_scale,
                twist_degrees=twist, cap_type=cap,
                is_closed=spline.closed,
            )
            return self._out(field, params)


@register_field_node
class PartInstanceNode(FieldNode):
    """Another SDF part's whole shape, as an instance. The output is built from that
    part's own-frame cached field (`get_local_sdf_field`), so editing the instanced part changes
    every part that instances it, and a part instanced twice is built once. The node's
    `placement` param places the shape in the instancing part's frame (an
    instance is placed on its own; it never inherits the part's Placement; no param
    is the identity). A part that contains
    this one is refused (a cycle). Its `surface_ids` param renames the part's surface ids to this
    instance's own, so each instance picks, colours and outlines as itself. `"frame": "world"` (a live
    cutter, part_combine.cut_with_part): its `placement` is the instance's world placement,
    wherever the instancing part is placed."""
    reads_document = True
    node_type = "part_instance"
    output_domain = "param"
    title = "Part Instance"
    category = "Input"
    doc = ("Another part's whole shape, kept in step with it.\n"
           "Editing that part changes this one.")

    def __init__(self):
        super().__init__()
        self.inputs = []
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = {"part": ""}

    def domain_for(self, params, document, _visited=None):
        """Output domain of the instanced part (analytic when none)."""
        from .field_domain import object_output_domain
        name = params.get("part")
        return object_output_domain(document, name, _visited) if name else "analytic"

    def build(self, inputs, params, ctx):
        from .modifier_access import is_graph_object
        from .part_combine import contains_part
        name = params.get("part") or ""
        if not name and params.get("source_deleted"):
            raise FieldGraphError(f"Part Instance: source deleted ({params['source_deleted']})")
        if not name:
            raise FieldGraphError("Part Instance: no part specified")
        owner = getattr(ctx, "owner", None)
        doc = getattr(ctx, "document", None) or getattr(owner, "Document", None)
        target = doc.getObject(name) if doc is not None else None
        if target is None or not is_graph_object(target):
            raise FieldGraphError(f"Part Instance: {name!r} is not an SDF part")
        if owner is not None and (target is owner or contains_part(target, owner.Name)):
            raise FieldGraphError(f"Part Instance: {target.Label!r} contains this part (a cycle)")
        # The part's own-frame field: an instance never inherits the part's Placement
        # (AUP-013F); it is placed by its own `placement` param alone (identity: none).
        field = target.Proxy.get_local_sdf_field(target)
        if field is None:
            return {"Field": None}
        data = params.get("placement")
        place = (placement_from_param(data, "Part Instance") if data is not None
                 else FreeCAD.Placement())
        from freecad.fields.core.sdf.affine import Affine
        from freecad.fields.core.sdf.sdf.transform import SdfTransformField
        live_move = None
        if params.get("frame") == "world":
            # A live cutter (part_combine.cut_with_part). AUP-017F: the one place a live
            # cutter reads its part's Placement C (cutter part drives every cut). The cut was
            # made with the owner at Placement A (`anchor`, identity when absent), so in the
            # owner's frame the hole is A^-1 * C, and its world placement is T * A^-1 * C
            # (T = the owner's Placement now): the hole travels with its part. Wrapped even at
            # identity: the output type must not change when the owner is first moved, or
            # changed_region returns None and the whole target rebakes.
            pl = FreeCAD.Placement(getattr(owner, "Placement", FreeCAD.Placement()))
            adata = params.get("anchor")
            anchor = (placement_from_param(adata, "Part Instance") if adata is not None
                      else FreeCAD.Placement())
            cutter_pl = FreeCAD.Placement(target.Placement)
            frame = anchor.inverse().multiply(cutter_pl)
            live_move = pl.multiply(frame)
            field = self._wrapper(owner, ("world", name, repr(frame)), field,
                                  lambda f: SdfTransformField(f, Affine.from_placement(frame)))
        elif not place.isIdentity():
            # Placed in the instancing part's frame. SdfTransformField's value at frame*x is
            # its source's at x.
            field = self._wrapper(owner, ("placed", name, repr(place)), field,
                                  lambda f: SdfTransformField(f, Affine.from_placement(place)))
        from .part_combine import instance_id_pairs
        try:
            pairs = instance_id_pairs(params)
        except ValueError as e:
            raise FieldGraphError(f"Part Instance: {e}")
        if params.get("frame") == "world":
            # Named, so the renderer draws this cut at march time over the part's own-frame
            # volumes, placed by `place` (a per-cut matrix).
            from freecad.fields.core.sdf.sdf.part_ref import SdfPartRefField
            field = self._wrapper(owner, ("ref", name, tuple(sorted(pairs.items())),
                                          repr(live_move)),
                                  field, lambda f: SdfPartRefField(f, pairs, name, live_move))
        elif pairs:
            from freecad.fields.core.sdf.sdf.surface_id_remap import SdfSurfaceIdRemapField
            field = self._wrapper(owner, ("ids", name, tuple(sorted(pairs.items()))), field,
                                  lambda f: SdfSurfaceIdRemapField(f, pairs))
        return {"Field": field}

    @staticmethod
    def _wrapper(owner, key, source, make):
        """`make(source)`, handed back as the same object while `source` is the same object.
        A rebuild of the instancing part makes a fresh wrapper per instance otherwise, so
        the part's old and new fields never share a side and a Boolean's changed_region
        (a live cutter dragged across a big part) sees every instance as changed."""
        proxy = getattr(owner, "Proxy", None)
        if proxy is None:
            return make(source)
        cache = proxy.__dict__.setdefault("_instance_wrappers", {})
        hit = cache.get(key)
        if hit is not None and hit[0] is source:
            return hit[1]
        wrapper = make(source)
        cache[key] = (source, wrapper)
        return wrapper


@register_field_node
class SubgraphInputNode(FieldNode):
    """Feeds the outer Sub-graph node's input field into the inner graph."""
    node_type = "subgraph_input"
    title = "Sub-graph Input"
    category = "Subgraph"
    doc = "The outer field connected to the Sub-graph node."
    is_subgraph_only = True
    output_domain = "input"

    def __init__(self):
        super().__init__()
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]

    def build(self, inputs, params, ctx):
        outer = getattr(ctx, "subgraph_input_field", None)
        if outer is None:
            raise FieldGraphError("Sub-graph Input has no outer field connected.")
        return {"Field": outer}


@register_field_node
class SubgraphNode(FieldNode):
    """A nested field graph evaluated as a single node."""
    node_type = "subgraph"
    title = "Sub-graph"
    category = "Composite"
    doc = "A nested field graph evaluated as a single node."
    output_domain = "param"
    is_subgraph = True

    default_params = {
        "graph": {
            "nodes": [
                {"id": "in", "type": "subgraph_input", "pos": [-240.0, 0.0], "params": {}},
                {"id": "out", "type": "field_output", "pos": [0.0, 0.0], "params": {}},
            ],
            "wires": [
                {"from_node": "in", "from_socket": "Field", "to_node": "out", "to_socket": "Field"}
            ],
        }
    }

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.outputs = [SocketDef("Field", SocketType.FIELD, None)]
        self.default_params = SubgraphNode.default_params

    def domain_for(self, params, document, _visited=None):
        from .field_domain import ANALYTIC, node_domains
        inner = params.get("graph", {}) if isinstance(params, dict) else {}
        if not inner or not isinstance(inner, dict):
            return ANALYTIC
        domains = node_domains(inner, document, _visited)
        for node in inner.get("nodes", []):
            if node.get("type") == "field_output":
                return domains.get(node.get("id"), ANALYTIC)
        return ANALYTIC

    def reads_outside(self, params):
        """When a node of the inner graph is of a kind that can."""
        from .param_expressions import expressions_of
        inner = params.get("graph") or {}
        for n in inner.get("nodes", []):
            cls = FIELD_NODE_REGISTRY.get(n.get("type"))
            if cls is None or expressions_of(n.get("params")) or cls().reads_outside(n.get("params") or {}):
                return True
        return False

    def build(self, inputs, params, ctx):
        from .field_compiler import compile_field_graph
        inner = params.get("graph", {}) if isinstance(params, dict) else {}
        if not inner or not isinstance(inner, dict):
            raise FieldGraphError("Sub-graph: missing inner graph.")

        nodes = {n.get("id"): n for n in inner.get("nodes", []) if isinstance(n, dict)}
        outputs = [nid for nid, n in nodes.items() if n.get("type") == "field_output"]
        if not outputs:
            raise FieldGraphError("Sub-graph: inner graph has no Field Output node.")
        if len(outputs) > 1:
            raise FieldGraphError("Sub-graph: inner graph has more than one Field Output node.")

        has_subgraph_input = any(n.get("type") == "subgraph_input" for n in nodes.values())
        if has_subgraph_input and inputs.get("Field") is None:
            raise FieldGraphError("Sub-graph: outer Field input is not connected.")

        current_depth = getattr(ctx, "depth", 0)
        if current_depth >= 16:
            raise FieldGraphError(f"Sub-graph: recursion depth limit exceeded (depth {current_depth + 1} > 16).")

        from dataclasses import replace
        inner_ctx = replace(
            ctx,
            depth=current_depth + 1,
            subgraph_input_field=inputs.get("Field")
        )

        res = compile_field_graph(inner, inner_ctx)
        if res.error:
            raise FieldGraphError(f"Sub-graph: {res.error}")
        return {"Field": res.field}


@register_field_node
class FieldOutputNode(FieldNode):
    """The graph's result: the field wired here is the object's field."""
    node_type = "field_output"
    title = "Field Output"
    category = "Output"
    doc = "The object's field: the shape everything wired here makes."

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Field", SocketType.FIELD, None)]

    def build(self, inputs, params, ctx):
        return {}


@register_field_node
class CurveOutputNode(FieldNode):
    """The graph's result when the object is a curve: its Shape is drawn from this curve."""
    node_type = "curve_output"
    title = "Curve Output"
    category = "Output"
    doc = "The object's curve. Its Shape is drawn from it, and other graphs can read it."

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Curve", SocketType.CURVE, None)]

    def build(self, inputs, params, ctx):
        return {}


@register_field_node
class PointsOutputNode(FieldNode):
    """The graph's result when the object is a point set."""
    node_type = "points_output"
    title = "Points Output"
    category = "Output"
    doc = "The object's points. Its Shape is drawn from them, and curves can read them."

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Points", SocketType.POINTS, None)]

    def build(self, inputs, params, ctx):
        return {}


@register_field_node
class ParameterNode(FieldNode):
    """Outputs one typed parameter value (float, int, vec3, material, or colour)."""
    node_type = "parameter"
    output_domain = "param"
    title = "Parameter"
    category = "Input"
    doc = "Outputs one typed value (Float, Int, Vec3, or Material) to drive node parameters."

    _SOCKETS = {
        "float": ("Value", SocketType.FLOAT, 0.0),
        "int": ("Value", SocketType.FLOAT, 0),
        "vec3": ("Value", SocketType.VEC3, (0.0, 0.0, 0.0)),
        "material": ("Value", SocketType.MATERIAL, None),
        "color": ("Value", SocketType.COLOR, (1.0, 1.0, 1.0, 1.0)),
    }

    @staticmethod
    def _rgba(raw):
        """`raw` as a clamped (r, g, b, a) tuple; (1, 1, 1, 1) when it is not four numbers."""
        ok = (isinstance(raw, (list, tuple)) and len(raw) == 4
              and all(isinstance(c, (int, float)) and not isinstance(c, bool) for c in raw))
        if not ok:
            return (1.0, 1.0, 1.0, 1.0)
        return tuple(min(1.0, max(0.0, float(c))) for c in raw)

    def __init__(self):
        super().__init__()
        self.inputs = []
        self.outputs = [SocketDef("Value", SocketType.FLOAT, 0.0)]
        self.default_params = {
            "type": "float",
            "value": 0.0,
        }

    def get_outputs(self, params):
        """One Value output, typed by params['type']."""
        ptype = (params or {}).get("type", "float")
        name, stype, default = self._SOCKETS.get(ptype, self._SOCKETS["float"])
        return [SocketDef(name, stype, default)]

    def build(self, inputs, params, ctx):
        ptype = params.get("type", "float")
        val = params.get("value")
        if ptype == "int":
            return int(round(float(0 if val is None else val)))
        if ptype == "vec3":
            if isinstance(val, (list, tuple)) and len(val) == 3:
                return (float(val[0]), float(val[1]), float(val[2]))
            return (0.0, 0.0, 0.0)
        if ptype == "material":
            from freecad.fields.core.render.field_appearance import DEFAULT_MATERIAL
            from freecad.fields.core.render.studio_light import PRESET_NAMES
            from .geometry_values import MaterialValue
            from .material_access import PREFIX
            name = str(val or "")
            if name not in PRESET_NAMES and not name.startswith(PREFIX):
                name = DEFAULT_MATERIAL
            return MaterialValue(name, self._rgba(params.get("color")))
        if ptype == "color":
            return self._rgba(val)
        return float(0.0 if val is None else val)


def primitive_graph(sdf_type, points):
    """The one-node graph a primitive spawns with: Primitive -> Field Output.

    points: local points as sequences of three numbers, `points[0]` the origin.
    """
    return {
        "nodes": [
            {"id": "prim", "type": "primitive",
             "params": {"sdf_type": sdf_type,
                        "points": [[float(p[0]), float(p[1]), float(p[2])] for p in points]}},
            {"id": "out", "type": "field_output", "params": {}},
        ],
        "wires": [{"from_node": "prim", "from_socket": "Field",
                   "to_node": "out", "to_socket": "Field"}],
    }
