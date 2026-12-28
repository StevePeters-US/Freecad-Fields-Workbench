# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.fill_access

The only code that reads or writes a fill node of the SDF part.
Tools go through this module, never through FieldGraphJson directly.
"""
import json
import FreeCAD
from freecad.fields.core import fld_logger


def _graph_of(obj):
    """The parsed FieldGraphJson of a graph object, or None."""
    from freecad.fields.core.objects.fld_sdf_graph_object import FldSdfGraphProxy
    if not isinstance(getattr(obj, "Proxy", None), FldSdfGraphProxy):
        return None
    try:
        graph = json.loads(getattr(obj, "FieldGraphJson", "") or "{}")
    except ValueError as e:
        fld_logger.debug(f"fill_access: FieldGraphJson is not valid JSON: {e}")
        return None
    return graph if isinstance(graph, dict) else None


# --- Fill nodes of an SDF part ----------------------------

#: The Fill params the face tool edits.
FILL_KEYS = ("tension", "thickness", "centred")


def node_fill(sdf, node_id):
    """The Fill node dict `node_id` of `sdf`'s graph, its params a dict; else None."""
    graph = _graph_of(sdf)
    nodes = graph.get("nodes") if graph is not None else None
    if node_id is None or not isinstance(nodes, list):
        return None
    for n in nodes:
        if (isinstance(n, dict) and n.get("id") == node_id and n.get("type") == "fill"
                and isinstance(n.get("params"), dict)):
            return n
    return None


def node_fill_params(sdf, node_id) -> dict:
    """{key: value} for each of FILL_KEYS on Fill node `node_id`: the node's value, or the Fill
    node's default when it has none. {} when `node_id` is not a Fill node of `sdf`."""
    node = node_fill(sdf, node_id)
    if node is None:
        return {}
    from freecad.fields.core.graph.field_nodes import FillNode
    defaults = FillNode().default_params
    return {k: node["params"].get(k, defaults[k]) for k in FILL_KEYS}


def node_fill_curve(sdf, node_id):
    """The curve object an Object Input feeds into Fill node `node_id`'s Curve input; None when
    it is not a Fill node, nothing or something else is wired there, or the curve is gone."""
    if node_fill(sdf, node_id) is None:
        return None
    graph = _graph_of(sdf)
    by_id = {n.get("id"): n for n in graph.get("nodes", []) if isinstance(n, dict)}
    for w in graph.get("wires", []):
        if (not isinstance(w, dict) or w.get("to_node") != node_id
                or w.get("to_socket") != "Curve"):
            continue
        src = by_id.get(w.get("from_node"))
        if src is None or src.get("type") != "object_input":
            return None
        name = (src.get("params") or {}).get("object_name")
        doc = getattr(sdf, "Document", None)
        return doc.getObject(name) if doc and name else None
    return None


def graph_with_fill(sdf, node_id, **params):
    """(graph, new graph): `sdf`'s parsed graph, and a copy with Fill node `node_id`'s params
    updated by `params`.

    Raises:
        ValueError: `node_id` is not a Fill node of `sdf`, or a keyword is not in FILL_KEYS.
    """
    if node_fill(sdf, node_id) is None:
        raise ValueError(f"{node_id!r} is not a Fill node of {getattr(sdf, 'Label', sdf)!r}")
    bad = sorted(set(params) - set(FILL_KEYS))
    if bad:
        raise ValueError(f"not a Fill parameter: {', '.join(bad)}")
    graph = _graph_of(sdf)
    new = json.loads(json.dumps(graph))
    from freecad.fields.core.graph.branch_graph import wired_param_keys
    from freecad.fields.core.graph.param_expressions import keep_driven
    node = next(n for n in new["nodes"] if isinstance(n, dict) and n.get("id") == node_id)
    before = dict(node["params"])
    node["params"].update(params)
    keep_driven("fill", before, node["params"], wired_param_keys(graph, node_id))   # a driven key keeps its stored number
    return graph, new


def write_node_fill(sdf, node_id, **params) -> bool:
    """Write graph_with_fill's change to sdf.FieldGraphJson in one assignment and touch `sdf`;
    nothing when the graph is unchanged, because FreeCAD records an equal assignment as an
    undo step. Returns whether it assigned. The caller owns the transaction and the
    recompute.

    Raises:
        ValueError: as graph_with_fill.
    """
    from freecad.fields.api import _write_graph

    _graph, new = graph_with_fill(sdf, node_id, **params)
    return _write_graph(sdf, new, step=None)


def add_fill_to_part(doc, curve, part=None) -> tuple:
    """(sdf, Fill node id): a Fill node over `curve` joined to `part`, or to a new part
    when `part` is None (sdf_parts.part_or_new). A new Object Input naming `curve` feeds
    the Fill's Curve input (branch_graph.add_branch's `feed`). The Fill takes FillNode's default
    params and a `placement` param, curve.Placement relative to the SDF's Placement: the frame a
    Fill object took from its curve. It gets a surface id and a colour (add_branch_to_part). A
    2D shape it is made from is hidden.
    The caller owns the transaction and the recompute.

    Raises:
        ValueError: `doc` is None, or `curve` has no Name.
    """
    name = getattr(curve, "Name", None)
    if not name:
        raise ValueError(f"not a document object: {curve!r}")
    from freecad.fields.core.graph.sdf_parts import add_branch_to_part, part_or_new
    from freecad.fields.core.graph.field_nodes import FillNode, placement_to_param
    sdf = part_or_new(doc, part)
    sp = sdf.Placement
    rel = (FreeCAD.Placement(FreeCAD.Vector(sp.Base), sp.Rotation).inverse()
           .multiply(getattr(curve, "Placement", None) or FreeCAD.Placement()))
    params = dict(FillNode().default_params, placement=placement_to_param(rel))
    source = {"type": "object_input", "params": {"object_name": name}}
    made = add_branch_to_part(doc, {"type": "fill", "params": params},
                              feed=(source, "Curve"), part=sdf)
    from freecad.fields.core.graph.shape_2d_access import hide_used
    hide_used([curve])
    return made
