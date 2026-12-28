# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.node_material

Single writer for node ``params["material"]``, part-level ``set_material``,
and the material new shapes get
(``User parameter:BaseApp/Preferences/Mod/Fields`` -> ``CurrentMaterial``).

Alpha behaviour:
    A node's colour/alpha comes from a ``parameter`` node of type ``"material"``
    wired into its ``param:material`` socket (``wired_material``). When the
    resolved alpha is below ``TRANSLUCENT_BELOW`` (``0.95``), the node draws as
    see-through glass over opaque geometry behind it and does not smooth-blend
    with neighbouring shapes; values ``>= 0.95`` draw opaque. Nodes used as
    cutters (feeding ``B`` of a ``subtract`` or ``intersect`` Boolean) ignore
    alpha and keep cutting opaquely. ``ViewObject.ShapeColor`` is ignored by the
    voxel renderer.
"""
import copy
import json

import FreeCAD

from freecad.fields.core import fld_logger
from freecad.fields.core.graph.modifier_access import (
    _graph_of,
    _open_unless_active,
    is_graph_object,
)
from freecad.fields.core.render.field_appearance import DEFAULT_MATERIAL

_PREF_GROUP = "User parameter:BaseApp/Preferences/Mod/Fields"
_PREF_KEY = "CurrentMaterial"


def set_node_materials(sdf, node_ids, value, key="material") -> bool:
    """Write `params[key] = value` on each node in `node_ids` of `sdf`
    in one `"Set Material"` transaction (joining one already active).

    `key` is `"material"` for an appearance node and `"value"` for a material
    Parameter node.

    Returns False and writes nothing (opening no transaction) when `sdf` is not
    a readable graph object, no matching nodes are found, or every matching
    node already has `params.get(key) == value`.
    """
    if not is_graph_object(sdf):
        return False
    graph = _graph_of(sdf)
    if graph is None:
        return False
    nodes = graph.get("nodes")
    if not isinstance(nodes, list):
        return False

    target_ids = set(node_ids or ())
    if not target_ids:
        return False

    targets = [
        n for n in nodes
        if isinstance(n, dict) and n.get("id") in target_ids and isinstance(n.get("params"), dict)
    ]
    if not targets:
        return False

    if all(n["params"].get(key) == value for n in targets):
        return False

    doc = getattr(sdf, "Document", None)
    opened = _open_unless_active(doc, "Set Material") if doc is not None else False
    try:
        for n in targets:
            n["params"][key] = value
        sdf.FieldGraphJson = json.dumps(graph)
        if hasattr(sdf, "touch"):
            sdf.touch()
    except Exception:
        if opened and doc is not None:
            doc.abortTransaction()
        fld_logger.exception("[node_material] set_node_materials failed")
        raise
    if opened and doc is not None:
        doc.commitTransaction()
    return True


def current_material(doc=None) -> str:
    """What a new shape of `doc` (the active document when None) gets as its `material`: the
    last one picked in the Materials dialog. `DEFAULT_MATERIAL` when that is unset, gone, or
    a Material of another document."""
    from freecad.fields.core.graph.material_access import material_object
    from freecad.fields.core.render.studio_light import PRESET_NAMES

    name, _, uid = stored_current_material().partition("@")
    if name in PRESET_NAMES:
        return name
    doc = doc if doc is not None else getattr(FreeCAD, "ActiveDocument", None)
    if uid and uid == getattr(doc, "Uid", None) and material_object(doc, name) is not None:
        return name
    return DEFAULT_MATERIAL


def _rgba_of(raw):
    """`raw` as a clamped RGBA tuple, or None when it is not four numbers."""
    if (not isinstance(raw, (list, tuple)) or len(raw) != 4
            or not all(isinstance(c, (int, float)) and not isinstance(c, bool) for c in raw)):
        return None
    return tuple(min(1.0, max(0.0, float(c))) for c in raw)


def _node_of(graph, node_id):
    """The node dict `node_id` in `graph`, or None."""
    for n in graph.get("nodes") or ():
        if isinstance(n, dict) and n.get("id") == node_id:
            return n
    return None


def wired_material(graph, node_id) -> "MaterialValue | None":
    """The MaterialValue of a material Parameter wired into `param:material` of
    `node_id`, or None when unwired or not wired from a material Parameter.

    The colour is the Parameter's own `color`, or, when its `param:color` is wired from a
    Colour Parameter, that node's value (one hop: the renderer reads JSON, not the compile).
    An unset or malformed colour is (1, 1, 1, 1).
    """
    from freecad.fields.core.graph.branch_graph import param_wires
    from freecad.fields.core.graph.geometry_values import MaterialValue

    if not isinstance(graph, dict):
        return None
    entry = param_wires(graph, node_id).get("material")
    if not entry:
        return None
    src = _node_of(graph, entry[0])
    if src is None or src.get("type") != "parameter":
        return None
    params = src.get("params")
    if not isinstance(params, dict) or params.get("type") != "material":
        return None
    name = params.get("value")
    if not isinstance(name, str):
        return None
    color = _rgba_of(params.get("color"))
    hop = param_wires(graph, src.get("id")).get("color")
    if hop:
        colour_src = _node_of(graph, hop[0])
        if colour_src is not None and colour_src.get("type") == "parameter":
            cp = colour_src.get("params")
            if isinstance(cp, dict) and cp.get("type") == "color":
                color = _rgba_of(cp.get("value")) or color
    return MaterialValue(name, color or (1.0, 1.0, 1.0, 1.0))


#: A node is translucent (drawn as glass) when its resolved alpha is below this -- the
#: composite's own opaque switch (post_process_shaders.py). Nothing else repeats the number.
TRANSLUCENT_BELOW = 0.95

_CUTTING_OPERATIONS = ("subtract", "intersect")


def node_appearance(graph, node) -> "MaterialValue":
    """The material `node` (a node dict of `graph`) draws with: the Material Parameter wired
    into its `param:material`, else its own `params["material"]` untinted and opaque, else
    `DEFAULT_MATERIAL`."""
    from freecad.fields.core.graph.geometry_values import MaterialValue

    wired = wired_material(graph, node.get("id"))
    if wired is not None:
        return wired
    params = node.get("params")
    name = params.get("material") if isinstance(params, dict) else None
    return MaterialValue(name if isinstance(name, str) else DEFAULT_MATERIAL)


def node_ramp(graph, node):
    """The colour stops of the Color Ramp nearest downstream of `node` (a node dict of `graph`),
    or None when none colours it."""
    from freecad.fields.core.sdf.sdf.color_ramp import check_stops
    if not any(isinstance(n, dict) and n.get("type") == "color_ramp" for n in graph.get("nodes") or ()):
        return None                 # asked for every shape, on every move of a drag
    nodes = {n.get("id"): n for n in graph.get("nodes") or () if isinstance(n, dict)}
    todo, seen = [node.get("id")], set()
    while todo:
        cur = todo.pop(0)
        if cur in seen:
            continue
        seen.add(cur)
        n = nodes.get(cur) or {}
        if n.get("type") == "color_ramp":
            try:
                return check_stops((n.get("params") or {}).get("stops"))
            except ValueError:
                return None                 # the build reports it
        todo += [w.get("to_node") for w in graph.get("wires") or ()
                 if w.get("from_node") == cur and w.get("from_socket") == "Field"]
    return None


def _is_cutter(graph, node_id) -> bool:
    """True when a Field wire path from `node_id` enters `B` of a subtract/intersect boolean."""
    wires = graph.get("wires") or ()
    nodes = {n.get("id"): n for n in graph.get("nodes") or () if isinstance(n, dict)}
    seen = {node_id}
    todo = [node_id]
    while todo:
        cur = todo.pop()
        for w in wires:
            if w.get("from_node") != cur:
                continue
            to, sock = w.get("to_node"), w.get("to_socket")
            if isinstance(sock, str) and sock.startswith("param:"):
                continue
            target = nodes.get(to)
            if target is not None and target.get("type") == "boolean" and sock == "B":
                params = target.get("params")
                if isinstance(params, dict) and params.get("operation") in _CUTTING_OPERATIONS:
                    return True
            if to not in seen:
                seen.add(to)
                todo.append(to)
    return False


def translucent_nodes(graph) -> frozenset:
    """Ids of appearance nodes whose resolved alpha is below `TRANSLUCENT_BELOW` and that are
    not cutters (a node reaching a subtract/intersect `B` keeps cutting; its alpha is ignored)."""
    from freecad.fields.core.graph.sdf_parts import APPEARANCE_TYPES

    if not isinstance(graph, dict):
        return frozenset()
    out = set()
    for n in graph.get("nodes") or ():
        if not isinstance(n, dict) or n.get("type") not in APPEARANCE_TYPES:
            continue
        if node_appearance(graph, n).color[3] < TRANSLUCENT_BELOW and not _is_cutter(graph, n.get("id")):
            out.add(n.get("id"))
    return frozenset(out)


def _normalize_rgba(color) -> list:
    """Validate and clamp an RGB or RGBA sequence to ``[r, g, b, a]`` in [0.0, 1.0].

    Raises:
        ValueError: `color` is not a 3- or 4-element sequence of real numbers.
    """
    if not isinstance(color, (list, tuple)) or len(color) not in (3, 4):
        raise ValueError(
            f"invalid color {color!r}: expected a 3- or 4-element (r, g, b[, a]) sequence"
        )
    if any(isinstance(c, bool) or not isinstance(c, (int, float)) for c in color):
        raise ValueError(f"invalid color {color!r}: components must be numbers")
    rgba = [min(1.0, max(0.0, float(c))) for c in color]
    if len(rgba) == 3:
        rgba.append(1.0)
    return rgba


def set_material(part, color=None, material=None) -> bool:
    """Set the colour tint/alpha and/or material for every appearance node of `part`.

    Creates or updates a ``parameter`` node of type ``"material"`` and wires its
    ``Value`` output to ``param:material`` on every appearance node
    (``sdf_parts.APPEARANCE_TYPES``) in `part`'s graph in one ``"Set Material"``
    transaction (joining an active transaction if one is open). Also keeps each
    node's ``params["material"]`` in sync with the chosen material.

    `color` may be ``(r, g, b)`` (alpha defaults to 1.0) or ``(r, g, b, a)`` in
    ``[0.0, 1.0]``, or ``None`` to keep any existing wired colour (defaulting to
    ``[1.0, 1.0, 1.0, 1.0]``). `material` may be a material's name or ``None`` to keep
    the existing one (falling back to ``current_material()``).

    Alpha behaviour:
        ``alpha < TRANSLUCENT_BELOW`` (``0.95``) draws the node as translucent
        glass over opaque geometry behind it; ``alpha >= 0.95`` draws opaque.
        Cutters (nodes feeding ``B`` of a ``subtract`` or ``intersect``
        Boolean) ignore alpha and continue cutting opaquely.

    Returns:
        True if the graph changed; False when `part` has no appearance nodes or
        already matches the requested material and colour.

    Raises:
        ValueError: `part` is not a readable SDF part, both `color` and
            `material` are ``None``, or `color` / `material` is invalid.
    """
    if color is None and material is None:
        raise ValueError("set_material requires color or material")
    rgba = _normalize_rgba(color) if color is not None else None
    if material is not None and (not isinstance(material, str) or not material.strip()):
        raise ValueError(f"invalid material {material!r}: expected a non-empty string")
    if not is_graph_object(part):
        raise ValueError(f"{getattr(part, 'Label', part)!r} is not an SDF part")
    graph = _graph_of(part)
    if graph is None:
        raise ValueError(f"{getattr(part, 'Label', part)!r} has no readable graph")

    from freecad.fields.core.graph.branch_graph import new_node_id, param_wires
    from freecad.fields.core.graph.sdf_parts import APPEARANCE_TYPES

    nodes = graph.get("nodes")
    if not isinstance(nodes, list):
        return False
    targets = [
        n for n in nodes
        if isinstance(n, dict) and n.get("type") in APPEARANCE_TYPES and "id" in n
    ]
    if not targets:
        return False

    new_graph = copy.deepcopy(graph)
    mat_id = None
    mat_node = None
    for t in targets:
        entry = param_wires(graph, t["id"]).get("material")
        if not entry:
            continue
        src = _node_of(new_graph, entry[0])
        if (src is not None and src.get("type") == "parameter"
                and isinstance(src.get("params"), dict)
                and src["params"].get("type") == "material"):
            mat_id = src["id"]
            mat_node = src
            break

    if material is not None:
        target_material = material
    elif mat_node is not None and isinstance(mat_node["params"].get("value"), str):
        target_material = mat_node["params"]["value"]
    else:
        target_material = next(
            (t["params"]["material"] for t in targets
             if isinstance(t.get("params"), dict)
             and isinstance(t["params"].get("material"), str)),
            None,
        ) or current_material(getattr(part, "Document", None))

    new_wires = list(new_graph.get("wires") or [])
    if mat_node is None:
        mat_id = new_node_id(new_graph, "parameter")
        mat_node = {
            "id": mat_id,
            "type": "parameter",
            "params": {
                "type": "material",
                "value": target_material,
                "color": rgba if rgba is not None else [1.0, 1.0, 1.0, 1.0],
            },
        }
        new_graph.setdefault("nodes", []).append(mat_node)
    else:
        mat_node["params"]["value"] = target_material
        if rgba is not None:
            mat_node["params"]["color"] = rgba
            new_wires = [
                w for w in new_wires
                if not (isinstance(w, dict) and w.get("to_node") == mat_id
                        and w.get("to_socket") == "param:color")
            ]
        elif "color" not in mat_node["params"]:
            mat_node["params"]["color"] = [1.0, 1.0, 1.0, 1.0]

    new_targets = [
        n for n in new_graph["nodes"]
        if isinstance(n, dict) and n.get("type") in APPEARANCE_TYPES and "id" in n
    ]
    target_ids = {t["id"] for t in new_targets}
    for t in new_targets:
        if not isinstance(t.get("params"), dict):
            t["params"] = {}
        t["params"]["material"] = target_material

    filtered_wires = []
    already_wired = set()
    for w in new_wires:
        if not isinstance(w, dict):
            continue
        if w.get("to_node") in target_ids and w.get("to_socket") == "param:material":
            if w.get("from_node") == mat_id and w.get("from_socket") == "Value":
                if w["to_node"] not in already_wired:
                    filtered_wires.append(w)
                    already_wired.add(w["to_node"])
            continue
        filtered_wires.append(w)
    for t in new_targets:
        if t["id"] not in already_wired:
            filtered_wires.append({
                "from_node": mat_id,
                "from_socket": "Value",
                "to_node": t["id"],
                "to_socket": "param:material",
            })
    new_graph["wires"] = filtered_wires

    if new_graph == graph:
        return False

    doc = getattr(part, "Document", None)
    opened = _open_unless_active(doc, "Set Material") if doc is not None else False
    try:
        part.FieldGraphJson = json.dumps(new_graph)
        if hasattr(part, "touch"):
            part.touch()
    except Exception:
        if opened and doc is not None:
            doc.abortTransaction()
        fld_logger.exception("[node_material] set_material failed")
        raise
    if opened and doc is not None:
        doc.commitTransaction()
    return True


def stored_current_material() -> str:
    """The preference behind `current_material` as it is stored, "" when unset."""
    return FreeCAD.ParamGet(_PREF_GROUP).GetString(_PREF_KEY, "")


def store_current_material(text: str) -> None:
    """Put back what `stored_current_material` gave."""
    FreeCAD.ParamGet(_PREF_GROUP).SetString(_PREF_KEY, text)


def set_current_material(name: str, doc=None) -> None:
    """Make material `name` (as a `material` param holds it) the one new shapes get. A Material
    of `doc` is stored with the document's Uid: another document may have one of that name."""
    from freecad.fields.core.graph.material_access import PREFIX
    store_current_material(f"{name}@{getattr(doc, 'Uid', '')}" if name.startswith(PREFIX) else name)
