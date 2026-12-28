# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.graph_layout

Positions for a graph's nodes in the editor, for graphs that were built without any.
"""

COLUMN_SPACING = 240.0
ROW_SPACING = 150.0


def _has_pos(node):
    pos = node.get("pos")
    return isinstance(pos, (list, tuple)) and len(pos) == 2


CARD_MARGIN = 20.0


def _overlaps(a, b):
    """Whether rects (x, y, w, h) `a` and `b` share area."""
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def free_position(pos, size, others, margin=CARD_MARGIN, max_steps=16):
    """`pos` (x, y) moved so a card of `size` (w, h) overlaps none of `others` (rects x, y, w, h).

    A free `pos` comes back unchanged. Otherwise the card steps right by its width plus
    `margin`, up to `max_steps` times; when no step to the right is free it goes back to the
    first column, down by its height plus `margin`, and tries the row again."""
    w, h = size
    x0, y0 = pos
    row = 0
    while True:
        y = y0 + row * (h + margin)
        for step in range(max_steps):
            x = x0 + step * (w + margin)
            if not any(_overlaps((x, y, w, h), o) for o in others):
                return (x, y)
        row += 1


COLUMN_GAP, ROW_GAP = 50.0, 24.0


def _columns(units, wires, size_of):
    """{unit: (x, y)} of `units` with their real sizes: columns by the longest way to a unit
    nothing reads (which is at x = 0), each as wide as its widest, their rows one under the other."""
    into = {u: [] for u in units}
    for a, b in wires:
        if a != b and a in into and b in into:
            into[a].append(b)
    depth = {}
    for start in units:             # without recursion: a chain can be hundreds long
        todo = [(start, iter(into[start]))]
        on_way = {start}
        while todo:
            unit, rest = todo[-1]
            nxt = next((c for c in rest if c not in depth and c not in on_way), None)
            if nxt is not None:
                on_way.add(nxt)
                todo.append((nxt, iter(into[nxt])))
                continue
            depth[unit] = max((1 + depth[c] for c in into[unit] if c in depth), default=0)
            on_way.discard(unit)
            todo.pop()
    columns = {}
    for u in units:
        columns.setdefault(depth[u], []).append(u)
    out, x = {}, 0.0
    for i, d in enumerate(sorted(columns)):         # in a cycle a number can be left out
        widest = max(size_of(u)[0] for u in columns[d])
        if i:
            x -= widest + COLUMN_GAP
        y = 0.0
        for u in columns[d]:
            out[u] = (x, y)
            y += size_of(u)[1] + ROW_GAP
    return out


def sized_layout(graph, size_of):
    """{node id: (x, y)} for every node: no two cards overlap, a group's stay together, and a folded
    group takes the place of one card. `size_of(node id)` is a card's (w, h)."""
    from freecad.fields.core.graph.node_groups import (
        PAD, TITLE_HEIGHT, folded_size, frame_of, groups_of, ports_of)
    ids = [n.get("id") for n in graph.get("nodes", [])]
    wires = [(w.get("from_node"), w.get("to_node")) for w in graph.get("wires", [])]
    inner, sizes, unit_of = {}, {}, {}
    for g in groups_of(graph):
        unit = ("group", g["id"])
        members = [n for n in ids if n in set(g["nodes"])]
        at = _columns(members, wires, size_of)
        x, y, w, h = frame_of([(*at[n], *size_of(n)) for n in members])
        inner[unit] = {n: (at[n][0] - x, at[n][1] - y) for n in members}
        sizes[unit] = (folded_size(*map(len, ports_of(graph, members))) if g["folded"] else (w, h))
        unit_of.update(dict.fromkeys(members, unit))
    units = list(dict.fromkeys(unit_of.get(n, n) for n in ids))
    at = _columns(units, [(unit_of.get(a, a), unit_of.get(b, b)) for a, b in wires],
                  lambda u: sizes[u] if u in sizes else size_of(u))
    out = {}
    for u, (x, y) in at.items():
        if u in inner:
            # In the first row a frame's title stands above it: its cards line up with those beside.
            up = PAD + TITLE_HEIGHT if y == 0.0 else 0.0
            out.update({n: (x + dx, y + dy - up) for n, (dx, dy) in inner[u].items()})
        else:
            out[u] = (x, y)
    return out


def auto_layout(graph, relayout_all=False):
    """Give every node a "pos" when any node lacks one. Returns whether it did.

    A node's column is the longest wire path from it to a node nothing reads (the
    Field Output, or a dangling node): that node sits at x = 0, its inputs one
    COLUMN_SPACING to the left, and so on. Rows run down each column in node order.
    When every node already has a position, nothing moves, unless `relayout_all` is
    set (the editor's Tidy): then every node is placed again.
    """
    nodes = [n for n in graph.get("nodes", []) if isinstance(n, dict)]
    if not relayout_all and all(_has_pos(n) for n in nodes):
        return False
    consumers = {n.get("id"): [] for n in nodes}
    for w in graph.get("wires", []):
        if not isinstance(w, dict):
            continue
        fn, tn = w.get("from_node"), w.get("to_node")
        if fn in consumers and tn in consumers:
            consumers[fn].append(tn)
    depth = {}

    def depth_of(nid, seen):
        if nid in depth:
            return depth[nid]
        if nid in seen:
            return 0   # a cycle: the compiler reports it; the layout only has to end
        seen = seen | {nid}
        d = 0 if not consumers[nid] else 1 + max(depth_of(c, seen) for c in consumers[nid])
        depth[nid] = d
        return d

    rows = {}
    for n in nodes:
        col = depth_of(n.get("id"), frozenset())
        row = rows.get(col, 0)
        rows[col] = row + 1
        n["pos"] = [-col * COLUMN_SPACING, row * ROW_SPACING]
    return True
