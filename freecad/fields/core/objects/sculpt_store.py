# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/objects/sculpt_store.py

Sidecar persistence for sculpt-layer voxel grids. Grids are far too large for
document properties, so they live in `<doc>.fldsculpt/<ObjectName>.npz` and are
flushed on document save.
"""
import collections
import os
import shutil
import FreeCAD
import numpy as np
from freecad.fields.core import fld_logger
from freecad.fields.core.document_paths import is_file_key
from freecad.fields.core.npz_io import read_grid, read_size
from freecad.fields.core.objects.doc_save import is_copy_save
from freecad.fields.core.sdf.sdf.voxel_field import VOXEL_FAR

SIDECAR_SUFFIX = ".fldsculpt"

_REDISTANCE_WHOLE = 96 ** 3   # voxels; a larger stroke box is redistanced in tiles
_REDISTANCE_TILE = 64         # voxels per tile side

# Graph-held grids cached in memory: {(doc_name, storage_key): SdfVoxelField}
_cached_grids = {}

# On-demand bake grids by version: {(doc_name, storage_key): {bake_version: SdfVoxelField}}.
# Undo/Redo move bake_version in the graph JSON, and the grid for that version must still be here.
_bake_grids = {}
_BAKE_VERSIONS_KEPT = 16

# Discrete voxel_field grids by version: {(doc_name, storage_key): {grid_version: SdfVoxelField}}.
# Undo/Redo move grid_version in the graph JSON, and the grid for that version must still be here.
_voxel_grids = {}
_VOXEL_VERSIONS_KEPT = 20

# Graph-held grid storage keys that changed since the last flush: {(doc_name, storage_key)}
_dirty_keys = set()

# Stroke journals for graph sculpt layers: {(doc_name, storage_key): deque(maxlen=32)}
# Stores one dict per stroke: sub-box `box`, `before_box`/`after_box`; growth adds the before grid and `grow`
_undo_journals = {}
_redo_journals = {}
_active_strokes = {}  # {(doc_name, storage_key): {"pre_data": array, "dabs": list}}
_applied_stroke_counts = {}  # {(doc_name, storage_key): int}
# Sidecars that exist on disk but failed to load: {(doc_name, storage_key)}. The grid
# grid_for seeds for such a key must never be flushed over the file.
_load_failed = set()
# Grids seeded blank because their sidecar is missing although the node says it holds data
# (stroke_count > 0): {(doc_name, storage_key)}. Never flushed, so the blank grid can't
# replace data that may come back with the folder; a committed stroke clears the entry
_missing_sidecars = set()

# Where each document's sidecars lived before its FileName last changed:
# {doc_name: directory}. FreeCAD points `doc.FileName` at the destination BEFORE
# it emits `slotStartSaveDocument`, so by the time the save observer runs a Save
# As is indistinguishable from a Save -- the old directory has to be captured
# while the FileName change is still pending.
_previous_dirs = {}


def sidecar_dir(doc, filename=None):
    """Directory holding one document's sculpt grids, or None if never saved."""
    path = filename or getattr(doc, "FileName", "") or ""
    if not path:
        return None
    return os.path.splitext(path)[0] + SIDECAR_SUFFIX


def sidecar_path(folder, storage_key):
    """The file in `folder` that holds the grid `storage_key`. Raises ValueError for a key that
    is no plain name: keys come from the document, and one with a folder in it would read or
    write outside `folder`."""
    if not is_file_key(storage_key):
        raise ValueError(f"sculpt_store: {storage_key!r} is not a valid storage key")
    return os.path.join(folder, storage_key + ".npz")


def mark_dirty(doc, storage_key):
    """Mark a grid with storage_key as dirty in doc."""
    doc_name = getattr(doc, "Name", "") if doc else ""
    if doc_name and storage_key:
        _dirty_keys.add((doc_name, storage_key))


def _spacing(grid):
    """Per-axis voxel spacing of `grid`."""
    return np.array(grid.size, dtype=np.float64) / np.maximum(np.array(grid.resolution) - 1, 1)


def _symmetric_counts(grid, new_size):
    """Voxels added (> 0) or removed (< 0) on EACH side to reach `new_size`, spacing kept."""
    half_delta = (np.array(new_size, dtype=np.float64) - np.array(grid.size, dtype=np.float64)) * 0.5
    counts = np.round(half_delta / _spacing(grid)).astype(int)
    return counts, counts.copy()


def snap_size(grid, new_size):
    """The (size, resolution) a crop or extend of `grid` to `new_size` produces.

    Spacing is kept, so size is `(res - 1) * spacing` exactly and resolution is a whole
    number of voxels.
    """
    vox_lo, vox_hi = _symmetric_counts(grid, new_size)
    new_res = np.maximum(np.array(grid.resolution, dtype=np.int64) + vox_lo + vox_hi, 2)
    size = (new_res - 1) * _spacing(grid)
    return tuple(float(s) for s in size), tuple(int(r) for r in new_res)


def _reframe(grid, vox_lo, vox_hi):
    """Grow (> 0) or crop (< 0) `grid` by `vox_lo`/`vox_hi` voxels per axis on each side.

    The one reframe: voxel contents keep their world positions and spacing, added space is
    VOXEL_FAR, the placement shifts to match, and geometry_version is bumped.
    """
    from freecad.fields.core.sdf.sdf.voxel_field import SdfVoxelField
    vox_lo = np.array(vox_lo, dtype=int)
    vox_hi = np.array(vox_hi, dtype=int)
    old_res = np.array(grid.resolution, dtype=int)
    spacing = _spacing(grid)

    new_res = old_res + vox_lo + vox_hi
    short = np.maximum(2 - new_res, 0)
    vox_hi = vox_hi + short
    new_res = new_res + short
    new_size = (new_res - 1) * spacing
    local_shift = (vox_hi - vox_lo) * 0.5 * spacing

    if grid.placement is not None:
        rot = grid.placement.Rotation
        world_offset = rot.multVec(FreeCAD.Vector(*local_shift))
        new_placement = FreeCAD.Placement(grid.placement.Base + world_offset, rot)
    else:
        new_placement = FreeCAD.Placement(FreeCAD.Vector(*local_shift), FreeCAD.Rotation())

    new_data = np.full(tuple(new_res), VOXEL_FAR, dtype=np.float32)
    old_slice = []
    new_slice = []
    for i in range(3):
        src_start, src_end = 0, int(old_res[i])
        dst_start = int(vox_lo[i])
        dst_end = dst_start + int(old_res[i])
        if dst_start < 0:
            src_start = -dst_start
            dst_start = 0
        if dst_end > new_res[i]:
            src_end -= dst_end - int(new_res[i])
            dst_end = int(new_res[i])
        if src_start >= src_end or dst_start >= dst_end:
            old_slice.append(slice(0, 0))
            new_slice.append(slice(0, 0))
        else:
            old_slice.append(slice(src_start, src_end))
            new_slice.append(slice(dst_start, dst_end))
    new_data[tuple(new_slice)] = grid.data[tuple(old_slice)]

    out = SdfVoxelField(
        size=tuple(float(s) for s in new_size),
        resolution=tuple(int(r) for r in new_res),
        data=new_data,
        interpolation=grid.interpolation,
        placement=new_placement,
    )
    out.geometry_version = grid.geometry_version + 1
    return out


def crop_or_extend_grid(grid, new_size):
    """Crop or extend `grid` symmetrically to `new_size`, preserving voxel spacing and world
    coordinates. Added space is VOXEL_FAR. Returns the new grid (geometry_version bumped).
    """
    vox_lo, vox_hi = _symmetric_counts(grid, new_size)
    return _reframe(grid, vox_lo, vox_hi)


def ensure_covers_grid(grid, world_min, world_max):
    """Ensure `grid` covers world_min..world_max, expanding up to 256^3 if needed.

    Returns (new_grid, grown) where grown is True if the grid was expanded.
    """
    lo_local = grid._to_local_point(world_min)
    hi_local = grid._to_local_point(world_max)
    lo_req = np.minimum([lo_local.x, lo_local.y, lo_local.z], [hi_local.x, hi_local.y, hi_local.z])
    hi_req = np.maximum([lo_local.x, lo_local.y, lo_local.z], [hi_local.x, hi_local.y, hi_local.z])

    h = grid.size * 0.5
    if np.all(lo_req >= -h) and np.all(hi_req <= h):
        return grid, False

    spacing = _spacing(grid)
    lo_new = np.minimum(-h, lo_req - spacing)
    hi_new = np.maximum(h, hi_req + spacing)

    vox_lo = np.maximum(np.ceil((-h - lo_new) / spacing).astype(int), 0)
    vox_hi = np.maximum(np.ceil((hi_new - h) / spacing).astype(int), 0)

    new_res = np.array(grid.resolution) + vox_lo + vox_hi
    if np.prod(new_res) > (256 ** 3):
        fld_logger.warn(f"sculpt_store: grid expansion to {tuple(new_res)} exceeds 256^3 cap; clipping stroke")
        return grid, False

    return _reframe(grid, vox_lo, vox_hi), True


def begin_stroke(doc, storage_key, grid):
    """Start recording dabs for a single undoable stroke on a graph sculpt layer."""
    doc_name = getattr(doc, "Name", "") if doc else ""
    key = (doc_name, storage_key)
    _active_strokes[key] = {
        "pre_data": grid.data.copy(),
        "pre_size": tuple(grid.size),
        "pre_res": tuple(grid.resolution),
        "pre_placement": grid.placement,
        "dabs": [],
    }


def record_dab(doc, storage_key, grid, stamp_field):
    """Record a dab's world-space box. It is turned into grid indices when the stroke ends,
    against the final grid, so a grid that grew mid-stroke doesn't shift earlier dabs."""
    record_box(doc, storage_key, *stamp_field.bounding_box())


def record_box(doc, storage_key, bb_min, bb_max):
    """Record the world-space box a dab writes (a stamp's, or a smoothing dab's)."""
    doc_name = getattr(doc, "Name", "") if doc else ""
    act = _active_strokes.get((doc_name, storage_key))
    if act is None:
        return
    act["dabs"].append((FreeCAD.Vector(bb_min), FreeCAD.Vector(bb_max)))


def _growth_counts(before_placement, before_size, before_res, after_placement, after_res):
    """(vox_lo, vox_hi) voxels a reframe added per axis, from the two grids' frames."""
    before_res = np.array(before_res, dtype=int)
    after_res = np.array(after_res, dtype=int)
    spacing = np.array(before_size, dtype=np.float64) / np.maximum(before_res - 1, 1)
    if before_placement is None:
        shift = after_placement.Base
    else:
        shift = before_placement.Rotation.inverted().multVec(after_placement.Base - before_placement.Base)
    hi_minus_lo = np.round(2.0 * np.array([shift.x, shift.y, shift.z]) / spacing).astype(int)
    total = after_res - before_res
    return (total - hi_minus_lo) // 2, (total + hi_minus_lo) // 2


def _redistance_dabs(grid, boxes, i0, i1):
    """Redistance the union (`i0`, `i1`) of the stroke's index `boxes`. A large union (marks
    spread over a fine grid) goes tile by tile, skipping tiles no dab touched: the sweep's
    memory and time grow with the box it is given."""
    if np.prod(i1 - i0) <= _REDISTANCE_WHOLE:
        grid.redistance((i0, i1))
        return
    for origin in np.ndindex(*(int(n) for n in (i1 - i0 + _REDISTANCE_TILE - 1) // _REDISTANCE_TILE)):
        t0 = i0 + np.array(origin) * _REDISTANCE_TILE
        t1 = np.minimum(t0 + _REDISTANCE_TILE, i1)
        if any(np.all(b[0] < t1) and np.all(b[1] > t0) for b in boxes):
            grid.redistance((t0, t1))


def end_stroke(doc, storage_key, grid):
    """Commit stroke dabs into undo journal and clear redo journal.

    The entry keeps the redistanced sub-box before and after (`box`, `before_box`,
    `after_box`). A stroke that grew the grid also keeps the whole before grid with its
    size, resolution and placement, and the growth counts `grow`, so Undo restores it and
    Redo reframes again before pasting the sub-box.

    Returns True when it appended an undo entry. A stroke whose dabs all miss the grid
    returns False and leaves the grid, its version, the dirty set and both journals alone.
    """
    doc_name = getattr(doc, "Name", "") if doc else ""
    key = (doc_name, storage_key)
    act = _active_strokes.pop(key, None)
    if not act:
        return False

    boxes = [grid._sub_index_box(*bb) for bb in act["dabs"]]
    boxes = [b for b in boxes if b is not None]
    if not boxes:
        return False

    pre_data = act["pre_data"]
    pre_res = act["pre_res"]

    if key not in _undo_journals:
        _undo_journals[key] = collections.deque(maxlen=32)
    if key not in _redo_journals:
        _redo_journals[key] = collections.deque(maxlen=32)

    _redo_journals[key].clear()

    i0_min = np.min([b[0] for b in boxes], axis=0)
    i1_max = np.max([b[1] for b in boxes], axis=0)
    # redistance() pads the box it is given by 4 internally; this is the region it writes
    pad = 4
    i0_redist = np.maximum(i0_min - pad, 0)
    i1_redist = np.minimum(i1_max + pad, np.array(grid.resolution))

    grid_grown = (tuple(grid.resolution) != pre_res) or not np.allclose(grid.size, act["pre_size"], atol=1e-5)
    sl = (slice(i0_redist[0], i1_redist[0]),
          slice(i0_redist[1], i1_redist[1]),
          slice(i0_redist[2], i1_redist[2]))

    _redistance_dabs(grid, boxes, i0_min, i1_max)

    entry = {"grown": grid_grown, "box": (i0_redist, i1_redist), "after_box": grid.data[sl].copy()}
    if grid_grown:
        entry["before_data"] = pre_data
        entry["before_size"] = act["pre_size"]
        entry["before_res"] = act["pre_res"]
        entry["before_placement"] = act["pre_placement"]
        entry["grow"] = _growth_counts(act["pre_placement"], act["pre_size"], act["pre_res"],
                                       grid.placement, grid.resolution)
    else:
        entry["before_box"] = pre_data[sl].copy()

    _undo_journals[key].append(entry)

    grid.geometry_version += 1
    _missing_sidecars.discard(key)
    if doc is not None:
        mark_dirty(doc, storage_key)
    return True


def abort_stroke(doc, storage_key, grid):
    """Put `grid` back as begin_stroke found it and forget the stroke (Esc mid-drag).

    Restores data, size, resolution and placement (a stroke may have grown the grid), bumps
    geometry_version so the renderer re-uploads, and re-caches `grid` (a grown grid is a new
    object that put_grid cached). The journals and the dirty set are left alone: nothing
    was journalled, and a dirty flag only rewrites the restored grid.

    Returns True when a stroke was open for (doc, storage_key), else False with `grid` untouched.
    """
    doc_name = getattr(doc, "Name", "") if doc else ""
    key = (doc_name, storage_key)
    act = _active_strokes.pop(key, None)
    if not act:
        return False
    grid.data = act["pre_data"]
    grid.size = np.array(act["pre_size"], dtype=np.float64)
    grid.resolution = act["pre_res"]
    grid.placement = act["pre_placement"]
    grid.geometry_version += 1
    _cached_grids[key] = grid
    return True


def _restore_before(key, grid, entry):
    """Put the cells of one undo-journal `entry` back to their state before its stroke.
    A grown stroke restores the whole pre-stroke grid and frame and returns True; a boxed
    one writes `before_box` back and returns False."""
    if entry.get("grown"):
        grid.data = entry["before_data"].copy()
        grid.size = np.array(entry["before_size"], dtype=np.float64)
        grid.resolution = entry["before_res"]
        grid.placement = entry["before_placement"]
        _cached_grids[key] = grid
        return True
    i0, i1 = entry["box"]
    grid.data[i0[0]:i1[0], i0[1]:i1[1], i0[2]:i1[2]] = entry["before_box"]
    return False


def discard_last_stroke(doc, storage_key, grid):
    """Undo the newest journaled stroke in `grid` and forget it: no redo entry, and the
    applied count is not touched (the caller owns it). For a stroke `end_stroke` journaled
    whose node write then failed. Returns True when an entry was discarded, False (grid
    untouched) when the undo journal is empty."""
    doc_name = getattr(doc, "Name", "") if doc else ""
    key = (doc_name, storage_key)
    undo_j = _undo_journals.get(key)
    if not undo_j:
        return False
    _restore_before(key, grid, undo_j.pop())
    grid.geometry_version += 1
    if doc is not None:
        mark_dirty(doc, storage_key)
    return True


def apply_stroke_count(doc, storage_key, grid, target_count):
    """Adjust `grid` undo/redo state to match `target_count`.

    Returns (updated_grid, size, resolution, placement) if modified, or (grid, None, None, None).
    """
    doc_name = getattr(doc, "Name", "") if doc else ""
    key = (doc_name, storage_key)
    if key not in _applied_stroke_counts:
        # First build this session (e.g. after a reopen): the saved grid already holds
        # `target_count` strokes, so adopt the count; there is nothing to replay.
        _applied_stroke_counts[key] = int(target_count)
        return grid, None, None, None
    current_count = _applied_stroke_counts[key]
    if target_count == current_count:
        return grid, None, None, None

    undo_j = _undo_journals.get(key)
    redo_j = _redo_journals.get(key)

    new_size = None
    new_res = None
    new_placement = None

    if target_count < current_count:
        # Undo
        steps = current_count - target_count
        for _ in range(steps):
            if not undo_j or len(undo_j) == 0:
                fld_logger.warn(f"sculpt_store: stroke undone past journal capacity for {storage_key}")
                break
            entry = undo_j.pop()
            if redo_j is not None:
                redo_j.append(entry)
            if _restore_before(key, grid, entry):
                new_size = list(entry["before_size"])
                new_res = list(entry["before_res"])
                new_placement = entry["before_placement"]
        grid.geometry_version += 1
        _applied_stroke_counts[key] = target_count
        if doc is not None:
            mark_dirty(doc, storage_key)

    elif target_count > current_count:
        # Redo
        steps = target_count - current_count
        for _ in range(steps):
            if not redo_j or len(redo_j) == 0:
                fld_logger.warn(f"sculpt_store: stroke redone past journal capacity for {storage_key}")
                break
            entry = redo_j.pop()
            if undo_j is not None:
                undo_j.append(entry)
            if entry.get("grown"):
                # Reframe from the stroke's own before grid, not from `grid`: the build may
                # already have conformed `grid` to the node's (grown) size.
                from freecad.fields.core.sdf.sdf.voxel_field import SdfVoxelField
                before = SdfVoxelField(
                    size=tuple(entry["before_size"]),
                    resolution=tuple(entry["before_res"]),
                    data=entry["before_data"].copy(),
                    interpolation=grid.interpolation,
                    placement=entry["before_placement"],
                )
                grown = _reframe(before, *entry["grow"])
                grid.data = grown.data
                grid.size = np.array(grown.size, dtype=np.float64)
                grid.resolution = grown.resolution
                grid.placement = grown.placement
                new_size = list(grid.size)
                new_res = list(grid.resolution)
                new_placement = grid.placement
                _cached_grids[key] = grid
            i0, i1 = entry["box"]
            grid.data[i0[0]:i1[0], i0[1]:i1[1], i0[2]:i1[2]] = entry["after_box"]
        grid.geometry_version += 1
        _applied_stroke_counts[key] = target_count
        if doc is not None:
            mark_dirty(doc, storage_key)

    return grid, new_size, new_res, new_placement


def set_applied_stroke_count(doc, storage_key, count):
    """Update current applied stroke count tracking for (doc, storage_key)."""
    doc_name = getattr(doc, "Name", "") if doc else ""
    _applied_stroke_counts[(doc_name, storage_key)] = int(count)


def cached_grid(doc, storage_key):
    """The in-memory grid for (doc, storage_key), or None."""
    doc_name = getattr(doc, "Name", "") if doc else ""
    return _cached_grids.get((doc_name, storage_key))


def put_grid(doc, storage_key, grid):
    """Replace the in-memory grid for (doc, storage_key); marks it dirty, bumps geometry_version."""
    doc_name = getattr(doc, "Name", "") if doc else ""
    grid.geometry_version += 1
    _cached_grids[(doc_name, storage_key)] = grid
    mark_dirty(doc, storage_key)


def put_bake(doc, storage_key, version, grid, dirty=True):
    """Keep `grid` as the on-demand bake of `version`, and make it the grid a save writes.

    The oldest versions beyond the last `_BAKE_VERSIONS_KEPT` are dropped. `dirty=False` is for
    a grid just loaded from the sidecar, which a save need not rewrite.
    """
    doc_name = getattr(doc, "Name", "") if doc else ""
    versions = _bake_grids.setdefault((doc_name, storage_key), {})
    versions[int(version)] = grid
    for old in sorted(versions)[:-_BAKE_VERSIONS_KEPT]:
        del versions[old]
    _cached_grids[(doc_name, storage_key)] = grid
    if dirty:
        mark_dirty(doc, storage_key)


def bake_grid(doc, storage_key, version):
    """The on-demand bake grid kept for `version`, or None."""
    doc_name = getattr(doc, "Name", "") if doc else ""
    return _bake_grids.get((doc_name, storage_key), {}).get(int(version))


def put_voxel_grid(doc, storage_key, version, grid, dirty=True):
    """Keep `grid` as the discrete voxel field of `version`, and update _cached_grids.
    The oldest versions beyond _VOXEL_VERSIONS_KEPT are dropped."""
    doc_name = getattr(doc, "Name", "") if doc else ""
    versions = _voxel_grids.setdefault((doc_name, storage_key), {})
    versions[int(version)] = grid
    for old in sorted(versions)[:-_VOXEL_VERSIONS_KEPT]:
        del versions[old]
    _cached_grids[(doc_name, storage_key)] = grid
    if dirty and doc is not None:
        mark_dirty(doc, storage_key)


def voxel_grid(doc, storage_key, version):
    """The discrete voxel field grid kept for `version`, or None."""
    doc_name = getattr(doc, "Name", "") if doc else ""
    return _voxel_grids.get((doc_name, storage_key), {}).get(int(version))


def new_storage_key(owner_name, node_id):
    """A sculpt_store key for a node being made: "<owner>_<node id>_<8 hex digits>".

    Node ids are reused (new_node_id gives the smallest free one), so without the suffix
    a new node would find the grid of a deleted or undone node with the same id. A deleted node's
    grid stays under its own key, so undoing the delete
    still finds it."""
    import uuid
    return f"{owner_name}_{node_id}_{uuid.uuid4().hex[:8]}"


def copy_grid(doc, old_key, new_key):
    """Create an independent copy of a stored or cached grid under a new storage key.

    Returns the new SdfVoxelField and marks it dirty in `doc`.
    """
    from freecad.fields.core.sdf.sdf.voxel_field import SdfVoxelField
    doc_name = getattr(doc, "Name", "") if doc else ""
    src_grid = None
    if (doc_name, old_key) in _cached_grids:
        src_grid = _cached_grids[(doc_name, old_key)]
        grid_copy = SdfVoxelField(
            size=tuple(src_grid.size),
            resolution=tuple(src_grid.resolution),
            data=src_grid.data.copy(),
            interpolation=src_grid.interpolation,
            placement=src_grid.placement,
        )
    else:
        loaded = load_grid(doc, old_key)
        if loaded is not None:
            data, sz, res = loaded
            grid_copy = SdfVoxelField(
                size=sz,
                resolution=res,
                data=data.copy(),
            )
        else:
            return None

    _cached_grids[(doc_name, new_key)] = grid_copy
    if doc is not None:
        mark_dirty(doc, new_key)
    return grid_copy


def _conform(grid, size_tuple, res_tuple, interp):
    """Bring `grid` to the node's size, resolution and interpolation. Returns (grid, modified).

    In order, and only on a real difference: (a) a size the grid can't already snap to is
    reframed (spacing kept); (b) a resolution that still differs is resampled; (c) the
    interpolation is switched. A grid that already matches comes back untouched.
    """
    modified = False
    if not np.allclose(snap_size(grid, size_tuple)[0], grid.size, atol=1e-5):
        grid = crop_or_extend_grid(grid, size_tuple)
        modified = True
    if tuple(grid.resolution) != res_tuple:
        order = 0 if interp == "nearest" else 1
        grid = grid.resampled(res_tuple, order=order)
        grid.geometry_version += 1
        modified = True
    if grid.interpolation != interp:
        grid.interpolation = interp
        modified = True
    return grid, modified


def grid_for(doc, storage_key, size, resolution, default_fill="box",
             interpolation="cubic", placement=None, has_saved_data=False):
    """Return the cached SdfVoxelField for (doc, storage_key).

    On first use, loads from the sidecar if present, or seeds an empty one
    (default_voxel_grid for 'box', VOXEL_FAR for 'far').
    Updates cached grid if size, resolution, or interpolation change.

    `has_saved_data`: the node says a sidecar should exist (a sculpt layer with
    strokes). A missing file then logs once, and the seeded grid is never flushed
    (`_missing_sidecars`). Without it, a missing file means a new grid and loads silently.
    """
    install_observer()
    doc_name = getattr(doc, "Name", None) or ""
    cache_key = (doc_name, storage_key)
    from freecad.fields.core.sdf.sdf.voxel_field import SdfVoxelField, VOXEL_FAR, default_voxel_grid

    size_tuple = tuple(float(s) for s in size)
    res_tuple = tuple(int(r) for r in resolution)
    interp = str(interpolation).lower()

    if cache_key in _cached_grids:
        base = _cached_grids[cache_key]
        if cache_key in _active_strokes:
            # A stroke may have grown the grid; the node learns its new size and placement only
            # when the stroke ends. Until then the grid's own are right, the node's are not.
            return base
        base, modified = _conform(base, size_tuple, res_tuple, interp)
        _cached_grids[cache_key] = base
        if modified and doc is not None:
            mark_dirty(doc, storage_key)

        if base.placement == placement:
            return base

        # Wrapper with different placement
        wrapper = SdfVoxelField(
            size=tuple(base.size),
            resolution=tuple(base.resolution),
            data=base.data,
            interpolation=base.interpolation,
            placement=placement,
        )
        wrapper.geometry_version = base.geometry_version
        # Sync geometry_version back to base and wrapper on future mutator calls
        # by wrapping base reference
        wrapper._base_grid = base
        return wrapper

    d = sidecar_dir(doc)
    has_file = bool(d) and os.path.exists(sidecar_path(d, storage_key))
    if has_file or (has_saved_data and d):
        loaded = load_grid(doc, storage_key)      # logs the missing-sidecar error itself
    else:
        loaded = None
    if loaded is None and has_saved_data and d and not has_file:
        _missing_sidecars.add(cache_key)
    if loaded is not None:
        data, l_size, l_res = loaded
        field = SdfVoxelField(
            size=l_size,
            resolution=l_res,
            data=data,
            interpolation=interp,
            placement=placement,
        )
        field, modified = _conform(field, size_tuple, res_tuple, interp)
        if modified and doc is not None:
            mark_dirty(doc, storage_key)
    else:
        if default_fill == "far":
            data = np.full(res_tuple, VOXEL_FAR, dtype=np.float32)
        else:
            data = default_voxel_grid(size_tuple, res_tuple)
        field = SdfVoxelField(
            size=size_tuple,
            resolution=res_tuple,
            data=data,
            interpolation=interp,
            placement=placement,
        )

    _cached_grids[cache_key] = field
    return field


def save_grid(doc, obj_name, grid, filename=None):
    """Write one grid. Returns True on success."""
    d = sidecar_dir(doc, filename)
    if d is None:
        return False        # unsaved document -- the grid stays in memory
    try:
        os.makedirs(d, exist_ok=True)
        from freecad.fields.core.npz_io import atomic_savez
        atomic_savez(
            sidecar_path(d, obj_name),
            data=grid.data,
            size=grid.size,
            resolution=np.array(grid.resolution, dtype=np.int32),
        )
        return True
    except Exception as e:
        fld_logger.error(f"sculpt_store: failed to save grid for {obj_name}: {e}")
        return False


def load_grid(doc, obj_name):
    """Return (data, size, resolution) or None. Logs an error when a sidecar that
    should exist does not -- callers must NOT treat that as an empty sculpt."""
    d = sidecar_dir(doc)
    if d is None:
        return None
    path = sidecar_path(d, obj_name)
    if not os.path.exists(path):
        fld_logger.error(
            f"sculpt_store: no sidecar at {path}. The sculpt data for {obj_name} is "
            f"missing -- was the .FCStd moved without its {SIDECAR_SUFFIX} directory?")
        return None
    key = (getattr(doc, "Name", "") or "", obj_name)
    try:
        with np.load(path) as z:
            data, resolution = read_grid(z)
            out = (data, read_size(z), resolution)
    except Exception as e:
        _load_failed.add(key)
        fld_logger.error(f"sculpt_store: failed to load {path}: {e}. The file is kept; "
                         f"edits to {obj_name} will not be saved over it.")
        return None
    _load_failed.discard(key)
    return out


def _carry_sidecars(previous, target):
    """Copy across the sidecars `target` does not already have.

    A grid that was never loaded into memory exists only as a file at
    `previous`, so a Save As has to bring the file itself; a grid that IS in
    memory is written by `_grids_to_flush` instead and needs no copy.
    """
    if not os.path.isdir(previous):
        return
    try:
        os.makedirs(target, exist_ok=True)
        for name in os.listdir(previous):
            if name.endswith(".npz") and not os.path.exists(os.path.join(target, name)):
                shutil.copy2(os.path.join(previous, name), os.path.join(target, name))
    except Exception as e:
        fld_logger.error(f"sculpt_store: could not carry sidecars to {target}: {e}")


def _grids_to_flush(doc, target, live=None):
    """{key: grid} -- every grid this document must write at `target`.

    A dirty grid is always written. A clean one is written only when `target`
    has no sidecar for it, which is what makes Save As work: the destination is
    new, so "clean" says nothing about what is on disk there.

    `live`: the keys a node uses; others are not written.
    """
    out = {}
    doc_name = getattr(doc, "Name", "")

    def _blocked(storage_key):
        if (doc_name, storage_key) in _missing_sidecars:
            fld_logger.debug(f"sculpt_store: not saving {storage_key}: its sidecar is missing")
            return True
        if (doc_name, storage_key) not in _load_failed:
            return False
        fld_logger.error(f"sculpt_store: not saving {storage_key}: its sidecar failed to load, "
                         f"and writing would replace it. Repair or remove the file, then reopen.")
        return True

    # 1. Graph dirty cached grids
    for (d_name, storage_key) in _dirty_keys:
        if d_name != doc_name or (live is not None and storage_key not in live):
            continue
        grid = _cached_grids.get((d_name, storage_key))
        if grid is not None and not _blocked(storage_key):
            out[storage_key] = grid

    # 2. Clean graph-held cached grids (written if missing on disk at target, e.g. on Save As)
    for (d_name, storage_key), grid in _cached_grids.items():
        if (d_name != doc_name or storage_key in out or (doc_name, storage_key) in _load_failed
                or (doc_name, storage_key) in _missing_sidecars
                or (live is not None and storage_key not in live)):
            continue
        if not os.path.exists(sidecar_path(target, storage_key)):
            out[storage_key] = grid

    return out


_KEYED_NODE_TYPES = ("bake", "sculpt_layer")   # the types with a key fallback (see below)


def _live_keys(doc):
    """Every storage key a node in `doc` uses, or None if any graph can't be read.

    Walks every object's FieldGraphJson, nested graphs included (sub-graph params may hold a
    graph as a dict or as a JSON string): any "storage_key" value counts. A bake or sculpt
    node with no key counts the fallback its build uses, f"{obj.Name}_{node_id}"
    (BakeNode.build, field_nodes.py:1643-1644; sculpt_brush_tool.py:458). None means "don't
    remove anything": a graph that can't be read may hold keys."""
    import json
    keys = set()

    def walk(value, owner_name):
        if isinstance(value, str):
            s = value.lstrip()
            if s.startswith("{") or s.startswith("["):
                walk(json.loads(value), owner_name)   # a bad nested string raises: caller returns None
            return
        if isinstance(value, list):
            for v in value:
                walk(v, owner_name)
            return
        if not isinstance(value, dict):
            return
        key = value.get("storage_key")
        if isinstance(key, str) and key:
            keys.add(key)
        params = value.get("params")
        if (value.get("type") in _KEYED_NODE_TYPES and isinstance(params, dict)
                and not params.get("storage_key") and value.get("id") is not None):
            keys.add(f"{owner_name}_{value['id']}")
        for v in value.values():
            walk(v, owner_name)

    for obj in list(getattr(doc, "Objects", []) or []):
        text = getattr(obj, "FieldGraphJson", None)
        if not text:
            continue
        try:
            walk(json.loads(text), obj.Name)
        except Exception as e:
            fld_logger.warn(f"sculpt_store: {obj.Name}'s graph can't be read ({e}); "
                            f"no sidecars are removed on this save")
            return None
    return keys


def _remove_orphans(doc, target, live):
    """Delete `<key>.npz` files in `target` whose key is not in `live`.

    A file whose sidecar failed to load is kept. A grid not in memory is loaded first, so
    undoing the delete still finds it (`grid_for` reads the cache before the disk)."""
    from freecad.fields.core.sdf.sdf.voxel_field import SdfVoxelField
    doc_name = getattr(doc, "Name", "")
    try:
        names = os.listdir(target)
    except OSError:
        return
    for name in names:
        if not name.endswith(".npz"):
            continue
        key = name[:-4]
        if key in live or (doc_name, key) in _load_failed:
            continue
        path = os.path.join(target, name)
        if (doc_name, key) not in _cached_grids:
            try:
                with np.load(path) as z:
                    data, resolution = read_grid(z)
                    _cached_grids[(doc_name, key)] = SdfVoxelField(
                        size=read_size(z), resolution=resolution, data=data)
            except Exception as e:
                fld_logger.warn(f"sculpt_store: keeping orphaned {path}: it can't be read ({e})")
                continue
        try:
            os.remove(path)
            fld_logger.info(f"sculpt_store: removed {name}: no node uses it")
        except OSError as e:
            fld_logger.warn(f"sculpt_store: could not remove orphaned {path}: {e}")


class _SculptSidecarObserver:
    """Flushes sculpt grids when a document is saved.

    Separate from `_FldDocumentObserver` (fld_scene_voxel_renderer.py:384), which owns
    renderer field release -- a different concern, not a second copy of one.
    """

    def slotBeforeChangeDocument(self, doc, prop):
        # The only chance to read the outgoing path: `Changed` already carries
        # the new one, and so does the save that follows.
        if prop == "FileName":
            _previous_dirs[doc.Name] = sidecar_dir(doc)

    def slotStartSaveDocument(self, doc, filename):
        target = sidecar_dir(doc, filename)
        if target is None:
            return                          # unsaved document -- grids stay in memory
        if is_copy_save(doc, filename):
            # A copy (the session recorder's start state): give the copy its own sidecar,
            # but the live document's grids are still unsaved, so nothing is marked clean.
            live = sidecar_dir(doc)
            if live:
                _carry_sidecars(live, target)
            for obj_name, grid in _grids_to_flush(doc, target).items():
                save_grid(doc, obj_name, grid, filename)
            return
        live = _live_keys(doc)
        previous = _previous_dirs.get(doc.Name)
        if previous and os.path.abspath(previous) != os.path.abspath(target):
            _carry_sidecars(previous, target)
        for obj_name, grid in _grids_to_flush(doc, target, live).items():
            if save_grid(doc, obj_name, grid, filename):
                _dirty_keys.discard((doc.Name, obj_name))
        if live is not None:
            _remove_orphans(doc, target, live)

    def slotDeletedDocument(self, doc):
        # Document names are reused -- close A and open A again and a stale entry
        # would copy one document's sidecars into another's.
        _previous_dirs.pop(doc.Name, None)
        for key in [k for k in _cached_grids if k[0] == doc.Name]:
            _cached_grids.pop(key, None)
        for key in [k for k in _dirty_keys if k[0] == doc.Name]:
            _dirty_keys.discard(key)
        for key in [k for k in _bake_grids if k[0] == doc.Name]:
            _bake_grids.pop(key, None)
        for key in [k for k in _voxel_grids if k[0] == doc.Name]:
            _voxel_grids.pop(key, None)
        for key in [k for k in _undo_journals if k[0] == doc.Name]:
            _undo_journals.pop(key, None)
        for key in [k for k in _redo_journals if k[0] == doc.Name]:
            _redo_journals.pop(key, None)
        for key in [k for k in _active_strokes if k[0] == doc.Name]:
            _active_strokes.pop(key, None)
        for key in [k for k in _applied_stroke_counts if k[0] == doc.Name]:
            _applied_stroke_counts.pop(key, None)
        for key in [k for k in _load_failed if k[0] == doc.Name]:
            _load_failed.discard(key)
        for key in [k for k in _missing_sidecars if k[0] == doc.Name]:
            _missing_sidecars.discard(key)


_observer = None


def install_observer():
    """Idempotent; called from sculpt layer proxy's __init__ and grid_for."""
    global _observer
    if _observer is None:
        _observer = _SculptSidecarObserver()
        add = getattr(FreeCAD, "addDocumentObserver", None)
        if add is not None:
            add(_observer)
