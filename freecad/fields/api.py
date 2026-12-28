# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.api

Unified programmatic Python API for the Fields workbench.

Provides headless-safe functions for creating and editing curves, points,
3D SDF primitives, curve-to-3D operations, booleans, modifiers, 2D Design
shapes, workplanes, and raw node graphs without requiring viewport clicks
or GUI interaction.

Noise, Clamp and Displace
=========================

A noise node outputs a spatial value, not a shape. Displace pushes a part's surface by that
value. Clamp holds a value between a floor and a ceiling. Build them in three calls, then
read the part's field to check the result (`doc` is any FreeCAD document; every example
below runs headless as written)::

    # (1) A bumpy sphere: Noise 3D varies with depth, so it wraps the curved surface.
    sdf, sphere = create_sphere(radius=10.0, doc=doc, recompute=False)
    noise = add_noise(sdf, dims=3, noise_type="Perlin", scale=6.0, amplitude=1.0)
    displace = add_displace(sdf, sphere, value=noise, strength=2.0, recompute=False)
    bumpy = sdf.Proxy.get_sdf_field(sdf)
    p = FreeCAD.Vector(10.0, 0.0, 0.0)
    assert abs(bumpy.evaluate(p)) <= 2.0 + 1e-6    # within strength * amplitude of the sphere

    # (2) Sliding on all three axes: wire the Vector output (Value moves the surface along
    # the noise arrow, Vector along x, y and z).
    sdf, sphere = create_sphere(radius=10.0, doc=doc, recompute=False)
    noise = add_noise(sdf, dims=3, noise_type="Simplex", scale=8.0, seed=3)
    add_displace(sdf, sphere, vector=noise, strength=1.5, recompute=False)
    sliding = sdf.Proxy.get_sdf_field(sdf)

    # (3) A stamped 2D pattern: Noise 2D is constant along its direction (default -z), so
    # the same pattern goes straight through the part.
    sdf, box = create_box(size=(30.0, 30.0, 30.0), doc=doc, recompute=False)
    stamp = add_noise(sdf, dims=2, noise_type="Voronoi", mode="F1", scale=8.0)
    add_displace(sdf, box, value=stamp, strength=1.0, recompute=False)
    stamped = sdf.Proxy.get_sdf_field(sdf)
    a = stamped.evaluate(FreeCAD.Vector(15.0, 3.0, 5.0))
    b = stamped.evaluate(FreeCAD.Vector(15.0, 3.0, -5.0))
    assert abs(a - b) < 1e-6                        # the same stamp at any depth (the box wall is flat)

    # (4) Foam cut from a box: Clamp flattens the value into plateaus (floor 0, ceiling 1),
    # and Displace with combine_mode "Cut" carves the cells out wherever the clamped value
    # exceeds `threshold`.
    sdf, box = create_box(size=(20.0, 20.0, 20.0), doc=doc, recompute=False)
    cells = add_noise(sdf, dims=3, noise_type="Voronoi", mode="F1", scale=6.0)
    plateau = add_clamp(sdf, cells, min=0.0, max=1.0)
    add_displace(sdf, box, value=plateau, combine_mode="Cut", threshold=0.5, recompute=False)
    foam = sdf.Proxy.get_sdf_field(sdf)

Types, modes and params
-----------------------

`NOISE_TYPES` lists the valid `noise_type` names and `NOISE_MODES` maps each to its `mode`
names (an empty tuple when the type has none): Perlin, Ridged, Hybrid, Hetero, Simplex, Value,
Voronoi (F1, F2, Smooth F1, Distance to Edge) and Wave (Waves, Square, Sawtooth, Rings). Noise params, with defaults: `noise_type` "Perlin", `mode` None (the kernel's first),
`metric` "Euclidean" (Voronoi: Euclidean, Manhattan, Chebyshev, Minkowski), `exponent` 2.0
(Minkowski), `seed` 0, `scale` 10.0 mm, `amplitude` 1.0 mm, `detail` 2.0 octaves,
`roughness` 0.5, `lacunarity` 2.0, `distortion` 0.0, `randomness` 1.0, `offset` 0.0 and
`gain` 1.0 (Ridged, Hybrid, Hetero), and the frame `center` [0, 0, 0], `direction`
[0, 0, -1] and `roll` 0.0. Clamp params: `min` -1.0, `max` 1.0, `smooth` 0.0 mm. Displace
params: `strength` 1.0, `combine_mode` (one of `COMBINE_MODES`: "Displace" by default, "Offset",
"Cut", "Intersect", "Union"), `smooth_k` 0.0, `threshold` 0.0. "Displace" pushes the surface
along the noise's `direction` only, so a face parallel to it does not move; "Offset" moves every
face along its own normal by `strength * value - threshold` (inward where positive): use it for
texture on a curved side, such as grain on a barrel stave.
"""
import copy
import json
import os

import FreeCAD

from freecad.fields.core.graph.boolean_access import (
    combine_branches,
    write_boolean_params,
)
from freecad.fields.core.graph.curve_access import (
    CurveData,
    create_curve_object,
    curve_from_spline as _curve_from_spline,
    curve_spline as _curve_spline,
    curve_splines as _curve_splines,
    read_curve as _read_curve,
    write_curve as _write_curve,
)
from freecad.fields.core.graph.export_access import sdf_to_shape as _sdf_to_shape
from freecad.fields.core.graph.extrude_access import add_extrude_to_part
from freecad.fields.core.graph.fill_access import add_fill_to_part, write_node_fill
from freecad.fields.core.graph.modifier_access import (
    add_modifier_to_branch,
    add_modifier_to_part,
)
from freecad.fields.core.graph.noise_access import (
    add_clamp_node,
    add_color_ramp_node,
    add_displace_node,
    add_noise_node,
    add_random_per_copy_node,
)
from freecad.fields.core.graph.points_access import create_point_object
from freecad.fields.core.graph.primitive_access import add_primitive_to_part
from freecad.fields.core.graph.sdf_parts import add_branch_to_part
from freecad.fields.core.graph.shape_2d_access import (
    add_2d_op_to_graph,
    create_shape_2d_graph,
    is_shape_2d as _is_shape_2d,
    shape_2d_splines as _shape_2d_splines,
)
from freecad.fields.core.objects.fld_geometry_graph_object import (
    create_geometry_graph_object,
)
from freecad.fields.core.objects.fld_sdf_graph_object import (
    create_sdf_graph_object,
)
from freecad.fields.core.sdf.primitive_sizes import box_corners_local
from freecad.fields.core.sdf.sdf.displace import NOISE_COMBINE_MODES as _NOISE_COMBINE_MODES
from freecad.fields.core.sdf.sdf.noise_kernels import (
    NOISE_MODES as _NOISE_MODES,
    NOISE_TYPES as _NOISE_TYPES,
)


def _active_doc(doc=None):
    return doc or FreeCAD.ActiveDocument or FreeCAD.newDocument()


def _vec(p):
    if isinstance(p, FreeCAD.Vector):
        return FreeCAD.Vector(p.x, p.y, p.z)
    return FreeCAD.Vector(float(p[0]), float(p[1]), float(p[2]))


def _maybe_recompute(doc, objs, recompute):
    if recompute and doc is not None:
        doc.recompute(objs if isinstance(objs, list) else [objs])


# ---------------------------------------------------------------------------
# Curves & Points
# ---------------------------------------------------------------------------


def create_curve(
    points,
    closed=False,
    handles_in=None,
    handles_out=None,
    name="Curve",
    placement=None,
    doc=None,
    recompute=True,
):
    """Create a Bezier curve object from 3D point coordinates.

    Args:
        points: Sequence of (x, y, z) tuples or FreeCAD.Vector.
        closed: Whether the curve is closed.
        handles_in: Optional sequence of absolute local in-handle positions.
        handles_out: Optional sequence of absolute local out-handle positions.
        name: Document object name.
        placement: Optional FreeCAD.Placement.
        doc: Target FreeCAD document (defaults to active or new).
        recompute: Whether to recompute the created object.

    Returns:
        The created curve document object.
    """
    doc = _active_doc(doc)
    vecs = [_vec(p) for p in points]
    h_in = [_vec(h) for h in handles_in] if handles_in is not None else [FreeCAD.Vector(v) for v in vecs]
    h_out = [_vec(h) for h in handles_out] if handles_out is not None else [FreeCAD.Vector(v) for v in vecs]
    obj = create_curve_object(
        name,
        vecs,
        h_in=h_in,
        h_out=h_out,
        p_types=[0] * len(vecs),
        h_types=[0] * (2 * len(vecs)),
        closed=bool(closed),
        placement=placement,
        doc=doc,
    )
    _maybe_recompute(doc, obj, recompute)
    return obj


def read_curve(obj):
    """Return a CurveData for `obj`, or None if `obj` is not a curve object."""
    return _read_curve(obj)


def write_curve(obj, data, recompute=True):
    """Write `CurveData` back to `obj` and optionally recompute."""
    changed = _write_curve(
        obj,
        data.points,
        h_in=data.h_in,
        h_out=data.h_out,
        p_types=data.p_types,
        h_types=data.h_types,
        closed=data.closed,
        nodes=data.nodes or None,
    )
    if changed and recompute and getattr(obj, "Document", None) is not None:
        obj.Document.recompute([obj])
    return changed


def create_point(pos, name="Point", doc=None, recompute=True):
    """Create a standalone Fields point object at `pos`."""
    doc = _active_doc(doc)
    obj = create_point_object(name, _vec(pos), doc=doc)
    _maybe_recompute(doc, obj, recompute)
    return obj


# ---------------------------------------------------------------------------
# 3D SDF Primitives
# ---------------------------------------------------------------------------


def create_box(size=(20.0, 20.0, 20.0), center=(0.0, 0.0, 0.0), part=None, doc=None, recompute=True):
    """Create a Box SDF primitive node on `part` (or a new part). Returns `(sdf, node_id)`."""
    doc = _active_doc(doc)
    c = _vec(center)
    s = _vec(size)
    half = FreeCAD.Vector(s.x * 0.5, s.y * 0.5, s.z * 0.5)
    pts = [c] + box_corners_local(c, half)
    sdf, node_id = add_primitive_to_part(doc, "box", pts, part=part)
    _maybe_recompute(doc, sdf, recompute)
    return sdf, node_id


def create_sphere(radius=10.0, center=(0.0, 0.0, 0.0), part=None, doc=None, recompute=True):
    """Create a Sphere SDF primitive node on `part` (or a new part). Returns `(sdf, node_id)`."""
    doc = _active_doc(doc)
    c = _vec(center)
    pts = [c, c + FreeCAD.Vector(float(radius), 0.0, 0.0)]
    sdf, node_id = add_primitive_to_part(doc, "sphere", pts, part=part)
    _maybe_recompute(doc, sdf, recompute)
    return sdf, node_id


def create_cylinder(radius=10.0, height=20.0, center=(0.0, 0.0, 0.0), part=None, doc=None, recompute=True):
    """Create a Cylinder SDF primitive node on `part` (or a new part). Returns `(sdf, node_id)`."""
    doc = _active_doc(doc)
    c = _vec(center)
    pts = [c, c + FreeCAD.Vector(float(radius), 0.0, 0.0), c + FreeCAD.Vector(0.0, 0.0, float(height))]
    sdf, node_id = add_primitive_to_part(doc, "cylinder", pts, part=part)
    _maybe_recompute(doc, sdf, recompute)
    return sdf, node_id


def create_torus(major_radius=15.0, minor_radius=5.0, center=(0.0, 0.0, 0.0), part=None, doc=None, recompute=True):
    """Create a Torus SDF primitive node on `part` (or a new part). Returns `(sdf, node_id)`."""
    doc = _active_doc(doc)
    c = _vec(center)
    R = float(major_radius)
    r = float(minor_radius)
    pts = [c, c + FreeCAD.Vector(R, 0.0, 0.0), c + FreeCAD.Vector(R + r, 0.0, 0.0)]
    sdf, node_id = add_primitive_to_part(doc, "torus", pts, part=part)
    _maybe_recompute(doc, sdf, recompute)
    return sdf, node_id


# ---------------------------------------------------------------------------
# Curve-to-3D SDF Operations
# ---------------------------------------------------------------------------


def _require_one_loop(source):
    """ValueError when the 2D shape `source` has more than one loop; a curve has one."""
    if _is_shape_2d(source):
        _curve_spline(source)


def extrude_curve(curve, height=10.0, part=None, doc=None, recompute=True, centered=False):
    """Linear-extrude a closed curve or 2D shape by `height` (negative: against the plane's
    normal), from its plane or half each way
    when `centered`; a loop of a shape inside another is a hole. Returns `(sdf, node_id)`."""
    doc = _active_doc(doc or getattr(curve, "Document", None))
    params = {"height": float(height)}
    if centered:
        params["centered"] = True
    sdf, node_id = add_extrude_to_part(doc, "linear", curve, params=params, part=part)
    _maybe_recompute(doc, sdf, recompute)
    return sdf, node_id


def pipe_curve(curve, radius=2.0, part=None, doc=None, recompute=True):
    """Create a round tube along a curve or one-loop 2D shape. Returns `(sdf, node_id)`."""
    _require_one_loop(curve)
    doc = _active_doc(doc or getattr(curve, "Document", None))
    sdf, node_id = add_extrude_to_part(doc, "pipe", curve, params={"radius": float(radius)}, part=part)
    _maybe_recompute(doc, sdf, recompute)
    return sdf, node_id


def revolve_curve(curve, axis_base=None, axis_dir=None, part=None, doc=None, recompute=True):
    """Revolve a closed curve or 2D shape (a loop inside another is a hole) about an axis.
    Returns `(sdf, node_id)`."""
    doc = _active_doc(doc or getattr(curve, "Document", None))
    params = {}
    if axis_base is not None:
        b = _vec(axis_base)
        params["axis_base"] = [b.x, b.y, b.z]
    if axis_dir is not None:
        d = _vec(axis_dir)
        params["axis_dir"] = [d.x, d.y, d.z]
    sdf, node_id = add_extrude_to_part(doc, "revolve", curve, params=params, part=part)
    _maybe_recompute(doc, sdf, recompute)
    return sdf, node_id


def sweep_curve(
    path_curve,
    profile_type="Circle",
    radius=2.0,
    width=4.0,
    height=4.0,
    profile_curve=None,
    section_node=None,
    part=None,
    doc=None,
    recompute=True,
):
    """Sweep a profile along `path_curve`; path and profile are curves or one-loop 2D shapes.
    A `profile_curve` is the profile, whatever `profile_type` says. Returns `(sdf, node_id)`."""
    _require_one_loop(path_curve)
    if profile_curve is not None:
        _require_one_loop(profile_curve)
        profile_type = "Curve"
    doc = _active_doc(doc or getattr(path_curve, "Document", None))
    params = {
        "profile": str(profile_type),
        "radius": float(radius),
        "width": float(width),
        "profile_height": float(height),
    }
    if section_node is not None:
        params["section_node"] = str(section_node)
    sdf, node_id = add_extrude_to_part(
        doc, "sweep", path_curve, params=params, part=part, profile_curve=profile_curve
    )
    _maybe_recompute(doc, sdf, recompute)
    return sdf, node_id


def loft_curves(curves, smooth=False, part=None, doc=None, recompute=True):
    """A solid through two or more closed curves or 2D shapes, in the order given; `smooth`
    rounds the run through the sections. Returns `(sdf, node_id)`.

    Raises:
        ValueError: fewer than two, an open curve, or section planes that cross inside the
            sections (sdf_loft.loft_sections); nothing is made.
    """
    from freecad.fields.core.sdf.sdf_loft import loft_sections

    curves = list(curves)
    loft_sections([_curve_splines(c) for c in curves])
    doc = _active_doc(doc or getattr(curves[0], "Document", None))
    sdf, node_id = add_extrude_to_part(doc, "loft", curves, params={"smooth": bool(smooth)},
                                       part=part)
    _maybe_recompute(doc, sdf, recompute)
    return sdf, node_id


def fill_curve(curve, thickness=None, tension=None, centred=None, part=None, doc=None, recompute=True):
    """Create a Fill surface node from a closed curve or one-loop 2D shape. A value left None
    keeps the Fill node's default, as the Fill Curve button does. Returns `(sdf, node_id)`."""
    _require_one_loop(curve)
    doc = _active_doc(doc or getattr(curve, "Document", None))
    sdf, node_id = add_fill_to_part(doc, curve, part=part)
    given = {}
    if thickness is not None:
        given["thickness"] = float(thickness)
    if tension is not None:
        given["tension"] = float(tension)
    if centred is not None:
        given["centred"] = bool(centred)
    if given:
        write_node_fill(sdf, node_id, **given)
    _maybe_recompute(doc, sdf, recompute)
    return sdf, node_id


# ---------------------------------------------------------------------------
# Read, change & delete
# ---------------------------------------------------------------------------

_PRIMITIVE_EXTRA = ("placement", "scale", "edge_blends", "material", "label", "origin_mode")


def _edit_step(sdf, name):
    """A context manager: one undo step named `name` on `sdf`'s document, or the open
    transaction's. Aborts (when it opened one) if the body raises."""
    import contextlib

    from freecad.fields.core.graph.modifier_access import _open_unless_active, is_graph_object

    if not is_graph_object(sdf):
        raise ValueError(f"{getattr(sdf, 'Label', sdf)!r} is not an SDF part")

    @contextlib.contextmanager
    def _cm():
        doc = sdf.Document
        owns = _open_unless_active(doc, name)
        try:
            yield
        except BaseException:
            if owns:
                doc.abortTransaction()
            raise
        if owns:
            doc.commitTransaction()

    return _cm()


def _graph_dict(sdf):
    return json.loads(sdf.FieldGraphJson or "{}")


def _write_graph(sdf, new_graph, step=None) -> bool:
    """THE one write path for a part's graph. Assigns `new_graph` to
    `sdf.FieldGraphJson` and touches `sdf`; returns False and writes nothing when it equals the
    stored graph (FreeCAD records an equal assignment as an undo step). `step` a string: the
    write is one undo step of that name, joining an already-active transaction. `step` None: the
    caller owns the transaction. Not public API."""
    if new_graph == json.loads(sdf.FieldGraphJson or "{}"):
        return False
    doc = getattr(sdf, "Document", None) if isinstance(step, str) else None
    owns = False
    if doc is not None and hasattr(doc, "openTransaction"):
        from freecad.fields.core.graph.modifier_access import _open_unless_active

        owns = _open_unless_active(doc, step)
    try:
        sdf.FieldGraphJson = json.dumps(new_graph)
        sdf.touch()
    except BaseException:
        if owns:
            doc.abortTransaction()
        raise
    if owns:
        doc.commitTransaction()
    return True


def _write_node_params(sdf, node_id, update, step=None) -> bool:
    """Change node `node_id`'s params through `update(params)` (edits in place) and write the
    graph through `_write_graph`. A key a wire drives keeps its stored number. Raises ValueError
    when the part has no such node (nothing written). Not public API."""
    from freecad.fields.core.graph.branch_graph import wired_param_keys
    from freecad.fields.core.graph.param_expressions import keep_driven

    graph = copy.deepcopy(json.loads(sdf.FieldGraphJson or "{}"))
    node = next((n for n in graph.get("nodes", []) if isinstance(n, dict) and n.get("id") == node_id), None)
    if node is None:
        raise ValueError(f"part {getattr(sdf, 'Label', sdf)!r} has no node {node_id!r}")
    params = node.setdefault("params", {})
    before = copy.deepcopy(params)
    update(params)
    keep_driven(node.get("type"), before, params, wired_param_keys(graph, node_id))
    return _write_graph(sdf, graph, step)


def describe_part(sdf):
    """The SDF part `sdf` as plain data: `name`, `label`, `placement` (base xyz, rotation
    quaternion), `graph_error`, and `nodes` (id, type, params) and `wires`
    (from_node, from_socket, to_node, to_socket)."""
    from freecad.fields.core.graph.modifier_access import is_graph_object

    if not is_graph_object(sdf):
        raise ValueError(f"{getattr(sdf, 'Label', sdf)!r} is not an SDF part")
    g = _graph_dict(sdf)
    pl = sdf.Placement
    q = pl.Rotation.Q
    return {
        "name": sdf.Name,
        "label": getattr(sdf, "Label", sdf.Name),
        "placement": {"base": [pl.Base.x, pl.Base.y, pl.Base.z], "rotation": [q[0], q[1], q[2], q[3]]},
        "graph_error": str(getattr(sdf, "GraphError", "") or ""),
        "nodes": [{"id": n.get("id"), "type": n.get("type"), "params": copy.deepcopy(n.get("params") or {})}
                  for n in g.get("nodes", []) if isinstance(n, dict)],
        "wires": [dict(w) for w in g.get("wires", []) if isinstance(w, dict)],
    }


def edit_node(sdf, node_id, values, recompute=True):
    """Change parameters of node `node_id` (primitive, modifier, Boolean, noise, Displace...)
    of part `sdf`. `values` maps parameter name -> new value; the other parameters are kept.

    A primitive's or Transform node's `scale` is a number or an (x, y, z) triple, each > 0.

    Raises:
        ValueError: unknown node, an unknown parameter name, a bad `scale`, or a parameter fed
            by a wire or driven by an expression (`params["_expr"]`).
            Nothing is written.
    """
    values = dict(values or {})
    from freecad.fields.core.graph.modifier_access import is_graph_object

    if not is_graph_object(sdf):
        raise ValueError(f"{getattr(sdf, 'Label', sdf)!r} is not an SDF part")
    # Every refusal comes before any transaction opens.
    g = _graph_dict(sdf)
    node = next((n for n in g.get("nodes", []) if isinstance(n, dict) and n.get("id") == node_id), None)
    if node is None:
        raise ValueError(f"part {sdf.Label!r} has no node {node_id!r}")
    from freecad.fields.core.graph.field_node import FIELD_NODE_REGISTRY
    cls = FIELD_NODE_REGISTRY.get(node.get("type"))
    valid = set(cls().default_params) if cls is not None else set(node.get("params") or {})
    if node.get("type") == "primitive":
        valid |= set(_PRIMITIVE_EXTRA)
    unknown = sorted(set(values) - valid)
    if unknown:
        raise ValueError(f"unknown {node.get('type')} parameter(s) {unknown}; valid: {sorted(valid)}")
    if "scale" in values and node.get("type") in ("primitive", "transform"):
        # A number or an (x, y, z) triple, every component > 0: the reader the build uses.
        from freecad.fields.core.graph.field_node import FieldGraphError
        from freecad.fields.core.graph.field_nodes import scale_from_param
        try:
            scale_from_param({"scale": values["scale"]}, node.get("type").capitalize())
        except FieldGraphError as e:
            raise ValueError(str(e)) from e
    driven = sorted(w.get("to_socket") for w in g.get("wires", [])
                    if w.get("to_node") == node_id and w.get("to_socket") in values)
    if driven:
        raise ValueError(f"parameter(s) {driven} of node {node_id!r} are driven by a wire")
    from freecad.fields.core.graph.param_expressions import expressions_of
    exprs = expressions_of(node.get("params"))
    by_expr = sorted(k for k in values if k in exprs)
    if by_expr:
        raise ValueError(f"parameter(s) {by_expr} of node {node_id!r} are driven by an expression "
                         f"({', '.join(exprs[k] for k in by_expr)}); clear the expression first")
    _write_node_params(sdf, node_id, lambda p: p.update(copy.deepcopy(values)), step="Edit Node")
    _maybe_recompute(getattr(sdf, "Document", None), sdf, recompute)
    return node_id


def set_edge_blends(sdf, node_id, entries, recompute=True):
    """Set the edge blends of box or cylinder node `node_id` (Edit Shape's edge list).
    `entries` is a list of entry dicts. Raises ValueError when it is not a list or `node_id`
    is not a primitive of `sdf`."""
    from freecad.fields.core.graph.primitive_access import write_node_edge_blends

    if not isinstance(entries, (list, tuple)):
        raise ValueError(f"entries must be a list of edge-blend entries, got {type(entries).__name__}")
    with _edit_step(sdf, "Set Edge Blends"):
        write_node_edge_blends(sdf, node_id, list(entries))
    _maybe_recompute(getattr(sdf, "Document", None), sdf, recompute)
    return node_id


def _top_transform(graph):
    """(id, FreeCAD.Placement) of the Transform node on top of `graph`'s part stack when nothing
    drives its params; else None (no stack, a malformed graph, another node on top, or one with
    an expression or a param wire: a number written there would be overridden)."""
    from freecad.fields.core.graph.branch_graph import part_stack, wired_param_keys
    from freecad.fields.core.graph.field_node import FieldGraphError
    from freecad.fields.core.graph.field_nodes import placement_from_param
    from freecad.fields.core.graph.param_expressions import expressions_of
    try:
        stack = part_stack(graph)
    except ValueError:
        return None
    if not stack:
        return None
    node = next((n for n in graph.get("nodes", []) if n.get("id") == stack[-1]), None)
    if node is None or node.get("type") != "transform":
        return None
    params = node.get("params") or {}
    if expressions_of(params) or wired_param_keys(graph, node["id"]):
        return None
    try:
        pl = (placement_from_param(params["placement"], "Transform")
              if params.get("placement") is not None else FreeCAD.Placement())
    except FieldGraphError:
        return None
    return node["id"], pl


def _output_transform_id(graph):
    """The id of `_top_transform` when its placement is the identity (within 1e-9), else None."""
    from freecad.fields.core.sdf.affine import Affine
    top = _top_transform(graph)
    return top[0] if top is not None and Affine.from_placement(top[1]).is_identity(1e-9) else None


def _output_transform(part):
    """(FreeCAD.Placement, (sx, sy, sz)) of `part`'s `_top_transform`: the whole part is scaled,
    then placed, in the part's own frame. The identity and ones when there is none to write to."""
    from freecad.fields.core.graph.field_node import FieldGraphError
    from freecad.fields.core.graph.field_nodes import scale_from_param

    graph = _graph_dict(part)
    top = _top_transform(graph)
    if top is None:
        return FreeCAD.Placement(), (1.0, 1.0, 1.0)
    node = next(n for n in graph["nodes"] if n.get("id") == top[0])
    try:
        return top[1], scale_from_param(node.get("params") or {}, "Transform")
    except FieldGraphError:
        return FreeCAD.Placement(), (1.0, 1.0, 1.0)


def _write_output_transform(part, placement, scale) -> bool:
    """Write `_output_transform`, adding the node on top of the part stack when there is none.
    False, writing nothing, when it is that already. No undo step, no recompute."""
    from freecad.fields.core.graph.branch_graph import add_part_modifier
    from freecad.fields.core.graph.field_nodes import placement_to_param
    from freecad.fields.core.graph.primitive_access import set_scale_param
    from freecad.fields.core.sdf.affine import Affine

    now = Affine.from_placement(*_output_transform(part))
    if now.inverse().compose(Affine.from_placement(placement, scale)).is_identity(1e-12):
        return False
    graph = copy.deepcopy(_graph_dict(part))
    top = _top_transform(graph)
    nid = top[0] if top is not None else None
    if nid is None:
        graph, nid = add_part_modifier(graph, {"type": "transform", "params": {}})
    params = next(n for n in graph["nodes"] if n.get("id") == nid).setdefault("params", {})
    params["placement"] = placement_to_param(placement)
    set_scale_param(params, scale)
    return _write_graph(part, graph, None)


def _turn_below(graph):
    """(id, FreeCAD.Rotation) of the Transform right below `_top_transform`, when all it does is
    turn (`_turn_output_transform` put it there); else (None, no turn)."""
    from freecad.fields.core.graph.branch_graph import part_stack
    from freecad.fields.core.graph.field_node import FieldGraphError
    from freecad.fields.core.graph.field_nodes import placement_from_param, scale_from_param
    no_turn = None, FreeCAD.Rotation()
    stack = part_stack(graph) if _top_transform(graph) is not None else []
    node = next((n for n in graph["nodes"] if len(stack) > 1 and n.get("id") == stack[-2]), None)
    if node is not None and node.get("type") == "transform":
        params = node.get("params") or {}
        if params.get("placement") is None:
            return no_turn
        try:
            pl, scale = placement_from_param(params["placement"], "Transform"), scale_from_param(params, "Transform")
        except FieldGraphError:
            return no_turn              # malformed: not one of ours
        if pl.Base.Length < 1e-9 and tuple(scale) == (1.0, 1.0, 1.0):
            return node["id"], FreeCAD.Rotation(pl.Rotation)
    return no_turn


def _turn_output_transform(part, turn):
    """Turn the axes of `part`'s `_output_transform` by the FreeCAD.Rotation `turn`, leaving the
    shape where it is, so that a scale goes along them: a second Transform below takes the turn
    back. Its scale must be the same on every axis. No undo step, no recompute."""
    from freecad.fields.core.graph.branch_graph import add_part_modifier
    from freecad.fields.core.graph.field_nodes import placement_to_param

    own, scale = _output_transform(part)
    graph = copy.deepcopy(_graph_dict(part))
    below, had = _turn_below(graph)
    back = placement_to_param(FreeCAD.Placement(FreeCAD.Vector(), turn.inverted().multiply(had)))
    top = _top_transform(graph)
    if below is None:
        if top is None:
            graph, below = add_part_modifier(graph, {"type": "transform", "params": {}})
        else:
            below = top[0]
        graph, nid = add_part_modifier(graph, {"type": "transform", "params": {}})
    else:
        nid = top[0]
    by_id = {n.get("id"): n for n in graph["nodes"]}
    by_id[below]["params"] = {"placement": back}
    by_id[nid]["params"] = {
        "placement": placement_to_param(own.multiply(FreeCAD.Placement(FreeCAD.Vector(), turn))),
        "scale": [float(s) for s in scale]}
    _write_graph(part, graph, None)


def part_output_scale(part) -> tuple:
    """(sx, sy, sz) of `part`'s output scale: the `scale` of the Transform node on top of its part
    stack when `_output_transform_id` accepts it; (1, 1, 1) for anything else. It scales the
    whole part about the part's own origin, along its own axes."""
    from freecad.fields.core.graph.field_node import FieldGraphError
    from freecad.fields.core.graph.field_nodes import scale_from_param

    graph = _graph_dict(part)
    nid = _output_transform_id(graph)
    if nid is None:
        return (1.0, 1.0, 1.0)
    node = next(n for n in graph["nodes"] if n.get("id") == nid)
    try:
        return scale_from_param(node.get("params") or {}, "Transform")
    except FieldGraphError:
        return (1.0, 1.0, 1.0)


def set_part_output_scale(part, scale, step=None) -> bool:
    """Scale `part`'s whole output by `scale` (a number or (x, y, z), each > 0), about the part's
    own origin and along its own axes, through a Transform node on top of its part stack. An
    existing identity-placement Transform there is reused; otherwise one is added above the stack
    (a moved or driven Transform on top is not reused). Writes through `_write_graph`; `step` as there.
    Returns False and writes nothing when the scale is already that (or is (1, 1, 1) and there
    is no such node). Does not recompute.

    Raises:
        ValueError: `part` is not an SDF part, `scale` is not > 0, or the graph has no root
            reaching its output (no part stack to add to).
    """
    from freecad.fields.core.graph.branch_graph import add_part_modifier
    from freecad.fields.core.graph.field_node import FieldGraphError
    from freecad.fields.core.graph.field_nodes import scale_from_param
    from freecad.fields.core.graph.modifier_access import is_graph_object
    from freecad.fields.core.graph.primitive_access import set_scale_param

    if not is_graph_object(part):
        raise ValueError(f"{getattr(part, 'Label', part)!r} is not an SDF part")
    try:
        triple = scale_from_param({"scale": scale}, "Part scale")
    except FieldGraphError as e:
        raise ValueError(str(e)) from e
    graph = _graph_dict(part)
    new = copy.deepcopy(graph)
    nid = _output_transform_id(new)
    if nid is None:
        if all(abs(v - 1.0) <= 1e-9 for v in triple):
            return False
        new, nid = add_part_modifier(
            new, {"type": "transform",
                  "params": {"placement": {"base": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0, 1.0]}}})
    node = next(n for n in new["nodes"] if n.get("id") == nid)
    set_scale_param(node.setdefault("params", {}), triple)
    return _write_graph(part, new, step)


def set_part_placement(sdf, placement, recompute=True):
    """Move part `sdf` to the FreeCAD.Placement `placement`."""
    with _edit_step(sdf, "Move Part"):
        sdf.Placement = placement
        sdf.touch()
    _maybe_recompute(getattr(sdf, "Document", None), sdf, recompute)
    return sdf


def move_instance(sdf, node_id, placement, recompute=True):
    """Move instance node `node_id` of `sdf` (a cutter or instanced part) to the world
    FreeCAD.Placement `placement`. On a live cut (made by cut_with_part) this moves the CUTTER
    PART, so every cut that cutter makes moves. Raises ValueError when `sdf` has no such
    instance."""
    from freecad.fields.core.graph.part_combine import set_instance_placement

    with _edit_step(sdf, "Move Instance"):
        set_instance_placement(sdf, node_id, placement)
    _maybe_recompute(getattr(sdf, "Document", None), sdf, recompute)
    return node_id


def delete_node(sdf, node_id, recompute=True):
    """Delete node `node_id` of `sdf` as the tree does. Raises ValueError, writing nothing,
    when other nodes depend on it or it does not exist."""
    from freecad.fields.core.graph.sdf_parts import remove_node

    with _edit_step(sdf, "Delete Node"):
        remove_node(sdf, node_id)
    _maybe_recompute(getattr(sdf, "Document", None), sdf, recompute)
    return node_id


def remove_wire(sdf, from_node, from_socket, to_node, to_socket, recompute=True):
    """Remove the wire `from_node.from_socket -> to_node.to_socket` of `sdf`. Raises
    ValueError, writing nothing, when there is no such wire. Deleting a node removes its
    own wires (`delete_node`); this is for a wire on its own."""
    from freecad.fields.core.graph.sdf_parts import remove_wire as _remove_wire

    with _edit_step(sdf, "Remove Wire"):
        _remove_wire(sdf, from_node, from_socket, to_node, to_socket)
    _maybe_recompute(getattr(sdf, "Document", None), sdf, recompute)


def _edit_groups(sdf, step, change):
    """Write `change(graph)` to `sdf` as one undo step: only how the graph is shown changes, so
    nothing is built again. Returns what `change` does."""
    with _edit_step(sdf, step):
        graph = _graph_dict(sdf)
        out = change(graph)
        sdf.FieldGraphJson = json.dumps(graph)
        if hasattr(sdf, "purgeTouched"):
            sdf.purgeTouched()
    return out


def group_nodes(sdf, node_ids, name="Group", folded=False):
    """Frame nodes of `sdf` in the graph editor under a name, or fold them into one card. The
    shape and the tree stay as they are. A node leaves the group it was in. Returns the group id."""
    from freecad.fields.core.graph.node_groups import add_group

    ids = [node_ids] if isinstance(node_ids, str) else list(node_ids)
    return _edit_groups(sdf, "Group Nodes", lambda g: add_group(g, ids, name, folded))


def edit_group(sdf, group_id, name=None, folded=None):
    """Rename, fold or unfold a group of nodes (`group_nodes`)."""
    from freecad.fields.core.graph import node_groups

    _edit_groups(sdf, "Edit Group", lambda g: node_groups.edit_group(g, group_id, name, folded))
    return group_id


def ungroup_nodes(sdf, group_id):
    """Take a group's frame away; its nodes stay."""
    from freecad.fields.core.graph.node_groups import remove_group

    _edit_groups(sdf, "Ungroup Nodes", lambda g: remove_group(g, group_id))


def embed_curves(sdf, node_ids=None, recompute=True):
    """Move the curve objects `sdf` is built from (or those of the Object Input nodes `node_ids`)
    into its graph, as Bezier Curve nodes, and delete the ones nothing else uses. Returns the
    nodes' ids. `release_curve` takes one out again, to edit it in the 3D view."""
    from freecad.fields.core.graph.curve_access import embed_curves as _embed

    with _edit_step(sdf, "Move Curves into Graph"):
        done = _embed(sdf, node_ids)
    _maybe_recompute(getattr(sdf, "Document", None), sdf, recompute)
    return done


def release_curve(sdf, node_id, recompute=True):
    """Make Bezier Curve node `node_id` of `sdf` a curve object that the graph reads, in the same
    place. Returns the curve object."""
    from freecad.fields.core.graph.curve_access import release_curve as _release

    with _edit_step(sdf, "Take Curve out of Graph"):
        curve = _release(sdf, node_id)
    _maybe_recompute(getattr(sdf, "Document", None), sdf, recompute)
    return curve


def delete_part(sdf):
    """Delete SDF part `sdf` as the tree does (cutters that used it are released)."""
    from freecad.fields.core.graph.sdf_parts import remove_part

    name = sdf.Name
    with _edit_step(sdf, "Delete Part"):
        remove_part(sdf)
    return name


# ---------------------------------------------------------------------------
# Booleans & Modifiers
# ---------------------------------------------------------------------------


def _resolve_root(sdf, node_id, other_id):
    """`node_id`, or for "root" the one branch other than `other_id` wired into the root Union."""
    if node_id != "root":
        return node_id
    ids = []
    for w in json.loads(sdf.FieldGraphJson).get("wires", []):
        if w.get("to_node") == "root" and w.get("from_node") not in ids + [other_id]:
            ids.append(w["from_node"])
    if len(ids) != 1:
        raise ValueError(f"'root' is ambiguous: name one of the root's branches {ids}")
    return ids[0]


def boolean_op(sdf, node_a, node_b, op="Cut", k=0.0, recompute=True):
    """Combine two branches `node_a` and `node_b` of `sdf` with `op` ('Fuse', 'Cut', 'Common' or 'XOR').
    `node_a="root"` names the root's one branch other than `node_b`."""
    bool_id = combine_branches(sdf, _resolve_root(sdf, node_a, node_b), node_b, op)
    if k:
        write_boolean_params(sdf, bool_id, k=float(k))
    _maybe_recompute(getattr(sdf, "Document", None), sdf, recompute)
    return bool_id


def fuse(sdf, node_a, node_b, k=0.0, recompute=True):
    """Boolean union of `node_a` and `node_b` on `sdf`."""
    return boolean_op(sdf, node_a, node_b, op="Fuse", k=k, recompute=recompute)


def cut(sdf, node_a, node_b, k=0.0, recompute=True):
    """Boolean subtraction (`node_a - node_b`) on `sdf`."""
    return boolean_op(sdf, node_a, node_b, op="Cut", k=k, recompute=recompute)


def common(sdf, node_a, node_b, k=0.0, recompute=True):
    """Boolean intersection of `node_a` and `node_b` on `sdf`."""
    return boolean_op(sdf, node_a, node_b, op="Common", k=k, recompute=recompute)


def xor(sdf, node_a, node_b, recompute=True):
    """Boolean XOR on `sdf`: what is in `node_a` or `node_b` but not in both. Always sharp."""
    return boolean_op(sdf, node_a, node_b, op="XOR", recompute=recompute)


def add_modifier(sdf, mod_type, node_id=None, params=None, recompute=True, **extra_params):
    """Add a modifier node (`mod_type`) to a branch (`node_id`) or the whole part (`node_id=None`).
    `params` and `extra_params` update the node type's default params."""
    params = {**(params or {}), **extra_params}
    if mod_type == "heightmap" and params.get("image_path"):
        import os
        from freecad.fields.core.sdf.sdf.heightmap import heightmap_store_path
        if os.path.isabs(str(params["image_path"])):   # a stored (relative) path is kept
            params["image_path"] = heightmap_store_path(params["image_path"], sdf.Document)
    if node_id is not None:
        mod_id = add_modifier_to_branch(sdf, node_id, mod_type, params=params)
    else:
        mod_id = add_modifier_to_part(sdf, mod_type, params=params)
    _maybe_recompute(getattr(sdf, "Document", None), sdf, recompute)
    return mod_id


def add_heightmap_modifier(sdf, node_id=None, params=None, recompute=True, **extra_params):
    """Add a heightmap modifier node to a branch or the whole part."""
    return add_modifier(sdf, "heightmap", node_id, params, recompute, **extra_params)


def add_twist_modifier(sdf, node_id=None, params=None, recompute=True, **extra_params):
    """Add a twist modifier node to a branch or the whole part."""
    return add_modifier(sdf, "twist", node_id, params, recompute, **extra_params)


def add_bend_modifier(sdf, node_id=None, params=None, recompute=True, **extra_params):
    """Add a bend modifier node to a branch or the whole part."""
    return add_modifier(sdf, "bend", node_id, params, recompute, **extra_params)


def add_gravity_well_modifier(sdf, node_id=None, params=None, recompute=True, **extra_params):
    """Add a gravity well modifier node to a branch or the whole part. `center` and `radius`, when
    not given, are fitted to the shape; `strength` is from -1 (push) to 1 (pull)."""
    return add_modifier(sdf, "gravity_well", node_id, params, recompute, **extra_params)


def add_lattice_modifier(sdf, node_id=None, params=None, recompute=True, **extra_params):
    """Add a lattice modifier node to a branch or the whole part."""
    return add_modifier(sdf, "lattice", node_id, params, recompute, **extra_params)


def add_array_modifier(sdf, node_id=None, params=None, recompute=True, **extra_params):
    """Add an array modifier node to a branch or the whole part."""
    return add_modifier(sdf, "array", node_id, params, recompute, **extra_params)


def add_panel_modifier(sdf, node_id=None, params=None, recompute=True, **extra_params):
    """Add a panel modifier node to a branch or the whole part."""
    return add_modifier(sdf, "panel", node_id, params, recompute, **extra_params)


# ---------------------------------------------------------------------------
# Noise, Clamp & Displace
# ---------------------------------------------------------------------------

NOISE_TYPES = tuple(_NOISE_TYPES)
"""The valid `noise_type` names, in the order the Noise tool lists them."""

NOISE_MODES = dict(_NOISE_MODES)
"""`noise_type` -> its valid `mode` names (an empty tuple for a type with no modes)."""

COMBINE_MODES = tuple(_NOISE_COMBINE_MODES)
"""The valid Displace `combine_mode` names."""


def add_random_per_copy(sdf, variants=4, seed=0, min=0.0, max=1000.0, recompute=True):
    """Add a Random per Copy node: one of `variants` random values for each copy of an Array put
    on the branch later. Give its id to `add_noise(shift=...)` for a different pattern per copy,
    or to `add_displace` as `vector` or `value` to move or resize the copies.

    Args:
        sdf: The SDF part object.
        variants: How many different copies there are.
        seed: Another seed shuffles the copies.
        min, max: The range of the values, in mm.
        recompute: Whether to recompute `sdf`.

    Returns:
        The node's id. Nothing is wired out of it yet.
    """
    node_id = add_random_per_copy_node(sdf, variants=variants, seed=seed, min=min, max=max)
    _maybe_recompute(getattr(sdf, "Document", None), sdf, recompute)
    return node_id


def add_noise(sdf, dims=3, noise_type="Perlin", shift=None, recompute=True, **params):
    """Add a noise node to `sdf`. It outputs a value, not a shape: wire it into `add_displace`
    or `add_clamp` (see the module docstring).

    Args:
        sdf: The SDF part object.
        dims: 3 for Noise 3D (varies with depth, wraps curved surfaces) or 2 for Noise 2D
            (constant along its direction: a pattern stamped through the part).
        noise_type: One of `NOISE_TYPES`.
        shift: Id of an `add_random_per_copy` node: each copy of an Array then shows another
            part of the pattern.
        recompute: Whether to recompute `sdf`.
        **params: The node's params (`mode` from `NOISE_MODES[noise_type]`, `metric`, `seed`,
            `scale`, `amplitude`, `detail`, `roughness`, `lacunarity`, `distortion`,
            `randomness`, `offset`, `gain`, `exponent`, `center`, `direction`, `roll`).

    Returns:
        The new node's id. Nothing is wired out of it yet.

    Raises:
        ValueError: `dims`, `noise_type`, `mode` or a param name is invalid. Nothing is written.
    """
    node_id = add_noise_node(sdf, dims=dims, noise_type=noise_type, shift=shift, **params)
    _maybe_recompute(getattr(sdf, "Document", None), sdf, recompute)
    return node_id


def add_clamp(sdf, value_node, min=-1.0, max=1.0, smooth=0.0, socket="Value", recompute=True):
    """Add a Clamp node fed by the noise (or Clamp) node `value_node`. Flattens the value into
    plateaus at `min` and `max`; wire it into `add_displace`, where Cut or Intersect on a clamped
    value carves foam and caves.

    Args:
        sdf: The SDF part object.
        value_node: Id of the node whose output is clamped.
        min, max: The floor and ceiling, in the value's units (mm).
        smooth: mm over which the corners are rounded (0 for hard corners).
        socket: "Value" or "Vector": which output of `value_node` is clamped (per component
            for a vector).
        recompute: Whether to recompute `sdf`.

    Returns:
        The Clamp node's id. Its output of the same name as `socket` carries the result.

    Raises:
        ValueError: `socket` is invalid or `value_node` is not in the graph.
    """
    node_id = add_clamp_node(sdf, value_node, min=min, max=max, smooth=smooth, socket=socket)
    _maybe_recompute(getattr(sdf, "Document", None), sdf, recompute)
    return node_id


def add_displace(sdf, node_id=None, value=None, vector=None, strength=1.0, recompute=True, **params):
    """Add a Displace on top of a branch of `sdf`: it pushes the surface by a spatial value.

    Args:
        sdf: The SDF part object.
        node_id: The branch to displace (its node id), or None for the whole part.
        value: Id of a noise or Clamp node; the surface moves along the node's arrow by
            `strength * value`.
        vector: Id of a noise or Clamp node whose Vector output moves the surface along all
            three axes. Wins over `value` when both are given.
        strength: Multiplier of the value (1.0).
        recompute: Whether to recompute `sdf`.
        **params: `combine_mode` (one of `COMBINE_MODES`, "Displace"), `smooth_k` (0.0),
            `threshold` (0.0, used by Cut, Intersect and Union).

    Returns:
        The Displace node's id.

    Raises:
        ValueError: neither `value` nor `vector` is given, a node is not in the graph, a param
            name is unknown, or `node_id` cannot take a modifier. Nothing is written.
    """
    displace_id = add_displace_node(sdf, node_id=node_id, value=value, vector=vector,
                                    strength=strength, **params)
    _maybe_recompute(getattr(sdf, "Document", None), sdf, recompute)
    return displace_id


def add_color_ramp(sdf, node_id, value, stops, min=-1.0, max=1.0, shift=(), recompute=True):
    """Colour a branch of `sdf` by a spatial value, such as wood grain from a Wave noise. The
    shape does not change; the colours multiply the base colour of its primitives' materials.

    Args:
        sdf: The SDF part object.
        node_id: The branch to colour.
        value: Id of a noise, Clamp or `add_random_per_copy` node.
        stops: 2 to 8 `(position, (r, g, b))`, all numbers from 0 to 1.
        min, max: The values at the ramp's start and end.
        shift: Ids of more value nodes added to the position (1 is the whole ramp): a finer
            noise, or an `add_random_per_copy` node for another shade per copy of an Array.
        recompute: Whether to recompute `sdf`.

    Returns:
        The Color Ramp node's id.

    Raises:
        ValueError: bad stops, or a node is not in the graph. Nothing is written.
    """
    ramp_id = add_color_ramp_node(sdf, node_id, value, stops, shift=shift, min=min, max=max)
    _maybe_recompute(getattr(sdf, "Document", None), sdf, recompute)
    return ramp_id


def add_noise_modifier(sdf, node_id=None, dims=3, noise_type="Perlin", noise=None, displace=None,
                       recompute=True):
    """Add Noise, as the Add Noise button does: a Displace on top of branch `node_id` of `sdf`
    (None: the whole part) with a Noise 2D (`dims=2`) or 3D node wired into its Value socket, as
    one "Add Noise" undo step. The noise is centred on the branch's primitive origin unless
    `noise` gives a `center`.

    Args:
        sdf: The SDF part object.
        node_id: The branch to displace (its node id), or None for the whole part.
        dims: 3 for Noise 3D, 2 for Noise 2D.
        noise_type: One of `NOISE_TYPES`.
        noise: The noise node's params (`mode`, `seed`, `scale`, `amplitude`, `center`, ...; see
            `add_noise`). Not `noise_type`: pass that as its own argument.
        displace: The Displace node's params (`strength`, `combine_mode`, `smooth_k`, `threshold`).
        recompute: Whether to recompute `sdf`.

    Returns:
        (displace_id, noise_id).

    Raises:
        ValueError: `sdf` is not an SDF part, `noise` holds `noise_type`, or as `add_noise` and
            `add_displace`. Nothing is written.
    """
    from freecad.fields.core.graph.modifier_access import _graph_of, _twist_pivot, is_graph_object
    from freecad.fields.core.graph.noise_access import add_noise_displace, noise_pair

    if not is_graph_object(sdf):
        raise ValueError(f"{getattr(sdf, 'Label', sdf)!r} is not an SDF part")
    noise = dict(noise or {})
    if "noise_type" in noise:
        raise ValueError("pass noise_type as its own argument, not in noise")
    noise["noise_type"] = noise_type
    if "center" not in noise:
        noise["center"] = _twist_pivot(sdf, _graph_of(sdf) or {}, node_id)
    displace_id = add_noise_displace(sdf, node_id, dims=dims, noise=noise, displace=dict(displace or {}))
    noise_id = noise_pair(_graph_of(sdf) or {}, displace_id)
    _maybe_recompute(getattr(sdf, "Document", None), sdf, recompute)
    return displace_id, noise_id


# ---------------------------------------------------------------------------
# 2D Shapes & SVG
# ---------------------------------------------------------------------------


def create_shape_2d(node_type, params=None, name="Shape2D", placement=None, doc=None, recompute=True):
    """Create a 2D Design graph object for `node_type`."""
    from freecad.fields.core.graph.design_field_bridge import (
        register_design_nodes_in_field_registry,
    )

    register_design_nodes_in_field_registry()
    doc = _active_doc(doc)
    graph = create_shape_2d_graph(node_type, params=params)
    obj = create_geometry_graph_object(name, graph, placement=placement, doc=doc)
    _maybe_recompute(doc, obj, recompute)
    return obj


def create_2d_rectangle(
    width=100.0,
    height=60.0,
    center=(0.0, 0.0),
    filled=True,
    name="Rectangle2D",
    placement=None,
    doc=None,
    recompute=True,
):
    """Create a 2D rectangle Design shape object."""
    params = {
        "width": float(width),
        "height": float(height),
        "center_x": float(center[0]),
        "center_y": float(center[1]),
        "filled": bool(filled),
    }
    return create_shape_2d("rectangle", params=params, name=name, placement=placement, doc=doc, recompute=recompute)


def create_2d_circle(
    radius=25.0,
    center=(0.0, 0.0),
    filled=True,
    name="Circle2D",
    placement=None,
    doc=None,
    recompute=True,
):
    """Create a 2D circle Design shape object."""
    params = {
        "radius": float(radius),
        "center_x": float(center[0]),
        "center_y": float(center[1]),
        "filled": bool(filled),
    }
    return create_shape_2d("circle", params=params, name=name, placement=placement, doc=doc, recompute=recompute)


def create_2d_polygon(
    radius=30.0,
    sides=6,
    center=(0.0, 0.0),
    angle_deg=0.0,
    filled=True,
    name="Polygon2D",
    placement=None,
    doc=None,
    recompute=True,
):
    """Create a 2D regular polygon Design shape object."""
    params = {
        "radius": float(radius),
        "sides": int(sides),
        "center_x": float(center[0]),
        "center_y": float(center[1]),
        "angle_deg": float(angle_deg),
        "filled": bool(filled),
    }
    return create_shape_2d("polygon", params=params, name=name, placement=placement, doc=doc, recompute=recompute)


def create_2d_star(
    outer_radius=35.0,
    inner_radius=15.0,
    points=5,
    center=(0.0, 0.0),
    angle_deg=90.0,
    filled=True,
    name="Star2D",
    placement=None,
    doc=None,
    recompute=True,
):
    """Create a 2D star Design shape object."""
    params = {
        "outer_radius": float(outer_radius),
        "inner_radius": float(inner_radius),
        "points": int(points),
        "center_x": float(center[0]),
        "center_y": float(center[1]),
        "angle_deg": float(angle_deg),
        "filled": bool(filled),
    }
    return create_shape_2d("star", params=params, name=name, placement=placement, doc=doc, recompute=recompute)


def create_2d_ellipse(
    rx=50.0,
    ry=30.0,
    center=(0.0, 0.0),
    filled=True,
    name="Ellipse2D",
    placement=None,
    doc=None,
    recompute=True,
):
    """Create a 2D ellipse Design shape object."""
    params = {
        "rx": float(rx),
        "ry": float(ry),
        "center_x": float(center[0]),
        "center_y": float(center[1]),
        "filled": bool(filled),
    }
    return create_shape_2d("ellipse", params=params, name=name, placement=placement, doc=doc, recompute=recompute)


def create_2d_rounded_rectangle(
    width=100.0,
    height=60.0,
    corner_radius=8.0,
    center=(0.0, 0.0),
    faceted=False,
    arc_steps=6,
    filled=True,
    name="RoundedRectangle2D",
    placement=None,
    doc=None,
    recompute=True,
):
    """Create a 2D rounded rectangle Design shape object."""
    params = {
        "width": float(width),
        "height": float(height),
        "corner_radius": float(corner_radius),
        "center_x": float(center[0]),
        "center_y": float(center[1]),
        "faceted": bool(faceted),
        "arc_steps": int(arc_steps),
        "filled": bool(filled),
    }
    return create_shape_2d(
        "rounded_rectangle_2d",
        params=params,
        name=name,
        placement=placement,
        doc=doc,
        recompute=recompute,
    )


def create_2d_text(
    text="Design",
    height=20.0,
    center=(0.0, 0.0),
    angle_deg=0.0,
    filled=False,
    name="Text2D",
    placement=None,
    doc=None,
    recompute=True,
    **extra_params,
):
    """Create a 2D text Design shape object. The letters are outlines of a common font of this
    computer, which can be extruded; `font_path="..."` names a font file, and
    `font_mode="hershey"` gives single-line letters for engraving."""
    params = {
        "font_mode": "ttf",
        "text": str(text),
        "height": float(height),
        "center_x": float(center[0]),
        "center_y": float(center[1]),
        "angle_deg": float(angle_deg),
        "filled": bool(filled),
    }
    params.update(extra_params)
    return create_shape_2d("text_2d", params=params, name=name, placement=placement, doc=doc, recompute=recompute)


def create_2d_banner(
    width=160.0,
    height=50.0,
    preset="ribbon",
    center=(0.0, 0.0),
    angle_deg=0.0,
    filled=False,
    name="Banner2D",
    placement=None,
    doc=None,
    recompute=True,
    **extra_params,
):
    """Create a 2D banner/plaque Design shape object."""
    params = {
        "preset": str(preset),
        "width": float(width),
        "height": float(height),
        "center_x": float(center[0]),
        "center_y": float(center[1]),
        "angle_deg": float(angle_deg),
        "filled": bool(filled),
    }
    params.update(extra_params)
    return create_shape_2d("banner_2d", params=params, name=name, placement=placement, doc=doc, recompute=recompute)


def create_2d_vine(
    guide,
    preset="classic_ivy",
    output_mode="silhouette",
    seed=0,
    name="Vine2D",
    placement=None,
    doc=None,
    recompute=True,
    **extra_params,
):
    """Create a 2D vine Design shape object along `guide` (object or object Name)."""
    from freecad.fields.core.graph.design_field_bridge import (
        register_design_nodes_in_field_registry,
    )

    register_design_nodes_in_field_registry()
    doc = _active_doc(doc or getattr(guide, "Document", None))
    guide_name = guide.Name if hasattr(guide, "Name") else str(guide)
    vine_params = {
        "preset": str(preset),
        "output_mode": str(output_mode),
        "seed": int(seed),
    }
    vine_params.update(extra_params)
    graph = {
        "nodes": [
            {"id": "ref", "type": "object_ref", "params": {"object_name": guide_name}},
            {"id": "n1", "type": "vine_2d", "params": vine_params},
            {"id": "out", "type": "shape_2d_output", "params": {}},
        ],
        "wires": [
            {"from_node": "ref", "from_socket": "Shape", "to_node": "n1", "to_socket": "Guide"},
            {"from_node": "n1", "from_socket": "Shape", "to_node": "out", "to_socket": "Shape2D"},
        ],
    }
    obj = create_geometry_graph_object(name, graph, placement=placement, doc=doc)
    _maybe_recompute(doc, obj, recompute)
    return obj


def shape_2d_to_curves(shape, recompute=True):
    """One editable curve per loop of the 2D shape `shape`, with as few points as its corners
    and arcs need; the 2D shape is hidden. Returns the list of curves.

    Raises:
        ValueError: `shape` is not a 2D shape, or it draws no outline.
    """
    if not _is_shape_2d(shape):
        raise ValueError(f"'{getattr(shape, 'Label', shape)}' is not a 2D shape")
    placement = getattr(shape, "Placement", None) or FreeCAD.Placement()
    curves = []
    for spline in _shape_2d_splines(shape, tol=None):
        curve = _curve_from_spline(spline, placement, f"{shape.Name}_Curve", doc=shape.Document)
        curve.Label = f"{shape.Label} Curve"
        curves.append(curve)
    shape.Visibility = False
    _maybe_recompute(shape.Document, curves, recompute)
    return curves


def add_2d_op(shape_obj, op_type, params=None, recompute=True):
    """Insert a 2D operation node (`op_type`) into `shape_obj`'s graph."""
    graph = json.loads(shape_obj.FieldGraphJson)
    updated = add_2d_op_to_graph(graph, op_type, params=params)
    shape_obj.FieldGraphJson = json.dumps(updated)
    _maybe_recompute(getattr(shape_obj, "Document", None), shape_obj, recompute)
    return shape_obj


def offset_2d(shape_obj, distance=2.0, recompute=True, **extra_params):
    """Offset a 2D Design shape object by `distance`."""
    params = {"distance": float(distance)}
    params.update(extra_params)
    return add_2d_op(shape_obj, "offset_2d", params=params, recompute=recompute)


def _edit_paths_2d(shape_obj, edit, recompute):
    """Run `edit(paths) -> (new paths | None, reason)` on `shape_obj`'s source paths
    (path_edit_access.editable_paths) and write the result; raise ValueError(reason) when None."""
    from freecad.fields.core.graph.path_edit_access import editable_paths, with_paths

    graph, sid, paths = editable_paths(json.loads(shape_obj.FieldGraphJson))
    new_paths, reason = edit(paths)
    if new_paths is None:
        raise ValueError(reason)
    shape_obj.FieldGraphJson = json.dumps(with_paths(graph, sid, new_paths))
    _maybe_recompute(getattr(shape_obj, "Document", None), shape_obj, recompute)
    return shape_obj


def fillet_2d(shape_obj, at, radius=2.0, fillet_type="normal", hit_radius=5.0, recompute=True):
    """Fillet the corner of 2D shape `shape_obj` nearest `at` (x, y in its own frame) with
    `radius` and `fillet_type` ('normal', 'dog_bone', 't_bone'); at an existing fillet arc,
    remove it. A primitive becomes an editable path. Raises ValueError when nothing is there."""
    from freecad.fields.core.graph.path_edit_access import fillet_at

    x, y = float(at[0]), float(at[1])
    return _edit_paths_2d(
        shape_obj, lambda p: fillet_at(p, x, y, float(radius), str(fillet_type), float(hit_radius)), recompute)


def cutter_paths_2d(shape_obj, cutters):
    """The wires of the objects `cutters` as line paths in `shape_obj`'s own 2D frame."""
    from freecad.fields.core.graph.path_node import shape_to_line_paths

    inv = shape_obj.Placement.inverse()
    out = []
    for c in cutters:
        s = c.Shape.copy()
        s.Placement = inv.multiply(s.Placement)
        out.extend(shape_to_line_paths(s))
    return out


def trim_2d(shape_obj, at, cutters=(), auto_rejoin=True, hit_radius=3.0, recompute=True):
    """Trim the segment of 2D shape `shape_obj` nearest `at` (x, y in its own frame) back to
    where it crosses its own paths or the objects `cutters` (never changed). With
    `auto_rejoin`, touching ends join again. Raises ValueError when nothing is there."""
    from freecad.fields.core.graph.path_edit_access import trim_at

    x, y = float(at[0]), float(at[1])
    cut = cutter_paths_2d(shape_obj, cutters)
    return _edit_paths_2d(
        shape_obj, lambda p: trim_at(p, x, y, cut, bool(auto_rejoin), float(hit_radius)), recompute)


def fit_curves_2d(shape_obj, tolerance=0.1, recompute=True, **extra_params):
    """Fit smooth curves to a 2D Design shape object."""
    params = {"tolerance": float(tolerance)}
    params.update(extra_params)
    return add_2d_op(shape_obj, "fit_curves_2d", params=params, recompute=recompute)


def import_svg(path, placement=None, doc=None, recompute=True):
    """One 2D shape per layer of the SVG file at `path`, in mm; the page's lower left corner is
    at `placement`'s origin. Each is labelled with its layer's name, or the file's when the
    drawing has no layers. Returns the list of objects.

    Raises:
        ValueError: not a readable SVG file, or it draws nothing.
        OSError: the file can't be opened.
    """
    from freecad.fields.core.io.svg_io import read_svg_paths

    layers = read_svg_paths(path)
    doc = _active_doc(doc)
    stem = os.path.splitext(os.path.basename(str(path)))[0]
    shapes = []
    for name, paths in layers:
        obj = create_shape_2d("paths_2d", {"paths": paths}, name="SVG", placement=placement,
                              doc=doc, recompute=False)
        obj.Label = stem if name == "Default" else name
        shapes.append(obj)
    _maybe_recompute(doc, shapes, recompute)
    return shapes


def export_svg(layers, path):
    """Export `(layer_name, shapes)` pairs to an SVG file."""
    from freecad.fields.core.io.svg_io import export_shapes_to_svg

    return export_shapes_to_svg(layers, path)


# ---------------------------------------------------------------------------
# Cage, Voxel & Brush
# ---------------------------------------------------------------------------


def create_cage(curves, sign_mode="winding", part=None, doc=None, recompute=True):
    """Create a Cage SDF node from a sequence of boundary curve objects. Returns `(sdf, node_id)`."""
    from freecad.fields.core.graph.cage_access import add_cage_to_part, cage_params_from_field
    from freecad.fields.core.graph.curve_access import curve_spline
    from freecad.fields.core.objects.fld_curve_fill_geometry import patch_specs_from_splines
    from freecad.fields.core.sdf.sdf.cage import SdfCageField

    doc = _active_doc(doc or (getattr(curves[0], "Document", None) if curves else None))
    splines = [curve_spline(c) for c in curves]
    patch_specs = patch_specs_from_splines(splines)
    cage = SdfCageField.from_patches(patch_specs, sign_mode=sign_mode)
    params = cage_params_from_field(cage)
    sdf, node_id = add_cage_to_part(doc, params, curves, part=part)
    _maybe_recompute(doc, sdf, recompute)
    return sdf, node_id


def add_deform_cage(sdf, node_id, recompute=True):
    """Wrap `node_id` of `sdf` in a Cage Deform modifier. Returns `mod_id`."""
    from freecad.fields.commands.cmd_cage import add_deform_cage_to_branch

    mod_id = add_deform_cage_to_branch(sdf, node_id)
    _maybe_recompute(getattr(sdf, "Document", None), sdf, recompute)
    return mod_id


def _add_cage_field(field, part, doc, recompute):
    """(sdf, node id): a Cage node holding the SdfCageField `field`, as one undo step."""
    from freecad.fields.core.graph.cage_access import add_cage_to_part, cage_params_from_field
    from freecad.fields.core.graph.modifier_access import _open_unless_active
    from freecad.fields.core.sdf.sdf.cage_limits import check_face_budget

    check_face_budget(len(field._face_verts), "Create Cage")
    doc = _active_doc(doc or getattr(part, "Document", None))
    owns = _open_unless_active(doc, "Create Cage")
    try:
        sdf, node_id = add_cage_to_part(doc, cage_params_from_field(field), [], part=part)
    except BaseException:
        if owns:
            doc.abortTransaction()
        raise
    if owns:
        doc.commitTransaction()
    _maybe_recompute(doc, sdf, recompute)
    return sdf, node_id


def _mesh_cage_field(vertices, faces, smooth, creases=()):
    """The SdfCageField of a closed, outward-wound control mesh. ValueError says what is wrong."""
    import numpy as np

    from freecad.fields.core.sdf.sdf import cage_edit
    from freecad.fields.core.sdf.sdf.cage import CageTopology, HandleType, SdfCageField

    verts = np.array([[float(c) for c in (v.x, v.y, v.z)] if isinstance(v, FreeCAD.Vector)
                      else [float(c) for c in v] for v in vertices], dtype=np.float64)
    if verts.ndim != 2 or verts.shape[1] != 3 or len(verts) < 4:
        raise ValueError("a cage needs at least 4 vertices, each (x, y, z)")
    faces = [[int(i) for i in f] for f in faces]
    directed = set()
    for n, face in enumerate(faces):
        if len(face) not in (3, 4) or len(set(face)) != len(face):
            raise ValueError(f"face {n} must have 3 or 4 different vertices, not {face}")
        if not all(0 <= i < len(verts) for i in face):
            raise ValueError(f"face {n} names a vertex that does not exist: {face}")
        for i, a in enumerate(face):
            edge = (a, face[(i + 1) % len(face)])
            if edge in directed:
                raise ValueError(f"face {n}: two faces run edge {edge} the same way; wind every face outward")
            directed.add(edge)
    open_edges = sorted((a, b) for a, b in directed if (b, a) not in directed)
    if open_edges:
        raise ValueError(f"the mesh is not closed: {len(open_edges)} edges have one face, e.g. {open_edges[:3]}")
    unused = sorted(set(range(len(verts))) - {i for f in faces for i in f})
    if unused:
        raise ValueError(f"vertices in no face: {unused[:8]}")
    volume = sum(float(np.dot(verts[f[0]], np.cross(verts[f[i]], verts[f[i + 1]])))
                 for f in faces for i in range(1, len(f) - 1))
    if volume <= 0.0:
        raise ValueError("the faces are wound inward: list each face counter-clockwise seen from outside")

    flat = [i for f in faces for i in f]
    sizes = [len(f) for f in faces]
    edges = CageTopology(flat, sizes, verts).edges
    if smooth:
        handles, types = cage_edit.smooth_handles(verts, faces, edges, creases)
    else:
        handles = np.array([verts[a] + (verts[b] - verts[a]) * k / 3.0 for a, b in edges for k in (1.0, 2.0)])
        types = [int(HandleType.LINKED)] * len(handles)
    crease_set = {frozenset(e) for e in creases}
    field = SdfCageField(verts, handles, flat, sizes, edges=edges, handle_types=types,
                         edge_straight=[not smooth] * len(edges),
                         edge_sharpness=[1.0 if frozenset(e) in crease_set else 0.0 for e in edges])
    field.sign_mode = "winding"    # the closest patch's normal mis-signs concave shapes
    return field


def create_cage_mesh(vertices, faces, part=None, doc=None, smooth=True, recompute=True):
    """A Cage node from a closed control mesh. Returns `(sdf, node_id)`.

    Args:
        vertices: (x, y, z) points, in the part's coordinates.
        faces: lists of 3 or 4 vertex indices, counter-clockwise seen from outside.
        part: SDF part to join, or None for a new one.
        smooth: True bends the edge handles so neighbouring patches flow into each other;
            False gives straight edges.

    Raises:
        ValueError: a bad, open or inward-wound mesh, or more than MAX_CAGE_FACES faces
            (`CageBudgetError`).
    """
    return _add_cage_field(_mesh_cage_field(vertices, faces, smooth), part, doc, recompute)


def create_box_cage(size=(20.0, 20.0, 20.0), center=(0.0, 0.0, 0.0), part=None, doc=None, recompute=True):
    """A 6-quad box cage with straight edges; `("smooth",)` in `edit_cage` rounds it.
    Returns `(sdf, node_id)`."""
    from freecad.fields.core.sdf.sdf.cage import SdfCageField

    s, c = _vec(size), _vec(center)
    half = FreeCAD.Vector(s.x * 0.5, s.y * 0.5, s.z * 0.5)
    field = SdfCageField.from_aabb(c - half, c + half)
    field.sign_mode = "winding"
    return _add_cage_field(field, part, doc, recompute)


def create_sphere_cage(radius=10.0, center=(0.0, 0.0, 0.0), part=None, doc=None, recompute=True):
    """An 8-triangle sphere cage (the tool's sphere net). Returns `(sdf, node_id)`.

    Loop cut needs quads: `("subdivide", 1)` turns it into 24 quads first."""
    import types

    from freecad.fields.core.sdf.sdf.cage import SdfCageField

    sphere = types.SimpleNamespace(center=_vec(center), radius=float(radius), placement=None)
    field = SdfCageField.from_sphere(sphere)
    field.sign_mode = "winding"
    return _add_cage_field(field, part, doc, recompute)


def lathe_cage(profile, segments=8, center=(0.0, 0.0, 0.0), part=None, doc=None, smooth=True,
               creases=None, recompute=True):
    """A closed cage turned about the Z axis through `center`. Returns `(sdf, node_id)`.

    Args:
        profile: (radius, z) pairs from the bottom up. Radius 0 is allowed only at the two
            ends (a point); an end with a radius is capped with a disc.
        segments: faces around, 3 or more. An even number of 6 or more caps with quads
            (segments / 2 each); 4 with one quad; an odd number with triangles.
        smooth: round the edges, as `create_cage_mesh`.
        creases: profile indices whose ring stays a crisp rim; None means the capped ends.

    Faces: (len(profile) - 1) * segments plus the caps; at most MAX_CAGE_FACES (8 segments
    and 7 bands with both caps are exactly 64).
    """
    import math

    rings = [(float(r), float(z)) for r, z in profile]
    n = int(segments)
    if n < 3 or len(rings) < 2:
        raise ValueError("lathe_cage needs 3 or more segments and 2 or more profile points")
    if any(r < 0.0 for r, _z in rings) or any(r == 0.0 for r, _z in rings[1:-1]):
        raise ValueError("lathe_cage: radius must be positive, or 0 at the first or last point only")
    if rings[0][0] == 0.0 and rings[-1][0] == 0.0 and len(rings) < 3:
        raise ValueError("lathe_cage: the profile encloses nothing")
    c = _vec(center)
    verts, ids = [], []
    for r, z in rings:
        first = len(verts)
        count = 1 if r == 0.0 else n
        for i in range(count):
            a = 2.0 * math.pi * i / n
            verts.append((c.x + r * math.cos(a), c.y + r * math.sin(a), c.z + z))
        ids.append([first + (i % count) for i in range(n)])

    faces = []
    for low, high in zip(ids, ids[1:]):
        for i in range(n):
            j = (i + 1) % n
            quad = [low[i], low[j], high[j], high[i]]
            face = list(dict.fromkeys(quad))    # an apex ring folds the quad into a triangle
            faces.append(face)
    for ring, (r, z), top in ((ids[0], rings[0], False), (ids[-1], rings[-1], True)):
        if r == 0.0:
            continue
        order = ring if top else ring[::-1]
        if n == 4:
            faces.append(list(order))
            continue
        hub = len(verts)
        verts.append((c.x, c.y, c.z + z))
        step = 2 if n % 2 == 0 else 1
        for i in range(0, n, step):
            faces.append([hub] + [order[(i + k) % n] for k in range(step + 1)])

    if creases is None:
        creases = [i for i in (0, len(rings) - 1) if rings[i][0] > 0.0]
    edges = [(ids[k][i], ids[k][(i + 1) % n]) for k in creases if rings[k][0] > 0.0 for i in range(n)]
    return _add_cage_field(_mesh_cage_field(verts, faces, smooth, edges), part, doc, recompute)


def _cage_of(sdf, node_id):
    """(field, frame, "cage" or "deform"): node `node_id` as the cage tool edits it."""
    from freecad.fields.core.graph.cage_access import (
        deform_frame, deform_node, deform_node_field, node_cage, node_cage_world_field)

    if node_cage(sdf, node_id) is not None:
        kind, read = "cage", None
    elif deform_node(sdf, node_id) is not None:
        kind, read = "deform", deform_node_field
    else:
        raise ValueError(f"{node_id!r} is not a Cage or Cage Deform node of {getattr(sdf, 'Label', sdf)!r}")
    frame = deform_frame(sdf, node_id)
    field = node_cage_world_field(sdf, node_id, frame) if read is None else read(sdf, node_id)
    if field is None:
        raise ValueError(f"cage node {node_id!r} builds nothing (hidden, or see the Report view)")
    return field, frame, kind


def describe_cage(sdf, node_id):
    """The control mesh of Cage or Cage Deform node `node_id`, for picking elements.

    Returns a dict of lists: `vertices` [x, y, z]; `faces` (vertex indices); `face_centres`
    and `face_normals` (of the corners); `edges` (vertex pairs, the numbering the edit steps
    use); `sharpness` and `straight` per edge.
    """
    from freecad.fields.core.graph.cage_script import describe

    return describe(_cage_of(sdf, node_id)[0])


def edit_cage(sdf, node_id, *steps, recompute=True):
    """Run edit `steps` on Cage node `node_id`, as one undo step. All or nothing: a refused
    step raises and writes nothing.

    Steps (tuples):
        ("extrude", faces, distance)    along each face's normal; each face on its own
        ("inset", faces, amount)        amount 0..1 toward the face's centre
        ("loop_cut", edge, t)           t 0..1 from the edge's first vertex; quads only
        ("dissolve_loop", edge)         the undo of a loop cut
        ("merge", vertices)             at their centre
        ("subdivide", levels)           Catmull-Clark
        ("move", vertices, (dx, dy, dz))
        ("scale", vertices, factor or (sx, sy, sz), pivot or None)      None: their mean
        ("rotate", vertices, axis, degrees, pivot or None)
        ("sharp", edges, 0..1)          kept by one subdivide level; `smooth` creases there
        ("straight", edges, bool)
        ("smooth", edges)               bend handles as `create_cage_mesh(smooth=True)`;
                                        edges default "all"

    `faces`, `vertices` and `edges` are an index, a list of indices, "all", "last" (what the
    previous step made or moved), {"normal": (x, y, z), "within": degrees} or
    {"box": ((x0, y0, z0), (x1, y1, z1))} (element centres). An edge is also a
    (vertex, vertex) tuple. Indices are those of `describe_cage` at that step: topology
    steps renumber.

    Raises:
        ValueError: not a Cage node, a bad step, a selector matching nothing, or a topology
            or face budget refusal (`CageTopologyError`, `CageBudgetError`).
    """
    from freecad.fields.core.graph.cage_access import (
        cage_params_from_field, params_to_local, write_node_cage)
    from freecad.fields.core.graph.cage_script import apply_steps

    field, frame, kind = _cage_of(sdf, node_id)
    if kind != "cage":
        raise ValueError(f"{node_id!r} is a Cage Deform node: use edit_deform_cage")
    field = apply_steps(field, steps)
    with _edit_step(sdf, "Edit Cage"):
        write_node_cage(sdf, node_id, detach_curves=True,
                        **params_to_local(cage_params_from_field(field), frame))
    _maybe_recompute(getattr(sdf, "Document", None), sdf, recompute)
    return node_id


def edit_deform_cage(sdf, mod_id, *steps, recompute=True):
    """`edit_cage` for Cage Deform node `mod_id` (from `add_deform_cage`): moving its control
    points bends the shape inside. One undo step.

    Steps are `edit_cage`'s without "extrude" and "smooth". "loop_cut" adds divisions to the
    deform cage without changing the shape: a box cage cut once across each axis has 24 faces.
    """
    from freecad.fields.core.graph.cage_access import deform_params_from_field, write_cage_deform
    from freecad.fields.core.graph.cage_script import apply_steps

    field, frame, kind = _cage_of(sdf, mod_id)
    if kind != "deform":
        raise ValueError(f"{mod_id!r} is a Cage node: use edit_cage")
    field = apply_steps(field, steps)
    with _edit_step(sdf, "Edit Deform Cage"):
        write_cage_deform(sdf, mod_id, **deform_params_from_field(field, frame))
    _maybe_recompute(getattr(sdf, "Document", None), sdf, recompute)
    return mod_id


def create_voxel_field(part=None, doc=None, recompute=True, **params):
    """Create a Voxel Field SDF node on `part` (or a new part). Returns `(sdf, node_id)`."""
    from freecad.fields.core.graph.voxel_access import add_voxel_to_part

    doc = _active_doc(doc)
    sdf, node_id = add_voxel_to_part(doc, part=part, **params)
    _maybe_recompute(doc, sdf, recompute)
    return sdf, node_id


def convert_to_voxel_field(sdf, node_id=None, recompute=True, **params):
    """Bake `sdf` (or `node_id`) into a Voxel Field (`bake` modifier). Returns `mod_id`."""
    from freecad.fields.core.graph.branch_graph import new_node_id
    from freecad.fields.core.objects.sculpt_store import new_storage_key

    graph = json.loads(sdf.FieldGraphJson)
    bake_params = dict(params)
    bake_params.setdefault("storage_key", new_storage_key(sdf.Name, new_node_id(graph, "bake")))
    if node_id is not None:
        mod_id = add_modifier_to_branch(sdf, node_id, "bake", bake_params)
    else:
        mod_id = add_modifier_to_part(sdf, "bake", bake_params)
    _maybe_recompute(getattr(sdf, "Document", None), sdf, recompute)
    return mod_id


def convert_to_brush(sdf, name="Brush", resolution=32, node_id=None):
    """Sample `sdf` (or `node_id`) into a `SculptBrush` and save it to the brush library."""
    from freecad.fields.core.graph.field_nodes import branch_field
    from freecad.fields.core.sdf.sdf.brush_library import save_brush
    from freecad.fields.core.sdf.sdf.sculpt_brush import SculptBrush

    field = branch_field(sdf, node_id) if node_id is not None else sdf.Proxy.get_sdf_field(sdf)
    brush = SculptBrush.from_field(field, str(name), resolution=int(resolution))
    return save_brush(brush)


def _is_point(value):
    if hasattr(value, "x"):
        return True
    return len(value) == 3 and all(not hasattr(v, "x") and not hasattr(v, "__len__") for v in value)


def sculpt(part, points, brush="Sphere", node_id=None, radius=10.0, size=0.5, strength=None,
           falloff=None, spacing=None, mode=None, project=True, jitter=None, follow=None,
           seed=0, resolution=None, recompute=True, depth=None, loft=None):
    """Sculpt SDF part `part` with a brush: one call is one stroke and one undo step.

    Args:
        part: The SDF part.
        points: A point, a polyline (dabs along it at the brush's spacing), or a list of
            polylines (separate marks, journaled as one stroke). World coordinates, mm.
        brush: A brush library name, or a SculptBrush.
        node_id: The shape (branch) to sculpt; None sculpts the whole part.
        radius: Brush radius, mm.
        size: Stamp size as a fraction of the radius (the stamp box is 4 * radius * size).
        strength, falloff, spacing, jitter, follow: None takes the brush's own value. With "Smooth",
            strength is how much one pass does.
        mode: "Deposit", "Carve" or "Smooth"; None takes the brush's own.
        project: Move every dab onto the surface first. A polyline that comes back over itself goes on
            top of itself, or with "Carve" deeper; the others in `points` it passes through.
        seed: Seed of the jitter.
        resolution: Voxels per side (int or 3 ints, at most 256) of the new layer a voxel brush
            makes. The strokes of an analytic brush (every built-in one) have no voxels.
        recompute: Recompute the document afterwards.
        depth: How far a dab stands out of the surface (Deposit) or cuts into it (Carve), mm: the
            brush keeps its shape and is moved in or out. None takes the brush's own, else puts
            its middle on the surface.
        loft: True sweeps the brush along each polyline, one smooth body; False leaves a row of marks,
            `spacing` apart. None takes the brush's own. Only for analytic brushes.

    Returns:
        The id of the node that holds the stroke.

    Raises:
        ValueError: unknown brush or mode, a bad resolution, or a branch that cannot be sculpted.
    """
    from freecad.fields.core.graph.branch_graph import ROOT_ID
    from freecad.fields.core.objects import sculpt_strokes
    from freecad.fields.core.sdf.sdf import brush_library

    if isinstance(brush, str):
        brush_library.ensure_default_brushes()
        name, brush = brush, brush_library.load_brush(brush)
        if brush is None:
            raise ValueError(f"no brush named {name!r}")
    mode = mode or ("Carve" if brush.carve else "Deposit")
    if depth is None and brush.depth is not None:
        depth = brush.depth * float(radius)
    if depth is not None and not float(depth) > 0.0:
        raise ValueError(f"depth must be more than 0 mm, got {depth!r}")
    if mode not in sculpt_strokes.MODES:
        raise ValueError(f"mode must be one of {sculpt_strokes.MODES}, got {mode!r}")

    if _is_point(points):
        lines = [[points]]
    elif len(points) and _is_point(points[0]):
        lines = [points]
    else:
        lines = points
    lines = [[[float(c) for c in _vec(p)] for p in line] for line in lines if len(line)]
    if not lines:
        raise ValueError("sculpt: no points")

    def own(value, default):
        return default if value is None else value

    return sculpt_strokes.stroke_paths(
        part, node_id or ROOT_ID, mode, lines, brush, float(radius), float(size),
        own(strength, brush.strength), own(falloff, brush.falloff), own(spacing, brush.spacing),
        project=project, jitter=own(jitter, brush.jitter), follow=own(follow, brush.follow),
        seed=seed, resolution=resolution, recompute=recompute, depth=depth,
        loft=own(loft, brush.loft))


# ---------------------------------------------------------------------------
# SDF Conversion, Slicing, CAM & Subgraph Copy
# ---------------------------------------------------------------------------


def convert_shape_to_sdf(obj, part=None, doc=None, recompute=True):
    """Convert a FreeCAD Part/B-Rep `obj` into an SDF node on `part` (or a new part)."""
    from freecad.fields.core.graph.import_access import add_import_to_part

    doc = _active_doc(doc or getattr(obj, "Document", None))
    sdf, node_id = add_import_to_part(doc, obj, part=part)
    _maybe_recompute(doc, sdf, recompute)
    return sdf, node_id


def slice_sdf(sdf, z=0.0, node_id=None):
    """Slice `sdf`, or its shape `node_id` with what is cut from it and fused to it, at height
    `z` and return the traced contour polylines."""
    from freecad.fields.core.graph.field_nodes import finished_field
    from freecad.fields.core.sdf.sdf_slicer import trace_sdf

    field = finished_field(sdf, node_id) if node_id is not None else sdf.Proxy.get_sdf_field(sdf)
    return trace_sdf(field, FreeCAD.Vector(0.0, 0.0, float(z)), FreeCAD.Vector(0.0, 0.0, 1.0))


def cam_profile_sdf(sdf, tool_diameter=3.0, z_level=0.0, node_id=None, **extra_params):
    """Build a one-level CAM profile Path.Path around `sdf` (or `node_id`) at `z_level`.
    `extra_params` go to sdf_cam.build_cam_path (e.g. start_depth, step_down, feed_rate)."""
    from freecad.fields.core.graph.field_nodes import finished_field
    from freecad.fields.core.sdf.sdf_cam import build_cam_path

    field = finished_field(sdf, node_id) if node_id is not None else sdf.Proxy.get_sdf_field(sdf)
    params = {"tool_radius": float(tool_diameter) / 2.0, "final_depth": float(z_level)}
    params.update(extra_params)
    # One step_down above final_depth is one pass, at final_depth.
    params.setdefault("start_depth", float(params["final_depth"]) + float(params.get("step_down", 2.0)))
    return build_cam_path(field, params)


def _cam_operation(kind, sdf, tool, tool_diameter, node_id, job, doc, create_object, params):
    from freecad.fields.core.cam import operations as ops
    from freecad.fields.core.graph.field_nodes import finished_field

    field = finished_field(sdf, node_id) if node_id else sdf.Proxy.get_sdf_field(sdf)
    spec = ops.as_tool_spec(tool, kind, tool_diameter)
    path, box, full = ops.run(kind, field, spec, params)
    if not create_object:
        return path
    return ops.add_to_document(_active_doc(doc or getattr(sdf, "Document", None)), kind, box, path,
                               spec, full, sdf=sdf, node_id=node_id, job=job)


def cam_cleanout(sdf, tool=None, tool_diameter=None, node_id=None, job=None, doc=None,
                 create_object=False, **params):
    """Rough `sdf` (or its node `node_id`) with a flat bit: the CNC panel's Flat Cleanout.

    `tool` is a FreeCAD ToolBit, a `ToolSpec` or a `BitProfile`; None is a flat bit of
    `tool_diameter` mm (6.35). `params` are the panel's values by the names of
    `core/cam/operations.py` (`start_depth`, `final_depth`, `step_down`, `step_over`,
    `stock_to_leave`, `feed_rate`...); the rest come from the part and the tool. Returns the
    `Path.Path`, or with `create_object` (CAM Job, operation), into `job` or a new one."""
    return _cam_operation("cleanout", sdf, tool, tool_diameter, node_id, job, doc, create_object, params)


def cam_smooth(sdf, tool=None, tool_diameter=None, node_id=None, job=None, doc=None,
               create_object=False, **params):
    """Finish `sdf` with a ball bit: the CNC panel's Ball Smoothing. As `cam_cleanout`; the default
    bit is a 3.175 mm ball, and `scallop_height`, `raster_angle` and `cross_pass` apply."""
    return _cam_operation("smoothing", sdf, tool, tool_diameter, node_id, job, doc, create_object, params)


def copy_subgraph(part, doc=None, recompute=True):
    """Create an independent copy of `part` in the Subgraphs folder."""
    from freecad.fields.core.graph.part_combine import copy_part

    doc = _active_doc(doc or getattr(part, "Document", None))
    copied = copy_part(doc, part)
    _maybe_recompute(doc, copied, recompute)
    return copied


# ---------------------------------------------------------------------------
# Work planes, Export & Raw Graphs
# ---------------------------------------------------------------------------


def create_workplane(
    origin=(0.0, 0.0, 0.0),
    normal=(0.0, 0.0, 1.0),
    length=100.0,
    width=100.0,
    name="WorkPlane",
    doc=None,
    recompute=True,
):
    """Create a `FldWorkPlane` document object at `origin`, its +Z turned onto `normal`."""
    from freecad.fields.core.objects.fld_workplane import FldWorkPlane, FldWorkPlaneViewProvider

    doc = _active_doc(doc)
    obj = doc.addObject("Part::FeaturePython", name)
    FldWorkPlane(obj)
    obj.Placement = FreeCAD.Placement(
        _vec(origin), FreeCAD.Rotation(FreeCAD.Vector(0.0, 0.0, 1.0), _vec(normal)))
    obj.Length = float(length)
    obj.Width = float(width)
    if FreeCAD.GuiUp:
        FldWorkPlaneViewProvider(obj.ViewObject)
    _maybe_recompute(doc, obj, recompute)
    return obj


def sdf_to_shape(sdf, cell_size=None, algorithm=None, doc=None, decimate=True, deduplicate=True):
    """Mesh an SDF part into a `Part::Feature` shape. `decimate` and `deduplicate` are the
    SDF to Shape dialog's two boxes."""
    return _sdf_to_shape(sdf, cell_size=cell_size, algorithm=algorithm, decimate=decimate,
                         deduplicate=deduplicate, doc=doc)


def create_sdf_graph(graph, name="SDFPart", placement=None, doc=None, recompute=True):
    """Create an SDF graph object from a raw node-graph dict."""
    doc = _active_doc(doc)
    obj = create_sdf_graph_object(name, graph=graph, placement=placement, doc=doc)
    _maybe_recompute(doc, obj, recompute)
    return obj


def create_geometry_graph(graph, name="Geometry", placement=None, doc=None, recompute=True):
    """Create a geometry graph object (curve, points, or shape_2d) from a raw node-graph dict."""
    doc = _active_doc(doc)
    obj = create_geometry_graph_object(name, graph, placement=placement, doc=doc)
    _maybe_recompute(doc, obj, recompute)
    return obj


# ---------------------------------------------------------------------------
# Materials
# ---------------------------------------------------------------------------


def _checked_material_graph(graph, **values):
    """`graph`, copied, with `values` on its Material Output (`material_access.with_output`).
    Raises ValueError when it can't be computed."""
    from freecad.fields.core.graph.field_node import FieldGraphError
    from freecad.fields.core.graph.material_access import with_output
    from freecad.fields.core.graph.material_nodes import compile_material

    graph = with_output(copy.deepcopy(graph), **values)
    try:
        compile_material(graph)
    except FieldGraphError as e:
        raise ValueError(str(e)) from e
    return graph


#: What `add_material` and `edit_material` take besides color, roughness and metallic, and the
#: Material Output's own name for it.
_MATERIAL_OUTPUT = {k: k for k in ("subsurface", "subsurface_depth", "transmission", "ior",
                                   "transmission_depth", "emission_strength")}
_MATERIAL_OUTPUT.update(subsurface_color="color_subsurface", emission="color_emission")


def _material_output(given):
    unknown = [k for k in given if k not in _MATERIAL_OUTPUT]
    if unknown:
        raise ValueError(f"unknown material setting {unknown[0]!r}: expected one of {', '.join(_MATERIAL_OUTPUT)}")
    return {_MATERIAL_OUTPUT[k]: v for k, v in given.items()}


def add_library_material(name, label=None, doc=None):
    """A copy of the ready-made material `name` ("Jade", "Walnut", "Clear Glass", ...) in the
    document: a Material object like any other. A document that has one unchanged under that name
    gives that one again. `core/graph/material_library.LIBRARY` lists them. Raises ValueError for a
    name it doesn't have."""
    from freecad.fields.core.graph.material_access import GRAPH_PROPERTY, materials
    from freecad.fields.core.graph.material_library import library_graph

    doc, label = _active_doc(doc), label or name
    graph = _checked_material_graph(library_graph(name))
    for obj in materials(doc):
        if obj.Label == label and json.loads(getattr(obj, GRAPH_PROPERTY)) == json.loads(json.dumps(graph)):
            return obj
    return add_material(label, graph=graph, doc=doc)


def add_material(name="Material", color=None, roughness=None, metallic=None, graph=None,
                 preset=None, doc=None, **output):
    """A new Material object: a node graph that gives shapes their look, computed for every
    pixel. `color` (RGB 0..1), `roughness` and `metallic` (0..1) set its Material Output; what is
    left out comes from the built-in material `preset` ("clay", "metal", ...). `output` may hold:

    - `subsurface` (0..1): light travels about `subsurface_depth` mm inside, red, green and blue
      in the shares of `subsurface_color`.
    - `transmission` (0..1): light goes through, bent by the index of refraction `ior`, and takes
      `color` on over `transmission_depth` mm (0: at the surface).
    - `emission` (RGB): light it gives off, times `emission_strength`.

    Or give a whole `graph` (`core/graph/material_nodes.py`), with noise, patterns and image
    textures. Give the material to shapes with `set_material(sdf, node_ids, material)`. Raises
    ValueError for an unknown preset or setting, or a graph that can't be computed."""
    from freecad.fields.core.graph.material_nodes import default_graph
    from freecad.fields.core.objects.fld_material_object import create_material_object
    from freecad.fields.core.render.studio_light import MATERIALS, base_color_srgb

    light = None
    if preset is not None:
        if preset not in MATERIALS:
            raise ValueError(f"unknown preset {preset!r}: expected one of {', '.join(MATERIALS)}")
        base = MATERIALS[preset]
        light = base.env
        color = base_color_srgb(base) if color is None else color
        roughness = base.roughness if roughness is None else roughness
        metallic = base.metallic if metallic is None else metallic
    graph = _checked_material_graph(graph if graph is not None else default_graph(), color=color,
                                    roughness=roughness, metallic=metallic, light=light,
                                    **_material_output(output))
    return create_material_object(name, graph, _active_doc(doc))


def edit_material(material, color=None, roughness=None, metallic=None, label=None, **output):
    """Change Material object `material`: its name in the material lists (`label`) and what its Material
    Output holds (`output` as for `add_material`); None keeps a value. An input that is wired in the material's graph takes the
    wire, not the number. Every shape that uses it changes. Raises ValueError as `add_material`."""
    from freecad.fields.core.graph.material_access import GRAPH_PROPERTY, is_material

    if not is_material(material):
        raise ValueError(f"{getattr(material, 'Label', material)!r} is not a Material")
    text = json.dumps(_checked_material_graph(
        json.loads(getattr(material, GRAPH_PROPERTY)), color=color, roughness=roughness, metallic=metallic,
        **_material_output(output)))
    if text != getattr(material, GRAPH_PROPERTY):
        setattr(material, GRAPH_PROPERTY, text)
    if label and label != material.Label:
        material.Label = label
    return material


def set_material(sdf, node_ids, material, recompute=True):
    """Give each node of `node_ids` (put it on primitives, not Boolean nodes) `material`: a
    Material object (`add_material`), or the name of a built-in one ("studio", "gold", ...). A
    node whose Material input is wired gets it through the Parameter node on that wire."""
    from freecad.fields.core.graph.branch_graph import param_wires
    from freecad.fields.core.graph.material_access import is_material, material_ref
    from freecad.fields.core.graph.modifier_access import _graph_of, _open_unless_active
    from freecad.fields.core.graph.node_material import set_node_materials, wired_material

    if isinstance(node_ids, str):
        node_ids = [node_ids]
    if is_material(material):
        material = material_ref(material)
    graph = _graph_of(sdf) or {}
    wired = {param_wires(graph, n)["material"][0] for n in node_ids
             if wired_material(graph, n) is not None}
    opened = bool(wired) and _open_unless_active(sdf.Document, "Set Material")     # one step for both
    try:
        ok = set_node_materials(sdf, list(node_ids), material)
        ok = (bool(wired) and set_node_materials(sdf, list(wired), material, key="value")) or ok
    except Exception:
        if opened:
            sdf.Document.abortTransaction()
        raise
    if opened:
        sdf.Document.commitTransaction()
    _maybe_recompute(sdf.Document, sdf, recompute)
    return ok


# ---------------------------------------------------------------------------
# Recording & logging
# ---------------------------------------------------------------------------


def start_recording():
    """Start recording what is done in Fields (input in the 3D view, menus, panels, undo steps,
    warnings) and a copy of the active document, for a bug report: what the Record Session button
    does. Returns the folder it is written to, or that of the
    recording already open. Needs FreeCAD's window. Raises RuntimeError when it can't start; the
    Report view says why."""
    if not FreeCAD.GuiUp:
        raise RuntimeError("Recording needs FreeCAD's window.")
    from freecad.fields.commands import cmd_session

    folder = cmd_session.set_recording(True)
    if folder is None:
        raise RuntimeError("The recording did not start: see the Report view.")
    return folder


def stop_recording():
    """Stop recording. Returns the finished recording's folder, or None when none was open."""
    if not is_recording():
        return None
    from freecad.fields.commands import cmd_session
    return cmd_session.set_recording(False)


def is_recording():
    """Whether a recording is open."""
    if not FreeCAD.GuiUp:
        return False
    from freecad.fields.core.session import recorder
    return recorder.is_recording()


def set_logging(debug=None, log_file=None, **categories):
    """Change what Fields logs; the same switches as in Fields Settings, kept between sessions.
    None leaves one as it is.

    Args:
        debug: Show debug messages in the Report view.
        log_file: Write every message to `Fields.log`; errors are written in any case.
        categories: Debug messages by subject, True or False: `general`, `render`, `cage`, `sdf`,
            `tools`, `input`, `keys`. They show only while `debug` is on.

    Returns:
        The switches as they are now: {"debug", "log_file", "path" of the file, "categories"}.
    """
    from freecad.fields.core import fld_logger as log

    unknown = [c for c in categories if c not in log.DEBUG_CATEGORIES]
    if unknown:
        raise ValueError(f"unknown log category {unknown[0]!r}: expected one of {', '.join(log.DEBUG_CATEGORIES)}")
    if debug is not None:
        log.set_enable_debug_log(bool(debug))
    if log_file is not None:
        log.set_enable_crash_log(bool(log_file))
    for name, on in categories.items():
        if on is not None:
            log.set_debug_category(name, bool(on))
    return {"debug": log.get_enable_debug_log(), "log_file": log.get_enable_crash_log(),
            "path": log.get_log_path(),
            "categories": {c: log.get_debug_category(c) for c in log.DEBUG_CATEGORIES}}


# ---------------------------------------------------------------------------
# Whole parts
# ---------------------------------------------------------------------------


def combine_parts(part_a, part_b, op="Fuse", doc=None, recompute=True):
    """New part fusing ("Fuse"), cutting ("Cut"), intersecting ("Common") or XORing
    ("XOR") two parts.

    Both parts move into the Subgraphs folder, hidden. Returns (part, Boolean id)."""
    from freecad.fields.core.graph.part_combine import combine_parts as _combine

    doc = _active_doc(doc)
    result = _combine(doc, part_a, part_b, op)
    _maybe_recompute(doc, result[0], recompute)
    return result


def fuse_parts(parts, doc=None, recompute=True, op="Fuse"):
    """New compound part fusing every part of `parts` (two or more), or combining them by XOR
    (`op="XOR"`). Returns (part, Boolean id)."""
    from freecad.fields.core.graph.part_combine import fuse_parts as _fuse

    doc = _active_doc(doc)
    result = _fuse(doc, list(parts), op)
    _maybe_recompute(doc, result[0], recompute)
    return result


def cut_with_part(targets, cutter, op="Cut", doc=None, recompute=True):
    """Live cut ("Cut") or intersect ("Common") each target with part `cutter`:
    moving or editing the cutter re-cuts. Returns [(target, [Boolean ids])]."""
    from freecad.fields.core.graph.part_combine import cut_with_part as _cut

    doc = _active_doc(doc)
    if not isinstance(targets, (list, tuple)):
        targets = [targets]
    result = _cut(doc, list(targets), cutter, op)
    _maybe_recompute(doc, [t for t, _ in result], recompute)
    return result


__all__ = [
    "describe_part",
    "edit_node",
    "group_nodes",
    "edit_group",
    "ungroup_nodes",
    "embed_curves",
    "release_curve",
    "set_edge_blends",
    "set_part_placement",
    "move_instance",
    "delete_node",
    "remove_wire",
    "part_output_scale",
    "set_part_output_scale",
    "delete_part",
    "add_material",
    "add_library_material",
    "edit_material",
    "set_material",
    "combine_parts",
    "fuse_parts",
    "cut_with_part",
    "create_curve",
    "read_curve",
    "write_curve",
    "create_point",
    "create_box",
    "create_sphere",
    "create_cylinder",
    "create_torus",
    "extrude_curve",
    "pipe_curve",
    "revolve_curve",
    "sweep_curve",
    "loft_curves",
    "fill_curve",
    "boolean_op",
    "fuse",
    "cut",
    "common",
    "xor",
    "add_modifier",
    "add_heightmap_modifier",
    "add_twist_modifier",
    "add_bend_modifier",
    "add_gravity_well_modifier",
    "add_lattice_modifier",
    "add_array_modifier",
    "add_panel_modifier",
    "add_random_per_copy",
    "add_noise",
    "add_clamp",
    "add_displace",
    "add_color_ramp",
    "add_noise_modifier",
    "NOISE_TYPES",
    "NOISE_MODES",
    "COMBINE_MODES",
    "create_shape_2d",
    "create_2d_rectangle",
    "create_2d_circle",
    "create_2d_ellipse",
    "create_2d_polygon",
    "create_2d_rounded_rectangle",
    "create_2d_star",
    "create_2d_text",
    "create_2d_banner",
    "create_2d_vine",
    "shape_2d_to_curves",
    "add_2d_op",
    "offset_2d",
    "fillet_2d",
    "trim_2d",
    "cutter_paths_2d",
    "fit_curves_2d",
    "import_svg",
    "export_svg",
    "create_cage",
    "add_deform_cage",
    "create_cage_mesh",
    "create_box_cage",
    "create_sphere_cage",
    "lathe_cage",
    "describe_cage",
    "edit_cage",
    "edit_deform_cage",
    "create_voxel_field",
    "convert_to_voxel_field",
    "convert_to_brush",
    "sculpt",
    "convert_shape_to_sdf",
    "slice_sdf",
    "cam_profile_sdf",
    "cam_cleanout",
    "cam_smooth",
    "copy_subgraph",
    "create_workplane",
    "sdf_to_shape",
    "create_sdf_graph",
    "create_geometry_graph",
    "start_recording",
    "stop_recording",
    "is_recording",
    "set_logging",
]
