# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/render/brick_bounds.py

Which bricks of a volume are certainly wholly outside, found on the CPU from the boxes of what a
shape is made of. The GPU scan (`volume_bake`) reads a brick's middle and allows for the steepest the
whole shape can be: one tapered tail or one sculpt layer in it, and it keeps every brick there is.
Here each leaf counts by itself.

A leaf's value is at least the distance to its box, over its Lipschitz bound (what the culls of the
booleans go by too), so the distance of a brick to the box bounds the value in the brick from below.
A sweep is taken in pieces, each with its own box. Union, blend, cut and the rest never lower their
result when a side is raised, so the bounds of the sides, put through them, bound the result.
"""
import math

import numpy as np

from freecad.fields.core import fld_logger
from freecad.fields.core.render.volume_fit import BRICK
from freecad.fields.core.sdf import sdf_composer as sc
from freecad.fields.core.sdf.sdf_field import LIPSCHITZ_SAFETY

#: Pieces of a sweep at most, over all its curve.
MAX_PIECES = 64
#: Cells along an edge of the blocks a voxel grid is looked at in.
GRID_BLOCK = 8


class _Bounds:
    """The bounds of bricks lo..hi (x, y, z) of a volume, as [z, y, x] arrays capped at `cap`."""

    def __init__(self, origin, voxel, lo, hi, cap):
        self.cap = float(cap)
        self.shape = tuple(hi[k] - lo[k] for k in (2, 1, 0))
        # The middles of a brick's texels: from half a voxel before it to half a voxel after.
        self.starts = [np.array([origin[k] + (BRICK * i - 0.5) * voxel for i in range(lo[k], hi[k])])
                       for k in range(3)]
        self.size = (BRICK + 1) * voxel

    def full(self, value):
        return np.full(self.shape, value, dtype=np.float32)

    def boxes(self, boxes, lip=1.0):
        """The bound of a shape inside `boxes` ((lo), (hi)): 0 in reach of none of them."""
        out = self.full(self.cap)
        reach = self.cap * lip
        for lo, hi in boxes:
            gaps, cut = [], []
            for k in range(3):
                s = self.starts[k]
                i0 = int(np.searchsorted(s, lo[k] - reach - self.size))
                i1 = int(np.searchsorted(s, hi[k] + reach, side="right"))
                if i0 >= i1:
                    break
                near = s[i0:i1]
                gaps.append(np.maximum(np.maximum(lo[k] - (near + self.size), near - hi[k]), 0.0) ** 2)
                cut.append(slice(i0, i1))
            else:
                d = np.sqrt(gaps[2][:, None, None] + gaps[1][None, :, None] + gaps[0][None, None, :]) / lip
                view = out[cut[2], cut[1], cut[0]]
                np.minimum(view, d.astype(np.float32), out=view)
        return out


def _smin(a, b, k):
    """The booleans' smooth minimum: min(a, b) less (k - |a - b|)^2 / 4k where they are within k."""
    h = np.maximum(k - np.abs(a - b), 0.0)
    return np.minimum(a, b) - h * h / (4.0 * k)


def _tuple(v):
    return float(v[0]), float(v[1]), float(v[2])


def _leaf_boxes(f):
    """(boxes, Lipschitz bound) of a field that is no boolean, or None when they tell nothing."""
    if getattr(f, "has_corners", False):
        return None                 # a sweep reaches past its box there
    pieces = getattr(f, "piece_boxes", None)
    boxes = pieces(MAX_PIECES) if pieces is not None else None
    if boxes:
        return boxes, 1.0
    lo, hi = f.bounding_box()
    lo, hi, lip = _tuple(lo), _tuple(hi), max(float(f.lipschitz()), 1.0)
    # What is made from another field (moved, bent, offset) is trusted less, and a scale that is not
    # the same along all axes makes a value less than the distance by their ratio.
    g = f
    while g is not None:
        affine = getattr(g, "affine", None)
        if affine is not None:
            lip *= affine.max_scale() / max(affine.min_scale(), 1e-9)
        g = getattr(g, "source", None) or getattr(g, "base_field", None)
        if g is not None and affine is None:
            lip *= LIPSCHITZ_SAFETY
    if not all(map(math.isfinite, (*lo, *hi, lip))) or any(a > b for a, b in zip(lo, hi)):
        return None
    pad = 0.05 + 0.02 * math.dist(lo, hi)
    if lip > 1.05:                  # the same slack as the culls', which trust the same boxes
        pad = max(pad, sc._CULL_PAD_MM + sc._CULL_PAD_REL * math.dist(lo, hi))
    return [(tuple(c - pad for c in lo), tuple(c + pad for c in hi))], lip


def _grid_boxes(f):
    """(boxes, value outside them) of a voxel grid that stands upright: where a stored value is
    below the clamp. None when it is turned."""
    if f.placement is not None and max(abs(q) for q in f.placement.Rotation.Q[:3]) > 1e-12:
        return None
    # A sculpt layer hands out a new field over the same stored grid with every build.
    keeper = getattr(f, "_base_grid", None) or f
    key = (f.geometry_version, id(f.data), tuple(f.size), f.resolution)
    held = getattr(keeper, "_near_blocks", None)
    if held is None or held[0] != key:
        data, cells = f._sampling_data(), np.array(f.resolution)
        far = float(data.max())
        n = [int(math.ceil(c / GRID_BLOCK)) for c in cells]
        padded = np.full([m * GRID_BLOCK for m in n], far, dtype=np.float32)
        padded[:cells[0], :cells[1], :cells[2]] = data
        low = padded.reshape(n[0], GRID_BLOCK, n[1], GRID_BLOCK, n[2], GRID_BLOCK).min(axis=(1, 3, 5))
        held = keeper._near_blocks = (key, np.argwhere(low < 0.999 * far), far)
    _key, blocks, far = held
    step = f.size / np.maximum(np.array(f.resolution) - 1, 1)
    base = f.placement.Base if f.placement is not None else (0.0, 0.0, 0.0)
    corner = np.array(_tuple(base)) - 0.5 * f.size
    # Cubic sampling reads two nodes to either side.
    return ([(tuple(corner + (b * GRID_BLOCK - 2) * step), tuple(corner + ((b + 1) * GRID_BLOCK + 2) * step))
             for b in blocks], 0.999 * far)


def _bound(f, at):
    """The lower bound of `f` in each brick, or None: it may be anything."""
    from freecad.fields.core.sdf.sdf.dab_layer import SdfDabLayerField
    from freecad.fields.core.sdf.sdf.smooth_layer import SdfSmoothedField
    from freecad.fields.core.sdf.sdf.surface_id_remap import SdfSurfaceIdRemapField
    from freecad.fields.core.sdf.sdf.voxel_field import SdfVoxelField
    if isinstance(f, (sc.UnionField, sc.SmoothUnionField)):
        a, b = _bound(f.a, at), _bound(f.b, at)
        if a is None or b is None:
            return None
        k = float(getattr(f, "k", 0.0) or 0.0)
        return _smin(a, b, k) if k > 0.0 else np.minimum(a, b)
    if isinstance(f, (sc.SubtractionField, sc.SmoothSubtractionField)):
        return _bound(f.a, at)              # a cut only takes away
    if isinstance(f, (sc.IntersectionField, sc.SmoothIntersectionField)):
        sides = [s for s in (_bound(f.a, at), _bound(f.b, at)) if s is not None]
        return np.maximum(*sides) if len(sides) == 2 else sides[0] if sides else None
    if isinstance(f, SdfSurfaceIdRemapField):
        return _bound(f.source, at)
    if isinstance(f, SdfDabLayerField):     # its boxes hold the blends too, and a carve only takes away
        under, boxes = _bound(f.source, at), f.add_boxes()
        return under if under is None or not boxes else np.minimum(under, at.boxes(boxes, f.lipschitz()))
    if isinstance(f, SdfSmoothedField):     # it may be anything where it is smoothed
        under = _bound(f.source, at)
        return under if under is None else np.minimum(under, at.boxes(f.smoothed_boxes(), f.lipschitz()))
    if isinstance(f, SdfVoxelField):
        found = _grid_boxes(f)
        if found is not None:
            boxes, far = found
            out = at.full(min(far, at.cap))
            inside = at.boxes(boxes) <= 0.0
            out[inside] = -1.0e6
            return out
    leaf = _leaf_boxes(f)
    return None if leaf is None else at.boxes(*leaf)


def _blends(f):
    """What all the blends in `f` can take off a value together, at most."""
    total, todo = 0.0, [f]
    while todo:
        g = todo.pop()
        if isinstance(g, sc.ComposerField):
            total += 0.25 * float(getattr(g, "k", 0.0) or 0.0)
            todo += [g.a, g.b]
        elif hasattr(g, "source"):
            todo.append(g.source)
    return total


def surely_outside(field, volume, lo, hi):
    """[z, y, x] bools for bricks lo..hi of `volume`: True where every texel of the brick's slot
    reads the band or more. Never raises: a field it can't make out has no such brick."""
    shape = tuple(hi[k] - lo[k] for k in (2, 1, 0))
    if field is None:
        return np.zeros(shape, dtype=bool)
    try:
        # Bounds are cut off at `cap`, which has to stay above the band whatever the blends take.
        cap = volume.band + _blends(field) + volume.voxel
        at = _Bounds(_tuple(volume.origin), volume.voxel, lo, hi, cap)
        found = _bound(field, at)
    except Exception as e:
        fld_logger.debug(f"surely_outside: {type(field).__name__}: {e}")
        found = None
    return np.zeros(shape, dtype=bool) if found is None else found >= volume.band
