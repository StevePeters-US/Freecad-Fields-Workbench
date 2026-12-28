# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.geometry_values

The values CURVE and POINTS wires carry, the one rule that turns a curve's points and
handles into cubic Bezier segments, and the Part shapes drawn from them.
"""
from dataclasses import dataclass

import FreeCAD

ZERO_HANDLE_MM = 0.001   # a handle closer than this to its point is none: straight there
DEGENERATE_MM = 1e-9     # a segment whose poles all lie within this of p0 is dropped
POINT_MARK_RADIUS = 0.5  # mm; the sphere a point is drawn and picked as


@dataclass(frozen=True)
class Spline:
    """One curve: cubic Bezier segments in world space, each (p0, p1, p2, p3) of (x, y, z).

    label names the curve in messages; it is empty for a spline no object produced.
    """
    segments: tuple
    closed: bool
    label: str = ""


@dataclass(frozen=True)
class CurveSet:
    """What a CURVE wire carries: any number of splines."""
    splines: tuple


@dataclass(frozen=True)
class PointSet:
    """What a POINTS wire carries: world-space (x, y, z) tuples, in order."""
    points: tuple


@dataclass(frozen=True)
class MaterialValue:
    """What a MATERIAL wire carries: a material's name (as a `material` param holds it) and an RGBA tint (0-1;
    alpha below the translucent threshold draws the node as glass)."""
    name: str
    color: tuple = (1.0, 1.0, 1.0, 1.0)


@dataclass(frozen=True)
class TransformValue:
    """What a TRANSFORM wire carries: the map `affine` (local frame -> outer frame)."""
    affine: "Affine"

    @classmethod
    def of(cls, placement, scale=1.0):
        """The map x -> placement(diag(scale) x); `scale` a number or (sx, sy, sz)."""
        from freecad.fields.core.sdf.affine import Affine
        return cls(Affine.from_placement(placement, scale))

    def is_identity(self) -> bool:
        """True when the map moves nothing: an identity placement and scale 1."""
        return self.affine.is_identity()

    def under(self, outer):
        """This frame inside the Placement `outer`: x -> outer(self(x))."""
        from freecad.fields.core.sdf.affine import Affine
        return TransformValue(Affine.from_placement(outer).compose(self.affine))

    def world_point(self, p):
        """The point `p` (a Vector or 3-sequence, in this frame) in the outer frame, a new Vector."""
        return self.affine.apply(p)

    def local_point(self, p):
        """The inverse of world_point; a new Vector."""
        return self.affine.apply_inverse(p)

    def world_length(self, length) -> float:
        """A length in this frame, in the outer frame's millimetres (the smallest scale: the
        same sigma as the field's distance under an uneven scale)."""
        return float(length) * self.affine.min_scale()

    def local_length(self, length) -> float:
        """A length in the outer frame, in this frame's units (by the smallest scale)."""
        return float(length) / self.affine.min_scale()

    def world_placement(self, local):
        """A Placement given in this frame, in the outer frame (its own scale stays 1): the
        rotation composes, the base goes through world_point.

        Raises:
            ValueError: the frame has an uneven scale (the result would be skewed).
        """
        return self.affine.compose(_affine_of(local)).similarity()[0]

    def local_placement(self, world):
        """The inverse of world_placement: the Placement in this frame that world_placement
        maps to `world`. ValueError under an uneven scale."""
        return self.affine.inverse().compose(_affine_of(world)).similarity()[0]

    def matrix(self, inverse=False):
        """The (4,4) float64 matrix of world_point (or of local_point, `inverse=True`)."""
        a = self.affine
        return a.inverse_matrix() if inverse else a.matrix()

    def rigid_placement(self):
        """The frame's origin and orientation as a Placement, its scale dropped. A similarity
        gives its exact Placement; an uneven scale gives the rotation of the polar
        decomposition (the R of L = R * S), so a tool can still draw at the frame."""
        import numpy as np
        try:
            return self.affine.similarity()[0]
        except ValueError:
            m = self.affine.matrix()
            u, _s, vt = np.linalg.svd(m[:3, :3])
            r = u @ vt
            if np.linalg.det(r) < 0.0:
                u[:, -1] = -u[:, -1]
                r = u @ vt
            m[:3, :3] = r
            return FreeCAD.Placement(FreeCAD.Matrix(*[float(v) for v in m.ravel()]))


def _affine_of(placement):
    from freecad.fields.core.sdf.affine import Affine
    return Affine.from_placement(placement)


def compose_transform(card_placement, card_scale, wire=None):
    """The Affine of "card, then wire": x -> W(P_c(diag(s_c) x)).

    The one place a Primitive's card and its wired TransformValue are combined; the compile
    wrap and the Primitive's Transform output both use it. `wire` None gives the card as is.
    `card_scale` is a number or (sx, sy, sz).
    """
    from freecad.fields.core.sdf.affine import Affine
    card = Affine.from_placement(card_placement, card_scale)
    return card if wire is None else wire.affine.compose(card)


def _interp_point(p0, p3, frac):
    """Point at fraction `frac` along the straight segment p0->p3 (tuple of any length)."""
    return tuple(p0[k] + frac * (p3[k] - p0[k]) for k in range(len(p0)))


def _resolve_handle(handle, anchor, to_space, fallback_frac, p0, p3):
    """The transformed handle if it's meaningfully offset from its anchor point,
    else the straight-line fallback at fallback_frac between p0 and p3."""
    if handle is not None and (handle - anchor).Length > ZERO_HANDLE_MM:
        return to_space(handle)
    return _interp_point(p0, p3, fallback_frac)


def segments_from_lists(points, h_in, h_out, closed, to_space):
    """Cubic Bezier segments of a curve, (p0, p1, p2, p3) per span, mapped by `to_space`.

    points, h_in, h_out: Vectors in one frame; to_space maps a Vector to a tuple. A handle
    missing, or within ZERO_HANDLE_MM of its point, makes that end straight (1/3 and 2/3
    along the chord). A closed curve adds the span from the last point back to the first.
    """
    n = len(points)
    if n < 2:
        return []
    segs = []
    for i in range(n if closed else n - 1):
        j = (i + 1) % n
        p0 = to_space(points[i])
        p3 = to_space(points[j])
        h_out_i = h_out[i] if i < len(h_out) else None
        p1 = _resolve_handle(h_out_i, points[i], to_space, 1.0 / 3.0, p0, p3)
        h_in_j = h_in[j] if j < len(h_in) else None
        p2 = _resolve_handle(h_in_j, points[j], to_space, 2.0 / 3.0, p0, p3)
        segs.append((p0, p1, p2, p3))
    return segs


def _is_degenerate(seg):
    p0 = seg[0]
    return all(max(abs(p[k] - p0[k]) for k in range(3)) < DEGENERATE_MM for p in seg[1:])


def curve_set_shape(curve_set, frame):
    """A Part shape of `curve_set` in `frame`'s local coordinates: one Wire per spline,
    a Compound when there are several.

    Local, because FreeCAD applies the object's Placement to its Shape. Every segment is
    an exact Part.BezierCurve, so what is drawn is what the graph's consumers read.
    """
    import Part
    inv = frame.inverse()
    wires = []
    for spline in curve_set.splines:
        edges = []
        for seg in spline.segments:
            if _is_degenerate(seg):
                continue
            bc = Part.BezierCurve()
            bc.setPoles([inv.multVec(FreeCAD.Vector(*p)) for p in seg])
            edges.append(Part.Edge(bc))
        if edges:
            wires.append(Part.Wire(edges))
    if not wires:
        return Part.Shape()
    return wires[0] if len(wires) == 1 else Part.Compound(wires)


def point_set_shape(point_set, frame):
    """A Part shape of `point_set` in `frame`'s local coordinates: a sphere per point.

    A sphere, not a vertex: the curve tool picks an existing point object with
    view.getObjectInfo (curve_tool.py:425-430), and a point object draws Shaded (faces only).
    """
    import Part
    inv = frame.inverse()
    spheres = [Part.makeSphere(POINT_MARK_RADIUS, inv.multVec(FreeCAD.Vector(*p)))
               for p in point_set.points]
    if not spheres:
        return Part.Shape()
    return spheres[0] if len(spheres) == 1 else Part.Compound(spheres)


def shape_of(value, frame):
    """The Part shape of a CurveSet or PointSet in `frame`'s local coordinates."""
    if isinstance(value, CurveSet):
        return curve_set_shape(value, frame)
    if isinstance(value, PointSet):
        return point_set_shape(value, frame)
    raise TypeError(f"shape_of: expected a CurveSet or PointSet, got {type(value).__name__}")
