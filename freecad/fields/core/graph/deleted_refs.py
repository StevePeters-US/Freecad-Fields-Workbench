# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.deleted_refs

Breaks graph references to a deleted object. Each
node that names it loses the name and keeps the object's Label in `source_deleted`, so its
build reports "source deleted" until a new object is named, and an object FreeCAD later gives
the same name is never picked up. A shape whose Material is deleted gets the default one.
"""
import json

from freecad.fields.core import fld_logger
from freecad.fields.core.graph.material_access import PREFIX
from freecad.fields.core.render.field_appearance import DEFAULT_MATERIAL

# node type -> the params that name an object. object_points' "objects" is a list.
REF_PARAMS = {
    "object_input": ("object_name", "target"),
    "part_instance": ("part",),
    "shape_source": ("source",),
    "import": ("source",),
    "cage": ("source_mesh",),
    "object_points": ("objects",),
}

DELETED_KEY = "source_deleted"


def _break_in_graph(graph, name, label) -> bool:
    """Clear `name` from every reference in `graph` and in the graphs nested in its params
    (a dict with a "nodes" list, or a JSON string of one). True when anything changed."""
    changed = False
    nodes = graph.get("nodes") if isinstance(graph, dict) else None
    for node in nodes if isinstance(nodes, list) else []:
        if not isinstance(node, dict):
            continue
        params = node.get("params")
        if not isinstance(params, dict):
            continue
        hit = False
        for key in REF_PARAMS.get(node.get("type"), ()):
            value = params.get(key)
            if isinstance(value, list):
                if name in value:
                    params[key] = ["" if v == name else v for v in value]
                    hit = True
            elif value == name:
                params[key] = ""
                hit = True
        if hit:
            params[DELETED_KEY] = label
            changed = True
        for key in ("material", "value"):        # a shape's own, a Material Parameter's
            if params.get(key) == PREFIX + name:
                params[key] = DEFAULT_MATERIAL
                changed = True
        for key, value in list(params.items()):
            if isinstance(value, dict) and isinstance(value.get("nodes"), list):
                if _break_in_graph(value, name, label):
                    changed = True
            elif isinstance(value, str) and '"nodes"' in value:
                try:
                    inner = json.loads(value)
                except ValueError as e:
                    fld_logger.debug(f"break_references: nested graph in {key!r} unreadable: {e}")
                    continue
                if isinstance(inner, dict) and _break_in_graph(inner, name, label):
                    params[key] = json.dumps(inner)
                    changed = True
    return changed


def break_references(doc, deleted) -> list:
    """Clear every graph reference to `deleted` in `doc`. Returns the objects whose
    FieldGraphJson was rewritten, in doc.Objects order.

    `deleted` may still be in `doc` (FreeCAD calls slotDeletedObject before removing it), so
    it is skipped. An unreadable graph is left as it is. The caller owns the transaction.
    """
    name = getattr(deleted, "Name", None)
    if doc is None or not name:
        return []
    label = getattr(deleted, "Label", None) or name
    out = []
    for obj in doc.Objects:
        if obj is deleted or getattr(obj, "Name", None) == name:
            continue
        text = getattr(obj, "FieldGraphJson", None)
        if not isinstance(text, str) or name not in text:
            continue
        try:
            graph = json.loads(text)
        except ValueError as e:
            fld_logger.debug(f"break_references: {obj.Name}'s graph is unreadable: {e}")
            continue
        if _break_in_graph(graph, name, label):
            obj.FieldGraphJson = json.dumps(graph)
            touch = getattr(obj, "touch", None)
            if callable(touch):
                touch()
            out.append(obj)
    return out
