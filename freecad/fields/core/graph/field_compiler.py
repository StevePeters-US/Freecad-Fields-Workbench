# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.field_compiler

Fold an SDF object's node graph into its one SdfField.
"""
import json
from typing import NamedTuple

from freecad.fields.core import fld_logger
from freecad.fields.core.gui.node_editor.nodes.base import SocketType
from freecad.fields.core.sdf.sdf_field import SdfField
from freecad.fields.core.sdf.value.value_field import ValueField
from .field_domain import ANALYTIC, input_accepts, input_socket_domain, node_domains
from .field_node import FIELD_NODE_REGISTRY, FieldGraphContext, FieldGraphError
from .geometry_values import CurveSet, MaterialValue, PointSet, TransformValue
from .shape_2d_value import Shape2DValue


class FieldGraphResult(NamedTuple):
    """field: the output SdfField, or None. error: "" on success, else why not."""
    field: object
    error: str


def _fail(message):
    return FieldGraphResult(None, message)


def topological_sort(start_node_id, incoming):
    """Traverse backwards from start_node_id along incoming edges.

    Returns:
        (order, has_cycle)
    """
    visited = set()
    visiting = set()
    order = []
    has_cycle = False

    def dfs(nid):
        nonlocal has_cycle
        if nid in visiting:
            has_cycle = True
            return
        if nid in visited:
            return
        visiting.add(nid)
        for (fn, _, _) in incoming.get(nid, []):
            dfs(fn)
        visiting.remove(nid)
        visited.add(nid)
        order.append(nid)

    dfs(start_node_id)
    return order, has_cycle


# Output node type -> (its input socket, its title, the object kind it makes).
OUTPUTS = {
    "field_output": ("Field", "Field Output", "field"),
    "curve_output": ("Curve", "Curve Output", "curve"),
    "points_output": ("Points", "Points Output", "points"),
    "shape_2d_output": ("Shape2D", "2D Shape Output", "shape_2d"),
}
# Top-level keys a scripted graph may mistake for "wires"; compile refuses them.
WIRE_KEY_ALIASES = ("connections", "edges", "links")
# Socket type -> (value class, how a message names it), for the wire value check.
_EXPECTED = {
    SocketType.FIELD: (SdfField, "a field"),
    SocketType.CURVE: (CurveSet, "a curve"),
    SocketType.POINTS: (PointSet, "points"),
    SocketType.TRANSFORM: (TransformValue, "a transform"),
    SocketType.MATERIAL: (MaterialValue, "a material"),
    SocketType.SHAPE_2D: (Shape2DValue, "a 2D shape"),
    SocketType.VALUE: (ValueField, "a value"),
    SocketType.VECTOR: (ValueField, "a vector"),
}


def graph_kind(graph_data):
    """"field", "curve" or "points" by the graph's output nodes; None when it has
    none, or outputs of more than one kind."""
    kinds = {OUTPUTS[n.get("type")][2] for n in (graph_data or {}).get("nodes", [])
             if isinstance(n, dict) and n.get("type") in OUTPUTS}
    return kinds.pop() if len(kinds) == 1 else None


def object_kind(document, name):
    """graph_kind of the named object's FieldGraphJson: "field", "curve" or "points".

    None when there is no document, no name, no such object, no graph, bad JSON, or a
    graph without a single output kind. Never raises.
    """
    if document is None or not name:
        return None
    obj = document.getObject(name)
    if obj is None:
        return None
    try:
        data = json.loads(getattr(obj, "FieldGraphJson", "") or "{}")
    except (TypeError, ValueError):
        return None
    return graph_kind(data) if isinstance(data, dict) else None


def _coerce_param_wire(key, value):
    """Validate and coerce a `param:<key>` wire's value; raise ValueError on type mismatch."""
    if key == "material":
        if not isinstance(value, MaterialValue):
            raise ValueError(f"param:{key} takes a material")
        return value.name
    if key == "color":
        if (not isinstance(value, (list, tuple)) or len(value) != 4
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value)):
            raise ValueError("param:color takes a color")
        return [float(v) for v in value]
    if key in ("move", "rotate"):
        if hasattr(value, "x") and hasattr(value, "y") and hasattr(value, "z"):
            return [float(value.x), float(value.y), float(value.z)]
        if (not isinstance(value, (list, tuple)) or len(value) != 3
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value)):
            raise ValueError(f"param:{key} takes a vec3")
        return [float(v) for v in value]
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(f"param:{key} takes a number")
    return value


def _eval_param_source(graph, fn, fs, owner):
    """Evaluate a Parameter source node standalone (for branch_carries)."""
    src = next((n for n in graph.get("nodes", []) if n.get("id") == fn), None)
    if src is None or src.get("type") != "parameter":
        return None
    from .param_expressions import ExpressionError, resolve_params
    p = src.get("params") or {}
    if owner is not None:
        try:
            p = resolve_params("parameter", p, owner)
        except ExpressionError as e:
            fld_logger.debug(f"_eval_param_source: {fn}: {e}")
    cls = FIELD_NODE_REGISTRY.get("parameter")
    if cls is None:
        return None
    if fs != "Value":
        return None
    try:
        return cls().build({}, p, None)
    except (ValueError, TypeError) as e:
        fld_logger.debug(f"_eval_param_source: {fn}: {e} (the compile reports it)")
        return None


def resolved_node_params(node, owner, graph=None, results=None):
    """The params of graph node `node`, expressions evaluated against `owner` and `param:`
    wires applied via `with_key_value`. Without an owner, or when an expression fails (the
    node's own build reports it), the stored params."""
    from .branch_graph import param_wires
    from .param_expressions import ExpressionError, resolve_params, with_key_value
    ntype = node.get("type")
    params = node.get("params") or {}
    if owner is not None:
        try:
            params = resolve_params(ntype, params, owner)
        except ExpressionError as e:
            fld_logger.debug(f"resolved_node_params: {node.get('id')}: {e} (the stored params are used here)")
    if graph is not None:
        for key, (fn, fs) in param_wires(graph, node.get("id")).items():
            if results is not None:
                if fn not in results or fs not in results[fn]:
                    continue
                val = results[fn][fs]
            else:
                val = _eval_param_source(graph, fn, fs, owner)
                if val is None:
                    continue
            try:
                coerced = _coerce_param_wire(key, val)
                if key == "move":
                    for axis, v in zip(("move.x", "move.y", "move.z"), coerced):
                        params = with_key_value(ntype, params, axis, v)
                elif key == "rotate":
                    for axis, v in zip(("rotate.yaw", "rotate.pitch", "rotate.roll"), coerced):
                        params = with_key_value(ntype, params, axis, v)
                else:
                    params = with_key_value(ntype, params, key, coerced)
            except (ValueError, KeyError) as e:
                fld_logger.debug(f"resolved_node_params: {node.get('id')}: {e}")
    return params


def branch_carries(graph_data, owner=None) -> dict:
    """{branch top id: Affine}: each Primitive's `placement` and `scale` params, carried by its
    branch.

    A Primitive with a `placement` or `scale` param moves and scales every node to its right
    in its branch, up to the first Boolean, so the branch
    top's Field output is wrapped in that Affine (`_branch_top`: the branch stack's last node;
    the Primitive itself when the stack can't be walked). A wired `Transform` input is not
    here: the compile composes it with the card (geometry_values.compose_transform) when it
    builds the node. An identity placement with scale 1 carries nothing and is left out. A
    malformed placement or scale is left out here: the Primitive's own build refuses it,
    naming the node.
    """
    import FreeCAD
    from freecad.fields.core.sdf.affine import Affine
    from .field_nodes import placement_from_param, scale_from_param
    out = {}
    for n in graph_data.get("nodes", []):
        if n.get("type") != "primitive":
            continue
        params = resolved_node_params(n, owner, graph=graph_data)
        try:
            pl = (placement_from_param(params["placement"])
                  if params.get("placement") is not None else FreeCAD.Placement())
            scale = scale_from_param(params)
        except FieldGraphError as e:
            fld_logger.debug(f"branch_carries: {n.get('id')}: {e} (the build refuses it)")
            continue
        affine = Affine.from_placement(pl, scale)
        if affine.is_identity() and not _has_transform_wire(graph_data, n["id"]):
            continue            # nothing to carry; leaves the branch top's own field type
        out[_branch_top(graph_data, n["id"])] = affine
    return out


def _has_transform_wire(graph_data, node_id):
    """True when a wire feeds `node_id`'s Transform input."""
    return any(w.get("to_node") == node_id and w.get("to_socket") == "Transform"
               for w in graph_data.get("wires", []))


def _branch_top(graph_data, node_id):
    """`branch_stack(graph_data, node_id)[-1]`; `node_id` itself when the stack can't be walked."""
    from .branch_graph import branch_stack
    try:
        return branch_stack(graph_data, node_id)[-1]
    except ValueError:
        return node_id


def _version(value):
    """The edit count of a field that is changed in place (a sculpt grid, a cage), else None."""
    return getattr(value, "geometry_version", None)


class _Held:
    """What a node built, and from what: `build` gives it again for the same."""
    __slots__ = ("key", "inputs", "result", "versions", "wrapped")

    def __init__(self, key, inputs, result):
        self.key, self.inputs, self.result = key, inputs, result
        self.versions = {k: _version(v) for k, v in result.items()}
        self.wrapped = None         # (affine, the Field output mapped by it)

    @staticmethod
    def inputs_of(inputs):
        """`inputs` as a flat list of (socket, value, its version)."""
        return [(k, v, _version(v)) for k, vs in inputs.items()
                for v in (vs if isinstance(vs, list) else [vs])]

    def fits(self, key, inputs):
        return (key is not None and self.key == key and len(inputs) == len(self.inputs)
                and all(a[0] == b[0] and a[1] is b[1] and a[2] == b[2]
                        for a, b in zip(inputs, self.inputs))
                and all(_version(v) == self.versions[k] for k, v in self.result.items()))


def _build_node(nid, ntype, node, inputs, params, ctx, built):
    """The outputs of a node, {socket: value}: what it gave last time (`built`, {node id: _Held})
    when it is made from the same again. An untouched node then stays the same object, so a
    boolean over it can tell where an edit changed the part (`ComposerField.changed_region`) and
    only that is baked. A node that reads the document is built, but a curve or points equal to
    the last ones count as the same."""
    def run():
        out = node.build(inputs, params, ctx)
        return {node.outputs[0].name: out} if not isinstance(out, dict) and node.outputs else out
    if built is None:
        return run()
    held, flat, key = built.get(nid), _Held.inputs_of(inputs), None
    if not node.reads_outside(params):
        try:
            key = (ntype, json.dumps(params, sort_keys=True))
        except (TypeError, ValueError) as e:
            fld_logger.debug(f"compile_field_graph: {nid}: params can't be compared, built anew: {e}")
        if held is not None and held.fits(key, flat):
            return held.result
    result = run()
    if not isinstance(result, dict):
        return result
    if held is not None and key is None and result and all(
            isinstance(v, (CurveSet, PointSet)) for v in result.values()) and held.result == result:
        return held.result
    built[nid] = _Held(key, flat, result)
    return result


def compile_field_graph(graph_data, ctx=None, output_type="field_output", given=None,
                        carries=None, unchanged=None, built=None):
    """Build the value that `graph_data`'s `output_type` node receives.

    graph_data has the noise graph's shape: {"nodes": [{"id", "type", "params"}],
    "wires": [{"from_node", "from_socket", "to_node", "to_socket"}]}. Only nodes
    the output depends on are built; a node nothing reaches is ignored, whatever
    its type. An output node of another kind fails the compile.

    Never raises for a bad graph: every failure is FieldGraphResult(None, message),
    and the caller keeps its last good field. An output fed only by empty nodes
    (hidden, or fed only by hidden nodes) returns FieldGraphResult(None, ""): no field
    and no error.

    given: {node id: field}; each such node is not built, and its Field output is that field.
    A hidden or starved node stays empty whatever is given for it.

    unchanged: {node id: field}, like `given` for a node whose last build is known to be
    current: what feeds it is not looked at, so nothing upstream of it is built again.

    built: a dict the caller keeps between compiles of the same graph (`_build_node`): nodes an
    edit did not touch give the fields they gave last time.

    carries: {node id: Affine}, default `branch_carries(graph_data)`. Right after such a
    node is built (or taken from `given`), its Field output becomes that field mapped by the
    Affine: a Primitive's placement and scale apply at its branch top, so the nodes of the
    branch between them are built in the Primitive's own frame.

    A Primitive with a wired `Transform` input is in `carries` too (so its branch top is
    known); the wrap then uses its composed Transform output (card, then wire) in place of
    the carry given for it.
    """
    stray = [k for k in WIRE_KEY_ALIASES if k in graph_data]
    if stray:
        return _fail(f"Unknown graph key {stray[0]!r}: wires go under \"wires\" as "
                     "{from_node, from_socket, to_node, to_socket}.")
    ctx = ctx or FieldGraphContext()
    if carries is None:
        carries = branch_carries(graph_data, ctx.owner)
    nodes = {n["id"]: n for n in graph_data.get("nodes", [])}
    socket, title, _kind = OUTPUTS[output_type]
    outputs = [nid for nid, n in nodes.items() if n.get("type") == output_type]
    others = [nid for nid, n in nodes.items()
              if n.get("type") in OUTPUTS and n.get("type") != output_type]
    if others:
        return _fail(f"Graph has an output of another kind ({others[0]}); "
                     f"this object needs a {title}.")
    if not outputs:
        return _fail(f"No {title} node found in graph.")
    if len(outputs) > 1:
        return _fail(f"Graph has more than one {title} node.")
    out_id = outputs[0]

    incoming = {nid: [] for nid in nodes}
    for w in graph_data.get("wires", []):
        fn, tn = w.get("from_node"), w.get("to_node")
        if fn in nodes and tn in nodes:
            incoming[tn].append((fn, w.get("from_socket"), w.get("to_socket")))
    unchanged = _prunable(unchanged, nodes, incoming)
    for nid in unchanged:
        incoming[nid] = []

    order, has_cycle = topological_sort(out_id, incoming)
    if has_cycle:
        return _fail("Graph contains a cyclic dependency.")

    domains = node_domains(graph_data, ctx.document)
    # topological_sort puts out_id last, so the loop always returns at the output.
    # Ids of empty nodes: hidden ("visible": False), or fed only by empty nodes. They
    # build nothing: a hidden node is empty, not pass-through, so an output fed only by
    # empty nodes gives no field.
    empty = set()
    results = {}
    wired = {}      # branch top id -> the composed TransformValue of its wired Primitive
    for nid in order:
        if nid in unchanged:
            field = unchanged[nid]
            if nid in carries:
                from freecad.fields.core.sdf.sdf.transform import SdfTransformField
                field = SdfTransformField(field, carries[nid])
            results[nid] = {"Field": field}
            continue
        ntype = nodes[nid].get("type")
        cls = FIELD_NODE_REGISTRY.get(ntype)
        if cls is None:
            return _fail(f"{nid}: unknown node type {ntype!r}.")
        node = cls()
        params = nodes[nid].get("params", {})
        from freecad.fields.core.graph.param_expressions import ExpressionError, resolve_params
        try:
            params = resolve_params(ntype, params, ctx.owner)
        except ExpressionError as e:
            return _fail(f"{nid}: {e}")
        multi = node.multi_inputs
        inputs = {s.name: ([] if s.name in multi else s.default_value) for s in node.inputs}
        input_types = {s.name: s.socket_type for s in node.inputs}
        emptied = set()   # input sockets with at least one wire from an empty node
        for fn, fs, ts in incoming[nid]:
            if isinstance(ts, str) and ts.startswith("param:"):
                if fn in empty:
                    continue
                if fs not in results[fn]:
                    return _fail(f"{fn}: has no output {fs!r}.")
                try:
                    _coerce_param_wire(ts[6:], results[fn][fs])
                except ValueError as e:
                    return _fail(f"{nid}: {e}")
                continue
            if ts not in input_types:
                return _fail(f"{nid}: has no input {ts!r}.")
            if fn in empty:
                if input_types[ts] != SocketType.TRANSFORM:     # a hidden source moves nothing
                    emptied.add(ts)
                continue
            if fs not in results[fn]:
                return _fail(f"{fn}: has no output {fs!r}.")
            if not input_accepts(ntype, ts, domains.get(fn, ANALYTIC)):
                return _fail(f"{nid}: input {ts!r} takes {input_socket_domain(ntype, ts)} "
                             f"fields only; {fn} is {domains.get(fn, ANALYTIC)}.")
            value = results[fn][fs]
            expected = _EXPECTED.get(input_types[ts])
            if expected and value is not None and not isinstance(value, expected[0]):
                return _fail(f"{nid}: input {ts!r} expects {expected[1]}, "
                             f"got {type(value).__name__}.")
            if ts in multi:
                inputs[ts].append(value)
            else:
                inputs[ts] = value
        # A socket is starved when every wire into it came from an empty node.
        starved = {ts for ts in emptied
                   if (inputs[ts] == [] if ts in multi else inputs[ts] is None)}
        if nid == out_id:
            if socket in starved:
                return FieldGraphResult(None, "")
            if inputs.get(socket) is None:
                return _fail(f"{title} is not connected.")
            return FieldGraphResult(inputs[socket], "")
        params = resolved_node_params(nodes[nid], ctx.owner, graph=graph_data, results=results)
        if ntype != "parameter" and params.get("visible", True) is False:
            empty.add(nid)
            continue
        if ntype == "boolean":
            op = params.get("operation", "union")
            if op == "union" and not inputs.get("A") and not inputs.get("B"):
                empty.add(nid)   # nothing live to join, wired or not
                continue
            if op == "xor" and starved:
                if not inputs.get("A") and not inputs.get("B"):
                    empty.add(nid)
                    continue
                params = dict(params, operation="union", bevels=[])   # X xor nothing is X
            if op not in ("union", "xor") and "A" in starved:
                empty.add(nid)
                continue
            if op not in ("union", "xor") and "B" in starved:
                params = dict(params, operation="union")   # A minus nothing is A
        elif starved:
            empty.add(nid)
            continue
        ctx.current_node = nid
        try:
            if given and nid in given:
                results[nid] = {"Field": given[nid]}
                if ntype == "primitive":
                    from .field_nodes import primitive_transform
                    results[nid]["Transform"] = primitive_transform(
                        params, inputs.get("Transform"))
            else:
                results[nid] = _build_node(nid, ntype, node, inputs, params, ctx, built)
        except FieldGraphError as e:
            fld_logger.debug(f"compile_field_graph: {nid}: {e}")
            return _fail(f"{nid}: {e}")
        except Exception as e:
            fld_logger.error(f"compile_field_graph: {nid} ({ntype}) raised "
                             f"{type(e).__name__}: {e}")
            return _fail(f"{nid}: {type(e).__name__}: {e}")
        if ntype == "primitive" and inputs.get("Transform") is not None:
            top = _branch_top(graph_data, nid)
            if top in carries:
                wired[top] = results[nid]["Transform"]
        if nid in carries and results[nid].get("Field") is not None:
            from freecad.fields.core.sdf.sdf.transform import SdfTransformField
            tf = wired.get(nid)
            affine = tf.affine if tf is not None else carries[nid]
            held = built.get(nid) if built is not None else None
            if held is None or held.result is not results[nid]:
                wrapped = SdfTransformField(results[nid]["Field"], affine)
            else:
                if held.wrapped is None or held.wrapped[0] != affine:
                    held.wrapped = (affine, SdfTransformField(results[nid]["Field"], affine))
                wrapped = held.wrapped[1]
            results[nid] = dict(results[nid], Field=wrapped)


def _prunable(unchanged, nodes, incoming):
    """The entries of `unchanged` whose upstream can be left out. One fed by a Primitive with a
    wired Transform can't: its wrap needs the Transform that Primitive's build gives."""
    out = {}
    for nid, field in (unchanged or {}).items():
        todo, seen = [nid], set()
        while todo:
            cur = todo.pop()
            if cur in seen or cur not in nodes:
                continue
            seen.add(cur)
            if any(ts == "Transform" for _fn, _fs, ts in incoming[cur]):
                break
            todo += [fn for fn, _fs, _ts in incoming[cur]]
        else:
            if nid in nodes:
                out[nid] = field
    return out


def compile_branch(graph_data, node_id, ctx=None, given=None, carries=None, unchanged=None,
                   built=None):
    """compile_field_graph of the value `node_id`'s Field output carries.

    The graph's Field Output is rewired to take `node_id` in place of what fed it, so
    only `node_id` and what it depends on are built. (None, "") for an empty branch (a
    hidden node, or one fed only by hidden nodes). A graph without exactly one Field
    Output fails as compile_field_graph does; a missing `node_id` fails with
    "No node <id> in graph.". `given` and `unchanged` are as in compile_field_graph.

    Contract: the carries are computed on the graph before the output is rewired,
    so compile_branch(a branch top) returns the branch in the part frame, and
    compile_branch(an inner node) returns that node's output in the branch's frame (the
    primitive's placement not yet applied). `carries` replaces the computed ones: `{}` gives a
    branch top in the branch's own frame (Convert to Deform Cage seeds from it).
    """
    nodes = graph_data.get("nodes", [])
    outs = [n.get("id") for n in nodes if n.get("type") == "field_output"]
    owner = ctx.owner if ctx is not None else None
    if carries is None:
        carries = branch_carries(graph_data, owner)    # of the graph before the output is rewired
    if len(outs) != 1:
        return compile_field_graph(graph_data, ctx, given=given, carries=carries,
                                   unchanged=unchanged, built=built)
    if node_id not in {n.get("id") for n in nodes}:
        return _fail(f"No node {node_id!r} in graph.")
    wires = [w for w in graph_data.get("wires", []) if w.get("to_node") != outs[0]]
    wires.append({"from_node": node_id, "from_socket": "Field",
                  "to_node": outs[0], "to_socket": "Field"})
    return compile_field_graph(dict(graph_data, wires=wires), ctx, given=given,
                               carries=carries, unchanged=unchanged, built=built)


def path_graph(graph_data, node_id, glass=False):
    """(graph copy, top id): `node_id`'s output carried along its path to the root Union,
    with every Boolean on the way bypassed.

    glass: False is the ghost walk above. True is the glass walk: a
    Boolean whose `operation` is "subtract" or "intersect", entered by the path's wire on its
    "A" socket, is kept (the walk continues through it, so its cutter applies); a union, or a
    Boolean entered on another socket, is still bypassed. A wire into the Field Output (no root
    Union on the path) ends the walk with `top` the node feeding it, not a ValueError; so it
    does for a live cutter, which can cut the part's output (branch_graph.cut_output).

    The path follows `node_id`'s one Field wire, then that node's, until a wire enters the
    root Union (`branch_graph.ROOT_ID`); `top` is the node whose wire enters it. Each Boolean
    met on the way is bypassed in the copy: the wire into it from the path is removed, and the
    Boolean's one outgoing Field wire is replaced by a wire from the path's node to the same
    target socket. So modifiers after a Boolean (Transform, Offset) still act on `node_id`'s
    output, and nothing a Boolean combined it with does. `graph_data` is not changed.

    Raises:
        ValueError: `node_id` is not in the graph; a node on the path, or a bypassed Boolean,
            has other than exactly one Field wire leaving it; the path revisits a node; or it
            reaches the Field Output without passing the root Union (but for the above).
    """
    import copy
    from .branch_graph import ROOT_ID, _node, _out_wires, is_live_cutter
    g = copy.deepcopy(graph_data)
    ends_at_output = glass or is_live_cutter(_node(g, node_id))
    cur, seen = node_id, {node_id}
    while True:
        outs = _out_wires(g, cur)
        if len(outs) != 1:
            raise ValueError(f"node {cur!r} feeds {len(outs)} wires")
        w = outs[0]
        nxt = w.get("to_node")
        if nxt == ROOT_ID:
            return g, cur
        nxt_node = _node(g, nxt)
        if nxt_node.get("type") == "field_output":
            if ends_at_output:
                return g, cur
            raise ValueError(f"{node_id!r} reaches the Field Output without the root Union")
        if nxt in seen:
            raise ValueError(f"the path from {node_id!r} revisits {nxt!r}")
        seen.add(nxt)
        keeps_cut = (glass and w.get("to_socket") == "A"
                     and (nxt_node.get("params") or {}).get("operation") in ("subtract", "intersect"))
        if nxt_node.get("type") == "boolean" and not keeps_cut:
            b_outs = _out_wires(g, nxt)
            if len(b_outs) != 1:
                raise ValueError(f"node {nxt!r} feeds {len(b_outs)} wires")
            bo = b_outs[0]
            g["wires"] = [x for x in g["wires"] if x is not w and x is not bo]
            g["wires"].append({"from_node": cur, "from_socket": "Field",
                               "to_node": bo.get("to_node"), "to_socket": bo.get("to_socket")})
            continue
        cur = nxt


def path_field(graph_data, node_id, ctx=None, given=None, glass=False):
    """The field `node_id` builds as carried along its path to the root (path_graph), in the
    part frame; None when the path builds nothing (a hidden node). The carries are the
    original graph's (branch_carries(graph_data)), so a Primitive's placement moves exactly
    what it moved before the bypass. `to_world` puts the result in world space.

    given: as in compile_field_graph; a tool's live field for a node on the path.
    glass: passed to path_graph. True keeps subtract/intersect cuts entered on "A" and lets a
        root-less part end at the Field Output; False is the ghost walk.

    Raises:
        ValueError: path_graph raises, or the build fails (its error text).
    """
    g, top = path_graph(graph_data, node_id, glass=glass)
    owner = ctx.owner if ctx is not None else None
    result = compile_branch(g, top, ctx, carries=branch_carries(graph_data, owner), given=given)
    if result.error:
        raise ValueError(result.error)
    return result.field
