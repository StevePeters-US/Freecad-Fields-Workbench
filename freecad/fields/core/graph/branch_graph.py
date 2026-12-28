# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.branch_graph

Pure graph edits for an SDF part.
Every branch joins one root Union, `root`, which feeds the Field Output, `out`, directly or
through the part stack: modifiers and live cuts between them that apply to the whole part. A branch's
stack is a node plus the single-input nodes chained after it, up to the first Boolean
or the Output. Each function takes a graph dict, never changes it, and returns a new one.
"""
import copy

ROOT_ID = "root"
OUT_ID = "out"

_OPERATIONS = ("union", "subtract", "intersect", "xor")


def _wire(fn: str, fs: str, tn: str, ts: str) -> dict:
    return {"from_node": fn, "from_socket": fs, "to_node": tn, "to_socket": ts}


def root_graph() -> dict:
    """An empty Signed Distance Field: the root Union wired to the Field Output."""
    return {
        "nodes": [{"id": ROOT_ID, "type": "boolean",
                   "params": {"operation": "union", "k": 0.0, "bevels": []}},
                  {"id": OUT_ID, "type": "field_output", "params": {}}],
        "wires": [_wire(ROOT_ID, "Field", OUT_ID, "Field")],
    }


def _node(graph: dict, node_id: str) -> dict:
    """The node dict `node_id` of `graph`.

    Raises:
        ValueError: `graph` has no node `node_id`.
    """
    for n in graph.get("nodes", []):
        if n.get("id") == node_id:
            return n
    raise ValueError(f"no node {node_id!r} in the graph")


def part_stack(graph: dict) -> list:
    """The ids between `root` and `out`, bottom first: the part stack, `[]` when `root` feeds
    `out` directly.

    Follows `root`'s one Field wire. Each next node must take it on its "Field" input, be
    neither a Boolean nor the Field Output, and have exactly one Field wire leaving it; the
    walk stops at `out`. A live cut of the whole part (cut_output) is on the stack too: it
    takes the wire on "A" and only a live cutter on "B".

    Raises:
        ValueError: `root` is missing or does not reach `out` through such nodes (it
            feeds no wire or several, another Boolean sits between, a node feeds another socket
            or forks, or the walk revisits a node).
    """
    _node(graph, ROOT_ID)
    stack, cur = [], ROOT_ID
    while True:
        outs = _out_wires(graph, cur)
        if len(outs) != 1:
            raise ValueError(f"node {cur!r} does not feed the Field Output "
                             f"({len(outs)} wires leave it)")
        w = outs[0]
        nid = w.get("to_node")
        if w.get("to_socket") == "A" and nid not in stack and _is_live_cut(graph, nid):
            stack.append(nid)
            cur = nid
            continue
        if w.get("to_socket") != "Field":
            raise ValueError(f"node {cur!r} does not feed the Field Output: "
                             f"its wire goes into {nid!r} socket {w.get('to_socket')!r}")
        node = _node(graph, nid)
        if node.get("type") == "field_output":
            if nid != OUT_ID:
                raise ValueError(f"node {cur!r} does not feed the Field Output {OUT_ID!r}")
            return stack
        if node.get("type") == "boolean" or nid in stack or nid == ROOT_ID:
            raise ValueError(f"node {ROOT_ID!r} does not feed the Field Output through "
                             f"single-input modifiers (met {nid!r})")
        stack.append(nid)
        cur = nid


def is_live_cutter(node) -> bool:
    """True for a `part_instance` node dict that is a live cutter: `"frame": "world"`."""
    p = node.get("params") if isinstance(node, dict) else None
    return isinstance(p, dict) and node.get("type") == "part_instance" and p.get("frame") == "world"


def _is_live_cut(graph: dict, node_id: str) -> bool:
    """True when `node_id` is a Cut or Common with one wire on "A" and one live cutter on "B"."""
    node = _node(graph, node_id)
    if (node.get("type") != "boolean"
            or (node.get("params") or {}).get("operation") not in ("subtract", "intersect")):
        return False
    ins = [w for w in graph.get("wires", []) if w.get("to_node") == node_id]
    a = [w for w in ins if w.get("to_socket") == "A"]
    b = [w for w in ins if w.get("to_socket") == "B"]
    return len(a) == 1 and len(b) == 1 and is_live_cutter(_node(graph, b[0].get("from_node")))


def cut_output(graph: dict, cutter: dict, operation: str) -> tuple:
    """(new graph, Boolean id): everything `graph` gives its Field Output, cut ("subtract") or
    intersected ("intersect") with the node `cutter` (as in add_branch), last of all: after
    the modifiers that apply to the whole part.

    Raises:
        ValueError: another operation, or not exactly one Field wire goes into one Field Output.
    """
    if operation not in ("subtract", "intersect"):
        raise ValueError(f"the output is cut or intersected, not {operation!r}")
    outs = {n.get("id") for n in graph.get("nodes", []) if n.get("type") == "field_output"}
    feeds = [w for w in graph.get("wires", [])
             if w.get("to_node") in outs and w.get("to_socket") == "Field"]
    if len(outs) != 1 or len(feeds) != 1:
        raise ValueError("nothing is wired into the graph's Field Output")
    new = copy.deepcopy(graph)
    cid = new_node_id(new, cutter["type"])
    new["nodes"].append({"id": cid, "type": cutter["type"],
                         "params": copy.deepcopy(cutter.get("params", {}))})
    bid = new_node_id(new, "boolean")
    new["nodes"].append({"id": bid, "type": "boolean",
                         "params": {"operation": operation, "k": 0.0, "bevels": []}})
    feed = feeds[0]
    new["wires"] = [w for w in new["wires"] if w != feed]
    new["wires"] += [_wire(feed["from_node"], feed["from_socket"], bid, "A"),
                     _wire(cid, "Field", bid, "B"),
                     _wire(bid, "Field", feed["to_node"], "Field")]
    return new, bid


def _check_root(graph: dict) -> None:
    """Raise ValueError unless `graph`'s `root` is a Union that reaches `out`'s Field, directly
    or through the part stack (part_stack)."""
    root = _node(graph, ROOT_ID)
    if root.get("type") != "boolean" or root.get("params", {}).get("operation") != "union":
        raise ValueError(f"node {ROOT_ID!r} is not a Union")
    part_stack(graph)


def add_part_modifier(graph: dict, node: dict) -> tuple:
    """(new graph, new id): `node` inserted at the top of the part stack, just before `out`.

    `node` is as in add_branch. The new node takes the Field wire that went into `out` on its
    "Field" input, and its Field output goes into `out`. So it applies to everything in the
    part: every branch, and the modifiers already on the stack.

    Raises:
        ValueError: `node`'s type is unknown or has no "Field" input; or `graph` has no root
            Union reaching `out` (_check_root).
    """
    from freecad.fields.core.graph.field_node import FIELD_NODE_REGISTRY
    cls = FIELD_NODE_REGISTRY.get(node["type"])
    if cls is None or "Field" not in [s.name for s in cls().inputs]:
        raise ValueError(f"node type {node['type']!r} has no Field input")
    _check_root(graph)
    top = (part_stack(graph) or [ROOT_ID])[-1]
    new = copy.deepcopy(graph)
    nid = new_node_id(new, node["type"])
    new["nodes"].append({"id": nid, "type": node["type"],
                         "params": copy.deepcopy(node.get("params", {}))})
    for w in new["wires"]:
        if w.get("from_node") == top and w.get("from_socket") == "Field":
            w["from_node"] = nid
    new["wires"].append(_wire(top, "Field", nid, "Field"))
    return new, nid


def new_node_id(graph: dict, prefix: str) -> str:
    """`prefix`_N for the smallest N >= 1 that no node of `graph` uses."""
    used = {n.get("id") for n in graph.get("nodes", [])}
    i = 1
    while f"{prefix}_{i}" in used:
        i += 1
    return f"{prefix}_{i}"


def add_branch(graph: dict, node: dict, feed=None) -> tuple:
    """(new graph, new id): `node` joined to the root Union, right before the output.

    `node` is {"type": ..., "params": {...}} with nothing wired into it; an "id" in it is
    ignored. The new node's id is new_node_id(graph, node["type"]), and its "Field"
    output is wired into the root Union's A socket.

    `feed` is None, one (source, socket) pair, or a list of pairs: each `source` is a
    node dict as `node` is, added with the id new_node_id gives its type once the new node
    is in, and its `socket` output is wired into the new node's `socket` input; a Fill's is
    ({"type": "object_input", ...}, "Curve"). A feed may also be (source, out_socket,
    in_socket): `source`'s `out_socket` output is wired into the new node's `in_socket`
    input. The source is not wired into the root Union.

    Raises:
        ValueError: `graph` has no root Union feeding the Field Output.
    """
    _check_root(graph)
    new = copy.deepcopy(graph)
    nid = new_node_id(new, node["type"])
    new["nodes"].append({"id": nid, "type": node["type"],
                         "params": copy.deepcopy(node.get("params", {}))})
    feeds = [] if feed is None else ([feed] if isinstance(feed, tuple) else list(feed))
    for f in feeds:
        source, out_socket, in_socket = f if len(f) == 3 else (f[0], f[1], f[1])
        sid = new_node_id(new, source["type"])
        new["nodes"].append({"id": sid, "type": source["type"],
                             "params": copy.deepcopy(source.get("params", {}))})
        new["wires"].append(_wire(sid, out_socket, nid, in_socket))
    new["wires"].append(_wire(nid, "Field", ROOT_ID, "A"))
    return new, nid


def add_subgraph(graph: dict, sub: dict) -> tuple:
    """(new graph, top id, {sub id: new id}): `sub`'s nodes added to `graph` under fresh ids.

    `sub` is a whole graph as field_tree_to_graph returns it: nodes, wires and exactly one
    field_output. Every node but the output is added, in `sub`'s order, with the id
    new_node_id gives its type at that point; every wire between two added nodes is copied
    with the new ids. The top is the node wired into the output's Field input. It is wired to
    nothing, so the caller wires it. Neither `graph` nor `sub` is changed.

    Raises:
        ValueError: `sub` has other than exactly one field_output, or other than exactly one
            wire into its Field input.
    """
    outs = [n for n in sub.get("nodes", []) if n.get("type") == "field_output"]
    if len(outs) != 1:
        raise ValueError(f"the subgraph has {len(outs)} Field Outputs, not one")
    out_id = outs[0]["id"]
    tops = [w["from_node"] for w in sub.get("wires", [])
            if w.get("to_node") == out_id and w.get("to_socket") == "Field"]
    if len(tops) != 1:
        raise ValueError(f"{len(tops)} wires go into the subgraph's Field Output, not one")
    new = copy.deepcopy(graph)
    ids = {}
    for n in sub["nodes"]:
        if n["id"] == out_id:
            continue
        nid = new_node_id(new, n["type"])
        ids[n["id"]] = nid
        new["nodes"].append({"id": nid, "type": n["type"],
                             "params": copy.deepcopy(n.get("params", {}))})
    for w in sub.get("wires", []):
        if w.get("from_node") in ids and w.get("to_node") in ids:
            new["wires"].append(_wire(ids[w["from_node"]], w.get("from_socket", "Field"),
                                      ids[w["to_node"]], w["to_socket"]))
    return new, ids[tops[0]], ids


def _out_wires(graph: dict, node_id: str) -> list:
    """Every wire leaving `node_id`'s Field output."""
    return [w for w in graph.get("wires", [])
            if w.get("from_node") == node_id and w.get("from_socket") == "Field"]


def branch_stack(graph: dict, node_id: str) -> list:
    """[node_id, first node after it, ..., top]: `node_id` and the nodes chained after it.

    The next node is chained when it takes the current top's one Field wire on its
    "Field" input and is neither a Boolean nor the Field Output. The top is the last id;
    its one Field wire is where the stack goes.

    Raises:
        ValueError: `node_id` is not in the graph, or is `root` or `out`; or a node of the
            stack has other than exactly one Field wire leaving it.
    """
    _node(graph, node_id)
    if node_id in (ROOT_ID, OUT_ID):
        raise ValueError(f"node {node_id!r} is not in a branch's stack")
    stack = [node_id]
    while True:
        outs = _out_wires(graph, stack[-1])
        if len(outs) != 1:
            raise ValueError(f"node {stack[-1]!r} feeds {len(outs)} wires; "
                             f"combine it in the graph editor")
        nxt = _node(graph, outs[0]["to_node"])
        if (nxt.get("type") in ("boolean", "field_output")
                or outs[0].get("to_socket") != "Field" or nxt["id"] in stack):
            return stack
        stack.append(nxt["id"])


def remove_branch(graph: dict, node_id: str) -> dict:
    """A copy of `graph` without the root branch `node_id` and its feeds.

    `node_id` must be a bare root branch: wired into the root Union, with nothing stacked
    on it (branch_stack is [node_id]). Its feeds are the nodes upstream of it that feed
    nothing else (a Fill's Object Input); they go with it, and so do every wire to or
    from a removed node.

    Raises:
        ValueError: `node_id` is not in the graph, is `root` or `out`, is not wired into
            the root Union, or has something stacked on it.
    """
    _check_root(graph)
    if branch_stack(graph, node_id) != [node_id]:
        raise ValueError(f"node {node_id!r} has nodes stacked on it")
    if node_id not in (root_branches(graph) or []):
        raise ValueError(f"node {node_id!r} is not a root branch")
    gone = {node_id}
    changed = True
    while changed:
        changed = False
        for n in graph.get("nodes", []):
            nid = n.get("id")
            if nid in gone or nid in (ROOT_ID, OUT_ID):
                continue
            outs = [w for w in graph.get("wires", []) if w.get("from_node") == nid]
            if outs and all(w.get("to_node") in gone for w in outs):
                gone.add(nid)
                changed = True
    new = copy.deepcopy(graph)
    new["nodes"] = [n for n in new["nodes"] if n.get("id") not in gone]
    new["wires"] = [w for w in new["wires"]
                    if w.get("from_node") not in gone and w.get("to_node") not in gone]
    return new


_PROTECTED_OUTPUT_TYPES = ("field_output", "curve_output", "points_output")
_FEED_TYPES = ("object_input", "parameter")


def _is_union_node(graph: dict, node_id: str) -> bool:
    """True when `node_id` exists in `graph` and is a union Boolean node."""
    for n in graph.get("nodes", []):
        if n.get("id") == node_id:
            return (n.get("type") == "boolean"
                    and (n.get("params") or {}).get("operation", "union") == "union")
    return False


def _is_multi_input_socket(graph: dict, node_id: str, socket_name: str) -> bool:
    """True when `node_id`'s `socket_name` accepts multiple incoming wires."""
    from freecad.fields.core.graph.field_node import FIELD_NODE_REGISTRY
    node = _node(graph, node_id)
    cls = FIELD_NODE_REGISTRY.get(node.get("type"))
    return cls is not None and socket_name in getattr(cls, "multi_inputs", ())


def _exclusive_feeds(graph: dict, wires: list, gone: set) -> set:
    """`gone` extended with upstream feed nodes (`_FEED_TYPES`) whose outgoing wires in
    `wires` are non-empty and all terminate inside `gone`."""
    gone = set(gone)
    changed = True
    while changed:
        changed = False
        for n in graph.get("nodes", []):
            nid = n.get("id")
            if nid in gone or nid in (ROOT_ID, OUT_ID):
                continue
            if n.get("type") not in _FEED_TYPES:
                continue
            outs = [w for w in wires if w.get("from_node") == nid]
            if outs and all(w.get("to_node") in gone for w in outs):
                gone.add(nid)
                changed = True
    return gone


def remove_node(graph: dict, node_id: str) -> dict:
    """A copy of `graph` with `node_id` removed, rewiring pass-throughs or raising if needed.

    - Protected nodes (`root`, `out`, or any `*_output` node) cannot be removed.
    - Single-input Field pass-through nodes (modifiers) with one incoming Field wire and only
      Field outgoing wires are bypassed by rewiring their incoming source to their targets.
    - Boolean nodes with outgoing Field wires rewire `A` (and `B` for `union` when all targets
      accept multiple wires) to their outgoing targets; otherwise they raise if downstream nodes
      cannot accept multiple inputs.
    - Root branches wired only into the union `root` (and disconnected nodes) are removed along
      with any exclusive upstream feed nodes (`object_input`, `parameter`).
    - Any other node with non-root outgoing dependencies raises `ValueError`.

    Raises:
        ValueError: `node_id` is missing, protected, forms a self-loop, or has dependent nodes
            that cannot be rewired.
    """
    node = _node(graph, node_id)
    if node_id in (ROOT_ID, OUT_ID) or node.get("type") in _PROTECTED_OUTPUT_TYPES:
        raise ValueError(f"cannot remove protected node {node_id!r}")

    wires = graph.get("wires", [])
    in_wires = [w for w in wires if w.get("to_node") == node_id]
    out_wires = [w for w in wires if w.get("from_node") == node_id]
    root_union = _is_union_node(graph, ROOT_ID)
    dependent_wires = [w for w in out_wires
                       if not (root_union and w.get("to_node") == ROOT_ID)]

    def _dependents_error():
        deps = []
        for w in dependent_wires:
            tn = w.get("to_node")
            if tn and tn not in deps:
                deps.append(tn)
        raise ValueError(f"cannot remove {node_id!r}: node(s) {', '.join(deps)} depend on it")

    replacement_wires = []
    drop_wires = list(in_wires) + list(out_wires)
    ntype = node.get("type")

    if out_wires:
        if not all(w.get("from_socket") == "Field" for w in out_wires):
            if dependent_wires:
                _dependents_error()
        elif ntype == "boolean":
            a_wires = [w for w in in_wires if w.get("to_socket") == "A"]
            b_wires = [w for w in in_wires if w.get("to_socket") == "B"]
            op = (node.get("params") or {}).get("operation", "union")
            keep = (a_wires + b_wires) if op == "union" else a_wires
            if dependent_wires:
                if not keep:
                    _dependents_error()
                if len(keep) > 1 and any(
                    not _is_multi_input_socket(graph, w.get("to_node"), w.get("to_socket"))
                    for w in out_wires
                ):
                    _dependents_error()
            for src in keep:
                if src.get("from_node") == node_id:
                    raise ValueError(f"cannot rewire self-loop on {node_id!r}")
                for dst in out_wires:
                    to_sock = ("A" if (root_union and dst.get("to_node") == ROOT_ID)
                               else dst.get("to_socket"))
                    replacement_wires.append(_wire(
                        src["from_node"], src.get("from_socket", "Field"),
                        dst["to_node"], to_sock,
                    ))
        else:
            in_field = [w for w in in_wires if w.get("to_socket") == "Field"]
            if len(in_field) == 1:
                src = in_field[0]
                if src.get("from_node") == node_id:
                    raise ValueError(f"cannot rewire self-loop on {node_id!r}")
                for dst in out_wires:
                    replacement_wires.append(_wire(
                        src["from_node"], src.get("from_socket", "Field"),
                        dst["to_node"], dst.get("to_socket", "Field"),
                    ))
            elif dependent_wires:
                _dependents_error()

    drop_set = set(map(id, drop_wires))
    new_wires = [copy.deepcopy(w) for w in wires if id(w) not in drop_set]
    for rw in replacement_wires:
        if rw not in new_wires:
            new_wires.append(rw)

    gone = _exclusive_feeds(graph, new_wires + in_wires, {node_id})
    new = copy.deepcopy(graph)
    new["nodes"] = [n for n in new["nodes"] if n.get("id") not in gone]
    new["wires"] = [w for w in new_wires
                    if w.get("from_node") not in gone and w.get("to_node") not in gone]
    return new


def insert_after(graph: dict, node_id: str, node: dict) -> tuple:
    """(new graph, new id): `node` placed straight after `node_id`.

    Every Field wire that left `node_id` now leaves the new node, and `node_id`'s Field
    output feeds the new node's "Field" input. `node` is as in add_branch.

    Raises:
        ValueError: `node_id` is not in the graph or is `root` or `out`; or `node`'s
            type is unknown or has no "Field" input.
    """
    from freecad.fields.core.graph.field_node import FIELD_NODE_REGISTRY
    _node(graph, node_id)
    if node_id in (ROOT_ID, OUT_ID):
        raise ValueError(f"cannot insert after {node_id!r}")
    cls = FIELD_NODE_REGISTRY.get(node["type"])
    if cls is None or "Field" not in [s.name for s in cls().inputs]:
        raise ValueError(f"node type {node['type']!r} has no Field input")
    new = copy.deepcopy(graph)
    nid = new_node_id(new, node["type"])
    new["nodes"].append({"id": nid, "type": node["type"],
                         "params": copy.deepcopy(node.get("params", {}))})
    for w in new["wires"]:
        if w.get("from_node") == node_id and w.get("from_socket") == "Field":
            w["from_node"] = nid
    new["wires"].append(_wire(node_id, "Field", nid, "Field"))
    return new, nid


def _downstream(graph: dict, node_id: str) -> set:
    """Every node a wire path from `node_id` reaches, `node_id` excluded."""
    seen, todo = set(), [node_id]
    while todo:
        cur = todo.pop()
        for w in graph.get("wires", []):
            if w.get("from_node") == cur and w.get("to_node") not in seen:
                seen.add(w["to_node"])
                todo.append(w["to_node"])
    return seen


def combine(graph: dict, a_id: str, b_id: str, operation: str) -> tuple:
    """(new graph, Boolean id): the branches of `a_id` and `b_id` combined, in that order.

    A new Boolean node takes the top of branch_stack(a_id) on A and the top of
    branch_stack(b_id) on B, and is wired to where A's stack went. B's stack must go into
    the root Union; that wire is removed. So Cut of (Box, Sphere) is Box minus Sphere,
    each with its modifiers.

    Raises:
        ValueError: unknown operation; a_id == b_id; branch_stack raises for either; the
            stacks share a node; B's stack does not go into `root` (it is already
            combined: edit the graph); A's stack goes into B's stack; or A's stack does not
            go into `root` either (combine its boolean instead).
    """
    if operation not in _OPERATIONS:
        raise ValueError(f"unknown operation {operation!r}")
    if a_id == b_id:
        raise ValueError("combine needs two different nodes")
    _check_root(graph)
    sa, sb = branch_stack(graph, a_id), branch_stack(graph, b_id)
    if set(sa) & set(sb):
        raise ValueError(f"{a_id!r} and {b_id!r} are in one stack")
    b_exit = _out_wires(graph, sb[-1])[0]
    if b_exit["to_node"] != ROOT_ID:
        raise ValueError(f"{b_id!r} is already combined into {b_exit['to_node']!r}; "
                         f"combine it in the graph editor")
    a_exit = _out_wires(graph, sa[-1])[0]
    if a_exit["to_node"] in sb or set(sb) & _downstream(graph, sa[-1]):
        raise ValueError(f"{a_id!r} is inside {b_id!r}'s branch")
    if a_exit["to_node"] != ROOT_ID:
        raise ValueError(f"{a_id!r} is already combined into {a_exit['to_node']!r}; "
                         f"combine its boolean instead")
    new = copy.deepcopy(graph)
    bid = new_node_id(new, "boolean")
    new["nodes"].append({"id": bid, "type": "boolean",
                         "params": {"operation": operation, "k": 0.0, "bevels": []}})
    new["wires"] = [w for w in new["wires"] if w != a_exit and w != b_exit]
    new["wires"] += [_wire(sa[-1], "Field", bid, "A"),
                     _wire(sb[-1], "Field", bid, "B"),
                     _wire(bid, "Field", a_exit["to_node"], a_exit["to_socket"])]
    return new, bid


def root_branches(graph):
    """The ids wired into the root Union, in wire order, each once; [] when the root is
    hidden; None when the branches cannot be drawn separately: there is no root Union
    feeding the output, it is not a plain union (k != 0, or bevels set), or the part has a
    part stack (part_stack is not empty), whose modifiers need the whole part as one field.
    """
    try:
        _check_root(graph)
        stack = part_stack(graph)
    except ValueError:
        return None
    params = _node(graph, ROOT_ID).get("params", {})
    if params.get("visible", True) is False:
        return []
    if stack:
        return None
    if float(params.get("k", 0.0)) != 0.0 or params.get("bevels"):
        return None
    ids = []
    for w in graph.get("wires", []):
        if w.get("to_node") == ROOT_ID and w.get("from_node") not in ids:
            ids.append(w["from_node"])
    return ids


def branch_of(graph, node_id):
    """The root branch (an id root_branches gives) whose build uses `node_id`, else None: the first
    branch, in root_branches order, that `node_id` feeds. ROOT_ID when the branches cannot be drawn
    separately (root_branches is None) and `node_id` is in the graph."""
    ids = root_branches(graph)
    if ids is None:
        known = {n.get("id") for n in graph.get("nodes", [])}
        return ROOT_ID if node_id in known else None
    for pid in ids:
        if node_id in _upstream(graph, pid):
            return pid
    return None


def _is_plain_union(node: dict) -> bool:
    """True for a Boolean that adds its inputs with nothing between them: operation "union",
    k == 0, no bevels, not hidden (the test root_branches applies to the root)."""
    p = node.get("params") or {}
    return (node.get("type") == "boolean" and p.get("operation") == "union"
            and float(p.get("k", 0.0)) == 0.0 and not p.get("bevels")
            and p.get("visible", True) is not False)


def pick_leaves(graph, branch_id) -> list:
    """The nodes a long press on root branch `branch_id` lists, in walk order, each
    once. The walk starts at `branch_id` and goes upstream: a plain-union Boolean
    (_is_plain_union) is descended into, each wire into it in wire order; a node that is not
    a Boolean and has exactly one wire into its "Field" input is passed through to that wire's
    source; any other node is a leaf (a primitive, a part_instance, a Cut or Common, a
    smooth union). [branch_id] when the walk meets no plain union, so such a branch keeps
    today's one pie entry.

    Raises:
        ValueError: a node on the walk is not in the graph (_node).
    """
    leaves, seen = [], set()
    met_union = False

    def walk(nid):
        nonlocal met_union
        if nid in seen:
            return
        seen.add(nid)
        node = _node(graph, nid)
        ins = [w for w in graph.get("wires", []) if w.get("to_node") == nid]
        if _is_plain_union(node):
            met_union = True
            for w in ins:
                walk(w.get("from_node"))
            return
        field_ins = [w for w in ins if w.get("to_socket") == "Field"]
        if node.get("type") != "boolean" and len(field_ins) == 1:
            walk(field_ins[0].get("from_node"))
            return
        leaves.append(nid)

    walk(branch_id)
    return leaves if met_union else [branch_id]


def _upstream(graph, node_id) -> set:
    """`node_id` and every node with a wire path into it."""
    feeds = {}
    for w in graph.get("wires", []):
        feeds.setdefault(w.get("to_node"), []).append(w.get("from_node"))
    seen, todo = {node_id}, [node_id]
    while todo:
        for src in feeds.get(todo.pop(), ()):
            if src not in seen:
                seen.add(src)
                todo.append(src)
    return seen


def branch_key(graph, node_id):
    """A string equal for two graphs when `node_id`'s branch builds the same field, else
    different: the branch's nodes (id, type, params; not the editor's "pos") and the
    wires among them, sorted. None when a node of the branch has an unknown type or
    reads the document (FieldNode.reads_outside): such a branch is rebuilt every time.
    """
    import json
    from freecad.fields.core.graph.field_node import FIELD_NODE_REGISTRY
    ids = _upstream(graph, node_id)
    nodes = []
    for n in graph.get("nodes", []):
        if n.get("id") not in ids:
            continue
        from .param_expressions import expressions_of
        cls = FIELD_NODE_REGISTRY.get(n.get("type"))
        if cls is None or expressions_of(n.get("params")) or cls().reads_outside(n.get("params") or {}):
            return None
        nodes.append({"id": n.get("id"), "type": n.get("type"), "params": n.get("params", {})})
    nodes.sort(key=lambda n: n["id"])
    wires = sorted((w.get("from_node"), w.get("from_socket"), w.get("to_node"), w.get("to_socket"))
                   for w in graph.get("wires", [])
                   if w.get("from_node") in ids and w.get("to_node") in ids)
    return json.dumps({"nodes": nodes, "wires": wires}, sort_keys=True)


def param_wires(graph: dict, node_id: str) -> dict:
    """`{key: (from_node, from_socket)}` for every `param:<key>` wire into `node_id`."""
    out = {}
    for w in graph.get("wires", []):
        if w.get("to_node") != node_id:
            continue
        ts = w.get("to_socket")
        if isinstance(ts, str) and ts.startswith("param:"):
            out[ts[6:]] = (w.get("from_node"), w.get("from_socket"))
    return out


def wired_param_keys(graph: dict, node_id: str) -> tuple:
    """The param keys of `node_id` driven by `param:` wires."""
    return tuple(param_wires(graph, node_id).keys())
