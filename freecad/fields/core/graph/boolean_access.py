# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.boolean_access

The Boolean node's accessors: combine two branches of an SDF part (Fuse,
Cut, Common, XOR), find the Boolean a branch feeds, and read or write a Boolean node's parameters.
Graph work through branch_graph; only combine_branches, recombine_branches and
write_boolean_params assign FieldGraphJson.
"""
import json

from freecad.fields.core.graph.primitive_access import _graph_of

# The command's operation -> the Boolean node's operation.
_NODE_OPERATIONS = {"Fuse": "union", "Cut": "subtract", "Common": "intersect",
                    "XOR": "xor"}


def _bevel_dict(b):
    if isinstance(b, dict):
        return dict(b)
    return {"id_a": int(b.id_a), "id_b": int(b.id_b),
            "radius": float(b.radius), "chamfer": float(b.chamfer)}


def combine_branches(sdf, a_id, b_id, operation) -> str:
    """Combine node `a_id`'s branch with node `b_id`'s in `sdf`'s graph (branch_graph.combine):
    a new Boolean node of the command `operation` ("Fuse", "Cut", "Common", "XOR") takes
    A's stack on A and B's on B and goes where A's stack went. Assigns FieldGraphJson once and
    touches `sdf`; does not recompute. The caller owns the transaction. Returns the new
    Boolean's id.

    Raises:
        ValueError: `operation` is unknown; `sdf` has no readable graph; or branch_graph.combine
            refuses (one node twice, a stack it cannot read, B already combined, A inside
            B's branch). Nothing is assigned when it raises.
    """
    if operation not in _NODE_OPERATIONS:
        raise ValueError(f"unknown operation {operation!r}; expected one of {tuple(_NODE_OPERATIONS)}")
    from freecad.fields.core.graph.branch_graph import combine
    graph = _graph_of(sdf)
    if graph is None:
        raise ValueError(f"{getattr(sdf, 'Label', sdf)!r} has no readable graph")
    new, bid = combine(graph, a_id, b_id, _NODE_OPERATIONS[operation])
    sdf.FieldGraphJson = json.dumps(new)
    sdf.touch()
    return bid


def recombine_branches(sdf, a_id, b_id, operation):
    """The id of the Boolean node that node `a_id`'s branch and node `b_id`'s branch
    (branch_graph.branch_stack) both feed, one on its A input and the other on B, after
    setting its operation to the command `operation`'s and putting `a_id`'s branch on A
    (swapping the two wires' inputs when it was on B). Becoming an XOR drops the
    Boolean's bevels, which an XOR refuses. None when they don't feed
    one Boolean that way (the caller combines them instead), or when branch_stack refuses
    either. Assigns FieldGraphJson once and touches `sdf` only when something changed; does
    not recompute. The caller owns the transaction.

    Raises:
        ValueError: `operation` is unknown, or `sdf` has no readable graph.
    """
    if operation not in _NODE_OPERATIONS:
        raise ValueError(f"unknown operation {operation!r}; expected one of {tuple(_NODE_OPERATIONS)}")
    from freecad.fields.core.graph.branch_graph import branch_stack
    graph = _graph_of(sdf)
    if graph is None:
        raise ValueError(f"{getattr(sdf, 'Label', sdf)!r} has no readable graph")
    try:
        tops = branch_stack(graph, a_id)[-1], branch_stack(graph, b_id)[-1]
    except ValueError:
        return None
    if tops[0] == tops[1]:
        return None
    wires = graph.get("wires", [])
    outs = [next((w for w in wires if w.get("from_node") == t and w.get("from_socket") == "Field"), None)
            for t in tops]
    if None in outs or outs[0].get("to_node") != outs[1].get("to_node"):
        return None
    target = outs[0]["to_node"]
    node = next((n for n in graph.get("nodes", []) if n.get("id") == target), None)
    if (node is None or node.get("type") != "boolean"
            or {outs[0].get("to_socket"), outs[1].get("to_socket")} != {"A", "B"}):
        return None
    op = _NODE_OPERATIONS[operation]
    changed = False
    if (node.get("params") or {}).get("operation", "union") != op:
        node["params"] = dict(node.get("params") or {}, operation=op)
        if op == "xor":
            node["params"]["bevels"] = []
        changed = True
    if outs[0]["to_socket"] == "B":
        outs[0]["to_socket"], outs[1]["to_socket"] = "A", "B"
        changed = True
    if changed:
        sdf.FieldGraphJson = json.dumps(graph)
        sdf.touch()
    return target


def branch_boolean(sdf, node_id, operation):
    """The id of the Boolean node that node `node_id`'s branch (branch_graph.branch_stack) feeds,
    when it is not the root Union and its operation is the command `operation`'s; else None.
    None too for an unknown `operation`, a graph that can't be read, or a stack branch_stack
    refuses.
    """
    from freecad.fields.core.graph.branch_graph import ROOT_ID, branch_stack
    graph = _graph_of(sdf)
    if graph is None or operation not in _NODE_OPERATIONS:
        return None
    try:
        top = branch_stack(graph, node_id)[-1]
    except ValueError:
        return None
    target = next((w.get("to_node") for w in graph.get("wires", [])
                   if w.get("from_node") == top and w.get("from_socket") == "Field"), None)
    if target is None or target == ROOT_ID:
        return None
    for n in graph.get("nodes", []):
        if n.get("id") == target and n.get("type") == "boolean":
            op = (n.get("params") or {}).get("operation", "union")
            return target if op == _NODE_OPERATIONS[operation] else None
    return None


def boolean_params(obj, node_id):
    """(operation, k, bevels) of Boolean node `node_id`, bevels as dict copies; else None.

    `k` is in mm (0 = sharp): polynomial smooth-min/max band width for `union`
    and `intersect` (see `SmoothUnionField`), or cutter-edge fillet radius for
    `subtract` (`round_convex_edges`).
    """
    graph = _graph_of(obj)
    for n in (graph or {}).get("nodes", []):
        if n.get("id") == node_id and n.get("type") == "boolean":
            p = n.get("params", {})
            return (p.get("operation", "union"), float(p.get("k", 0.0)),
                    [dict(b) for b in p.get("bevels", []) or []])
    return None


def write_boolean_params(obj, node_id, k, bevels=None) -> bool:
    """Set Boolean node `node_id`'s `k` and `bevels`; assign FieldGraphJson once.

    Assigns only when the graph changed, because FreeCAD records an equal assignment
    as an undo step. Returns whether it assigned.

    Raises:
        ValueError: `obj` has no Boolean node `node_id`.
    """
    graph = _graph_of(obj)
    node = next((n for n in (graph or {}).get("nodes", [])
                 if n.get("id") == node_id and n.get("type") == "boolean"), None)
    if node is None:
        raise ValueError(f"{getattr(obj, 'Label', obj)!r} has no Boolean node {node_id!r}")
    new = json.loads(json.dumps(graph))
    from freecad.fields.core.graph.branch_graph import wired_param_keys
    from freecad.fields.core.graph.param_expressions import keep_driven
    params = next(n for n in new["nodes"] if n["id"] == node_id).setdefault("params", {})
    before = dict(params)
    params["k"] = float(k)
    params["bevels"] = [_bevel_dict(b) for b in (bevels or ())]
    keep_driven("boolean", before, params, wired_param_keys(graph, node_id))   # a driven k keeps its stored number
    from freecad.fields.api import _write_graph
    return _write_graph(obj, new, step=None)
