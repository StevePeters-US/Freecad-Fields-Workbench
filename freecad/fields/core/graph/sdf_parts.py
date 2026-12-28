# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.sdf_parts

A document's SDF parts. Every SDF graph object is a part: one graph, one
shape; a document may hold several. A branch joins the part it is given, or a new part
(add_branch_to_part); branches join a part's root Union (branch_graph).
"""
import json

from freecad.fields.core.graph.branch_graph import add_branch, root_graph

SDF_NAME = "SignedDistanceField"
SDF_LABEL = "Signed Distance Field"


def parts(doc) -> list:
    """`doc`'s SDF parts: every SDF graph object, in doc.Objects order.

    Raises:
        ValueError: `doc` is None.
    """
    if doc is None:
        raise ValueError("parts needs a document")
    from freecad.fields.core.graph.modifier_access import is_graph_object
    return [o for o in doc.Objects if is_graph_object(o)]


def new_part(doc, label=None):
    """A new, empty SDF part in `doc`: a graph object holding root_graph(), labelled
    `label` (SDF_LABEL when None), marked dirty but not recomputed. The caller
    owns the transaction.

    Raises:
        ValueError: `doc` is None.
    """
    if doc is None:
        raise ValueError("new_part needs a document")
    from freecad.fields.core.objects.fld_sdf_graph_object import create_sdf_graph_object
    obj = create_sdf_graph_object(SDF_NAME, root_graph(), doc=doc)
    obj.Label = SDF_LABEL if label is None else label
    return obj


def part_or_new(doc, part=None, label=None):
    """`part` when given, else new_part(doc, label=label): the part a new branch joins. A
    primitive drawn with a part selected joins it; with nothing selected it makes a new part. The
    caller owns the transaction.

    Raises:
        ValueError: `doc` is None, or `part` is not an SDF graph object.
    """
    if doc is None:
        raise ValueError("part_or_new needs a document")
    if part is None:
        return new_part(doc, label=label)
    from freecad.fields.core.graph.modifier_access import is_graph_object
    if not is_graph_object(part):
        raise ValueError(f"{getattr(part, 'Label', part)!r} is not an SDF part")
    return part


def still_in_document(obj) -> bool:
    """True while `obj` is in its document. An undone creation leaves the Python wrapper with
    `Document` set and `Name` None (live, 26.3), so neither attribute alone says the object is
    gone: ask the document."""
    doc = getattr(obj, "Document", None)
    name = getattr(obj, "Name", None)
    return bool(doc and name and doc.getObject(name) is not None)


def part_context(sdf, visited=()):
    """The compile context for building `sdf`'s graph in the part's own coordinates.

    `placement` is None, so no node bakes the part's Placement in: every node builds in the
    part's frame, and `to_world` puts the result in world space. `visited` seeds
    `visited_objects` (a section cycle stops).
    """
    from freecad.fields.core.graph import FieldGraphContext
    return FieldGraphContext(frame=None, document=getattr(sdf, "Document", None),
                             owner=sdf, visited_objects=set(visited))


def to_world(sdf, field):
    """`field` (built in `sdf`'s part frame) as a world-space field.

    None and an identity Placement return `field` itself; otherwise an `SdfTransformField`
    with `frame` = the part's Placement (local -> world: its value at P*x is the source's at
    x, as the Transform node uses it, field_nodes.py TransformNode).
    """
    pl = getattr(sdf, "Placement", None)
    if field is None or pl is None or pl.isIdentity():
        return field
    import FreeCAD
    from freecad.fields.core.sdf.sdf.transform import SdfTransformField
    from freecad.fields.core.sdf.affine import Affine
    world = SdfTransformField(field, Affine.from_placement(FreeCAD.Placement(pl)))
    world.is_part_placement = True
    return world


#: Node types that build with their own `surface_id` param, so they are given one and a
#: material when they join: Primitive, Fill, Extrude, Cage, Shape Source and Voxel Field.
APPEARANCE_TYPES = (
    "primitive", "fill", "extrude", "cage", "shape_source", "voxel_field",
)


def _with_appearance(doc, node: dict) -> dict:
    """`node`, copied, with a surface id and a material when its type is in APPEARANCE_TYPES and it lacks them.

    The id comes from allocate_surface_ids: monotonic and persisted on the document, so no
    two nodes share one. The material is current_material(). Params already set are kept.
    Any other node type is returned as it is.
    """
    if node.get("type") not in APPEARANCE_TYPES:
        return node
    params = dict(node.get("params", {}))
    if "surface_id" not in params:
        from freecad.fields.core.objects.fld_surface_id import allocate_surface_ids
        params["surface_id"] = allocate_surface_ids(doc, 1)
    if "material" not in params:
        from freecad.fields.core.graph.node_material import current_material
        params["material"] = current_material(doc)
    return dict(node, params=params)


def add_branch_to_part(doc, node: dict, feed=None, part=None, label=None) -> tuple:
    """(part, new node id): `node` joined to `part`, or to a new part when `part` is None
    (part_or_new). Assigns FieldGraphJson once and touches the object; does not recompute. The
    caller owns the transaction. A node whose type is in APPEARANCE_TYPES and
    lacks `surface_id` or `material` gets them (`_with_appearance`). Every instance of the part
    with a `surface_ids` map gets a fresh id for the new node's surface id, in this part and in
    the parts instancing it (`part_combine.extend_instance_ids`).
    `feed` is as in branch_graph.add_branch; its source gets no id and no colour.
    `label`, when given and non-empty, labels the new part when `part` is None and is stored
    as the new node's `label` param (leaving an existing `part`'s Label untouched).

    Raises:
        ValueError: `doc` is None, `part` is not an SDF graph object, or the SDF's graph is
            not valid JSON or has no root Union (branch_graph.add_branch).
    """
    sdf = part_or_new(doc, part, label=label)
    try:
        graph = json.loads(sdf.FieldGraphJson or "{}")
    except ValueError as e:
        raise ValueError(f"{sdf.Label}: FieldGraphJson is not valid JSON ({e})")
    if label is not None and str(label):
        params = dict(node.get("params") or {})
        params["label"] = str(label)
        node = dict(node, params=params)
    joined = _with_appearance(doc, node)
    new, nid = add_branch(graph, joined, feed=feed)
    sdf.FieldGraphJson = json.dumps(new)
    from freecad.fields.core.objects.fld_sdf_graph_object import sync_graph_inputs
    sync_graph_inputs(sdf, new)
    sdf.touch()
    sid = (joined.get("params") or {}).get("surface_id")
    if sid is not None:
        from freecad.fields.core.graph.part_combine import extend_instance_ids
        extend_instance_ids(doc, sdf, [sid])
    return sdf, nid


def remove_part(part) -> None:
    """Remove SDF part `part` from its document.

    Releases any subgraphs `part` instanced (`part_combine.release_instances`), removes
    `part` from the Subgraphs folder if present, clears graph references to `part` in
    other objects of its document (`deleted_refs.break_references`), and deletes `part`
    via `doc.removeObject`. The caller owns the transaction and recompute.

    Raises:
        ValueError: `part` is not an SDF part or is not in a document.
    """
    from freecad.fields.core.graph.deleted_refs import break_references
    from freecad.fields.core.graph.modifier_access import is_graph_object
    from freecad.fields.core.graph.part_combine import release_instances, subgraphs_folder
    if not is_graph_object(part):
        raise ValueError(f"{getattr(part, 'Label', part)!r} is not an SDF part")
    if not still_in_document(part):
        raise ValueError(f"{getattr(part, 'Label', part)!r} is not in a document")
    doc = part.Document
    name = part.Name
    release_instances(doc, part)
    folder = subgraphs_folder(doc)
    if folder is not None and part in getattr(folder, "Group", ()):
        folder.removeObject(part)
    break_references(doc, part)
    doc.removeObject(name)


def remove_node(part, node: str) -> None:
    """Remove node `node` from SDF part `part`'s graph.

    Delegates to `branch_graph.remove_node`, which rewires pass-through nodes and
    booleans when unambiguous, removes bare root branches with their exclusive feeds,
    and raises `ValueError` when other nodes depend on `node` without a valid rewire.
    Assigns `FieldGraphJson` once and touches `part`; does not recompute. The caller
    owns the transaction.

    Raises:
        ValueError: `part` is not an SDF part, its graph is unreadable, `node` is not
            a valid node id, or `branch_graph.remove_node` refuses.
    """
    from freecad.fields.core.graph.branch_graph import remove_node as _remove_graph_node
    from freecad.fields.core.graph.modifier_access import is_graph_object
    if not is_graph_object(part):
        raise ValueError(f"{getattr(part, 'Label', part)!r} is not an SDF part")
    try:
        graph = json.loads(part.FieldGraphJson or "{}")
    except ValueError as e:
        raise ValueError(f"{getattr(part, 'Label', part)}: FieldGraphJson is not valid JSON ({e})")
    if not isinstance(graph, dict):
        raise ValueError(f"{getattr(part, 'Label', part)}: FieldGraphJson is not a JSON object")
    node_id = node.get("id") if isinstance(node, dict) else node
    if not isinstance(node_id, str) or not node_id:
        raise ValueError(f"invalid node id {node!r}")
    new = _remove_graph_node(graph, node_id)
    part.FieldGraphJson = json.dumps(new)
    part.touch()


def remove_wire(part, from_node: str, from_socket: str, to_node: str, to_socket: str) -> None:
    """Remove the one wire `from_node.from_socket -> to_node.to_socket` from SDF part `part`'s
    graph. Assigns `FieldGraphJson` once and touches `part`; does not recompute. The caller
    owns the transaction.

    Raises:
        ValueError: `part` is not an SDF part, or it has no such wire (nothing is written).
    """
    from freecad.fields.core.graph.modifier_access import is_graph_object
    if not is_graph_object(part):
        raise ValueError(f"{getattr(part, 'Label', part)!r} is not an SDF part")
    graph = json.loads(part.FieldGraphJson or "{}")
    want = (from_node, from_socket, to_node, to_socket)
    wires = graph.get("wires", [])
    keep = [w for w in wires if (w.get("from_node"), w.get("from_socket"),
                                 w.get("to_node"), w.get("to_socket")) != want]
    if len(keep) == len(wires):
        raise ValueError(f"{getattr(part, 'Label', part)!r} has no wire "
                         f"{from_node}.{from_socket} -> {to_node}.{to_socket}")
    graph["wires"] = keep
    part.FieldGraphJson = json.dumps(graph)
    part.touch()


def _graph_nodes(sdf) -> list:
    """The node dicts of `sdf`'s FieldGraphJson; [] when it is empty or not a JSON object."""
    try:
        return list(json.loads(getattr(sdf, "FieldGraphJson", "") or "{}").get("nodes", []))
    except (ValueError, AttributeError):
        return []


def _instance_surface_ids(sdf, node) -> set:
    """The surface ids the part that `part_instance` node `node` of `sdf` names draws, as the
    instance's field reports them: the part's built field's (`Proxy.SdfField`, which
    find_object_by_surface_id reads too), renamed by the node's `surface_ids` map. Empty when the
    node names no object of `sdf`'s document, the object is not an SDF part, the part is not
    built yet, or the map is malformed (the build refuses it too)."""
    from freecad.fields.core.graph.modifier_access import is_graph_object
    from freecad.fields.core.graph.part_combine import instance_id_pairs
    doc = getattr(sdf, "Document", None)
    name = (node.get("params") or {}).get("part")
    target = doc.getObject(name) if (doc is not None and name) else None
    if target is None or not is_graph_object(target):
        return set()
    fld = getattr(getattr(target, "Proxy", None), "SdfField", None)
    ids = fld.collect_surface_ids() if fld is not None else set()
    try:
        pairs = instance_id_pairs(node.get("params"))
    except ValueError:
        return set()            # the build refuses it too: no ids
    return {pairs.get(s, s) for s in ids}


def node_for_surface_id(sdf, surface_id):
    """The id of the node of `sdf`'s graph that a pick on `surface_id` selects; else None.

    The node whose `surface_id` param is `surface_id`, first. Else the first `part_instance`
    node, in node order, whose part carries `surface_id` (a click
    on a combined part selects its instance, not a node inside the instanced part). A part
    instanced twice answers its first instance.

    A click on a cut face reads the TARGET's surface id (measured live 2026-12-22: 2499 of
    2499 samples), so this names the body the face was cut from, never the cutter instance.
    The cutter is found at click time on the CPU (part_combine.cutter_at, AUP-023F). A node with `"params": null` has no surface id.
    """
    if surface_id is None:
        return None
    nodes = _graph_nodes(sdf)
    for n in nodes:
        if (n.get("params") or {}).get("surface_id") == surface_id:
            return n.get("id")
    for n in nodes:
        if n.get("type") == "part_instance" and surface_id in _instance_surface_ids(sdf, n):
            return n.get("id")
    return None


def node_surface_id(sdf, node_id):
    """The `surface_id` param of node `node_id` of `sdf`'s graph, as an int; None when the
    graph has no such node or the node has no surface id."""
    for n in _graph_nodes(sdf):
        if n.get("id") == node_id:
            sid = (n.get("params") or {}).get("surface_id")
            return int(sid) if sid is not None else None
    return None


def node_surface_ids(sdf, node_id) -> frozenset:
    """Every surface id node `node_id` of `sdf` covers, for the selection outline: its own
    `surface_id` param (node_surface_id), else, for a `part_instance` node, every id its part
    carries. Empty when there is no such node or it covers none."""
    sid = node_surface_id(sdf, node_id)
    if sid is not None:
        return frozenset({sid})
    for n in _graph_nodes(sdf):
        if n.get("id") == node_id and n.get("type") == "part_instance":
            return frozenset(_instance_surface_ids(sdf, n))
    return frozenset()


def branch_pick_node(sdf, branch_id, field):
    """The node of `sdf` that a pick on branch `branch_id` selects: the one node
    that `field`'s surface ids name through node_for_surface_id, when they name exactly one;
    else `branch_id` itself. None for ROOT_ID: a part that is one whole branch picks as the
    object. `field` is the marched field (FldSdfGraphProxy.pick_fields)."""
    from freecad.fields.core.graph.branch_graph import ROOT_ID
    if branch_id == ROOT_ID:
        return None
    ids = field.collect_surface_ids() if field is not None else set()
    nodes = {node_for_surface_id(sdf, s) for s in ids} - {None}
    if len(nodes) == 1:
        return next(iter(nodes))
    return branch_id


def node_pick_label(sdf, node_id) -> str:
    """The pick pie's label for node `node_id` of `sdf`: the node's own
    non-empty `label` param when set; else a Primitive's sdf_type in title case
    ("box" -> "Box", "rounded_box" -> "Rounded Box"); a part_instance's instanced part's
    Label; else the node class's title; else `node_id` (no such node, unknown type, or an
    instance naming no object)."""
    from freecad.fields.core.graph.field_node import FIELD_NODE_REGISTRY
    for n in _graph_nodes(sdf):
        if n.get("id") != node_id:
            continue
        params = n.get("params") or {}
        custom = params.get("label")
        if isinstance(custom, str) and custom:
            return custom
        kind = n.get("type")
        if kind == "primitive" and params.get("sdf_type"):
            return str(params["sdf_type"]).replace("_", " ").title()
        if kind == "part_instance":
            doc = getattr(sdf, "Document", None)
            target = doc.getObject(params.get("part") or "") if doc is not None else None
            if target is not None:
                return target.Label
        cls = FIELD_NODE_REGISTRY.get(kind)
        title = getattr(cls, "title", "") if cls is not None else ""
        return title or str(node_id)
    return str(node_id)


def measure(part, leaf_size=None, bbox_tol=None):
    """Measure the volume (mm^3) and tight world bounding box of SDF part `part`.

    Returns a ``PartMeasurement(volume, bbox)`` NamedTuple where ``bbox`` is
    ``(min_corner, max_corner)`` as ``FreeCAD.Vector``s (or ``None`` when
    empty). Uses exact analytical formulas for primitives and an adaptive
    surface-only octree for composed or deformed fields (no dense grids).
    """
    from freecad.fields.core.sdf.sdf_measure import measure as _measure
    return _measure(part, leaf_size=leaf_size, bbox_tol=bbox_tol)
