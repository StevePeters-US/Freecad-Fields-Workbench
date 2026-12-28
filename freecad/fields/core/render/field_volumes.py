# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/render/field_volumes.py

Pure CPU layout for the per-field sparse volumes: no GL, no renderer.

Every visible field owns a sparse volume over its own bbox: an origin, a voxel size, a
band and a page table of BRICK^3 bricks. All fields share one atlas of SLOT^3 slots and
one flat page buffer; a field's pages start at `page_offset` in that buffer. The voxel is
chosen per PART (`<Doc>.<Obj>` and all its branches), so a small part never sets a big
part's voxel.
"""
import math
from dataclasses import dataclass

import numpy as np
import FreeCAD

from freecad.fields.core.render.volume_fit import (
    BRICK, PAGE_OUTSIDE, INSIDE_BIT, MAX_CLEARANCE, MIN_VOXEL, MAX_VOXEL, fit_page_grid, page_floor_voxel)
from freecad.fields.core.render.render_label import object_label
from freecad.fields.core.sdf.affine import Affine


def local_box(d):
    """(min, max) of analytical entry `d` in its volume's own frame: `vbox_*` when the entry
    was lifted (live_csg.lift), else its `bbox_*`."""
    return d.get("vbox_min", d["bbox_min"]), d.get("vbox_max", d["bbox_max"])


def _extent(d):
    lo, hi = local_box(d)
    return (hi.x - lo.x, hi.y - lo.y, hi.z - lo.z)


def _box_key(bbox_min, bbox_max):
    return tuple(round(float(c), 9) for c in (bbox_min.x, bbox_min.y, bbox_min.z,
                                              bbox_max.x, bbox_max.y, bbox_max.z))


@dataclass(eq=False)
class FieldVolume:
    """One field's sparse volume. `pages` is [z, y, x] uint32: PAGE_OUTSIDE, INSIDE_BIT |
    surface id, or an atlas slot index (below INSIDE_BIT)."""
    label: str
    voxel: float
    band: float
    origin: FreeCAD.Vector
    dims: tuple
    is_overlay: bool = False
    lip: float = 1.0
    page_offset: int = 0
    pages: np.ndarray = None
    fit_key: tuple = ()
    # Draw-time placement and booleans (march-time CSG). `frame`
    # maps this volume's local frame to the world (a FreeCAD.Placement, an Affine when it
    # scales, None = identity); `cuts` is a tuple of (op, k, member labels, move);
    # `no_trace` keeps a hidden cutter's volume out of the march's own hit search.
    frame: object = None
    cuts: tuple = ()
    no_trace: bool = False
    # The march doesn't trace this row either: `formula_draw` has drawn it from its formula.
    # The lit view's rays do trace it.
    by_formula: bool = False
    # Which copy of an Array this volume is drawn as: what a material's Random per Copy reads.
    copy: int = 0
    # A reference row (a ghost of a live cutter): no pages or slots of its own. Its descriptor
    # is `ref`'s (another FieldVolume), placed by its own `frame`.
    ref: object = None

    def __post_init__(self):
        if self.pages is None:
            self.pages = np.full((self.dims[2], self.dims[1], self.dims[0]), PAGE_OUTSIDE,
                                 dtype=np.uint32)

    @property
    def vol_max(self):
        b = self.voxel * BRICK
        return FreeCAD.Vector(self.origin.x + self.dims[0] * b,
                              self.origin.y + self.dims[1] * b,
                              self.origin.z + self.dims[2] * b)

    def page_count(self):
        """Bricks in this field's own page grid (0 for a reference row: it has none)."""
        if self.ref is not None:
            return 0
        return int(self.dims[0] * self.dims[1] * self.dims[2])

    def slots(self):
        """The atlas slots this field holds (none for a reference row)."""
        if self.ref is not None:
            return []
        return self.pages[self.pages < INSIDE_BIT].ravel().tolist()

    def brick_of(self, p):
        b = self.voxel * BRICK
        return (int(math.floor((p.x - self.origin.x) / b)),
                int(math.floor((p.y - self.origin.y) / b)),
                int(math.floor((p.z - self.origin.z) / b)))

    def brick_range(self, world_min, world_max, pad=0.0):
        """World AABB, padded -> (lo, hi) brick indices clipped to this field's grid, hi
        exclusive; None when it misses the grid."""
        lo = self.brick_of(FreeCAD.Vector(world_min.x - pad, world_min.y - pad, world_min.z - pad))
        hi = self.brick_of(FreeCAD.Vector(world_max.x + pad, world_max.y + pad, world_max.z + pad))
        lo = tuple(max(a, 0) for a in lo)
        hi = tuple(min(h + 1, d) for h, d in zip(hi, self.dims))
        if any(h <= l for l, h in zip(lo, hi)):
            return None
        return lo, hi


def fit_field(label, bbox_min, bbox_max, voxel, band_voxels, is_overlay=False, lip=1.0,
              old=None):
    """(volume, refitted). Returns `old` unchanged (refitted False) when it was fitted for
    the same box, voxel and band; otherwise a new FieldVolume with every page OUTSIDE.
    On a refit the caller frees `old.slots()` and bakes the new volume in full."""
    key = (_box_key(bbox_min, bbox_max), round(float(voxel), 9), int(band_voxels))
    if old is not None and old.fit_key == key:
        old.is_overlay = bool(is_overlay)
        old.lip = float(lip)
        return old, False
    org, dims = fit_page_grid(bbox_min, bbox_max, float(voxel), int(band_voxels),
                              slack_frac=0.0)
    fv = FieldVolume(label=label, voxel=float(voxel), band=int(band_voxels) * float(voxel),
                     origin=org, dims=dims, is_overlay=bool(is_overlay), lip=float(lip),
                     fit_key=key)
    return fv, True


def carry_over(old, fv):
    """Take what is baked in `old` into `fv`, a refit of the same field with the same voxel and band
    to another box: both grids have their bricks in the same places (`fit_page_grid`). Returns the
    slots `fv` has no place for, or None when the two don't match, and nothing is taken."""
    if (old is None or old.ref is not None or abs(old.voxel - fv.voxel) > 1e-12 * fv.voxel
            or abs(old.band - fv.band) > 1e-9 * fv.band):
        return None
    brick = fv.voxel * BRICK
    off = [(a - b) / brick for a, b in zip(old.origin, fv.origin)]
    at = [int(round(o)) for o in off]
    if any(abs(o - i) > 1e-3 for o, i in zip(off, at)):
        return None
    lo = [max(i, 0) for i in at]
    hi = [min(i + n, m) for i, n, m in zip(at, old.dims, fv.dims)]
    left = old.pages.copy()
    if all(h > l for l, h in zip(lo, hi)):
        to = tuple(slice(lo[k], hi[k]) for k in (2, 1, 0))
        frm = tuple(slice(lo[k] - at[k], hi[k] - at[k]) for k in (2, 1, 0))
        fv.pages[to] = old.pages[frm]
        left[frm] = PAGE_OUTSIDE
    return left[left < INSIDE_BIT].ravel().tolist()


#: Voxels across the shortest side of a field drawn from its formula, and the most across its
#: longest. Its volume only skips empty space and casts shadows; the picture is the formula's.
FORMULA_RESOLUTION, FORMULA_LONGEST = 64, 384


#: A part flatter than this (the middle of its two longer sides / its shortest) gets the voxel of
#: one that is not: the bricks go by its faces, so a sheet would else fill the memory budget.
FLATTEST = 4.0


def _short_side(ext):
    """The side a part's voxel goes by: its shortest, or for a flat part FLATTEST's share of the
    other two."""
    a, b, c = sorted(ext)
    return max(a, math.sqrt(max(b, 0.0) * c) / FLATTEST, 1e-6)


#: How long one frame of a drag may spend on baking a field in full, about.
DRAG_BAKE_S = 0.25
#: How long baking a field in full may take once the drag is over, about: the view stands still
#: meanwhile. Only a slow graphics card needs longer, and it gets a coarser picture.
REST_BAKE_S = 2.0


def time_floor(d, brick_s, seconds):
    """The finest voxel (mm) at which entry `d` bakes in `seconds` when a brick takes `brick_s`
    seconds: its bricks are about two layers over the faces of its box."""
    x, y, z = _extent(d)
    bricks = max(seconds / brick_s, 64.0)
    return math.sqrt(2.0 * 2.0 * (x * y + y * z + z * x) / bricks) / BRICK


def part_voxels(analytical_data, resolution, div=1):
    """{label: voxel mm} for every entry of `analytical_data`.

    A part is `object_label(label)`: an object and all of its branches. Its voxel is its
    shortest side / `resolution`, a flat part's as if it were thicker (`_short_side`). A field
    whose `render_voxel` is > 0 (the part's VoxelSize property) replaces that for its whole
    part, the smallest given value winning. A field
    with `preferred_scene_resolution(extent)` may only make its own voxel finer, asked
    with its part's extent. `div` (the drag coarsening, >= 1) multiplies the result. Each
    voxel is floored so the field's own page grid stays within the page limits, then
    clamped to [MIN_VOXEL, MAX_VOXEL]. An entry drawn from its formula (`formula`) gets a
    coarse voxel from its own box instead, and `div` leaves it be.
    """
    resolution = max(8, int(resolution))
    div = max(1, int(div))
    boxes, override = {}, {}
    for d in analytical_data:
        key = object_label(str(d.get("label", id(d))))
        lo, hi = local_box(d)
        if key in boxes:
            blo, bhi = boxes[key]
            boxes[key] = ((min(blo[0], lo.x), min(blo[1], lo.y), min(blo[2], lo.z)),
                          (max(bhi[0], hi.x), max(bhi[1], hi.y), max(bhi[2], hi.z)))
        else:
            boxes[key] = ((lo.x, lo.y, lo.z), (hi.x, hi.y, hi.z))
        rv = float(d.get("render_voxel") or getattr(d.get("field"), "render_voxel", 0.0) or 0.0)
        rv /= frame_scale(d.get("frame"))[1]    # VoxelSize is mm in the world
        if rv > 0.0:
            override[key] = min(override.get(key, rv), rv)
    out = {}
    for d in analytical_data:
        label = str(d.get("label", id(d)))
        key = object_label(label)
        lo, hi = boxes[key]
        ext = tuple(h - l for l, h in zip(lo, hi))
        if d.get("formula"):
            own = _extent(d)
            v = max(max(min(own), 1e-6) / min(resolution, FORMULA_RESOLUTION), max(own) / FORMULA_LONGEST)
            if d.get("formula_detail"):     # a material looks for the edges, and does so in the volume
                v = min(v, max(float(d["formula_detail"]), 0.25 * v))
            v = max(v, override.get(key, 0.0), page_floor_voxel(own))
            out[label] = min(max(v, MIN_VOXEL), MAX_VOXEL)
            continue
        short = _short_side(ext)
        v = override.get(key, short / resolution)
        pref_fn = getattr(d.get("field"), "preferred_scene_resolution", None)
        if pref_fn is not None:
            pref = pref_fn(ext)
            if pref:
                v = min(v, short / float(pref))
        v *= div
        own = _extent(d)
        v = max(v, page_floor_voxel(own))
        out[label] = min(max(v, MIN_VOXEL), MAX_VOXEL)
    return out


# A field keeps the voxel it was baked at while that voxel is at most this much finer than
# the one `part_voxels` now asks for (never coarser). Every branch's voxel comes from its
# part's box, so without this an edit that grows one branch moves the part's shortest side
# and refits (re-bakes in full) every branch of the part.
VOXEL_KEEP_RATIO = 1.5


def settle_voxels(analytical_data, want, held):
    """{label: voxel mm}: `held[label]` (the voxel the field sits at) where it is in
    [want / VOXEL_KEEP_RATIO, want] and still above the field's own page floor, else
    `want[label]`."""
    out = {}
    for d in analytical_data:
        lb = str(d.get("label", id(d)))
        w, h = want[lb], (held or {}).get(lb)
        own = _extent(d)
        keep = (h is not None and w / VOXEL_KEEP_RATIO <= h <= w
                and h >= page_floor_voxel(own))
        out[lb] = h if keep else w
    return out


# uint32 words per descriptor row. The march shader's `struct FieldVol` must match:
#   vec4  vmin_vox   words 0-3   origin xyz (float), voxel mm (float)
#   vec4  vmax_band  words 4-7   vol_max xyz (float), band mm (float)
#   uvec4 dims_off   words 8-11  bricks per axis xyz (uint), page_offset (uint)
#   vec4  misc       words 12-15 lip (float), is_overlay (uint bits), 1 no_trace + 2 by_formula
#                                (uint bits), smallest scale of the frame (float; 1 when rigid)
#   vec4  inv0..inv2 words 16-27 world -> local: three rows of the 3x4 matrix
#   vec4  fw0..fw2   words 28-39 local -> world: three rows
#   uvec4 cuts       words 40-43 offset into the cut table, cut count, 0, 0
DESC_WORDS = 44
# Words of a cut before its rows: op, k (float bits), n rows, then the cut's move as two rigid
# 3x4 matrices (float bits): world -> where the cutter part stands (words 3-14), and back (15-26).
CUT_HEAD = 27
CUT_SUBTRACT, CUT_COMMON = 0, 1


def frame_rows(frame):
    """(inverse, forward): (3, 4) float32 rows of the 4x4 matrix of a Placement or an Affine
    without its last row, None being the identity."""
    if frame is None:
        eye = np.eye(4, dtype=np.float32)[:3]
        return eye, eye.copy()
    if isinstance(frame, Affine):
        return (frame.inverse_matrix()[:3].astype(np.float32),
                frame.matrix()[:3].astype(np.float32))

    def rows(pl):
        m = pl.toMatrix()
        return np.array([[m.A11, m.A12, m.A13, m.A14],
                         [m.A21, m.A22, m.A23, m.A24],
                         [m.A31, m.A32, m.A33, m.A34]], dtype=np.float32)
    return rows(frame.inverse()), rows(frame)


def frame_scale(frame):
    """(smallest, largest) scale of a frame: (1, 1) unless it is an Affine."""
    return (frame.min_scale(), frame.max_scale()) if isinstance(frame, Affine) else (1.0, 1.0)


def frame_key(frame):
    """A comparable key of a frame (None and the identity agree)."""
    return frame_rows(frame)[1].tobytes()


def pack_cuts(volumes):
    """(cut table words, {label: (offset, count)}). A cut is CUT_HEAD words, then the
    descriptor row of each member volume. Members not in the set are left out and a cut left
    with none is dropped. Never empty."""
    index = {fv.label: i for i, fv in enumerate(volumes)}
    words = [0]
    where = {}
    for fv in volumes:
        start, count = len(words), 0
        for op, k, members, move in fv.cuts:
            rows = [index[m] for m in members if m in index]
            if not rows:
                continue
            inv, fw = frame_rows(move)
            mats = np.concatenate([inv.ravel(), fw.ravel()]).astype(np.float32).view(np.uint32)
            words += ([int(op), int(np.float32(k).view(np.uint32)), len(rows)]
                      + [int(w) for w in mats] + rows)
            count += 1
        where[fv.label] = (start, count)
    return np.array(words, dtype=np.uint32), where


def with_clearance(pages):
    """A copy of `pages` whose OUTSIDE entries carry their clearance (volume_fit.MAX_CLEARANCE):
    the distance in bricks, the largest over the axes, to the nearest brick that is not
    outside. What is past the edge of the grid is empty and does not count."""
    from scipy.ndimage import distance_transform_cdt
    pages = np.ascontiguousarray(pages, dtype=np.uint32)
    outside = pages == PAGE_OUTSIDE
    if not outside.any():
        return pages.copy()
    if outside.all():
        return np.full_like(pages, PAGE_OUTSIDE - (MAX_CLEARANCE - 1))
    k = np.clip(distance_transform_cdt(outside, metric="chessboard"), 1, MAX_CLEARANCE)
    return np.where(outside, PAGE_OUTSIDE - (k.astype(np.uint32) - 1), pages).astype(np.uint32)


def pack_pages(volumes):
    """Set each volume's `page_offset` and return every page in one flat uint32 array.

    A field's brick (x, y, z) is at `page_offset + (z * dims_y + y) * dims_x + x`
    (C order of the [z, y, x] array). Never empty: an empty scene returns one OUTSIDE
    entry, so the SSBO always has storage."""
    off = 0
    parts = []
    for fv in volumes:
        if fv.ref is not None:
            continue
        fv.page_offset = off
        parts.append(with_clearance(fv.pages).ravel())
        off += fv.pages.size
    if not parts:
        return np.full(1, PAGE_OUTSIDE, dtype=np.uint32)
    return np.concatenate(parts)


def pack_descriptors(volumes, cut_where=None):
    """(max(1, n), DESC_WORDS) uint32 rows, one per volume, in `volumes` order. Call after
    `pack_pages`, which sets the offsets. `cut_where` is `pack_cuts`'s second result. A row's
    Lipschitz bound is the largest of its own and its cutters' (the march divides its step
    by it)."""
    out = np.zeros((max(1, len(volumes)), DESC_WORDS), dtype=np.uint32)
    f = out.view(np.float32)
    by_label = {fv.label: fv for fv in volumes}
    for i, fv in enumerate(volumes):
        src = fv.ref if fv.ref is not None else fv      # a reference row reads its member's
        mx = src.vol_max
        f[i, 0:4] = (src.origin.x, src.origin.y, src.origin.z, src.voxel)
        f[i, 4:8] = (mx.x, mx.y, mx.z, src.band)
        out[i, 8:12] = (src.dims[0], src.dims[1], src.dims[2], src.page_offset)
        lip = src.lip
        for _op, _k, members, _move in fv.cuts:
            lip = max([lip] + [by_label[m].lip for m in members if m in by_label])
        f[i, 12] = lip
        f[i, 15] = frame_scale(fv.frame)[0]     # a safe world distance per unit of its own
        out[i, 13] = 1 if fv.is_overlay else 0
        out[i, 14] = (1 if fv.no_trace else 0) | (2 if fv.by_formula else 0)
        inv, fw = frame_rows(fv.frame)
        f[i, 16:28] = inv.ravel()
        f[i, 28:40] = fw.ravel()
        if cut_where is not None:
            out[i, 40], out[i, 41] = cut_where.get(fv.label, (0, 0))
        out[i, 42] = fv.copy
    return out


COARSEN_STEP = 1.25


def slot_exponents(obs):
    """{label: p} with slots ~ scale^-p, from `obs` {label: {scale: slots}} holding two or
    more scales; clamped to [1, 3]. A shell of bricks goes as 1/scale^2, but a thin part
    falls faster once it is a brick or two thick (the barrel hoops measured p = 2.3)."""
    out = {}
    for k, pts in obs.items():
        good = sorted((s, n) for s, n in pts.items() if n > 0)
        if len(good) >= 2 and good[-1][0] > good[0][0]:
            (s1, n1), (s2, n2) = good[0], good[-1]
            out[k] = min(3.0, max(1.0, math.log(n1 / n2) / math.log(s2 / s1)))
    return out


def refine_scales(slots_by_label, limit, scales, exponents):
    """Undo budget coarsening that a measured fit left unused: while the predicted total
    stays within `limit`, the coarsest field steps one COARSEN_STEP finer (never below
    1.0). Only a field with a measured exponent moves. `slots_by_label` is measured at
    `scales`. Returns a new dict."""
    s = dict(scales)
    cur = {k: float(n) for k, n in slots_by_label.items()}
    while True:
        cand = sorted((k for k in cur if k in exponents and s.get(k, 1.0) > 1.0 + 1e-9),
                      key=lambda key: (-s[key], key))
        moved = False
        for k in cand:
            step = min(COARSEN_STEP, s[k])
            grown = cur[k] * step ** exponents.get(k, 2.0)
            if sum(cur.values()) - cur[k] + grown <= limit:
                cur[k] = grown
                s[k] = s[k] / step
                moved = True
                break
        if not moved:
            return s


# A field whose page grid would pass this many bricks is first scanned at a coarser
# "probe" voxel holding about this many, and its full-voxel slots extrapolated from that.
PROBE_PAGES = 32 * 32 * 32


def estimate_pages(bbox_min, bbox_max, voxel, band_voxels):
    """Bricks in the page grid `fit_field` would give the box at `voxel` (no GL, no scan)."""
    _org, dims = fit_page_grid(bbox_min, bbox_max, float(voxel), int(band_voxels),
                               slack_frac=0.0)
    return int(dims[0]) * int(dims[1]) * int(dims[2])


def probe_scales(pages_by_label, scales, limit, probe_pages=PROBE_PAGES):
    """{label: probe scale} for the fields to scan coarse before choosing the budget.

    `pages_by_label` is each field's page count at `scales` (`estimate_pages`). A field
    holds at most one slot per page, so when the pages together fit in `limit` the slots
    do too and nothing is probed. Otherwise every field over `probe_pages` gets the scale
    at which its grid holds about `probe_pages` (pages go as 1/scale^3). Scanning a field
    at a voxel the budget cannot afford is what this avoids: the barrel's hoops asked for
    18 M pages each at their unbudgeted voxel."""
    if sum(pages_by_label.values()) <= max(int(limit), 0):
        return {}
    out = {}
    for k, n in pages_by_label.items():
        if n > probe_pages:
            out[k] = scales.get(k, 1.0) * (n / float(probe_pages)) ** (1.0 / 3.0)
    return out


def extrapolate_slots(slots_at_probe, probe, scales):
    """{label: slots at `scales`} from slots measured at the `probe` scales: a shell of
    bricks goes as 1/scale^2. Labels not probed are passed through."""
    out = {}
    for k, n in slots_at_probe.items():
        if k in probe:
            out[k] = float(n) * (probe[k] / scales.get(k, 1.0)) ** 2
        else:
            out[k] = float(n)
    return out


def budget_scales(slots_by_label, limit, scales=None, exponents=None):
    """Per-label voxel multipliers bringing the slot count within `limit`.

    `slots_by_label` is what each field needs at its current scale (`scales`, default
    1.0 each). Slots go as surface area, 1/voxel^2, so scaling a voxel by s divides that
    field's slots by s^2. The field needing the most slots is coarsened by COARSEN_STEP
    until the total fits; ties go to the larger label, so the result is deterministic.
    Returns a new dict holding every label's total scale (absent = 1.0); `scales` is not
    modified.
    """
    s = dict(scales or {})
    cur = {k: float(n) for k, n in slots_by_label.items() if n > 0}
    limit = max(int(limit), 1)
    while cur and sum(cur.values()) > limit:
        k = max(cur, key=lambda key: (cur[key], key))
        cur[k] /= COARSEN_STEP ** (exponents or {}).get(k, 2.0)
        s[k] = s.get(k, 1.0) * COARSEN_STEP
    return s
