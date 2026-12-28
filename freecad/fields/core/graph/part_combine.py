# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.part_combine

Combining SDF parts: a Boolean of parts A and B makes a new part C
whose graph instances A and B (`part_instance` nodes); A and B move into the Subgraphs folder,
hidden. Editing A changes every part that instances it.

Cut and Common of whole parts make no new part: the last part selected is a
live cutter. Each other part gets a Boolean whose B side is an instance of the cutter with
`"frame": "world"` (cut_with_part); the cutter is hidden and stays where it is in the tree.
"""
import json

SUBGRAPHS_NAME = "Subgraphs"


def instanced_names(part) -> list:
    """Names of the parts `part`'s graph instances directly (its `part_instance` nodes), in
    node order, each once. A missing or unreadable graph gives []."""
    try:
        graph = json.loads(getattr(part, "FieldGraphJson", "") or "{}")
    except ValueError:
        return []
    if not isinstance(graph, dict):
        return []
    names = []
    for n in graph.get("nodes", []):
        if isinstance(n, dict) and n.get("type") == "part_instance":
            name = (n.get("params") or {}).get("part")
            if name and name not in names:
                names.append(name)
    return names


def contains_part(part, name, _seen=None) -> bool:
    """True when `part` instances the part named `name`, directly or through the parts it
    instances. A part already walked (`_seen`) is not walked again, so a cycle elsewhere ends."""
    if part is None:
        return False
    seen = set(_seen or ())
    if part.Name in seen:
        return False
    seen.add(part.Name)
    doc = getattr(part, "Document", None)
    for n in instanced_names(part):
        if n == name:
            return True
        if doc is not None and contains_part(doc.getObject(n), name, seen):
            return True
    return False


def subgraphs_folder(doc, create=False):
    """`doc`'s Subgraphs folder: the App::DocumentObjectGroup named SUBGRAPHS_NAME, where
    combined parts go. None when there is none and `create` is False; made with the
    label "Subgraphs". The caller owns the transaction."""
    obj = doc.getObject(SUBGRAPHS_NAME)
    if obj is not None and getattr(obj, "TypeId", "") == "App::DocumentObjectGroup":
        return obj
    if not create:
        return None
    obj = doc.addObject("App::DocumentObjectGroup", SUBGRAPHS_NAME)
    obj.Label = "Subgraphs"
    return obj


# The symbol between the operand labels in a combined part's label.
_LABEL_SYMBOLS = {"Fuse": "+", "Cut": "−", "Common": "∩", "XOR": "⊕"}


def combine_parts(doc, a, b, operation) -> tuple:
    """(C, Boolean id): a new part C whose graph is a Boolean of `operation` ("Fuse",
    "Cut", "Common", "XOR") of an instance of part `a` (on A) and one of part `b` (on B),
    in that order. A and B move into the Subgraphs folder and are hidden. Each instance's
    `placement` param is its part's Placement now, so with C at the identity nothing moves; A's
    and B's Placements no longer place C's instances. Each instance renames its part's surface
    ids to fresh ones (`surface_ids`), so a click, a colour and an outline on C find that instance.
    Assigns C's FieldGraphJson once; does not recompute. The caller owns the transaction.

    Raises:
        ValueError: `operation` is unknown; `a` or `b` is not an SDF part; `a` is `b`; or
            either is already in the Subgraphs folder. Nothing is made when it raises.
    """
    from .boolean_access import _NODE_OPERATIONS
    from .branch_graph import add_branch, combine
    from .sdf_parts import new_part
    from .modifier_access import is_graph_object
    if operation not in _NODE_OPERATIONS:
        raise ValueError(f"unknown operation {operation!r}")
    for p in (a, b):
        if not is_graph_object(p):
            raise ValueError(f"{getattr(p, 'Label', p)!r} is not an SDF part")
    if a is b:
        raise ValueError("combine needs two different parts")
    folder = subgraphs_folder(doc)
    for p in (a, b):
        if folder is not None and p in folder.Group:
            raise ValueError(f"{p.Label!r} is already part of another part")
    c = new_part(doc, f"{a.Label} {_LABEL_SYMBOLS[operation]} {b.Label}")
    graph = json.loads(c.FieldGraphJson)
    from .field_nodes import placement_to_param
    graph, ia = add_branch(graph, {"type": "part_instance", "params": {
        "part": a.Name, "placement": placement_to_param(a.Placement),
        "surface_ids": instance_surface_ids(doc, a)}})
    graph, ib = add_branch(graph, {"type": "part_instance", "params": {
        "part": b.Name, "placement": placement_to_param(b.Placement),
        "surface_ids": instance_surface_ids(doc, b)}})
    graph, bid = combine(graph, ia, ib, _NODE_OPERATIONS[operation])
    c.FieldGraphJson = json.dumps(graph)
    folder = subgraphs_folder(doc, create=True)
    for p in (a, b):
        folder.addObject(p)
        p.Visibility = False
    return c, bid


def fuse_parts(doc, parts, operation="Fuse") -> tuple:
    """(C, last Boolean id): a new part C fusing every part of `parts` (two or more), in order:
    combine_parts of the first two, then each further part's instance added and fused onto it.
    `operation` "XOR" combines them by XOR instead. Every part moves into the Subgraphs folder, hidden. The caller owns the transaction.

    Raises:
        ValueError: another `operation`, fewer than two parts, a part twice, or combine_parts
            refuses one.
    """
    from .branch_graph import add_branch, combine
    from .boolean_access import _NODE_OPERATIONS
    from .field_nodes import placement_to_param
    from .modifier_access import is_graph_object
    if operation not in ("Fuse", "XOR"):
        raise ValueError(f"fuse_parts takes 'Fuse' or 'XOR', not {operation!r}")
    parts = list(parts)
    if len(parts) < 2:
        raise ValueError("fuse needs two or more parts")
    if len({p.Name for p in parts}) != len(parts):
        raise ValueError("a part is selected twice")
    folder = subgraphs_folder(doc)
    for p in parts[2:]:
        if not is_graph_object(p):
            raise ValueError(f"{getattr(p, 'Label', p)!r} is not an SDF part")
        if folder is not None and p in folder.Group:
            raise ValueError(f"{p.Label!r} is already part of another part")
    c, bid = combine_parts(doc, parts[0], parts[1], operation)
    if len(parts) == 2:
        return c, bid
    graph = json.loads(c.FieldGraphJson)
    for p in parts[2:]:
        graph, ip = add_branch(graph, {"type": "part_instance", "params": {
            "part": p.Name, "placement": placement_to_param(p.Placement),
            "surface_ids": instance_surface_ids(doc, p)}})
        graph, bid = combine(graph, bid, ip, _NODE_OPERATIONS[operation])
    c.FieldGraphJson = json.dumps(graph)
    folder = subgraphs_folder(doc, create=True)
    for p in parts[2:]:
        folder.addObject(p)
        p.Visibility = False
    c.Label = f" {_LABEL_SYMBOLS[operation]} ".join(p.Label for p in parts)
    return c, bid


def _is_live_cutter_node(n, name=None) -> bool:
    """True for a `part_instance` node dict that is a live cutter (`"frame": "world"`), of the
    part named `name` when given."""
    from .branch_graph import is_live_cutter
    return is_live_cutter(n) and (name is None or n["params"].get("part") == name)


def cut_with_part(doc, targets, cutter, operation) -> list:
    """Cut (`operation` "Cut") or intersect ("Common") every part of `targets` with
    part `cutter`, live: each target's every root branch is combined with a new `part_instance`
    of `cutter` with `"frame": "world"`, so moving or editing the cutter changes every target
    (a part whose branches cannot be told apart, for a modifier on the whole part, a blended root
    or a graph of the user's own, is cut once, at its output: branch_graph.cut_output),
    and moving a target leaves the cutter where it is. Each target stays its own part; `cutter`
    is hidden, and nothing moves in the tree. Returns [(target, [Boolean ids])]. Assigns each
    changed target's FieldGraphJson once; does not recompute. The caller owns the transaction.

    What `cutter` already cuts live is not cut twice: that cut takes `operation`, and only root
    branches without it get a new one. So asking again for the same cut changes nothing.

    Raises:
        ValueError: `operation` is not Cut or Common; no targets; a part is not an
            SDF part or appears twice; `cutter` contains a target (a cycle), or a target holds
            `cutter` as something other than a live cutter; or a target is empty, hidden or has no output. Nothing is assigned when
            it raises.
    """
    from .boolean_access import _NODE_OPERATIONS
    from .branch_graph import _upstream, add_branch, combine, cut_output, root_branches
    from .modifier_access import is_graph_object
    if operation not in ("Cut", "Common"):
        raise ValueError(f"a live cutter cuts or intersects, not {operation!r}")
    targets = list(targets)
    if not targets:
        raise ValueError("select the parts to cut, then the cutter")
    names = [p.Name for p in targets] + [cutter.Name]
    if len(set(names)) != len(names):
        raise ValueError("a part is selected twice")
    for p in targets + [cutter]:
        if not is_graph_object(p):
            raise ValueError(f"{getattr(p, 'Label', p)!r} is not an SDF part")
    graphs = []
    cuts = live_cuts(doc, cutter.Name)
    for t in targets:
        held = [bid for p, bid in cuts if p.Name == t.Name]
        if contains_part(cutter, t.Name):
            raise ValueError(f"{t.Label!r} is a piece of {cutter.Label!r}, so it can't be cut with it")
        if not held and contains_part(t, cutter.Name):
            raise ValueError(f"{cutter.Label!r} is already a piece of {t.Label!r}, so it can't cut it")
        graph = json.loads(t.FieldGraphJson or "{}")
        for n in graph.get("nodes", []):
            if n.get("id") in held:
                n.setdefault("params", {})["operation"] = _NODE_OPERATIONS[operation]
        branches = root_branches(graph)
        if branches == []:
            raise ValueError(f"{t.Label!r} has nothing to cut: it is empty or hidden")
        from .field_nodes import placement_to_param

        def instance():
            return {"type": "part_instance", "params": {
                "part": cutter.Name, "frame": "world",
                # AUP-017F: the target's Placement now (A), stored once. The hole is at
                # T * A^-1 * C (C = the cutter part's Placement, read live).
                "anchor": placement_to_param(t.Placement),
                "surface_ids": instance_surface_ids(doc, cutter)}}
        bids = list(held)
        if branches is None and not held:
            try:
                graph, bid = cut_output(graph, instance(), _NODE_OPERATIONS[operation])
            except ValueError as e:
                raise ValueError(f"{t.Label!r} can't be cut: {e}") from e
            bids.append(bid)
        for b in branches or []:                 # b is its branch's top: it feeds the root
            if not _upstream(graph, b).isdisjoint(held):
                continue
            graph, ic = add_branch(graph, instance())
            graph, bid = combine(graph, b, ic, _NODE_OPERATIONS[operation])
            bids.append(bid)
        graphs.append((t, graph, bids))
    for t, graph, _ in graphs:
        if graph != json.loads(t.FieldGraphJson or "{}"):
            t.FieldGraphJson = json.dumps(graph)
            t.touch()
    cutter.Visibility = False
    return [(t, bids) for t, _, bids in graphs]


def live_cuts(doc, cutter_name) -> list:
    """[(part, Boolean id)]: every Boolean in `doc` whose B input is a live-cutter instance
    (`"frame": "world"`) of the part named `cutter_name`, in part then node order."""
    from .sdf_parts import parts
    out = []
    for p in parts(doc):
        graph = json.loads(p.FieldGraphJson or "{}")
        inst = {n.get("id") for n in graph.get("nodes", []) if _is_live_cutter_node(n, cutter_name)}
        for w in graph.get("wires", []):
            if w.get("from_node") in inst and w.get("to_socket") == "B":
                out.append((p, w.get("to_node")))
    return out


def cut_instance_id(part, bid):
    """The id of the live-cutter `part_instance` node that feeds Boolean `bid`'s B input in
    `part`; None when `bid` has no such input."""
    try:
        graph = json.loads(getattr(part, "FieldGraphJson", "") or "{}")
    except ValueError:
        return None
    nodes = graph.get("nodes", []) if isinstance(graph, dict) else []
    inst = {n.get("id") for n in nodes if _is_live_cutter_node(n)}
    for w in graph.get("wires", []) if isinstance(graph, dict) else []:
        if w.get("to_node") == bid and w.get("to_socket") == "B" and w.get("from_node") in inst:
            return w.get("from_node")
    return None


def cut_of_instance(part, node_id):
    """(cutter part, Boolean id) of the live cut in `part` made by the cutter instance node
    `node_id`; None when `node_id` is not a live-cutter instance of `part` (a hole face's pick
    selects exactly this node: sdf_parts.node_for_surface_id maps the instance's remapped
    surface ids to it), or its cutter or Boolean is gone."""
    try:
        graph = json.loads(getattr(part, "FieldGraphJson", "") or "{}")
    except ValueError:
        return None
    if not isinstance(graph, dict):
        return None
    node = next((n for n in graph.get("nodes", [])
                 if n.get("id") == node_id and _is_live_cutter_node(n)), None)
    if node is None:
        return None
    cutter = part.Document.getObject(node["params"].get("part") or "")
    for w in graph.get("wires", []):
        if w.get("from_node") == node_id and w.get("to_socket") == "B":
            return (cutter, w.get("to_node")) if cutter is not None else None
    return None


def pick_tolerance(part) -> float:
    """How far from a cutter's exact surface a click on `part` still counts as on that cut's
    hole wall (mm): the part's own VoxelSize when set, else its field's shortest bounding-box
    side / 64 (the march surface sits within about one voxel of the exact one). 0.05 at least."""
    v = float(getattr(part, "VoxelSize", 0.0) or 0.0)
    if v <= 0.0:
        try:
            lo, hi = part.Proxy.get_sdf_field(part).bounding_box()
            v = min(hi.x - lo.x, hi.y - lo.y, hi.z - lo.z) / 64.0
        except Exception:
            v = 0.0
    return max(v, 0.05)


def cutter_at(part, world_point, tol):
    """(cutter part, Boolean id) of the live cut of `part` whose cutter surface passes within
    `tol` of `world_point`, the nearest one when several do; None when none does (or `part` has
    no live cut). Exact, on the CPU: the cutter's own-frame field is read at the point taken
    into the cut's frame (`instance_frame`, T * A^-1 * C), so a moved part or a moved cutter
    is followed. A cut face carries the TARGET's surface id (measured, AUP-023F), so a click
    finds the cutter this way and not by id."""
    try:
        graph = json.loads(getattr(part, "FieldGraphJson", "") or "{}")
    except ValueError:
        return None
    if not isinstance(graph, dict):
        return None
    best = None
    for n in graph.get("nodes", []):
        if not _is_live_cutter_node(n):
            continue
        cutter = part.Document.getObject(n["params"].get("part") or "")
        frame = instance_frame(part, n.get("id"))
        getter = getattr(getattr(cutter, "Proxy", None), "get_local_sdf_field", None)
        field = getter(cutter) if callable(getter) else None
        if cutter is None or frame is None or field is None:
            continue
        d = abs(field.evaluate(frame.inverse().multVec(world_point)))
        if d <= tol and (best is None or d < best[0]):
            cut = cut_of_instance(part, n.get("id"))
            if cut is not None:
                best = (d, cut)
    return best[1] if best else None


def cut_by_hidden(cutter) -> list:
    """The parts a hidden live cutter `cutter` cuts, each once; [] for a part that is shown, or
    cuts nothing. A click on a hole's wall selects the cutter, so a command that reads the shape
    on screen (Slice, CNC) works on these instead."""
    if getattr(cutter, "Visibility", True):
        return []
    out = []
    for target, _bid in live_cuts(cutter.Document, cutter.Name):
        if target not in out:
            out.append(target)
    return out


def cutters_of(part) -> list:
    """The parts that cut `part` live (its live-cutter instances' parts), in node order, each
    once; a part no longer in the document is left out."""
    try:
        graph = json.loads(getattr(part, "FieldGraphJson", "") or "{}")
    except ValueError:
        return []
    out = []
    for n in graph.get("nodes", []) if isinstance(graph, dict) else []:
        if _is_live_cutter_node(n):
            obj = part.Document.getObject(n["params"].get("part") or "")
            if obj is not None and obj not in out:
                out.append(obj)
    return out


def drop_live_cuts(doc, cutter) -> list:
    """Remove every live cut by `cutter` (a part being deleted): each Boolean live_cuts finds
    is removed (its A side goes where it went) with its cutter instance. Returns the parts
    changed. Touches each; does not recompute. The caller owns the transaction."""
    from .branch_graph import remove_node
    name = getattr(cutter, "Name", None)
    changed = []
    by_part = {}
    for p, bid in live_cuts(doc, name):
        if p.Name != name:
            by_part.setdefault(p.Name, (p, []))[1].append(bid)
    for p, bids in by_part.values():
        graph = json.loads(p.FieldGraphJson or "{}")
        for bid in bids:
            inst = [w.get("from_node") for w in graph.get("wires", [])
                    if w.get("to_node") == bid and w.get("to_socket") == "B"]
            graph = remove_node(graph, bid)
            for nid in inst:
                graph = remove_node(graph, nid)
        p.FieldGraphJson = json.dumps(graph)
        p.touch()
        changed.append(p)
    return changed


def release_instances(doc, deleted) -> list:
    """Put back the parts `deleted` instanced: each part it
    instances that is in the Subgraphs folder, and that no other part still instances, leaves
    the folder and is shown. Returns the parts released, in instance order. `deleted` may still
    be in `doc` (FreeCAD calls slotDeletedObject before removing it), so it is skipped by name.
    The caller owns the transaction. Every live cut `deleted` made (drop_live_cuts) is removed
    first, so deleting a cutter takes its cut out of every part."""
    from .sdf_parts import parts
    drop_live_cuts(doc, deleted)
    folder = subgraphs_folder(doc)
    if folder is None:
        return []
    name = getattr(deleted, "Name", None)
    used = set()
    for p in parts(doc):
        if p.Name != name:
            used.update(instanced_names(p))
    out = []
    for n in instanced_names(deleted):
        target = doc.getObject(n)
        if target is None or n in used or target not in folder.Group:
            continue
        folder.removeObject(target)
        target.Visibility = True
        out.append(target)
    return out


def copy_part(doc, part):
    """A new part with `part`'s graph and Placement: top-level, visible, independent of `part`.
    Every node with a `surface_id` param gets a fresh one (allocate_surface_ids):
    ids are unique per document, since a click maps an id to one node. An instance's
    `surface_ids` get fresh new ids too. Colours are kept. Instances inside the graph stay instances of the same parts. Does not recompute; the
    caller owns the transaction.

    Raises:
        ValueError: `part` is not an SDF part, its FieldGraphJson is not valid JSON, or an
            instance's `surface_ids` is malformed. Nothing is allocated or made when it raises.
    """
    from .sdf_parts import new_part
    from .modifier_access import is_graph_object
    from freecad.fields.core.objects.fld_surface_id import allocate_surface_ids
    if not is_graph_object(part):
        raise ValueError(f"{getattr(part, 'Label', part)!r} is not an SDF part")
    graph = json.loads(part.FieldGraphJson or "{}")
    maps = {}                                   # node index -> its old ids, parsed before any allocation
    for i, n in enumerate(graph.get("nodes", [])):
        params = n.get("params")
        if n.get("type") == "part_instance" and isinstance(params, dict) and params.get("surface_ids"):
            maps[i] = sorted(instance_id_pairs(params))
    for i, n in enumerate(graph.get("nodes", [])):
        params = n.get("params")
        if isinstance(params, dict) and "surface_id" in params:
            params["surface_id"] = allocate_surface_ids(doc, 1)
        if i in maps:
            params["surface_ids"] = [[o, allocate_surface_ids(doc, 1)] for o in maps[i]]
    c = new_part(doc)
    c.FieldGraphJson = json.dumps(graph)
    c.Placement = part.Placement
    return c


def _instance_node(graph, node_id):
    """The `part_instance` node `node_id` of `graph`, else None."""
    for n in graph.get("nodes", []):
        if n.get("id") == node_id and n.get("type") == "part_instance":
            return n
    return None


def instance_frame(sdf, node_id):
    """The world placement of instance `node_id` of part `sdf`, from the node's own `placement`
    param alone (the identity when it has none; an instance never inherits its part's
    Placement): sdf.Placement times it, or, for a `"frame": "world"` live cut, T * A^-1 * C
    (T = sdf.Placement, A the stored `anchor`, C the cutter part's Placement now). None when `sdf` has no such instance, or its part is missing.

    Raises:
        FieldGraphError: the `placement` param is malformed.
    """
    import FreeCAD
    from .field_nodes import placement_from_param
    node = _instance_node(json.loads(sdf.FieldGraphJson or "{}"), node_id)
    if node is None:
        return None
    params = node.get("params") or {}
    if sdf.Document.getObject(params.get("part") or "") is None:
        return None
    if params.get("frame") == "world":
        return FreeCAD.Placement(sdf.Placement).multiply(_live_frame(sdf, params))
    own = (placement_from_param(params["placement"], "Part Instance")
           if params.get("placement") is not None else FreeCAD.Placement())
    return FreeCAD.Placement(sdf.Placement).multiply(own)


def stands_by_objects(part) -> bool:
    """True when `part`'s graph takes in another object (an Object Input): that geometry stays where
    the object is, so moving the part's Placement does not move it."""
    graph = json.loads(part.FieldGraphJson or "{}")
    return any(n.get("type") == "object_input" for n in graph.get("nodes", []))


def source_rotation(part):
    """The FreeCAD.Rotation, in the world, of what the first Object Input of `part`'s graph takes in:
    a 2D shape's own axes, or a flat curve's plane (Z along its normal). None when there is none."""
    import FreeCAD
    from freecad.fields.core.graph.curve_access import curve_splines, is_curve_source
    from freecad.fields.core.graph.shape_2d_access import is_shape_2d
    from freecad.fields.core.sdf.curve_sampler import compute_best_fit_placement, largest_loop_points
    graph = json.loads(part.FieldGraphJson or "{}")
    name = next((n["params"].get("object_name") for n in graph.get("nodes", [])
                 if n.get("type") == "object_input"), None)
    obj = part.Document.getObject(name) if name else None
    if obj is None or not is_curve_source(obj):
        return None
    if is_shape_2d(obj):
        return FreeCAD.Rotation(obj.Placement.Rotation)
    try:
        plane = compute_best_fit_placement(largest_loop_points(curve_splines(obj)),
                                           fallback_placement=FreeCAD.Placement())
    except ValueError:
        return None
    return FreeCAD.Rotation(plane.Rotation)


def part_pivot(part):
    """Where `part`'s shape has its origin, in the part's own frame: the frame of its first
    Primitive node (the creators put it on the shape's origin), under the part's output scale.
    The part's own origin when it has no Primitive."""
    import FreeCAD
    from freecad.fields import api
    from .primitive_access import node_transform
    graph = json.loads(part.FieldGraphJson or "{}")
    for n in graph.get("nodes", []):
        if n.get("type") != "primitive":
            continue
        t = node_transform(part, n.get("id"))
        if t is None:
            continue
        q = FreeCAD.Placement(part.Placement).inverse().multVec(t.world_point((0.0, 0.0, 0.0)))
        s = api.part_output_scale(part)
        return FreeCAD.Vector(q.x * s[0], q.y * s[1], q.z * s[2])
    return FreeCAD.Vector()


def instance_pivot(sdf, node_id):
    """The world point instance `node_id` of `sdf` turns and scales about: its part's
    `part_pivot`, placed by `instance_frame`. None when that is None."""
    frame = instance_frame(sdf, node_id)
    if frame is None:
        return None
    node = _instance_node(json.loads(sdf.FieldGraphJson or "{}"), node_id)
    return frame.multVec(part_pivot(sdf.Document.getObject(node["params"]["part"])))


def _live_frame(sdf, params):
    """A live cut's placement in its owner's frame, A^-1 * C (`anchor` identity when absent,
    C the cutter part's Placement now)."""
    import FreeCAD
    from .field_nodes import placement_from_param
    adata = params.get("anchor")
    anchor = (placement_from_param(adata, "Part Instance") if adata is not None
              else FreeCAD.Placement())
    cutter = sdf.Document.getObject(params.get("part") or "")
    return anchor.inverse().multiply(FreeCAD.Placement(cutter.Placement))


def set_instance_placement(sdf, node_id, world):
    """Write world placement `world` as instance `node_id`'s `placement` param (in `sdf`'s frame)
    and touch `sdf`. On a live cut (`"frame": "world"`) it instead sets the CUTTER PART's
    Placement to (T * A^-1)^-1 * world, so that cut's world placement becomes `world` and every
    other cut of that cutter moves with it; the node is not written. Does not recompute; the
    caller owns the transaction.

    Raises:
        ValueError: `sdf` has no instance `node_id`.
    """
    import FreeCAD
    from .field_nodes import placement_to_param
    graph = json.loads(sdf.FieldGraphJson or "{}")
    node = _instance_node(graph, node_id)
    if node is None:
        raise ValueError(f"{getattr(sdf, 'Label', sdf)!r} has no instance {node_id!r}")
    params = node.get("params") or {}
    if sdf.Document.getObject(params.get("part") or "") is None:
        raise ValueError(f"instance {node_id!r} of {getattr(sdf, 'Label', sdf)!r} has no part to move")
    if params.get("frame") == "world":
        # A live cut: move the CUTTER PART so this cut's world placement T*A^-1*C becomes
        # `world`: C' = (T*A^-1)^-1 * world. Every other cut of that cutter moves with it;
        # the node is not written.
        from .field_nodes import placement_from_param
        cutter = sdf.Document.getObject(params.get("part") or "")
        adata = params.get("anchor")
        anchor = (placement_from_param(adata, "Part Instance") if adata is not None
                  else FreeCAD.Placement())
        base = FreeCAD.Placement(sdf.Placement).multiply(anchor.inverse())
        cutter.Placement = base.inverse().multiply(world)
        sdf.touch()
        return
    local = FreeCAD.Placement(sdf.Placement).inverse().multiply(world)
    node["params"] = dict(node.get("params") or {}, placement=placement_to_param(local))
    sdf.FieldGraphJson = json.dumps(graph)
    sdf.touch()


def instance_id_pairs(params) -> dict:
    """{old: new} from an instance's `surface_ids` param ([[old, new], ...]); {} when there is none.

    Raises:
        ValueError: the param is not a list of two-int pairs.
    """
    data = (params or {}).get("surface_ids")
    if data is None:
        return {}
    try:
        return {int(o): int(n) for o, n in data}
    except (TypeError, ValueError) as e:
        raise ValueError(f"malformed surface_ids {data!r} ({e})")


def instance_surface_ids(doc, part, existing=None) -> list:
    """The `surface_ids` param for an instance of `part`: `existing`'s pairs ({old: new}), plus a
    fresh id (allocate_surface_ids) for every id `part`'s field (`Proxy.get_sdf_field`) carries
    that `existing` doesn't map; as [[old, new], ...] sorted by old. An unbuilt part is built
    first (the way `PartInstanceNode.build` reads it); a part with no Proxy or no
    `get_sdf_field` adds none."""
    from freecad.fields.core.objects.fld_surface_id import allocate_surface_ids
    pairs = dict(existing or {})
    getter = getattr(getattr(part, "Proxy", None), "get_sdf_field", None)
    fld = getter(part) if callable(getter) else None
    for sid in sorted(fld.collect_surface_ids() if fld is not None else ()):
        if sid not in pairs:
            pairs[sid] = allocate_surface_ids(doc, 1)
    return [[o, n] for o, n in sorted(pairs.items())]


def extend_instance_ids(doc, part, new_ids, _seen=None):
    """Give every instance of `part` that has a `surface_ids` map, in every part of `doc`, a
    fresh id for each of `new_ids` it doesn't map; then the same for the parts instancing those,
    with the fresh ids. Touches each part it changes; does not recompute. The caller owns the
    transaction. An instance with no map is left alone (its ids pass through)."""
    from .sdf_parts import parts
    from freecad.fields.core.objects.fld_surface_id import allocate_surface_ids
    seen = set() if _seen is None else _seen
    if not new_ids or part.Name in seen:
        return
    seen.add(part.Name)
    for p in parts(doc):
        graph = json.loads(p.FieldGraphJson or "{}")
        added = []
        for n in graph.get("nodes", []):
            params = n.get("params")
            if (n.get("type") != "part_instance" or not isinstance(params, dict)
                    or params.get("part") != part.Name or not params.get("surface_ids")):
                continue
            pairs = instance_id_pairs(params)
            for sid in new_ids:
                if int(sid) not in pairs:
                    pairs[int(sid)] = allocate_surface_ids(doc, 1)
                    added.append(pairs[int(sid)])
            params["surface_ids"] = [[o, v] for o, v in sorted(pairs.items())]
        if added:
            p.FieldGraphJson = json.dumps(graph)
            p.touch()
            extend_instance_ids(doc, p, added, seen)


def with_instance_ids(doc, text, previous=""):
    """`text` (a FieldGraphJson) with a `surface_ids` map on every `part_instance` node that
    lacks one: the map the same node id had in `previous` while naming the same part, else a
    fresh one (instance_surface_ids). `text` comes back unchanged when it isn't a JSON object or
    no node needed a map."""
    try:
        graph = json.loads(text or "{}")
        old = json.loads(previous or "{}")
    except ValueError:
        return text
    if not isinstance(graph, dict):
        return text
    before = {n.get("id"): n.get("params") or {} for n in (old.get("nodes", []) if isinstance(old, dict) else [])
              if isinstance(n, dict) and n.get("type") == "part_instance"}
    changed = False
    for n in graph.get("nodes", []):
        params = n.get("params") if isinstance(n, dict) else None
        if n.get("type") != "part_instance" or not isinstance(params, dict) or params.get("surface_ids"):
            continue
        prev = before.get(n.get("id"), {})
        if prev.get("part") == params.get("part") and prev.get("surface_ids"):
            params["surface_ids"] = prev["surface_ids"]
        else:
            target = doc.getObject(params.get("part") or "") if doc is not None else None
            if target is None:
                continue
            params["surface_ids"] = instance_surface_ids(doc, target)
            if not params["surface_ids"]:
                del params["surface_ids"]
                continue
        changed = True
    return json.dumps(graph) if changed else text
