# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Monotonic per-document surface-id allocation, stamping, and lookup.

Split out of the former fld_object_proxy.py -- already treated as a logically separate
module by its own callers (`sdf_field_registry.py`, modifier nodes,
`fld_tool_manager.py`, `sculpt_brush_tool.py` all import these three functions directly
rather than going through a proxy), so this was the lowest-risk piece to
extract first.
"""
from freecad.fields.core.sdf.sdf_constants import SURFACE_ID_UNSET


def _read_next_surface_id(doc):
    """`(meta copy, next id)` for `doc`, or `(None, SURFACE_ID_UNSET)`. Writes nothing."""
    if doc is None:
        return None, SURFACE_ID_UNSET

    # `App.Document.Meta` hands back a COPY of the metadata dict. Mutating what the
    # getter returned does nothing -- the counter has to be read, incremented, and
    # assigned back through the setter, or every allocation re-derives the same
    # number from the object scan and ids get REUSED after a delete. Reuse is the
    # one thing this allocator exists to prevent (trap 6: a bevel that referenced
    # a deleted surface would silently reattach to whatever inherited its id).
    try:
        meta = dict(getattr(doc, "Meta", None) or {})
    except Exception:
        return None, SURFACE_ID_UNSET

    curr_str = meta.get("Fld_NextSurfaceId", None)
    if curr_str is not None:
        try:
            curr = int(curr_str)
        except (ValueError, TypeError):
            curr = 0
    else:
        # First allocation in this document -- scan existing objects to avoid collisions
        max_existing = -1
        for obj in getattr(doc, "Objects", []):
            sid = getattr(obj, "SurfaceIdBase", None)
            if isinstance(sid, int) and sid < SURFACE_ID_UNSET:
                max_existing = max(max_existing, sid)
        curr = max_existing + 1 if max_existing >= 0 else 0
    return meta, curr


def peek_surface_id(doc) -> int:
    """The id the next `allocate_surface_ids(doc, 1)` would return, without allocating.

    Reads the counter in `doc.Meta` (or scans the objects when there is none) and writes
    nothing, so the document is not touched. SURFACE_ID_UNSET for no document or an
    unreadable Meta. The creation preview uses it as its reserved id.
    """
    return _read_next_surface_id(doc)[1]


def allocate_surface_ids(doc, count: int = 1) -> int:
    """Allocate a contiguous block of `count` monotonic, persistent surface IDs for `doc`.

    Surface IDs are stored and persisted in `doc.Meta["Fld_NextSurfaceId"]` so they survive
    saving and reloading without reusing IDs when objects are deleted.
    Range is checked against 65534 (65535 is the reserved sentinel).
    """
    meta, curr = _read_next_surface_id(doc)
    if meta is None:
        return SURFACE_ID_UNSET

    if curr + count > SURFACE_ID_UNSET - 1:
        from freecad.fields.core import fld_logger
        fld_logger.error(
            f"allocate_surface_ids: Exceeded max surface ID {SURFACE_ID_UNSET - 1} (requested {curr} + {count})"
        )
        return min(curr, SURFACE_ID_UNSET - 1)

    meta["Fld_NextSurfaceId"] = str(curr + count)
    try:
        doc.Meta = meta
    except Exception as e:
        from freecad.fields.core import fld_logger
        fld_logger.error(f"allocate_surface_ids: could not persist counter on the document: {e}")
        return SURFACE_ID_UNSET
    return curr


def stamp_surface_id(obj, field):
    """Give `field` the surface id `obj` owns, unless `field` already has one. Returns `field`.

    Everything the march does with a surface is keyed by the id in the id volume: the
    FieldMeta row that carries the body colour, the subtractive flag that draws the
    hatch, the selected flag and the outline colour, and `pick_surface_at` for hit
    testing. A field that reaches the renderer with no id is 65535 in every voxel, the
    miss sentinel, so it draws in the global base colour and has no row at all.

    This is the only writer of an object's id onto a field, called from the registry
    door (`SdfFieldRegistry._stamp`) and from `get_sdf_field`, because `execute` and
    every tool's drag preview push fields at the renderer directly.

    A field that already carries an id keeps it. An SDF part's Primitive
    node sets its own id in `build`, and that same field object reaches the registry as
    its part, and `get_sdf_field` as the whole SDF when there is one branch; stamping it
    would draw every primitive in the SDF's colour. Composers and wrappers never set an
    id, so a Boolean or modifier root still gets the object's.
    """
    if obj is None or field is None:
        return field
    if getattr(field, "surface_id", SURFACE_ID_UNSET) != SURFACE_ID_UNSET:
        return field
    sid = getattr(obj, "SurfaceIdBase", None)
    if sid is None or sid == SURFACE_ID_UNSET:
        return field
    return set_surface_id(field, sid)


def set_surface_id(field, sid):
    """Assign `sid` as `field`'s surface id. Returns `field`.

    The one place that writes `SdfField.surface_id`: `stamp_surface_id` uses it for an
    object's id, and a graph Primitive node uses it for its own `surface_id` param.
    """
    field.surface_id = int(sid)
    return field


def first_surface_id(field):
    """The surface id of `field`, else of its first descendant that has one, depth first in
    attribute order: a Boolean's A comes before its B, so a cut branch answers A's id (the
    Round 3 rule). SURFACE_ID_UNSET when no field in the tree has one. Walks what
    SdfField.collect_surface_ids walks (SdfField attributes, and lists/tuples of them)."""
    from freecad.fields.core.sdf.sdf_field import SdfField
    sid = getattr(field, "surface_id", SURFACE_ID_UNSET)
    if sid is not None and sid < SURFACE_ID_UNSET:
        return int(sid)
    for val in getattr(field, "__dict__", {}).values():
        items = val if isinstance(val, (list, tuple)) else (val,)
        for item in items:
            if isinstance(item, SdfField):
                found = first_surface_id(item)
                if found < SURFACE_ID_UNSET:
                    return found
    return SURFACE_ID_UNSET


def find_object_by_surface_id(doc, surface_id: int):
    """The visible document object that owns `surface_id`, or None.

    An object owns its range, SurfaceIdBase .. SurfaceIdBase + surface_count() - 1. An
    SDF part also owns every id its field carries: its Primitive
    nodes' and those of the parts it instances, so a pick on any of
    them finds it; the click then selects the node (`sdf_parts.node_for_surface_id`).
    Ranges are checked first, over every object. An object whose Visibility is False owns
    no id: it draws nothing, so no pick lands on it. A part combined into another
    is hidden in the Subgraphs folder, and the part that instances it carries its ids.
    """
    if doc is None or surface_id is None or surface_id >= SURFACE_ID_UNSET or surface_id < 0:
        return None
    objects = [o for o in getattr(doc, "Objects", []) if getattr(o, "Visibility", True)]
    for obj in objects:
        sid_base = getattr(obj, "SurfaceIdBase", None)
        if sid_base is not None and sid_base != SURFACE_ID_UNSET:
            proxy = getattr(obj, "Proxy", None)
            fld = getattr(proxy, "SdfField", None) if proxy is not None else None
            count = fld.surface_count() if (fld is not None and hasattr(fld, "surface_count")) else 1
            if sid_base <= surface_id < sid_base + count:
                return obj
    from freecad.fields.core.graph.modifier_access import is_graph_object
    for obj in objects:
        if not is_graph_object(obj):
            continue
        fld = getattr(getattr(obj, "Proxy", None), "SdfField", None)
        if fld is not None and surface_id in fld.collect_surface_ids():
            return obj
    return None


