# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.import_access

Imported branches of an SDF part.
An imported branch is an `import` node on the root Union, fed either by
- a snapshot: the converter's nodes (field_tree_to_graph), editable like any branch; or
- while it follows its source: one `shape_source` node, reconverted on every recompute.
The import node keeps `source`, `follow` and `baked_key` (snapshot_key when the snapshot was
written, so an edit since can be told). Modifiers stacked on the import node survive both
switches. Callers own the transaction and the recompute.
"""
import copy
import json

from freecad.fields.core.graph.branch_graph import (
    ROOT_ID, _check_root, _node, _wire, add_subgraph, new_node_id)


def _graph_of(sdf):
    """`sdf`'s parsed FieldGraphJson as a dict, else None."""
    try:
        graph = json.loads(getattr(sdf, "FieldGraphJson", "") or "{}")
    except ValueError:
        return None
    return graph if isinstance(graph, dict) else None


def convert_source(obj) -> dict:
    """The converter graph of shape `obj` (field_tree_to_graph of convert_csg_to_sdf).

    Raises:
        ValueError: `obj` cannot be converted, or its field tree has no graph.
    """
    from freecad.fields.core.sdf.sdf_csg_convert import convert_csg_to_sdf
    from freecad.fields.core.graph.field_tree_to_graph import field_tree_to_graph
    from freecad.fields.core.graph.field_node import FieldGraphError
    label = getattr(obj, "Label", None) or getattr(obj, "Name", repr(obj))
    field = convert_csg_to_sdf(obj)
    if field is None:
        raise ValueError(f"could not convert {label!r}")
    try:
        return field_tree_to_graph(field)
    except FieldGraphError as e:
        raise ValueError(f"{label!r}: {e}")


def _import_base(graph, import_id):
    """The id wired into import node `import_id`'s Field input, else None."""
    for w in graph.get("wires", []):
        if w.get("to_node") == import_id and w.get("to_socket") == "Field":
            return w.get("from_node")
    return None


def _feeding(graph, base):
    """`base` and every node upstream of it whose wires all go into that set: the nodes a
    snapshot (or a shape_source) is made of. A node that also feeds something outside stays."""
    gone = {base}
    changed = True
    while changed:
        changed = False
        for n in graph.get("nodes", []):
            nid = n.get("id")
            if nid in gone:
                continue
            outs = [w for w in graph.get("wires", []) if w.get("from_node") == nid]
            if outs and all(w.get("to_node") in gone for w in outs):
                gone.add(nid)
                changed = True
    return gone


def snapshot_key(graph, import_id) -> str:
    """A string equal for two graphs when the nodes feeding import node `import_id` (ids, types,
    params without "pos") and the wires among them are the same; "" when nothing feeds it."""
    base = _import_base(graph, import_id)
    if base is None:
        return ""
    ids = _feeding(graph, base)
    nodes = sorted(
        [n["id"], n["type"],
         json.dumps({k: v for k, v in (n.get("params") or {}).items() if k != "pos"},
                    sort_keys=True)]
        for n in graph.get("nodes", []) if n.get("id") in ids)
    wires = sorted(json.dumps(w, sort_keys=True) for w in graph.get("wires", [])
                   if w.get("from_node") in ids and w.get("to_node") in ids)
    return json.dumps([nodes, wires])


def _paint(doc, graph, ids):
    """Give each node of `graph` in `ids` whose type is in APPEARANCE_TYPES a fresh surface id.
    Changes `graph` in place."""
    from freecad.fields.core.graph.sdf_parts import APPEARANCE_TYPES
    from freecad.fields.core.objects.fld_surface_id import allocate_surface_ids
    for n in graph.get("nodes", []):
        if n.get("id") not in ids or n.get("type") not in APPEARANCE_TYPES:
            continue
        params = n.setdefault("params", {})
        params["surface_id"] = allocate_surface_ids(doc, 1)


def add_import_to_part(doc, obj, part=None) -> tuple:
    """(sdf, import node id): shape `obj` converted and joined to `part`, or to a new part
    when `part` is None (sdf_parts.part_or_new). The converter's nodes feed a new import
    node (source obj.Name, follow False, baked_key their snapshot_key), wired into the root
    Union's A input. The nodes that take a surface id get fresh ones.
    Assigns FieldGraphJson once and touches the SDF.

    Raises:
        ValueError: `obj` has no Name or cannot be converted; the SDF's graph is not valid JSON
            or has no root Union.
    """
    name = getattr(obj, "Name", None)
    if not name:
        raise ValueError(f"not a document object: {obj!r}")
    sub = convert_source(obj)
    from freecad.fields.core.graph.sdf_parts import part_or_new
    sdf = part_or_new(doc, part)
    graph = _graph_of(sdf)
    if graph is None:
        raise ValueError(f"{sdf.Label}: FieldGraphJson is not valid JSON")
    _check_root(graph)
    new, top, ids = add_subgraph(graph, sub)
    _paint(doc, new, set(ids.values()))
    iid = new_node_id(new, "import")
    new["nodes"].append({"id": iid, "type": "import",
                         "params": {"source": name, "follow": False, "baked_key": ""}})
    new["wires"].append(_wire(top, "Field", iid, "Field"))
    new["wires"].append(_wire(iid, "Field", ROOT_ID, "A"))
    _node(new, iid)["params"]["baked_key"] = snapshot_key(new, iid)
    sdf.FieldGraphJson = json.dumps(new)
    sdf.touch()
    return sdf, iid


def import_node(sdf, node_id):
    """The import node dict `node_id` of `sdf`'s graph, its params a dict; else None."""
    graph = _graph_of(sdf)
    for n in (graph or {}).get("nodes", []):
        if (isinstance(n, dict) and n.get("id") == node_id and n.get("type") == "import"
                and isinstance(n.get("params"), dict)):
            return n
    return None


def import_of(sdf, node_id):
    """The id of the import node `node_id` is, or feeds through a wire path; else None."""
    graph = _graph_of(sdf)
    if graph is None or node_id is None:
        return None
    by_id = {n.get("id"): n for n in graph.get("nodes", []) if isinstance(n, dict)}
    seen, todo = set(), [node_id]
    while todo:
        cur = todo.pop()
        if cur in seen or cur not in by_id:
            continue
        seen.add(cur)
        if by_id[cur].get("type") == "import":
            return cur
        todo.extend(w.get("to_node") for w in graph.get("wires", [])
                    if w.get("from_node") == cur)
    return None


def is_edited(sdf, import_id) -> bool:
    """True when import node `import_id` holds a snapshot that changed since it was baked."""
    node = import_node(sdf, import_id)
    if node is None or node["params"].get("follow", False):
        return False
    return snapshot_key(_graph_of(sdf), import_id) != node["params"].get("baked_key", "")


def set_follow(sdf, import_id, follow) -> bool:
    """Switch import node `import_id` of `sdf` to follow its source (True: one shape_source
    feeds it) or to a fresh snapshot of the source as it is now (False). The nodes that fed it
    go; the new ones keep the branch's colour and get fresh surface ids. Returns whether it
    assigned: False when `follow` already holds. Assigns FieldGraphJson once and touches `sdf`.

    Raises:
        ValueError: `import_id` is not an import node of `sdf`; its source is not in the
            document; or (False) the source cannot be converted.
    """
    node = import_node(sdf, import_id)
    if node is None:
        raise ValueError(f"{import_id!r} is not an import node of {getattr(sdf, 'Label', sdf)!r}")
    params = node["params"]
    if bool(params.get("follow", False)) == bool(follow):
        return False
    doc = getattr(sdf, "Document", None)
    source = params.get("source") or ""
    src = doc.getObject(source) if (doc and source) else None
    if src is None:
        raise ValueError(f"the source {source!r} of {import_id!r} is not in the document")
    new = copy.deepcopy(_graph_of(sdf))
    base = _import_base(new, import_id)
    old = _feeding(new, base) if base is not None else set()
    new["nodes"] = [n for n in new["nodes"] if n.get("id") not in old]
    new["wires"] = [w for w in new["wires"]
                    if w.get("from_node") not in old and w.get("to_node") not in old]
    if follow:
        sid = new_node_id(new, "shape_source")
        new["nodes"].append({"id": sid, "type": "shape_source", "params": {"source": src.Name}})
        _paint(doc, new, {sid})
        new["wires"].append(_wire(sid, "Field", import_id, "Field"))
    else:
        new, top, ids = add_subgraph(new, convert_source(src))
        _paint(doc, new, set(ids.values()))
        new["wires"].append(_wire(top, "Field", import_id, "Field"))
    p = _node(new, import_id)["params"]
    p["follow"] = bool(follow)
    p["baked_key"] = "" if follow else snapshot_key(new, import_id)
    sdf.FieldGraphJson = json.dumps(new)
    sdf.touch()
    return True
