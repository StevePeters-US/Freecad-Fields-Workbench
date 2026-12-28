# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.bake_access

The only code that finds, reads or runs a bake node on a graph object.
The card's Bake button and the RMB Bake entry both call `bake_now`.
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
        fld_logger.debug(f"bake_access: FieldGraphJson is not valid JSON: {e}")
        return None
    return graph if isinstance(graph, dict) else None


def _on_demand_in(graph, node_id=None):
    """The on-demand bake node dict of `graph` (the one `node_id` names, else the last), or None."""
    nodes = (graph or {}).get("nodes")
    if not isinstance(nodes, list):
        return None
    found = [n for n in nodes
             if isinstance(n, dict) and n.get("type") == "bake"
             and (n.get("params") or {}).get("mode") == "on_demand"
             and (node_id is None or n.get("id") == node_id)]
    return found[-1] if found else None


def bake_node_of(obj, node_id=None):
    """The on-demand bake node dict of a graph object, else None.

    A real-time bake re-samples on every build, so it has nothing to trigger.
    """
    return _on_demand_in(_graph_of(obj), node_id)


def is_bake_object(obj) -> bool:
    """True for a graph object with an on-demand bake node."""
    return bake_node_of(obj) is not None


def bake_now(obj, node_id=None) -> bool:
    """Re-bake an on-demand bake node of `obj` from its current input, as one undo step.

    The new grid is kept at `bake_version + 1` in the sculpt store and the graph JSON is
    written once inside a `Bake Field` transaction, so Undo restores the old version number
    and the store still holds the old grid. Returns False when there is nothing to bake.
    """
    graph = _graph_of(obj)
    node = _on_demand_in(graph, node_id)
    if node is None:
        return False
    nid = node["id"]
    params = node.setdefault("params", {})

    src_wire = next((w for w in graph.get("wires", [])
                     if w.get("to_node") == nid and w.get("to_socket") == "Field"), None)
    out = next((n for n in graph["nodes"] if n.get("type") == "field_output"), None)
    if src_wire is None or out is None:
        fld_logger.warn(f"bake_access: bake node {nid} has no input to bake")
        return False

    # Compile the graph as far as the bake's input: the output reads the input directly.
    upstream = json.loads(json.dumps(graph))
    upstream["wires"] = [w for w in upstream["wires"] if w.get("to_node") != out["id"]]
    upstream["wires"].append({"from_node": src_wire["from_node"], "from_socket": src_wire["from_socket"],
                              "to_node": out["id"], "to_socket": "Field"})
    from freecad.fields.core.graph import compile_field_graph
    from freecad.fields.core.graph.modifier_access import doc_step
    from freecad.fields.core.graph.sdf_parts import part_context
    from freecad.fields.core.graph.field_compiler import branch_carries
    from freecad.fields.core.graph.field_nodes import sample_bake
    from freecad.fields.core.objects import sculpt_store
    doc = getattr(obj, "Document", None)
    # The carries the document builds with, except the one on the bake's own input: the
    # grid is stored in the bake's frame, so the input's branch is not moved by its primitive.
    # Other branches upstream (across a Boolean) keep theirs, as in the document build.
    carries = {k: v for k, v in branch_carries(upstream, obj).items() if k != src_wire["from_node"]}
    result = compile_field_graph(upstream, part_context(obj), carries=carries)
    if result.field is None:
        fld_logger.warn(f"bake_access: bake input did not build: {result.error}")
        return False
    grid = sample_bake(result.field, params)

    storage_key = params.get("storage_key") or sculpt_store.new_storage_key(obj.Name, nid)
    version = int(params.get("bake_version", 0)) + 1
    params["storage_key"] = storage_key
    params["bake_version"] = version
    sculpt_store.put_bake(doc, storage_key, version, grid)

    from freecad.fields import api
    with doc_step(doc, "Bake Field"):
        api._write_graph(obj, graph)
    if doc:
        doc.recompute()
    return True
