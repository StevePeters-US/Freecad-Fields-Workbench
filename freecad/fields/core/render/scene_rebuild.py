# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Scene-shader rebuild orchestration for FldSceneVoxelRenderer.

Extracted unchanged. `rebuild(r)` is fields -> a compiled CompiledScene +
updated dirty region + refreshed Coin3D bbox proxy geometry; no GL calls, but it does
touch self._perf (profiler add calls) and self._switch.whichChild (Coin3D switch
state), so it still needs the renderer instance, not just SdfFieldRegistry.
"""
import time

import FreeCAD

from freecad.fields.core import fld_logger
from freecad.fields.core.render import lit_pass, view_bounds
from freecad.fields.core.render.field_bbox import union_dirty_region
from freecad.fields.core.render.field_volumes import frame_scale
from freecad.fields.core.sdf.sdf_composer import ComposerField, is_no_region
from freecad.fields.core.render.scene_shader_builder import SceneShaderBuilder
from freecad.fields.core.render.volume_bake import FULL, ALL


def mark_dirty_region(r, region, label=ALL):
    """Accumulate dirty work for field `label` until the next bake: `r._dirty` is
    {label: region | FULL}. `region=None` means 'that field in full'; `label` may be an
    object label (all its branches) or ALL (every field).

    Several rebuilds may run between two GL frames, so this must union, never
    overwrite. FULL is absorbing: once set it survives every later narrow region
    until the bake clears it.
    """
    cur = r._dirty.get(label)
    if cur == FULL:
        return
    if region is None:
        r._dirty[label] = FULL
        return
    if cur is None:
        r._dirty[label] = region
    else:
        (amn, amx), (bmn, bmx) = cur, region
        r._dirty[label] = (
            FreeCAD.Vector(min(amn.x, bmn.x), min(amn.y, bmn.y), min(amn.z, bmn.z)),
            FreeCAD.Vector(max(amx.x, bmx.x), max(amx.y, bmx.y), max(amx.z, bmx.z))
        )


def mark_world_region(r, region, obj_label):
    """`mark_dirty_region` of every branch of `obj_label` for the world box `region`: a volume is in its
    shape's own frame, which is not the world's once that was moved or turned."""
    from freecad.fields.core.render.render_label import object_label
    from freecad.fields.core.render.sdf_field_registry import _world_box
    rows = [d for d in (getattr(r, "_last_analytical_data", None) or ())
            if not d.get("ref_of") and object_label(str(d["label"])) == obj_label]
    for d in rows:
        frame = d.get("frame")
        r._mark_dirty_region(region if frame is None else _world_box(*region, frame.inverse()), d["label"])
    if not rows:
        r._mark_dirty_region(region, obj_label)


def _drop_unused_textures(r, labels, analytical_data):
    """Destroy the 3D textures of the changed fields `labels` that their new shaders don't sample.
    The others are checked by key when they are bound (`get_field_texture3d`): a sculpt grid or a
    cage that an edit elsewhere in the part did not touch is not uploaded again."""
    cache = getattr(r, "_tex3d_cache", None)
    if not cache:
        return
    used = {}
    for d in analytical_data:
        if d.get("ctx") is not None:
            used.setdefault(d.get("owner", d.get("label")), set()).update(
                getattr(d["ctx"], "sampler3d_names", None) or ())
    for k in list(cache):
        if k[0] in labels and k[1] not in used.get(k[0], ()):
            entry = cache.pop(k, None)
            if entry and entry.get("tex"):
                try:
                    entry["tex"].destroy()
                except Exception as e:
                    fld_logger.error(f"SceneVoxel: failed to destroy 3D texture for '{k}': {e}")


def rebuild(r):
    """Compile all registered SDF fields to an analytical GLSL fragment shader.
    All SDF fields must implement to_glsl(). Fields missing it are skipped with a warning.
    """
    if getattr(r, "_batch_update_count", 0) > 0:
        r._batch_needs_rebuild = True
        return

    t0 = time.perf_counter()

    _dirty_snapshot = set(r._registry.dirty_fields)
    _forced_snapshot = set(r._registry.forced_fields)
    visible_compiled, analytical_data, t_compile_total = r._registry.compile_visible(
        r._appearance,
        bbox_checker=r._check_bbox_margin_safety,
        doc_name=r._scene_doc,
    )

    _drop_unused_textures(r, _dirty_snapshot, analytical_data)

    # Ghosts come first in analytical_data (the FieldMeta pack writes bodies over
    # them). The body list is what every body reader expects; the overlay list (ghosts and
    # glass) is kept beside it. Both bake into the one FieldVolumeSet, each field
    # its own volume: a changed overlay re-bakes only itself, in full.
    ghost_data = [d for d in analytical_data if d.get("is_overlay")]
    body_data = [d for d in analytical_data if not d.get("is_overlay")]
    old_ghosts = {d["label"]: d.get("field") for d in (getattr(r, "_ghost_analytical_data", None) or [])}
    for d in ghost_data:
        if d.get("ref_of"):
            continue        # a reference to the cutter's volume: nothing of its own to bake
        if old_ghosts.get(d["label"]) is not d.get("field"):
            r._mark_dirty_region(None, d["label"])
    r._ghost_analytical_data = ghost_data
    # The volumes of the dirty labels: an array has one per distinct copy (`owner` names it).
    own_bodies = [(d["label"], d.get("owner", d["label"])) for d in body_data if not d.get("ref_of")]
    _dirty_snapshot = {lb for lb, owner in own_bodies if owner in _dirty_snapshot}
    _forced_snapshot = {lb for lb, owner in own_bodies if owner in _forced_snapshot}

    if not body_data:
        # A part cut away to nothing but a ghost draws nothing: the body is gone.
        r._switch.whichChild = lit_pass.switch_without_fields()
        r._hmap_cache.clear_bindings_to_make()
        view_bounds.clear(r)
        # Nothing of the previous scene may outlive it: picking reads the old
        # G-buffer, and the bake and outline read these.
        r._last_analytical_data = None
        r._ghost_analytical_data = None
        r._active_uniforms = {}
        return

    own_data = [d for d in analytical_data if not d.get("ref_of")]
    r._hmap_cache.plan_bindings(own_data)

    t_shader_start = time.perf_counter()
    compiled_scene = SceneShaderBuilder.build(own_data, visible_compiled)
    t_shader_total = time.perf_counter() - t_shader_start

    r._scene = compiled_scene

    dirty_labels = _dirty_snapshot
    old_data_map = {d.get("label", d["ctx"].prefix): d for d in (r._last_analytical_data or []) if "ctx" in d}
    new_data_map = {d.get("label", d["ctx"].prefix): d for d in body_data if "ctx" in d}
    # A shape under a new label keeps its volume: the bake renames it (`FieldVolumeSet.rename`).
    # A bake may be several rebuilds away, so a chain a -> b -> c is kept as a -> c.
    pending = getattr(r, "_renamed_volumes", None) or {}
    for new, old in r._registry.renamed.items():
        if old in old_data_map:
            old_data_map[new] = old_data_map[old]
            pending[new] = pending.pop(old, old)
            if old in r._dirty:
                r._dirty[new] = r._dirty.pop(old)
    r._renamed_volumes = pending
    # Each field has its own volume: a dirty field re-bakes its own region, a new
    # one bakes in full when the set is fitted, and a removed one only frees its slots.
    # Nobody else's volume is touched.
    held = getattr(getattr(r, "_field_volumes", None), "volumes", None) or {}
    ComposerField.change_band = max((fv.band / max(frame_scale(fv.frame)[0], 1e-6)
                                     for fv in held.values()), default=12.0)
    for lb in sorted(dirty_labels):
        if lb in _forced_snapshot and lb in new_data_map:
            r._mark_dirty_region(None, lb)
        elif lb in old_data_map and lb in new_data_map:
            region = union_dirty_region({lb}, old_data_map, new_data_map)
            if region is None or not is_no_region(region):
                r._mark_dirty_region(region, lb)
        elif lb in new_data_map:
            r._mark_dirty_region(None, lb)

    r._last_analytical_data = body_data
    r._field_meta_dirty = True

    r._active_uniforms = compiled_scene.uniform_dict

    t_total = time.perf_counter() - t0
    if hasattr(r, "_drag_session_rebuild_time"):
        r._drag_session_rebuild_time += t_total
    r._perf.add("rebuild_total", t_total)
    r._perf.add("rebuild_compile", t_compile_total)
    r._perf.add("rebuild_shadergen", t_shader_total)

    # A rebuild outside a drag has no profiler table to land in, and one
    # this slow is a stall the user just sat through.
    if t_total > 0.1:
        fld_logger.debug(
            f"SceneVoxel._rebuild: {t_total*1000:.1f}ms for "
            f"{len(analytical_data)} field(s) — glsl compile "
            f"{t_compile_total*1000:.1f}ms, shader assembly "
            f"{t_shader_total*1000:.1f}ms")

    # Update Coin3D proxy geometry so the scene graph has a valid bbox
    drawn = [d for d in analytical_data if not d.get("cutter_only")] or analytical_data
    all_mn = [d["bbox_min"] for d in drawn]
    all_mx = [d["bbox_max"] for d in drawn]
    mn_all = FreeCAD.Vector(
        min(v.x for v in all_mn), min(v.y for v in all_mn), min(v.z for v in all_mn))
    mx_all = FreeCAD.Vector(
        max(v.x for v in all_mx), max(v.y for v in all_mx), max(v.z for v in all_mx))
    pts = [
        (mn_all.x, mn_all.y, mn_all.z), (mx_all.x, mn_all.y, mn_all.z),
        (mn_all.x, mx_all.y, mn_all.z), (mx_all.x, mx_all.y, mn_all.z),
        (mn_all.x, mn_all.y, mx_all.z), (mx_all.x, mn_all.y, mx_all.z),
        (mn_all.x, mx_all.y, mx_all.z), (mx_all.x, mx_all.y, mx_all.z),
    ]
    r._bbox_coords.point.setValues(0, 8, pts)
    r._coords.point.setValues(0, 8, pts)
    r._switch.whichChild = 0
    view_bounds.publish(r, drawn)
