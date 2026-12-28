# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/render/volume_fit.py

Pure CPU sizing maths for the sparse scene volume (SV-): no GL, no `self`.

The volume is a grid of BRICK^3-voxel bricks over the scene box. A page table holds one
entry per brick: an atlas slot when the brick is near a surface, or a marker saying the
brick is wholly outside or wholly inside a solid. Only slots cost memory, so the voxel
size no longer depends on how far apart the parts are -- it comes from the parts
themselves (`field_volumes.part_voxels`), and memory caps it (`slot_budget`).

Each slot stores SLOT^3 texels: the brick's BRICK^3 voxels plus a one-texel APRON on
every side, so hardware trilinear filtering inside a slot never reads a neighbour's slot.
The apron texels are baked from the field like any other, so they cost no copy pass.
"""
import math

import FreeCAD

BRICK = 8
APRON = 1
SLOT = BRICK + 2 * APRON

# Page-table entries. A slot index is below INSIDE_BIT; an INSIDE entry carries the
# surface id of the solid in its low 16 bits, so the march can colour a hit sampled from
# an unallocated interior brick.
PAGE_OUTSIDE = 0xFFFFFFFF
#: In the uploaded copy only, an OUTSIDE entry also says how far the empty space goes: the
#: entry is PAGE_OUTSIDE - (k - 1) when every brick up to k - 1 away on each axis is outside
#: too (`with_clearance`), so one step of the march may cross them all. k is 1 to this.
MAX_CLEARANCE = 32
INSIDE_BIT = 0x80000000

# Bytes per atlas slot: r16f distance + r16ui id + rgba8_snorm normal.
SLOT_BYTES = SLOT ** 3 * (2 + 2 + 4)
PAGE_BYTES = 4

# GL guarantees 3D textures of 2048 per axis on the hardware we support; stay inside it.
MAX_TEX_AXIS = 2048
MAX_ATLAS_AXIS_SLOTS = MAX_TEX_AXIS // SLOT
MAX_PAGE_AXIS = 1024
MAX_PAGES = 16 * 1024 * 1024

# How much empty margin to leave around the scene when the page grid is (re)fitted, as a
# fraction of the scene's own extent. A drag that grows the bbox then keeps the mapping
# still across most ticks, which is what makes a region bake legal. With bricks the
# margin costs only page entries, never voxels.
VOLUME_SLACK_FRAC = 0.25

# Refit when the scene has shrunk to less than this fraction of the grid.
VOLUME_SHRINK_FRAC = 0.5

# Smallest and largest voxel the picker will choose, in millimetres.
MIN_VOXEL = 1e-3
MAX_VOXEL = 1e4


def page_floor_voxel(scene_extent):
    """The smallest voxel whose page grid over `scene_extent` stays within the limits."""
    ex, ey, ez = (max(float(e), 1e-6) for e in scene_extent)
    by_axis = max(ex, ey, ez) / (MAX_PAGE_AXIS * BRICK)
    by_count = (ex * ey * ez / MAX_PAGES) ** (1.0 / 3.0) / BRICK
    return max(by_axis, by_count)


def fit_page_grid(bbox_min, bbox_max, voxel, band_voxels, slack_frac=VOLUME_SLACK_FRAC):
    """(origin, (px, py, pz)): a brick-aligned page grid covering the padded box.

    The origin is a whole number of bricks from the world origin, so the same voxel size
    always puts brick boundaries in the same places and a refit that only grows the box
    keeps every voxel centre where it was.
    """
    brick_mm = voxel * BRICK
    ext = (bbox_max.x - bbox_min.x, bbox_max.y - bbox_min.y, bbox_max.z - bbox_min.z)
    pad = voxel * (band_voxels + 1) + slack_frac * max(max(ext), 1e-6)
    lo = (bbox_min.x - pad, bbox_min.y - pad, bbox_min.z - pad)
    hi = (bbox_max.x + pad, bbox_max.y + pad, bbox_max.z + pad)
    org = [math.floor(a / brick_mm) * brick_mm for a in lo]
    dims = tuple(max(1, int(math.ceil((h - o) / brick_mm))) for h, o in zip(hi, org))
    return FreeCAD.Vector(*org), dims


def slot_budget(budget_mb, page_count):
    """How many atlas slots fit in `budget_mb` after the page table is paid for."""
    free = budget_mb * 1024 * 1024 - page_count * PAGE_BYTES
    return max(0, int(free // SLOT_BYTES))


def atlas_shape(capacity):
    """(ax, ay, az) slots per atlas axis holding at least `capacity` slots."""
    capacity = max(1, int(capacity))
    a = min(MAX_ATLAS_AXIS_SLOTS, max(1, int(math.ceil(capacity ** (1.0 / 3.0) - 1e-9))))
    az = int(math.ceil(capacity / float(a * a)))
    if az > MAX_ATLAS_AXIS_SLOTS:
        raise ValueError(f"atlas of {capacity} slots exceeds {MAX_ATLAS_AXIS_SLOTS}^3")
    return a, a, max(1, az)


def slot_coords(slot, shape):
    """Atlas slot index -> (sx, sy, sz)."""
    ax, ay, _az = shape
    return slot % ax, (slot // ax) % ay, slot // (ax * ay)
