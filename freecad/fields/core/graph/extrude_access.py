# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.extrude_access

The only code that reads or writes an Extrude node of the SDF part
(`node_extrude*`, `add_extrude_to_part`).
Tools go through this module, never through FieldGraphJson directly.
"""
import json
import FreeCAD
from freecad.fields.core import fld_logger

VALID_EXTRUDE_MODES = ("linear", "pipe", "sweep", "revolve", "loft")


def _graph_of(obj):
    """The parsed FieldGraphJson of a graph object, or None."""
    from freecad.fields.core.objects.fld_sdf_graph_object import FldSdfGraphProxy
    if not isinstance(getattr(obj, "Proxy", None), FldSdfGraphProxy):
        return None
    try:
        graph = json.loads(getattr(obj, "FieldGraphJson", "") or "{}")
    except ValueError as e:
        fld_logger.debug(f"extrude_access: FieldGraphJson is not valid JSON: {e}")
        return None
    return graph if isinstance(graph, dict) else None


#: The Extrude params a creator writes: every ExtrudeNode param but `mode`, which only
#: add_extrude_to_part sets.
EXTRUDE_KEYS = ("section_node", "height", "centered", "radius", "profile", "width", "profile_height",
                "start_scale", "end_scale", "twist", "cap_type", "axis_base", "axis_dir", "smooth")


def node_extrude(sdf, node_id):
    """The Extrude node dict `node_id` of `sdf`'s graph, its params a dict; else None."""
    graph = _graph_of(sdf)
    nodes = graph.get("nodes") if graph is not None else None
    if node_id is None or not isinstance(nodes, list):
        return None
    for n in nodes:
        if (isinstance(n, dict) and n.get("id") == node_id and n.get("type") == "extrude"
                and isinstance(n.get("params"), dict)):
            return n
    return None


def node_extrude_mode(sdf, node_id):
    """Extrude node `node_id`'s mode ('linear' when unset); None when it is not one."""
    node = node_extrude(sdf, node_id)
    return None if node is None else node["params"].get("mode", "linear")


def node_extrude_params(sdf, node_id) -> dict:
    """{key: value} for each of EXTRUDE_KEYS on Extrude node `node_id`: the node's value, or
    ExtrudeNode's default when it has none. {} when it is not an Extrude node of `sdf`."""
    node = node_extrude(sdf, node_id)
    if node is None:
        return {}
    from freecad.fields.core.graph.field_nodes import ExtrudeNode
    defaults = ExtrudeNode().default_params
    return {k: node["params"].get(k, defaults[k]) for k in EXTRUDE_KEYS}


def _wired_object(sdf, node_id, socket):
    """The document object an Object Input feeds into Extrude node `node_id`'s `socket`
    input; None when it is not an Extrude node, nothing or something else is wired there,
    or the object is gone."""
    if node_extrude(sdf, node_id) is None:
        return None
    graph = _graph_of(sdf)
    by_id = {n.get("id"): n for n in graph.get("nodes", []) if isinstance(n, dict)}
    for w in graph.get("wires", []):
        if (not isinstance(w, dict) or w.get("to_node") != node_id
                or w.get("to_socket") != socket):
            continue
        src = by_id.get(w.get("from_node"))
        if src is None or src.get("type") != "object_input":
            return None
        name = (src.get("params") or {}).get("object_name")
        doc = getattr(sdf, "Document", None)
        return doc.getObject(name) if doc and name else None
    return None


def node_extrude_curve(sdf, node_id):
    """The curve on Extrude node `node_id`'s Curve input (the path, or the straight profile)."""
    return _wired_object(sdf, node_id, "Curve")


def node_extrude_profile_curve(sdf, node_id):
    """The closed curve on Extrude node `node_id`'s Profile input (a sweep's `Curve` profile)."""
    return _wired_object(sdf, node_id, "Profile")


def graph_with_extrude(sdf, node_id, **params):
    """(graph, new graph): `sdf`'s parsed graph, and a copy with Extrude node `node_id`'s
    params updated by `params`.

    Raises:
        ValueError: `node_id` is not an Extrude node of `sdf`, or a keyword is not in
            EXTRUDE_KEYS.
    """
    if node_extrude(sdf, node_id) is None:
        raise ValueError(f"{node_id!r} is not an Extrude node of {getattr(sdf, 'Label', sdf)!r}")
    bad = sorted(set(params) - set(EXTRUDE_KEYS))
    if bad:
        raise ValueError(f"not an Extrude parameter: {', '.join(bad)}")
    graph = _graph_of(sdf)
    new = json.loads(json.dumps(graph))
    from freecad.fields.core.graph.branch_graph import wired_param_keys
    from freecad.fields.core.graph.param_expressions import keep_driven
    node = next(n for n in new["nodes"] if isinstance(n, dict) and n.get("id") == node_id)
    before = dict(node["params"])
    node["params"].update(params)
    keep_driven("extrude", before, node["params"], wired_param_keys(graph, node_id))   # a driven key keeps its stored number
    return graph, new


def write_node_extrude(sdf, node_id, **params) -> bool:
    """Write graph_with_extrude's change to sdf.FieldGraphJson in one assignment and touch
    `sdf`; nothing when the graph is unchanged, because FreeCAD records an equal assignment
    as an undo step. Returns whether it assigned. The caller owns the transaction and the
    recompute.

    Raises:
        ValueError: as graph_with_extrude.
    """
    graph, new = graph_with_extrude(sdf, node_id, **params)
    if new == graph:
        return False
    sdf.FieldGraphJson = json.dumps(new)
    sdf.touch()
    return True


def add_extrude_to_part(doc, mode, curve, params=None, part=None, profile_curve=None) -> tuple:
    """(sdf, Extrude node id): an Extrude node of `mode` over `curve`, joined to `part`,
    or to a new part when `part` is None (sdf_parts.part_or_new). A new Object Input
    naming `curve` feeds the node's Curve input. `profile_curve`, when given, is a second
    Object Input feeding the node's Profile input (a sweep's `Curve` profile). For mode
    "loft", `curve` is a list of sources, each on its own Object Input into Sections, in
    order. The node takes
    `params` and `mode`, no `placement` (it builds in world space from its curve), and a
    surface id and a colour (add_branch_to_part). The 2D shapes it is made from are hidden. The
    caller owns the transaction and the recompute.

    Raises:
        ValueError: `mode` is not in VALID_EXTRUDE_MODES, `curve` has no Name, a key of
            `params` is not in EXTRUDE_KEYS, `profile_curve` is given for a mode other than
            "sweep" or has no Name, or `doc` is None.
    """
    if mode not in VALID_EXTRUDE_MODES:
        raise ValueError(f"not a valid extrude mode: {mode!r}")
    sources = list(curve) if mode == "loft" else [curve]
    for source in sources:
        if not getattr(source, "Name", None):
            raise ValueError(f"not a document object: {source!r}")
    bad = sorted(set(params or {}) - set(EXTRUDE_KEYS))
    if bad:
        raise ValueError(f"not an Extrude parameter: {', '.join(bad)}")
    if profile_curve is not None:
        if mode != "sweep":
            raise ValueError("a profile curve needs mode 'sweep'")
        if not getattr(profile_curve, "Name", None):
            raise ValueError(f"not a document object: {profile_curve!r}")
    from freecad.fields.core.graph.sdf_parts import add_branch_to_part
    socket = "Sections" if mode == "loft" else "Curve"
    feed = [({"type": "object_input", "params": {"object_name": s.Name}}, "Curve", socket)
            for s in sources]
    if profile_curve is not None:
        feed.append(({"type": "object_input", "params": {"object_name": profile_curve.Name}},
                     "Curve", "Profile"))
    node_params = dict(params or {}, mode=mode)
    if profile_curve is not None and "profile" not in node_params:
        node_params["profile"] = "Curve"
    node = {"type": "extrude", "params": node_params}
    made = add_branch_to_part(doc, node, feed=feed, part=part)
    from freecad.fields.core.graph.shape_2d_access import hide_used
    hide_used(sources + ([profile_curve] if profile_curve is not None else []))
    return made
