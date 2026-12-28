# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Node-editor capture: each graph write while recording is one `graph_edit` line.

`graph_diff(old, new)` is a pure account of one edit (no Qt, no FreeCAD). `record_graph_edit`
writes the graph after the edit to <recording>/graphs/<n>.json and records the line, with the
target (`target_of`) and the steps. Replay writes the recorded graph back, so no gesture is kept.

Files are numbered 1, 2, 3 ... by counting what `graphs/` holds, not by seq: the seq of the line
is not known until the recorder writes it.
"""
import json
import os

from freecad.fields.core import fld_logger

_WIRE_KEYS = ("from_node", "from_socket", "to_node", "to_socket")


def _is_graph(value):
    """A param that holds a nested graph (a subgraph): a dict with a list of nodes."""
    return isinstance(value, dict) and isinstance(value.get("nodes"), list)


def _nodes(graph):
    return {n.get("id"): n for n in (graph or {}).get("nodes", []) or []}


def _wires(graph):
    return {tuple(str(w.get(k, "")) for k in _WIRE_KEYS)
            for w in (graph or {}).get("wires", []) or []}


def _wire_step(op, wire):
    return {"op": op, **dict(zip(_WIRE_KEYS, wire))}


def _pos(node):
    pos = node.get("pos")
    if not isinstance(pos, (list, tuple)) or len(pos) < 2:
        return None
    return [round(float(pos[0]), 1), round(float(pos[1]), 1)]


def graph_diff(old, new):
    """The steps that turn graph `old` into graph `new`; each graph is a `get_graph_data()` dict.

    `None` or `{}` is an empty graph. Order: add, remove, connect, disconnect, move, then
    param/subgraph; within each, by node id (then wire tuple, then param key).
    """
    old_nodes, new_nodes = _nodes(old), _nodes(new)
    steps = []
    for nid in sorted(set(new_nodes) - set(old_nodes), key=str):
        steps.append({"op": "add", "id": nid, "type": new_nodes[nid].get("type")})
    for nid in sorted(set(old_nodes) - set(new_nodes), key=str):
        steps.append({"op": "remove", "id": nid, "type": old_nodes[nid].get("type")})
    old_wires, new_wires = _wires(old), _wires(new)
    for wire in sorted(new_wires - old_wires):
        steps.append(_wire_step("connect", wire))
    for wire in sorted(old_wires - new_wires):
        steps.append(_wire_step("disconnect", wire))
    shared = sorted(set(old_nodes) & set(new_nodes), key=str)
    for nid in shared:
        a, b = _pos(old_nodes[nid]), _pos(new_nodes[nid])
        if a is not None and b is not None and a != b:
            steps.append({"op": "move", "id": nid, "from": a, "to": b})
    for nid in shared:
        old_params = old_nodes[nid].get("params") or {}
        new_params = new_nodes[nid].get("params") or {}
        for key in sorted(set(old_params) | set(new_params), key=str):
            a, b = old_params.get(key), new_params.get(key)
            if a == b:
                continue
            if _is_graph(a) or _is_graph(b):
                inner = graph_diff(a if _is_graph(a) else None, b if _is_graph(b) else None)
                if inner:
                    steps.append({"op": "subgraph", "id": nid, "key": key, "steps": inner})
            else:
                steps.append({"op": "param", "id": nid, "key": key, "old": a, "new": b})
    return steps


def target_of(editor):
    """What `editor` edits (`editor.session_target()`), or None when it has none or it fails."""
    try:
        return editor.session_target()
    except Exception as e:
        fld_logger.debug(f"[Session] graph editor target not read: {e}")
        return None


def _parse(text):
    try:
        return json.loads(text) if text else None
    except (TypeError, ValueError):
        return None


def _write_graph(folder, text):
    """Save `text` as <folder>/graphs/<n>.json; returns its path relative to the folder."""
    graphs = os.path.join(folder, "graphs")
    os.makedirs(graphs, exist_ok=True)
    n = len(os.listdir(graphs)) + 1
    rel = f"graphs/{n}.json"
    with open(os.path.join(folder, rel), "w", encoding="utf-8") as f:
        f.write(text)
    return rel


def record_graph_edit(editor, prop, old_json, new_json, action):
    """Record one graph write as a `graph_edit` line. Does nothing when not recording or when
    the graph did not change. A failure is logged and never reaches the editor."""
    from freecad.fields.core.session import recorder
    if not recorder.ACTIVE or old_json == new_json:
        return
    try:
        folder = recorder.current_folder()
        steps = graph_diff(_parse(old_json), _parse(new_json))
        rel = _write_graph(folder, new_json if isinstance(new_json, str) else json.dumps(new_json))
        recorder.record("graph_edit", **(target_of(editor) or {}), prop=prop, action=action,
                        file=rel, steps=steps)
    except Exception as e:
        fld_logger.error(f"[Session] graph edit not recorded: {e}")


def _find_target(target):
    """(doc, obj, reason): the logged target's document and object, or a reason."""
    import FreeCAD
    name = target.get("doc")
    try:
        doc = FreeCAD.getDocument(name)
    except Exception as e:
        fld_logger.debug(f"[Session] document {name!r} not found: {e}")
        doc = None
    if doc is None:
        return None, None, f"no document {name}"
    obj = doc.getObject(target.get("obj"))
    if obj is None:
        return doc, None, f"no object {target.get('obj')}"
    return doc, obj, ""


def apply_graph(target, prop, text, tx_name):
    """Write the recorded graph `text` to the logged `target` in one transaction named `tx_name`,
    then recompute. Returns (ok, reason). Inverse of `record_graph_edit`.

    `target` is the logged dict (`editor`, `doc`, `obj`, optional `node`). A field target
    writes `obj.<prop>`; a noise target with `node` writes that node's graph through the
    modifier adapter (`prop` is "NodeGraphJson"), as the noise editor does.
    """
    doc, obj, reason = _find_target(target)
    if obj is None:
        return False, reason
    node = target.get("node")
    try:
        if node is not None:
            from freecad.fields.core.graph.modifier_access import ModifierNodeAdapter
            with ModifierNodeAdapter(obj, node).edit_step(tx_name) as adapter:
                setattr(adapter, prop, text)
        else:
            from freecad.fields.core.graph.modifier_access import doc_step
            with doc_step(doc, tx_name):
                setattr(obj, prop, text)
        doc.recompute()
    except Exception as e:
        fld_logger.error(f"[Session] graph edit not applied: {e}")
        return False, f"write failed: {e}"
    return True, ""


def record_editor_event(editor, kind):
    """Record `graph_editor_open` / `graph_editor_close` with the editor's target."""
    from freecad.fields.core.session import recorder
    if not recorder.ACTIVE:
        return
    try:
        recorder.record(kind, **(target_of(editor) or {}))
    except Exception as e:
        fld_logger.error(f"[Session] {kind} not recorded: {e}")
