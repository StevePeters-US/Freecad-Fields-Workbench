# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.field_tree_to_graph

The converter's field tree (convert_csg_to_sdf) as a graph. Each field class with a row in
the table below becomes one node. A subtree with no row, or with a row it cannot map (an
off-axis cylinder), becomes one `shape_source` node when its root field carries the source
tag (SOURCE_OBJECT_ATTR); otherwise its parent is the one that falls back, and an untagged
top-level field is an error.
"""
import itertools

from freecad.fields.core.sdf.sdf_csg_convert import SOURCE_OBJECT_ATTR
from freecad.fields.core.sdf.sdf.box import SdfBoxField
from freecad.fields.core.sdf.sdf.sphere import SdfSphereField
from freecad.fields.core.sdf.sdf.cylinder import SdfCylinderField
from freecad.fields.core.sdf.sdf.torus import SdfTorusField
from freecad.fields.core.sdf.sdf.plane import SdfPlaneField
from freecad.fields.core.sdf.sdf.offset import SdfOffsetField
from freecad.fields.core.sdf.sdf.cage import SdfCageField
from freecad.fields.core.sdf.sdf_composer import (
    UnionField, SmoothUnionField, SubtractionField, SmoothSubtractionField,
    IntersectionField, SmoothIntersectionField, XorField)
from .cage_access import cage_params_from_field
from .field_node import FieldGraphError
from .field_nodes import placement_to_param

_AXIS_TOLERANCE = 1e-9


class _Unmappable(Exception):
    """A subtree with no node of its own. Its parent falls back to it, or it is an error."""


def field_tree_to_graph(field):
    """The graph for a converter field tree: {"nodes": [...], "wires": [...]}.

    The root is wired to one field_output node. Every primitive and cage node carries the
    field's own placement, and the object's placement is left identity.

    Raises:
        FieldGraphError: the top-level field is unmappable and untagged.
    """
    ids = itertools.count(1)
    try:
        nodes, wires, root = _build(field, ids)
    except _Unmappable:
        raise FieldGraphError(f"no node for {type(field).__name__}")
    out = _node_id(ids)
    nodes.append(_node(out, "field_output", {}))
    wires.append(_wire(root, out, "Field"))
    return {"nodes": nodes, "wires": wires}


def _node_id(ids):
    return f"n{next(ids)}"


def _node(nid, node_type, params):
    return {"id": nid, "type": node_type, "params": params}


def _wire(from_node, to_node, to_socket):
    return {"from_node": from_node, "from_socket": "Field",
            "to_node": to_node, "to_socket": to_socket}


def _build(field, ids):
    """(nodes, wires, root id) for `field`. An unmappable tagged subtree is one shape_source."""
    try:
        return _build_mapped(field, ids)
    except _Unmappable:
        source = getattr(field, SOURCE_OBJECT_ATTR, None)
        if not source:
            raise
        nid = _node_id(ids)
        return [_node(nid, "shape_source", {"source": source})], [], nid


def _build_mapped(field, ids):
    """(nodes, wires, root id) for `field` by its class's row; raises _Unmappable."""
    if isinstance(field, SdfCageField):
        return _composite(ids, "cage", _placed(cage_params_from_field(field), field), [])
    if isinstance(field, (UnionField, SmoothUnionField)):
        return _composite(ids, "boolean", _boolean_params("union", field),
                          [("A", field.a), ("A", field.b)])
    if isinstance(field, (SubtractionField, SmoothSubtractionField)):
        return _composite(ids, "boolean", _boolean_params("subtract", field),
                          [("A", field.a), ("B", field.b)])
    if isinstance(field, (IntersectionField, SmoothIntersectionField)):
        return _composite(ids, "boolean", _boolean_params("intersect", field),
                          [("A", field.a), ("B", field.b)])
    if isinstance(field, XorField):
        return _composite(ids, "boolean", _boolean_params("xor", field),
                          [("A", field.a), ("B", field.b)])
    if isinstance(field, SdfBoxField):
        c, h = field.center, field.half_size
        pts = [_at(c, -h.x, -h.y, -h.z), _at(c, h.x, h.y, h.z)]
        return _primitive(ids, "box", pts, field)
    if isinstance(field, SdfSphereField):
        pts = [_at(field.center), _at(field.center, dx=field.radius)]
        return _primitive(ids, "sphere", pts, field)
    if isinstance(field, SdfCylinderField):
        axis = field.axis
        if (abs(axis.x) > _AXIS_TOLERANCE or abs(axis.y) > _AXIS_TOLERANCE
                or abs(axis.z - 1.0) > _AXIS_TOLERANCE):
            raise _Unmappable()
        b = field.base_center
        pts = [_at(b), _at(b, dx=field.radius), _at(b, dz=field.height)]
        return _primitive(ids, "cylinder", pts, field)
    if isinstance(field, SdfTorusField):
        c = field.center
        pts = [_at(c), _at(c, dx=field.major_radius),
               _at(c, dx=field.major_radius + field.tube_radius)]
        return _primitive(ids, "torus", pts, field)
    if isinstance(field, SdfPlaneField):
        return _composite(ids, "plane",
                          {"origin": _xyz(field.origin), "normal": _xyz(field.normal)}, [])
    if isinstance(field, SdfOffsetField):
        return _composite(ids, "offset", {"distance": float(field.distance)},
                          [("Field", field.source)])
    raise _Unmappable()


def _composite(ids, node_type, params, feeds):
    """One node of `node_type` fed by the mapped children in `feeds` ((socket, field) pairs).

    Children are built first; a child that raises _Unmappable aborts this node, so none of its
    nodes or wires are kept.
    """
    nodes, wires, roots = [], [], []
    for socket, child in feeds:
        c_nodes, c_wires, c_root = _build(child, ids)
        nodes.extend(c_nodes)
        wires.extend(c_wires)
        roots.append((c_root, socket))
    nid = _node_id(ids)
    nodes.append(_node(nid, node_type, params))
    wires.extend(_wire(root, nid, socket) for root, socket in roots)
    return nodes, wires, nid


def _primitive(ids, sdf_type, pts, field):
    return _composite(ids, "primitive", _placed({"sdf_type": sdf_type, "points": pts}, field), [])


def _placed(params, field):
    """`params` with the field's own placement, when it has one."""
    placement = getattr(field, "placement", None)
    if placement is not None:
        params["placement"] = placement_to_param(placement)
    return params


def _boolean_params(operation, field):
    return {"operation": operation, "k": float(getattr(field, "k", 0.0))}


def _at(point, dx=0.0, dy=0.0, dz=0.0):
    """`point` moved by (dx, dy, dz), as [x, y, z] floats."""
    return [float(point.x) + dx, float(point.y) + dy, float(point.z) + dz]


def _xyz(vec):
    return [float(vec.x), float(vec.y), float(vec.z)]
