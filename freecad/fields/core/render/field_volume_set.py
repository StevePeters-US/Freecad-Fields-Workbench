# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/render/field_volume_set.py

The per-field render volumes: one object owning `{label: FieldVolume}`
(layout in `field_volumes.py`), the shared atlas of SLOT^3 slots (r16f distance, r16ui
surface id, rgba8_snorm normal), the flat page SSBO and the descriptor SSBO.

`sync(specs)` refits each field (`fit_field(..., old=)`). A refit or a removed field frees
that field's slots only; every other field keeps its slots and pages. The page offsets
are re-packed whenever the set or a field's grid changes.
"""
import ctypes

import numpy as np

from freecad.fields.core import fld_logger
from freecad.fields.core.gl.gl_texture3d import _loader
from freecad.fields.core.gl.gl_program import (GLProgram, bind_image_texture, memory_barrier,
                                               GL_SHADER_IMAGE_ACCESS_BARRIER_BIT)

GL_SHADER_STORAGE_BARRIER_BIT, GL_BUFFER_UPDATE_BARRIER_BIT = 0x00002000, 0x00000200
GL_COPY_READ_BUFFER, GL_COPY_WRITE_BUFFER = 0x8F36, 0x8F37
from freecad.fields.core.render.render_label import object_label
from freecad.fields.core.render.volume_fit import (
    BRICK, SLOT, PAGE_OUTSIDE, INSIDE_BIT, SLOT_BYTES, MAX_ATLAS_AXIS_SLOTS, atlas_shape,
    slot_coords)
from freecad.fields.core.render.field_volumes import (
    FieldVolume, carry_over, fit_field, pack_pages, pack_descriptors, pack_cuts, frame_key, with_clearance)

GL_TEXTURE_3D   = 0x806F
GL_R16F         = 0x822D
GL_R16UI        = 0x8234
GL_RGBA8_SNORM  = 0x8F97
GL_TEXTURE_MIN_FILTER = 0x2801
GL_TEXTURE_MAG_FILTER = 0x2800
GL_TEXTURE_WRAP_S = 0x2802
GL_TEXTURE_WRAP_T = 0x2803
GL_TEXTURE_WRAP_R = 0x8072
GL_NEAREST      = 0x2600
GL_LINEAR       = 0x2601
GL_CLAMP_TO_EDGE = 0x812F
GL_READ_WRITE   = 0x88BA
GL_SHADER_STORAGE_BUFFER = 0x90D2
GL_DYNAMIC_DRAW = 0x88E8

#: SSBO binding points the march reads (`PageBlock`, `FieldVolBlock` in VOXEL_MARCH_SRC).
#: 3 is the FieldMeta block.
PAGE_BINDING = 4
DESC_BINDING = 5
CUT_BINDING = 6        # `CutBlock`: the draw-time cut table (field_volumes.pack_cuts)
STEEP_BINDING = 8      # `SteepBlock`: two words per slot (_STEEP_SRC). 7 is the materials'.
STEEP_BYTES = 8
#: A graphics card that has no memory for this many slots (8 MB) isn't asked for less.
LEAST_ROOM = 1024

# One workgroup per listed slot; each invocation fills one texel of it.
_CLEAR_SRC = """#version 430
layout(local_size_x = 10, local_size_y = 10, local_size_z = 10) in;
layout(r16f, binding = 0) writeonly uniform image3D u_volume;
layout(r16ui, binding = 1) writeonly uniform uimage3D u_id_volume;
layout(rgba8_snorm, binding = 2) writeonly uniform image3D u_norm_volume;
// (slot, float bits of the fill distance, fill surface id, unused)
layout(std430, binding = 3) readonly buffer ClearList { uvec4 u_items[]; };
uniform uint  u_base;
uniform uint  u_count;
uniform ivec3 u_atlas_slots;
void main() {
    uint item = u_base + gl_WorkGroupID.x;
    if (item >= u_count) return;
    uvec4 it = u_items[item];
    int s = int(it.x);
    ivec3 sc = ivec3(s % u_atlas_slots.x, (s / u_atlas_slots.x) % u_atlas_slots.y,
                     s / (u_atlas_slots.x * u_atlas_slots.y));
    ivec3 gid = sc * 10 + ivec3(gl_LocalInvocationID);
    imageStore(u_volume, gid, vec4(uintBitsToFloat(it.y), 0.0, 0.0, 0.0));
    imageStore(u_id_volume, gid, uvec4(it.z, 0u, 0u, 0u));
    imageStore(u_norm_volume, gid, vec4(0.0));
}
"""


# One workgroup per listed slot: how steep the stored distances are in each of its eight 4^3
# corners, as millimetres of value per millimetre, in eighths, rounded up; 255 = that or more.
# Between texels the value is trilinear, so in a cell its slope along an axis lies among the four
# edges' and their largest bound the gradient. The march samples the brick at texels 0 to 9.
_STEEP_SRC = """#version 430
layout(local_size_x = 10, local_size_y = 10, local_size_z = 10) in;
layout(r16f, binding = 0) readonly uniform image3D u_volume;
layout(r16ui, binding = 1) readonly uniform uimage3D u_id_volume;
// (slot, float bits of the voxel, of the band, the answer): 0 = there is a surface near, 1 = all of
// it is as far outside as is stored, 2 and up = inside, the id in its middle in bits 2 and up.
layout(std430, binding = 3) buffer SlotList { uvec4 u_items[]; };
layout(std430, binding = """ + str(STEEP_BINDING) + """) buffer SteepBlock { uint u_steep[]; };
uniform uint  u_base;
uniform uint  u_count;
uniform ivec3 u_atlas_slots;
shared float s_d[1000];
shared uint  s_out[8];
void main() {
    uint item = u_base + gl_WorkGroupID.x;
    uvec4 it = u_items[min(item, u_count - 1u)];
    int s = int(it.x), me = int(gl_LocalInvocationIndex);
    ivec3 sc = ivec3(s % u_atlas_slots.x, (s / u_atlas_slots.x) % u_atlas_slots.y,
                     s / (u_atlas_slots.x * u_atlas_slots.y));
    s_d[me] = imageLoad(u_volume, sc * 10 + ivec3(gl_LocalInvocationID)).r;
    memoryBarrierShared();
    barrier();
    if (me < 8) {
        ivec3 lo = 4 * ivec3(me & 1, (me >> 1) & 1, me >> 2);
        float most = 0.0;
        for (int i = 0; i < 125; ++i) {
            ivec3 c = lo + ivec3(i % 5, (i / 5) % 5, i / 25);
            int a = c.x + 10 * c.y + 100 * c.z;
            vec3 g = vec3(0.0);
            for (int k = 0; k < 4; ++k) {
                int u = k & 1, v = k >> 1;
                int x = a + 10 * u + 100 * v, y = a + u + 100 * v, z = a + u + 10 * v;
                g = max(g, abs(vec3(s_d[x + 1] - s_d[x], s_d[y + 10] - s_d[y], s_d[z + 100] - s_d[z])));
            }
            most = max(most, dot(g, g));
        }
        s_out[me] = uint(min(ceil(sqrt(most) / uintBitsToFloat(it.y) * 8.0), 255.0));
    }
    memoryBarrierShared();
    barrier();
    if (me >= 2 || item >= u_count) return;
    int f = 4 * me;
    u_steep[2 * s + me] = s_out[f] | (s_out[f + 1] << 8) | (s_out[f + 2] << 16) | (s_out[f + 3] << 24);
    if (me > 0) return;
    // No slope in any corner: one value all over.
    uint any_ = 0u;
    for (int i = 0; i < 8; ++i) any_ |= s_out[i];
    uint answer = 0u;
    if (any_ == 0u && abs(s_d[0]) >= 0.99 * uintBitsToFloat(it.z))
        answer = (s_d[0] > 0.0) ? 1u : 2u | (imageLoad(u_id_volume, sc * 10 + 5).r << 2);
    u_items[item].w = answer;
}
"""


def _gl(name, args, res=None):
    try:
        return _loader.get(name, args, res)
    except Exception as e:
        fld_logger.render_debug(f"OpenGL function {name} not loaded: {e}")
        return None


class FieldVolumeSet:
    _clear_prog = _steep_prog = None

    def __init__(self):
        self.volumes = {}               # label -> FieldVolume, in pack order
        self.tex_id = 0
        self.id_tex_id = 0
        self.norm_tex_id = 0
        self.page_ssbo = 0
        self.desc_ssbo = 0
        self.cut_ssbo = 0
        self.steep_ssbo = 0             # how steep each slot is (`measure_steepness`)
        self.cut_data = pack_cuts([])[0]
        self.atlas = (0, 0, 0)          # slots per atlas axis
        self.capacity = 0
        self._free = []                 # free slot indices, popped from the end
        self._used = 0                  # slots ever handed out (the high-water mark)
        self.page_data = pack_pages([])
        self.desc_data = pack_descriptors([])
        self._packed = False
        self._desc_dirty = False
        self.budget_scale = {}          # label -> voxel multiplier from the memory budget
        self._refused = False           # the last `_tex3d` calls: one got no memory
        self.room = None                # most slots the graphics card gave memory for, once it refused
        self.brick_s = {}               # part -> seconds a brick of it took to bake, last time
        self.base_voxel = {}            # label -> voxel before budget_scale (settle_voxels)
        self.coarse = set()             # labels last baked at the drag voxel
        self.regridded = set()          # labels `sync` gave another grid, until the bake is done
        self.bake_settings = None       # (resolution, band voxels, budget MB) last baked at
        self.overrides = {}             # label -> the part's VoxelSize it was baked at
        self._no_sid_reported = set()
        self._failed_reported = set()
        self._bake_cache = self._scan_cache = None

    def program_caches(self):
        """(scan, bake) compute-program caches, made on first use."""
        if self._bake_cache is None:
            from freecad.fields.core.render.compute_program_cache import ComputeProgramCache
            self._bake_cache = ComputeProgramCache(max_entries=256,
                                                   dump_name="fld_scene_bake_debug.glsl")
            self._scan_cache = ComputeProgramCache(max_entries=256,
                                                   dump_name="fld_scene_scan_debug.glsl")
        return self._scan_cache, self._bake_cache

    # ---- the set ---------------------------------------------------------------------

    def ordered(self):
        return list(self.volumes.values())

    def sync(self, specs):
        """Fit the set to `specs`: dicts with label, bbox_min, bbox_max, voxel,
        band_voxels and optionally is_overlay, lip. Returns (refitted, removed) label
        lists. Refitted fields (new ones included) hold no slots and need a full bake. One that
        only got another box keeps what is baked and is put into `regridded`: it needs a bake of
        where it changed."""
        new, refitted = {}, []
        for s in specs:
            if s.get("ref_of"):
                continue
            label = s["label"]
            old = self.volumes.get(label)
            fv, changed = fit_field(label, s["bbox_min"], s["bbox_max"], s["voxel"],
                                    s["band_voxels"], is_overlay=s.get("is_overlay", False),
                                    lip=s.get("lip", 1.0), old=old)
            if changed:
                spare = carry_over(old, fv)
                if spare is not None:       # another box: what is baked stays, in a new grid
                    self.free_slots(spare)
                    self.regridded.add(label)
                else:
                    if old is not None:
                        self.free_slots(old.slots())
                    refitted.append(label)
                self._packed = False
            if self._apply(fv, s):
                self._desc_dirty = True
            new[label] = fv
        for s in specs:
            member = new.get(s.get("ref_of"))
            if member is None:
                continue
            old = self.volumes.get(s["label"])
            fv = old if old is not None and old.ref is member else FieldVolume(
                label=s["label"], voxel=member.voxel, band=member.band, origin=member.origin,
                dims=member.dims, pages=member.pages, ref=member)
            fv.is_overlay = bool(s.get("is_overlay", True))
            if self._apply(fv, s) or fv is not old:
                self._desc_dirty = True
            new[s["label"]] = fv
        removed = [k for k in self.volumes if k not in new]
        for k in removed:
            self.free_slots(self.volumes[k].slots())
            self.budget_scale.pop(k, None)
            self.coarse.discard(k)
        if removed:
            left = {object_label(k) for k in new}
            self.brick_s = {k: s for k, s in self.brick_s.items() if k in left}
        if refitted or removed or list(new) != list(self.volumes):
            self._packed = False
        self.volumes = new
        return refitted, removed

    @staticmethod
    def _apply(fv, spec):
        """Copy the draw-time parts of `spec` (frame, cuts, no_trace, copy) onto `fv`. True when
        one changed: the descriptor rows and cut table need repacking, nothing is baked."""
        frame, cuts = spec.get("frame"), tuple(spec.get("cuts", ()))
        no_trace = bool(spec.get("no_trace", False))
        copy = int(spec.get("copy", 0))
        by_formula = bool(spec.get("by_formula", False))
        same = (frame_key(frame) == frame_key(getattr(fv, "frame", None))
                and cuts == getattr(fv, "cuts", ()) and no_trace == getattr(fv, "no_trace", False)
                and copy == getattr(fv, "copy", 0)
                and by_formula == getattr(fv, "by_formula", False))
        fv.frame, fv.cuts, fv.no_trace, fv.copy = frame, cuts, no_trace, copy
        fv.by_formula = by_formula
        return not same

    def apply_frames(self, analytical_data):
        """Update the frame, cuts and no_trace of the volumes `analytical_data` names, and
        repack and upload the descriptor rows and cut table when one changed. Bakes nothing:
        a Placement change or a cutter move costs this and a redraw. True when it repacked."""
        changed = False
        for d in analytical_data:
            fv = self.volumes.get(str(d.get("label")))
            if fv is not None and self._apply(fv, {"frame": d.get("frame"),
                                                    "cuts": d.get("cuts", ()),
                                                    "copy": d.get("copy", 0),
                                                    "by_formula": d.get("by_formula", False),
                                                    "no_trace": d.get("cutter_only", False)}):
                changed = True
        if changed or self._desc_dirty:
            self.pack_descriptor_rows()
            return True
        return False

    def pack_descriptor_rows(self):
        """Rebuild and upload the descriptor SSBO and the cut table (page data untouched)."""
        vols = self.ordered()
        self.cut_data, where = pack_cuts(vols)
        self.desc_data = pack_descriptors(vols, where)
        self.desc_ssbo = self._upload_ssbo(self.desc_ssbo, self.desc_data)
        self.cut_ssbo = self._upload_ssbo(self.cut_ssbo, self.cut_data)
        self._desc_dirty = False

    def rename(self, names):
        """Hand each volume over to its shape's new label, with its slots and voxel: `names` is
        {new label: old label}. A label the set doesn't hold is left out; it bakes as a new one."""
        names = {new: old for new, old in names.items()
                 if old in self.volumes and new not in self.volumes
                 and self.volumes[old].ref is None}
        for new, old in names.items():
            fv = self.volumes.pop(old)
            fv.label = new
            self.volumes[new] = fv
            for held in (self.budget_scale, self.base_voxel, self.overrides):
                if old in held:
                    held[new] = held.pop(old)
            if old in self.coarse:
                self.coarse.discard(old)
                self.coarse.add(new)
        if names:
            self._packed = False

    def remove(self, label):
        fv = self.volumes.pop(label, None)
        if fv is not None:
            self.free_slots(fv.slots())
            self._packed = False

    def pack(self):
        """Re-pack the page offsets and the descriptor rows when the set changed, else
        refresh the page data in place. Uploads both SSBOs when GL is available."""
        vols = self.ordered()
        if not self._packed:
            self.page_data = pack_pages(vols)
            self._packed = True
        else:
            for fv in vols:
                if fv.ref is not None:
                    continue
                n = fv.pages.size
                self.page_data[fv.page_offset:fv.page_offset + n] = with_clearance(fv.pages).ravel()
        self.page_ssbo = self._upload_ssbo(self.page_ssbo, self.page_data)
        self.pack_descriptor_rows()

    # ---- slots -----------------------------------------------------------------------

    def free_slots(self, slots):
        self._free.extend(int(s) for s in slots)

    def alloc_slot(self):
        """A free slot index, or None when the atlas is full."""
        if self._free:
            return self._free.pop()
        if self._used < self.capacity:
            self._used += 1
            return self._used - 1
        return None

    def slots_in_use(self):
        return self._used - len(self._free)

    def reset_slots(self):
        """Every field's pages OUTSIDE and every slot free (the atlas lost its contents)."""
        for fv in self.volumes.values():
            fv.pages[...] = PAGE_OUTSIDE
        self._free = []
        self._used = 0

    def ensure_capacity(self, needed):
        """Grow the atlas to hold `needed` slots. True when it was reallocated, which
        loses every slot (the caller must then bake every field in full)."""
        if needed <= self.capacity and self.tex_id:
            return False
        self._allocate_atlas(needed)
        return True

    def grow_atlas(self, needed, cap=None):
        """Grow the atlas to hold `needed` slots KEEPING every slot: the x and y slot
        counts stay, only z grows, so `slot_coords` of every held slot is unchanged and
        the old textures copy into the bottom of the new ones (glCopyImageSubData).
        False (nothing changed) when there is no atlas yet, z would pass the axis limit,
        the result would hold more than `cap` slots, or the copy entry point is missing;
        the caller then reallocates and re-bakes."""
        ax, ay, az = self.atlas
        if not self.tex_id or needed <= self.capacity or ax * ay == 0:
            return False
        nz = -(-int(needed) // (ax * ay))
        if nz > MAX_ATLAS_AXIS_SLOTS or (cap is not None and ax * ay * nz > cap):
            return False
        copy = _gl("glCopyImageSubData", [ctypes.c_uint, ctypes.c_uint, ctypes.c_int,
                                          ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                          ctypes.c_uint, ctypes.c_uint, ctypes.c_int,
                                          ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                          ctypes.c_int, ctypes.c_int, ctypes.c_int])
        if not copy:
            return False
        w, h, d_old, d_new = ax * SLOT, ay * SLOT, az * SLOT, nz * SLOT
        old = (self.tex_id, self.id_tex_id, self.norm_tex_id)
        new = (self._tex3d(GL_R16F, w, h, d_new, linear=True),
               self._tex3d(GL_R16UI, w, h, d_new, linear=False),
               self._tex3d(GL_RGBA8_SNORM, w, h, d_new, linear=True))
        if not all(new):
            self._delete(list(new))
            return False
        for src, dst in zip(old, new):
            copy(src, GL_TEXTURE_3D, 0, 0, 0, 0, dst, GL_TEXTURE_3D, 0, 0, 0, 0, w, h, d_old)
        self._delete(list(old))
        self.tex_id, self.id_tex_id, self.norm_tex_id = new
        self.atlas = (ax, ay, nz)
        self._size_steepness(ax * ay * nz, keep=self.capacity)
        self.capacity = ax * ay * nz
        fld_logger.render_debug(
            f"FieldVolumeSet: atlas grown to {ax}x{ay}x{nz} slots ({self.capacity}), "
            f"{self.atlas_bytes() / 1048576.0:.1f} MB, slots kept")
        return True

    def atlas_bytes(self):
        return self.capacity * SLOT_BYTES

    # ---- GL resources ----------------------------------------------------------------

    def _tex3d(self, fmt, w, h, d, linear):
        glGenTextures = _gl("glGenTextures", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])
        glBindTexture = _gl("glBindTexture", [ctypes.c_uint, ctypes.c_uint])
        glTexParameteri = _gl("glTexParameteri", [ctypes.c_uint, ctypes.c_uint, ctypes.c_int])
        glTexStorage3D = _gl("glTexStorage3D", [ctypes.c_uint, ctypes.c_int, ctypes.c_uint,
                                                ctypes.c_int, ctypes.c_int, ctypes.c_int])
        if not (glGenTextures and glTexStorage3D):
            return 0
        tid = (ctypes.c_uint * 1)()
        glGenTextures(1, tid)
        glBindTexture(GL_TEXTURE_3D, tid[0])
        filt = GL_LINEAR if linear else GL_NEAREST
        glTexParameteri(GL_TEXTURE_3D, GL_TEXTURE_MIN_FILTER, filt)
        glTexParameteri(GL_TEXTURE_3D, GL_TEXTURE_MAG_FILTER, filt)
        for wrap in (GL_TEXTURE_WRAP_S, GL_TEXTURE_WRAP_T, GL_TEXTURE_WRAP_R):
            glTexParameteri(GL_TEXTURE_3D, wrap, GL_CLAMP_TO_EDGE)
        get_error = _gl("glGetError", [], ctypes.c_uint)
        for _ in range(8):              # what someone else left behind is not ours
            if not (get_error and get_error()):
                break
        glTexStorage3D(GL_TEXTURE_3D, 1, fmt, w, h, d)
        glBindTexture(GL_TEXTURE_3D, 0)
        if get_error and get_error():   # out of memory: the texture exists, but holds nothing
            self._refused = True
            self._delete([tid[0]])
            return 0
        return tid[0]

    def _delete(self, ids):
        ids = [i for i in ids if i]
        if not ids:
            return
        glDeleteTextures = _gl("glDeleteTextures", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])
        if glDeleteTextures:
            glDeleteTextures(len(ids), (ctypes.c_uint * len(ids))(*ids))

    def _upload_ssbo(self, buf_id, data):
        glGenBuffers = _gl("glGenBuffers", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])
        glBindBuffer = _gl("glBindBuffer", [ctypes.c_uint, ctypes.c_uint])
        glBufferData = _gl("glBufferData", [ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_void_p,
                                            ctypes.c_uint])
        if not (glGenBuffers and glBindBuffer and glBufferData):
            return buf_id
        if not buf_id:
            buf = (ctypes.c_uint * 1)()
            glGenBuffers(1, buf)
            buf_id = buf[0]
        data = np.ascontiguousarray(data, dtype=np.uint32)
        glBindBuffer(GL_SHADER_STORAGE_BUFFER, buf_id)
        glBufferData(GL_SHADER_STORAGE_BUFFER, data.nbytes, data.ctypes.data, GL_DYNAMIC_DRAW)
        glBindBuffer(GL_SHADER_STORAGE_BUFFER, 0)
        return buf_id

    def _delete_buffers(self, ids):
        ids = [i for i in ids if i]
        glDeleteBuffers = _gl("glDeleteBuffers", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])
        if ids and glDeleteBuffers:
            glDeleteBuffers(len(ids), (ctypes.c_uint * len(ids))(*ids))

    def _allocate_atlas(self, capacity):
        """A new, empty atlas of `capacity` slots, or of as many as the graphics card has memory for:
        `room` then says how many that is."""
        self._delete([self.tex_id, self.id_tex_id, self.norm_tex_id])
        while True:
            self.atlas = atlas_shape(capacity)
            ax, ay, az = self.atlas
            self.capacity = ax * ay * az
            w, h, d = ax * SLOT, ay * SLOT, az * SLOT
            self._refused = False
            self.tex_id = self._tex3d(GL_R16F, w, h, d, linear=True)
            self.id_tex_id = self._tex3d(GL_R16UI, w, h, d, linear=False)
            self.norm_tex_id = self._tex3d(GL_RGBA8_SNORM, w, h, d, linear=True)
            if not self._refused or capacity <= LEAST_ROOM:
                break
            self._delete([self.tex_id, self.id_tex_id, self.norm_tex_id])
            capacity = self.room = max(int(capacity * 0.8), LEAST_ROOM)
        self._size_steepness(self.capacity)
        self.reset_slots()
        fld_logger.render_debug(
            f"FieldVolumeSet: atlas {ax}x{ay}x{az} slots ({self.capacity}), "
            f"{self.atlas_bytes() / 1048576.0:.1f} MB")

    def _size_steepness(self, capacity, keep=0):
        """A steepness buffer for `capacity` slots, with what the old one held of the first `keep`."""
        gen = _gl("glGenBuffers", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])
        bind = _gl("glBindBuffer", [ctypes.c_uint, ctypes.c_uint])
        fill = _gl("glBufferData", [ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint])
        copy = _gl("glCopyBufferSubData", [ctypes.c_uint, ctypes.c_uint, ctypes.c_ssize_t,
                                           ctypes.c_ssize_t, ctypes.c_ssize_t])
        if not (gen and bind and fill):
            return
        # All ones: "as steep as can be", so a slot nobody measured is crossed in careful steps.
        data = np.full(max(capacity, 1) * STEEP_BYTES, 255, dtype=np.uint8)
        new = (ctypes.c_uint * 1)()
        gen(1, new)
        bind(GL_COPY_WRITE_BUFFER, new[0])
        fill(GL_COPY_WRITE_BUFFER, data.nbytes, data.ctypes.data, GL_DYNAMIC_DRAW)
        if keep and self.steep_ssbo and copy:
            bind(GL_COPY_READ_BUFFER, self.steep_ssbo)
            copy(GL_COPY_READ_BUFFER, GL_COPY_WRITE_BUFFER, 0, 0, keep * STEEP_BYTES)
            bind(GL_COPY_READ_BUFFER, 0)
        bind(GL_COPY_WRITE_BUFFER, 0)
        self._delete_buffers([self.steep_ssbo])
        self.steep_ssbo = new[0]

    def _run_on_slots(self, prog, items, read_back=False):
        """Dispatch `prog`, one workgroup per row of `items`, with the atlas images bound. Returns
        `items` as the shader left them when `read_back`."""
        glGenBuffers = _gl("glGenBuffers", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])
        glBindBuffer = _gl("glBindBuffer", [ctypes.c_uint, ctypes.c_uint])
        glBufferData = _gl("glBufferData", [ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_void_p,
                                            ctypes.c_uint])
        glBindBufferBase = _gl("glBindBufferBase", [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint])
        n = len(items)
        data = np.ascontiguousarray(items, dtype=np.uint32)
        buf = (ctypes.c_uint * 1)()
        glGenBuffers(1, buf)
        glBindBuffer(GL_SHADER_STORAGE_BUFFER, buf[0])
        glBufferData(GL_SHADER_STORAGE_BUFFER, data.nbytes, data.ctypes.data, GL_DYNAMIC_DRAW)
        glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 3, buf[0])
        prog.use()
        prog.set_1ui("u_count", n)
        prog.set_3iv("u_atlas_slots", 1, list(self.atlas))
        self.bind_images()
        for base in range(0, n, 65535):
            prog.set_1ui("u_base", base)
            prog.dispatch_compute(min(65535, n - base), 1, 1)
        memory_barrier(GL_SHADER_IMAGE_ACCESS_BARRIER_BIT | GL_SHADER_STORAGE_BARRIER_BIT
                       | GL_BUFFER_UPDATE_BARRIER_BIT)
        self.unbind_images()
        out = None
        if read_back:
            read = _gl("glGetBufferSubData", [ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_ssize_t,
                                              ctypes.c_void_p])
            out = np.zeros_like(data)
            glBindBuffer(GL_SHADER_STORAGE_BUFFER, buf[0])
            read(GL_SHADER_STORAGE_BUFFER, 0, out.nbytes, out.ctypes.data)
            glBindBuffer(GL_SHADER_STORAGE_BUFFER, 0)
        self._delete_buffers([buf[0]])
        return out

    def measure_steepness(self, items):
        """Measure freshly baked slots: `items` is an (n, 4) uint32 array of (slot, float bits of
        the voxel, of the band, 0). Returns what is in each, as the scan flags it: 0 = keep it,
        1 = nothing, wholly outside, 2 + 4 * id = wholly inside.

        The march steps by the steepness. The field's own Lipschitz bound is the worst of the
        whole shape: the dragon's rays took four times as long by it, and of the bricks it made
        the scan keep, nine in ten turned out to hold nothing."""
        glBindBufferBase = _gl("glBindBufferBase", [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint])
        if not (len(items) and self.tex_id and self.steep_ssbo and glBindBufferBase):
            return np.zeros(len(items), dtype=np.uint32)
        if FieldVolumeSet._steep_prog is None:
            p = GLProgram()
            p.compile_compute(_STEEP_SRC)
            FieldVolumeSet._steep_prog = p
        glBindBufferBase(GL_SHADER_STORAGE_BUFFER, STEEP_BINDING, self.steep_ssbo)
        return self._run_on_slots(FieldVolumeSet._steep_prog, items, read_back=True)[:, 3]

    def clear_slots(self, items):
        """Fill each listed slot: `items` is an (n, 4) uint32 array of
        (slot, float bits of the distance, surface id, 0)."""
        if not (len(items) and self.tex_id
                and _gl("glGenBuffers", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])):
            return
        if FieldVolumeSet._clear_prog is None:
            p = GLProgram()
            p.compile_compute(_CLEAR_SRC)
            FieldVolumeSet._clear_prog = p
        self._run_on_slots(FieldVolumeSet._clear_prog, items)

    def bind_images(self):
        bind_image_texture(0, self.tex_id, GL_READ_WRITE, GL_R16F, layered=True)
        bind_image_texture(1, self.id_tex_id, GL_READ_WRITE, GL_R16UI, layered=True)
        bind_image_texture(2, self.norm_tex_id, GL_READ_WRITE, GL_RGBA8_SNORM, layered=True)

    def unbind_images(self):
        bind_image_texture(0, 0, GL_READ_WRITE, GL_R16F)
        bind_image_texture(1, 0, GL_READ_WRITE, GL_R16UI)
        bind_image_texture(2, 0, GL_READ_WRITE, GL_RGBA8_SNORM)

    def bind_buffers(self):
        """Bind the page SSBO and the descriptor SSBO at the march's binding points."""
        glBindBufferBase = _gl("glBindBufferBase", [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint])
        if glBindBufferBase:
            glBindBufferBase(GL_SHADER_STORAGE_BUFFER, PAGE_BINDING, self.page_ssbo)
            glBindBufferBase(GL_SHADER_STORAGE_BUFFER, DESC_BINDING, self.desc_ssbo)
            glBindBufferBase(GL_SHADER_STORAGE_BUFFER, CUT_BINDING, self.cut_ssbo)
            glBindBufferBase(GL_SHADER_STORAGE_BUFFER, STEEP_BINDING, self.steep_ssbo)

    # ---- readback (live probes and tests) --------------------------------------------

    def distance_sampler(self, label):
        """Copy the atlas off the GPU now (needs the GL context) and return
        sample(points) -> `label`'s distance at each world point (nearest voxel, floor).
        sample raises ValueError outside that field's page grid."""
        get_tex = _gl("glGetTexImage", [ctypes.c_uint, ctypes.c_int, ctypes.c_uint,
                                        ctypes.c_uint, ctypes.c_void_p])
        bind = _gl("glBindTexture", [ctypes.c_uint, ctypes.c_uint])
        ax, ay, az = self.atlas
        atlas = np.empty((az * SLOT, ay * SLOT, ax * SLOT), dtype=np.float32)
        bind(GL_TEXTURE_3D, self.tex_id)
        get_tex(GL_TEXTURE_3D, 0, 0x1903, 0x1406, atlas.ctypes.data)   # GL_RED, GL_FLOAT
        bind(GL_TEXTURE_3D, 0)
        fv = self.volumes[label]
        pages, shape, band, voxel = fv.pages.copy(), self.atlas, fv.band, fv.voxel
        vmin = (fv.origin.x, fv.origin.y, fv.origin.z)
        grid = tuple(d * BRICK for d in fv.dims)

        def sample(points):
            out = []
            for p in points:
                v = [int(np.floor((p[k] - vmin[k]) / voxel)) for k in range(3)]
                if not all(0 <= v[k] < grid[k] for k in range(3)):
                    raise ValueError(f"{p} is outside the page grid (voxel {v}, grid {grid})")
                page = int(pages[v[2] // BRICK, v[1] // BRICK, v[0] // BRICK])
                if page == PAGE_OUTSIDE:
                    out.append(band)
                elif page & INSIDE_BIT:
                    out.append(-band)
                else:
                    sx, sy, sz = slot_coords(page, shape)
                    out.append(float(atlas[sz * SLOT + v[2] % BRICK + 1,
                                           sy * SLOT + v[1] % BRICK + 1,
                                           sx * SLOT + v[0] % BRICK + 1]))
            return out
        return sample

    @classmethod
    def destroy_programs(cls):
        for prog in (cls._clear_prog, cls._steep_prog):
            if prog is not None and hasattr(prog, "destroy"):
                try:
                    prog.destroy()
                except Exception as e:
                    fld_logger.render_debug(f"FieldVolumeSet.destroy_programs: {e}")
        cls._clear_prog = cls._steep_prog = None

    def destroy(self):
        """Free the atlas textures and both SSBOs; the set becomes empty."""
        for cache in (self._bake_cache, self._scan_cache):
            if cache is not None:
                cache.destroy_all()
        self._bake_cache = self._scan_cache = None
        self.budget_scale = {}
        self.base_voxel = {}
        self.coarse = set()
        self.bake_settings = None
        self.overrides = {}
        self._delete([self.tex_id, self.id_tex_id, self.norm_tex_id])
        self._delete_buffers([self.page_ssbo, self.desc_ssbo, self.cut_ssbo, self.steep_ssbo])
        self.tex_id = self.id_tex_id = self.norm_tex_id = 0
        self.page_ssbo = self.desc_ssbo = self.cut_ssbo = self.steep_ssbo = 0
        self.capacity = 0
        self.atlas = (0, 0, 0)
        self.volumes = {}
        self._free = []
        self._used = 0
        self._packed = False
        FieldVolumeSet.destroy_programs()
