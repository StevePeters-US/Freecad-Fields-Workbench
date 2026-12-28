# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.curve_access

The only code that reads or writes a curve object's nodes. A curve object is a geometry
graph object whose graph is `bezier_curve` --Curve--> `curve_output`, plus, when its
control points are shared point objects, `object_points` --Points--> `bezier_curve`.

Points are in the object's local frame (its Placement). Shared points live on their point
objects in world space; read_curve maps them into the frame. A handle is stored as an offset
from its own point (`in_offsets`/`out_offsets`), so it moves with the point; CurveData keeps
absolute local handle positions. Tools go through this module, never through FieldGraphJson
directly.
"""
import json
from dataclasses import dataclass, field

import FreeCAD

from freecad.fields.core import fld_logger

CURVE_ID, OUT_ID, POINTS_ID = "curve", "out", "pts"

# Shared points closer than this (mm, in the curve frame) are the same point.
POINT_TOL = 1e-9


@dataclass
class CurveData:
    """A curve's editable state, in the object's frame.

    points, h_in, h_out: Vectors, one per point. p_types: one int per point.
    h_types: two ints per point (In, Out). nodes: the shared point objects, [] when inline.
    """
    points: list
    h_in: list
    h_out: list
    p_types: list
    h_types: list
    closed: bool
    nodes: list = field(default_factory=list)


def _vec(p):
    return FreeCAD.Vector(float(p[0]), float(p[1]), float(p[2]))


def _lst(v):
    return [float(v.x), float(v.y), float(v.z)]


def _offsets(handles, points, what):
    """Each handle minus its point, as [x,y,z] lists; the lengths must match.

    Raises:
        ValueError: the handle and point counts differ.
    """
    if len(handles) != len(points):
        raise ValueError(f"{what}: {len(handles)} handles for {len(points)} points")
    return [_lst(h - pt) for h, pt in zip(handles, points)]


def _graph_of(obj):
    from freecad.fields.core.objects.fld_geometry_graph_object import FldGeometryGraphProxy
    if not isinstance(getattr(obj, "Proxy", None), FldGeometryGraphProxy):
        return None
    try:
        graph = json.loads(getattr(obj, "FieldGraphJson", "") or "{}")
    except ValueError as e:
        fld_logger.debug(f"curve_access: FieldGraphJson is not valid JSON: {e}")
        return None
    return graph if isinstance(graph, dict) else None


def _has_wire(wires, fn, fs, tn, ts):
    return any(isinstance(w, dict) and w.get("from_node") == fn and w.get("from_socket") == fs
               and w.get("to_node") == tn and w.get("to_socket") == ts for w in wires)


def _curve_nodes(graph):
    """(bezier_curve node, object_points node or None) of a curve graph, else None."""
    if graph is None:
        return None
    nodes, wires = graph.get("nodes"), graph.get("wires")
    if not isinstance(nodes, list) or not isinstance(wires, list):
        return None
    if not all(isinstance(n, dict) for n in nodes):
        return None
    curves = [n for n in nodes if n.get("type") == "bezier_curve"]
    outs = [n for n in nodes if n.get("type") == "curve_output"]
    pts = [n for n in nodes if n.get("type") == "object_points"]
    if len(curves) != 1 or len(outs) != 1 or len(pts) > 1 or len(nodes) != 2 + len(pts):
        return None
    curve, out = curves[0], outs[0]
    if not isinstance(curve.get("params"), dict):
        return None
    if not _has_wire(wires, curve.get("id"), "Curve", out.get("id"), "Curve"):
        return None
    if not pts:
        return curve, None
    if not isinstance(pts[0].get("params"), dict):
        return None
    if not _has_wire(wires, pts[0].get("id"), "Points", curve.get("id"), "Points"):
        return None
    return curve, pts[0]


def is_curve_object(obj) -> bool:
    """True for a curve object."""
    return _curve_nodes(_graph_of(obj)) is not None


def curve_nodes(obj) -> list:
    """The shared point objects of a curve object, in order (None for a missing one);
    [] when its points are inline or it is not a curve object."""
    parts = _curve_nodes(_graph_of(obj))
    if parts is None or parts[1] is None:
        return []
    doc = getattr(obj, "Document", None)
    if doc is None:
        return []
    return [doc.getObject(n) for n in parts[1]["params"].get("objects") or []]


def read_curve(obj):
    """The CurveData of a curve object, else None. Shared points are read from their objects."""
    parts = _curve_nodes(_graph_of(obj))
    if parts is None:
        return None
    curve, pts_node = parts
    p = curve["params"]
    nodes = curve_nodes(obj) if pts_node is not None else []
    if pts_node is not None:
        from .points_access import point_position
        inv = obj.Placement.inverse()
        points = [inv.multVec(point_position(n)) for n in nodes if n is not None]
    else:
        points = [_vec(v) for v in p.get("points") or []]
    off_in = [_vec(v) for v in p.get("in_offsets") or []]
    off_out = [_vec(v) for v in p.get("out_offsets") or []]
    zero = FreeCAD.Vector()
    return CurveData(
        points=points,
        h_in=[pt + (off_in[i] if i < len(off_in) else zero) for i, pt in enumerate(points)],
        h_out=[pt + (off_out[i] if i < len(off_out) else zero) for i, pt in enumerate(points)],
        p_types=[int(t) for t in p.get("point_types") or []],
        h_types=[int(t) for t in p.get("handle_types") or []],
        closed=bool(p.get("closed", False)),
        nodes=nodes,
    )


def write_curve(obj, points=None, h_in=None, h_out=None, p_types=None, h_types=None,
                closed=None, nodes=None) -> bool:
    """Apply the given fields; assign FieldGraphJson once, and only on a change.

    nodes: the shared point objects, or [] to make the points inline (the current points
    are kept); None keeps the current choice. points: local Vectors. On a curve with shared
    points each changed point moves its point object (world = Placement * local); otherwise
    they are stored in the node. Returns whether anything was assigned.

    Raises:
        ValueError: `obj` is not a curve object, or `points` and the shared points differ
            in length.
    """
    graph = _graph_of(obj)
    if _curve_nodes(graph) is None:
        raise ValueError(f"{getattr(obj, 'Label', obj)!r} is not a curve object")
    if nodes is not None and not nodes and points is None and _curve_nodes(graph)[1] is not None:
        points = read_curve(obj).points   # going inline: keep where the points are
    # Handles are stored as offsets from the points of this call, else from the current ones.
    # Read before the graph changes, so the current points are the ones before this call.
    base = points
    if base is None and (h_in is not None or h_out is not None):
        base = read_curve(obj).points
    new = json.loads(json.dumps(graph))
    curve, pts_node = _curve_nodes(new)
    p = curve["params"]
    if nodes is not None:
        new["nodes"] = [n for n in new["nodes"] if n.get("type") != "object_points"]
        new["wires"] = [w for w in new["wires"]
                        if not (w.get("to_node") == curve["id"] and w.get("to_socket") == "Points")]
        pts_node = None
        names = [n.Name for n in nodes]
        if names:
            pts_node = {"id": POINTS_ID, "type": "object_points", "params": {"objects": names}}
            new["nodes"].append(pts_node)
            new["wires"].append({"from_node": POINTS_ID, "from_socket": "Points",
                                 "to_node": curve["id"], "to_socket": "Points"})
            p["points"] = []
    moved = False
    if points is not None:
        if pts_node is not None:
            doc = obj.Document
            shared = [doc.getObject(n) for n in pts_node["params"]["objects"]]
            if len(shared) != len(points):
                raise ValueError(f"{getattr(obj, 'Label', obj)!r}: {len(points)} points "
                                 f"for {len(shared)} shared point objects")
            from .points_access import point_position, write_point
            inv = obj.Placement.inverse()
            for node, local in zip(shared, points):
                # Compare in the curve's frame: reading a shared point maps it through
                # inv(Placement), so an unchanged point comes back a few ULP off and an exact
                # Placement compare would call it moved.
                if node is None or (inv.multVec(point_position(node)) - local).Length <= POINT_TOL:
                    continue
                if write_point(node, obj.Placement.multVec(local)):
                    moved = True
        else:
            p["points"] = [_lst(v) for v in points]
    if h_in is not None:
        p["in_offsets"] = _offsets(h_in, base, "in handles")
    if h_out is not None:
        p["out_offsets"] = _offsets(h_out, base, "out handles")
    if p_types is not None:
        p["point_types"] = [int(t) for t in p_types]
    if h_types is not None:
        p["handle_types"] = [int(t) for t in h_types]
    if closed is not None:
        p["closed"] = bool(closed)
    if new == graph:
        return moved
    obj.FieldGraphJson = json.dumps(new)
    if nodes is not None:
        from freecad.fields.core.objects.fld_sdf_graph_object import sync_graph_inputs
        sync_graph_inputs(obj, new)
    return True


def create_curve_object(name, points=None, nodes=None, h_in=None, h_out=None, p_types=None,
                        h_types=None, closed=False, placement=None, doc=None):
    """A curve object over `nodes` (shared point objects) or `points` (local Vectors).

    A missing handle defaults to its point (straight there); a missing type to 0.
    """
    placement = placement or FreeCAD.Placement()
    if nodes:
        from .points_access import point_position
        inv = placement.inverse()
        local = [inv.multVec(point_position(n)) for n in nodes]
    else:
        local = [FreeCAD.Vector(v) for v in (points or [])]
    n = len(local)

    def pick(values, i, default):
        if values is not None and i < len(values) and values[i] is not None:
            return values[i]
        return default

    hi = [pick(h_in, i, local[i]) for i in range(n)]
    ho = [pick(h_out, i, local[i]) for i in range(n)]
    graph = {
        "nodes": [
            {"id": CURVE_ID, "type": "bezier_curve", "params": {
                "points": [] if nodes else [_lst(v) for v in local],
                "in_offsets": _offsets(hi, local, "in handles"),
                "out_offsets": _offsets(ho, local, "out handles"),
                "point_types": [int(pick(p_types, i, 0)) for i in range(n)],
                "handle_types": [int(pick(h_types, i, 0)) for i in range(2 * n)],
                "closed": bool(closed)}},
            {"id": OUT_ID, "type": "curve_output", "params": {}},
        ],
        "wires": [{"from_node": CURVE_ID, "from_socket": "Curve",
                   "to_node": OUT_ID, "to_socket": "Curve"}],
    }
    if nodes:
        graph["nodes"].append({"id": POINTS_ID, "type": "object_points",
                               "params": {"objects": [o.Name for o in nodes]}})
        graph["wires"].append({"from_node": POINTS_ID, "from_socket": "Points",
                               "to_node": CURVE_ID, "to_socket": "Points"})
    from freecad.fields.core.objects.fld_geometry_graph_object import (
        create_geometry_graph_object)
    return create_geometry_graph_object(name, graph, placement=placement, doc=doc)


def release_curve(sdf, node_id):
    """The way back from `embed_curves`: Bezier Curve node `node_id` of `sdf` becomes an Object Input
    of a new curve object in the same place. Returns the object. The caller owns the transaction
    and the recompute. Raises ValueError when it is no such node or its points come by wire."""
    graph = json.loads(sdf.FieldGraphJson or "{}")
    node = next((n for n in graph.get("nodes", []) if n.get("id") == node_id), None)
    if node is None or node.get("type") != "bezier_curve":
        raise ValueError(f"{node_id!r} is not a Bezier Curve node")
    if any(w.get("to_node") == node_id for w in graph.get("wires", [])):
        raise ValueError("the curve's points come from another node")
    p = node.get("params") or {}
    points = [_vec(v) for v in p.get("points") or []]
    if len(points) < 2:
        raise ValueError("the curve has fewer than two points")

    def handles(key):
        offs = [_vec(v) for v in p.get(key) or []]
        return [pt + offs[i] if i < len(offs) else pt for i, pt in enumerate(points)]
    obj = create_curve_object(
        p.get("label") or "Curve", points=points, h_in=handles("in_offsets"),
        h_out=handles("out_offsets"), p_types=p.get("point_types"), h_types=p.get("handle_types"),
        closed=bool(p.get("closed", False)), placement=FreeCAD.Placement(sdf.Placement),
        doc=sdf.Document)
    node["type"], node["params"] = "object_input", {"object_name": obj.Name}
    from freecad.fields.core.objects.fld_sdf_graph_object import sync_graph_inputs
    sdf.FieldGraphJson = json.dumps(graph)
    sync_graph_inputs(sdf, graph)
    sdf.touch()
    return obj


def embed_curves(sdf, node_ids=None) -> list:
    """Move the curves SDF part `sdf` reads into its own graph: each Object Input naming a curve
    object (or those of `node_ids`) becomes a Bezier Curve node with the curve's points, in the
    same place, and the object is deleted when nothing else uses it. Returns the ids of those
    nodes. The caller owns the transaction and the recompute."""
    graph = json.loads(sdf.FieldGraphJson or "{}")
    doc, done, curves = sdf.Document, [], []
    for node in graph.get("nodes", []):
        if node.get("type") != "object_input" or (node_ids is not None and node["id"] not in node_ids):
            continue
        obj = doc.getObject((node.get("params") or {}).get("object_name") or "")
        data = read_curve(obj) if obj is not None else None
        if data is None:
            continue
        stored = _curve_nodes(_graph_of(obj))[0]["params"]
        to_part = sdf.Placement.inverse().multiply(obj.Placement)       # curve to part frame
        turned = lambda vs: [_lst(to_part.Rotation.multVec(_vec(v))) for v in vs or []]
        node["type"] = "bezier_curve"
        node["params"] = dict(stored, label=obj.Label, points=[_lst(to_part.multVec(p)) for p in data.points],
                              in_offsets=turned(stored.get("in_offsets")),
                              out_offsets=turned(stored.get("out_offsets")))
        done.append(node["id"])
        if obj not in curves:
            curves.append(obj)
    if not done:
        return []
    from freecad.fields.core.objects.fld_sdf_graph_object import sync_graph_inputs
    sdf.FieldGraphJson = json.dumps(graph)
    sync_graph_inputs(sdf, graph)
    sdf.touch()
    used = {o.Name for other in doc.Objects for o in getattr(other, "GraphInputs", None) or []}
    for obj in curves:
        if obj.Name not in used:
            doc.removeObject(obj.Name)
    return done


def is_curve_source(obj) -> bool:
    """True for anything a solid can be built from: a curve object or a 2D shape."""
    from .shape_2d_access import is_shape_2d
    return is_curve_object(obj) or is_shape_2d(obj)


def source_loops(obj) -> tuple:
    """(number of loops, whether all are closed) of a curve source. A 2D shape answers from
    its drawn Shape, else from its graph.

    Raises:
        ValueError: `obj` is not a curve source, or its 2D graph does not build.
    """
    from .shape_2d_access import is_shape_2d
    if is_shape_2d(obj):
        wires = getattr(getattr(obj, "Shape", None), "Wires", None)
        if wires:
            return len(wires), all(w.isClosed() for w in wires)
        splines = curve_splines(obj)
        return len(splines), all(s.closed for s in splines)
    data = read_curve(obj)
    if data is None:
        raise ValueError(f"{getattr(obj, 'Label', obj)!r} is not a curve or a 2D shape")
    return 1, bool(data.closed)


def curve_splines(obj) -> list:
    """The world-space Splines of a curve source: one for a curve object, one per loop for a
    2D shape.

    Raises:
        ValueError: `obj` is neither, or its graph did not build.
    """
    from .shape_2d_access import is_shape_2d, shape_2d_splines
    if is_shape_2d(obj):
        return shape_2d_splines(obj)
    return [_curve_object_spline(obj)]


#: Two handles this close to opposite directions make a smooth (tangent) point.
_SMOOTH_COS = -0.9999


def curve_from_spline(spline, placement, name, doc=None):
    """A curve object in `placement`'s frame through the joints of the world-space `spline`:
    one point per joint, a straight segment with no handles, a corner left a corner."""
    inv = placement.inverse()
    segs = [[inv.multVec(_vec(p)) for p in seg] for seg in spline.segments]
    segs = [s for s in segs if max((p - s[0]).Length for p in s[1:]) > POINT_TOL]
    points = [s[0] for s in segs]
    if segs and not spline.closed:
        points.append(segs[-1][3])
    n = len(points)
    h_in, h_out = [None] * n, [None] * n
    for i, (p0, p1, p2, p3) in enumerate(segs):
        third = (p3 - p0) * (1.0 / 3.0)
        if (p1 - (p0 + third)).Length > 1e-6 or (p2 - (p3 - third)).Length > 1e-6:
            h_out[i], h_in[(i + 1) % n] = p1, p2
    p_types = []
    for i in range(n):
        a = None if h_in[i] is None else h_in[i] - points[i]
        b = None if h_out[i] is None else h_out[i] - points[i]
        smooth = (a is not None and b is not None and a.Length > 0 and b.Length > 0
                  and a.dot(b) / (a.Length * b.Length) < _SMOOTH_COS)
        p_types.append(0 if smooth else 2)     # Tangent, else Custom (curve_gizmo)
    return create_curve_object(name, points=points, h_in=h_in, h_out=h_out, p_types=p_types,
                               closed=spline.closed, placement=placement, doc=doc)


def curve_spline(obj):
    """The one world-space Spline of a curve source.

    Raises:
        ValueError: as curve_splines, or a 2D shape with more than one loop.
    """
    splines = curve_splines(obj)
    if len(splines) != 1:
        raise ValueError(f"'{obj.Label}' has {len(splines)} loops; use a shape with one loop")
    return splines[0]


def _curve_object_spline(obj):
    """The world-space Spline of curve object `obj`, labelled with its Label.

    Raises:
        ValueError: `obj` is not a curve object, or its graph did not build.
    """
    import dataclasses
    from .field_compiler import compile_field_graph
    from .field_node import FieldGraphContext
    graph = _graph_of(obj)
    if graph is None or not is_curve_object(obj):
        raise ValueError(f"{getattr(obj, 'Label', obj)!r} is not a curve object")
    from .geometry_values import TransformValue
    ctx = FieldGraphContext(frame=TransformValue.of(obj.Placement), document=obj.Document, owner=obj)
    res = compile_field_graph(graph, ctx, output_type="curve_output")
    if res.error:
        raise ValueError(f"{obj.Label}: {res.error}")
    return dataclasses.replace(res.field.splines[0], label=obj.Label)
