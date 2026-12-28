# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.primitive_access

The only code that reads or writes a primitive's points, frame and origin mode. Tools go
through this module, never through FieldGraphJson. The node functions (`node_*`,
`write_node_primitive`, `add_primitive_to_part`) address a Primitive node of an SDF part by id.
"""
import json

import FreeCAD

from freecad.fields.core import fld_logger
from freecad.fields.core.graph.geometry_values import TransformValue
from freecad.fields.core.sdf.point_primitives import POINT_BUILT_SDF_TYPES


def _graph_of(obj):
    """The parsed FieldGraphJson of a graph object, or None."""
    from freecad.fields.core.objects.fld_sdf_graph_object import FldSdfGraphProxy
    if not isinstance(getattr(obj, "Proxy", None), FldSdfGraphProxy):
        return None
    try:
        graph = json.loads(getattr(obj, "FieldGraphJson", "") or "{}")
    except ValueError as e:
        fld_logger.debug(f"primitive_access: FieldGraphJson is not valid JSON: {e}")
        return None
    return graph if isinstance(graph, dict) else None


# --- Primitive nodes of an SDF part -------------------
# A node's drawn frame is sdf.Placement after its card and its wire (node_transform).


def node_primitive(sdf, node_id):
    """The Primitive node dict `node_id` of `sdf`'s graph, its params a dict; else None."""
    graph = _graph_of(sdf)
    nodes = graph.get("nodes") if graph is not None else None
    if node_id is None or not isinstance(nodes, list):
        return None
    for n in nodes:
        if (isinstance(n, dict) and n.get("id") == node_id and n.get("type") == "primitive"
                and isinstance(n.get("params"), dict)):
            return n
    return None


def node_primitive_type(sdf, node_id):
    """The node's sdf_type, or None when it is not a Primitive node of `sdf`."""
    node = node_primitive(sdf, node_id)
    return None if node is None else node["params"].get("sdf_type")


def node_points(sdf, node_id) -> list:
    """The node's points, local to `node_transform` (`world_point` maps them out), as vectors; [] when it is not a Primitive node."""
    node = node_primitive(sdf, node_id)
    if node is None:
        return []
    return [FreeCAD.Vector(float(p[0]), float(p[1]), float(p[2]))
            for p in node["params"].get("points", [])]


def node_origin_mode(sdf, node_id):
    """The node's origin_mode param; None if unset or not a Primitive node."""
    node = node_primitive(sdf, node_id)
    return None if node is None else node["params"].get("origin_mode")


def only_primitive(sdf):
    """The id of the one Primitive that part `sdf` is made of, whatever modifies or cuts it (a
    live cutter's instance is no shape of its own); None when it has another shape too, or a
    Transform node, which would leave the primitive's handles beside the drawn shape."""
    from freecad.fields.core.graph.branch_graph import is_live_cutter
    from freecad.fields.core.graph.field_node import FIELD_NODE_REGISTRY
    found = []
    for n in (_graph_of(sdf) or {}).get("nodes", []) or []:
        cls = FIELD_NODE_REGISTRY.get(n.get("type"))
        if n.get("type") == "transform":
            return None
        if cls is None or is_live_cutter(n):
            continue
        node = cls()
        if ("Field" in [s.name for s in node.outputs]
                and not {"Field", "A"} & {s.name for s in node.inputs}):
            found.append(n)
    return found[0]["id"] if len(found) == 1 and found[0].get("type") == "primitive" else None


def _sdf_placement(sdf):
    """A copy of `sdf`'s Placement."""
    p = sdf.Placement
    return FreeCAD.Placement(FreeCAD.Vector(p.Base), p.Rotation)


def _node_by_id(graph, node_id):
    """The node dict `node_id` of the parsed `graph`, or None."""
    return next((n for n in (graph or {}).get("nodes", []) or []
                 if isinstance(n, dict) and n.get("id") == node_id), None)


def _wire_value(graph, node_id, owner, seen=frozenset()):
    """The TransformValue Primitive `node_id`'s Transform input receives, as
    compile_field_graph gives it (part-relative); None when nothing is wired, the source is
    hidden or not a Primitive, or the wire closes a cycle."""
    wire = next((w for w in (graph or {}).get("wires", []) or []
                 if w.get("to_node") == node_id and w.get("to_socket") == "Transform"), None)
    if wire is None or wire.get("from_node") in seen | {node_id}:
        return None
    src = _node_by_id(graph, wire.get("from_node"))
    if src is None or src.get("type") != "primitive":
        return None
    if (src.get("params") or {}).get("visible", True) is False:
        return None
    return _drawn_relative(graph, src["id"], owner, seen | {node_id})


def _drawn_relative(graph, node_id, owner, seen=frozenset()):
    """Primitive `node_id`'s part-relative TransformValue: its card (expressions resolved,
    field_compiler.resolved_node_params) composed with its wire (field_nodes.primitive_transform,
    "card, then wire").

    Raises:
        FieldGraphError: a malformed placement or scale.
    """
    from freecad.fields.core.graph.field_compiler import resolved_node_params
    from freecad.fields.core.graph.field_nodes import primitive_transform
    node = _node_by_id(graph, node_id)
    return primitive_transform(resolved_node_params(node, owner, graph=graph),
                               _wire_value(graph, node_id, owner, seen))


def node_transform(sdf, node_id):
    """The world TransformValue Primitive `node_id` of `sdf` is drawn with: sdf.Placement after
    its card (driven keys resolved) and its wired Transform. Its stored points are local to it:
    world = node_transform(...).world_point(p). None when `node_id` is not a Primitive node.

    Raises:
        FieldGraphError: the node's (or a wired source's) placement or scale is malformed.
    """
    if node_primitive(sdf, node_id) is None:
        return None
    return _drawn_relative(_graph_of(sdf), node_id, sdf).under(_sdf_placement(sdf))


def primitive_origins(sdf) -> list:
    """[(node id, world origin)] for each Primitive node of `sdf`: points[0] in its frame, or
    the frame's Base when it has no points. A node with a malformed placement is left out."""
    graph = _graph_of(sdf)
    out = []
    for n in (graph or {}).get("nodes", []) or []:
        if not isinstance(n, dict) or n.get("type") != "primitive":
            continue
        try:
            t = node_transform(sdf, n.get("id"))
        except Exception as e:
            fld_logger.debug(f"primitive_origins: node {n.get('id')!r} skipped: {e}")
            continue
        if t is None:
            continue
        pts = node_points(sdf, n.get("id"))
        out.append((n.get("id"),
                    t.world_point(pts[0]) if pts else t.world_point((0.0, 0.0, 0.0))))
    return out


def node_local_origin(sdf, node_id):
    """Primitive `node_id`'s origin, `points[0]`, in the node's own frame: the coordinates its
    modifiers work in (a branch's modifiers run before the primitive's Placement is carried
    on, so a modifier's point param is read in this frame). The creators put the frame on
    the origin, so it is (0, 0, 0) for a tool-made primitive; it is off zero for one made with
    its points away from an identity frame. None when `node_id` is not a Primitive node or
    has no points."""
    pts = node_points(sdf, node_id)
    return pts[0] if pts else None


def _close(a, b, tol=1e-9) -> bool:
    """True when `a` and `b` have the same shape (dicts, lists, numbers) and every pair of
    numbers is within `tol`; other values compare with ==."""
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_close(a[k], b[k], tol) for k in a)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(_close(x, y, tol) for x, y in zip(a, b))
    nums = (int, float)
    if (isinstance(a, nums) and isinstance(b, nums)
            and not isinstance(a, bool) and not isinstance(b, bool)):
        return abs(float(a) - float(b)) <= tol
    return a == b


def _set_unless_close(params, key, value):
    """params[key] = value, unless the stored value is within 1e-9 of it."""
    if key in params and _close(params[key], value):
        return
    params[key] = value


def param_transform(sdf, node_id):
    """The world TransformValue node `node_id`'s params are in; None when `node_id` is not in
    `sdf`'s graph. A node in a Primitive's branch (`branch_stack`, the Primitive included) is in
    that Primitive's node_transform; any other node is in the part's frame
    (a copy of sdf.Placement, scale 1).

    Raises:
        FieldGraphError: as node_transform.
    """
    from freecad.fields.core.graph.branch_graph import branch_stack
    graph = _graph_of(sdf)
    if not any(isinstance(n, dict) and n.get("id") == node_id
               for n in (graph or {}).get("nodes", []) or []):
        return None
    for n in graph["nodes"]:
        if not isinstance(n, dict) or n.get("type") != "primitive":
            continue
        try:
            stack = branch_stack(graph, n["id"])
        except ValueError:
            stack = [n["id"]]
        if node_id in stack:
            return node_transform(sdf, n["id"])
    return TransformValue.of(_sdf_placement(sdf))


def set_scale_param(params, scale):
    """Store the per-axis `scale` in `params`: a float when the three agree within 1e-9, else a
    3-list. The key is not added when the node has none and the value is (1, 1, 1); an equal
    stored value (a number or a list, within 1e-9) is left as stored."""
    vals = [float(v) for v in scale]
    uniform = max(vals) - min(vals) <= 1e-9
    value = vals[0] if uniform else vals
    if "scale" not in params:
        if all(abs(v - 1.0) <= 1e-9 for v in vals):
            return
    else:
        old = params["scale"]
        old3 = list(old) if isinstance(old, (list, tuple)) else [old] * 3
        if _close(old3, vals):
            return
    params["scale"] = value


def graph_with_primitive(sdf, node_id, points=None, origin_mode=None, frame=None, scale=None):
    """(graph, new graph): `sdf`'s parsed graph, and a copy with node `node_id`'s points,
    origin mode and/or frame and scale replaced. `frame` and `scale` go together: the drawn
    world map is `Affine.from_placement(frame, scale)` (what node_transform(...).affine returns,
    `scale` per axis in the frame's own axes). It is stored as the card that gives it under
    the node's wire, relative to sdf.Placement. A value within 1e-9 of the stored one is kept as
    stored, so writing back what was read, after a round trip, changes nothing.

    Raises:
        ValueError: `node_id` is not a Primitive node of `sdf`; only one of `frame` and
            `scale` is given; the node's wired Transform turns an uneven scale into a skew.
    """
    if node_primitive(sdf, node_id) is None:
        raise ValueError(f"{node_id!r} is not a Primitive node of {getattr(sdf, 'Label', sdf)!r}")
    if (frame is None) != (scale is None):
        raise ValueError("frame and scale are written together")
    graph = _graph_of(sdf)
    new = json.loads(json.dumps(graph))
    params = next(n for n in new["nodes"]
                  if isinstance(n, dict) and n.get("id") == node_id)["params"]
    before = dict(params)
    if points is not None:
        _set_unless_close(params, "points",
                          [[float(p[0]), float(p[1]), float(p[2])] for p in points])
    if origin_mode is not None:
        params["origin_mode"] = origin_mode
    if frame is not None:
        from freecad.fields.core.graph.field_nodes import placement_to_param
        from freecad.fields.core.sdf.affine import Affine
        wire = _wire_value(graph, node_id, sdf)
        outer = Affine.from_placement(_sdf_placement(sdf))
        if wire is not None:
            outer = outer.compose(wire.affine)
        card = outer.inverse().compose(Affine.from_placement(frame, scale))
        try:
            rel, card_scale = card.placement_and_scale()
        except ValueError:
            raise ValueError(f"node {node_id} of {getattr(sdf, 'Label', sdf)!r}: its wired "
                             "Transform turns an uneven scale; edit it on the node card")
        _set_unless_close(params, "placement", placement_to_param(rel))
        set_scale_param(params, card_scale)
    from freecad.fields.core.graph.branch_graph import wired_param_keys
    from freecad.fields.core.graph.param_expressions import keep_driven
    keep_driven("primitive", before, params, wired_param_keys(graph, node_id))   # a driven size/placement component keeps its number
    return graph, new


def write_node_primitive(sdf, node_id, points=None, origin_mode=None, frame=None,
                         scale=None) -> bool:
    """Write graph_with_primitive's change (`frame` and `scale` are the drawn frame and its
    per-axis scale; stored as the card that gives them under the node's wire) to
    sdf.FieldGraphJson in one assignment and touch
    `sdf`; nothing when the graph is unchanged, because FreeCAD records an equal assignment
    as an undo step. Returns whether it assigned. The caller owns the transaction and the
    recompute.

    Driven keys keep their stored value (param_expressions.keep_driven): a driven size key
    (virtual, derived from `points`) restores that one size through points_with_sizes.

    Raises:
        ValueError: `node_id` is not a Primitive node of `sdf`.
    """
    from freecad.fields.api import _write_graph

    _graph, new = graph_with_primitive(sdf, node_id, points, origin_mode, frame, scale)
    return _write_graph(sdf, new, step=None)


def graph_with_edge_blends(sdf, node_id, entries):
    """(graph, new graph): `sdf`'s parsed graph, and a copy with Primitive `node_id`'s
    `edge_blends` param set to `entries` (the `sdf_edge_blend` record: a list of
    {"edge", "kind", "size"}); an empty list or None removes the key. The entries are not
    checked here: the node checks them when it builds.

    Raises:
        ValueError: `node_id` is not a Primitive node of `sdf`.
    """
    if node_primitive(sdf, node_id) is None:
        raise ValueError(f"{node_id!r} is not a Primitive node of {getattr(sdf, 'Label', sdf)!r}")
    graph = _graph_of(sdf)
    new = json.loads(json.dumps(graph))
    set_edge_blends_param(new, node_id, entries)
    return graph, new


def set_edge_blends_param(graph, node_id, entries) -> None:
    """Set node `node_id`'s `edge_blends` param in the graph dict `graph`, in place, to
    copies of `entries`; an empty list or None removes the key.

    Raises:
        ValueError: no node of `graph` has that id.
    """
    node = next((n for n in graph.get("nodes", [])
                 if isinstance(n, dict) and n.get("id") == node_id), None)
    if node is None:
        raise ValueError(f"graph has no node {node_id!r}")
    params = node.setdefault("params", {})
    entries = [dict(e) for e in (entries or [])]
    if entries:
        params["edge_blends"] = entries
    else:
        params.pop("edge_blends", None)


def write_node_edge_blends(sdf, node_id, entries) -> bool:
    """Write graph_with_edge_blends's change to sdf.FieldGraphJson in one assignment and
    touch `sdf`; nothing when the graph is unchanged (FreeCAD records an equal assignment as
    an undo step). Returns whether it assigned. The caller owns the transaction.

    Raises:
        ValueError: `node_id` is not a Primitive node of `sdf`.
    """
    from freecad.fields.api import _write_graph

    _graph, new = graph_with_edge_blends(sdf, node_id, entries)
    return _write_graph(sdf, new, step=None)


def add_primitive_to_part(doc, sdf_type, points, frame=None, origin_mode=None, part=None,
                          label=None) -> tuple:
    """(sdf, node id): a Primitive node of `sdf_type` joined to `part`, or to a new part
    when `part` is None (sdf_parts.part_or_new). `points` are local to `frame` (a world
    Placement; None is the identity), stored with the frame relative to the SDF's Placement;
    `origin_mode` is stored when given. `label`, when given and non-empty, names the new part
    when `part` is None and is stored as the new node's `label` param (when `part` is given,
    the existing part's `Label` is left untouched). The node gets a surface id and a colour
    (add_branch_to_part). The caller owns the transaction and the recompute.

    Raises:
        ValueError: `sdf_type` is not in POINT_BUILT_SDF_TYPES, or `doc` is None.
    """
    if sdf_type not in POINT_BUILT_SDF_TYPES:
        raise ValueError(
            f"not a point-built primitive type: {sdf_type!r}; "
            f"expected one of {tuple(sorted(POINT_BUILT_SDF_TYPES))}"
        )
    from freecad.fields.core.graph.sdf_parts import add_branch_to_part, part_or_new
    from freecad.fields.core.graph.field_nodes import placement_to_param
    sdf = part_or_new(doc, part, label=label)
    rel = _sdf_placement(sdf).inverse().multiply(frame if frame is not None else FreeCAD.Placement())
    params = {"sdf_type": sdf_type,
              "points": [[float(p[0]), float(p[1]), float(p[2])] for p in points],
              "placement": placement_to_param(rel)}
    if origin_mode is not None:
        params["origin_mode"] = origin_mode
    return add_branch_to_part(doc, {"type": "primitive", "params": params},
                              part=sdf, label=label)
