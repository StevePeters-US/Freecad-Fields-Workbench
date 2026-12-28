# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.noise_access

The Noise tool's view of a graph: a Displace node and the Noise 2D / Noise 3D node that feeds it
(`Noise -> Displace`). Pure graph helpers (`noise_pair`, `displace_of_noise`,
`visible_noise_params`), the creation function (`add_noise_displace`) and the adapter the tool
edits through (`NoiseDisplaceAdapter`).

The Displace node is the one the Noise command inserts on the branch; the noise node hangs off it
by a Value (or, when it slides sideways, a Vector) wire and is in no branch's stack. A Displace
whose Value comes from anything else (a Clamp, a hand-wired Voronoi node) has no noise pair, and
the tool then shows only the Displace section.
"""
import copy
import json

import FreeCAD

from freecad.fields.core.graph.field_node import FIELD_NODE_REGISTRY
from freecad.fields.core.graph.modifier_access import (
    ModifierNodeAdapter, _graph_of, _open_unless_active, add_modifier_to_branch,
    add_modifier_to_part)
from freecad.fields.core.graph.param_expressions import ExpressionError, keep_driven, resolve_params

#: The two noise node types, indexed by `dims - 2`.
NOISE_NODE_TYPES = ("noise_2d_field", "noise_3d_field")

_VALUE_SOCKETS = ("Value", "Vector")

# Property names the gizmo reads and writes on the adapter, and the noise-node param each is a
# component of: (param key, index into its list; None for a plain number).
_FRAME_NAMES = {
    "OriginX": ("center", 0), "OriginY": ("center", 1), "OriginZ": ("center", 2),
    "DirectionX": ("direction", 0), "DirectionY": ("direction", 1), "DirectionZ": ("direction", 2),
    "Roll": ("roll", None),
}


def _find(graph, node_id):
    """The node dict `node_id` of `graph`, or None."""
    for n in graph.get("nodes", []):
        if isinstance(n, dict) and n.get("id") == node_id:
            return n
    return None


def _value_wires(graph, displace_id):
    """The wires into `displace_id`'s Value or Vector socket."""
    return [w for w in graph.get("wires", [])
            if w.get("to_node") == displace_id and w.get("to_socket") in _VALUE_SOCKETS]


def noise_pair(graph, displace_id):
    """The id of the noise node that feeds Displace `displace_id` and nothing else does: every
    wire into its Value / Vector sockets leaves one Noise 2D / Noise 3D node, through the output
    of the same name. None when nothing is wired, a wire comes from another kind of node (a
    Clamp), or two nodes feed it."""
    wires = _value_wires(graph, displace_id)
    sources = {w.get("from_node") for w in wires}
    if len(sources) != 1 or any(w.get("from_socket") != w.get("to_socket") for w in wires):
        return None
    node = _find(graph, next(iter(sources)))
    return node["id"] if node is not None and node.get("type") in NOISE_NODE_TYPES else None


def displace_of_noise(graph, noise_id):
    """The id of the Displace node noise node `noise_id` feeds, when it feeds exactly one
    Displace and that Displace has no other source (`noise_pair` agrees); else None."""
    node = _find(graph, noise_id)
    if node is None or node.get("type") not in NOISE_NODE_TYPES:
        return None
    targets = {w.get("to_node") for w in graph.get("wires", [])
               if w.get("from_node") == noise_id and w.get("to_socket") in _VALUE_SOCKETS}
    if len(targets) != 1:
        return None
    target = next(iter(targets))
    tnode = _find(graph, target)
    if tnode is None or tnode.get("type") != "displace" or noise_pair(graph, target) != noise_id:
        return None
    return target


def visible_noise_params(noise_type, mode=None):
    """The noise params the panel shows for `noise_type` (and its `mode`, a name or None).

    `metric` and `randomness` are Voronoi's; `exponent` is `metric`'s extra, shown by the panel only
    while the metric is Minkowski; `offset` and `gain` belong to the multifractals; `detail`,
    `lacunarity` and (apart from Smooth F1, where it is the smoothness) `roughness` to the kernels
    that sum octaves. `distortion` is every type's; `mode` is a type that has modes."""
    shown = {"distortion"}
    voronoi = noise_type == "Voronoi"
    if noise_type in ("Voronoi", "Wave"):
        shown.add("mode")
    if voronoi:
        shown |= {"metric", "randomness"}
        if mode == "Smooth F1":
            shown.add("roughness")
    else:
        shown |= {"detail", "roughness", "lacunarity"}
    if noise_type in ("Ridged", "Hybrid", "Hetero"):
        shown |= {"offset", "gain"}
    return shown


def _check_noise_params(dims, params):
    """Raise ValueError unless `dims` is 2 or 3 and `params` (a noise node's params) name only
    params the node has, with a known `noise_type` and a `mode` valid for it. Writes nothing."""
    from freecad.fields.core.sdf.sdf.noise_kernels import NOISE_MODES, NOISE_TYPES
    if dims not in (2, 3):
        raise ValueError(f"dims must be 2 or 3, got {dims!r}")
    ntype = NOISE_NODE_TYPES[dims - 2]
    defaults = FIELD_NODE_REGISTRY[ntype]().default_params
    unknown = set(params) - set(defaults)
    if unknown:
        raise ValueError(f"unknown noise param(s) {sorted(unknown)}")
    noise_type = params.get("noise_type", defaults.get("noise_type"))
    if noise_type not in NOISE_TYPES:
        raise ValueError(f"unknown noise_type {noise_type!r}; expected one of {tuple(NOISE_TYPES)}")
    mode = params.get("mode")
    if mode not in (None, "") and mode not in NOISE_MODES[noise_type]:
        raise ValueError(f"unknown mode {mode!r} for {noise_type}; expected one of {NOISE_MODES[noise_type]}")


def add_noise_displace(sdf, node_id=None, dims=3, noise=None, displace=None):
    """Add a Displace on top of node `node_id`'s branch of SDF part `sdf` (the whole part when
    `node_id` is None) and a Noise 2D / 3D node wired to its Value socket, as one "Add Noise" undo
    step (joining a transaction already active). `noise` and `displace` update the two nodes'
    default params. Returns the Displace node's id. Does not recompute.

    Raises:
        ValueError: as add_modifier_to_branch, or `noise` fails `_check_noise_params`; nothing is
            written and no transaction is left open.
    """
    from freecad.fields.core.graph.branch_graph import new_node_id
    _check_noise_params(dims, noise or {})
    doc = sdf.Document

    def wire_noise(graph, displace_id):
        ntype = NOISE_NODE_TYPES[dims - 2]
        noise_id = new_node_id(graph, ntype)
        params = copy.deepcopy(FIELD_NODE_REGISTRY[ntype]().default_params)
        params.update(noise or {})
        graph["nodes"].append({"id": noise_id, "type": ntype, "params": params})
        graph["wires"].append({"from_node": noise_id, "from_socket": "Value",
                               "to_node": displace_id, "to_socket": "Value"})

    owns = _open_unless_active(doc, "Add Noise")
    try:
        if node_id is None:
            displace_id = add_modifier_to_part(sdf, "displace", displace, finish=wire_noise)
        else:
            displace_id = add_modifier_to_branch(sdf, node_id, "displace", displace, finish=wire_noise)
    except BaseException:
        if owns:
            doc.abortTransaction()
        raise
    if owns:
        doc.commitTransaction()
    sdf.touch()
    return displace_id


def _append_value_node(sdf, ntype, params, undo_name, source=None, to_socket=None):
    """Append a free-standing `ntype` node to SDF part `sdf`'s graph, params over the type's
    defaults, as one `undo_name` step (joining an active transaction). `source` is a
    `(node_id, socket)` wired into the new node's `to_socket` (default: the socket of the same
    name). Returns the new id.
    Does not recompute.

    Raises:
        ValueError: `sdf` is not an SDF part, or `source` names no node (nothing written)."""
    from freecad.fields.core.graph.branch_graph import new_node_id
    graph = _graph_of(sdf)
    if graph is None:
        raise ValueError(f"{getattr(sdf, 'Label', sdf)!r} is not an SDF part")
    if source is not None and _find(graph, source[0]) is None:
        raise ValueError(f"node {source[0]!r} is not in the part's graph")
    merged = copy.deepcopy(FIELD_NODE_REGISTRY[ntype]().default_params)
    merged.update(params)
    node_id = new_node_id(graph, ntype)
    doc = sdf.Document
    owns = _open_unless_active(doc, undo_name)
    try:
        graph["nodes"].append({"id": node_id, "type": ntype, "params": merged})
        if source is not None:
            graph["wires"].append({"from_node": source[0], "from_socket": source[1],
                                   "to_node": node_id, "to_socket": to_socket or source[1]})
        sdf.FieldGraphJson = json.dumps(graph)
    except BaseException:
        if owns:
            doc.abortTransaction()
        raise
    if owns:
        doc.commitTransaction()
    sdf.touch()
    return node_id


def add_random_per_copy_node(sdf, **params):
    """Add a Random per Copy node (`variants`, `seed`, `min`, `max`) to SDF part `sdf` as one
    "Add Random per Copy" step. Returns its id. Does not recompute.

    Raises:
        ValueError: a param name is unknown, or `sdf` is not an SDF part. Nothing is written."""
    unknown = set(params) - set(FIELD_NODE_REGISTRY["random_per_copy"]().default_params)
    if unknown:
        raise ValueError(f"unknown Random per Copy param(s) {sorted(unknown)}")
    return _append_value_node(sdf, "random_per_copy", params, "Add Random per Copy")


def add_noise_node(sdf, dims=3, noise_type="Perlin", shift=None, **params):
    """Add a Noise 2D (`dims=2`) or Noise 3D (`dims=3`) node to SDF part `sdf`, with nothing
    wired out of it, as one "Add Noise" step. `shift` is the id of a Random per Copy node whose
    Vector goes into the noise's Shift. `noise_type` and `mode` are checked against
    the kernel library; other `params` are the node's params (`scale`, `amplitude`, `seed`,
    `center`, `direction`, ...). Returns the node id. Does not recompute.

    Raises:
        ValueError: `dims` is not 2 or 3, `noise_type` or `mode` is unknown, a param name is not
            one the node has, or `sdf` is not an SDF part. Nothing is written."""
    _check_noise_params(dims, {"noise_type": noise_type, **params})
    ntype = NOISE_NODE_TYPES[dims - 2]
    return _append_value_node(sdf, ntype, {"noise_type": noise_type, **params}, "Add Noise",
                              source=None if shift is None else (shift, "Vector"),
                              to_socket="Shift")


def add_clamp_node(sdf, value_node, min=-1.0, max=1.0, smooth=0.0, socket="Value"):
    """Add a Clamp node to `sdf`, fed by `value_node`'s `socket` output ("Value" or "Vector"),
    as one "Add Clamp" step. Returns the Clamp's id. Does not recompute; the limits are checked
    when the graph builds.

    Raises:
        ValueError: `socket` is not Value or Vector, `value_node` is not in the graph, or `sdf`
            is not an SDF part. Nothing is written."""
    if socket not in _VALUE_SOCKETS:
        raise ValueError(f"socket must be one of {_VALUE_SOCKETS}, got {socket!r}")
    return _append_value_node(sdf, "clamp", {"min": min, "max": max, "smooth": smooth},
                              "Add Clamp", source=(value_node, socket))


def add_color_ramp_node(sdf, node_id, value, stops, shift=(), **params):
    """Add a Color Ramp on top of node `node_id`'s branch of `sdf`, with node `value`'s Value
    wired in and each node id of `shift` wired into its Shift, as one "Add Color Ramp" step.
    `params` are its `min` and `max`. Returns its id. Does not recompute.

    Raises:
        ValueError: bad `stops`, a node is not in the graph, a param name is unknown, or as
            add_modifier_to_branch. Nothing is written."""
    from freecad.fields.core.sdf.sdf.color_ramp import check_stops
    params = {**params, "stops": [[pos, list(rgb)] for pos, rgb in check_stops(stops)]}
    graph = _graph_of(sdf)
    if graph is None:
        raise ValueError(f"{getattr(sdf, 'Label', sdf)!r} is not an SDF part")
    sources = [(value, "Value")] + [(s, "Shift") for s in shift]
    for src, _socket in sources:
        if _find(graph, src) is None:
            raise ValueError(f"node {src!r} is not in the part's graph")
    doc = sdf.Document
    owns = _open_unless_active(doc, "Add Color Ramp")
    try:
        ramp_id = add_modifier_to_branch(sdf, node_id, "color_ramp", params)
        graph = _graph_of(sdf)
        for src, socket in sources:
            graph["wires"].append({"from_node": src, "from_socket": "Value",
                                   "to_node": ramp_id, "to_socket": socket})
        sdf.FieldGraphJson = json.dumps(graph)
    except BaseException:
        if owns:
            doc.abortTransaction()
        raise
    if owns:
        doc.commitTransaction()
    sdf.touch()
    return ramp_id


def add_displace_node(sdf, node_id=None, value=None, vector=None, **params):
    """Add a Displace on top of node `node_id`'s branch of `sdf` (the whole part when None),
    with `value` (a noise or Clamp node id) wired into its Value socket and/or `vector` into its
    Vector socket, as one "Add Displace" step. `params` are Displace's (`strength`,
    `combine_mode`, `smooth_k`, `threshold`). Returns the Displace's id. Does not recompute.

    Raises:
        ValueError: neither `value` nor `vector` is given, one is not in the graph, a param name is
            unknown, or as add_modifier_to_branch. Nothing is written."""
    if value is None and vector is None:
        raise ValueError("wire a value or a vector into Displace")
    unknown = set(params) - set(FIELD_NODE_REGISTRY["displace"]().default_params)
    if unknown:
        raise ValueError(f"unknown displace param(s) {sorted(unknown)}")
    graph = _graph_of(sdf)
    if graph is None:
        raise ValueError(f"{getattr(sdf, 'Label', sdf)!r} is not an SDF part")
    for src in (value, vector):
        if src is not None and _find(graph, src) is None:
            raise ValueError(f"node {src!r} is not in the part's graph")
    doc = sdf.Document

    def wire_sources(graph, displace_id):
        for src, socket in ((value, "Value"), (vector, "Vector")):
            if src is not None:
                graph["wires"].append({"from_node": src, "from_socket": socket,
                                       "to_node": displace_id, "to_socket": socket})

    owns = _open_unless_active(doc, "Add Displace")
    try:
        if node_id is None:
            displace_id = add_modifier_to_part(sdf, "displace", params, finish=wire_sources)
        else:
            displace_id = add_modifier_to_branch(sdf, node_id, "displace", params, finish=wire_sources)
    except BaseException:
        if owns:
            doc.abortTransaction()
        raise
    if owns:
        doc.commitTransaction()
    sdf.touch()
    return displace_id


class NoiseDisplaceAdapter(ModifierNodeAdapter):
    """The adapter of a Displace node, plus the noise node that feeds it (the Noise tool's target).

    Reads and writes go through `noise_values` / `displace_values` / `apply`: each `apply` is one
    FieldGraphJson assignment. The frame the gizmo moves is the noise node's, through the
    properties `OriginX/Y/Z` (its `center`), `DirectionX/Y/Z` and `Roll`.
    `noise_id` is None when the Displace has no noise pair; the noise parts then do nothing."""

    @property
    def noise_id(self):
        return noise_pair(_graph_of(self._obj) or {}, self._node_id)

    def _resolved(self, node):
        """`node`'s params over its type's defaults, expressions evaluated (stored values when one fails)."""
        ntype = node.get("type", "")
        params = node.get("params", {})
        try:
            params = resolve_params(ntype, params, self._obj)
        except ExpressionError as e:
            from freecad.fields.core import fld_logger
            fld_logger.warn(f"Noise: {ntype} parameter expression failed, using stored values: {e}")
        return {**copy.deepcopy(FIELD_NODE_REGISTRY[ntype]().default_params), **params}

    def noise_values(self):
        """The noise node's params (defaults filled in) plus `dims` (2 or 3) and `slide` (the
        Vector output is wired); None when there is no noise pair."""
        graph = _graph_of(self._obj) or {}
        nid = noise_pair(graph, self._node_id)
        node = _find(graph, nid) if nid else None
        if node is None:
            return None
        vals = self._resolved(node)
        vals["dims"] = 2 if node["type"] == "noise_2d_field" else 3
        vals["slide"] = any(w.get("to_socket") == "Vector" for w in _value_wires(graph, self._node_id))
        return vals

    def displace_values(self):
        """The Displace node's params, defaults filled in."""
        node, _ = self._get_node_and_graph()
        return self._resolved(node)

    def apply(self, noise=None, displace=None, dims=None, slide=None):
        """Write params in one graph assignment: `noise` and `displace` update the two nodes'
        params; `dims` (2 or 3) swaps the noise node's type in place, keeping its params; `slide`
        (True: Vector, False: Value) rewires which output feeds the Displace. A key a param
        expression or wire drives keeps its stored value. The noise parts are skipped when there
        is no noise pair."""
        from freecad.fields.core.graph.branch_graph import wired_param_keys

        def merge(graph, node, updates):
            params = node.setdefault("params", {})
            before = copy.deepcopy(params)
            params.update(copy.deepcopy(updates))
            keep_driven(node.get("type"), before, params, wired_param_keys(graph, node["id"]))

        def mutate(graph):
            if displace:
                merge(graph, _find(graph, self._node_id), displace)
            nid = noise_pair(graph, self._node_id)
            node = _find(graph, nid) if nid else None
            if node is None:
                return
            if noise:
                merge(graph, node, noise)
            if dims is not None:
                node["type"] = NOISE_NODE_TYPES[dims - 2]
            if slide is not None:
                socket = "Vector" if slide else "Value"
                graph["wires"] = [w for w in graph["wires"]
                                  if not (w.get("to_node") == self._node_id
                                          and w.get("to_socket") in _VALUE_SOCKETS)]
                graph["wires"].append({"from_node": nid, "from_socket": socket,
                                       "to_node": self._node_id, "to_socket": socket})

        self._edit_graph(mutate)

    def _edit_graph(self, mutate):
        """Run `mutate(graph)` on the part's graph and store the result as one step-joined write."""
        graph = _graph_of(self._obj) or {}
        mutate(graph)
        from freecad.fields.api import _write_graph
        _write_graph(self._obj, graph, step=self._write_step_name())

    # ── the gizmo's properties ───────────────────────────────────────────────

    def __getattr__(self, name):
        if name in _FRAME_NAMES:
            key, i = _FRAME_NAMES[name]
            vals = self.noise_values()
            if vals is None:
                return 0.0
            v = vals[key]
            return float(v if i is None else v[i])
        return super().__getattr__(name)

    def __setattr__(self, name, value):
        if name in _FRAME_NAMES:
            key, i = _FRAME_NAMES[name]
            vals = self.noise_values()
            if vals is None:
                return
            if i is None:
                new = float(value)
            else:
                new = [float(c) for c in vals[key]]
                new[i] = float(value)
            self.apply(noise={key: new})
            return
        super().__setattr__(name, value)

    # ── removal ──────────────────────────────────────────────────────────────

    def remove_node(self):
        """Remove the Displace and, with it, the noise node feeding it (Cancel with no undo list)."""
        nid = self.noise_id
        super().remove_node()
        if nid is None:
            return
        graph = _graph_of(self._obj) or {}
        graph["nodes"] = [n for n in graph.get("nodes", []) if n.get("id") != nid]
        graph["wires"] = [w for w in graph.get("wires", [])
                          if nid not in (w.get("from_node"), w.get("to_node"))]
        self._obj.FieldGraphJson = json.dumps(graph)
        self._obj.touch()
