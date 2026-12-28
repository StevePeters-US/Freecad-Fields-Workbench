# Fields Python API

Every function of `freecad.fields.api`. It builds and edits Fields objects from FreeCAD's Python console, a macro or a script, without clicking in the 3D view. This page is made from the docstrings in the code; `help(freecad.fields.api)` shows the same text.

```python
import FreeCAD
from freecad.fields import api

doc = FreeCAD.newDocument()
sdf, box = api.create_box(size=(40.0, 30.0, 20.0), doc=doc)
_, ball = api.create_sphere(radius=12.0, center=(20.0, 15.0, 10.0), part=sdf)
api.cut(sdf, box, ball, k=2.0)
```

## Basics

- **Units:** millimeters, and degrees unless the function says otherwise.
- **Parts and nodes:** a part (`sdf`) is one object in the Model Tree, and holds a graph of nodes. Functions that make a shape return `(sdf, node_id)`. Pass `part=sdf` to add the shape to a part you already have; leave it out for a new part. `describe_part(sdf)` lists a part's nodes.
- **Which shape a function works on:** `node_id` names one shape of a part. Where it may be left out, the function works on the whole part.
- **Documents:** `doc` is the document to work in; left out, it is the active one.
- **Recompute:** every change recomputes the document. Pass `recompute=False` while making many changes, then call `doc.recompute()` once.
- **Wrong input** usually raises `ValueError` with the reason.

## Contents

- **[Curves & Points](#curves--points):** [`create_curve`](#create_curve), [`read_curve`](#read_curve), [`write_curve`](#write_curve), [`create_point`](#create_point)
- **[3D SDF Primitives](#3d-sdf-primitives):** [`create_box`](#create_box), [`create_sphere`](#create_sphere), [`create_cylinder`](#create_cylinder), [`create_torus`](#create_torus)
- **[Curve-to-3D SDF Operations](#curve-to-3d-sdf-operations):** [`extrude_curve`](#extrude_curve), [`pipe_curve`](#pipe_curve), [`revolve_curve`](#revolve_curve), [`sweep_curve`](#sweep_curve), [`loft_curves`](#loft_curves), [`fill_curve`](#fill_curve)
- **[Read, change & delete](#read-change--delete):** [`describe_part`](#describe_part), [`edit_node`](#edit_node), [`set_edge_blends`](#set_edge_blends), [`part_output_scale`](#part_output_scale), [`set_part_output_scale`](#set_part_output_scale), [`set_part_placement`](#set_part_placement), [`move_instance`](#move_instance), [`delete_node`](#delete_node), [`remove_wire`](#remove_wire), [`group_nodes`](#group_nodes), [`edit_group`](#edit_group), [`ungroup_nodes`](#ungroup_nodes), [`embed_curves`](#embed_curves), [`release_curve`](#release_curve), [`delete_part`](#delete_part)
- **[Booleans & Modifiers](#booleans--modifiers):** [`boolean_op`](#boolean_op), [`fuse`](#fuse), [`cut`](#cut), [`common`](#common), [`xor`](#xor), [`add_modifier`](#add_modifier), [`add_heightmap_modifier`](#add_heightmap_modifier), [`add_twist_modifier`](#add_twist_modifier), [`add_bend_modifier`](#add_bend_modifier), [`add_gravity_well_modifier`](#add_gravity_well_modifier), [`add_lattice_modifier`](#add_lattice_modifier), [`add_array_modifier`](#add_array_modifier), [`add_panel_modifier`](#add_panel_modifier)
- **[Noise, Clamp & Displace](#noise-clamp--displace):** [`add_random_per_copy`](#add_random_per_copy), [`add_noise`](#add_noise), [`add_clamp`](#add_clamp), [`add_displace`](#add_displace), [`add_color_ramp`](#add_color_ramp), [`add_noise_modifier`](#add_noise_modifier)
- **[2D Shapes & SVG](#2d-shapes--svg):** [`create_shape_2d`](#create_shape_2d), [`create_2d_rectangle`](#create_2d_rectangle), [`create_2d_circle`](#create_2d_circle), [`create_2d_polygon`](#create_2d_polygon), [`create_2d_star`](#create_2d_star), [`create_2d_ellipse`](#create_2d_ellipse), [`create_2d_rounded_rectangle`](#create_2d_rounded_rectangle), [`create_2d_text`](#create_2d_text), [`create_2d_banner`](#create_2d_banner), [`create_2d_vine`](#create_2d_vine), [`shape_2d_to_curves`](#shape_2d_to_curves), [`add_2d_op`](#add_2d_op), [`offset_2d`](#offset_2d), [`fillet_2d`](#fillet_2d), [`cutter_paths_2d`](#cutter_paths_2d), [`trim_2d`](#trim_2d), [`fit_curves_2d`](#fit_curves_2d), [`import_svg`](#import_svg), [`export_svg`](#export_svg)
- **[Cage, Voxel & Brush](#cage-voxel--brush):** [`create_cage`](#create_cage), [`add_deform_cage`](#add_deform_cage), [`create_cage_mesh`](#create_cage_mesh), [`create_box_cage`](#create_box_cage), [`create_sphere_cage`](#create_sphere_cage), [`lathe_cage`](#lathe_cage), [`describe_cage`](#describe_cage), [`edit_cage`](#edit_cage), [`edit_deform_cage`](#edit_deform_cage), [`create_voxel_field`](#create_voxel_field), [`convert_to_voxel_field`](#convert_to_voxel_field), [`convert_to_brush`](#convert_to_brush), [`sculpt`](#sculpt)
- **[SDF Conversion, Slicing, CAM & Subgraph Copy](#sdf-conversion-slicing-cam--subgraph-copy):** [`convert_shape_to_sdf`](#convert_shape_to_sdf), [`slice_sdf`](#slice_sdf), [`cam_profile_sdf`](#cam_profile_sdf), [`cam_cleanout`](#cam_cleanout), [`cam_smooth`](#cam_smooth), [`copy_subgraph`](#copy_subgraph)
- **[Work planes, Export & Raw Graphs](#work-planes-export--raw-graphs):** [`create_workplane`](#create_workplane), [`sdf_to_shape`](#sdf_to_shape), [`create_sdf_graph`](#create_sdf_graph), [`create_geometry_graph`](#create_geometry_graph)
- **[Materials](#materials):** [`add_library_material`](#add_library_material), [`add_material`](#add_material), [`edit_material`](#edit_material), [`set_material`](#set_material)
- **[Recording & logging](#recording--logging):** [`start_recording`](#start_recording), [`stop_recording`](#stop_recording), [`is_recording`](#is_recording), [`set_logging`](#set_logging)
- **[Whole parts](#whole-parts):** [`combine_parts`](#combine_parts), [`fuse_parts`](#fuse_parts), [`cut_with_part`](#cut_with_part)
- **[Noise in depth](#noise-in-depth)**

## Curves & Points

### `create_curve`

```python
create_curve(
    points,
    closed=False,
    handles_in=None,
    handles_out=None,
    name='Curve',
    placement=None,
    doc=None,
    recompute=True,
)
```

Create a Bezier curve object from 3D point coordinates.

**Arguments:**

- `points`: Sequence of (x, y, z) tuples or FreeCAD.Vector.
- `closed`: Whether the curve is closed.
- `handles_in`: Optional sequence of absolute local in-handle positions.
- `handles_out`: Optional sequence of absolute local out-handle positions.
- `name`: Document object name.
- `placement`: Optional FreeCAD.Placement.
- `doc`: Target FreeCAD document (defaults to active or new).
- `recompute`: Whether to recompute the created object.

**Returns:** The created curve document object.

### `read_curve`

```python
read_curve(obj)
```

Return a CurveData for `obj`, or None if `obj` is not a curve object.

### `write_curve`

```python
write_curve(obj, data, recompute=True)
```

Write `CurveData` back to `obj` and optionally recompute.

### `create_point`

```python
create_point(pos, name='Point', doc=None, recompute=True)
```

Create a standalone Fields point object at `pos`.

## 3D SDF Primitives

### `create_box`

```python
create_box(
    size=(20.0, 20.0, 20.0),
    center=(0.0, 0.0, 0.0),
    part=None,
    doc=None,
    recompute=True,
)
```

Create a Box SDF primitive node on `part` (or a new part). Returns `(sdf, node_id)`.

### `create_sphere`

```python
create_sphere(radius=10.0, center=(0.0, 0.0, 0.0), part=None, doc=None, recompute=True)
```

Create a Sphere SDF primitive node on `part` (or a new part). Returns `(sdf, node_id)`.

### `create_cylinder`

```python
create_cylinder(
    radius=10.0,
    height=20.0,
    center=(0.0, 0.0, 0.0),
    part=None,
    doc=None,
    recompute=True,
)
```

Create a Cylinder SDF primitive node on `part` (or a new part). Returns `(sdf, node_id)`.

### `create_torus`

```python
create_torus(
    major_radius=15.0,
    minor_radius=5.0,
    center=(0.0, 0.0, 0.0),
    part=None,
    doc=None,
    recompute=True,
)
```

Create a Torus SDF primitive node on `part` (or a new part). Returns `(sdf, node_id)`.

## Curve-to-3D SDF Operations

### `extrude_curve`

```python
extrude_curve(curve, height=10.0, part=None, doc=None, recompute=True, centered=False)
```

Linear-extrude a closed curve or 2D shape by `height` (negative: against the plane's
normal), from its plane or half each way
when `centered`; a loop of a shape inside another is a hole. Returns `(sdf, node_id)`.

### `pipe_curve`

```python
pipe_curve(curve, radius=2.0, part=None, doc=None, recompute=True)
```

Create a round tube along a curve or one-loop 2D shape. Returns `(sdf, node_id)`.

### `revolve_curve`

```python
revolve_curve(curve, axis_base=None, axis_dir=None, part=None, doc=None, recompute=True)
```

Revolve a closed curve or 2D shape (a loop inside another is a hole) about an axis.
Returns `(sdf, node_id)`.

### `sweep_curve`

```python
sweep_curve(
    path_curve,
    profile_type='Circle',
    radius=2.0,
    width=4.0,
    height=4.0,
    profile_curve=None,
    section_node=None,
    part=None,
    doc=None,
    recompute=True,
)
```

Sweep a profile along `path_curve`; path and profile are curves or one-loop 2D shapes.
A `profile_curve` is the profile, whatever `profile_type` says. Returns `(sdf, node_id)`.

### `loft_curves`

```python
loft_curves(curves, smooth=False, part=None, doc=None, recompute=True)
```

A solid through two or more closed curves or 2D shapes, in the order given; `smooth`
rounds the run through the sections. Returns `(sdf, node_id)`.

**Raises:**

- `ValueError`: fewer than two, an open curve, or section planes that cross inside the sections (sdf_loft.loft_sections); nothing is made.

### `fill_curve`

```python
fill_curve(
    curve,
    thickness=None,
    tension=None,
    centred=None,
    part=None,
    doc=None,
    recompute=True,
)
```

Create a Fill surface node from a closed curve or one-loop 2D shape. A value left None
keeps the Fill node's default, as the Fill Curve button does. Returns `(sdf, node_id)`.

## Read, change & delete

### `describe_part`

```python
describe_part(sdf)
```

The SDF part `sdf` as plain data: `name`, `label`, `placement` (base xyz, rotation
quaternion), `graph_error`, and `nodes` (id, type, params) and `wires`
(from_node, from_socket, to_node, to_socket).

### `edit_node`

```python
edit_node(sdf, node_id, values, recompute=True)
```

Change parameters of node `node_id` (primitive, modifier, Boolean, noise, Displace...)
of part `sdf`. `values` maps parameter name -> new value; the other parameters are kept.

A primitive's or Transform node's `scale` is a number or an (x, y, z) triple, each > 0.

**Raises:**

- `ValueError`: unknown node, an unknown parameter name, a bad `scale`, or a parameter fed by a wire or driven by an expression (`params["_expr"]`). Nothing is written.

### `set_edge_blends`

```python
set_edge_blends(sdf, node_id, entries, recompute=True)
```

Set the edge blends of box or cylinder node `node_id` (Edit Shape's edge list).
`entries` is a list of entry dicts. Raises ValueError when it is not a list or `node_id`
is not a primitive of `sdf`.

### `part_output_scale`

```python
part_output_scale(part)
```

(sx, sy, sz) of `part`'s output scale: the `scale` of the Transform node on top of its part
stack when `_output_transform_id` accepts it; (1, 1, 1) for anything else. It scales the
whole part about the part's own origin, along its own axes.

### `set_part_output_scale`

```python
set_part_output_scale(part, scale, step=None)
```

Scale `part`'s whole output by `scale` (a number or (x, y, z), each > 0), about the part's
own origin and along its own axes, through a Transform node on top of its part stack. An
existing identity-placement Transform there is reused; otherwise one is added above the stack
(a moved or driven Transform on top is not reused). Writes through `_write_graph`; `step` as there.
Returns False and writes nothing when the scale is already that (or is (1, 1, 1) and there
is no such node). Does not recompute.

**Raises:**

- `ValueError`: `part` is not an SDF part, `scale` is not > 0, or the graph has no root reaching its output (no part stack to add to).

### `set_part_placement`

```python
set_part_placement(sdf, placement, recompute=True)
```

Move part `sdf` to the FreeCAD.Placement `placement`.

### `move_instance`

```python
move_instance(sdf, node_id, placement, recompute=True)
```

Move instance node `node_id` of `sdf` (a cutter or instanced part) to the world
FreeCAD.Placement `placement`. On a live cut (made by cut_with_part) this moves the CUTTER
PART, so every cut that cutter makes moves. Raises ValueError when `sdf` has no such
instance.

### `delete_node`

```python
delete_node(sdf, node_id, recompute=True)
```

Delete node `node_id` of `sdf` as the tree does. Raises ValueError, writing nothing,
when other nodes depend on it or it does not exist.

### `remove_wire`

```python
remove_wire(sdf, from_node, from_socket, to_node, to_socket, recompute=True)
```

Remove the wire `from_node.from_socket -> to_node.to_socket` of `sdf`. Raises
ValueError, writing nothing, when there is no such wire. Deleting a node removes its
own wires (`delete_node`); this is for a wire on its own.

### `group_nodes`

```python
group_nodes(sdf, node_ids, name='Group', folded=False)
```

Frame nodes of `sdf` in the graph editor under a name, or fold them into one card. The
shape and the tree stay as they are. A node leaves the group it was in. Returns the group id.

### `edit_group`

```python
edit_group(sdf, group_id, name=None, folded=None)
```

Rename, fold or unfold a group of nodes (`group_nodes`).

### `ungroup_nodes`

```python
ungroup_nodes(sdf, group_id)
```

Take a group's frame away; its nodes stay.

### `embed_curves`

```python
embed_curves(sdf, node_ids=None, recompute=True)
```

Move the curve objects `sdf` is built from (or those of the Object Input nodes `node_ids`)
into its graph, as Bezier Curve nodes, and delete the ones nothing else uses. Returns the
nodes' ids. `release_curve` takes one out again, to edit it in the 3D view.

### `release_curve`

```python
release_curve(sdf, node_id, recompute=True)
```

Make Bezier Curve node `node_id` of `sdf` a curve object that the graph reads, in the same
place. Returns the curve object.

### `delete_part`

```python
delete_part(sdf)
```

Delete SDF part `sdf` as the tree does (cutters that used it are released).

## Booleans & Modifiers

### `boolean_op`

```python
boolean_op(sdf, node_a, node_b, op='Cut', k=0.0, recompute=True)
```

Combine two branches `node_a` and `node_b` of `sdf` with `op` ('Fuse', 'Cut', 'Common' or 'XOR').
`node_a="root"` names the root's one branch other than `node_b`.

### `fuse`

```python
fuse(sdf, node_a, node_b, k=0.0, recompute=True)
```

Boolean union of `node_a` and `node_b` on `sdf`.

### `cut`

```python
cut(sdf, node_a, node_b, k=0.0, recompute=True)
```

Boolean subtraction (`node_a - node_b`) on `sdf`.

### `common`

```python
common(sdf, node_a, node_b, k=0.0, recompute=True)
```

Boolean intersection of `node_a` and `node_b` on `sdf`.

### `xor`

```python
xor(sdf, node_a, node_b, recompute=True)
```

Boolean XOR on `sdf`: what is in `node_a` or `node_b` but not in both. Always sharp.

### `add_modifier`

```python
add_modifier(sdf, mod_type, node_id=None, params=None, recompute=True, **extra_params)
```

Add a modifier node (`mod_type`) to a branch (`node_id`) or the whole part (`node_id=None`).
`params` and `extra_params` update the node type's default params.

### `add_heightmap_modifier`

```python
add_heightmap_modifier(sdf, node_id=None, params=None, recompute=True, **extra_params)
```

Add a heightmap modifier node to a branch or the whole part.

### `add_twist_modifier`

```python
add_twist_modifier(sdf, node_id=None, params=None, recompute=True, **extra_params)
```

Add a twist modifier node to a branch or the whole part.

### `add_bend_modifier`

```python
add_bend_modifier(sdf, node_id=None, params=None, recompute=True, **extra_params)
```

Add a bend modifier node to a branch or the whole part.

### `add_gravity_well_modifier`

```python
add_gravity_well_modifier(
    sdf,
    node_id=None,
    params=None,
    recompute=True,
    **extra_params,
)
```

Add a gravity well modifier node to a branch or the whole part. `center` and `radius`, when
not given, are fitted to the shape; `strength` is from -1 (push) to 1 (pull).

### `add_lattice_modifier`

```python
add_lattice_modifier(sdf, node_id=None, params=None, recompute=True, **extra_params)
```

Add a lattice modifier node to a branch or the whole part.

### `add_array_modifier`

```python
add_array_modifier(sdf, node_id=None, params=None, recompute=True, **extra_params)
```

Add an array modifier node to a branch or the whole part.

### `add_panel_modifier`

```python
add_panel_modifier(sdf, node_id=None, params=None, recompute=True, **extra_params)
```

Add a panel modifier node to a branch or the whole part.

## Noise, Clamp & Displace

### `add_random_per_copy`

```python
add_random_per_copy(sdf, variants=4, seed=0, min=0.0, max=1000.0, recompute=True)
```

Add a Random per Copy node: one of `variants` random values for each copy of an Array put
on the branch later. Give its id to `add_noise(shift=...)` for a different pattern per copy,
or to `add_displace` as `vector` or `value` to move or resize the copies.

**Arguments:**

- `sdf`: The SDF part object.
- `variants`: How many different copies there are.
- `seed`: Another seed shuffles the copies.
- `min, max`: The range of the values, in mm.
- `recompute`: Whether to recompute `sdf`.

**Returns:** The node's id. Nothing is wired out of it yet.

### `add_noise`

```python
add_noise(sdf, dims=3, noise_type='Perlin', shift=None, recompute=True, **params)
```

Add a noise node to `sdf`. It outputs a value, not a shape: wire it into `add_displace`
or `add_clamp` (see the module docstring).

**Arguments:**

- `sdf`: The SDF part object.
- `dims`: 3 for Noise 3D (varies with depth, wraps curved surfaces) or 2 for Noise 2D (constant along its direction: a pattern stamped through the part).
- `noise_type`: One of `NOISE_TYPES`.
- `shift`: Id of an `add_random_per_copy` node: each copy of an Array then shows another part of the pattern.
- `recompute`: Whether to recompute `sdf`.
- `**params`: The node's params (`mode` from `NOISE_MODES[noise_type]`, `metric`, `seed`, `scale`, `amplitude`, `detail`, `roughness`, `lacunarity`, `distortion`, `randomness`, `offset`, `gain`, `exponent`, `center`, `direction`, `roll`).

**Returns:** The new node's id. Nothing is wired out of it yet.

**Raises:**

- `ValueError`: `dims`, `noise_type`, `mode` or a param name is invalid. Nothing is written.

### `add_clamp`

```python
add_clamp(
    sdf,
    value_node,
    min=-1.0,
    max=1.0,
    smooth=0.0,
    socket='Value',
    recompute=True,
)
```

Add a Clamp node fed by the noise (or Clamp) node `value_node`. Flattens the value into
plateaus at `min` and `max`; wire it into `add_displace`, where Cut or Intersect on a clamped
value carves foam and caves.

**Arguments:**

- `sdf`: The SDF part object.
- `value_node`: Id of the node whose output is clamped.
- `min, max`: The floor and ceiling, in the value's units (mm).
- `smooth`: mm over which the corners are rounded (0 for hard corners).
- `socket`: "Value" or "Vector": which output of `value_node` is clamped (per component for a vector).
- `recompute`: Whether to recompute `sdf`.

**Returns:** The Clamp node's id. Its output of the same name as `socket` carries the result.

**Raises:**

- `ValueError`: `socket` is invalid or `value_node` is not in the graph.

### `add_displace`

```python
add_displace(
    sdf,
    node_id=None,
    value=None,
    vector=None,
    strength=1.0,
    recompute=True,
    **params,
)
```

Add a Displace on top of a branch of `sdf`: it pushes the surface by a spatial value.

**Arguments:**

- `sdf`: The SDF part object.
- `node_id`: The branch to displace (its node id), or None for the whole part.
- `value`: Id of a noise or Clamp node; the surface moves along the node's arrow by `strength * value`.
- `vector`: Id of a noise or Clamp node whose Vector output moves the surface along all three axes. Wins over `value` when both are given.
- `strength`: Multiplier of the value (1.0).
- `recompute`: Whether to recompute `sdf`.
- `**params`: `combine_mode` (one of `COMBINE_MODES`, "Displace"), `smooth_k` (0.0), `threshold` (0.0, used by Cut, Intersect and Union).

**Returns:** The Displace node's id.

**Raises:**

- `ValueError`: neither `value` nor `vector` is given, a node is not in the graph, a param name is unknown, or `node_id` cannot take a modifier. Nothing is written.

### `add_color_ramp`

```python
add_color_ramp(sdf, node_id, value, stops, min=-1.0, max=1.0, shift=(), recompute=True)
```

Colour a branch of `sdf` by a spatial value, such as wood grain from a Wave noise. The
shape does not change; the colours multiply the base colour of its primitives' materials.

**Arguments:**

- `sdf`: The SDF part object.
- `node_id`: The branch to colour.
- `value`: Id of a noise, Clamp or `add_random_per_copy` node.
- `stops`: 2 to 8 `(position, (r, g, b))`, all numbers from 0 to 1.
- `min, max`: The values at the ramp's start and end.
- `shift`: Ids of more value nodes added to the position (1 is the whole ramp): a finer noise, or an `add_random_per_copy` node for another shade per copy of an Array.
- `recompute`: Whether to recompute `sdf`.

**Returns:** The Color Ramp node's id.

**Raises:**

- `ValueError`: bad stops, or a node is not in the graph. Nothing is written.

### `add_noise_modifier`

```python
add_noise_modifier(
    sdf,
    node_id=None,
    dims=3,
    noise_type='Perlin',
    noise=None,
    displace=None,
    recompute=True,
)
```

Add Noise, as the Add Noise button does: a Displace on top of branch `node_id` of `sdf`
(None: the whole part) with a Noise 2D (`dims=2`) or 3D node wired into its Value socket, as
one "Add Noise" undo step. The noise is centred on the branch's primitive origin unless
`noise` gives a `center`.

**Arguments:**

- `sdf`: The SDF part object.
- `node_id`: The branch to displace (its node id), or None for the whole part.
- `dims`: 3 for Noise 3D, 2 for Noise 2D.
- `noise_type`: One of `NOISE_TYPES`.
- `noise`: The noise node's params (`mode`, `seed`, `scale`, `amplitude`, `center`, ...; see `add_noise`). Not `noise_type`: pass that as its own argument.
- `displace`: The Displace node's params (`strength`, `combine_mode`, `smooth_k`, `threshold`).
- `recompute`: Whether to recompute `sdf`.

**Returns:** (displace_id, noise_id).

**Raises:**

- `ValueError`: `sdf` is not an SDF part, `noise` holds `noise_type`, or as `add_noise` and `add_displace`. Nothing is written.

## 2D Shapes & SVG

### `create_shape_2d`

```python
create_shape_2d(
    node_type,
    params=None,
    name='Shape2D',
    placement=None,
    doc=None,
    recompute=True,
)
```

Create a 2D Design graph object for `node_type`.

### `create_2d_rectangle`

```python
create_2d_rectangle(
    width=100.0,
    height=60.0,
    center=(0.0, 0.0),
    filled=True,
    name='Rectangle2D',
    placement=None,
    doc=None,
    recompute=True,
)
```

Create a 2D rectangle Design shape object.

### `create_2d_circle`

```python
create_2d_circle(
    radius=25.0,
    center=(0.0, 0.0),
    filled=True,
    name='Circle2D',
    placement=None,
    doc=None,
    recompute=True,
)
```

Create a 2D circle Design shape object.

### `create_2d_polygon`

```python
create_2d_polygon(
    radius=30.0,
    sides=6,
    center=(0.0, 0.0),
    angle_deg=0.0,
    filled=True,
    name='Polygon2D',
    placement=None,
    doc=None,
    recompute=True,
)
```

Create a 2D regular polygon Design shape object.

### `create_2d_star`

```python
create_2d_star(
    outer_radius=35.0,
    inner_radius=15.0,
    points=5,
    center=(0.0, 0.0),
    angle_deg=90.0,
    filled=True,
    name='Star2D',
    placement=None,
    doc=None,
    recompute=True,
)
```

Create a 2D star Design shape object.

### `create_2d_ellipse`

```python
create_2d_ellipse(
    rx=50.0,
    ry=30.0,
    center=(0.0, 0.0),
    filled=True,
    name='Ellipse2D',
    placement=None,
    doc=None,
    recompute=True,
)
```

Create a 2D ellipse Design shape object.

### `create_2d_rounded_rectangle`

```python
create_2d_rounded_rectangle(
    width=100.0,
    height=60.0,
    corner_radius=8.0,
    center=(0.0, 0.0),
    faceted=False,
    arc_steps=6,
    filled=True,
    name='RoundedRectangle2D',
    placement=None,
    doc=None,
    recompute=True,
)
```

Create a 2D rounded rectangle Design shape object.

### `create_2d_text`

```python
create_2d_text(
    text='Design',
    height=20.0,
    center=(0.0, 0.0),
    angle_deg=0.0,
    filled=False,
    name='Text2D',
    placement=None,
    doc=None,
    recompute=True,
    **extra_params,
)
```

Create a 2D text Design shape object. The letters are outlines of a common font of this
computer, which can be extruded; `font_path="..."` names a font file, and
`font_mode="hershey"` gives single-line letters for engraving.

### `create_2d_banner`

```python
create_2d_banner(
    width=160.0,
    height=50.0,
    preset='ribbon',
    center=(0.0, 0.0),
    angle_deg=0.0,
    filled=False,
    name='Banner2D',
    placement=None,
    doc=None,
    recompute=True,
    **extra_params,
)
```

Create a 2D banner/plaque Design shape object.

### `create_2d_vine`

```python
create_2d_vine(
    guide,
    preset='classic_ivy',
    output_mode='silhouette',
    seed=0,
    name='Vine2D',
    placement=None,
    doc=None,
    recompute=True,
    **extra_params,
)
```

Create a 2D vine Design shape object along `guide` (object or object Name).

### `shape_2d_to_curves`

```python
shape_2d_to_curves(shape, recompute=True)
```

One editable curve per loop of the 2D shape `shape`, with as few points as its corners
and arcs need; the 2D shape is hidden. Returns the list of curves.

**Raises:**

- `ValueError`: `shape` is not a 2D shape, or it draws no outline.

### `add_2d_op`

```python
add_2d_op(shape_obj, op_type, params=None, recompute=True)
```

Insert a 2D operation node (`op_type`) into `shape_obj`'s graph.

### `offset_2d`

```python
offset_2d(shape_obj, distance=2.0, recompute=True, **extra_params)
```

Offset a 2D Design shape object by `distance`.

### `fillet_2d`

```python
fillet_2d(
    shape_obj,
    at,
    radius=2.0,
    fillet_type='normal',
    hit_radius=5.0,
    recompute=True,
)
```

Fillet the corner of 2D shape `shape_obj` nearest `at` (x, y in its own frame) with
`radius` and `fillet_type` ('normal', 'dog_bone', 't_bone'); at an existing fillet arc,
remove it. A primitive becomes an editable path. Raises ValueError when nothing is there.

### `cutter_paths_2d`

```python
cutter_paths_2d(shape_obj, cutters)
```

The wires of the objects `cutters` as line paths in `shape_obj`'s own 2D frame.

### `trim_2d`

```python
trim_2d(shape_obj, at, cutters=(), auto_rejoin=True, hit_radius=3.0, recompute=True)
```

Trim the segment of 2D shape `shape_obj` nearest `at` (x, y in its own frame) back to
where it crosses its own paths or the objects `cutters` (never changed). With
`auto_rejoin`, touching ends join again. Raises ValueError when nothing is there.

### `fit_curves_2d`

```python
fit_curves_2d(shape_obj, tolerance=0.1, recompute=True, **extra_params)
```

Fit smooth curves to a 2D Design shape object.

### `import_svg`

```python
import_svg(path, placement=None, doc=None, recompute=True)
```

One 2D shape per layer of the SVG file at `path`, in mm; the page's lower left corner is
at `placement`'s origin. Each is labelled with its layer's name, or the file's when the
drawing has no layers. Returns the list of objects.

**Raises:**

- `ValueError`: not a readable SVG file, or it draws nothing.
- `OSError`: the file can't be opened.

### `export_svg`

```python
export_svg(layers, path)
```

Export `(layer_name, shapes)` pairs to an SVG file.

## Cage, Voxel & Brush

### `create_cage`

```python
create_cage(curves, sign_mode='winding', part=None, doc=None, recompute=True)
```

Create a Cage SDF node from a sequence of boundary curve objects. Returns `(sdf, node_id)`.

### `add_deform_cage`

```python
add_deform_cage(sdf, node_id, recompute=True)
```

Wrap `node_id` of `sdf` in a Cage Deform modifier. Returns `mod_id`.

### `create_cage_mesh`

```python
create_cage_mesh(vertices, faces, part=None, doc=None, smooth=True, recompute=True)
```

A Cage node from a closed control mesh. Returns `(sdf, node_id)`.

**Arguments:**

- `vertices`: (x, y, z) points, in the part's coordinates.
- `faces`: lists of 3 or 4 vertex indices, counter-clockwise seen from outside.
- `part`: SDF part to join, or None for a new one.
- `smooth`: True bends the edge handles so neighbouring patches flow into each other; False gives straight edges.

**Raises:**

- `ValueError`: a bad, open or inward-wound mesh, or more than MAX_CAGE_FACES faces (`CageBudgetError`).

### `create_box_cage`

```python
create_box_cage(
    size=(20.0, 20.0, 20.0),
    center=(0.0, 0.0, 0.0),
    part=None,
    doc=None,
    recompute=True,
)
```

A 6-quad box cage with straight edges; `("smooth",)` in `edit_cage` rounds it.
Returns `(sdf, node_id)`.

### `create_sphere_cage`

```python
create_sphere_cage(
    radius=10.0,
    center=(0.0, 0.0, 0.0),
    part=None,
    doc=None,
    recompute=True,
)
```

An 8-triangle sphere cage (the tool's sphere net). Returns `(sdf, node_id)`.

Loop cut needs quads: `("subdivide", 1)` turns it into 24 quads first.

### `lathe_cage`

```python
lathe_cage(
    profile,
    segments=8,
    center=(0.0, 0.0, 0.0),
    part=None,
    doc=None,
    smooth=True,
    creases=None,
    recompute=True,
)
```

A closed cage turned about the Z axis through `center`. Returns `(sdf, node_id)`.

**Arguments:**

- `profile`: (radius, z) pairs from the bottom up. Radius 0 is allowed only at the two ends (a point); an end with a radius is capped with a disc.
- `segments`: faces around, 3 or more. An even number of 6 or more caps with quads (segments / 2 each); 4 with one quad; an odd number with triangles.
- `smooth`: round the edges, as `create_cage_mesh`.
- `creases`: profile indices whose ring stays a crisp rim; None means the capped ends.

Faces: (len(profile) - 1) * segments plus the caps; at most MAX_CAGE_FACES (8 segments
and 7 bands with both caps are exactly 64).

### `describe_cage`

```python
describe_cage(sdf, node_id)
```

The control mesh of Cage or Cage Deform node `node_id`, for picking elements.

Returns a dict of lists: `vertices` [x, y, z]; `faces` (vertex indices); `face_centres`
and `face_normals` (of the corners); `edges` (vertex pairs, the numbering the edit steps
use); `sharpness` and `straight` per edge.

### `edit_cage`

```python
edit_cage(sdf, node_id, *steps, recompute=True)
```

Run edit `steps` on Cage node `node_id`, as one undo step. All or nothing: a refused
step raises and writes nothing.

Steps (tuples):

```text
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
```

`faces`, `vertices` and `edges` are an index, a list of indices, "all", "last" (what the
previous step made or moved), {"normal": (x, y, z), "within": degrees} or
{"box": ((x0, y0, z0), (x1, y1, z1))} (element centres). An edge is also a
(vertex, vertex) tuple. Indices are those of `describe_cage` at that step: topology
steps renumber.

**Raises:**

- `ValueError`: not a Cage node, a bad step, a selector matching nothing, or a topology or face budget refusal (`CageTopologyError`, `CageBudgetError`).

### `edit_deform_cage`

```python
edit_deform_cage(sdf, mod_id, *steps, recompute=True)
```

`edit_cage` for Cage Deform node `mod_id` (from `add_deform_cage`): moving its control
points bends the shape inside. One undo step.

Steps are `edit_cage`'s without "extrude" and "smooth". "loop_cut" adds divisions to the
deform cage without changing the shape: a box cage cut once across each axis has 24 faces.

### `create_voxel_field`

```python
create_voxel_field(part=None, doc=None, recompute=True, **params)
```

Create a Voxel Field SDF node on `part` (or a new part). Returns `(sdf, node_id)`.

### `convert_to_voxel_field`

```python
convert_to_voxel_field(sdf, node_id=None, recompute=True, **params)
```

Bake `sdf` (or `node_id`) into a Voxel Field (`bake` modifier). Returns `mod_id`.

### `convert_to_brush`

```python
convert_to_brush(sdf, name='Brush', resolution=32, node_id=None)
```

Sample `sdf` (or `node_id`) into a `SculptBrush` and save it to the brush library.

### `sculpt`

```python
sculpt(
    part,
    points,
    brush='Sphere',
    node_id=None,
    radius=10.0,
    size=0.5,
    strength=None,
    falloff=None,
    spacing=None,
    mode=None,
    project=True,
    jitter=None,
    follow=None,
    seed=0,
    resolution=None,
    recompute=True,
    depth=None,
    loft=None,
)
```

Sculpt SDF part `part` with a brush: one call is one stroke and one undo step.

**Arguments:**

- `part`: The SDF part.
- `points`: A point, a polyline (dabs along it at the brush's spacing), or a list of polylines (separate marks, journaled as one stroke). World coordinates, mm.
- `brush`: A brush library name, or a SculptBrush.
- `node_id`: The shape (branch) to sculpt; None sculpts the whole part.
- `radius`: Brush radius, mm.
- `size`: Stamp size as a fraction of the radius (the stamp box is 4 * radius * size).
- `strength, falloff, spacing, jitter, follow`: None takes the brush's own value. With "Smooth", strength is how much one pass does.
- `mode`: "Deposit", "Carve" or "Smooth"; None takes the brush's own.
- `project`: Move every dab onto the surface first. A polyline that comes back over itself goes on top of itself, or with "Carve" deeper; the others in `points` it passes through.
- `seed`: Seed of the jitter.
- `resolution`: Voxels per side (int or 3 ints, at most 256) of the new layer a voxel brush makes. The strokes of an analytic brush (every built-in one) have no voxels.
- `recompute`: Recompute the document afterwards.
- `depth`: How far a dab stands out of the surface (Deposit) or cuts into it (Carve), mm: the brush keeps its shape and is moved in or out. None takes the brush's own, else puts its middle on the surface.
- `loft`: True sweeps the brush along each polyline, one smooth body; False leaves a row of marks, `spacing` apart. None takes the brush's own. Only for analytic brushes.

**Returns:** The id of the node that holds the stroke.

**Raises:**

- `ValueError`: unknown brush or mode, a bad resolution, or a branch that cannot be sculpted.

## SDF Conversion, Slicing, CAM & Subgraph Copy

### `convert_shape_to_sdf`

```python
convert_shape_to_sdf(obj, part=None, doc=None, recompute=True)
```

Convert a FreeCAD Part/B-Rep `obj` into an SDF node on `part` (or a new part).

### `slice_sdf`

```python
slice_sdf(sdf, z=0.0, node_id=None)
```

Slice `sdf`, or its shape `node_id` with what is cut from it and fused to it, at height
`z` and return the traced contour polylines.

### `cam_profile_sdf`

```python
cam_profile_sdf(sdf, tool_diameter=3.0, z_level=0.0, node_id=None, **extra_params)
```

Build a one-level CAM profile Path.Path around `sdf` (or `node_id`) at `z_level`.
`extra_params` go to sdf_cam.build_cam_path (e.g. start_depth, step_down, feed_rate).

### `cam_cleanout`

```python
cam_cleanout(
    sdf,
    tool=None,
    tool_diameter=None,
    node_id=None,
    job=None,
    doc=None,
    create_object=False,
    **params,
)
```

Rough `sdf` (or its node `node_id`) with a flat bit: the CNC panel's Flat Cleanout.

`tool` is a FreeCAD ToolBit, a `ToolSpec` or a `BitProfile`; None is a flat bit of
`tool_diameter` mm (6.35). `params` are the panel's values by the names of
`core/cam/operations.py` (`start_depth`, `final_depth`, `step_down`, `step_over`,
`stock_to_leave`, `feed_rate`...); the rest come from the part and the tool. Returns the
`Path.Path`, or with `create_object` (CAM Job, operation), into `job` or a new one.

### `cam_smooth`

```python
cam_smooth(
    sdf,
    tool=None,
    tool_diameter=None,
    node_id=None,
    job=None,
    doc=None,
    create_object=False,
    **params,
)
```

Finish `sdf` with a ball bit: the CNC panel's Ball Smoothing. As `cam_cleanout`; the default
bit is a 3.175 mm ball, and `scallop_height`, `raster_angle` and `cross_pass` apply.

### `copy_subgraph`

```python
copy_subgraph(part, doc=None, recompute=True)
```

Create an independent copy of `part` in the Subgraphs folder.

## Work planes, Export & Raw Graphs

### `create_workplane`

```python
create_workplane(
    origin=(0.0, 0.0, 0.0),
    normal=(0.0, 0.0, 1.0),
    length=100.0,
    width=100.0,
    name='WorkPlane',
    doc=None,
    recompute=True,
)
```

Create a `FldWorkPlane` document object at `origin`, its +Z turned onto `normal`.

### `sdf_to_shape`

```python
sdf_to_shape(
    sdf,
    cell_size=None,
    algorithm=None,
    doc=None,
    decimate=True,
    deduplicate=True,
)
```

Mesh an SDF part into a `Part::Feature` shape. `decimate` and `deduplicate` are the
SDF to Shape dialog's two boxes.

### `create_sdf_graph`

```python
create_sdf_graph(graph, name='SDFPart', placement=None, doc=None, recompute=True)
```

Create an SDF graph object from a raw node-graph dict.

### `create_geometry_graph`

```python
create_geometry_graph(graph, name='Geometry', placement=None, doc=None, recompute=True)
```

Create a geometry graph object (curve, points, or shape_2d) from a raw node-graph dict.

## Materials

### `add_library_material`

```python
add_library_material(name, label=None, doc=None)
```

A copy of the ready-made material `name` ("Jade", "Walnut", "Clear Glass", ...) in the
document: a Material object like any other. A document that has one unchanged under that name
gives that one again. `core/graph/material_library.LIBRARY` lists them. Raises ValueError for a
name it doesn't have.

### `add_material`

```python
add_material(
    name='Material',
    color=None,
    roughness=None,
    metallic=None,
    graph=None,
    preset=None,
    doc=None,
    **output,
)
```

A new Material object: a node graph that gives shapes their look, computed for every
pixel. `color` (RGB 0..1), `roughness` and `metallic` (0..1) set its Material Output; what is
left out comes from the built-in material `preset` ("clay", "metal", ...). `output` may hold:

- `subsurface` (0..1): light travels about `subsurface_depth` mm inside, red, green and blue
  in the shares of `subsurface_color`.
- `transmission` (0..1): light goes through, bent by the index of refraction `ior`, and takes
  `color` on over `transmission_depth` mm (0: at the surface).
- `emission` (RGB): light it gives off, times `emission_strength`.

Or give a whole `graph` (`core/graph/material_nodes.py`), with noise, patterns and image
textures. Give the material to shapes with `set_material(sdf, node_ids, material)`. Raises
ValueError for an unknown preset or setting, or a graph that can't be computed.

### `edit_material`

```python
edit_material(material, color=None, roughness=None, metallic=None, label=None, **output)
```

Change Material object `material`: its name in the material lists (`label`) and what its Material
Output holds (`output` as for `add_material`); None keeps a value. An input that is wired in the material's graph takes the
wire, not the number. Every shape that uses it changes. Raises ValueError as `add_material`.

### `set_material`

```python
set_material(sdf, node_ids, material, recompute=True)
```

Give each node of `node_ids` (put it on primitives, not Boolean nodes) `material`: a
Material object (`add_material`), or the name of a built-in one ("studio", "gold", ...). A
node whose Material input is wired gets it through the Parameter node on that wire.

## Recording & logging

### `start_recording`

```python
start_recording()
```

Start recording what is done in Fields (input in the 3D view, menus, panels, undo steps,
warnings) and a copy of the active document, for a bug report: what the Record Session button
does. Returns the folder it is written to, or that of the
recording already open. Needs FreeCAD's window. Raises RuntimeError when it can't start; the
Report view says why.

### `stop_recording`

```python
stop_recording()
```

Stop recording. Returns the finished recording's folder, or None when none was open.

### `is_recording`

```python
is_recording()
```

Whether a recording is open.

### `set_logging`

```python
set_logging(debug=None, log_file=None, **categories)
```

Change what Fields logs; the same switches as in Fields Settings, kept between sessions.
None leaves one as it is.

**Arguments:**

- `debug`: Show debug messages in the Report view.
- `log_file`: Write every message to `Fields.log`; errors are written in any case.
- `categories`: Debug messages by subject, True or False: `general`, `render`, `cage`, `sdf`, `tools`, `input`, `keys`. They show only while `debug` is on.

**Returns:** The switches as they are now: {"debug", "log_file", "path" of the file, "categories"}.

## Whole parts

### `combine_parts`

```python
combine_parts(part_a, part_b, op='Fuse', doc=None, recompute=True)
```

New part fusing ("Fuse"), cutting ("Cut"), intersecting ("Common") or XORing
("XOR") two parts.

Both parts move into the Subgraphs folder, hidden. Returns (part, Boolean id).

### `fuse_parts`

```python
fuse_parts(parts, doc=None, recompute=True, op='Fuse')
```

New compound part fusing every part of `parts` (two or more), or combining them by XOR
(`op="XOR"`). Returns (part, Boolean id).

### `cut_with_part`

```python
cut_with_part(targets, cutter, op='Cut', doc=None, recompute=True)
```

Live cut ("Cut") or intersect ("Common") each target with part `cutter`:
moving or editing the cutter re-cuts. Returns [(target, [Boolean ids])].

## Noise in depth

A noise node outputs a spatial value, not a shape. Displace pushes a part's surface by that
value. Clamp holds a value between a floor and a ceiling. Build them in three calls, then
read the part's field to check the result.

```python
import FreeCAD
from freecad.fields.api import *

doc = FreeCAD.newDocument()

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
```

### Types, modes and parameters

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
