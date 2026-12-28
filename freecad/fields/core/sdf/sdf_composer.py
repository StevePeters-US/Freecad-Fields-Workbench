# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import FreeCAD
import numpy as np
from freecad.fields.core.sdf.sdf_field import SdfField
from freecad.fields.core.sdf.sdf_constants import SURFACE_ID_UNSET

_GLSL_SMOOTH_UNION = """
float smooth_union(float a, float b, float k) {
    float h = clamp(0.5 + 0.5*(b-a)/k, 0.0, 1.0);
    return mix(b, a, h) - k*h*(1.0-h);
}
"""

_GLSL_SMOOTH_SUBTRACTION = """
float smooth_subtraction(float a, float b, float k) {
    float h = clamp(0.5 - 0.5*(a+b)/k, 0.0, 1.0);
    return mix(a, -b, h) + k*h*(1.0-h);
}
"""

_GLSL_SMOOTH_INTERSECTION = """
float smooth_intersection(float a, float b, float k) {
    float h = clamp(0.5 - 0.5*(b-a)/k, 0.0, 1.0);
    return mix(b, a, h) + k*h*(1.0-h);
}
"""

_GLSL_BOX_DIST = """
float fld_boxd(vec3 q, vec3 c, vec3 h) {
    return length(max(abs(q - c) - h, vec3(0.0)));
}
"""

# Bake cost: bbox culling. A boolean evaluates its second child only where that child's
# padded box can matter at the sample point (ComposerField._emit_culled).
_CULL_PAD_REL = 0.10      # box padding, fraction of the box diagonal
_CULL_PAD_MM = 2.0        # plus this many mm (noise lip, float32 slack)
_CULL_MAX_EXTENT = 1.0e5  # a box this large (or non-finite) culls nothing: plain emit


def _smooth_union_scalar(a, b, k):
    """Polynomial quadratic smooth min(a, b) with blend band width `k` (mm, k > 0).

    Formula:
        h = clamp(0.5 + 0.5 * (b - a) / k, 0.0, 1.0)
        result = mix(b, a, h) - k * h * (1.0 - h)

    Equals ``min(a, b)`` wherever ``|b - a| >= k``, and
    ``min(a, b) - (k - |b - a|)**2 / (4 * k)`` inside ``|b - a| < k``.
    """
    h = max(0.0, min(1.0, 0.5 + 0.5 * (b - a) / k))
    return b * (1.0 - h) + a * h - k * h * (1.0 - h)


def _smooth_union_np(a, b, k):
    """Vectorized polynomial quadratic smooth min(a, b) with band width `k` (mm)."""
    h = np.clip(0.5 + 0.5 * (b - a) / k, 0.0, 1.0)
    return b * (1.0 - h) + a * h - k * h * (1.0 - h)


def _bbox_union(box_a, box_b):
    """Returns the spatial union of two bounding boxes (min_corner, max_corner)."""
    min_a, max_a = box_a
    min_b, max_b = box_b
    return (
        FreeCAD.Vector(min(min_a.x, min_b.x), min(min_a.y, min_b.y), min(min_a.z, min_b.z)),
        FreeCAD.Vector(max(max_a.x, max_b.x), max(max_a.y, max_b.y), max(max_a.z, max_b.z))
    )

def _bbox_intersection(box_a, box_b):
    """Returns the spatial intersection of two bounding boxes (min_corner, max_corner)."""
    min_a, max_a = box_a
    min_b, max_b = box_b
    overlap_min = FreeCAD.Vector(max(min_a.x, min_b.x), max(min_a.y, min_b.y), max(min_a.z, min_b.z))
    overlap_max = FreeCAD.Vector(min(max_a.x, max_b.x), min(max_a.y, max_b.y), min(max_a.z, max_b.z))
    
    # Check if they completely disjoint
    if overlap_min.x > overlap_max.x or overlap_min.y > overlap_max.y or overlap_min.z > overlap_max.z:
        from freecad.fields.core import fld_logger
        fld_logger.debug("Bounding boxes are disjoint in intersection; returning empty bbox.")
        return (FreeCAD.Vector(1e9, 1e9, 1e9), FreeCAD.Vector(-1e9, -1e9, -1e9))
        
    return (overlap_min, overlap_max)

def no_region():
    """The box a `changed_region` returns when nothing changed: inverted, so it encloses nothing."""
    inf = float("inf")
    return FreeCAD.Vector(inf, inf, inf), FreeCAD.Vector(-inf, -inf, -inf)


def is_no_region(box) -> bool:
    """True for the `no_region()` box (a `changed_region` answer of 'nothing changed')."""
    return box[0][0] > box[1][0]


# Boxes of `_change_boxes`: ((x, y, z), (x, y, z)). One may be inside out, by the gap between two
# boxes with nothing in common: grown by the band later it can still turn into a box.

def _grown(box, by):
    return (tuple(box[0][i] - by for i in range(3)), tuple(box[1][i] + by for i in range(3)))


def _boxes_union(boxes):
    return (tuple(min(b[0][i] for b in boxes) for i in range(3)),
            tuple(max(b[1][i] for b in boxes) for i in range(3)))


def _boxes_common(p, q):
    return (tuple(max(p[0][i], q[0][i]) for i in range(3)),
            tuple(min(p[1][i], q[1][i]) for i in range(3)))


def _box_slack(field):
    """How much wider than its box a field's box counts (`CHANGE_MARGIN`)."""
    lip = getattr(field, "lipschitz", None)
    if getattr(field, "reads_distance", False) or (lip is not None and lip() <= 1.05):
        return ComposerField.CHANGE_SLACK
    return ComposerField.CHANGE_MARGIN


def _near_boxes(field, whole):
    """The boxes that hold `field`: of a sweep, those of its pieces, for the box round a bent leg is
    mostly air; of anything else `whole`, its own."""
    pieces = getattr(field, "piece_boxes", None)
    if pieces is None:
        return [whole]
    held = getattr(field, "_pieces", None)
    if held is None:
        held = field._pieces = pieces(48) or [whole]
    return [_grown(p, ComposerField.CHANGE_SLACK) for p in held]


class ComposerField(SdfField):
    """
    Abstract base class for boolean composition fields.
    """
    def __init__(self, field_a: SdfField, field_b: SdfField):
        super().__init__()
        self.a = field_a
        self.b = field_b
        # A sculpt grid is changed in place: the same object is then not the same shape.
        self._versions = tuple(getattr(f, "geometry_version", None) for f in (field_a, field_b))

    def lipschitz(self) -> float:
        return max(self.a.lipschitz(), self.b.lipschitz())

    def scan_bound(self, h: float) -> float:
        return max(self.a.scan_bound(h), self.b.scan_bound(h))

    # How far outside its box a side may read less than the distance to the box (a field whose
    # values are steeper than a distance's), and the slack of one whose values are distances.
    CHANGE_MARGIN, CHANGE_SLACK = 12.0, 1.0
    # The widest band, in mm, of the volumes `changed_region` is asked for (scene_rebuild sets it).
    change_band = 12.0

    def changed_region(self, prev):
        """World box of where this boolean differs from `prev`, but for the band: a stored value is
        clamped to it, so a side counts only where it reads less than the band, which the caller
        adds to the box. None if unknown (the caller
        then rebakes the whole field), or `no_region()` if nothing differs (the caller
        rebakes nothing). Answered when `prev` is the same kind of boolean with
        the same blend: each side that is the same object changed nothing; a changed side
        contributes its own changed_region, or else its old and new boxes. A live cutter
        dragged across a big part rebakes only around the cutter."""
        boxes = self._change_boxes(prev)
        if boxes is None:
            return None
        if not boxes:
            return no_region()   # rebuilt as an equal composition: nothing to rebake
        mn = FreeCAD.Vector(*(min(b[0][i] for b in boxes) for i in range(3)))
        mx = FreeCAD.Vector(*(max(b[1][i] for b in boxes) for i in range(3)))
        if mn.x > mx.x or mn.y > mx.y or mn.z > mx.z:
            return None
        return mn, mx

    def _change_boxes(self, prev):
        """The padded boxes of what changed against `prev`: [] when nothing did, None when
        unknown. A side rebuilt as an equal composition (a nested Union over the same
        parts) contributes only what changed inside it, not its whole box."""
        if type(prev) is not type(self):
            return None
        ks = [float(getattr(f, "k", 0.0) or 0.0) for f in (self, prev)]
        # Two sides are blended where they read less than k apart, which takes up to k / 4 off. So
        # for a blended value below some bound both sides read less than that bound plus 5 k / 4.
        reach = 1.25 * max(ks)
        side = {}       # a side's own box, old and new, made when it is asked for

        def box_of(name):
            if name not in side:
                fs = {id(f): f for f in (getattr(self, name), getattr(prev, name))}.values()
                side[name] = _boxes_union([_grown(f.bounding_box(), _box_slack(f)) for f in fs])
            return side[name]
        boxes = []
        if ks[0] != ks[1] or (getattr(self, "blend_surface_id", None)
                              != getattr(prev, "blend_surface_id", None)):
            boxes.append(_boxes_common(_grown(box_of("a"), reach), _grown(box_of("b"), reach)))
        for i, (name, other) in enumerate((("a", "b"), ("b", "a"))):
            new, old = getattr(self, name), getattr(prev, name)
            same = self._versions[i] == prev._versions[i]
            if new is old and same:
                continue
            if new is old:
                found = None
            elif isinstance(new, ComposerField):
                found = new._change_boxes(old)
            else:
                sub = getattr(new, "changed_region", None)
                box = sub(old) if sub is not None else None
                found = None if box is None else [] if is_no_region(box) else [box]
            if found is None:
                found = [box_of(name)]
            if not found:
                continue
            here = _boxes_union(found)
            if any(here[0][i] > here[1][i] for i in range(3)):
                return None             # a side that says it is nowhere
            boxes.append(here)
            if reach:
                # The blend carries the change on, but only where the other side is near too: a
                # chain of blends does not widen it at the far end of the shape.
                there = {id(f): f for f in (getattr(self, other), getattr(prev, other))}.values()
                boxes += [_boxes_common(_grown(here, reach), _grown(p, reach)) for f in there
                          for p in _near_boxes(f, box_of(other))]
        # Two boxes farther apart than two bands stay nothing when the band is added.
        apart = 2.0 * ComposerField.change_band + 1e-6
        return [b for b in boxes if all(b[0][i] - b[1][i] <= apart for i in range(3))]

    def _near_sides(self, lo, hi, limit):
        """`near` of a union or a blend: what is left of the two sides, put together again."""
        a, b = self.a.near(lo, hi, limit), self.b.near(lo, hi, limit)
        if a is None or b is None:
            return b if a is None else a
        if a is self.a and b is self.b:
            return self
        k = getattr(self, "k", None)
        return type(self)(a, b) if k is None else type(self)(a, b, k)

    def _cull_uniforms(self, ctx, child):
        """Uniform names (centre, half-extent, 1/Lipschitz) of `child`'s padded bounding box,
        or None when the box is unusable (inverted, non-finite, huge, unavailable) and the
        child must be evaluated everywhere. The padded-box distance is a lower bound of the
        child's value at any point, given a conservative `bounding_box()`."""
        try:
            lo, hi = child.bounding_box()
            lo = [float(lo[i]) for i in range(3)]
            hi = [float(hi[i]) for i in range(3)]
            lip = float(child.lipschitz())
        except Exception:
            return None
        if any(v != v or abs(v) > _CULL_MAX_EXTENT for v in lo + hi + [lip]):
            return None
        if any(lo[i] > hi[i] for i in range(3)):
            return None
        diag = sum((hi[i] - lo[i]) ** 2 for i in range(3)) ** 0.5
        pad = _CULL_PAD_REL * diag + _CULL_PAD_MM
        c = tuple(0.5 * (lo[i] + hi[i]) for i in range(3))
        h = tuple(0.5 * (hi[i] - lo[i]) + pad for i in range(3))
        return (ctx.uniform("vec3", c), ctx.uniform("vec3", h),
                ctx.uniform("float", 1.0 / max(1.0, lip)))

    def _emit_culled(self, ctx, point_var, sample, a_expr, cond, early, body):
        """Emit child B behind a box test; None if B cannot be culled.

        `cond` (GLSL over `a`/`a.d` and `bd`, the padded-box distance, a lower bound of B)
        says B cannot change the result; then `early` is returned and B is never
        evaluated. `body` is the full combine with `{B}` standing for B's expression.
        Only outside the box, where B is at least `bd` for certain: the result is then exact
        everywhere, which an Offset or a noise on top relies on (it moves the surface to a
        level inside or outside this one's)."""
        u = self._cull_uniforms(ctx, self.b)
        if u is None:
            return None
        b_expr = (self.b.to_glsl_sample if sample else self.b.to_glsl)(ctx, "q")
        ctx.add_custom_helper("fld_boxd", _GLSL_BOX_DIST)
        ty = "FldSample" if sample else "float"
        fn = ctx.get_unique_name("bool_cull")
        ctx.add_custom_helper(fn, (
            f"{ty} {fn}(vec3 q, {ty} a) {{\n"
            f"    float bd = fld_boxd(q, {u[0]}, {u[1]}) * {u[2]};\n"
            f"    if (bd > 0.0 && {cond}) return {early};\n"
            f"    return {body.replace('{B}', b_expr)};\n"
            f"}}\n"))
        return f"{fn}({point_var}, {a_expr})"

    def preferred_scene_resolution(self, scene_extent):
        res = [f.preferred_scene_resolution(scene_extent)
               for f in (getattr(self, "a", None), getattr(self, "b", None))
               if f is not None and hasattr(f, "preferred_scene_resolution")]
        valid = [r for r in res if r is not None]
        return max(valid) if valid else None

class UnionField(ComposerField):
    """Min(a, b)"""
    def near(self, lo, hi, limit):
        return self._near_sides(lo, hi, limit)

    def to_glsl(self, ctx, point_var="p"):
        a = self.a.to_glsl(ctx, point_var)
        out = self._emit_culled(ctx, point_var, False, a, "bd > a", "a", "min(a, {B})")
        if out is not None:
            return out
        b = self.b.to_glsl(ctx, point_var)
        return f"min({a}, {b})"

    def to_glsl_sample(self, ctx, point_var="p"):
        a = self.a.to_glsl_sample(ctx, point_var)
        out = self._emit_culled(ctx, point_var, True, a, "bd > a.d", "a", "fld_min(a, {B})")
        if out is not None:
            return out
        b = self.b.to_glsl_sample(ctx, point_var)
        return f"fld_min({a}, {b})"

    def evaluate(self, point: FreeCAD.Vector) -> float:
        return min(self.a.evaluate(point), self.b.evaluate(point))

    def evaluate_grid(self, points: np.ndarray) -> np.ndarray:
        return np.minimum(self.a.evaluate_grid(points), self.b.evaluate_grid(points)).astype(np.float32)

    def max_erosion(self) -> float:
        # Both members have to survive the shrink for the composed erosion to be
        # buildable at all, so the pair is capped by the smaller one.
        return min(self.a.max_erosion(), self.b.max_erosion())

    def _eroded_impl(self, distance: float):
        # Approximate. Erosion does not distribute over union -- (A u B) (-) r
        # contains (A(-)r) u (B(-)r) and the two differ across the overlap. Eroding
        # member by member is the behaviour a boolean wants anyway: each shape keeps
        # its own edge radius and the seam between two of them is left to the union.
        a = self.a.eroded(distance)
        b = self.b.eroded(distance)
        if a is None or b is None:
            return None
        return UnionField(a, b)

    def bounding_box(self):
        # Bounding box of a union is the spatial union of both boxes
        return _bbox_union(self.a.bounding_box(), self.b.bounding_box())



class IntersectionField(ComposerField):
    """Max(a, b)"""
    def to_glsl(self, ctx, point_var="p"):
        a = self.a.to_glsl(ctx, point_var)
        # No box shortcut (nor for the smooth one): far from B the result is B's own distance, and
        # nothing cheaper than B gives it. The box distance once stood in, and any Offset or
        # noise on top turned it into solid.
        b = self.b.to_glsl(ctx, point_var)
        return f"max({a}, {b})"

    def to_glsl_sample(self, ctx, point_var="p"):
        a = self.a.to_glsl_sample(ctx, point_var)
        b = self.b.to_glsl_sample(ctx, point_var)
        return f"fld_max({a}, {b})"

    def evaluate(self, point: FreeCAD.Vector) -> float:
        return max(self.a.evaluate(point), self.b.evaluate(point))

    def evaluate_grid(self, points: np.ndarray) -> np.ndarray:
        return np.maximum(self.a.evaluate_grid(points), self.b.evaluate_grid(points)).astype(np.float32)

    def max_erosion(self) -> float:
        return min(self.a.max_erosion(), self.b.max_erosion())

    def _eroded_impl(self, distance: float):
        # Exact: erosion distributes over intersection.
        a = self.a.eroded(distance)
        b = self.b.eroded(distance)
        if a is None or b is None:
            return None
        return IntersectionField(a, b)

    def bounding_box(self):
        # Bounding box of intersection is the spatial intersection of both boxes
        return _bbox_intersection(self.a.bounding_box(), self.b.bounding_box())



class SubtractionField(ComposerField):
    """Max(a, -b). A - B"""
    def near(self, lo, hi, limit):
        # The cutter stays whole: deep inside A it counts from any distance.
        a = self.a.near(lo, hi, limit)
        return self if a is self.a else None if a is None else SubtractionField(a, self.b)

    def to_glsl(self, ctx, point_var="p"):
        a = self.a.to_glsl(ctx, point_var)
        out = self._emit_culled(ctx, point_var, False, a, "bd > -a", "a", "max(a, -({B}))")
        if out is not None:
            return out
        b = self.b.to_glsl(ctx, point_var)
        return f"max({a}, -({b}))"

    def to_glsl_sample(self, ctx, point_var="p"):
        a = self.a.to_glsl_sample(ctx, point_var)
        out = self._emit_culled(ctx, point_var, True, a, "bd > -a.d", "a", "fld_sub(a, {B})")
        if out is not None:
            return out
        b = self.b.to_glsl_sample(ctx, point_var)
        return f"fld_sub({a}, {b})"

    def evaluate(self, point: FreeCAD.Vector) -> float:
        return max(self.a.evaluate(point), -self.b.evaluate(point))

    def evaluate_grid(self, points: np.ndarray) -> np.ndarray:
        return np.maximum(self.a.evaluate_grid(points), -self.b.evaluate_grid(points)).astype(np.float32)

    def max_erosion(self) -> float:
        # B only ever removes material, so it cannot raise the cap; A sets it.
        return self.a.max_erosion()

    def _eroded_impl(self, distance: float):
        # Exact: (A n B') (-) r = (A (-) r) n (B (+) r)'. Erosion distributes over
        # intersection, and complementing turns the erosion of B' into a dilation of
        # B -- which is exact for any field, so B needs no closed form of its own.
        from freecad.fields.core.sdf.sdf.offset import SdfOffsetField
        core = self.a.eroded(distance)
        if core is None:
            return None
        return SubtractionField(core, SdfOffsetField(self.b, float(distance)))

    def bounding_box(self):
        # Subtracting B doesn't extend A's bounding box. We just keep A's bounds.
        return self.a.bounding_box()




_GLSL_XOR = """
float fld_xor_d(float a, float b) {
    return max(min(a, b), -max(a, b));
}
"""


class XorField(ComposerField):
    """Symmetric difference: max(min(a, b), -max(a, b)). Inside exactly one of A and B.

    Always sharp: there is no `k`, and no erosion (erosion does not distribute over XOR),
    so the inherited `max_erosion()` of 0 stands. |value| is min(|a|, |b|), so a surface
    sample belongs to the operand with the smaller |distance| (A on a tie).
    """
    def to_glsl(self, ctx, point_var="p"):
        a = self.a.to_glsl(ctx, point_var)
        ctx.add_custom_helper("fld_xor_d", _GLSL_XOR)
        # Farther from B than from A's surface and outside B: the result is A exactly.
        out = self._emit_culled(ctx, point_var, False, a, "bd > abs(a)", "a", "fld_xor_d(a, {B})")
        if out is not None:
            return out
        b = self.b.to_glsl(ctx, point_var)
        return f"fld_xor_d({a}, {b})"

    def to_glsl_sample(self, ctx, point_var="p"):
        a = self.a.to_glsl_sample(ctx, point_var)
        out = self._emit_culled(ctx, point_var, True, a, "bd > abs(a.d)", "a", "fld_xor(a, {B})")
        if out is not None:
            return out
        b = self.b.to_glsl_sample(ctx, point_var)
        return f"fld_xor({a}, {b})"

    def evaluate(self, point: FreeCAD.Vector) -> float:
        a = self.a.evaluate(point)
        b = self.b.evaluate(point)
        return max(min(a, b), -max(a, b))

    def evaluate_grid(self, points: np.ndarray) -> np.ndarray:
        a = self.a.evaluate_grid(points)
        b = self.b.evaluate_grid(points)
        return np.maximum(np.minimum(a, b), -np.maximum(a, b)).astype(np.float32)

    def bounding_box(self):
        return _bbox_union(self.a.bounding_box(), self.b.bounding_box())


class SmoothComposerField(ComposerField):
    """Abstract base for smooth boolean composition fields with parameter `k` (mm).

    `k` (mm, > 0) is the polynomial smooth-min/max distance-band width, not a
    circular fillet radius. Blending is active only where the two operand SDFs
    satisfy ``|b - a| < k`` (for union/intersection) or ``|a + b| < k`` (for
    subtraction); outside that band the result equals the sharp boolean.
    """
    def __init__(self, field_a: SdfField, field_b: SdfField, k: float, blend_surface_id: int = SURFACE_ID_UNSET):
        super().__init__(field_a, field_b)
        self.k = k
        self.blend_surface_id = blend_surface_id


class SmoothUnionField(SmoothComposerField):
    """Polynomial smooth union of A and B with blend band width `k` (mm).

    Formula:
        h = clamp(0.5 + 0.5 * (b - a) / k, 0.0, 1.0)
        d = mix(b, a, h) - k * h * (1.0 - h)

    Equivalently, ``min(a, b) - (k - |b - a|)**2 / (4 * k)`` where
    ``|b - a| < k``, and exact ``min(a, b)`` where ``|b - a| >= k``.
    At equidistant points (``a == b == s``), ``d = s - k / 4``, so two
    disjoint shapes separated by gap ``g = 2 * s`` bridge once ``k > 2 * g``.
    On a 90-degree concave corner (``a = x, b = y``), the blend meets each
    face tangentially at distance ``k`` with a parabolic diagonal offset of
    ``k * sqrt(2) / 4`` (vs ``r * (sqrt(2) - 1)`` for a circular fillet).

    Bounding-box preservation:
        Because ``d < min(a, b)`` whenever ``|b - a| < k``, any surface point on
        A (``a = 0``) whose distance to B satisfies ``b < k`` becomes negative
        and expands outward. The union bounding box ``bbox(A) U bbox(B)`` is
        preserved when ``k <= d_ext``, where ``d_ext`` is the minimum distance
        from the bounding-box extreme surface points of each operand to the
        other operand. For example, two radius-R spheres separated by center
        distance ``D`` have ``d_ext = sqrt(D**2 + R**2) - R`` at their transverse
        poles (for ``R = 10`` at ``x = +-12``, ``D = 24``, ``d_ext = 16`` mm:
        ``k <= 16`` preserves the 20 mm Y/Z extent, while ``k > 16`` widens it).
    """
    def near(self, lo, hi, limit):
        # A blend takes up to k / 4 off, where the sides read less than k apart.
        return self._near_sides(lo, hi, limit + 1.25 * float(self.k))

    def to_glsl(self, ctx, point_var="p"):
        a = self.a.to_glsl(ctx, point_var)
        k_u = ctx.uniform("float", self.k)
        ctx.add_custom_helper("smooth_union", _GLSL_SMOOTH_UNION)
        out = self._emit_culled(ctx, point_var, False, a, f"bd > a + {k_u}", "a",
                                f"smooth_union(a, {{B}}, {k_u})")
        if out is not None:
            return out
        b = self.b.to_glsl(ctx, point_var)
        return f"smooth_union({a}, {b}, {k_u})"

    def to_glsl_sample(self, ctx, point_var="p"):
        a = self.a.to_glsl_sample(ctx, point_var)
        bid = ctx.surface_id(getattr(self, "blend_surface_id", SURFACE_ID_UNSET))
        k = ctx.uniform("float", float(self.k))
        # Past a.d + k the blend is inactive and the result is A exactly.
        out = self._emit_culled(ctx, point_var, True, a, f"bd > a.d + {k}", "a",
                                f"fld_smin(a, {{B}}, {k}, {bid})")
        if out is not None:
            return out
        b = self.b.to_glsl_sample(ctx, point_var)
        return f"fld_smin({a}, {b}, {k}, {bid})"

    def evaluate(self, point: FreeCAD.Vector) -> float:
        return _smooth_union_scalar(self.a.evaluate(point), self.b.evaluate(point), self.k)

    def evaluate_grid(self, points: np.ndarray) -> np.ndarray:
        return _smooth_union_np(self.a.evaluate_grid(points), self.b.evaluate_grid(points), self.k).astype(np.float32)

    def max_erosion(self) -> float:
        return min(self.a.max_erosion(), self.b.max_erosion())

    def _eroded_impl(self, distance: float):
        a = self.a.eroded(distance)
        b = self.b.eroded(distance)
        if a is None or b is None:
            return None
        return SmoothUnionField(a, b, self.k)

    def bounding_box(self):
        # Exact when k <= d_ext (see class docstring); under-bounds if k widens outer poles.
        return _bbox_union(self.a.bounding_box(), self.b.bounding_box())

    # to_vdb(): inherits base SdfField.to_vdb() which samples evaluate_grid().
    # This preserves the smooth blend — no native VDB smooth CSG exists.


class SmoothSubtractionField(SmoothComposerField):
    """Polynomial smooth A - B with blend band width `k` (mm): ``-smooth_union(-a, b, k)``.

    Formula:
        h = clamp(0.5 - 0.5 * (a + b) / k, 0.0, 1.0)
        d = mix(a, -b, h) + k * h * (1.0 - h)

    Note: ``build_boolean_field`` does not use this for a Boolean Cut
    (which rounds the cutter via ``round_convex_edges`` instead so the cut rim
    stays sharp); this class is used by ``SculptLayerNode`` (``smooth_k``).
    """
    def to_glsl(self, ctx, point_var="p"):
        a = self.a.to_glsl(ctx, point_var)
        k_u = ctx.uniform("float", self.k)
        ctx.add_custom_helper("smooth_subtraction", _GLSL_SMOOTH_SUBTRACTION)
        out = self._emit_culled(ctx, point_var, False, a, f"bd > {k_u} - a", "a",
                                f"smooth_subtraction(a, {{B}}, {k_u})")
        if out is not None:
            return out
        b = self.b.to_glsl(ctx, point_var)
        return f"smooth_subtraction({a}, {b}, {k_u})"

    def to_glsl_sample(self, ctx, point_var="p"):
        a = self.a.to_glsl_sample(ctx, point_var)
        bid = ctx.surface_id(getattr(self, "blend_surface_id", SURFACE_ID_UNSET))
        k = ctx.uniform("float", float(self.k))
        # a + b >= k  =>  h = 0 and the result is A exactly.
        out = self._emit_culled(ctx, point_var, True, a, f"bd > {k} - a.d", "a",
                                f"fld_ssub(a, {{B}}, {k}, {bid})")
        if out is not None:
            return out
        b = self.b.to_glsl_sample(ctx, point_var)
        return f"fld_ssub({a}, {b}, {k}, {bid})"

    def evaluate(self, point: FreeCAD.Vector) -> float:
        a = self.a.evaluate(point)
        b = self.b.evaluate(point)
        h = max(0.0, min(1.0, 0.5 - 0.5 * (a + b) / self.k))
        return a * (1.0 - h) + (-b) * h + self.k * h * (1.0 - h)

    def evaluate_grid(self, points: np.ndarray) -> np.ndarray:
        a = self.a.evaluate_grid(points)
        b = self.b.evaluate_grid(points)
        h = np.clip(0.5 - 0.5 * (a + b) / self.k, 0.0, 1.0)
        return (a * (1.0 - h) + (-b) * h + self.k * h * (1.0 - h)).astype(np.float32)

    def max_erosion(self) -> float:
        return self.a.max_erosion()

    def _eroded_impl(self, distance: float):
        from freecad.fields.core.sdf.sdf.offset import SdfOffsetField
        core = self.a.eroded(distance)
        if core is None:
            return None
        return SmoothSubtractionField(core, SdfOffsetField(self.b, float(distance)), self.k)

    def bounding_box(self):
        return self.a.bounding_box()

    # to_vdb(): inherits base SdfField.to_vdb() which samples evaluate_grid().


class SmoothIntersectionField(SmoothComposerField):
    """Polynomial smooth intersection of A and B with blend band width `k` (mm).

    Formula:
        h = clamp(0.5 - 0.5 * (b - a) / k, 0.0, 1.0)
        d = mix(b, a, h) + k * h * (1.0 - h)

    Equivalently, ``max(a, b) + (k - |b - a|)**2 / (4 * k)`` where
    ``|b - a| < k``, and exact ``max(a, b)`` otherwise. Always ``>= max(a, b)``
    (inward shrink of up to ``k / 4`` at ``a == b``), so it always stays within
    ``bbox(A) & bbox(B)``.
    """
    def to_glsl(self, ctx, point_var="p"):
        a = self.a.to_glsl(ctx, point_var)
        k_u = ctx.uniform("float", self.k)
        ctx.add_custom_helper("smooth_intersection", _GLSL_SMOOTH_INTERSECTION)
        b = self.b.to_glsl(ctx, point_var)
        return f"smooth_intersection({a}, {b}, {k_u})"

    def to_glsl_sample(self, ctx, point_var="p"):
        a = self.a.to_glsl_sample(ctx, point_var)
        bid = ctx.surface_id(getattr(self, "blend_surface_id", SURFACE_ID_UNSET))
        k = ctx.uniform("float", float(self.k))
        b = self.b.to_glsl_sample(ctx, point_var)
        return f"fld_smax({a}, {b}, {k}, {bid})"

    def evaluate(self, point: FreeCAD.Vector) -> float:
        a = self.a.evaluate(point)
        b = self.b.evaluate(point)
        h = max(0.0, min(1.0, 0.5 - 0.5 * (b - a) / self.k))
        return b * (1.0 - h) + a * h + self.k * h * (1.0 - h)

    def evaluate_grid(self, points: np.ndarray) -> np.ndarray:
        a = self.a.evaluate_grid(points)
        b = self.b.evaluate_grid(points)
        h = np.clip(0.5 - 0.5 * (b - a) / self.k, 0.0, 1.0)
        return (b * (1.0 - h) + a * h + self.k * h * (1.0 - h)).astype(np.float32)

    def max_erosion(self) -> float:
        return min(self.a.max_erosion(), self.b.max_erosion())

    def _eroded_impl(self, distance: float):
        a = self.a.eroded(distance)
        b = self.b.eroded(distance)
        if a is None or b is None:
            return None
        return SmoothIntersectionField(a, b, self.k)

    def bounding_box(self):
        return _bbox_intersection(self.a.bounding_box(), self.b.bounding_box())

    # to_vdb(): inherits base SdfField.to_vdb() which samples evaluate_grid().


def round_convex_edges(field: SdfField, radius: float):
    """Return `field` with every convex edge rounded to `radius` mm, or None if the
    field has no exact erosion.

    This is a morphological opening: shrink the shape by r, then dilate it by r.
    The dilation is the half that does the work -- the r-level set of an exact SDF
    is already a fillet of radius r around every convex corner -- and the erosion
    is what puts the faces back where they started. Both halves have to be exact
    or they cancel, which is why the shrink goes through `eroded()` rather than
    adding r to the distance.

    Concave edges are untouched. A cutter rounded this way leaves a cavity whose
    internal corners carry the radius while the rim where it breaks the surface
    stays sharp -- the same edges a corner-radius end mill would leave.

    The radius is clamped to `field.max_erosion()`: asking for 3 mm inside a 4 mm
    slot gives the 2 mm stadium that a 4 mm cutter actually cuts, not an over-wide
    one.
    """
    from freecad.fields.core.sdf.sdf.offset import SdfOffsetField
    r = float(radius)
    if r <= 0.0:
        return field
    cap = field.max_erosion()
    if cap <= 0.0:
        return None
    r = min(r, cap)
    # The same cutter rounded alike is the same object: a boolean built again over it then sees
    # that this side did not change.
    key = (r, getattr(field, "geometry_version", None))
    held = getattr(field, "_rounded", None)
    if held is not None and held[0] == key:
        return held[1]
    core = field.eroded(r)
    out = None if core is None else SdfOffsetField(core, r)
    field._rounded = (key, out)
    return out
