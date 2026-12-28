# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Pure helpers for node comments, socket compatibility, and subgraph grouping."""

from __future__ import annotations

import copy
from typing import Any


def set_node_comment(graph_data: dict[str, Any], node_id: str, comment: str) -> bool:
    """Set or clear ``comment`` on ``node_id`` in ``graph_data['nodes']``."""
    for node in graph_data.get("nodes", []):
        if node.get("id") == node_id:
            text = str(comment).strip()
            if text:
                node["comment"] = text
            else:
                node.pop("comment", None)
            return True
    return False


def get_node_comment(graph_data: dict[str, Any], node_id: str) -> str:
    """Return the comment string for ``node_id`` (or ``""`` if absent)."""
    for node in graph_data.get("nodes", []):
        if node.get("id") == node_id:
            return str(node.get("comment", ""))
    return ""


def compatible_socket_types(source_type: str) -> tuple[str, ...]:
    """Return socket type names compatible with ``source_type``."""
    if source_type == "SHAPE_2D":
        return ("SHAPE_2D", "LAYERS")
    if source_type == "LAYERS":
        return ("LAYERS", "SHAPE_2D")
    return (source_type,)


def group_selection_into_subgraph(
    graph_data: dict[str, Any],
    selected_ids: list[str] | set[str],
    name: str = "Subgraph",
) -> tuple[dict[str, Any], str]:
    """Group ``selected_ids`` into a new ``subgraph`` node and rewire connections."""
    sel = set(selected_ids)
    if not sel:
        raise ValueError("Cannot group an empty selection")

    nodes = list(graph_data.get("nodes", []))
    node_ids = {n.get("id") for n in nodes}
    missing = sel - node_ids
    if missing:
        raise ValueError(f"Unknown node IDs in selection: {sorted(missing)}")

    conn_key = "connections" if "connections" in graph_data else "wires"
    conns = list(graph_data.get(conn_key, []))

    inside = [copy.deepcopy(n) for n in nodes if n.get("id") in sel]
    outside = [copy.deepcopy(n) for n in nodes if n.get("id") not in sel]

    k = 1
    while f"subgraph_{k}" in node_ids:
        k += 1
    sub_id = f"subgraph_{k}"

    internal: list[dict[str, Any]] = []
    rewired_outside: list[dict[str, Any]] = []
    for c in conns:
        src = c.get("from_node") or c.get("source")
        dst = c.get("to_node") or c.get("target")
        c_copy = copy.deepcopy(c)
        if src in sel and dst in sel:
            internal.append(c_copy)
        elif src not in sel and dst in sel:
            if "to_node" in c_copy:
                c_copy["to_node"] = sub_id
            if "target" in c_copy:
                c_copy["target"] = sub_id
            rewired_outside.append(c_copy)
        elif src in sel and dst not in sel:
            if "from_node" in c_copy:
                c_copy["from_node"] = sub_id
            if "source" in c_copy:
                c_copy["source"] = sub_id
            rewired_outside.append(c_copy)
        else:
            rewired_outside.append(c_copy)

    avg_x = sum(float((n.get("pos") or [0.0, 0.0])[0]) for n in inside) / len(inside)
    avg_y = sum(float((n.get("pos") or [0.0, 0.0])[1]) for n in inside) / len(inside)
    sub_node = {
        "id": sub_id,
        "type": "subgraph",
        "pos": [avg_x, avg_y],
        "params": {
            "name": name,
            "graph": {"nodes": inside, conn_key: internal},
        },
    }
    outside.append(sub_node)

    new_graph = copy.deepcopy(graph_data)
    new_graph["nodes"] = outside
    new_graph[conn_key] = rewired_outside
    return new_graph, sub_id
