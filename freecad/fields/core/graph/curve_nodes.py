# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.curve_nodes

Nodes whose wires carry curves and points: a point object's position, the shared
points a curve reads, and the Bezier curve through them.
"""
import FreeCAD

from freecad.fields.core.gui.node_editor.nodes.base import SocketDef, SocketType
from .field_node import FieldGraphError, FieldNode, register_field_node
from .geometry_values import CurveSet, PointSet, Spline, segments_from_lists


def _frame(ctx):
    frame = getattr(ctx, "frame", None) if ctx else None
    return frame.rigid_placement() if frame is not None else FreeCAD.Placement()


def _vec(p, what):
    try:
        return FreeCAD.Vector(float(p[0]), float(p[1]), float(p[2]))
    except (TypeError, ValueError, IndexError):
        raise FieldGraphError(f"Bezier Curve: {what} entry {p!r} is not three numbers")


def _tuple(v):
    return (v.x, v.y, v.z)


@register_field_node
class PointNode(FieldNode):
    """The owning object's position as one point."""
    node_type = "point"
    title = "Point"
    category = "Curves"
    output_domain = "analytic"
    doc = "The object's position (its Placement) as one point."

    def __init__(self):
        super().__init__()
        self.inputs = []
        self.outputs = [SocketDef("Points", SocketType.POINTS, None)]
        self.default_params = {}

    def build(self, inputs, params, ctx):
        return {"Points": PointSet((_tuple(_frame(ctx).Base),))}


@register_field_node
class ObjectPointsNode(FieldNode):
    """The positions of named point objects, in order."""
    reads_document = True
    node_type = "object_points"
    title = "Object Points"
    category = "Curves"
    output_domain = "analytic"
    doc = ("The positions of the named point objects, in order.\n"
           "Moving one moves every curve that reads it.")

    def __init__(self):
        super().__init__()
        self.inputs = []
        self.outputs = [SocketDef("Points", SocketType.POINTS, None)]
        self.default_params = {"objects": []}

    def build(self, inputs, params, ctx):
        doc = getattr(ctx, "document", None) if ctx else None
        if doc is None:
            raise FieldGraphError("Object Points: no document in context")
        from .points_access import is_point_object, point_position
        pts = []
        for name in params.get("objects") or []:
            if not name and params.get("source_deleted"):
                raise FieldGraphError(f"Object Points: source deleted ({params['source_deleted']})")
            obj = doc.getObject(name)
            if obj is None:
                raise FieldGraphError(f"Object Points: {name!r} not found")
            if not is_point_object(obj):
                raise FieldGraphError(f"Object Points: {name!r} is not a point object")
            pts.append(_tuple(point_position(obj)))
        return {"Points": PointSet(tuple(pts))}


@register_field_node
class BezierCurveNode(FieldNode):
    """A curve through its points, with a handle on each side of each point."""
    node_type = "bezier_curve"
    title = "Bezier Curve"
    category = "Curves"
    output_domain = "analytic"
    doc = ("A curve through its points with a handle each side of each point.\n"
           "Points come from the Points input when wired, else from its own list.\n"
           "A handle is an offset from its point, in the object's frame; a zero offset is straight.")

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Points", SocketType.POINTS, None)]
        self.outputs = [SocketDef("Curve", SocketType.CURVE, None)]
        self.default_params = {"points": [], "in_offsets": [], "out_offsets": [],
                               "point_types": [], "handle_types": [], "closed": False}

    def build(self, inputs, params, ctx):
        pl = _frame(ctx)
        wired = inputs.get("Points")
        if wired is not None:
            inv = pl.inverse()
            local = [inv.multVec(FreeCAD.Vector(*p)) for p in wired.points]
        else:
            local = [_vec(p, "points") for p in params.get("points") or []]
        if len(local) < 2:
            raise FieldGraphError(f"Bezier Curve: needs at least 2 points, got {len(local)}")
        # A missing offset (past the end of its list) is zero: the handle sits on its point.
        zero = FreeCAD.Vector()
        off_in = [_vec(p, "in_offsets") for p in params.get("in_offsets") or []]
        off_out = [_vec(p, "out_offsets") for p in params.get("out_offsets") or []]
        h_in = [p + (off_in[i] if i < len(off_in) else zero) for i, p in enumerate(local)]
        h_out = [p + (off_out[i] if i < len(off_out) else zero) for i, p in enumerate(local)]
        closed = bool(params.get("closed", False))
        segs = segments_from_lists(local, h_in, h_out, closed, lambda v: _tuple(pl.multVec(v)))
        return {"Curve": CurveSet((Spline(tuple(segs), closed),))}
