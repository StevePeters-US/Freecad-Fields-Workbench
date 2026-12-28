# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""The built-in operations: thin wrappers over `freecad.fields.api`.

Importing this module registers them. Every `run(doc, **values)` returns plain data
(`{"part": name, "node": id}` or `{"object": name}`), never live objects. Logic that is missing
from the API goes into the API, not here. Not covered yet: slice, CAM, SVG,
cage, voxel, sculpt.
"""
from freecad.fields import api
from freecad.fields.core.graph.vine_math import OUTPUT_MODES as VINE_OUTPUT_MODES, VINE_PRESETS
from freecad.fields.core.ops.registry import Operation, Param, register
from freecad.fields.core.sdf.sdf2d.banner_math import BANNER_PRESETS

# ---------------------------------------------------------------- references


def _parts_of(doc):
    from freecad.fields.core.graph.modifier_access import is_graph_object
    return [o for o in doc.Objects if is_graph_object(o)]


def part_of(doc, ref):
    """The SDF part named by `ref`: a step result (`{"part": name}`) or an object name or label.
    ValueError listing the parts there are when it is not a Fields part."""
    name = ref.get("part") if isinstance(ref, dict) else ref
    parts = _parts_of(doc)
    for o in parts:
        if name in (o.Name, getattr(o, "Label", None)):
            return o
    raise ValueError(f"{name!r} is not a Fields part; parts: {[o.Name for o in parts]}")


def object_of(doc, ref):
    """Any document object named by `ref` (`{"object": name}`, `{"part": name}` or a name)."""
    name = (ref.get("object") or ref.get("part")) if isinstance(ref, dict) else ref
    for o in doc.Objects:
        if name in (o.Name, getattr(o, "Label", None)):
            return o
    raise ValueError(f"no object named {name!r}; objects: {[o.Name for o in doc.Objects]}")


def node_of(ref):
    """The node id in `ref`: a step result's `node`, or a plain id."""
    if isinstance(ref, dict):
        if not ref.get("node"):
            raise ValueError(f"{ref!r} names no node")
        return ref["node"]
    return ref


def _opt_part(doc, ref):
    return None if ref is None else part_of(doc, ref)


def _pn(sdf, node):
    return {"part": sdf.Name, "node": node}


def _obj(o):
    return {"object": o.Name}


_PART = Param("part", "ref", "Part to add to: a step result or a part name. Omitted: a new part.")
_NODE = Param("node", "ref", "Node to act on: a step result or a node id. Omitted: the whole part.")
_C3 = Param("center", "vector", "Centre. A box, sphere or torus is centred on it; a cylinder starts "
            "at it and grows along +Z.", default=[0.0, 0.0, 0.0], unit="mm")
_POS = lambda n, d, h, **k: Param(n, "number", h, default=d, unit="mm", **k)  # noqa: E731


def _reg(name, summary, params, run, returns, read_only=False):
    return register(Operation(name, summary, tuple(params), run, returns, read_only))


# ---------------------------------------------------------------- curves, points, primitives


def _create_curve(doc, points, closed):
    return _obj(api.create_curve(points, closed=closed, doc=doc, recompute=False))


_reg("create_curve", "Create a Bezier curve through points.",
     [Param("points", "points", "Curve points [x, y, z], mm.", required=True),
      Param("closed", "bool", "Close the curve.", default=False)], _create_curve, "object")
_reg("create_point", "Create a point object.",
     [Param("position", "vector", "Position, mm.", required=True, unit="mm")],
     lambda doc, position: _obj(api.create_point(position, doc=doc, recompute=False)), "object")


def _prim(fn):
    def run(doc, part=None, **kw):
        sdf, nid = fn(part=_opt_part(doc, part), doc=doc, recompute=False, **kw)
        return _pn(sdf, nid)
    return run


_reg("create_box", "Create a box primitive.",
     [Param("size", "vector", "Edge lengths x, y, z.", default=[20.0, 20.0, 20.0], unit="mm"), _C3, _PART],
     _prim(api.create_box), "part, node")
_reg("create_sphere", "Create a sphere primitive.",
     [_POS("radius", 10.0, "Radius.", minimum=0.0), _C3, _PART], _prim(api.create_sphere), "part, node")
_reg("create_cylinder", "Create a cylinder primitive.",
     [_POS("radius", 10.0, "Radius.", minimum=0.0), _POS("height", 20.0, "Height along +Z.", minimum=0.0),
      _C3, _PART], _prim(api.create_cylinder), "part, node")
_reg("create_torus", "Create a torus primitive.",
     [_POS("major_radius", 15.0, "Ring radius.", minimum=0.0), _POS("minor_radius", 5.0, "Tube radius.", minimum=0.0),
      _C3, _PART], _prim(api.create_torus), "part, node")


def _curve_op(fn):
    def run(doc, curve, part=None, **kw):
        sdf, nid = fn(object_of(doc, curve), part=_opt_part(doc, part), doc=doc, recompute=False, **kw)
        return _pn(sdf, nid)
    return run


_CURVE = Param("curve", "ref", "Curve or 2D shape object: a step result or a name.", required=True)
_reg("extrude_curve", "Linear-extrude a closed curve or 2D shape.",
     [_CURVE, _POS("height", 10.0, "Extrusion height; negative goes the other way."),
      Param("centered", "bool", "Half the height each side of the curve's plane.", default=False),
      _PART], _curve_op(api.extrude_curve), "part, node")
_reg("pipe_curve", "Round tube along a curve.",
     [_CURVE, _POS("radius", 2.0, "Tube radius.", minimum=0.0), _PART], _curve_op(api.pipe_curve), "part, node")
_reg("revolve_curve", "Revolve a closed curve about an axis.",
     [_CURVE, Param("axis_base", "vector", "A point on the axis. Omitted: the default axis."),
      Param("axis_dir", "vector", "Axis direction. Omitted: the default axis."), _PART],
     lambda doc, curve, axis_base=None, axis_dir=None, part=None: _pn(*api.revolve_curve(
         object_of(doc, curve), axis_base=axis_base, axis_dir=axis_dir, part=_opt_part(doc, part),
         doc=doc, recompute=False)), "part, node")
_reg("sweep_curve", "Sweep a profile along a path curve.",
     [Param("path_curve", "ref", "Path curve.", required=True),
      Param("profile_type", "choice", "Profile shape.", default="Circle", choices=("Circle", "Rectangle")),
      _POS("radius", 2.0, "Circle radius.", minimum=0.0), _POS("width", 4.0, "Rectangle width.", minimum=0.0),
      _POS("height", 4.0, "Rectangle height.", minimum=0.0), _PART],
     lambda doc, path_curve, part=None, **kw: _pn(*api.sweep_curve(
         object_of(doc, path_curve), part=_opt_part(doc, part), doc=doc, recompute=False, **kw)), "part, node")
_reg("loft_curves", "A solid through two or more closed curves or 2D shapes, in the order given.",
     [Param("curves", "ref", "The sections: step results or names.", required=True),
      Param("smooth", "bool", "Round the run through the sections.", default=False), _PART],
     lambda doc, curves, smooth=False, part=None: _pn(*api.loft_curves(
         [object_of(doc, c) for c in (curves if isinstance(curves, list) else [curves])],
         smooth=smooth, part=_opt_part(doc, part), doc=doc, recompute=False)), "part, node")
_reg("fill_curve", "Fill a closed curve with a surface.",
     [_CURVE, _POS("thickness", 0.1, "Surface thickness.", minimum=0.0),
      Param("tension", "number", "Surface tension.", default=1.0, minimum=0.0, maximum=1.0),
      Param("centred", "bool", "Centre the thickness on the surface.", default=False), _PART],
     _curve_op(api.fill_curve), "part, node")

# ---------------------------------------------------------------- booleans and parts

_BOOL = ("Fuse", "Cut", "Common", "XOR")


def _boolean(doc, operation, a, b, k):
    sdf = part_of(doc, a)
    return _pn(sdf, api.boolean_op(sdf, node_of(a), node_of(b), op=operation, k=k, recompute=False))


_reg("boolean", "Combine two branches of one part: Fuse, Cut (a minus b), Common or XOR.",
     [Param("operation", "choice", "Boolean kind.", required=True, choices=_BOOL),
      Param("a", "ref", "First branch: a step result. 'a' minus 'b' for Cut.", required=True),
      Param("b", "ref", "Second branch, in the same part.", required=True),
      Param("k", "number", "Rounding of the join.", default=0.0, unit="mm", minimum=0.0)], _boolean, "part, node")
_reg("combine_parts", "New part from two parts (Fuse, Cut, Common, XOR).",
     [Param("a", "ref", "First part.", required=True), Param("b", "ref", "Second part.", required=True),
      Param("operation", "choice", "Boolean kind.", default="Fuse", choices=("Fuse", "Cut", "Common", "XOR"))],
     lambda doc, a, b, operation: (lambda r: _pn(r[0], r[1]))(
         api.combine_parts(part_of(doc, a), part_of(doc, b), op=operation, doc=doc, recompute=False)),
     "part, node")
_reg("fuse_parts", "New compound part fusing (or combining by XOR) two or more parts.",
     [Param("parts", "ref", "Parts to fuse: a list of step results or names.", required=True),
      Param("operation", "choice", "Boolean kind.", default="Fuse", choices=("Fuse", "XOR"))],
     lambda doc, parts, operation: (lambda r: _pn(r[0], r[1]))(api.fuse_parts(
         [part_of(doc, p) for p in (parts if isinstance(parts, list) else [parts])], op=operation, doc=doc, recompute=False)),
     "part, node")
_reg("cut_with_part", "Live cut or intersect targets with a cutter part; moving the cutter re-cuts.",
     [Param("targets", "ref", "Part or list of parts to cut.", required=True),
      Param("cutter", "ref", "Cutter part.", required=True),
      Param("operation", "choice", "Kind.", default="Cut", choices=("Cut", "Common"))],
     lambda doc, targets, cutter, operation: {"parts": [t.Name for t, _ in api.cut_with_part(
         [part_of(doc, p) for p in (targets if isinstance(targets, list) else [targets])],
         part_of(doc, cutter), op=operation, doc=doc, recompute=False)]}, "parts")
_reg("copy_part", "Independent copy of a part.", [Param("part", "ref", "Part to copy.", required=True)],
     lambda doc, part: {"part": api.copy_subgraph(part_of(doc, part), doc=doc, recompute=False).Name}, "part")

# ---------------------------------------------------------------- modifiers and noise


def _modifier_op(node_type):
    from freecad.fields.core.graph.field_node import FIELD_NODE_REGISTRY
    defaults = FIELD_NODE_REGISTRY[node_type]().default_params
    help_ = (f"{node_type} parameters, by name; any other name is refused. Defaults: "
             f"{sorted(defaults)}")

    def run(doc, part, node=None, params=None):
        sdf = part_of(doc, part)
        nid = api.add_modifier(sdf, node_type, node_id=None if node is None else node_of(node),
                               params=params, recompute=False)
        return _pn(sdf, nid)
    return help_, run


for _t in ("heightmap", "twist", "bend", "gravity_well", "lattice", "array", "panel"):
    _h, _r = _modifier_op(_t)
    _reg(f"add_{_t}", f"Add a {_t.replace('_', ' ')} modifier to a branch or the whole part.",
         [Param("part", "ref", "Part to modify.", required=True), _NODE,
          Param("params", "params", _h, default={})], _r, "part, node")


def _noise(doc, part, node=None, dims=3, noise_type="Perlin", mode=None, strength=1.0,
           combine_mode="Displace", smooth_k=0.0, threshold=0.0, params=None):
    sdf = part_of(doc, part)
    p = dict(params or {})
    if mode is not None:
        p["mode"] = mode
    did, nid = api.add_noise_modifier(
        sdf, node_id=None if node is None else node_of(node), dims=dims, noise_type=noise_type,
        noise=p, displace={"strength": strength, "combine_mode": combine_mode,
                           "smooth_k": smooth_k, "threshold": threshold},
        recompute=False)
    return {"part": sdf.Name, "node": did, "noise_node": nid}


_MODES = tuple(sorted({m for ms in api.NOISE_MODES.values() for m in ms}))
_reg("add_noise", "Noise displacing a branch or the whole part: a noise node plus a Displace node.",
     [Param("part", "ref", "Part to roughen.", required=True), _NODE,
      Param("dims", "integer", "3: Noise 3D; 2: Noise 2D (a pattern stamped through the part).",
            default=3, minimum=2, maximum=3),
      Param("noise_type", "choice", "Noise type.", default="Perlin", choices=tuple(api.NOISE_TYPES)),
      Param("mode", "choice", "Noise mode; must be valid for the type (api.NOISE_MODES).", choices=_MODES),
      Param("strength", "number", "Multiplier of the noise value.", default=1.0),
      Param("combine_mode", "choice", "How the value joins the surface.", default="Displace",
            choices=tuple(api.COMBINE_MODES)),
      Param("smooth_k", "number", "Smoothing.", default=0.0, unit="mm", minimum=0.0),
      Param("threshold", "number", "Threshold for Cut, Intersect, Union.", default=0.0),
      Param("params", "params", "Noise node parameters by name (seed, scale, amplitude...).", default={})],
     _noise, "part, node, noise_node")

# ---------------------------------------------------------------- 2D shapes and operations


def _shape2d(fn, keys):
    name = fn.__name__

    def run(doc, **kw):
        return _obj(getattr(api, name)(doc=doc, recompute=False, **kw))
    return run


_C2 = Param("center", "vector", "Centre x, y.", default=[0.0, 0.0], unit="mm", length=2)
_FILL = Param("filled", "bool", "Filled shape.", default=True)
_reg("create_2d_rectangle", "2D rectangle.", [_POS("width", 100.0, "Width.", minimum=0.0),
     _POS("height", 60.0, "Height.", minimum=0.0), _C2, _FILL], _shape2d(api.create_2d_rectangle, ()), "object")
_reg("create_2d_circle", "2D circle.", [_POS("radius", 25.0, "Radius.", minimum=0.0), _C2, _FILL],
     _shape2d(api.create_2d_circle, ()), "object")
_reg("create_2d_ellipse", "2D ellipse.", [_POS("rx", 50.0, "X radius.", minimum=0.0),
     _POS("ry", 30.0, "Y radius.", minimum=0.0), _C2, _FILL], _shape2d(api.create_2d_ellipse, ()), "object")
_reg("create_2d_polygon", "2D regular polygon.", [_POS("radius", 30.0, "Radius.", minimum=0.0),
     Param("sides", "integer", "Number of sides.", default=6, minimum=3), _C2,
     Param("angle_deg", "number", "Rotation.", default=0.0, unit="deg"), _FILL],
     _shape2d(api.create_2d_polygon, ()), "object")
_reg("create_2d_star", "2D star.", [_POS("outer_radius", 35.0, "Outer radius.", minimum=0.0),
     _POS("inner_radius", 15.0, "Inner radius.", minimum=0.0),
     Param("points", "integer", "Number of points.", default=5, minimum=2), _C2,
     Param("angle_deg", "number", "Rotation.", default=90.0, unit="deg"), _FILL],
     _shape2d(api.create_2d_star, ()), "object")
_reg("create_2d_text", "2D text.", [Param("text", "text", "The text.", default="Design"),
     _POS("height", 20.0, "Text height.", minimum=0.0), _C2,
     Param("angle_deg", "number", "Rotation.", default=0.0, unit="deg"),
     Param("filled", "bool", "Filled letters.", default=False)], _shape2d(api.create_2d_text, ()), "object")
_reg("create_2d_rounded_rectangle", "2D rounded rectangle.", [_POS("width", 100.0, "Width.", minimum=0.0),
     _POS("height", 60.0, "Height.", minimum=0.0),
     _POS("corner_radius", 8.0, "Corner radius.", minimum=0.0), _C2],
     _shape2d(api.create_2d_rounded_rectangle, ()), "object")

_reg("create_2d_banner", "2D banner or plaque outline.",
     [Param("preset", "choice", "The banner or plaque outline.", default="ribbon", choices=tuple(BANNER_PRESETS)),
      _POS("width", 160.0, "Width.", minimum=0.0), _POS("height", 50.0, "Height.", minimum=0.0), _C2,
      Param("angle_deg", "number", "Rotation.", default=0.0, unit="deg"),
      Param("filled", "bool", "Filled shape.", default=False)],
     _shape2d(api.create_2d_banner, ()), "object")


def _vine(doc, guide, **kw):
    return _obj(api.create_2d_vine(object_of(doc, guide), doc=doc, recompute=False, **kw))


_reg("create_2d_vine", "2D vine or scrollwork grown along a guide curve.",
     [Param("guide", "ref", "The curve the vine grows along: a step result or a name.", required=True),
      Param("preset", "choice", "The leaf and tendril style.", default="classic_ivy", choices=tuple(VINE_PRESETS)),
      Param("output_mode", "choice", "Silhouette makes solid shapes; single_line a centerline; "
            "laser_weld cut and score paths.", default="silhouette", choices=tuple(VINE_OUTPUT_MODES)),
      Param("seed", "integer", "Changes the random layout; the same seed gives the same vine.",
            default=0, minimum=0, maximum=2147483647)], _vine, "object")

_SHAPE = Param("shape", "ref", "2D shape object: a step result or a name.", required=True)
_reg("shape_2d_to_curves", "Make one editable curve per loop of a 2D shape and hide the shape.",
     [_SHAPE],
     lambda doc, shape: _obj(api.shape_2d_to_curves(object_of(doc, shape), recompute=False)[0]),
     "object")
_reg("offset_2d", "Offset a 2D shape.",[_SHAPE, _POS("distance", 2.0, "Offset distance.")],
     lambda doc, shape, distance: _obj(api.offset_2d(object_of(doc, shape), distance=distance, recompute=False)),
     "object")
_reg("fit_curves_2d", "Fit smooth curves to a 2D shape.",
     [_SHAPE, _POS("tolerance", 0.1, "Fit tolerance.", minimum=0.0)],
     lambda doc, shape, tolerance: _obj(api.fit_curves_2d(object_of(doc, shape), tolerance=tolerance,
                                                          recompute=False)), "object")
_reg("fillet_2d", "Fillet the corner of a 2D shape nearest a point.",
     [_SHAPE, Param("at", "vector", "Point x, y.", required=True, length=2),
      _POS("radius", 2.0, "Radius.", minimum=0.0),
      Param("fillet_type", "choice", "Corner shape.", default="normal", choices=("normal", "dog_bone", "t_bone"))],
     lambda doc, shape, at, radius, fillet_type: _obj(api.fillet_2d(
         object_of(doc, shape), at, radius=radius, fillet_type=fillet_type, recompute=False)), "object")
_reg("trim_2d", "Trim the segment of a 2D shape nearest a point.",
     [_SHAPE, Param("at", "vector", "Point x, y.", required=True, length=2),
      Param("cutters", "ref", "Objects to trim against.", default=[]),
      Param("auto_rejoin", "bool", "Rejoin touching ends.", default=True)],
     lambda doc, shape, at, cutters, auto_rejoin: _obj(api.trim_2d(
         object_of(doc, shape), at, cutters=[object_of(doc, c) for c in (cutters or [])],
         auto_rejoin=auto_rejoin, recompute=False)), "object")

# ---------------------------------------------------------------- workplane, material

def _material(obj):
    from freecad.fields.core.graph.material_access import material_ref
    return {"object": obj.Name, "material": material_ref(obj)}


_reg("create_workplane", "Create a work plane.",
     [Param("origin", "vector", "Origin.", default=[0.0, 0.0, 0.0], unit="mm"),
      Param("normal", "vector", "Plane normal.", default=[0.0, 0.0, 1.0]),
      _POS("length", 100.0, "Length.", minimum=0.0), _POS("width", 100.0, "Width.", minimum=0.0)],
     lambda doc, **kw: _obj(api.create_workplane(doc=doc, recompute=False, **kw)), "object")
_SUBSURFACE = (
    Param("subsurface", "number", "0 to 1: how much light goes into the shape and out again elsewhere."),
    Param("subsurface_color", "vector", "How far red, green and blue get of the depth, 0 to 1 each."),
    Param("subsurface_depth", "number", "How far that light travels, mm."),
    Param("transmission", "number", "0 to 1: how much light goes through: glass, water."),
    Param("ior", "number", "Index of refraction: water 1.33, glass 1.5, diamond 2.4."),
    Param("transmission_depth", "number", "The way through, in mm, after which light has the color."),
    Param("emission", "vector", "Light it gives off: red, green, blue, 0 to 1."),
    Param("emission_strength", "number", "Times this."))
_reg("add_library_material", "Put a ready-made material (Oak, Jade, Clear Glass, Lava, ...) in the document.",
     [Param("name", "text", "Its name in the library; a wrong one lists them all.", required=True)],
     lambda doc, name: _material(api.add_library_material(name, doc=doc)), "material (for set_material)")
_reg("add_material", "Create a material: one color, roughness and metallic for the shapes that get it.",
     [Param("color", "vector", "Red, green, blue, 0 to 1.", default=[0.8, 0.8, 0.8]),
      Param("roughness", "number", "0 a mirror, 1 dull.", default=0.5),
      Param("metallic", "number", "0 for plastic or wood, 1 for metal.", default=0.0),
      *_SUBSURFACE,
      Param("name", "text", "Name in the material lists.", default="Material")],
     lambda doc, **kw: _material(api.add_material(doc=doc, **kw)), "material (for set_material)")
def _edit_material(doc, material, **kw):
    from freecad.fields.core.graph.material_access import material_object
    obj = material_object(doc, material)
    if obj is None:
        raise ValueError(f"{material!r} is not a material of this document")
    return _material(api.edit_material(obj, **kw))


_reg("edit_material", "Change a material; every shape that uses it changes.",
     [Param("material", "text", "The `material` that add_material returned.", required=True),
      Param("color", "vector", "Red, green, blue, 0 to 1."),
      Param("roughness", "number", "0 a mirror, 1 dull."),
      Param("metallic", "number", "0 for plastic or wood, 1 for metal."),
      *_SUBSURFACE,
      Param("label", "text", "New name in the material lists.")],
     _edit_material, "material (for set_material)")
_reg("set_material", "Give primitive nodes a material.",
     [Param("part", "ref", "Part.", required=True), Param("nodes", "ref", "Node ids or step results.", required=True),
      Param("material", "text", "A built-in material's name (studio, clay, plastic, metal, gold, ...), or "
                                "the `material` that add_material returned.", required=True)],
     lambda doc, part, nodes, material: {"part": part_of(doc, part).Name, "ok": bool(api.set_material(
         part_of(doc, part), [node_of(n) for n in (nodes if isinstance(nodes, list) else [nodes])], material,
         recompute=False))}, "part, ok")

# ---------------------------------------------------------------- read, change, delete

_REFPART = Param("part", "ref", "Part: a step result or the name of any existing Fields part.", required=True)
_reg("list_parts", "The Fields parts in the document.", [],
     lambda doc: {"parts": [{"name": o.Name, "label": getattr(o, "Label", o.Name)} for o in _parts_of(doc)]},
     "parts", read_only=True)
_reg("describe_part", "Nodes, wires, placement and graph error of a part.", [_REFPART],
     lambda doc, part: api.describe_part(part_of(doc, part)), "part data", read_only=True)


def _measure(doc, part):
    from freecad.fields.core.graph.sdf_parts import measure
    m = measure(part_of(doc, part))
    bb = None if m.bbox is None else [[v.x, v.y, v.z] for v in m.bbox]
    return {"volume": float(m.volume), "bbox": bb}


_reg("measure", "Volume (mm^3) and bounding box of a part.", [_REFPART], _measure, "volume, bbox", read_only=True)
_reg("edit_node", "Change parameters of a node of a part (a wired parameter is refused).",
     [_REFPART, Param("node", "ref", "Node: a step result or id.", required=True),
      Param("values", "params", "New values by parameter name; unknown names are refused.", required=True)],
     lambda doc, part, node, values: _pn(part_of(doc, part), api.edit_node(
         part_of(doc, part), node_of(node), values, recompute=False)), "part, node")
_reg("set_edge_blends", "Set the edge blends of a box or cylinder node.",
     [_REFPART, Param("node", "ref", "Primitive node.", required=True),
      Param("entries", "list", "List of edge-blend entries as the Edit Shape list stores them.",
            required=True)],
     lambda doc, part, node, entries: _pn(part_of(doc, part), api.set_edge_blends(
         part_of(doc, part), node_of(node), entries, recompute=False)), "part, node")
_reg("set_part_placement", "Move a part.",
     [_REFPART, Param("position", "vector", "Base position.", required=True, unit="mm"),
      Param("rotation", "vector", "Rotation as yaw, pitch, roll.", default=[0.0, 0.0, 0.0], unit="deg")],
     lambda doc, part, position, rotation: _pn(api.set_part_placement(
         part_of(doc, part), _placement(position, rotation), recompute=False), None), "part")
_reg("move_instance", "Move a cutter or instance node to a world position.",
     [_REFPART, Param("node", "ref", "Instance node.", required=True),
      Param("position", "vector", "World position.", required=True, unit="mm"),
      Param("rotation", "vector", "Rotation as yaw, pitch, roll.", default=[0.0, 0.0, 0.0], unit="deg")],
     lambda doc, part, node, position, rotation: _pn(part_of(doc, part), api.move_instance(
         part_of(doc, part), node_of(node), _placement(position, rotation), recompute=False)), "part, node")
_reg("delete_node", "Delete a node as the tree does (refused when others depend on it).",
     [_REFPART, Param("node", "ref", "Node to delete.", required=True)],
     lambda doc, part, node: {"part": part_of(doc, part).Name, "deleted": api.delete_node(
         part_of(doc, part), node_of(node), recompute=False)}, "part, deleted")
_reg("remove_wire", "Remove one wire of a part's graph (a node's own wires go with delete_node).",
     [_REFPART, Param("from_node", "ref", "Node the wire leaves.", required=True),
      Param("from_socket", "text", "Output socket name.", required=True),
      Param("to_node", "ref", "Node the wire enters.", required=True),
      Param("to_socket", "text", "Input socket name.", required=True)],
     lambda doc, part, from_node, from_socket, to_node, to_socket: (
         api.remove_wire(part_of(doc, part), node_of(from_node), from_socket, node_of(to_node),
                         to_socket, recompute=False) or {"part": part_of(doc, part).Name}),
     "part")
_reg("delete_part", "Delete a part as the tree does.", [_REFPART],
     lambda doc, part: {"deleted": api.delete_part(part_of(doc, part))}, "deleted")


def _placement(position, rotation):
    import FreeCAD
    return FreeCAD.Placement(FreeCAD.Vector(*position), FreeCAD.Rotation(*rotation))
