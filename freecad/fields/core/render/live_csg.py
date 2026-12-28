# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Split a published field into what a part's volume bakes and what the march does at draw time.

A part's volume depends only on its own shape graph. The field the
registry holds is the exact composed one (CPU evaluate, hit test, mesh and export read it); for
the GPU, `lift` peels off

- `frame`: the Transforms around the shape, its scale included (a per-volume matrix at march time): the part's
  Placement, also kept alone as `placement`, times the shape's own (a primitive's placement);
- `cuts`: Booleans between parts, `Subtraction` / `Intersection` / `SmoothIntersection` whose B
  side is a `SdfPartRefField` (a live cutter), applied at march time over the cutter part's volumes.

What is left, `base`, is the part's own field in its own frame: the only thing baked.
"""
from dataclasses import dataclass, field as dc_field, replace

import FreeCAD

from freecad.fields.core.sdf.affine import Affine
from freecad.fields.core.sdf.sdf.transform import SdfTransformField
from freecad.fields.core.sdf.sdf.part_ref import SdfPartRefField
from freecad.fields.core.sdf.sdf.offset import SdfOffsetField
from freecad.fields.core.sdf.sdf_composer import (
    SubtractionField, IntersectionField, SmoothIntersectionField, UnionField)
from freecad.fields.core.render.field_volumes import CUT_SUBTRACT, CUT_COMMON


#: The most uneven scale (longest axis / shortest) drawn from an unscaled volume. The march
#: steps by the shortest axis' distance, so past this it is slower than a rebake is.
MAX_DRAW_STRETCH = 4.0


def times(a, b):
    """a * b (b applied first); None is the identity. Two Placements give a Placement; an
    Affine (a frame with a scale) on either side gives an Affine."""
    if a is None or b is None:
        return b if a is None else a
    if isinstance(a, Affine) or isinstance(b, Affine):
        return _affine(a).compose(_affine(b))
    return FreeCAD.Placement(a).multiply(b)


def _affine(a):
    return a if isinstance(a, Affine) else Affine.from_placement(a)


def _peel_scale(f):
    """(Affine, source) of the Transforms on top of `f` when at least one scales, nothing
    under them is cut against another part, and the scale is even enough to draw; else
    (None, `f`)."""
    a, g = None, f
    while type(g) is SdfTransformField:
        a, g = (g.affine if a is None else a.compose(g.affine)), g.source
    if a is None or _cut_of(g) is not None or a.max_scale() > MAX_DRAW_STRETCH * a.min_scale():
        return None, f
    return a, g


def inverse(a):
    """The inverse of Placement `a`; None is the identity."""
    return None if a is None else a.inverse()


@dataclass(frozen=True)
class Cut:
    """One draw-time Boolean against the volumes of object `part` (its `.Name`). A cut face
    colours as the cut part, never the cutter, so the cutter's ids play no part. `rounded` is
    the cutter edge fillet the CPU field applies (a Cut with k > 0); the march draws the sharp
    cutter. `move` is the instance's world placement P (FreeCAD.Placement, None: identity): it
    takes the cutter part's own frame to the world."""
    op: int
    k: float
    part: str
    rounded: float = 0.0
    move: object = dc_field(default=None, hash=False)


@dataclass
class Lifted:
    base: object
    frame: object = None                     # base -> world: Placement | Affine (scaled) | None
    placement: object = None                 # the part's Placement in `frame` | None (identity)
    cuts: list = dc_field(default_factory=list)


def _refs(b):
    """[(PartRef, fillet)] when `b` is a live cutter, or a Union of them, else None."""
    if isinstance(b, SdfPartRefField):
        return [(b, 0.0)]
    if isinstance(b, SdfOffsetField) and isinstance(b.source, SdfPartRefField):
        return [(b.source, float(b.distance))]
    if type(b) is UnionField:
        a, c = _refs(b.a), _refs(b.b)
        return None if a is None or c is None else a + c
    return None


def _cut_of(f):
    """([Cut, ...], A side) when `f` is a Boolean against live cutters, else None."""
    t = type(f)
    if t is SubtractionField:
        refs = _refs(f.b)
        if refs is None:
            return None
        return [Cut(CUT_SUBTRACT, 0.0, r.part, fil, r.move) for r, fil in refs], f.a
    if t in (IntersectionField, SmoothIntersectionField):
        if not isinstance(f.b, SdfPartRefField):
            return None
        k = float(getattr(f, "k", 0.0) or 0.0)
        return [Cut(CUT_COMMON, k, f.b.part, move=f.b.move)], f.a
    return None


def ghost_refs(field):
    """[SdfPartRefField, ...] when a ghost's `field` is a live cutter (one PartRef, an Offset of
    one, or a Union of them, under an optional scale-1 root Transform), else None: such a
    ghost draws the cutter part's own volumes, placed by each ref's `move`, and bakes nothing.
    The Offset fillet is dropped (drawn sharp, as a cut is)."""
    placement, f = _part_placement(field)
    frame = placement
    while type(f) is SdfTransformField and f.affine.is_rigid():
        frame, f = times(frame, f.affine.placement()), f.source
    refs = _refs(f)
    if refs is None:
        return None
    if frame is placement:
        return [r for r, _fil in refs]
    carry = times(frame, inverse(placement))     # as in `lift`
    return [SdfPartRefField(r.source, r.mapping, r.part, times(carry, r.move))
            for r, _fil in refs]


def _part_placement(f):
    """(the part's Placement or None, `f` without it)."""
    if type(f) is SdfTransformField and f.is_part_placement and f.affine.is_rigid():
        return f.affine.placement(), f.source
    return None, f


def lift(field):
    """`field` as a `Lifted`. A field with nothing to lift is its own base. Cuts are in draw
    order (innermost Boolean first).

    Every rigid Transform is peeled, above a cut or below it, so a shape bakes in its own
    frame whether or not it is cut or its part has a Placement. A scale is peeled when no cut
    is under it; `frame` is then an Affine."""
    placement, f = _part_placement(field)
    frame = placement
    carry = None        # world move of the shape's own Transforms peeled so far
    cuts = []
    while True:
        if type(f) is SdfTransformField and f.affine.is_rigid():
            frame, f = times(frame, f.affine.placement()), f.source
            carry = times(frame, inverse(placement))
            continue
        got = _cut_of(f)
        if got is None:
            break
        cs, f = got
        if carry is not None:
            # The instance's `move` knows the part's Placement only; the Transforms above
            # this Boolean carry the cutter too.
            cs = [replace(c, move=times(carry, c.move)) for c in cs]
        cuts[:0] = cs
    # A scale is drawn, not baked, like a move: the volume stays the unscaled shape's.
    scale, f = _peel_scale(f)
    return Lifted(base=f, frame=times(frame, scale), placement=placement, cuts=cuts)
