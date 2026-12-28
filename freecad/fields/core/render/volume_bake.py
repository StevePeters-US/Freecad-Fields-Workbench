# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/render/volume_bake.py

The sparse per-field bake. `bake_fields(vset, ...)` bakes each field into its
own `FieldVolume` of a `FieldVolumeSet`, sharing one atlas:

1. **Scan.** The field's `block_scan` dispatch flags every brick of its volume:
   0 = the surface may be near, 1 = wholly outside, 2 = wholly inside (with the surface id
   at the brick's centre in bits 2 and up). The flags are
   read back to the CPU.
2. **Pages.** A brick flagged 0 gets an atlas slot, starting at +band. A wholly-inside
   brick is an INSIDE page carrying that surface id; the rest stay OUTSIDE.
3. **Bake.** The field's `scene_bake` shader runs once per texel of each slotted brick.

The atlas grows as needed up to the memory budget (`get_voxel_memory_mb`). Past it the
field holding the most slots is coarsened (`vset.budget_scale`) and refitted.
"""
import ctypes
import math
import struct
import time

import numpy as np
import FreeCAD

from freecad.fields.core import fld_logger
from freecad.fields.core.gl.gl_texture3d import _loader
from freecad.fields.core.gl.gl_program import memory_barrier, GL_SHADER_IMAGE_ACCESS_BARRIER_BIT
from freecad.fields.core.render.brick_bounds import surely_outside
from freecad.fields.core.render.render_label import object_label
from freecad.fields.core.render.tree_item_status import _mark_tree_item_failed
from freecad.fields.core.render.volume_fit import (
    BRICK, SLOT, APRON, PAGE_OUTSIDE, INSIDE_BIT, SLOT_BYTES, slot_budget, atlas_shape,
)

GL_SHADER_STORAGE_BUFFER = 0x90D2
GL_DYNAMIC_DRAW          = 0x88E8
GL_SHADER_STORAGE_BARRIER_BIT = 0x00002000
GL_BUFFER_UPDATE_BARRIER_BIT  = 0x00000200


def _gl(name, args, res=None):
    try:
        return _loader.get(name, args, res)
    except Exception as e:
        fld_logger.render_debug(f"OpenGL function {name} not loaded: {e}")
        return None


glGenBuffers = _gl("glGenBuffers", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])
glBindBuffer = _gl("glBindBuffer", [ctypes.c_uint, ctypes.c_uint])
glBufferData = _gl("glBufferData", [ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint])
glBindBufferBase = _gl("glBindBufferBase", [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint])
glDeleteBuffers = _gl("glDeleteBuffers", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])
glGetBufferSubData = _gl("glGetBufferSubData", [ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_ssize_t, ctypes.c_void_p])

#: A bake of fewer bricks says little about how long one takes.
TIMED_BRICKS = 256
# Block edge, in voxels, of the per-field saturation scan: one brick.
SCAN_BLOCK = BRICK

# Defined beside SdfField.scan_bound, which applies it; see there.
from freecad.fields.core.sdf.sdf_field import LIPSCHITZ_SAFETY  # noqa: E402

# Bake threads per workgroup; must match `local_size_x` in the scene_bake shader.
BAKE_LOCAL = 64
SLOT_TEXELS = SLOT ** 3
# Bricks baked at a time: 128 MB of the atlas.
BATCH_BRICKS = 16384


def field_lipschitz(fld):
    """`fld.lipschitz()` as a usable number: >= 1.0, never NaN, never raising."""
    try:
        lip = float(fld.lipschitz())
    except Exception:
        return 1.0
    if not (lip == lip) or lip in (float("inf"), float("-inf")):
        return 1.0
    return max(lip, 1.0)


def scan_reach(volume, fld, part=1.0):
    """How far a brick's centre value can read from zero and still have a texel of the
    slot (BRICK voxels and an apron each side) inside the band: the band plus the
    field's `scan_bound` over the half diagonal of the slot's texel centres. `fld` None
    is a unit-Lipschitz field. `part`: the same for a cube of that share of the slot's edge."""
    half = 0.5 * (BRICK + 2 * APRON - 1) * volume.voxel * part
    h = math.sqrt(3.0) * half
    if fld is None:
        return float(volume.band) + LIPSCHITZ_SAFETY * h
    try:
        bound = float(fld.scan_bound(h))
    except Exception:
        bound = LIPSCHITZ_SAFETY * field_lipschitz(fld) * h
    if not (bound == bound) or bound == float("inf"):
        bound = LIPSCHITZ_SAFETY * h
    return float(volume.band) + max(bound, 0.0)


def _float_bits(x):
    return struct.unpack("<I", struct.pack("<f", float(x)))[0]


class _Ssbo:
    """A scratch SSBO bound at one binding point; freed by `close()`."""

    def __init__(self, binding, data=None, nbytes=None):
        self.id = 0
        if not (glGenBuffers and glBindBuffer and glBufferData and glBindBufferBase):
            return
        ids = (ctypes.c_uint * 1)()
        glGenBuffers(1, ids)
        self.id = ids[0]
        glBindBuffer(GL_SHADER_STORAGE_BUFFER, self.id)
        if data is not None:
            data = np.ascontiguousarray(data)
            glBufferData(GL_SHADER_STORAGE_BUFFER, data.nbytes, data.ctypes.data, GL_DYNAMIC_DRAW)
        else:
            glBufferData(GL_SHADER_STORAGE_BUFFER, nbytes, None, GL_DYNAMIC_DRAW)
        glBindBufferBase(GL_SHADER_STORAGE_BUFFER, binding, self.id)

    def read_u32(self, count):
        out = np.zeros(count, dtype=np.uint32)
        if self.id and glGetBufferSubData:
            glBindBuffer(GL_SHADER_STORAGE_BUFFER, self.id)
            glGetBufferSubData(GL_SHADER_STORAGE_BUFFER, 0, out.nbytes, out.ctypes.data)
        return out

    def close(self):
        if self.id and glDeleteBuffers:
            glDeleteBuffers(1, (ctypes.c_uint * 1)(self.id))
        self.id = 0


class _FieldResources:
    """The 2D/3D textures and SSBOs a field's GLSL samples, bound for one dispatch pair."""

    def __init__(self, d, renderer):
        from freecad.fields.core.sdf.gpu_field_eval import GpuFieldEvaluator
        ctx = d["ctx"]
        self.ctx = ctx
        self.tex_ids = GpuFieldEvaluator._bind_textures(None, None, ctx, base_unit=1)
        self.tex3d_props = {}
        self.buf_ids = None
        self.K = 0
        self._bind_3d(d, renderer)
        self._bind_ssbos()

    def _bind_3d(self, d, renderer):
        ctx = self.ctx
        sampler3d_names = getattr(ctx, "sampler3d_names", [])
        providers = getattr(ctx, "sampler3d_providers", {})
        if not sampler3d_names or renderer is None:
            return
        # The distinct copies of an array share their owner's texture (same source, same names).
        label = d.get("owner", d.get("label", getattr(ctx, "prefix", "")))
        action = getattr(renderer, "_last_action", None)
        next_unit = 1 + len(getattr(ctx, "sampler2d_names", []))
        glActiveTexture0 = _gl("glActiveTexture", [ctypes.c_uint])
        glBindTexture0 = _gl("glBindTexture", [ctypes.c_uint, ctypes.c_uint])
        for sname in sampler3d_names:
            provider = providers.get(sname)
            if provider is None:
                fld_logger.error(
                    f"scene_bake: sampler3D {sname} has no provider; it will "
                    f"sample texture unit 0. The field's to_glsl must call "
                    f"ctx.sampler3d(hint, provider=self).")
                continue
            entry = renderer._get_field_texture3d(label, sname, provider, action)
            if not entry or not glActiveTexture0 or not glBindTexture0:
                continue
            unit = next_unit
            next_unit += 1
            glActiveTexture0(0x84C0 + unit)
            glBindTexture0(0x806F, entry["tex"].id)
            self.tex3d_props[sname] = ("int", unit)
            # Which uniform belongs to which sampler is recorded at compile
            # time. Do NOT match on the name: one context compiles a
            # whole tree, so two cages both spell "wmin".
            uni_map = getattr(ctx, "sampler3d_uniforms", {}).get(sname, {})
            for suffix, (utype, val) in entry.get("uniforms", {}).items():
                uname = uni_map.get(suffix)
                if uname is None:
                    fld_logger.error(
                        f"scene_bake: {sname} supplied uniform '{suffix}' that its "
                        f"to_glsl never registered with ctx.sampler3d_uniform(); it "
                        f"will keep its compile-time placeholder value.")
                    continue
                self.tex3d_props[uname] = (utype, val)

    def _bind_ssbos(self):
        ctx = self.ctx
        ssbo_names = getattr(ctx, "ssbo_names", [])
        self.K = len(ssbo_names)
        if not self.K or not (glGenBuffers and glBindBuffer and glBufferData and glBindBufferBase):
            return
        self.buf_ids = (ctypes.c_uint * self.K)()
        glGenBuffers(self.K, self.buf_ids)
        for idx, sname in enumerate(ssbo_names):
            field = ctx.ssbo_fields.get(sname)
            if not field:
                continue
            # A field that registers an SSBO packs it, via this one hook.
            packer = getattr(field, "ssbo_packer", None)
            if packer is None:
                fld_logger.warn(
                    f"scene_bake: {sname} was registered with ctx.ssbo() by "
                    f"{type(field).__name__}, which has no ssbo_packer(); "
                    f"the buffer will be left unbound.")
                continue
            packed = packer(sname)
            glBindBuffer(GL_SHADER_STORAGE_BUFFER, self.buf_ids[idx])
            glBufferData(GL_SHADER_STORAGE_BUFFER, packed.nbytes, packed.ctypes.data, GL_DYNAMIC_DRAW)
            glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 4 + idx, self.buf_ids[idx])

    def set_samplers(self, prog):
        for idx_s, sname in enumerate(getattr(self.ctx, "sampler2d_names", [])):
            prog.set_1i(sname, 1 + idx_s)
        for uname, (utype, val) in self.tex3d_props.items():
            prog.set_uniform(uname, utype, val)

    def close(self):
        from freecad.fields.core.sdf.gpu_field_eval import GpuFieldEvaluator
        if self.buf_ids is not None and glDeleteBuffers:
            glDeleteBuffers(self.K, self.buf_ids)
        GpuFieldEvaluator._unbind_textures(None, self.tex_ids, base_unit=1)


# ---- per-field bake into a FieldVolumeSet -------------------------------

FULL = "full"       # dirty value: bake the field in full
ALL = "*"           # dirty key: every field


def _label(d):
    return str(d.get("label", getattr(d.get("ctx"), "prefix", "")))


def work_for(dirty, label):
    """What `dirty` ({label | object label | ALL: region | FULL}) asks of field `label`:
    FULL, a (min, max) world region, or None for nothing. A key that is an object label
    covers every branch of that object; several regions are unioned."""
    from freecad.fields.core.render.render_label import object_label
    if dirty is None or ALL in dirty:
        return FULL
    hits = [dirty[k] for k in (label, object_label(label)) if k in dirty]
    if not hits:
        return None
    if any(h is FULL or h == FULL for h in hits):
        return FULL
    mn = FreeCAD.Vector(min(h[0].x for h in hits), min(h[0].y for h in hits),
                        min(h[0].z for h in hits))
    mx = FreeCAD.Vector(max(h[1].x for h in hits), max(h[1].y for h in hits),
                        max(h[1].z for h in hits))
    return (mn, mx)


def _local_box(d):
    """(min, max) of `d`'s box in its volume's own frame (field_volumes.local_box)."""
    from freecad.fields.core.render.field_volumes import local_box
    return local_box(d)


def field_specs(analytical_data, voxels, band_voxels, scales):
    """FieldVolumeSet.sync specs: each field at `voxels[label]` times its budget scale."""
    out = []
    for d in analytical_data:
        lb = _label(d)
        fld = d.get("field")
        out.append(dict(label=lb, bbox_min=_local_box(d)[0], bbox_max=_local_box(d)[1],
                        frame=d.get("frame"), cuts=tuple(d.get("cuts", ())),
                        no_trace=bool(d.get("cutter_only", False)), copy=d.get("copy", 0),
                        by_formula=bool(d.get("by_formula", False)),
                        voxel=voxels[lb] * scales.get(lb, 1.0), band_voxels=band_voxels,
                        is_overlay=bool(d.get("is_overlay", False)),
                        lip=field_lipschitz(fld) if fld is not None else 1.0))
    return out


def _slot_limit(vset, budget_mb, page_count):
    """How many atlas slots the memory budget and the graphics card allow."""
    limit = slot_budget(budget_mb, page_count)
    return limit if vset.room is None else min(limit, vset.room)


def _probe(vset, data, voxels, band_voxels, budget_mb, dirty):
    """`probe_scales` for this call: page counts at the voxels the budget now holds,
    the held count for a field that keeps its grid, an estimate for one that will be
    (re)fitted and scanned in full. Only the latter can be probed."""
    from freecad.fields.core.render.field_volumes import estimate_pages, probe_scales
    scales = vset.budget_scale
    pages, fresh = {}, {}
    for lb, d in data.items():
        v = voxels[lb] * scales.get(lb, 1.0)
        fv = vset.volumes.get(lb)
        w = work_for(dirty, lb)
        if fv is not None and abs(fv.voxel - v) <= 1e-12 * max(v, 1.0) and not (
                w is FULL or w == FULL):
            pages[lb] = fv.page_count()
        else:
            pages[lb] = fresh[lb] = estimate_pages(*_local_box(d), v,
                                                   band_voxels)
    limit = _slot_limit(vset, budget_mb, sum(pages.values()))
    out = probe_scales(pages, scales, limit)
    return {k: s for k, s in out.items() if k in fresh}


def _geo(vset, fv):
    """The volume-like view of one field that `_scan_field`/`_bake_field` read."""
    import types
    scan_cache, bake_cache = vset.program_caches()
    return types.SimpleNamespace(vol_min=fv.origin, voxel=fv.voxel, band=fv.band,
                                 atlas=vset.atlas, _scan_cache=scan_cache,
                                 _bake_cache=bake_cache,
                                 _no_surface_id_reported=vset._no_sid_reported)


def bake_fields(vset, analytical_data, voxels, band_voxels, budget_mb, dirty=None,
                renderer=None):
    """Fit `vset` to `analytical_data` and bake each field that needs it into its own
    volume. `voxels` is {label: mm} (`part_voxels`); `dirty` is {key: region | FULL}
    (see `work_for`), None meaning every field in full. A refitted or new field bakes in
    full; a field `dirty` does not name keeps its slots and pages, and keeps its voxel while
    that stays within `settle_voxels` of the asked one. Over the memory budget
    the field holding the most slots is coarsened first (`budget_scales`).
    Returns {label: bricks baked}, or None when it gave up."""
    from freecad.fields.core.render.field_volumes import (
        budget_scales, settle_voxels, slot_exponents, refine_scales)
    t0 = time.perf_counter()
    # Reference rows (a ghost of a live cutter, a copy of an array) draw a member's volume:
    # they are fitted by `sync` after it and never scanned, baked, budgeted or given a voxel.
    ref_specs = [dict(label=_label(d), ref_of=d["ref_of"], frame=d.get("frame"),
                      cuts=tuple(d.get("cuts", ())), copy=d.get("copy", 0),
                      by_formula=bool(d.get("by_formula", False)),
                      is_overlay=bool(d.get("is_overlay", True)))
                 for d in analytical_data if d.get("ref_of")]
    analytical_data = [d for d in analytical_data if not d.get("ref_of")]
    data = {_label(d): d for d in analytical_data}
    voxels = settle_voxels(analytical_data, voxels, vset.base_voxel)
    vset.base_voxel = dict(voxels)
    if dirty is None:
        # A full bake chooses the budget afresh, so it can give voxel back when the
        # scene got smaller (it would otherwise only ever grow).
        vset.budget_scale = {}
    probe = _probe(vset, data, voxels, band_voxels, budget_mb, dirty)
    batch = BATCH_BRICKS
    obs, refined = {}, False        # {label: {scale: slots}} measured by full scans here
    for _attempt in range(8):
        scales = {**vset.budget_scale, **probe}
        refitted, _removed = vset.sync(field_specs(analytical_data, voxels, band_voxels,
                                                   scales) + ref_specs)
        refitted = set(refitted)
        scans, failed, full = {}, [], set()
        for lb, d in data.items():
            w = FULL if lb in refitted else work_for(dirty, lb)
            if w is None:
                if lb not in vset.regridded:
                    continue
                w = FULL        # another box, and nobody said where it changed
            if w is FULL or w == FULL:
                full.add(lb)
            fv = vset.volumes[lb]
            target = (((0, 0, 0), fv.dims) if w is FULL or w == FULL
                      # The normals and a slot's apron look a voxel farther than its bricks.
                      else fv.brick_range(w[0], w[1], pad=fv.band + 2.0 * fv.voxel))
            if target is None:
                continue
            t_lo, t_hi = target
            fr = fv.brick_range(*_local_box(d), pad=fv.band)
            lo = hi = None
            flags = None
            if fr is not None:
                lo = tuple(max(a, b) for a, b in zip(fr[0], t_lo))
                hi = tuple(min(a, b) for a, b in zip(fr[1], t_hi))
                if any(h <= l for l, h in zip(lo, hi)):
                    lo = hi = None
            if lo is not None:
                try:
                    flags = _scan_field(_geo(vset, fv), d, renderer, lo, hi, _builder())
                except RuntimeError as e:
                    failed.append((d, str(e)))
                    continue
                if (flags == 0).any():
                    # The scan allows for the steepest the whole shape is; what is far from all it
                    # is made of holds nothing.
                    far = surely_outside(d.get("field"), fv, lo, hi)
                    flags = np.where((flags == 0) & far, np.uint32(1), flags)
            scans[lb] = (t_lo, t_hi, lo, hi, flags)

        # ---- slot count and budget --------------------------------------------------
        def _tsl(t_lo, t_hi):
            return (slice(t_lo[2], t_hi[2]), slice(t_lo[1], t_hi[1]), slice(t_lo[0], t_hi[0]))
        per_field = {}
        for lb, fv in vset.volumes.items():
            held = len(fv.slots())
            if lb in scans:
                t_lo, t_hi, lo, hi, flags = scans[lb]
                old = fv.pages[_tsl(t_lo, t_hi)]
                held -= int((old < INSIDE_BIT).sum())
                held += int((flags == 0).sum()) if flags is not None else 0
            per_field[lb] = held
            if lb in full:
                obs.setdefault(lb, {})[scales.get(lb, 1.0)] = held
        if probe:
            # Choose the budget from the coarse probe, then scan once at those voxels.
            from freecad.fields.core.render.field_volumes import extrapolate_slots
            target = dict(vset.budget_scale)
            est = extrapolate_slots(per_field, probe, target)
            pages = sum(fv.page_count() * ((probe[lb] / target.get(lb, 1.0)) ** 3
                                           if lb in probe else 1.0)
                        for lb, fv in vset.volumes.items())
            vset.budget_scale = budget_scales(est, _slot_limit(vset, budget_mb, int(pages)),
                                              target)
            # Nothing of this attempt is kept: every field scanned in full here (a new one
            # the probe did not refit included) must be scanned in full again.
            dirty = None if dirty is None else {**dirty, **{lb: FULL for lb in full}}
            probe = {}
            continue
        total = sum(per_field.values())
        pages = sum(fv.page_count() for fv in vset.volumes.values())
        limit = _slot_limit(vset, budget_mb, pages)
        exps = slot_exponents(obs)
        if total > limit:
            vset.budget_scale = budget_scales(per_field, limit, vset.budget_scale, exps)
            full_card = vset.room is not None and limit == vset.room
            fld_logger.warn(
                (f"Field volumes: the graphics card has no more than "
                 f"{limit * SLOT_BYTES // 1048576} MB for them; coarsened " if full_card else
                 f"Field volumes: the surfaces need more than the {budget_mb} MB voxel "
                 f"budget; coarsened ")
                + ", ".join(f"{k} x{s:.2f}" for k, s in sorted(vset.budget_scale.items()))
                + ("" if full_card else " (Fields settings: Voxel Memory Budget)"))
            continue
        if exps and not refined:
            # The 1/scale^2 guess coarsens thin parts too far; give the measured headroom
            # back once, at each field's measured exponent.
            refined = True
            finer = refine_scales(per_field, limit, vset.budget_scale, exps)
            if finer != vset.budget_scale:
                vset.budget_scale = finer
                continue
        # Bricks are baked a batch at a time, and those that turn out to hold no surface give their
        # slot to the next one: room for what stays and one batch is enough, not for all of them.
        new = sum(int((s[4] == 0).sum()) for s in scans.values() if s[4] is not None)
        need = total - new + min(new, batch)
        want = min(int(need * 1.25) + 64, limit)
        most = int(np.prod(atlas_shape(limit)))
        shrink = (dirty is None and vset.capacity > 2 * want) or vset.capacity > most
        if (need > vset.capacity and vset.tex_id and not shrink
                and vset.grow_atlas(want, cap=most)):
            pass                    # grown in z: every held slot kept its place
        elif need > vset.capacity or not vset.tex_id or shrink:
            vset.capacity = 0
            vset.ensure_capacity(want)
            dirty = None            # the atlas was reallocated: every slot is gone
            continue

        # ---- pages ------------------------------------------------------------------
        for lb, (t_lo, t_hi, lo, hi, flags) in scans.items():
            fv = vset.volumes[lb]
            tsl = _tsl(t_lo, t_hi)
            old = fv.pages[tsl]
            vset.free_slots(old[old < INSIDE_BIT].ravel().tolist())
            fv.pages[tsl] = PAGE_OUTSIDE
        jobs = []       # (label, its pages in the scanned range, lo, indices of the bricks to bake)
        for lb, (t_lo, t_hi, lo, hi, flags) in scans.items():
            if flags is None:
                continue
            fv = vset.volumes[lb]
            fld = data[lb].get("field")
            root_sid = (fld.surface_id if fld is not None else 65535) & 0xFFFF
            sub = fv.pages[lo[2]:hi[2], lo[1]:hi[1], lo[0]:hi[0]]
            inside = (flags & 3) == 2
            sids = flags[inside] >> 2       # the scan's id at each brick's centre
            sub[inside] = INSIDE_BIT | np.where(sids == 0xFFFF, root_sid, sids).astype(np.uint32)
            where = np.nonzero(flags == 0)
            if len(where[0]):
                jobs.append((lb, sub, lo, where))

        # ---- bake -------------------------------------------------------------------
        baked, broken, fits = {}, set(), True
        bake_cache = vset.program_caches()[1]
        compiled = getattr(bake_cache, "compile_s", 0.0)
        t_bricks = time.perf_counter()
        for part in _batches(jobs, batch):
            n = sum(len(where[0]) for _lb, _sub, _lo, where in part)
            used = vset.slots_in_use()
            if used + n > vset.capacity and not vset.grow_atlas(
                    max(used + n, min(int((used + n) * 1.25), most)), cap=most):
                fits = False
                break
            _bake_batch(vset, data, [j for j in part if j[0] not in broken], renderer, baked,
                        broken, failed)
        if not fits:                # it can't grow by copying: room for all at once, from the start
            batch = max(new, 1)
            vset.capacity = 0
            vset.ensure_capacity(min(int(total * 1.25) + 64, limit))
            dirty = None
            continue
        # Every batch reads back what it baked, so this is the GPU's time too. Not the compiler's:
        # that is once.
        if new >= TIMED_BRICKS:
            compiled = getattr(bake_cache, "compile_s", 0.0) - compiled
            for lb in {j[0] for j in jobs}:
                vset.brick_s[object_label(lb)] = max(time.perf_counter() - t_bricks - compiled, 1e-9) / new
        vset.regridded.clear()
        vset.pack()
        _report_field_failures(vset, failed, renderer)
        ms = (time.perf_counter() - t0) * 1000.0
        fld_logger.render_debug(
            f"FieldVolumeSet.bake: {len(scans)}/{len(data)} fields, {sum(baked.values())} "
            f"bricks, {vset.slots_in_use()} slots ({vset.atlas_bytes() / 1048576.0:.1f} MB "
            f"atlas) in {ms:.1f} ms")
        return baked
    fld_logger.error("FieldVolumeSet.bake: gave up after 8 attempts; the view may be stale")
    return None


def _batches(jobs, size):
    """`jobs` cut into lists that hold `size` bricks at most each, a long job into several."""
    out, room = [], 0
    for lb, pages, lo, where in jobs:
        at, n = 0, len(where[0])
        while at < n:
            if room == 0:
                out.append([])
                room = size
            take = min(room, n - at)
            out[-1].append((lb, pages, lo, tuple(w[at:at + take] for w in where)))
            at += take
            room -= take
    return out


def _bake_batch(vset, data, jobs, renderer, baked, broken, failed):
    """Give the bricks of `jobs` slots, bake them, and take the slots of empty ones back. Counts
    into `baked`; a field whose shader fails goes into `broken` and `failed`, once."""
    clear = []
    for lb, pages, _lo, where in jobs:
        items = np.zeros((len(where[0]), 4), dtype=np.uint32)
        items[:, 0] = [vset.alloc_slot() for _ in range(len(items))]
        items[:, 1] = _float_bits(vset.volumes[lb].band)
        items[:, 2] = 65535
        pages[where] = items[:, 0]
        clear.append(items)
    if not clear:
        return
    vset.clear_slots(np.concatenate(clear))
    fresh = []
    vset.bind_images()
    for (lb, pages, lo, where), cleared in zip(jobs, clear):
        fv, d = vset.volumes[lb], data[lb]
        bz, by, bx = where
        items = np.empty((len(bz), 4), dtype=np.uint32)
        items[:, 0], items[:, 1], items[:, 2] = bx + lo[0], by + lo[1], bz + lo[2]
        items[:, 3] = cleared[:, 0]
        try:
            _bake_field(_geo(vset, fv), lb, d, renderer, items, _builder())
        except RuntimeError as e:
            broken.add(lb)
            failed.append((d, str(e)))
            continue
        baked[lb] = baked.get(lb, 0) + len(bz)
        slots = np.zeros((len(bz), 4), dtype=np.uint32)
        slots[:, 0] = items[:, 3]
        slots[:, 1], slots[:, 2] = _float_bits(fv.voxel), _float_bits(fv.band)
        fresh.append((lb, pages, where, slots))
        if getattr(d["ctx"], "missing_images", None):
            # Baked flat (`_bind_textures` logged it): red until it bakes with the image.
            vset._failed_reported.add((lb, "missing image"))
            _mark_tree_item_failed(lb, failed=True)
        else:
            _clear_failed(vset, lb)
    vset.unbind_images()
    if fresh:
        _drop_empty(vset, data, fresh)


def _drop_empty(vset, data, fresh):
    """Measure the bricks just baked and give back the slots of those that hold no surface: the
    scan goes by the field's Lipschitz bound, so it keeps many of a rough shape's. They become
    OUTSIDE and INSIDE pages. `fresh`: (label, pages view, brick indices, items) per field."""
    found = vset.measure_steepness(np.concatenate([f[3] for f in fresh]))
    at = 0
    for lb, pages, where, items in fresh:
        flags = found[at:at + len(items)]
        at += len(items)
        empty = flags != 0
        if not empty.any():
            continue
        fld = data[lb].get("field")
        root_sid = (fld.surface_id if fld is not None else 65535) & 0xFFFF
        sids = flags >> 2
        page = np.where((flags & 3) == 1, PAGE_OUTSIDE,
                        INSIDE_BIT | np.where(sids == 0xFFFF, root_sid, sids)).astype(np.uint32)
        z, y, x = (w[empty] for w in where)
        pages[z, y, x] = page[empty]
        vset.free_slots(items[empty, 0].tolist())


def _builder():
    from freecad.fields.core.sdf.glsl_compiler import build_compute_shader
    return build_compute_shader


def _clear_failed(vset, label):
    gone = {k for k in vset._failed_reported if k[0] == label}
    if gone:
        vset._failed_reported -= gone
        _mark_tree_item_failed(label, failed=False)


def _report_field_failures(vset, failed, renderer):
    for d, msg in failed:
        label = _label(d)
        key = (label, d["expr"])
        if key not in vset._failed_reported:
            vset._failed_reported.add(key)
            fld_logger.error(f"FieldVolumeSet: bake failed for field '{label}': {msg}")
        _mark_tree_item_failed(label, failed=True)
    if failed and renderer is not None:
        scene = getattr(renderer, "_scene", None)
        if scene is not None and getattr(scene, "fields", None) is not None:
            labels = {_label(d) for d, _ in failed}
            objs = {d.get("field") for d, _ in failed if d.get("field") is not None}
            scene.fields = [cf for cf in scene.fields
                            if cf.label not in labels and cf.field_obj not in objs]
            renderer._field_meta_dirty = True


def _scan_field(volume, d, renderer, lo, hi, build_compute_shader):
    """Flags for bricks lo..hi of one field, as a [z, y, x] uint32 array."""
    expr, ctx = d["expr"], d["ctx"]
    nb = tuple(h - l for l, h in zip(lo, hi))
    count = nb[0] * nb[1] * nb[2]
    fld = d.get("field")
    res = _FieldResources(d, renderer)
    buf = _Ssbo(3, nbytes=count * 4)
    try:
        prog = volume._scan_cache.get(build_compute_shader(expr, ctx, mode="block_scan"))
        prog.use()
        prog.set_uniforms_from_ctx(ctx.uniforms)
        prog.set_3f("u_vol_min", float(volume.vol_min.x), float(volume.vol_min.y), float(volume.vol_min.z))
        prog.set_3f("u_voxel_step", volume.voxel, volume.voxel, volume.voxel)
        prog.set_3iv("u_sub_offset", 1, [lo[0] * BRICK, lo[1] * BRICK, lo[2] * BRICK])
        prog.set_3iv("u_block_count", 1, list(nb))
        prog.set_3f("u_reach", *(scan_reach(volume, fld, part) for part in (1.0, 0.5, 0.25)))
        prog.set_1i("u_scan_points", 73)
        prog.set_1i("u_cage_quad_iters", 10)
        prog.set_1i("u_cage_tri_iters", 10)
        prog.set_1i("u_grad_taps", 4)
        res.set_samplers(prog)
        prog.dispatch_compute((nb[0] + 3) // 4, (nb[1] + 3) // 4, (nb[2] + 3) // 4)
        memory_barrier(GL_SHADER_STORAGE_BARRIER_BIT | GL_BUFFER_UPDATE_BARRIER_BIT)
        flags = buf.read_u32(count)
    finally:
        buf.close()
        res.close()
    return flags.reshape(nb[2], nb[1], nb[0])


def _bake_field(volume, f_idx, d, renderer, items, build_compute_shader):
    from freecad.fields.core.fld_settings import get_normal_tap_voxels
    expr, ctx = d["expr"], d["ctx"]
    fld = d.get("field")
    t_field0 = time.perf_counter()
    res = _FieldResources(d, renderer)
    buf = _Ssbo(3, data=items)
    try:
        # Anything derived from the field that this call needs must be compiled ONCE,
        # with `expr`, and cached beside it in analytical_data -- never computed here.
        # `ctx.uniform()` appends unconditionally, so a per-bake call that registers a
        # uniform changes the source every frame and misses `_bake_cache` forever.
        prog = volume._bake_cache.get(build_compute_shader(expr, ctx, mode="scene_bake"))
        prog.use()
        prog.set_uniforms_from_ctx(ctx.uniforms)
        # The ROOT surface id, not the field index: the wholly-inside branch writes it into
        # the id volume, and it has to agree with the `s.id` band voxels get. No index
        # fallback: a missing id writes the 65535 miss sentinel and says so in the log.
        root_sid = fld.surface_id if fld is not None else 65535
        if root_sid >= 65535:
            seen = getattr(volume, "_no_surface_id_reported", None)
            if seen is None:
                seen = volume._no_surface_id_reported = set()
            if f_idx not in seen:
                seen.add(f_idx)
                fld_logger.error(
                    f"scene_bake: field {f_idx} has no surface id; its interior "
                    f"voxels will not key a FieldMeta row")
        prog.set_1ui("u_root_surface_id", root_sid)
        res.set_samplers(prog)
        total = len(items) * SLOT_TEXELS
        groups = (total + BAKE_LOCAL - 1) // BAKE_LOCAL
        gx = min(groups, 65535)
        gy = (groups + gx - 1) // gx
        prog.set_1ui("u_total", total)
        prog.set_1ui("u_groups_x", gx)
        prog.set_3iv("u_atlas_slots", 1, list(volume.atlas))
        prog.set_3f("u_vol_min", float(volume.vol_min.x), float(volume.vol_min.y), float(volume.vol_min.z))
        prog.set_3f("u_voxel_step", volume.voxel, volume.voxel, volume.voxel)
        prog.set_1f("u_band", float(volume.band))
        prog.set_1i("u_cage_quad_iters", 10)
        prog.set_1i("u_cage_tri_iters", 10)
        prog.set_1i("u_grad_taps", 4)
        prog.set_1f("u_normal_tap", float(get_normal_tap_voxels()))
        prog.dispatch_compute(gx, gy, 1)
        memory_barrier(GL_SHADER_IMAGE_ACCESS_BARRIER_BIT)
        if d.get("time_it"):        # the same again, timed: is the formula quick enough to draw from?
            finish = _gl("glFinish", [])
            # Often enough that the asking itself, some 50 microseconds, doesn't count.
            times = min(max(1, 300_000 // total), 64)
            finish()
            began = time.perf_counter()
            for _ in range(times):
                prog.dispatch_compute(gx, gy, 1)
                memory_barrier(GL_SHADER_IMAGE_ACCESS_BARRIER_BIT)
            finish()
            d["ns_per_texel"] = (time.perf_counter() - began) * 1e9 / (total * times)
    finally:
        buf.close()
        res.close()
    t_field = (time.perf_counter() - t_field0) * 1000.0
    if t_field > 5.0:
        fld_logger.render_debug(f"FieldVolumeSet: field bake took {t_field:.1f} ms ({len(items)} bricks)")
