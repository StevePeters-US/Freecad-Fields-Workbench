# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.modifier_access

Helper functions and adapter for inserting and editing modifier nodes
(Twist, Bend, Lattice, Array, Panel) on SDF graph objects.
"""
import copy
import functools
import json
from contextlib import contextmanager
import FreeCAD

from freecad.fields.core import fld_logger
from freecad.fields.core.graph.field_node import FIELD_NODE_REGISTRY
from freecad.fields.core.graph.field_nodes import placement_from_param, placement_to_param
from freecad.fields.core.graph.param_expressions import (
    ExpressionError, evaluate_expression, expressions_of, keep_driven, key_value,
    resolve_params, with_expression, with_key_value)
from freecad.fields.core.objects.fld_sdf_graph_object import FldSdfGraphProxy


def _graph_of(obj):
    """The parsed FieldGraphJson of a graph object, or None."""
    if not isinstance(getattr(obj, "Proxy", None), FldSdfGraphProxy):
        return None
    try:
        graph = json.loads(getattr(obj, "FieldGraphJson", "") or "{}")
    except ValueError as e:
        fld_logger.debug(f"modifier_access: FieldGraphJson is not valid JSON: {e}")
        return None
    return graph if isinstance(graph, dict) else None


def _replace_in_place(target, new):
    """Make dict `target` hold exactly the items of dict `new`."""
    target.clear()
    target.update(new)


def one_undo_step(handler):
    """Decorator for a task-panel handler (`self.tool._target_obj` is the target): every
    property it sets on the modifier node's adapter is one undo step. The target is always an
    adapter: each tool using this is opened by cmd_modifier_base on one.

    Qt trims a signal's arguments to what a slot accepts by reading the slot's own
    signature, which a `*args` wrapper hides, so the wrapper trims them itself."""
    code = handler.__code__
    takes_all = bool(code.co_flags & 0x04)   # CO_VARARGS
    max_args = code.co_argcount - 1          # minus self

    @functools.wraps(handler)
    def wrapper(self, *args, **kwargs):
        if not takes_all:
            args = args[:max_args]
        with self.tool._target_obj.edit_step():
            return handler(self, *args, **kwargs)
    return wrapper


def is_graph_object(obj) -> bool:
    """True when obj is an SDF graph object."""
    return isinstance(getattr(obj, "Proxy", None), FldSdfGraphProxy)


def _open_unless_active(doc, name) -> bool:
    """Open transaction `name` on `doc` unless one is already active. True when this call
    opened it (the caller then owns commit or abort); False when it joined an open one."""
    get_tx = getattr(FreeCAD, "getActiveTransaction", None)
    if (get_tx() if callable(get_tx) else None) is not None:
        return False
    doc.openTransaction(name)
    return True


class DocStep:
    """The handle `doc_step` yields. `cancel()` makes the step abort on a normal exit:
    the body decided its write changed nothing, or refused it, without raising."""

    def __init__(self):
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


@contextmanager
def doc_step(doc, name):
    """`with doc_step(doc, "Name") as step:` -- the body's writes are one undo step.

    Opens transaction `name` on `doc`. The body raising aborts it and re-raises; the body
    calling `step.cancel()` aborts it on exit; otherwise it is committed. It always opens
    its own transaction (it never joins an active one): a write inside another step uses
    that step's helper instead (`ModifierNodeAdapter.edit_step`). `doc` None, or without
    `openTransaction`, runs the body with no transaction (headless helpers and tests).
    """
    step = DocStep()
    owns = doc is not None and hasattr(doc, "openTransaction")
    if owns:
        doc.openTransaction(name)
    try:
        yield step
    except BaseException:
        if owns:
            doc.abortTransaction()
        raise
    if owns:
        if step.cancelled:
            doc.abortTransaction()
        else:
            doc.commitTransaction()


def _twist_pivot(sdf, graph, node_id) -> list:
    """The pivot a new Twist starts with: the origin (`points[0]`, in the primitive's own frame,
    where the branch's modifiers work) of the branch's Primitive (`node_id` itself, else the
    first Primitive found walking back along its Field inputs); for a whole part (`node_id`
    None) the first Primitive node. [0, 0, 0] when there is none. The part's bounding box is
    never used. Not the frame's Base: the Placement is carried on after the modifiers, so
    adding it here would offset a framed primitive's twist twice."""
    from freecad.fields.core.graph.primitive_access import node_local_origin
    nodes = [n for n in graph.get("nodes", []) if isinstance(n, dict)]
    if node_id is None:
        start = next((n["id"] for n in nodes if n.get("type") == "primitive"), None)
    else:
        start, seen = node_id, set()
        while start is not None and start not in seen:
            seen.add(start)
            node = next((n for n in nodes if n.get("id") == start), None)
            if node is not None and node.get("type") == "primitive":
                break
            start = next((w["from_node"] for w in graph.get("wires", [])
                          if w.get("to_node") == start and w.get("to_socket") == "Field"), None)
    origin = node_local_origin(sdf, start) if start is not None else None
    return [0.0, 0.0, 0.0] if origin is None else [float(origin.x), float(origin.y), float(origin.z)]


_MIN_WELL_RADIUS = 1e-3     # mm; the node refuses 0


def _fit_gravity_well(sdf, graph, nid, params):
    """Fit new well `nid`'s center and radius (those not in `params`) to the box of the field
    that feeds it, once, so its effect shows at once: the middle of the box's top (+Z) face and
    its longest side. (Half that side only just reaches a box's side faces, where the effect is
    nothing, and a flat top pulled along itself stays flat.) The node keeps its defaults when that field doesn't build."""
    from freecad.fields.core.graph.field_compiler import compile_branch
    from freecad.fields.core.graph.sdf_parts import part_context
    feeder = next(w["from_node"] for w in graph["wires"]
                  if w.get("to_node") == nid and w.get("to_socket") == "Field")
    field = compile_branch(graph, feeder, part_context(sdf)).field
    if field is None:
        return
    bb_min, bb_max = field.bounding_box()
    size = bb_max - bb_min
    fit = {"center": [(bb_min.x + bb_max.x) * 0.5, (bb_min.y + bb_max.y) * 0.5, bb_max.z],
           "radius": max(size.x, size.y, size.z, _MIN_WELL_RADIUS)}
    node = next(n for n in graph["nodes"] if n.get("id") == nid)
    node["params"].update({k: v for k, v in fit.items() if k not in (params or {})})


def _check_param_names(node_type, defaults, params):
    """Raise ValueError when `params` has a name that `node_type`'s defaults don't."""
    unknown = sorted(set(params or {}) - set(defaults))
    if unknown:
        raise ValueError(f"unknown {node_type} parameter(s) {unknown}; valid: {sorted(defaults)}")


def add_modifier_to_branch(sdf, node_id, node_type, params=None, finish=None) -> str:
    """Add a `node_type` modifier node on top of node `node_id`'s branch in the SDF part
    `sdf` (branch_graph.branch_stack, then insert_after): with Box -> Twist, Bend on the Box gives
    Box -> Twist -> Bend. Its params are the node type's defaults updated by `params`. One
    "Add <Type> Node" undo step holding one FieldGraphJson assignment, then touch; does not
    recompute. With a transaction already active the assignment joins it: no step of its own,
    and the caller commits or aborts it. Returns the new node's id.
    `finish(graph, new id)` edits the graph before it is assigned: a node that can't build alone
    (a Displace with nothing wired in) never reaches the part.

    Raises:
        ValueError: `sdf` is not an SDF part or has no readable graph; `node_type` is not
            a registered node type; or branch_stack / insert_after refuse (`node_id` missing,
            `root` or `out`, a stack that forks, a type with no Field input). Nothing is
            assigned and no transaction is left open when it raises.
    """
    from freecad.fields.core.graph.branch_graph import insert_after, branch_stack
    if not is_graph_object(sdf):
        raise ValueError(f"{getattr(sdf, 'Label', sdf)!r} is not an SDF part")
    graph = _graph_of(sdf)
    if graph is None:
        raise ValueError(f"{getattr(sdf, 'Label', sdf)!r} has no readable graph")
    cls = FIELD_NODE_REGISTRY.get(node_type)
    if cls is None:
        raise ValueError(f"unknown node type {node_type!r}")
    node_params = copy.deepcopy(cls().default_params)
    if node_type == "twist":
        node_params["pivot"] = _twist_pivot(sdf, graph, node_id)
    _check_param_names(node_type, node_params, params)
    node_params.update(params or {})
    top = branch_stack(graph, node_id)[-1]
    new, nid = insert_after(graph, top, {"type": node_type, "params": node_params})
    if node_type == "gravity_well":
        _fit_gravity_well(sdf, new, nid, params)
    if finish is not None:
        finish(new, nid)
    doc = sdf.Document
    owns = _open_unless_active(doc, f"Add {node_type.replace('_', ' ').capitalize()} Node")
    try:
        sdf.FieldGraphJson = json.dumps(new)
    except Exception:
        if owns:
            doc.abortTransaction()
        raise
    if owns:
        doc.commitTransaction()
    sdf.touch()
    return nid


def add_modifier_to_part(sdf, node_type, params=None, finish=None) -> str:
    """Add a `node_type` modifier at the top of SDF part `sdf`'s part stack, so it applies
    to every shape in the part. As add_modifier_to_branch otherwise: the
    type's defaults updated by `params`, one "Add <Type> Node" step holding one FieldGraphJson
    assignment (or joining an active transaction), then touch; no recompute. Returns the id.

    Raises:
        ValueError: as add_modifier_to_branch, or from branch_graph.add_part_modifier.
    """
    from freecad.fields.core.graph.branch_graph import add_part_modifier
    if not is_graph_object(sdf):
        raise ValueError(f"{getattr(sdf, 'Label', sdf)!r} is not an SDF part")
    graph = _graph_of(sdf)
    if graph is None:
        raise ValueError(f"{getattr(sdf, 'Label', sdf)!r} has no readable graph")
    cls = FIELD_NODE_REGISTRY.get(node_type)
    if cls is None:
        raise ValueError(f"unknown node type {node_type!r}")
    node_params = copy.deepcopy(cls().default_params)
    if node_type == "twist":
        node_params["pivot"] = _twist_pivot(sdf, graph, None)
    _check_param_names(node_type, node_params, params)
    node_params.update(params or {})
    new, nid = add_part_modifier(graph, {"type": node_type, "params": node_params})
    if node_type == "gravity_well":
        _fit_gravity_well(sdf, new, nid, params)
    if finish is not None:
        finish(new, nid)
    doc = sdf.Document
    owns = _open_unless_active(doc, f"Add {node_type.replace('_', ' ').capitalize()} Node")
    try:
        sdf.FieldGraphJson = json.dumps(new)
    except Exception:
        if owns:
            doc.abortTransaction()
        raise
    if owns:
        doc.commitTransaction()
    sdf.touch()
    return nid


def remove_modifier_node(obj, node_id):
    """Remove modifier node_id and restore original wiring to output."""
    graph = _graph_of(obj)
    if graph is None:
        return

    nodes = graph.get("nodes", [])
    wires = graph.get("wires", [])

    in_source = None
    out_target = None
    remaining_wires = []
    for w in wires:
        fn, tn = w.get("from_node"), w.get("to_node")
        if tn == node_id and w.get("to_socket") == "Field":
            in_source = (fn, w.get("from_socket", "Field"))
        elif fn == node_id and w.get("from_socket") == "Field":
            out_target = (tn, w.get("to_socket", "Field"))
        elif fn != node_id and tn != node_id:
            remaining_wires.append(w)

    if in_source and out_target:
        remaining_wires.append({
            "from_node": in_source[0],
            "from_socket": in_source[1],
            "to_node": out_target[0],
            "to_socket": out_target[1],
        })

    graph["nodes"] = [n for n in nodes if n.get("id") != node_id]
    graph["wires"] = remaining_wires
    obj.FieldGraphJson = json.dumps(graph)
    obj.touch()


class _ModifierNodeAdapterProxy:
    """Proxy delegate on ModifierNodeAdapter."""
    def __init__(self, adapter):
        self._adapter = adapter

    def get_sdf_field(self, o=None):
        """The field this modifier node outputs: the graph compiled with a temporary
        output wired from the node. Not the SDF's whole field: on the SDF part that is
        the root Union, and the tools read their modifier's own attributes off this field
        (Lattice's `deformed_grid`, Array's `strategy()`). None when the compile fails.
        Built in the node's param frame, so no branch carry (`carries={}`): the carry would
        wrap the branch's source, not this node, and the lattice grid would be in the part's
        coordinates while its tool treats it as param-frame. Compiled with the
        part's context, so expressions on the path resolve."""
        from freecad.fields.core.graph.sdf_parts import part_context
        graph = _graph_of(self._adapter._obj) or {}
        out_ids = {n.get("id") for n in graph.get("nodes", []) if n.get("type") == "field_output"}
        from freecad.fields.core.graph.field_compiler import compile_field_graph
        temp_graph = {
            "nodes": [n for n in graph.get("nodes", []) if n.get("id") not in out_ids] +
                     [{"id": "temp_out", "type": "field_output", "params": {}}],
            "wires": [w for w in graph.get("wires", []) if w.get("to_node") not in out_ids] +
                     [{"from_node": self._adapter._node_id, "from_socket": "Field",
                       "to_node": "temp_out", "to_socket": "Field"}],
        }
        return compile_field_graph(temp_graph, part_context(self._adapter._obj), carries={}).field

    def execute(self, o=None):
        return self._adapter._obj.Proxy.execute(self._adapter._obj)

    def _resolve_source_field(self, o=None):
        graph = _graph_of(self._adapter._obj) or {}
        nodes = graph.get("nodes", [])
        wires = graph.get("wires", [])
        in_wire = next((w for w in wires if w.get("to_node") == self._adapter._node_id and w.get("to_socket") == "Field"), None)
        if not in_wire:
            return None
        from freecad.fields.core.graph.field_compiler import compile_field_graph
        from freecad.fields.core.graph.sdf_parts import part_context
        temp_graph = {
            "nodes": [n for n in nodes if n.get("id") != self._adapter._node_id and n.get("type") != "field_output"] +
                     [{"id": "temp_out", "type": "field_output", "params": {}}],
            "wires": [w for w in wires if w.get("to_node") != self._adapter._node_id and w.get("from_node") != self._adapter._node_id] +
                     [{"from_node": in_wire["from_node"], "from_socket": in_wire.get("from_socket", "Field"),
                       "to_node": "temp_out", "to_socket": "Field"}],
        }
        res = compile_field_graph(temp_graph, part_context(self._adapter._obj), carries={})
        return res.field

    def _extent(self, field, axis):
        from freecad.fields.core.sdf.sdf.panel import measured_extent
        return measured_extent(field, axis)


class ModifierNodeAdapter:
    """Duck-typed document object adapter for a specific modifier node in an SDF graph object."""
    _is_node_adapter = True

    def __init__(self, obj, node_id):
        self._obj = obj
        self._node_id = node_id
        self._step = None
        self.Proxy = _ModifierNodeAdapterProxy(self)

    @property
    def Document(self):
        return self._obj.Document

    @property
    def Name(self):
        return self._obj.Name

    @property
    def Label(self):
        return self._obj.Label

    @property
    def ViewObject(self):
        return getattr(self._obj, "ViewObject", None)

    @property
    def ShapeType(self):
        return getattr(self._obj, "ShapeType", "sdf")

    def touch(self):
        self._obj.touch()

    def remove_node(self):
        remove_modifier_node(self._obj, self._node_id)

    def _get_node_and_graph(self):
        graph = _graph_of(self._obj) or {}
        for n in graph.get("nodes", []):
            if n.get("id") == self._node_id:
                return n, graph
        return None, graph

    # --- undo steps -----------------------------------------------------------------
    # One undo step covers everything between `begin_step` and the matching `end_step`
    # (a panel handler, or a whole slider drag). The transaction is opened on entry,
    # joining an active transaction via `_open_unless_active`, so a leading write
    # (e.g. addProperty) is inside the transaction. An entry with no write stays no
    # step (26.3 drops an empty transaction). A transaction somebody else opened
    # (the gizmo's) is joined, never owned.

    def begin_step(self, name=None):
        """Start (or nest into) an undo step; `name` defaults to "Edit <node id>"."""
        st = self._step
        if st is not None:
            st["depth"] += 1
            return
        doc = getattr(self._obj, "Document", None)
        opened = False
        step_name = name or f"Edit {self._node_id}"
        if doc is not None and hasattr(doc, "openTransaction"):
            opened = _open_unless_active(doc, step_name)
        self._step = {"name": step_name, "depth": 1, "opened": opened,
                      "start": getattr(self._obj, "FieldGraphJson", "")}

    def end_step(self, commit=True):
        """Leave one level; the outermost level commits (or aborts, when `commit` is
        False or the graph ended where the step began). No open step: does nothing."""
        st = self._step
        if st is None:
            return
        st["depth"] -= 1
        if st["depth"] > 0:
            return
        self._close_step(commit)

    def abort_step(self):
        """Close the open step whatever its depth, undoing what it recorded."""
        if self._step is not None:
            self._close_step(False)

    def _close_step(self, commit):
        st, self._step = self._step, None
        if not st["opened"]:
            return
        doc = getattr(self._obj, "Document", None)
        if doc is None:
            return
        if commit and getattr(self._obj, "FieldGraphJson", "") != st["start"]:
            doc.commitTransaction()
        else:
            doc.abortTransaction()

    @contextmanager
    def edit_step(self, name=None):
        """`with adapter.edit_step(): ...` -- every write inside is one undo step."""
        self.begin_step(name)
        try:
            yield self
        except BaseException:
            self.end_step(commit=False)
            raise
        self.end_step()

    def _write_step_name(self):
        """The step the shared write path opens: none while this adapter's own step is open
        (that step already opened or joined the transaction), else "Edit <node id>"."""
        return None if self._step is not None else f"Edit {self._node_id}"

    def _save_params(self, updater_fn):
        node, _graph = self._get_node_and_graph()
        if node is None:
            return
        # The one write path (api._write_node_params): keeps a driven key's stored number,
        # skips an equal write, joins an open step, touches.
        from freecad.fields.api import _write_node_params
        _write_node_params(self._obj, self._node_id, updater_fn, step=self._write_step_name())

    def expression(self, key):
        """The expression text driving param `key`, or None."""
        node, _ = self._get_node_and_graph()
        if node is None:
            return None
        return expressions_of(node.get("params", {})).get(key)

    def set_expression(self, key, text) -> float:
        """Drive `key` by `text` (leading "=" allowed); returns its value. Evaluated against the
        part first; raises ExpressionError and writes nothing when it fails. One undo step."""
        value = evaluate_expression(text, self._obj)
        node, _ = self._get_node_and_graph()
        if node is not None:
            try:   # a key that names nothing (a path with no entry, a size the points can't take)
                with_key_value(node.get("type"), node.get("params", {}), key, value)
            except KeyError as e:
                raise ExpressionError(f"{key}: names no parameter of this node") from e
        def upd(params):
            _replace_in_place(params, with_expression(params, key, text))
        self._save_params(upd)
        return value

    def resolved(self, key) -> float:
        """The value param `key` has now, expressions evaluated (the stored value when one
        fails, as `__getattr__` does). Raises KeyError when `key` names nothing."""
        node, _ = self._get_node_and_graph()
        if node is None:
            raise KeyError(key)
        ntype = node.get("type", "")
        params = node.get("params", {})
        try:
            params = resolve_params(ntype, params, self._obj)
        except ExpressionError as e:
            fld_logger.debug(f"modifier_access: node {self._node_id} expression failed, showing the stored values: {e}")
        return key_value(ntype, params, key)

    def clear_expression(self, key, value):
        """Stop driving `key` and store `value` as its number, as one undo step."""
        node, _ = self._get_node_and_graph()
        ntype = node.get("type") if node is not None else None

        def upd(params):
            # with_key_value knows size, path and placement keys (a size lives in `points`).
            _replace_in_place(
                params, with_key_value(ntype, with_expression(params, key, ""), key, value))
        self._save_params(upd)

    def param_transform(self):
        """The world TransformValue this node's params are in (primitive_access.param_transform):
        the frame its own `placement` param is relative to, and the scale its points and lengths
        carry. The part's Placement, scale 1, when the graph can't say."""
        from freecad.fields.core.graph.geometry_values import TransformValue
        from freecad.fields.core.graph.primitive_access import param_transform
        try:
            frame = param_transform(self._obj, self._node_id)
        except Exception as e:
            fld_logger.debug(f"modifier_access: node {self._node_id} has a bad primitive placement, using the part's frame: {e}")
            frame = None
        return frame if frame is not None else TransformValue.of(FreeCAD.Placement(self._obj.Placement))

    def _world_placement(self, param):
        """The node's `placement` param `param` (or None for none) as a world Placement, mapped
        out of the param frame (its base scaled); the frame's placement alone when there is no
        usable param."""
        frame = self.param_transform()
        if param:
            try:
                return frame.world_placement(placement_from_param(param))
            except Exception as e:
                fld_logger.debug(f"modifier_access: node {self._node_id} has a bad placement, using its frame: {e}")
        return frame.rigid_placement()

    def _placement_param(self, world):
        """The `placement` param that makes the node sit at the world Placement `world`."""
        return placement_to_param(self.param_transform().local_placement(world))

    @property
    def Placement(self):
        node, _ = self._get_node_and_graph()
        param = node.get("params", {}).get("placement") if node else None
        return self._world_placement(param)

    @Placement.setter
    def Placement(self, val):
        try:
            param = self._placement_param(val)
        except ValueError as e:     # the frame has an uneven scale
            fld_logger.warn(f"modifier_access: node {self._node_id}: placement not changed: {e}")
            return
        def upd(params):
            params["placement"] = param
        self._save_params(upd)

    @property
    def PropertiesList(self):
        node, _ = self._get_node_and_graph()
        ntype = node.get("type", "") if node else ""
        props = ["Placement", "ShapeType"]
        if ntype == "twist":
            props.extend(["Axis", "AnglePerUnit", "Pivot"])
        elif ntype == "bend":
            props.extend(["Axis", "BendAngle", "BendOrigin"])
        elif ntype == "gravity_well":
            props.extend(["Center", "Radius", "Strength"])
        elif ntype == "lattice":
            props.extend(["Resolution", "Displacements", "LatticeOrigin", "LatticeExtent", "LatticePlacement", "HasLatticeBounds"])
        elif ntype == "array":
            props.extend(["Mode", "CountX", "CountY", "CountZ", "SpacingX", "SpacingY", "SpacingZ",
                          "StepCount", "StepX", "StepY", "StepZ", "StepAxis", "StepAngle",
                          "StepCenterX", "StepCenterY", "StepCenterZ", "StepScale",
                          "AngleFormula", "RadiusFormula", "RiseFormula", "ScaleFormula",
                          "SkipIndices", "OverlapMode"])
        elif ntype == "panel":
            props.extend(["Axis", "Thickness", "Count", "Spacing", "LayoutLock"])
        return props

    def __getattr__(self, name):
        node, _ = self._get_node_and_graph()
        if node is None:
            return getattr(self._obj, name)
        ntype = node.get("type", "")
        params = node.get("params", {})
        try:
            params = resolve_params(ntype, params, self._obj)
        except ExpressionError as e:
            fld_logger.debug(f"modifier_access: node {self._node_id} expression failed, showing the stored values: {e}")

        # Twist
        if ntype == "twist":
            if name == "Axis":
                return params.get("axis", "Z")
            if name == "AnglePerUnit":
                return float(params.get("angle_per_unit", 1.0))
            if name == "Pivot":
                return FreeCAD.Vector(*[float(c) for c in params.get("pivot", [0.0, 0.0, 0.0])])

        # Bend
        elif ntype == "bend":
            if name == "Axis":
                return params.get("axis", "Z")
            if name == "BendAngle":
                return float(params.get("bend_angle", 45.0))
            if name == "BendOrigin":
                return float(params.get("bend_origin", 0.0))

        # Gravity Well
        elif ntype == "gravity_well":
            if name == "Center":
                return FreeCAD.Vector(*[float(c) for c in params.get("center", [0.0, 0.0, 0.0])])
            if name == "Radius":
                return float(params.get("radius", 50.0))
            if name == "Strength":
                return float(params.get("strength", 0.5))

        # Lattice
        elif ntype == "lattice":
            if name == "Resolution":
                return int(params.get("resolution", 2))
            if name == "Displacements":
                disp = params.get("displacements") or []
                return [FreeCAD.Vector(float(d[0]), float(d[1]), float(d[2])) for d in disp]
            if name == "LatticeOrigin":
                orig = params.get("origin")
                return FreeCAD.Vector(*orig) if orig else FreeCAD.Vector(0, 0, 0)
            if name == "LatticeExtent":
                ext = params.get("extent")
                return FreeCAD.Vector(*ext) if ext else FreeCAD.Vector(1, 1, 1)
            if name == "LatticePlacement":
                return self._world_placement(params.get("placement"))
            if name == "HasLatticeBounds":
                return bool(params.get("origin") and params.get("extent"))

        # Array
        elif ntype == "array":
            counts = params.get("counts", [2, 1, 1])
            spacing = params.get("spacing", [20.0, 20.0, 20.0])
            step_off = params.get("step_offset", [0.0, 0.0, 0.0])
            step_ctr = params.get("step_center", [0.0, 0.0, 0.0])
            if name == "Mode":
                return params.get("mode", "Grid")
            if name == "CountX":
                return int(counts[0])
            if name == "CountY":
                return int(counts[1])
            if name == "CountZ":
                return int(counts[2])
            if name == "SpacingX":
                return float(spacing[0])
            if name == "SpacingY":
                return float(spacing[1])
            if name == "SpacingZ":
                return float(spacing[2])
            if name == "StepCount":
                return int(params.get("step_count", 6))
            if name == "StepX":
                return float(step_off[0])
            if name == "StepY":
                return float(step_off[1])
            if name == "StepZ":
                return float(step_off[2])
            if name == "StepAxis":
                return params.get("step_axis", "Z")
            if name == "StepAngle":
                return float(params.get("step_angle", 60.0))
            if name == "StepCenterX":
                return float(step_ctr[0])
            if name == "StepCenterY":
                return float(step_ctr[1])
            if name == "StepCenterZ":
                return float(step_ctr[2])
            if name == "StepScale":
                return float(params.get("step_scale", 1.0))
            if name == "AngleFormula":
                return params.get("angle_formula", "")
            if name == "RadiusFormula":
                return params.get("radius_formula", "")
            if name == "RiseFormula":
                return params.get("rise_formula", "")
            if name == "ScaleFormula":
                return params.get("scale_formula", "")
            if name == "SkipIndices":
                return list(params.get("skipped", []))
            if name == "OverlapMode":
                return params.get("overlap_mode", "Auto")

        # Panel
        elif ntype == "panel":
            if name == "Axis":
                return params.get("axis", "Z")
            if name == "Thickness":
                return float(params.get("thickness", 19.0))
            if name == "Count":
                return int(params.get("count", 6))
            if name == "Spacing":
                return float(params.get("spacing", 19.0))
            if name == "LayoutLock":
                return params.get("layout_lock", "Spacing")

        # Heightmap
        elif ntype == "heightmap":
            if name == "ImagePath":
                return str(params.get("image_path", ""))
            if name == "Amplitude":
                return float(params.get("amplitude", 5.0))
            if name == "SizeX":
                return float(params.get("size_x", 100.0))
            if name == "SizeY":
                return float(params.get("size_y", 100.0))
            if name == "FacingCutoff":
                return float(params.get("facing_cutoff", 0.0))
            if name == "Tile":
                return bool(params.get("tile", True))
            if name == "AmplitudeMin":
                return float(params.get("amplitude_min", 0.0))
            if name == "AmplitudeMax":
                return float(params.get("amplitude_max", 50.0))
            if name == "SizeMin":
                return float(params.get("size_min", 1.0))
            if name == "SizeMax":
                return float(params.get("size_max", 500.0))
            dir_v = params.get("direction", [0.0, 0.0, 1.0])
            if name == "DirectionX":
                return float(dir_v[0])
            if name == "DirectionY":
                return float(dir_v[1])
            if name == "DirectionZ":
                return float(dir_v[2])
            orig_v = params.get("origin", [0.0, 0.0, 0.0])
            if name == "OriginX":
                return float(orig_v[0])
            if name == "OriginY":
                return float(orig_v[1])
            if name == "OriginZ":
                return float(orig_v[2])

        return getattr(self._obj, name)

    def __setattr__(self, name, value):
        if name in ("_obj", "_node_id", "Proxy", "_step"):
            super().__setattr__(name, value)
            return

        node, _ = self._get_node_and_graph()
        if node is None:
            setattr(self._obj, name, value)
            return

        if name == "Placement":
            ModifierNodeAdapter.Placement.fset(self, value)
            return

        ntype = node.get("type", "")

        # Twist
        if ntype == "twist":
            if name == "Axis":
                self._save_params(lambda p: p.update(axis=str(value)))
                return
            if name == "AnglePerUnit":
                self._save_params(lambda p: p.update(angle_per_unit=float(value)))
                return
            if name == "Pivot":
                self._save_params(lambda p: p.update(pivot=[float(value.x), float(value.y), float(value.z)]))
                return

        # Bend
        elif ntype == "bend":
            if name == "Axis":
                self._save_params(lambda p: p.update(axis=str(value)))
                return
            if name == "BendAngle":
                self._save_params(lambda p: p.update(bend_angle=float(value)))
                return
            if name == "BendOrigin":
                self._save_params(lambda p: p.update(bend_origin=float(value)))
                return

        # Gravity Well: a value outside what the node takes is clamped, not refused
        elif ntype == "gravity_well":
            if name == "Center":
                self._save_params(lambda p: p.update(center=[float(value.x), float(value.y), float(value.z)]))
                return
            if name == "Radius":
                self._save_params(lambda p: p.update(radius=max(float(value), _MIN_WELL_RADIUS)))
                return
            if name == "Strength":
                self._save_params(lambda p: p.update(strength=min(1.0, max(-1.0, float(value)))))
                return

        # Lattice
        elif ntype == "lattice":
            if name == "Resolution":
                self._save_params(lambda p: p.update(resolution=int(value)))
                return
            if name == "Displacements":
                disp = [[float(v.x), float(v.y), float(v.z)] for v in value]
                self._save_params(lambda p: p.update(displacements=disp))
                return
            if name == "LatticeOrigin":
                self._save_params(lambda p: p.update(origin=[float(value.x), float(value.y), float(value.z)]))
                return
            if name == "LatticeExtent":
                self._save_params(lambda p: p.update(extent=[float(value.x), float(value.y), float(value.z)]))
                return
            if name == "LatticePlacement":
                param = self._placement_param(value)
                self._save_params(lambda p: p.update(placement=param))
                return
            if name == "HasLatticeBounds":
                return

        # Array
        elif ntype == "array":
            if name == "Mode":
                self._save_params(lambda p: p.update(mode=str(value)))
                return
            if name == "CountX":
                def upd(p):
                    c = list(p.get("counts", [2, 1, 1]))
                    c[0] = int(value)
                    p["counts"] = c
                self._save_params(upd)
                return
            if name == "CountY":
                def upd(p):
                    c = list(p.get("counts", [2, 1, 1]))
                    c[1] = int(value)
                    p["counts"] = c
                self._save_params(upd)
                return
            if name == "CountZ":
                def upd(p):
                    c = list(p.get("counts", [2, 1, 1]))
                    c[2] = int(value)
                    p["counts"] = c
                self._save_params(upd)
                return
            if name == "SpacingX":
                def upd(p):
                    s = list(p.get("spacing", [20.0, 20.0, 20.0]))
                    s[0] = float(value)
                    p["spacing"] = s
                self._save_params(upd)
                return
            if name == "SpacingY":
                def upd(p):
                    s = list(p.get("spacing", [20.0, 20.0, 20.0]))
                    s[1] = float(value)
                    p["spacing"] = s
                self._save_params(upd)
                return
            if name == "SpacingZ":
                def upd(p):
                    s = list(p.get("spacing", [20.0, 20.0, 20.0]))
                    s[2] = float(value)
                    p["spacing"] = s
                self._save_params(upd)
                return
            if name == "StepCount":
                self._save_params(lambda p: p.update(step_count=int(value)))
                return
            if name == "StepX":
                def upd(p):
                    off = list(p.get("step_offset", [0.0, 0.0, 0.0]))
                    off[0] = float(value)
                    p["step_offset"] = off
                self._save_params(upd)
                return
            if name == "StepY":
                def upd(p):
                    off = list(p.get("step_offset", [0.0, 0.0, 0.0]))
                    off[1] = float(value)
                    p["step_offset"] = off
                self._save_params(upd)
                return
            if name == "StepZ":
                def upd(p):
                    off = list(p.get("step_offset", [0.0, 0.0, 0.0]))
                    off[2] = float(value)
                    p["step_offset"] = off
                self._save_params(upd)
                return
            if name == "StepAxis":
                self._save_params(lambda p: p.update(step_axis=str(value)))
                return
            if name == "StepAngle":
                self._save_params(lambda p: p.update(step_angle=float(value)))
                return
            if name == "StepCenterX":
                def upd(p):
                    ctr = list(p.get("step_center", [0.0, 0.0, 0.0]))
                    ctr[0] = float(value)
                    p["step_center"] = ctr
                self._save_params(upd)
                return
            if name == "StepCenterY":
                def upd(p):
                    ctr = list(p.get("step_center", [0.0, 0.0, 0.0]))
                    ctr[1] = float(value)
                    p["step_center"] = ctr
                self._save_params(upd)
                return
            if name == "StepCenterZ":
                def upd(p):
                    ctr = list(p.get("step_center", [0.0, 0.0, 0.0]))
                    ctr[2] = float(value)
                    p["step_center"] = ctr
                self._save_params(upd)
                return
            if name == "StepScale":
                self._save_params(lambda p: p.update(step_scale=float(value)))
                return
            if name == "AngleFormula":
                self._save_params(lambda p: p.update(angle_formula=str(value)))
                return
            if name == "RadiusFormula":
                self._save_params(lambda p: p.update(radius_formula=str(value)))
                return
            if name == "RiseFormula":
                self._save_params(lambda p: p.update(rise_formula=str(value)))
                return
            if name == "ScaleFormula":
                self._save_params(lambda p: p.update(scale_formula=str(value)))
                return
            if name == "SkipIndices":
                self._save_params(lambda p: p.update(skipped=list(value)))
                return
            if name == "OverlapMode":
                self._save_params(lambda p: p.update(overlap_mode=str(value)))
                return

        # Panel
        elif ntype == "panel":
            if name == "Axis":
                self._save_params(lambda p: p.update(axis=str(value)))
                return
            if name == "Thickness":
                self._save_params(lambda p: p.update(thickness=float(value)))
                return
            if name == "Count":
                self._save_params(lambda p: p.update(count=int(value)))
                return
            if name == "Spacing":
                self._save_params(lambda p: p.update(spacing=float(value)))
                return
            if name == "LayoutLock":
                self._save_params(lambda p: p.update(layout_lock=str(value)))
                return

        # Heightmap
        elif ntype == "heightmap":
            if name == "ImagePath":
                self._save_params(lambda p: p.update(image_path=str(value)))
                return
            if name == "Amplitude":
                self._save_params(lambda p: p.update(amplitude=float(value)))
                return
            if name == "SizeX":
                self._save_params(lambda p: p.update(size_x=float(value)))
                return
            if name == "SizeY":
                self._save_params(lambda p: p.update(size_y=float(value)))
                return
            if name == "FacingCutoff":
                self._save_params(lambda p: p.update(facing_cutoff=float(value)))
                return
            if name == "Tile":
                self._save_params(lambda p: p.update(tile=bool(value)))
                return
            if name == "AmplitudeMin":
                self._save_params(lambda p: p.update(amplitude_min=float(value)))
                return
            if name == "AmplitudeMax":
                self._save_params(lambda p: p.update(amplitude_max=float(value)))
                return
            if name == "SizeMin":
                self._save_params(lambda p: p.update(size_min=float(value)))
                return
            if name == "SizeMax":
                self._save_params(lambda p: p.update(size_max=float(value)))
                return
            if name == "DirectionX":
                def upd(p):
                    d = list(p.get("direction", [0.0, 0.0, 1.0]))
                    d[0] = float(value)
                    p["direction"] = d
                self._save_params(upd)
                return
            if name == "DirectionY":
                def upd(p):
                    d = list(p.get("direction", [0.0, 0.0, 1.0]))
                    d[1] = float(value)
                    p["direction"] = d
                self._save_params(upd)
                return
            if name == "DirectionZ":
                def upd(p):
                    d = list(p.get("direction", [0.0, 0.0, 1.0]))
                    d[2] = float(value)
                    p["direction"] = d
                self._save_params(upd)
                return
            if name == "OriginX":
                def upd(p):
                    o = list(p.get("origin", [0.0, 0.0, 0.0]))
                    o[0] = float(value)
                    p["origin"] = o
                self._save_params(upd)
                return
            if name == "OriginY":
                def upd(p):
                    o = list(p.get("origin", [0.0, 0.0, 0.0]))
                    o[1] = float(value)
                    p["origin"] = o
                self._save_params(upd)
                return
            if name == "OriginZ":
                def upd(p):
                    o = list(p.get("origin", [0.0, 0.0, 0.0]))
                    o[2] = float(value)
                    p["origin"] = o
                self._save_params(upd)
                return

        setattr(self._obj, name, value)
