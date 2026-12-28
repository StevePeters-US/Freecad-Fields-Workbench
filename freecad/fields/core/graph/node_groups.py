# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.node_groups

Named groups of nodes in a graph: a colored frame round their cards in the editor, or one small
card when folded. `graph["groups"]` lists them:

    {"id": "group_1", "name": "Head", "nodes": [node ids], "folded": false}

A group is how the graph is shown and nothing else. Its nodes stay nodes of the graph, so what
builds, selects or edits nodes doesn't know of groups. A node is in one group at most.
"""

#: Sizes of a frame and of a folded group's card, in canvas units.
PAD, TITLE_HEIGHT = 16.0, 30.0
FOLDED_WIDTH, FOLDED_ROW = 190.0, 22.0


def groups_of(graph):
    """The graph's groups as new dicts, without nodes that are gone (or in an earlier group) and
    without groups that are left empty or make no sense."""
    left = {n.get("id") for n in graph.get("nodes", []) if isinstance(n, dict)}
    out, ids = [], set()
    listed = graph.get("groups")
    for g in listed if isinstance(listed, list) else []:
        if not isinstance(g, dict) or not g.get("id") or g["id"] in ids:
            continue
        members = [n for n in g.get("nodes") or [] if n in left]
        if not members:
            continue
        members = list(dict.fromkeys(members))
        left -= set(members)
        ids.add(g["id"])
        out.append({"id": g["id"], "name": str(g.get("name") or "Group"), "nodes": members,
                    "folded": bool(g.get("folded", False))})
    return out


def _store(graph, groups):
    if groups:
        graph["groups"] = groups
    else:
        graph.pop("groups", None)       # a graph without groups looks as it always did


def add_group(graph, node_ids, name="Group", folded=False):
    """Put `node_ids` into a new group of `graph`, out of any other; returns the group's id.
    Raises ValueError when there are none or one is not in the graph."""
    node_ids = list(dict.fromkeys(node_ids))
    known = {n.get("id") for n in graph.get("nodes", [])}
    missing = [n for n in node_ids if n not in known]
    if not node_ids or missing:
        raise ValueError(f"no such node: {', '.join(map(str, missing))}" if missing
                         else "a group needs at least one node")
    groups = groups_of(graph)
    for g in groups:
        g["nodes"] = [n for n in g["nodes"] if n not in node_ids]
    taken = {g["id"] for g in groups}
    gid = next(f"group_{i}" for i in range(1, len(taken) + 2) if f"group_{i}" not in taken)
    groups.append({"id": gid, "name": str(name).strip() or "Group", "nodes": node_ids,
                   "folded": bool(folded)})
    _store(graph, [g for g in groups if g["nodes"]])
    return gid


def edit_group(graph, group_id, name=None, folded=None):
    """Rename, fold or unfold group `group_id`. Raises ValueError when there is none."""
    groups = groups_of(graph)
    g = next((g for g in groups if g["id"] == group_id), None)
    if g is None:
        raise ValueError(f"no group {group_id!r}")
    if name is not None:
        g["name"] = str(name).strip() or "Group"
    if folded is not None:
        g["folded"] = bool(folded)
    _store(graph, groups)


def remove_group(graph, group_id):
    """Take the frame away; its nodes stay. Raises ValueError when there is no such group."""
    groups = groups_of(graph)
    if group_id not in {g["id"] for g in groups}:
        raise ValueError(f"no group {group_id!r}")
    _store(graph, [g for g in groups if g["id"] != group_id])


def ports_of(graph, node_ids):
    """(inputs, outputs) of the group `node_ids`: the sockets with a wire across its edge, each
    (node id, socket name) once, in wire order."""
    inside, ins, outs = set(node_ids), [], []
    for w in graph.get("wires", []):
        a, b = w.get("from_node"), w.get("to_node")
        if (a in inside) == (b in inside):
            continue
        port, ports = (((b, w.get("to_socket")), ins) if b in inside
                       else ((a, w.get("from_socket")), outs))
        if port not in ports:
            ports.append(port)
    return ins, outs


def folded_size(n_in, n_out):
    """(width, height) of a folded group's card with that many ports."""
    return FOLDED_WIDTH, TITLE_HEIGHT + 30.0 + max(n_in, n_out) * FOLDED_ROW


def frame_of(rects):
    """The frame (x, y, w, h) round card rects (x, y, w, h). A folded group's card has the same
    top left corner."""
    x0, y0 = min(r[0] for r in rects) - PAD, min(r[1] for r in rects) - PAD - TITLE_HEIGHT
    x1, y1 = max(r[0] + r[2] for r in rects) + PAD, max(r[1] + r[3] for r in rects) + PAD
    return x0, y0, x1 - x0, y1 - y0


def make_room(corner, small, big, others, unfolding):
    """How far each of `others` ({key: rect}) moves when the group at `corner` changes between its
    folded size `small` and its frame's `big` (w, h): {key: (dx, dy)}, the ones that move only. What is
    right of the group keeps its distance to it, and so does what is under it. Folding takes back
    what unfolding did."""
    (x, y), (w0, h0), (w1, h1) = corner, small, big
    dx, dy = max(w1 - w0, 0.0), max(h1 - h0, 0.0)
    right, under, sign = (x + w0, y + h0, 1.0) if unfolding else (x + w1, y + h1, -1.0)
    out = {}
    for key, (ox, oy, ow, _oh) in others.items():
        if ox >= right - 1e-6 and dx:
            out[key] = (sign * dx, 0.0)
        elif oy >= under - 1e-6 and ox < x + w1 and ox + ow > x and dy:
            out[key] = (0.0, sign * dy)
    return out
