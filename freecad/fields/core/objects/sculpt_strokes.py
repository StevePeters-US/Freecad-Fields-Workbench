# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/objects/sculpt_strokes.py

One sculpt stroke, for the brush tool and api.sculpt alike: find or add the sculpt layer,
open it, place dabs, and finish the stroke. Positions and lengths given to the dab functions
are in the layer's own param frame.

The strokes of an analytic brush go into a `sculpt_strokes` node, which keeps the dabs themselves
(`dab_layer`): no voxels. Smooth relaxes all that is under it, in a `sculpt_smooth` node, which keeps
its dabs too (`smooth_layer`). A voxel brush stamps the grid of a `sculpt_layer` node.
"""
import json
import math
from functools import partial
from types import SimpleNamespace

import numpy as np

import FreeCAD

from freecad.fields.core import fld_logger
from freecad.fields.core.sdf.sdf.sculpt_brush import dab_smooth_k
from freecad.fields.core.sdf.sdf_field import _transform_grid

MODES = ("Deposit", "Carve", "Smooth")
MODE_TO_SCULPT = {"Deposit": "Additive", "Carve": "Subtractive"}

DEFAULT_RESOLUTION = 64      # voxels per side of a new layer
MAX_RESOLUTION = 256         # voxels per side
MIN_DAB_STEP = 0.2           # mm between dabs, at least
NORMAL_SPAN = 0.3            # normal sample half-width, as a fraction of the radius
JITTER_SIZE_LOSS = 0.4       # largest size reduction at jitter 1
OFF_BRUSH = 1.3              # a brush this many of its reaches from a dab has moved off it


def dab_step(spacing, radius):
    """Distance between dabs, mm."""
    return max(float(spacing) * float(radius), MIN_DAB_STEP)


def lofts(brush, gap, radius, size):
    """True when a dab `gap` mm from the last one of its stroke is lofted to it: not over a jump, as
    from the edge of a shape to what is behind it."""
    return brush.loft and gap <= max(3.0 * dab_step(brush.spacing, radius), 2.0 * float(radius) * float(size))


# ── Orientation ──────────────────────────────────────────────────────────────

def dab_axes(normal, direction=None, turn=0.0):
    """(x, y, z) unit axes of a dab: z along `normal`, x along `direction` projected into the
    tangent plane (any stable tangent when there is none), turned `turn` radians about z."""
    z = np.asarray(normal, dtype=np.float64)
    length = np.linalg.norm(z)
    z = z / length if length > 1e-9 else np.array([0.0, 0.0, 1.0])
    t = np.zeros(3) if direction is None else np.asarray(direction, dtype=np.float64)
    t = t -np.dot(t, z) * z
    if np.linalg.norm(t) <= 1e-6:
        ref = np.array([1.0, 0.0, 0.0]) if abs(z[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
        t = ref - np.dot(ref, z) * z
    x = t / np.linalg.norm(t)
    x = math.cos(turn) * x + math.sin(turn) * np.cross(z, x)
    return x, np.cross(z, x), z


def dab_rotation(normal, direction=None, follow=True, turn=0.0):
    """The rotation of one dab's stamp, or None when it is not rotated. With `follow` the
    brush's +Z goes along `normal` and +X along `direction`; without it only the `turn`
    about the normal applies."""
    x, y, z = dab_axes(normal, direction, turn)
    if follow:
        return FreeCAD.Rotation(FreeCAD.Vector(*x), FreeCAD.Vector(*y), FreeCAD.Vector(*z), "ZXY")
    if turn:
        return FreeCAD.Rotation(FreeCAD.Vector(*z), math.degrees(turn))
    return None


def dab_jitter(jitter, rng):
    """(turn in radians, size factor) of one jittered dab; (0, 1) without jitter."""
    j = min(max(float(jitter), 0.0), 1.0)
    if j <= 0.0 or rng is None:
        return 0.0, 1.0
    turn = (rng.random() - 0.5) * 2.0 * math.pi * j
    return turn, 1.0 - JITTER_SIZE_LOSS * j * rng.random()


def surface_normals(field, points, span):
    """Unit normals (N, 3) of `field` at `points` by central differences of half-width `span`."""
    pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    offsets = np.vstack([sign * span * np.eye(3)[axis] for axis in range(3) for sign in (1.0, -1.0)])
    samples = (pts[:, None, :] + offsets[None, :, :]).reshape(-1, 3)
    values = np.asarray(field.evaluate_grid(samples), dtype=np.float64).reshape(len(pts), 6)
    grad = values[:, 0::2] - values[:, 1::2]
    length = np.linalg.norm(grad, axis=1)
    flat = length <= 1e-9
    grad[flat] = (0.0, 0.0, 1.0)
    length[flat] = 1.0
    return grad / length[:, None]


def project_to_surface(field, points, span=0.05, iterations=8):
    """`points` (N, 3) moved onto the zero level of `field` by Newton steps along its gradient."""
    pts = np.array(points, dtype=np.float64).reshape(-1, 3)
    for _ in range(iterations):
        values = np.asarray(field.evaluate_grid(pts), dtype=np.float64)
        if np.all(np.abs(values) < 1e-4):
            break
        pts = pts - values[:, None] * surface_normals(field, pts, span)
    return pts


# ── Layer and surface ────────────────────────────────────────────────────────

def _graph(target):
    return json.loads(getattr(target, "FieldGraphJson", "") or "{}")


def _stack(graph, node_id):
    from freecad.fields.core.graph.branch_graph import ROOT_ID, branch_stack, part_stack
    return part_stack(graph) if node_id == ROOT_ID else branch_stack(graph, node_id)


def _compile(target, graph, node_id, top_id, frozen_grids=None):
    """The field of node `top_id`, in the frame a layer on branch `node_id` works in."""
    from freecad.fields.core.graph.branch_graph import ROOT_ID
    from freecad.fields.core.graph.field_compiler import compile_branch, compile_field_graph
    from freecad.fields.core.graph.sdf_parts import part_context
    ctx = part_context(target)
    ctx.frozen_grids = frozen_grids
    if node_id == ROOT_ID:
        if top_id is None:
            return compile_field_graph(graph, ctx).field
        return compile_branch(graph, top_id, ctx).field
    # carries={}: the layer sits on top of the branch, so its grid is in the branch's frame
    # (param_transform), not in the part frame the carried branch top is built in.
    return compile_branch(graph, top_id, ctx, carries={}).field


def surface_field(target, node_id):
    """The field a stroke on branch `node_id` draws on: the top of its stack."""
    graph = _graph(target)
    stack = _stack(graph, node_id)
    return _compile(target, graph, node_id, stack[-1] if stack else None)


def frozen_grid(grid):
    """A copy of layer grid `grid` that a stroke's dabs don't reach."""
    from freecad.fields.core.sdf.sdf.voxel_field import SdfVoxelField
    return SdfVoxelField(size=tuple(grid.size), resolution=tuple(grid.resolution), data=grid.data.copy(),
                         interpolation=grid.interpolation, placement=grid.placement)


def frozen_surface(target, node_id, layer_id, storage_key, grid):
    """The surface as the stroke finds it, in the layer's frame, so the stroke's own dabs don't tilt
    later ones: layer `layer_id` built with `grid` (a `frozen_grid`), or as it is with None, for
    strokes that are not in a grid, before the first dab."""
    return _compile(target, _graph(target), node_id, layer_id, None if grid is None else {storage_key: grid})


def _add_layer(target, node_id, node_type, params):
    """Add a layer node on top of branch `node_id` (ROOT_ID: the whole part); its node id."""
    from freecad.fields.core.graph.branch_graph import ROOT_ID
    from freecad.fields.core.graph.modifier_access import add_modifier_to_branch, add_modifier_to_part
    if node_id == ROOT_ID:
        return add_modifier_to_part(target, node_type, params)
    return add_modifier_to_branch(target, node_id, node_type, params)


def _top_node(graph, node_id):
    """The topmost node on the stack of branch `node_id`, or None."""
    stack = _stack(graph, node_id)
    return next((n for n in graph.get("nodes", []) if stack and n.get("id") == stack[-1]), None)


class LiveStroke:
    """The dabs of a `sculpt_strokes` node while a stroke adds to them: the node builds from these
    (`field_nodes.live_dabs`) until `finish_stroke` writes them into it."""

    def __init__(self, target, layer_id, params):
        from freecad.fields.core.graph.field_nodes import live_dabs_key
        from freecad.fields.core.sdf.sdf.dab_layer import rows_and_index
        self._text = params.get("dabs") or ""
        self.rows, self.index = rows_and_index(self._text)
        self.before = len(self.rows)
        self._settled = self.index      # of all dabs but the last: the next one moves its end
        self._key = live_dabs_key(target, layer_id)

    def __bool__(self):
        """True when a dab was added."""
        return len(self.rows) > self.before

    def add(self, rows):
        """Put `rows` (dab_layer.dab_row) on the shape; returns the (min, max) corners of what
        they can change."""
        from freecad.fields.core.graph.field_nodes import live_dabs
        from freecad.fields.core.sdf.sdf.dab_layer import BLEND, JOIN, DabIndex, Spans
        rows = np.atleast_2d(rows)
        first = max(len(self.rows) - 1, 0)
        self.rows = np.vstack([self.rows, rows])
        spans, but_last = Spans(self.rows), self.rows[:-1]
        if self._settled is not None:
            self._settled = self._settled.grown(but_last, spans)
        elif len(but_last):
            self._settled = DabIndex(but_last, spans)
        self.index = (DabIndex(self.rows, spans) if self._settled is None
                      else self._settled.grown(self.rows, spans))
        live_dabs[self._key] = (self._text, (self.rows, self.index))
        lo, hi = spans.boxes(slice(first, None))
        more = float((rows[:, BLEND] + rows[:, JOIN]).max())
        return (FreeCAD.Vector(*(float(c) - more for c in lo.min(axis=0))),
                FreeCAD.Vector(*(float(c) + more for c in hi.max(axis=0))))

    def drop(self):
        """The node builds from its params again."""
        from freecad.fields.core.graph.field_nodes import live_dabs
        live_dabs.pop(self._key, None)

    def write(self, _target, _graph, node):
        """Put the dabs into `node`, this stroke's in the graph about to be written."""
        from freecad.fields.core.sdf.sdf.dab_layer import encode, remember
        text = node.setdefault("params", {})["dabs"] = encode(self.rows)
        remember(text, self.rows, self.index)
        self.drop()


class LiveSmooth:
    """The dabs of a `sculpt_smooth` node while a stroke adds to them; as LiveStroke."""

    def __init__(self, target, node_id, layer_id, params):
        from freecad.fields.core.graph.field_nodes import live_dabs_key
        from freecad.fields.core.sdf.sdf.smooth_layer import SdfSmoothedField
        self._text = params.get("dabs") or ""
        field = _compile(target, _graph(target), node_id, layer_id)
        if field is None:
            raise ValueError("nothing to smooth: the shape is empty")
        held = isinstance(field, SdfSmoothedField)
        self._source, self.grid = (field.source, field.grid) if held else (field, None)
        self.before = len(self.grid.rows) if held else 0
        self._key = live_dabs_key(target, layer_id)

    def __bool__(self):
        return self.grid is not None and len(self.grid.rows) > self.before

    def add(self, rows):
        """Smooth at `rows` (smooth_layer.dab_row); returns the (min, max) corners of what changes."""
        from freecad.fields.core.graph.field_nodes import live_dabs
        from freecad.fields.core.sdf.sdf.smooth_layer import SmoothGrid, voxel_for
        rows = np.atleast_2d(rows)
        self.grid = (SmoothGrid(self._source, rows, voxel_for(rows[:, 3].min())) if self.grid is None
                     else self.grid.added(self._source, rows))
        live_dabs[self._key] = (self._text, self.grid)
        lo, hi = self.grid.boxes(rows)
        return (FreeCAD.Vector(*(float(c) for c in lo.min(axis=0))),
                FreeCAD.Vector(*(float(c) for c in hi.max(axis=0))))

    drop = LiveStroke.drop

    def write(self, target, graph, node):
        from freecad.fields.core.graph.field_nodes import keep_smoothed, smoothed_key
        from freecad.fields.core.sdf.sdf.dab_layer import encode
        node.setdefault("params", {}).update(dabs=encode(self.grid.rows), voxel=self.grid.voxel)
        self.drop()
        keep_smoothed(smoothed_key(target, node["id"], graph), self.grid)


class OwnTrack:
    """What the stroke being drawn has put down and moved off again. Where it comes back over that, its
    brush stands on it (or, carving, at the bottom of it), as a later stroke's would. What is still under
    the brush doesn't count: it would climb its own dabs. Places and lengths are in the layer's frame."""

    def __init__(self):
        self._at, self._reach, self._dabs = [], [], []
        self._left = 0          # so many of the first dabs the brush has moved off
        self._body = (0, None)  # (of how many dabs, their field)

    def add(self, centre, reach, dab):
        """The brush was put down at `centre` and goes `reach` far from there. `dab`: its `dab_row`, or a
        function that makes its field."""
        self._at.append([float(c) for c in centre])
        self._reach.append(float(reach))
        self._dabs.append(dab)

    def stand(self, place, normal, carve=False):
        """Where the brush goes that is aimed at `place` on the shape as the stroke found it.
        `normal()`: the shape's outward unit normal there."""
        p = np.array([float(c) for c in place])
        while self._left < len(self._at) and (
                np.linalg.norm(p - self._at[self._left]) > OFF_BRUSH * self._reach[self._left]):
            self._left += 1
        if not self._left or self._inside(p[None])[0] > -1e-3:
            return place
        way = np.asarray(normal(), dtype=np.float64) * (-1.0 if carve else 1.0)
        step = max(self._reach[:self._left]) / 16.0
        for k in range(16):             # 16 brushes on top of each other, at most
            far = step * np.arange(32 * k, 32 * (k + 1) + 1)
            inside = self._inside(p + far[:, None] * way)
            out = np.nonzero(inside >= 0.0)[0]
            if len(out):
                j = int(out[0])
                back = inside[j] / max(inside[j] - inside[j - 1], 1e-9) if j else 0.0
                return FreeCAD.Vector(*(p + (far[j] - back * step) * way))
        return place

    def _inside(self, points):
        """Distances to the body of the dabs that were moved off, below 0 inside it."""
        at, reach = np.array(self._at[:self._left]), np.array(self._reach[:self._left])
        lo, hi = points.min(axis=0), points.max(axis=0)
        near = np.nonzero((np.maximum(np.maximum(lo - at, at - hi), 0.0) < 2.0 * reach[:, None]).all(axis=1))[0]
        if not len(near):
            return np.full(len(points), 1e9)
        if not isinstance(self._dabs[0], np.ndarray):
            for i in near:
                if not hasattr(self._dabs[i], "evaluate_grid"):
                    self._dabs[i] = self._dabs[i]()
            return np.min([self._dabs[i].evaluate_grid(points) for i in near], axis=0)
        if self._body[0] != self._left:
            from freecad.fields.core.sdf.sdf.dab_layer import FLAGS, JOIN, LOFTED, SdfDabLayerField
            from freecad.fields.core.sdf.sdf.sphere import SdfSphereField
            rows = np.array(self._dabs[:self._left])
            rows[:, FLAGS] = rows[:, FLAGS].astype(int) & LOFTED        # a groove's body, as if it was added
            rows[:, JOIN] = 0.0
            nothing = SdfSphereField(FreeCAD.Vector(1e7, 0, 0), 1.0)
            self._body = (self._left, SdfDabLayerField(nothing, rows))
        return self._body[1].evaluate_grid(points)


def strokes_layer(target, node_id):
    """(node id, params) of the `sculpt_strokes` node an analytic brush paints into: the topmost node
    of branch `node_id`, else a new one on top (one undo step, or part of the open one). Deposit
    and Carve strokes share it.

    Raises:
        ValueError: the branch's stack refuses.
    """
    top = _top_node(_graph(target), node_id)
    if top is not None and top.get("type") == "sculpt_strokes":
        return top["id"], top.get("params", {})
    params = {"dabs": ""}
    return _add_layer(target, node_id, "sculpt_strokes", params), params


def smooth_layer_for(target, node_id, radius):
    """(node id, params) of the `sculpt_smooth` node a Smooth stroke of `radius` mm goes into: the
    topmost node of branch `node_id` when its voxels suit the brush, else a new one on top.

    Raises:
        ValueError: the branch's stack refuses.
    """
    top = _top_node(_graph(target), node_id)
    if _takes_smooth(target, top, radius):
        return top["id"], top.get("params", {})
    params = {"dabs": "", "voxel": 0.0}
    return _add_layer(target, node_id, "sculpt_smooth", params), params


def _takes_smooth(target, top, radius):
    """True when a Smooth stroke of `radius` mm goes into the node `top`."""
    from freecad.fields.core.graph.primitive_access import param_transform
    from freecad.fields.core.sdf.sdf.smooth_layer import fits
    if top is None or top.get("type") != "sculpt_smooth":
        return False
    params, frame = top.get("params", {}), param_transform(target, top["id"])
    local = radius if frame is None or frame.is_identity() else frame.local_length(radius)
    return not params.get("dabs") or fits(params.get("voxel") or 1e9, local)


def coming_fields(target, node_id, mode, brush, radius):
    """(the shape in the world, what a stroke asks while it is held or None) as they will be once a
    `mode` stroke of `brush` is on branch `node_id`, for their shaders alone: the stroke is a stand-in.
    None when the stroke needs no shader that the shape does not have. Changes nothing.

    Raises:
        ValueError: the branch's stack refuses, or does not build.
    """
    from freecad.fields.core.graph.branch_graph import ROOT_ID, add_part_modifier, insert_after
    from freecad.fields.core.graph.field_nodes import finished_field, live_dabs, live_dabs_key
    from freecad.fields.core.sdf.sdf import dab_layer, smooth_layer
    smooth = mode == "Smooth"
    if not smooth and not brush.exact:
        return None
    graph = _graph(target)
    top, kind = _top_node(graph, node_id), "sculpt_smooth" if smooth else "sculpt_strokes"
    rows, asked = np.zeros((0, dab_layer.COLUMNS), dtype=np.float32), None
    if smooth and _takes_smooth(target, top, radius):
        return None
    if smooth:
        asked = _compile(target, graph, node_id, top["id"] if top is not None else None)
    else:
        one = dab_layer.dab_row(brush.shape, (0.0, 0.0, 0.0), 1.0, 0.0, 0.0, False, 0.0)
        if top is not None and top.get("type") == kind:
            rows = dab_layer.decode(top.get("params", {}).get("dabs") or "")
            if (rows[:, dab_layer.SHAPE] == one[dab_layer.SHAPE]).any():
                return None
        rows = np.vstack([rows, one])
    if top is not None and top.get("type") == kind and not smooth:
        layer_id = top["id"]
    else:
        node = {"type": kind, "params": {"dabs": ""}}
        graph, layer_id = (add_part_modifier(graph, node) if node_id == ROOT_ID
                           else insert_after(graph, top["id"], node))
    key = live_dabs_key(target, layer_id)
    if key in live_dabs:
        return None                 # a stroke is being painted into it
    live_dabs[key] = (None, smooth_layer.SmoothGrid.blank(radius) if smooth
                      else (rows, dab_layer.DabIndex(rows)))
    try:
        return finished_field(target, node_id, graph=graph), asked
    finally:
        live_dabs.pop(key, None)


def find_or_add_layer(target, node_id, sculpt_mode, smooth_k, resolution=None):
    """(node id, params) of the voxel sculpt layer a stroke writes into.

    The topmost node on the stack of branch `node_id` (ROOT_ID: the whole part) if it is a
    sculpt layer with this `sculpt_mode`, else a new layer on top (one undo step, or part of
    the open one) fitted to the field there. Only the topmost node is reused: dabs written
    into a layer buried under another node are undone or warped by what sits on top.

    Raises:
        ValueError: the branch's stack refuses.
    """
    from freecad.fields.core.graph.branch_graph import new_node_id
    from freecad.fields.core.graph.field_nodes import fitted_voxel_geometry, placement_to_param
    from freecad.fields.core.objects import sculpt_store

    graph = _graph(target)
    top_node = _top_node(graph, node_id)
    if top_node is not None and top_node.get("type") == "sculpt_layer":
        params = top_node.get("params", {})
        if params.get("sculpt_mode", "Additive") == sculpt_mode:
            return top_node["id"], params
    fld = _compile(target, graph, node_id, top_node["id"] if top_node is not None else None)
    if fld is not None:
        size, placement = fitted_voxel_geometry(fld)
    else:
        size, placement = (100.0, 100.0, 100.0), FreeCAD.Placement(FreeCAD.Vector(0, 0, 0), FreeCAD.Rotation())
    params = {
        "sculpt_mode": sculpt_mode,
        "smooth_k": float(smooth_k),
        "size": [float(s) for s in size],
        "resolution": _resolution3(resolution),
        "placement": placement_to_param(placement),
        "stroke_count": 0,
    }
    storage_key = sculpt_store.new_storage_key(target.Name, new_node_id(graph, "sculpt_layer"))
    params["storage_key"] = storage_key
    layer_id = _add_layer(target, node_id, "sculpt_layer", params)
    sculpt_store.set_applied_stroke_count(getattr(target, "Document", None), storage_key, 0)
    return layer_id, params


def _resolution3(resolution):
    if resolution is None:
        resolution = DEFAULT_RESOLUTION
    values = list(resolution) if isinstance(resolution, (list, tuple)) else [resolution] * 3
    if len(values) != 3 or not all(2 <= int(v) <= MAX_RESOLUTION for v in values):
        raise ValueError(f"resolution must be 2..{MAX_RESOLUTION} voxels per side, got {resolution!r}")
    return [int(v) for v in values]


def open_stroke(target, node_id, mode, smooth_k, resolution=None, brush=None, radius=None):
    """Find or add the layer for a `mode` stroke of `brush`, open it and start the stroke. The
    caller holds the transaction.

    Returns a namespace: layer_id, params, frame (the param frame's TransformValue, None when
    identity), stroke (a number that differs from the layer's other strokes'), and what the
    stroke writes into: `live` (a LiveStroke, or for Smooth a LiveSmooth) unless it is a voxel
    brush's, else storage_key and grid, the stroke journaled. The ones that don't apply are None.
    `radius`: how far a Smooth dab goes, mm.

    Raises:
        ValueError: as find_or_add_layer.
    """
    from freecad.fields.core.graph.field_nodes import placement_from_param
    from freecad.fields.core.graph.primitive_access import param_transform
    from freecad.fields.core.objects import sculpt_store

    if mode == "Smooth" or (brush is not None and brush.exact):
        if mode == "Smooth":
            layer_id, params = smooth_layer_for(target, node_id, radius)
            live = LiveSmooth(target, node_id, layer_id, params)
        else:
            layer_id, params = strokes_layer(target, node_id)
            live = LiveStroke(target, layer_id, params)
        frame = param_transform(target, layer_id)
        return SimpleNamespace(
            layer_id=layer_id, params=params, storage_key=None, grid=None, live=live,
            frame=None if frame is None or frame.is_identity() else frame, stroke=live.before)

    layer_id, params = find_or_add_layer(target, node_id, MODE_TO_SCULPT[mode], smooth_k, resolution)
    storage_key = params.get("storage_key") or f"{target.Name}_{layer_id}"
    doc = getattr(target, "Document", None) or FreeCAD.activeDocument()
    placement = params.get("placement")
    grid = sculpt_store.grid_for(
        doc, storage_key, params.get("size", [100.0, 100.0, 100.0]),
        params.get("resolution", [DEFAULT_RESOLUTION] * 3), default_fill="far", interpolation="trilinear",
        placement=placement_from_param(placement) if placement else None)
    sculpt_store.begin_stroke(doc, storage_key, grid)
    frame = param_transform(target, layer_id)
    return SimpleNamespace(
        layer_id=layer_id, params=params, storage_key=storage_key, grid=grid, live=None,
        frame=None if frame is None or frame.is_identity() else frame,
        stroke=int(params.get("stroke_count", 0)))


# ── Dabs ─────────────────────────────────────────────────────────────────────

def brush_reach(brush, radius, size):
    """How far a dab of `brush` goes from the middle of it."""
    half = 2.0 * float(radius) * float(size)
    if brush.shape is None:
        return half
    from freecad.fields.core.sdf.sdf import brush_shapes
    return min(2.0 * half * brush_shapes.circumradius(brush.shape), 1.8 * half)


def dab_row(brush, centre, radius, size, strength, falloff, rotation=None, depth=None, normal=None,
            carve=False, join=0.0, lofted=False):
    """One dab of an analytic brush as a row for `LiveStroke.add`; the arguments are `place_dab`'s.
    `join`: the blend between the strokes and the shape, mm; `lofted`: to the dab before (`lofts`)."""
    from freecad.fields.core.sdf.sdf import dab_layer
    middle, width, erode = brush.dab_place(centre, radius, rotation, size, strength, depth, normal, carve)
    return dab_layer.dab_row(brush.shape, middle, width, erode, dab_smooth_k(radius, size, falloff, depth),
                             carve, join, rotation, lofted)


def place_dab(doc, storage_key, grid, brush, centre, radius, size, strength, falloff, rotation=None,
              depth=None, normal=None, carve=False):
    """Stamp `brush` once into the layer grid, growing it if needed.

    Returns (grid, box): the grid to go on with, and the stamp's (min, max) corners, or
    None when the stamp missed the grid. `depth` (with the surface's `normal`): see
    `SculptBrush.dab_place`.
    """
    from freecad.fields.core.objects import sculpt_store
    stamp = brush.stamp_field(centre, radius, rotation=rotation, size=size, strength=strength,
                              depth=depth, normal=normal, carve=carve)
    bb_min, bb_max = stamp.bounding_box()
    grid, grown = sculpt_store.ensure_covers_grid(grid, bb_min, bb_max)
    if grown and doc is not None:
        sculpt_store.put_grid(doc, storage_key, grid)
    sculpt_store.record_dab(doc, storage_key, grid, stamp)
    if grid.stamp_local(stamp, operation="add", smooth_k=dab_smooth_k(radius, size, falloff, depth)) is None:
        return grid, None
    if doc is not None:
        sculpt_store.mark_dirty(doc, storage_key)
    return grid, (bb_min, bb_max)


# ── Finishing ────────────────────────────────────────────────────────────────

def abort_stroke(target, storage_key, grid, live=None):
    """Take an open stroke's dabs back out of its layer."""
    from freecad.fields.core.objects import sculpt_store
    if live is not None:
        live.drop()
    else:
        sculpt_store.abort_stroke(getattr(target, "Document", None), storage_key, grid)


def finish_stroke(target, layer_id, storage_key, grid, smooth_k=None, stroke_doc=None,
                  recompute=True, defer=False, live=None):
    """Write the stroke into the layer node: the dabs of `live` (a LiveStroke or LiveSmooth), or without one
    redistance and journal the grid's stroke and count it.

    `stroke_doc`: the document whose open "Sculpt Brush" step this stroke owns; it is
    committed, or aborted when no dab landed or the node write fails. `smooth_k` None keeps
    the node's. `defer` writes the node from a 0 ms timer (inside a Qt event handler).

    Returns False when no dab landed, else True.
    """
    from freecad.fields.core.graph.field_nodes import placement_to_param
    from freecad.fields.core.objects import sculpt_store

    doc = getattr(target, "Document", None)
    if not (sculpt_store.end_stroke(doc, storage_key, grid) if live is None else live):
        if stroke_doc is not None:
            stroke_doc.abortTransaction()   # every dab missed: no step, and no layer a press added
        return False

    def _commit():
        new_count = None
        try:
            graph = _graph(target)
            for n in graph.get("nodes", []):
                if n.get("id") == layer_id and live is not None:
                    live.write(target, graph, n)
                    break
                if n.get("id") == layer_id:
                    params = n.setdefault("params", {})
                    new_count = int(params.get("stroke_count", 0)) + 1
                    params["stroke_count"] = new_count
                    params["size"] = [float(s) for s in grid.size]
                    params["resolution"] = [int(r) for r in grid.resolution]
                    params["placement"] = placement_to_param(grid.placement)
                    if smooth_k is not None:
                        params["smooth_k"] = float(smooth_k)
                    sculpt_store.set_applied_stroke_count(doc, storage_key, new_count)
                    break

            # Inside the stroke's own open "Sculpt Brush" step, which also holds a layer the
            # stroke added (opening a second one here would commit the first early).
            from freecad.fields import api
            api._write_graph(target, graph)
        except BaseException:
            # end_stroke journaled the stroke but the node never counted it: put the
            # count back and take the dabs out, so grid, store and node agree.
            if new_count is not None:
                sculpt_store.set_applied_stroke_count(doc, storage_key, new_count - 1)
            if live is None:
                sculpt_store.discard_last_stroke(doc, storage_key, grid)
            else:
                live.drop()
            proxy = getattr(target, "Proxy", None)
            if proxy is not None:
                proxy._stale = True
            if stroke_doc is not None:
                stroke_doc.abortTransaction()
            raise
        if stroke_doc is not None:
            stroke_doc.commitTransaction()
        target.touch()
        if doc and recompute:
            doc.recompute()

    if defer:
        from PySide import QtCore
        from freecad.fields.tools.fld_base import is_alive

        def _deferred():
            if _deferred not in _unwritten:
                return              # `write_now` was first
            _unwritten.remove(_deferred)
            if not is_alive(doc, target):
                fld_logger.debug("Deferred stroke commit skipped: the document or part has gone")
                if live is not None:
                    live.drop()
                return
            _commit()

        _unwritten.append(_deferred)
        QtCore.QTimer.singleShot(0, _deferred)
    else:
        _commit()
    return True


#: Strokes that have ended and are written by a timer that has not run yet.
_unwritten = []


def write_now():
    """Write the strokes that have ended, before something that builds on them or undoes them: a press
    or Esc that was waiting in the queue comes before their timer."""
    for deferred in list(_unwritten):
        deferred()


# ── Whole strokes from points ────────────────────────────────────────────────

def resample_polyline(points, step, to_end=False):
    """Points every `step` of arc length along `points` (N, 3), the first one included; with
    `to_end` the last one too."""
    pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    if len(pts) < 2:
        return pts
    lengths = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    arc = np.concatenate(([0.0], np.cumsum(lengths)))
    at = np.arange(0.0, arc[-1] + 1e-9, step)
    if to_end and arc[-1] - at[-1] > 0.05 * step:
        at = np.append(at, arc[-1])
    return np.column_stack([np.interp(at, arc, pts[:, a]) for a in range(3)])


def stroke_paths(target, node_id, mode, polylines, brush, radius, size, strength, falloff, spacing,
                 project=True, jitter=0.0, follow=False, seed=0, smooth_k=0.0, resolution=None,
                 recompute=True, depth=None, loft=False):
    """Draw `polylines` (world mm) as one journaled stroke and one undo step. With `project`, a polyline that
    comes back over itself goes on top of itself (OwnTrack), not over the others. `depth`
    (mm, None: the brush's own) is how far the dabs stand out of the surface or cut into it. `loft`:
    the dabs of a polyline are one body (an analytic brush only).

    Returns the sculpt layer's node id.

    Raises:
        ValueError: as find_or_add_layer, or when no dab landed.
    """
    from freecad.fields.core.graph.modifier_access import _open_unless_active
    from freecad.fields.core.sdf.sdf import smooth_layer

    doc = getattr(target, "Document", None)
    owns = doc is not None and hasattr(doc, "openTransaction") and _open_unless_active(doc, "Sculpt Brush")
    stroke = None
    try:
        stroke = open_stroke(target, node_id, mode, smooth_k, resolution, brush, 2.0 * float(radius) * float(size))
        frame, live, rows = stroke.frame, stroke.live, []
        join = frame.local_length(smooth_k) if frame is not None else float(smooth_k)
        local_radius = frame.local_length(radius) if frame is not None else float(radius)
        local_depth = frame.local_length(depth) if frame is not None and depth is not None else depth
        step = dab_step(spacing, radius)

        runs = []
        for line in polylines:
            world = resample_polyline(line, step, to_end=loft)
            if frame is not None:
                local = [frame.local_point(FreeCAD.Vector(*p)) for p in world]
                world = np.array([[v.x, v.y, v.z] for v in local])
            runs.append(world)
        centres = np.vstack(runs)

        normals = None
        if project or follow or jitter > 0.0 or depth is not None:
            # One surface, evaluated for every dab at once, before any dab is placed.
            surface = frozen_surface(target, node_id, stroke.layer_id, stroke.storage_key,
                                     frozen_grid(stroke.grid) if live is None else None)
            if surface is not None:
                if project:
                    centres = project_to_surface(surface, centres, span=max(0.02 * local_radius, 0.01))
                normals = surface_normals(surface, centres, NORMAL_SPAN * local_radius)

        grid, index = stroke.grid, 0
        for number, run in enumerate(runs):
            rng = np.random.default_rng([int(seed), number])
            here = centres[index:index + len(run)]
            track = OwnTrack() if project and normals is not None and mode != "Smooth" else None
            for i, centre in enumerate(here):
                point = FreeCAD.Vector(*centre)
                if track is not None:
                    point = track.stand(point, lambda: normals[index + i], mode == "Carve")
                if mode == "Smooth":
                    rows.append(smooth_layer.dab_row(centre, 2.0 * local_radius * size, strength))
                    continue
                turn, factor = dab_jitter(jitter, rng)
                rotation = None
                if normals is not None and (follow or turn):
                    direction = here[min(i + 1, len(here) - 1)] - here[max(i - 1, 0)]
                    rotation = dab_rotation(normals[index + i], direction, follow, turn)
                normal = None if normals is None else normals[index + i]
                if live is not None:
                    rows.append(dab_row(brush, point, local_radius, size * factor, strength, falloff, rotation,
                                        local_depth, normal, mode == "Carve", join, loft and i > 0))
                    if track is not None:
                        track.add(point, brush_reach(brush, local_radius, size * factor), rows[-1])
                    continue
                if track is not None:
                    track.add(point, brush_reach(brush, local_radius, size * factor), partial(
                        brush.stamp_field, point, local_radius, rotation, size * factor, strength,
                        local_depth, normal, mode == "Carve"))
                grid, _box = place_dab(doc, stroke.storage_key, grid, brush, point, local_radius,
                                       size * factor, strength, falloff, rotation, depth=local_depth,
                                       normal=normal, carve=mode == "Carve")
            index += len(run)
        if rows:
            live.add(np.array(rows))
        stroke.grid = grid

        proxy = getattr(target, "Proxy", None)
        if proxy is not None:
            proxy._stale = True
    except BaseException:
        if stroke is not None:
            abort_stroke(target, stroke.storage_key, stroke.grid, stroke.live)
        if owns:
            doc.abortTransaction()
        raise
    if not finish_stroke(target, stroke.layer_id, stroke.storage_key, stroke.grid,
                         stroke_doc=doc if owns else None, recompute=recompute, live=stroke.live):
        raise ValueError("sculpt: no dab landed on the layer")
    return stroke.layer_id
