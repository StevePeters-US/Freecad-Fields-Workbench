# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.sdf.sdf_measure

Part-level and field-level volume and tight bounding-box measurement.

Uses closed-form analytical formulas for exact primitives (and similarity,
translation, and surface-id wrappers) and an adaptive surface-narrow-band sparse
octree with piecewise-linear tetrahedral integration and extreme-cell bbox
refinement for general composed or deformed fields. Never allocates dense 3D
grids over the bounding box.
"""
import math
from typing import NamedTuple

import FreeCAD
import numpy as np

from freecad.fields.core.sdf.field_eval import eval_grid
from freecad.fields.core.sdf.sdf_constants import CELL_OFFSETS as _CELL_OFFSETS
from freecad.fields.core.sdf.sdf_field import SdfField

# Limit the number of frontier cells before stopping octree subdivision so memory
# and runtime remain bounded on high-surface-area fields (e.g. dense noise).
_MAX_FRONTIER_CELLS = 40000
# While the active frontier is small (e.g. small objects separated by wide empty
# space), keep refining past the coarse span-based leaf target down to this floor.
_BUDGET_SUBDIVIDE_CELLS = 2000
_MAX_EXTREME_CANDIDATES = 64
_MAX_EXTREME_LEVELS = 16

# 5-tetrahedra decomposition of [0, 1]^3 using Lorensen-Cline corner indices.
# Four corner tetrahedra of volume 1/6 plus one central tetrahedron of volume 1/3.
_TET_INDICES = np.array(
    [
        [0, 1, 3, 4],
        [2, 1, 3, 6],
        [5, 1, 4, 6],
        [7, 3, 4, 6],
        [1, 3, 4, 6],
    ],
    dtype=np.int64,
)
_TET_WEIGHTS = np.array([1.0 / 6.0, 1.0 / 6.0, 1.0 / 6.0, 1.0 / 6.0, 1.0 / 3.0], dtype=np.float64)

# 12 cube edges as pairs of Lorensen-Cline corner indices.
_EDGE_C1 = np.array([0, 1, 2, 3, 4, 5, 6, 7, 0, 1, 2, 3], dtype=np.int64)
_EDGE_C2 = np.array([1, 2, 3, 0, 5, 6, 7, 4, 4, 5, 6, 7], dtype=np.int64)


class PartMeasurement(NamedTuple):
    """Measured volume and tight axis-aligned bounding box of a part or field.

    Attributes:
        volume: Enclosed solid volume in mm^3 (0.0 when empty).
        bbox: ``(min_corner, max_corner)`` as ``FreeCAD.Vector``s in world mm,
            or ``None`` when the part has no solid geometry.
    """

    volume: float
    bbox: object

    @property
    def size(self):
        """Extent vector ``max_corner - min_corner``, or ``None`` when empty."""
        if self.bbox is None:
            return None
        return self.bbox[1] - self.bbox[0]

    @property
    def center(self):
        """Bounding-box center vector, or ``None`` when empty."""
        if self.bbox is None:
            return None
        return (self.bbox[0] + self.bbox[1]) * 0.5


def _resolve_field(target):
    """Extract the world-space SdfField from an SDF part or SdfField instance."""
    if target is None:
        raise ValueError("measure needs an SDF part or SdfField")
    if isinstance(target, SdfField):
        return target
    proxy = getattr(target, "Proxy", None)
    get_field = getattr(proxy, "get_sdf_field", None)
    if not callable(get_field):
        raise ValueError(f"{getattr(target, 'Label', target)!r} is not an SDF part or SdfField")
    field = get_field(target)
    if field is None:
        err = getattr(proxy, "_last_error", "")
        if err:
            raise ValueError(f"{getattr(target, 'Label', target)!r}: {err}")
    return field


def _compose_placement(frame: FreeCAD.Placement, scale: float, prim_placement) -> FreeCAD.Placement:
    """Compose an outer similarity ``(frame, scale)`` over a leaf's ``prim_placement``."""
    if prim_placement is None:
        return FreeCAD.Placement(frame)
    scaled_prim = FreeCAD.Placement(prim_placement.Base * scale, prim_placement.Rotation)
    return frame.multiply(scaled_prim)


def _vectors_bbox(points) -> tuple:
    """Return ``(min_vector, max_vector)`` enclosing an iterable of FreeCAD.Vectors."""
    xs = [float(p.x) for p in points]
    ys = [float(p.y) for p in points]
    zs = [float(p.z) for p in points]
    return (
        FreeCAD.Vector(min(xs), min(ys), min(zs)),
        FreeCAD.Vector(max(xs), max(ys), max(zs)),
    )


def _bboxes_disjoint(box_a, box_b) -> bool:
    """True when two ``(min_v, max_v)`` boxes have zero-volume intersection."""
    min_a, max_a = box_a
    min_b, max_b = box_b
    return (
        max_a.x <= min_b.x or max_b.x <= min_a.x
        or max_a.y <= min_b.y or max_b.y <= min_a.y
        or max_a.z <= min_b.z or max_b.z <= min_a.z
    )


def _bbox_union(box_a, box_b):
    """Return the spatial union of two ``(min_v, max_v)`` bounding boxes."""
    if box_a is None:
        return box_b
    if box_b is None:
        return box_a
    min_a, max_a = box_a
    min_b, max_b = box_b
    return (
        FreeCAD.Vector(min(min_a.x, min_b.x), min(min_a.y, min_b.y), min(min_a.z, min_b.z)),
        FreeCAD.Vector(max(max_a.x, max_b.x), max(max_a.y, max_b.y), max(max_a.z, max_b.z)),
    )


def _measure_exact(field: SdfField):
    """Return ``PartMeasurement`` analytically when possible, else ``None``."""
    from freecad.fields.core.sdf.sdf.box import SdfBoxField
    from freecad.fields.core.sdf.sdf.cylinder import SdfCylinderField
    from freecad.fields.core.sdf.sdf.offset import SdfOffsetField
    from freecad.fields.core.sdf.sdf.sphere import SdfSphereField
    from freecad.fields.core.sdf.sdf.surface_id_remap import SdfSurfaceIdRemapField
    from freecad.fields.core.sdf.sdf.torus import SdfTorusField
    from freecad.fields.core.sdf.sdf.transform import SdfTransformField
    from freecad.fields.core.sdf.sdf.translate import SdfTranslateField
    from freecad.fields.core.sdf.sdf_composer import (
        IntersectionField,
        SubtractionField,
        UnionField,
    )

    from freecad.fields.core.sdf.affine import Affine
    walk = Affine.identity()
    cur = field

    while True:
        if isinstance(cur, SdfSurfaceIdRemapField):
            cur = cur.source
        elif isinstance(cur, SdfTranslateField):
            off = FreeCAD.Vector(float(cur.offset[0]), float(cur.offset[1]), float(cur.offset[2]))
            walk = walk.compose(Affine.from_placement(FreeCAD.Placement(off, FreeCAD.Rotation())))
            cur = cur.source
        elif isinstance(cur, SdfTransformField):
            walk = walk.compose(cur.affine)
            cur = cur.source
        else:
            break

    # The analytic measures below assume a similarity (placement + one scale). A stretched or
    # skewed walk has none, so it falls to the numeric measure.
    if walk.uniform_scale() is None:
        return None
    frame, scale = walk.similarity()

    if isinstance(cur, SdfOffsetField) and isinstance(cur.source, SdfSphereField):
        r = (float(cur.source.radius) + float(cur.distance)) * scale
        if r <= 0.0:
            return PartMeasurement(0.0, None)
        pl = _compose_placement(frame, scale, cur.source.placement)
        wc = pl.multVec(cur.source.center * scale)
        rv = FreeCAD.Vector(r, r, r)
        return PartMeasurement((4.0 / 3.0) * math.pi * (r ** 3), (wc - rv, wc + rv))

    if isinstance(cur, SdfSphereField):
        r = float(cur.radius) * scale
        if r <= 0.0:
            return PartMeasurement(0.0, None)
        pl = _compose_placement(frame, scale, cur.placement)
        wc = pl.multVec(cur.center * scale)
        rv = FreeCAD.Vector(r, r, r)
        return PartMeasurement((4.0 / 3.0) * math.pi * (r ** 3), (wc - rv, wc + rv))

    if isinstance(cur, SdfBoxField) and not cur.blends:
        hx = float(cur.half_size.x) * scale
        hy = float(cur.half_size.y) * scale
        hz = float(cur.half_size.z) * scale
        if hx <= 0.0 or hy <= 0.0 or hz <= 0.0:
            return PartMeasurement(0.0, None)
        pl = _compose_placement(frame, scale, cur.placement)
        c = cur.center * scale
        corners = [
            pl.multVec(c + FreeCAD.Vector(sx * hx, sy * hy, sz * hz))
            for sx in (-1.0, 1.0)
            for sy in (-1.0, 1.0)
            for sz in (-1.0, 1.0)
        ]
        return PartMeasurement(8.0 * hx * hy * hz, _vectors_bbox(corners))

    if isinstance(cur, SdfCylinderField) and not cur.blends:
        r = float(cur.radius) * scale
        h = float(cur.height) * scale
        if r <= 0.0 or abs(h) <= 0.0:
            return PartMeasurement(0.0, None)
        pl = _compose_placement(frame, scale, cur.placement)
        p0 = pl.multVec(cur.base_center * scale)
        ax = pl.Rotation.multVec(cur.axis)
        ax_len = ax.Length
        if ax_len <= 1e-12:
            return None
        ax = ax * (1.0 / ax_len)
        p1 = p0 + ax * h
        ex = r * math.sqrt(max(0.0, 1.0 - ax.x * ax.x))
        ey = r * math.sqrt(max(0.0, 1.0 - ax.y * ax.y))
        ez = r * math.sqrt(max(0.0, 1.0 - ax.z * ax.z))
        mn = FreeCAD.Vector(min(p0.x, p1.x) - ex, min(p0.y, p1.y) - ey, min(p0.z, p1.z) - ez)
        mx = FreeCAD.Vector(max(p0.x, p1.x) + ex, max(p0.y, p1.y) + ey, max(p0.z, p1.z) + ez)
        return PartMeasurement(math.pi * (r ** 2) * abs(h), (mn, mx))

    if isinstance(cur, SdfTorusField) and cur.major_radius >= cur.tube_radius > 0.0:
        big_r = float(cur.major_radius) * scale
        small_r = float(cur.tube_radius) * scale
        pl = _compose_placement(frame, scale, cur.placement)
        wc = pl.multVec(cur.center * scale)
        n = pl.Rotation.multVec(FreeCAD.Vector(0.0, 0.0, 1.0))
        n_len = n.Length
        if n_len <= 1e-12:
            return None
        n = n * (1.0 / n_len)
        ex = big_r * math.sqrt(max(0.0, 1.0 - n.x * n.x)) + small_r
        ey = big_r * math.sqrt(max(0.0, 1.0 - n.y * n.y)) + small_r
        ez = big_r * math.sqrt(max(0.0, 1.0 - n.z * n.z)) + small_r
        ext = FreeCAD.Vector(ex, ey, ez)
        return PartMeasurement(2.0 * (math.pi ** 2) * big_r * (small_r ** 2), (wc - ext, wc + ext))

    # Exact disjoint boolean combinations when wrapped only in rigid/similarity transforms.
    if isinstance(cur, (UnionField, SubtractionField, IntersectionField)) and walk.is_identity():
        ma = _measure_exact(cur.a)
        mb = _measure_exact(cur.b)
        if ma is not None and mb is not None:
            if isinstance(cur, UnionField):
                if ma.bbox is None:
                    return mb
                if mb.bbox is None:
                    return ma
                if _bboxes_disjoint(ma.bbox, mb.bbox):
                    return PartMeasurement(ma.volume + mb.volume, _bbox_union(ma.bbox, mb.bbox))
            elif isinstance(cur, IntersectionField):
                if ma.bbox is None or mb.bbox is None or _bboxes_disjoint(ma.bbox, mb.bbox):
                    return PartMeasurement(0.0, None)
            elif isinstance(cur, SubtractionField):
                if ma.bbox is None:
                    return PartMeasurement(0.0, None)
                if mb.bbox is None or _bboxes_disjoint(ma.bbox, mb.bbox):
                    return ma

    return None


def _extra_smooth_margin(field: SdfField) -> float:
    """Upper bound on outward bulge added by SmoothUnionField nodes."""
    from freecad.fields.core.sdf.sdf.surface_id_remap import SdfSurfaceIdRemapField
    from freecad.fields.core.sdf.sdf.transform import SdfTransformField
    from freecad.fields.core.sdf.sdf.translate import SdfTranslateField
    from freecad.fields.core.sdf.sdf.offset import SdfOffsetField
    from freecad.fields.core.sdf.sdf_composer import ComposerField, SmoothUnionField

    if isinstance(field, SmoothUnionField):
        return max(0.0, float(field.k)) * 0.25 + max(
            _extra_smooth_margin(field.a), _extra_smooth_margin(field.b)
        )
    if isinstance(field, ComposerField):
        return max(_extra_smooth_margin(field.a), _extra_smooth_margin(field.b))
    if isinstance(field, SdfTransformField):
        return field.affine.max_scale() * _extra_smooth_margin(field.source)
    if isinstance(field, (SdfTranslateField, SdfOffsetField, SdfSurfaceIdRemapField)):
        return _extra_smooth_margin(field.source)
    return 0.0


def _tet_inside_fraction(corner_vals: np.ndarray) -> np.ndarray:
    """Exact linear-SDF inside volume fraction in [0, 1] for ``(M, 4)`` tetrahedra."""
    s = np.sort(corner_vals, axis=1)
    s0, s1, s2, s3 = s[:, 0], s[:, 1], s[:, 2], s[:, 3]
    out = np.zeros(len(s), dtype=np.float64)

    all_in = s3 <= 0.0
    out[all_in] = 1.0

    one_in = (s0 < 0.0) & (s1 >= 0.0)
    if np.any(one_in):
        a0 = s0[one_in]
        t1 = (-a0) / (s1[one_in] - a0)
        t2 = (-a0) / (s2[one_in] - a0)
        t3 = (-a0) / (s3[one_in] - a0)
        out[one_in] = t1 * t2 * t3

    two_in = (s1 < 0.0) & (s2 >= 0.0)
    if np.any(two_in):
        a0, a1, a2, a3 = s0[two_in], s1[two_in], s2[two_in], s3[two_in]
        t02 = (-a0) / (a2 - a0)
        t03 = (-a0) / (a3 - a0)
        t12 = (-a1) / (a2 - a1)
        t13 = (-a1) / (a3 - a1)
        out[two_in] = t12 * t13 + t02 * (1.0 - t12) * t13 + t02 * t03 * (1.0 - t13)

    three_in = (s2 < 0.0) & (s3 > 0.0)
    if np.any(three_in):
        a3 = s3[three_in]
        u0 = a3 / (a3 - s0[three_in])
        u1 = a3 / (a3 - s1[three_in])
        u2 = a3 / (a3 - s2[three_in])
        out[three_in] = 1.0 - u0 * u1 * u2

    return out


def _cube_inside_fraction(corner_vals: np.ndarray) -> np.ndarray:
    """Inside volume fraction in [0, 1] for ``(K, 8)`` cube corner SDF values."""
    tet_vals = corner_vals[:, _TET_INDICES]  # (K, 5, 4)
    tet_fracs = _tet_inside_fraction(tet_vals.reshape(-1, 4)).reshape(-1, 5)
    return tet_fracs @ _TET_WEIGHTS


def _refine_extreme(
    field: SdfField,
    boundary_cells: np.ndarray,
    leaf_size: float,
    axis: int,
    sign: int,
    initial_best: float,
    has_best: bool,
    lipschitz: float,
    tol: float,
):
    """Refine ``min`` (sign=-1) or ``max`` (sign=+1) bound along ``axis`` via extreme-cell subdivision."""
    half_sqrt3 = math.sqrt(3.0) * 0.5
    best = initial_best
    found = has_best

    if found:
        if sign > 0:
            cands = boundary_cells[boundary_cells[:, axis] + leaf_size > best + tol]
        else:
            cands = boundary_cells[boundary_cells[:, axis] < best - tol]
    else:
        cands = boundary_cells

    cur_size = leaf_size
    for _ in range(_MAX_EXTREME_LEVELS):
        if len(cands) == 0 or cur_size <= tol:
            break
        if len(cands) > _MAX_EXTREME_CANDIDATES:
            score = cands[:, axis] + cur_size if sign > 0 else -cands[:, axis]
            order = np.argsort(score)[- _MAX_EXTREME_CANDIDATES:]
            cands = cands[order]

        half = cur_size * 0.5
        children = (cands[:, None, :] + _CELL_OFFSETS[None, :, :] * half).reshape(-1, 3)
        cur_size = half

        centers = children + cur_size * 0.5
        d = eval_grid(field, centers.astype(np.float32))
        reach = cur_size * half_sqrt3 * lipschitz

        strictly_in = d < -reach
        if np.any(strictly_in):
            if sign > 0:
                val = float(np.max(children[strictly_in, axis] + cur_size))
                best = val if not found else max(best, val)
            else:
                val = float(np.min(children[strictly_in, axis]))
                best = val if not found else min(best, val)
            found = True

        center_in = d <= 0.0
        if np.any(center_in):
            if sign > 0:
                val = float(np.max(centers[center_in, axis]))
                best = val if not found else max(best, val)
            else:
                val = float(np.min(centers[center_in, axis]))
                best = val if not found else min(best, val)
            found = True

        surviving = np.abs(d) <= reach
        if found:
            if sign > 0:
                surviving &= (children[:, axis] + cur_size) > (best + tol)
            else:
                surviving &= children[:, axis] < (best - tol)
        cands = children[surviving]

    return best if found else None


def _measure_adaptive(field: SdfField, leaf_size=None, bbox_tol=None) -> PartMeasurement:
    """Measure volume and tight bbox using a surface-adaptive sparse octree."""
    if leaf_size is not None and leaf_size <= 0.0:
        raise ValueError(f"leaf_size must be > 0, got {leaf_size}")

    mn, mx = field.bounding_box()
    margin = _extra_smooth_margin(field)
    if margin > 0.0:
        mv = FreeCAD.Vector(margin, margin, margin)
        mn = mn - mv
        mx = mx + mv

    if mn.x > mx.x or mn.y > mx.y or mn.z > mx.z:
        return PartMeasurement(0.0, None)

    coords = (mn.x, mn.y, mn.z, mx.x, mx.y, mx.z)
    if not all(math.isfinite(float(v)) for v in coords):
        raise ValueError("Field bounding box is not finite")

    dx = float(mx.x - mn.x)
    dy = float(mx.y - mn.y)
    dz = float(mx.z - mn.z)
    span = max(dx, dy, dz)
    if span <= 0.0:
        return PartMeasurement(0.0, None)

    if leaf_size is None:
        nonzero = [e for e in (dx, dy, dz) if e > 1e-9]
        min_ext = min(nonzero) if nonzero else span
        target_leaf = max(min(min_ext / 24.0, span / 100.0), span / 512.0, 1e-4)
        min_leaf = max(span / 2048.0, 1e-3)
        pad = span * 0.01
        top_size = span + 2.0 * pad
    else:
        target_leaf = float(leaf_size)
        min_leaf = target_leaf
        pad = target_leaf
        n_cells = math.ceil((span + 2.0 * pad) / target_leaf)
        n_cells = 1 << math.ceil(math.log2(max(n_cells, 1)))
        top_size = n_cells * target_leaf

    x0 = float(mn.x) - pad
    y0 = float(mn.y) - pad
    z0 = float(mn.z) - pad
    origin = np.array([x0, y0, z0], dtype=np.float64)

    tol = float(bbox_tol) if bbox_tol is not None else max(1e-4, span * 1e-6)
    lipschitz = max(float(field.lipschitz()), 1e-6)
    half_sqrt3 = math.sqrt(3.0) * 0.5

    frontier = np.array([[x0, y0, z0]], dtype=np.float64)
    size = top_size

    inside_volume = 0.0
    has_inside = False
    in_min = np.array([math.inf, math.inf, math.inf], dtype=np.float64)
    in_max = np.array([-math.inf, -math.inf, -math.inf], dtype=np.float64)

    boundary_cells = np.empty((0, 3), dtype=np.float64)
    boundary_size = size

    while frontier.shape[0] > 0:
        centers = frontier + size * 0.5
        d = eval_grid(field, centers.astype(np.float32))
        reach = size * half_sqrt3 * lipschitz

        strictly_in = d < -reach
        if np.any(strictly_in):
            in_cells = frontier[strictly_in]
            inside_volume += float(in_cells.shape[0]) * (size ** 3)
            has_inside = True
            in_min = np.minimum(in_min, in_cells.min(axis=0))
            in_max = np.maximum(in_max, in_cells.max(axis=0) + size)

        kept = frontier[np.abs(d) <= reach]
        if kept.shape[0] == 0:
            break

        at_target = size <= target_leaf * 1.001
        at_floor = size <= min_leaf * 1.001
        budget_allows = (leaf_size is None) and (kept.shape[0] <= _BUDGET_SUBDIVIDE_CELLS) and not at_floor
        if (at_target and not budget_allows) or kept.shape[0] > _MAX_FRONTIER_CELLS:
            boundary_cells = kept
            boundary_size = size
            break

        half = size * 0.5
        frontier = (kept[:, None, :] + _CELL_OFFSETS[None, :, :] * half).reshape(-1, 3)
        size = half

    if boundary_cells.shape[0] == 0:
        if has_inside:
            return PartMeasurement(
                inside_volume,
                (FreeCAD.Vector(*in_min.tolist()), FreeCAD.Vector(*in_max.tolist())),
            )
        return PartMeasurement(0.0, None)

    # Evaluate deduplicated corners of boundary leaf cells in one batch.
    ix = np.round((boundary_cells[:, 0] - x0) / boundary_size).astype(np.int64)
    iy = np.round((boundary_cells[:, 1] - y0) / boundary_size).astype(np.int64)
    iz = np.round((boundary_cells[:, 2] - z0) / boundary_size).astype(np.int64)
    cell_coords = np.stack([ix, iy, iz], axis=1)

    flat_grid = (cell_coords[:, None, :] + _CELL_OFFSETS[None, :, :].astype(np.int64)).reshape(-1, 3)
    unique_grid, inv = np.unique(flat_grid, axis=0, return_inverse=True)
    unique_pts = origin[None, :] + unique_grid * boundary_size
    unique_vals = eval_grid(field, unique_pts.astype(np.float32)).astype(np.float64)
    corner_vals = unique_vals[inv].reshape(len(boundary_cells), 8)

    fracs = _cube_inside_fraction(corner_vals)
    total_volume = inside_volume + float(np.sum(fracs)) * (boundary_size ** 3)

    # Seed tight bounds from strictly-inside cells, inside corners, and edge zero-crossings.
    seed_min = in_min.copy()
    seed_max = in_max.copy()
    has_seed = has_inside

    in_corner_mask = unique_vals <= 0.0
    if np.any(in_corner_mask):
        pts_in = unique_pts[in_corner_mask]
        seed_min = np.minimum(seed_min, pts_in.min(axis=0))
        seed_max = np.maximum(seed_max, pts_in.max(axis=0))
        has_seed = True

    active = (corner_vals.min(axis=1) <= 0.0) & (corner_vals.max(axis=1) >= 0.0)
    if np.any(active):
        act_cells = boundary_cells[active]
        act_vals = corner_vals[active]
        cp = act_cells[:, None, :] + _CELL_OFFSETS[None, :, :] * boundary_size
        v1 = act_vals[:, _EDGE_C1]
        v2 = act_vals[:, _EDGE_C2]
        cross = (v1 <= 0.0) != (v2 <= 0.0)
        if np.any(cross):
            p1 = cp[:, _EDGE_C1, :][cross]
            p2 = cp[:, _EDGE_C2, :][cross]
            dv1 = v1[cross]
            dv2 = v2[cross]
            denom = dv1 - dv2
            t = np.where(np.abs(denom) > 1e-30, dv1 / np.where(np.abs(denom) > 1e-30, denom, 1.0), 0.5)
            t = np.clip(t, 0.0, 1.0)
            edge_pts = p1 + t[:, None] * (p2 - p1)
            seed_min = np.minimum(seed_min, edge_pts.min(axis=0))
            seed_max = np.maximum(seed_max, edge_pts.max(axis=0))
            has_seed = True

    if total_volume <= 0.0:
        return PartMeasurement(0.0, None)

    out_min = [0.0, 0.0, 0.0]
    out_max = [0.0, 0.0, 0.0]
    for axis in range(3):
        lo = _refine_extreme(
            field, boundary_cells, boundary_size, axis, -1,
            float(seed_min[axis]) if has_seed else math.inf, has_seed, lipschitz, tol,
        )
        hi = _refine_extreme(
            field, boundary_cells, boundary_size, axis, +1,
            float(seed_max[axis]) if has_seed else -math.inf, has_seed, lipschitz, tol,
        )
        if lo is None or hi is None:
            return PartMeasurement(0.0, None)
        out_min[axis] = lo
        out_max[axis] = hi

    return PartMeasurement(
        total_volume,
        (FreeCAD.Vector(*out_min), FreeCAD.Vector(*out_max)),
    )


def measure(target, leaf_size=None, bbox_tol=None) -> PartMeasurement:
    """Measure exact or surface-adaptive volume and tight bounding box of a part or field.

    Args:
        target: An SDF graph document object (``FldSdfGraphProxy``) or an ``SdfField``.
        leaf_size: Optional octree leaf size (mm) for the adaptive fallback path.
            When ``None``, chosen automatically from the bounding box extent.
        bbox_tol: Optional bounding-box refinement tolerance (mm) for the adaptive
            path. Defaults to ``max(1e-4, span * 1e-6)``.

    Returns:
        ``PartMeasurement(volume, bbox)`` where ``volume`` is in mm^3 and ``bbox``
        is ``(min_corner, max_corner)`` as ``FreeCAD.Vector``s in world space
        (or ``None`` when the part is empty).

    Raises:
        ValueError: ``target`` is invalid, its graph failed to build, its bounding
            box is non-finite, or ``leaf_size <= 0``.
    """
    if leaf_size is not None and leaf_size <= 0.0:
        raise ValueError(f"leaf_size must be > 0, got {leaf_size}")

    field = _resolve_field(target)
    if field is None:
        return PartMeasurement(0.0, None)

    exact = _measure_exact(field)
    if exact is not None:
        return exact

    return _measure_adaptive(field, leaf_size=leaf_size, bbox_tol=bbox_tol)
