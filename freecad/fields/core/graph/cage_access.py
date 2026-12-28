# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.cage_access

The only code that reads or writes a cage node or a deform cage node of the SDF part.
Tools go through this module, never through FieldGraphJson directly.
"""
import json
import numpy as np
import FreeCAD
from freecad.fields.core import fld_logger


def _graph_of(obj):
    """The parsed FieldGraphJson of a graph object, or None."""
    from freecad.fields.core.objects.fld_sdf_graph_object import FldSdfGraphProxy
    if not isinstance(getattr(obj, "Proxy", None), FldSdfGraphProxy):
        return None
    try:
        graph = json.loads(getattr(obj, "FieldGraphJson", "") or "{}")
    except ValueError as e:
        fld_logger.debug(f"cage_access: FieldGraphJson is not valid JSON: {e}")
        return None
    return graph if isinstance(graph, dict) else None


def _write_params(obj, graph, node, params, what) -> bool:
    """Apply `params` to `node` (a node dict of `graph`); assign FieldGraphJson once."""
    if node is None:
        raise ValueError(f"{getattr(obj, 'Label', obj)!r} is not {what}")
    new = json.loads(json.dumps(graph))
    new_node = next(n for n, o in zip(new["nodes"], graph["nodes"]) if o is node)
    for k, v in params.items():
        new_node["params"][k] = v
    if new == graph:
        return False
    obj.FieldGraphJson = json.dumps(new)
    return True


def _names_of(curves):
    """Names of curve objects (or names), without blanks."""
    return [n for n in (getattr(c, "Name", c) for c in curves or ()) if n]


def cage_params_from_field(field) -> dict:
    """The cage node params describing `field` (an SdfCageField), plain Python lists."""
    return {
        "vertices": [[float(p[0]), float(p[1]), float(p[2])] for p in field.vertices],
        "handles": [[float(p[0]), float(p[1]), float(p[2])] for p in field.handles],
        "face_verts": [int(v) for face in field._face_verts for v in face],
        "face_sizes": [int(len(face)) for face in field._face_verts],
        "edges": [[int(a), int(b)] for a, b in field._edges],
        "handle_types": [int(t) for t in field._handle_types],
        "edge_straight": [bool(x) for x in getattr(field, "_edge_straight", [])],
        "edge_sharpness": [float(x) for x in (getattr(field, "_edge_sharpness", None) or [])],
        "sign_mode": getattr(field, "sign_mode", "closest"),
    }


# ── Cage node accessors for the SDF part ────────────────────────

def _cage_param_keys():
    from freecad.fields.core.graph.field_nodes import CageNode
    return tuple(k for k in CageNode().default_params if k != "placement")


def node_cage(sdf, node_id):
    """The Cage node dict `node_id` of `sdf`'s graph, its params a dict; else None."""
    graph = _graph_of(sdf)
    nodes = graph.get("nodes") if graph is not None else None
    if node_id is None or not isinstance(nodes, list):
        return None
    for n in nodes:
        if (isinstance(n, dict) and n.get("id") == node_id and n.get("type") == "cage"
                and isinstance(n.get("params"), dict)):
            return n
    return None


def node_cage_curves(sdf, node_id) -> list:
    """The curve objects that Object Inputs feed into `node_id`'s Curves input, in wire order.

    A gone curve, or a source that isn't an object_input, is skipped. Returns [] when the
    node is not a Cage node.
    """
    if node_cage(sdf, node_id) is None:
        return []
    graph = _graph_of(sdf)
    by_id = {n.get("id"): n for n in graph.get("nodes", []) if isinstance(n, dict)}
    doc = getattr(sdf, "Document", None)
    curves = []
    for w in graph.get("wires", []):
        if (not isinstance(w, dict) or w.get("to_node") != node_id
                or w.get("to_socket") != "Curves"):
            continue
        src = by_id.get(w.get("from_node"))
        if src is None or src.get("type") != "object_input":
            continue
        name = (src.get("params") or {}).get("object_name")
        obj = doc.getObject(name) if doc and name else None
        if obj is not None:
            curves.append(obj)
    return curves


def node_cage_field(sdf, node_id):
    """The field cage node `node_id` of `sdf` outputs (compile_branch of that node), or None."""
    graph = _graph_of(sdf)
    if node_id is None or node_cage(sdf, node_id) is None:
        return None
    from freecad.fields.core.graph.field_compiler import compile_branch
    result = compile_branch(graph, node_id, _context(sdf))
    if result.error:
        fld_logger.warn(f"node_cage_field {node_id}: {result.error}")
    return result.field


def node_cage_world_field(sdf, node_id, frame):
    """The field of Cage node `node_id` as the cage tool edits it: in world. `node_cage_field`
    (built in the part's frame) with its vertices and handles carried by `frame` (the node's
    param frame, `deform_frame`; None for the identity) and rebuilt. None when the node builds
    nothing."""
    field = node_cage_field(sdf, node_id)
    if field is None or frame is None:
        return field
    from freecad.fields.core.graph.field_nodes import CageNode
    params = params_to_world(cage_params_from_field(field), frame)
    return CageNode().build({}, params, None)["Field"]


def _strip_node_cage_curves(new: dict, node_id: str) -> None:
    """Remove Curves wires into `node_id` and any orphaned source nodes."""
    curves_wires = [
        w for w in new.get("wires", [])
        if isinstance(w, dict) and w.get("to_node") == node_id and w.get("to_socket") == "Curves"
    ]
    if not curves_wires:
        return
    old_source_ids = {w.get("from_node") for w in curves_wires}
    wires_without_current = [w for w in new.get("wires", []) if w not in curves_wires]
    feed_other = {w.get("from_node") for w in wires_without_current}
    to_delete = {sid for sid in old_source_ids if sid not in feed_other}
    new["nodes"] = [n for n in new["nodes"] if n.get("id") not in to_delete]
    new["wires"] = [
        w for w in new["wires"]
        if w not in curves_wires and w.get("from_node") not in to_delete and w.get("to_node") not in to_delete
    ]


def write_node_cage(sdf, node_id, *, detach_curves: bool = False, **params) -> bool:
    """Writes the Cage node's params (any key in CageNode().default_params except placement).

    When `detach_curves` is True, also strips Curves wires into `node_id` and orphaned sources
    in the same single FieldGraphJson assignment.
    Assigns once and touches, and does nothing when the graph is unchanged.
    Raises:
        ValueError: `node_id` is not a Cage node of `sdf`, or a keyword is not allowed.
    """
    if node_cage(sdf, node_id) is None:
        raise ValueError(f"{node_id!r} is not a Cage node of {getattr(sdf, 'Label', sdf)!r}")
    allowed = _cage_param_keys()
    bad = sorted(set(params) - set(allowed))
    if bad:
        raise ValueError(f"not a Cage parameter: {', '.join(bad)}")
    graph = _graph_of(sdf)
    new = json.loads(json.dumps(graph))
    target = next(n for n in new["nodes"]
                  if isinstance(n, dict) and n.get("id") == node_id)
    target["params"].update(params)
    if detach_curves:
        _strip_node_cage_curves(new, node_id)
    if new == graph:
        return False
    sdf.FieldGraphJson = json.dumps(new)
    sdf.touch()
    return True


def write_node_cage_curves(sdf, node_id, curves) -> bool:
    """Makes the Object Inputs feeding the node's Curves exactly `curves`, in order.

    Delete the node's current Curves sources that feed nothing else, and their wires.
    Add new object_input nodes, with new_node_id ids, wired in.
    Assigns once, and does nothing when the set and order of names is unchanged.
    Raises:
        ValueError: `node_id` is not a Cage node of `sdf`.
    """
    if node_cage(sdf, node_id) is None:
        raise ValueError(f"{node_id!r} is not a Cage node of {getattr(sdf, 'Label', sdf)!r}")
    new_names = _names_of(curves)
    graph = _graph_of(sdf)

    # Current Curves input wires and their source node ids
    curves_wires = [w for w in graph.get("wires", [])
                    if isinstance(w, dict) and w.get("to_node") == node_id and w.get("to_socket") == "Curves"]
    by_id = {n.get("id"): n for n in graph.get("nodes", []) if isinstance(n, dict)}
    current_names = []
    for w in curves_wires:
        src = by_id.get(w.get("from_node"))
        if src and src.get("type") == "object_input":
            current_names.append((src.get("params") or {}).get("object_name"))

    if current_names == new_names:
        return False

    old_source_ids = {w.get("from_node") for w in curves_wires}
    # Sources that feed nothing else
    wires_without_current = [w for w in graph.get("wires", []) if w not in curves_wires]
    feed_other = {w.get("from_node") for w in wires_without_current}
    to_delete = {sid for sid in old_source_ids if sid not in feed_other}

    new = json.loads(json.dumps(graph))
    new["nodes"] = [n for n in new["nodes"] if n.get("id") not in to_delete]
    new["wires"] = [w for w in new["wires"]
                    if w not in curves_wires and w.get("from_node") not in to_delete and w.get("to_node") not in to_delete]

    from freecad.fields.core.graph.branch_graph import new_node_id
    for name in new_names:
        sid = new_node_id(new, "object_input")
        new["nodes"].append({"id": sid, "type": "object_input", "params": {"object_name": name}})
        new["wires"].append({"from_node": sid, "from_socket": "Curve", "to_node": node_id, "to_socket": "Curves"})

    sdf.FieldGraphJson = json.dumps(new)
    sdf.touch()
    return True


def add_cage_to_part(doc, params, curves, part=None) -> tuple:
    """(sdf, cage node id): a Cage node with `params`, fed one Object Input per curve, joined
    to `part`, or to a new part when `part` is None (sdf_parts.part_or_new). `curves` may be
    empty when `params` hold the cage's own vertices.

    Raises:
        ValueError: neither curves nor vertices, curve with no Name, invalid param keys, or
            `doc` is None.
    """
    if not curves and not (params or {}).get("vertices"):
        raise ValueError("curves must not be empty")
    allowed = _cage_param_keys()
    bad = sorted(set(params or {}) - set(allowed))
    if bad:
        raise ValueError(f"not a Cage parameter: {', '.join(bad)}")
    feeds = []
    for c in curves or ():
        name = getattr(c, "Name", None) if not isinstance(c, str) else c
        if not name:
            raise ValueError(f"not a document object: {c!r}")
        feeds.append(({"type": "object_input", "params": {"object_name": name}}, "Curve", "Curves"))
    from freecad.fields.core.graph.sdf_parts import add_branch_to_part
    node = {"type": "cage", "params": dict(params or {})}
    sdf, cid = add_branch_to_part(doc, node, feed=feeds, part=part)
    return sdf, cid


# ── Deform cage: a `cage_deform` modifier node somewhere in a graph ───────────

def _deform_in(graph, node_id):
    """The `cage_deform` node dict `node_id` of `graph`, else None (also when the id is
    shared by more than one node, or its params are not a dict)."""
    if graph is None:
        return None
    nodes = graph.get("nodes")
    if not isinstance(nodes, list):
        return None
    found = [n for n in nodes if isinstance(n, dict) and n.get("type") == "cage_deform"
             and isinstance(n.get("params"), dict) and n.get("id") == node_id]
    return found[0] if len(found) == 1 else None


def deform_node(obj, node_id):
    """The `cage_deform` node dict `node_id` of a graph object, else None."""
    return _deform_in(_graph_of(obj), node_id)


def deform_on_branch(sdf, node_id):
    """The id of the `cage_deform` node that `node_id` is, or that tops `node_id`'s branch
    stack; None otherwise. Edit and Edit Cage both read it: on a deformed branch, the top of
    the stack wins."""
    if node_id is None:
        return None
    if deform_node(sdf, node_id) is not None:
        return node_id
    graph = _graph_of(sdf)
    if graph is None:
        return None
    from freecad.fields.core.graph.branch_graph import branch_stack
    try:
        top = branch_stack(graph, node_id)[-1]
    except ValueError:
        return None
    return top if deform_node(sdf, top) is not None else None


def deform_params(obj, node_id) -> dict:
    """A copy of the deform node's params (`node_id` as in deform_node), or {} when there is none."""
    node = deform_node(obj, node_id)
    return json.loads(json.dumps(node["params"])) if node is not None else {}


def write_cage_deform(obj, node_id, **params) -> bool:
    """Apply updated params to the deform node `node_id`; assign FieldGraphJson once.

    Assigns only when the parsed graph differs from the current one.
    Returns whether it assigned.

    Raises:
        ValueError: `obj` has no `cage_deform` node `node_id`.
    """
    graph = _graph_of(obj)
    return _write_params(obj, graph, _deform_in(graph, node_id), params, "a deform cage object")


_POINT_KEYS = ("vertices", "handles", "rest_vertices", "rest_handles")
_RING_KEYS = ("base_ring", "top_ring", "base_handles")


def _frame_matrix(frame, to_local: bool):
    """The (4,4) float64 matrix mapping local to world (or back), or None for no frame.
    `frame` is a TransformValue; its matrix carries the scale."""
    if frame is None or frame.is_identity():
        return None
    return frame.matrix(inverse=to_local)


def _map_rows(rows, m, point: bool):
    """`rows` (n,3) through `m`: points get rotation and translation, vectors rotation only."""
    arr = np.asarray(rows, dtype=np.float64).reshape((-1, 3))
    out = arr @ m[:3, :3].T
    if point:
        out = out + m[:3, 3]
    return [[float(p[0]), float(p[1]), float(p[2])] for p in out]


def _map_params(params, m):
    """A copy of deform `params` with every coordinate array carried through `m`."""
    out = dict(params)
    for key in _POINT_KEYS:
        if params.get(key) is not None:
            out[key] = _map_rows(params[key], m, True)
    if params.get("displacements") is not None:
        out["displacements"] = _map_rows(params["displacements"], m, False)
    if params.get("extrusions") is not None:
        recs = []
        for rec in params["extrusions"]:
            rec = dict(rec)
            for key in _RING_KEYS:
                if rec.get(key) is not None:
                    rec[key] = _map_rows(rec[key], m, True)
            recs.append(rec)
        out["extrusions"] = recs
    return out


def params_to_world(params, frame) -> dict:
    """Deform node `params` (object-local frame) as world-space params; the frame rule's one door in.

    `frame` is a TransformValue: the node's param frame. Points (vertices, handles, rest
    arrays, extrusion rings) take its full map; displacements take the linear part, which
    carries the scale. A node-malformed array is left for the node's build to refuse.
    """
    m = _frame_matrix(frame, to_local=False)
    if m is None:
        return dict(params)
    try:
        return _map_params(params, m)
    except (TypeError, ValueError, KeyError, IndexError):
        return dict(params)


def params_to_local(params, frame) -> dict:
    """World-space deform `params` as object-local params; the inverse of `params_to_world`
    (`frame` a TransformValue: the node's param frame)."""
    m = _frame_matrix(frame, to_local=True)
    return dict(params) if m is None else _map_params(params, m)


def mesh_to_world(mesh, frame):
    """An (n,3) array of local points as world points (the MVC rest mesh cache);
    `frame` a TransformValue: the node's param frame."""
    m = _frame_matrix(frame, to_local=False)
    if m is None:
        return mesh
    return np.asarray(mesh, dtype=np.float64) @ m[:3, :3].T + m[:3, 3]


def mesh_to_local(mesh, frame):
    """An (n,3) array of world points as local points (`frame` a TransformValue)."""
    m = _frame_matrix(frame, to_local=True)
    if m is None:
        return mesh
    return np.asarray(mesh, dtype=np.float64) @ m[:3, :3].T + m[:3, 3]


def _context(obj):
    """The compile context of `obj`'s graph, as `FldSdfGraphProxy._rebuild` makes it."""
    from freecad.fields.core.graph.sdf_parts import part_context
    return part_context(obj)


def deform_frame(obj, node_id):
    """The TransformValue deform node `node_id`'s params are in (`param_transform`), or None
    when that is the identity or the node is unknown: the one frame the cage tool converts
    between its world handles and the stored params with."""
    from freecad.fields.core.graph.primitive_access import param_transform
    frame = param_transform(obj, node_id) if node_id is not None else None
    return None if frame is None or frame.is_identity() else frame


def _tool_context(obj, frame):
    """`_context(obj)` for a world-space tool build: the Cage Deform node reads `frame` as its
    params' frame and builds world arrays; None leaves it in the part's frame."""
    ctx = _context(obj)
    if frame is not None:
        ctx.frame = frame
    return ctx


def deform_source_field(obj, node_id, frame=None):
    """The field wired into deform node `node_id` of `obj`, or
    None when there is no such node, nothing feeds its Field input, or the source does not
    build. Built with compile_branch of the node that feeds it, so only that node and what feeds
    it are built: on an SDF part, no other part.

    That field is in the branch's frame (the node that feeds the deform is never the carried
    branch top, so the primitive's placement is not applied). With `frame` (the
    TransformValue the deform's params are in, `deform_frame`) it is returned as a world field.

    A modal drag builds this once, so every tick's deform build gets the identical source
    object; `extruded_source` reuses a lobe only while everything below it is identical, so a
    source rebuilt per tick re-evaluates every lobe.
    """
    graph = _graph_of(obj)
    node = _deform_in(graph, node_id)
    if node is None:
        return None
    nid = node.get("id")
    feed = next((w for w in graph.get("wires") or []
                 if w.get("to_node") == nid and w.get("to_socket") == "Field"), None)
    if feed is None:
        return None
    from freecad.fields.core.graph.field_compiler import compile_branch
    result = compile_branch(graph, feed["from_node"], _context(obj))
    if result.field is None and result.error:
        fld_logger.warn(f"deform_source_field: source did not build: {result.error}")
    field = result.field
    if field is not None and frame is not None:
        from freecad.fields.core.sdf.sdf.transform import SdfTransformField
        field = SdfTransformField(field, frame.affine)
    return field


class DeformBuild:
    """Rebuilds `obj`'s deform field without writing the graph; one per modal drag.

    Takes the node's params, id and input field once (`deform_source_field`), so a tick
    is only the node's own `build` on its per-node caches (`FieldGraphContext.owner`):
    no JSON parse, no `FieldGraphJson` assignment, no recompute. `ok` is False when
    `obj` has no deform node `node_id` or its source does not build.

    The field is a WORLD field (the tool's handles are world points): the source is carried
    through `frame` (`deform_frame`, the TransformValue the node's params are in) and the node
    builds with `frame` as its context frame. `frame` is None when that is the identity.
    """

    def __init__(self, obj, node_id):
        self.obj = obj
        node = deform_node(obj, node_id)
        self.ok = False
        self.params = {}
        self.frame = None
        if node is None:
            return
        self.params = json.loads(json.dumps(node["params"]))
        self.node_id = node.get("id")
        self.frame = deform_frame(obj, node_id)
        self.source = deform_source_field(obj, node_id, self.frame)
        self.ok = self.source is not None

    def field(self, **param_overrides):
        """The stamped deform field with `param_overrides` laid over the params, or None on failure."""
        if not self.ok:
            return None
        from freecad.fields.core.graph.field_node import FieldGraphError
        from freecad.fields.core.graph.field_nodes import CageDeformNode
        from freecad.fields.core.objects.fld_surface_id import stamp_surface_id
        ctx = _tool_context(self.obj, self.frame)
        ctx.current_node = self.node_id
        try:
            built = CageDeformNode().build(
                {"Field": self.source}, dict(self.params, **param_overrides), ctx)["Field"]
        except FieldGraphError as e:
            fld_logger.warn(f"DeformBuild: {e}")
            return None
        return stamp_surface_id(self.obj, built)


def deform_node_field(obj, node_id):
    """The WORLD field deform node `node_id` of `obj` outputs, as the cage tool draws and edits
    it (`DeformBuild.field`), or None: no such `cage_deform` node, or it builds nothing (hidden)
    or fails (the error is logged)."""
    graph = _graph_of(obj)
    if node_id is None:
        return None
    node = _deform_in(graph, node_id)
    if node is None:
        return None
    if node.get("params", {}).get("visible", True) is False:
        return None
    return DeformBuild(obj, node_id).field()


def _rows(arr):
    return [[float(p[0]), float(p[1]), float(p[2])] for p in arr]


def deform_params_from_field(field, frame=None) -> dict:
    """The deform node params describing `field` (an SdfCageDeformField), plain lists.

    The field is in world space; `frame` (a TransformValue: the node's param frame) carries
    the params to the node's local frame. None means the field is already local.

    `vertices`/`handles` are written at REST and the drag lives in `displacements`:
    the field applies displacements only when its vertices equal its rest vertices.
    `extrusions` is not in the field's arrays, so it is left out; a caller that
    changes topology keeps the node's existing `extrusions`.
    """
    return params_to_local({
        "vertices": _rows(field.rest_vertices),
        "handles": _rows(field.rest_handles),
        "rest_vertices": _rows(field.rest_vertices),
        "rest_handles": _rows(field.rest_handles),
        "displacements": _rows(field.displacements),
        "face_verts": [[int(v) for v in face] for face in field._face_verts],
        "edges": [[int(a), int(b)] for a, b in field._edges],
        "handle_types": [int(t) for t in field._handle_types],
        "edge_straight": [bool(x) for x in field._edge_straight],
        "edge_sharpness": [float(x) for x in field._edge_sharpness],
    }, frame)


def deform_seed_params(field, frame=None):
    """The `cage_deform` node params that cage `field`, or None when it can't be caged.

    The field's own cage descriptor (`to_deform_cage()`), else the cage of its
    bounding box. Vertices and handles go through the descriptor's placement to world
    space, then through `frame` (a TransformValue: the node's param frame) to its local frame;
    displacements start at zero.
    """
    desc = field.to_deform_cage() if hasattr(field, "to_deform_cage") else None
    if desc is None:
        try:
            bmin, bmax = field.bounding_box()
            from freecad.fields.core.sdf.sdf.box import SdfBoxField
            desc = SdfBoxField((bmin + bmax) * 0.5, bmax - bmin).to_deform_cage()
        except Exception as e:
            fld_logger.warn(f"deform_seed_params: no cage descriptor and bounding box failed: {e}")
            return None

    pl = desc.get("placement")

    def world(v):
        if pl is None:
            return [float(v[0]), float(v[1]), float(v[2])]
        w = pl.multVec(FreeCAD.Vector(float(v[0]), float(v[1]), float(v[2])))
        return [float(w.x), float(w.y), float(w.z)]

    verts = [world(v) for v in desc["vertices"]]
    handles = [world(h) for h in desc["handles"]]
    n_edges = len(desc["edges"])
    sharp = [float(x) for x in (desc.get("edge_sharpness") or [])]
    sharp += [0.0] * (n_edges - len(sharp))
    return params_to_local({
        "vertices": verts,
        "handles": handles,
        "rest_vertices": [list(v) for v in verts],
        "rest_handles": [list(h) for h in handles],
        "displacements": [[0.0, 0.0, 0.0]] * (len(verts) + len(handles)),
        "face_verts": [[int(v) for v in face] for face in desc["face_verts"]],
        "edges": [[int(a), int(b)] for a, b in desc["edges"]],
        "handle_types": [int(t) for t in desc["handle_types"]],
        "edge_straight": [bool(x) for x in (desc.get("edge_straight") or [])],
        "edge_sharpness": sharp,
    }, frame)
