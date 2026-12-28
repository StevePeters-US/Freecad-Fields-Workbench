# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Registry of SDF fields, managing active fields, dirty flags, and GLSL compilation cache.

Extracted from FldSceneVoxelRenderer.
"""
import time
import FreeCAD
import numpy as np
from freecad.fields.core import fld_logger
from freecad.fields.core.render.render_label import object_label
from freecad.fields.core.render.tree_item_status import _mark_tree_item_failed
from freecad.fields.core.sdf.affine import Affine


def _same_volume(cached, expr, ctx, raw_min, raw_max):
    """True when a field just compiled to (expr, ctx) with the box (raw_min, raw_max) bakes
    exactly what `cached`, a `_compiled_fields` entry, does: the same GLSL, uniforms, box and
    3D textures (`_note_textures`). A field that reads a picture, or a buffer other than an
    Array's list of copies or a layer's dabs (which no built field changes), is never called the
    same."""
    from freecad.fields.core.sdf.sdf.array import SdfArrayField
    from freecad.fields.core.sdf.sdf.dab_layer import DabPool
    old_expr, old = cached[0], cached[1]
    if expr != old_expr or raw_min != cached[2] or raw_max != cached[3]:
        return False
    for c in (ctx, old):
        if getattr(c, "sampler2d_names", None):
            return False
        if getattr(c, "sampler3d_names", None) and None in (getattr(c, "texture_keys", None) or [None]):
            return False                    # a texture nobody can vouch for
    if getattr(ctx, "texture_keys", None) != getattr(old, "texture_keys", None):
        return False
    names = list(getattr(ctx, "ssbo_names", None) or ())
    if names != list(getattr(old, "ssbo_names", None) or ()):
        return False
    if not (ctx._custom_helpers == old._custom_helpers and _equal(ctx.uniforms, old.uniforms)):
        return False
    for name in names:
        a, b = ctx.ssbo_fields.get(name), old.ssbo_fields.get(name)
        if not (type(a) is type(b) and type(a) in (SdfArrayField, DabPool)
                and np.array_equal(a.ssbo_packer(name), b.ssbo_packer(name))):
            return False
    return True


def _note_textures(ctx):
    """Keep on `ctx` what its 3D textures hold now, in order. Taken when the field is compiled,
    not when it is compared: a sculpt grid changes in place, under the same object."""
    providers = ctx.sampler3d_providers
    ctx.texture_keys = [getattr(providers.get(n), "texture3d_content_key", lambda: None)()
                        for n in ctx.sampler3d_names]


def _equal(a, b):
    """True when two uniform values are the same all the way down (lists, arrays, vectors)."""
    if isinstance(a, np.ndarray) or isinstance(b, np.ndarray):
        return (isinstance(a, np.ndarray) and isinstance(b, np.ndarray)
                and a.dtype == b.dtype and np.array_equal(a, b))
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(_equal(x, y) for x, y in zip(a, b))
    return type(a) is type(b) and bool(a == b)


def _world_box(bmin, bmax, frame):
    """The world AABB of the box (bmin, bmax) of a volume whose local->world frame is
    `frame` (None = identity: the same vectors back)."""
    if frame is None:
        return bmin, bmax
    if isinstance(frame, Affine):
        return frame.bounds_of(bmin, bmax)
    pts = [frame.multVec(FreeCAD.Vector(x, y, z))
           for x in (bmin.x, bmax.x) for y in (bmin.y, bmax.y) for z in (bmin.z, bmax.z)]
    return (FreeCAD.Vector(min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)),
            FreeCAD.Vector(max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))


class SdfFieldRegistry:
    def __init__(self):
        self._fields = {}           # label -> (field, visible)
        self._compiled_fields = {}  # label -> (expr, ctx, raw bmin, raw bmax, base)
        self._dirty_fields = set()  # set of labels whose fields changed
        self._forced = set()  # labels marked dirty explicitly: they rebake in full
        self._equal_to = {}   # label -> the field object last found to bake what its entry does
        self._gone = {}       # label -> its `_compiled_fields` entry, released since the last compile
        #: {new row label: old} of the rows the last `compile_visible` found to be a released
        #: row's shape under a new name (a cut renames the branch of the part it cuts).
        self.renamed = {}

    def _retire(self, label):
        """Forget `label`'s compiled entry, keeping it for `_same_under_new_name`. True if held."""
        entry = self._compiled_fields.pop(label, None)
        self._equal_to.pop(label, None)
        if entry is not None:
            self._gone[label] = entry
        return entry is not None

    def _changed_under_new_name(self, label, base):
        """The label of a row of `label`'s object released since the last compile that `base` can tell
        its difference from, else None: a new sculpt layer renames the branch. Its volume is
        `label`'s now, and only the difference is baked."""
        changed = getattr(base, "changed_region", None)
        for old, entry in self._gone.items() if changed is not None else ():
            if (old not in self.renamed.values() and object_label(old) == object_label(label)
                    and getattr(entry[4], "surface_id", None) == getattr(base, "surface_id", None)
                    and changed(entry[4]) is not None):
                return old
        return None

    def _same_under_new_name(self, label, expr, ctx, raw_min, raw_max, base):
        """(old label, its entry) of a row of `label`'s object released since the last compile
        that baked exactly this shape, else (None, None): its volume is `label`'s now."""
        for old, entry in self._gone.items():
            if (old not in self.renamed.values() and object_label(old) == object_label(label)
                    and type(entry[4]) is type(base)
                    and getattr(entry[4], "surface_id", None) == getattr(base, "surface_id", None)
                    and _same_volume(entry, expr, ctx, raw_min, raw_max)):
                return old, entry
        return None, None

    @property
    def fields(self):
        return self._fields

    @property
    def compiled_fields(self):
        return self._compiled_fields

    @property
    def dirty_fields(self):
        return self._dirty_fields

    @property
    def forced_fields(self):
        return self._forced

    def __len__(self):
        return len(self._fields)

    def __contains__(self, label):
        return label in self._fields

    def __iter__(self):
        return iter(self._fields)

    @staticmethod
    def _stamp(label, field):
        """Stamp the owning object's surface id onto a field entering the registry.

        This is the door, and it is the reason the stamp lives here rather than
        only in `get_sdf_field`: a proxy's `execute` and every tool's drag
        preview build a field and push it at `update_field` directly, never
        through `get_sdf_field`. A boolean recomposed by `execute` arrived here
        with surface_id 65535 and rendered in the global base colour with no
        FieldMeta row -- no body colour, no hatch, no selection outline.

        The label is "<DocName>.<ObjName>", so the object is right there. A label
        that names no object stamps nothing: there is no id to stamp, and the
        field is registered exactly as it was handed over.
        """
        from freecad.fields.core.render.field_appearance import FieldAppearance
        from freecad.fields.core.objects.fld_surface_id import stamp_surface_id
        stamp_surface_id(FieldAppearance._object_for(label), field)

    def register(self, label, field):
        fld_logger.render_debug(f"SdfFieldRegistry: Registering field '{label}'")
        self._stamp(label, field)
        self._fields[label] = (field, True)
        self._dirty_fields.add(label)

    def unregister(self, label):
        existed = label in self._fields
        if existed:
            fld_logger.render_debug(f"SdfFieldRegistry: Unregistering field '{label}'")
            self._fields.pop(label)
        self._retire(label)
        self._drop_copies(label, 0)
        self._dirty_fields.discard(label)
        self._forced.discard(label)
        _mark_tree_item_failed(label, failed=False)   # a removed branch fails no longer
        return existed

    def set_visible(self, label, visible):
        if label in self._fields:
            field, _ = self._fields[label]
            self._fields[label] = (field, visible)

    @staticmethod
    def _starts_visible(label):
        """Whether a label not held yet is drawn: not when its part is hidden. An edit to a
        hidden part can rename its branch label (a Transform on top of a scaled cutter), and
        FreeCAD sends no visibility change for that. An overlay (a ghost) and a creation
        preview, whose label isn't the part's own name, are drawn regardless."""
        from freecad.fields.core.render.field_appearance import FieldAppearance
        from freecad.fields.core.render.render_label import is_overlay_label
        if is_overlay_label(label):
            return True
        obj = FieldAppearance._object_for(label)
        if obj is None or getattr(obj, "Name", None) != object_label(label).split(".", 1)[-1]:
            return True
        return getattr(getattr(obj, "ViewObject", None), "Visibility", True) is not False

    def update_field(self, label, field):
        self._stamp(label, field)
        held = self._fields.get(label)
        visible = held[1] if held is not None else self._starts_visible(label)
        self._fields[label] = (field, visible)
        self._dirty_fields.add(label)

    def get(self, label, default=None):
        return self._fields.get(label, default)

    def mark_dirty(self, label):
        if label in self._fields:
            self._dirty_fields.add(label)
            self._forced.add(label)

    def mark_all_dirty(self):
        if self._fields:
            self._dirty_fields.update(self._fields.keys())
            self._forced.update(self._fields.keys())

    def gc_orphans(self):
        """Remove labels whose FreeCAD document object no longer exists. Returns removed labels."""
        if not self._fields:
            return []
        to_remove = []
        for label in list(self._fields.keys()):
            try:
                # maxsplit=1, matching FieldAppearance._object_for. Both halves
                # are `.Name`, which FreeCAD sanitizes to an identifier, so neither
                # can contain a dot -- but a bare split() would silently `continue`
                # here and unregister nothing if one ever did, and the two copies
                # disagreeing is what makes the next reader stop and check.
                parts = object_label(label).split(".", 1)
                if len(parts) != 2:
                    continue
                doc_name, obj_name = parts
                doc = FreeCAD.getDocument(doc_name)
                if not doc or not doc.getObject(obj_name):
                    to_remove.append(label)
            except Exception as e:
                fld_logger.render_debug(f"SdfFieldRegistry.gc_orphans check failed for '{label}': {e}")
        if to_remove:
            fld_logger.render_debug(f"SdfFieldRegistry: GC-ing orphaned fields: {to_remove}")
            for label in to_remove:
                self.unregister(label)
        return to_remove

    def _hidden_cutters(self, lifts, visible):
        """[(label, field)] of the registered, non-overlay branches of every part a visible
        label's cuts name, that are not in `visible` already (a hidden cutter)."""
        from freecad.fields.core.render.render_label import (
            object_label, labels_of, is_overlay_label)
        have = {lb for lb, _f in visible}
        out = []
        seen = set()
        for lb, _f in visible:
            for cut in lifts[lb].cuts:
                obj = f"{object_label(lb).split('.', 1)[0]}.{cut.part}"
                if obj in seen:
                    continue
                seen.add(obj)
                for m in labels_of(list(self._fields), obj):
                    f, _vis = self._fields[m]
                    if m not in have and f is not None and not is_overlay_label(m):
                        out.append((m, f))
        return out

    def _resolve_cuts(self, label, cuts, lifts):
        """`cuts` as the (op, k, member labels, move) tuples a volume carries: the member
        labels are the cutter part's registered, non-overlay branches, `move` what takes them
        from where their part stands to where the instance stands (FreeCAD.Placement or
        None): the instance's world placement times the inverse of the part's Placement."""
        from freecad.fields.core.render.render_label import (
            object_label, labels_of, is_overlay_label)
        doc = object_label(label).split(".", 1)[0]
        out = []
        for c in cuts:
            members = tuple(m for m in labels_of(list(self._fields), f"{doc}.{c.part}")
                            if not is_overlay_label(m) and self._fields[m][0] is not None)
            if members:
                out.append((c.op, c.k, members, self._from_part(c.move, members[0], lifts)))
        return tuple(out)

    def _from_part(self, move, member, lifts):
        """`move` (a cutter part's own frame -> world) as a world -> world move of the volumes
        where the part stands: move * C^-1, C the Placement in `member`'s field."""
        from freecad.fields.core.render.live_csg import inverse, lift, times
        held = lifts.get(member)
        if held is None:
            held = lift(self._fields[member][0])
        return times(move, inverse(held.placement))

    def _reference_rows(self, ref_ghosts, analytical_data, lifts):
        """The analytical entries of the reference ghosts (`{ghost label: [PartRef]}`): one
        per member of each referenced cutter part that was compiled this call. A row has no
        GLSL, pages or field: `ref_of` names the member whose volume it draws, `frame` is the
        member's own, moved with the reference. It carries no surface id of its own, so its
        pixels carry the cutter's own baked ids."""
        from freecad.fields.core.render.live_csg import times
        from freecad.fields.core.render.render_label import labels_of
        by_label = {d["label"]: d for d in analytical_data}
        out = []
        for ghost, refs in ref_ghosts.items():
            doc = object_label(ghost).split(".", 1)[0]
            for r in refs:
                for member in labels_of(list(by_label), f"{doc}.{r.part}"):
                    m = by_label[member]
                    if m["is_overlay"]:
                        continue
                    lo, hi = m.get("vbox_min", m["bbox_min"]), m.get("vbox_max", m["bbox_max"])
                    frame = times(self._from_part(r.move, member, lifts), m["frame"])
                    wmin, wmax = _world_box(lo, hi, frame)
                    out.append({
                        "label": f"{ghost}@{member}", "ref_of": member, "frame": frame,
                        "bbox_min": wmin, "bbox_max": wmax, "vbox_min": lo, "vbox_max": hi,
                        "cuts": (), "cutter_only": False, "is_overlay": True,
                        "is_subtractive": False, "field": None,
                    })
        return out

    @staticmethod
    def _copy_rows(places, analytical_data):
        """One reference row per further place an array's distinct copy stands at: it draws that
        copy's volume with the part's own cuts."""
        from freecad.fields.core.render.render_label import PART_SEP
        out = []
        for m in analytical_data:
            for k, (frame, copy) in enumerate(places.get(m["label"], ())[1:], start=1):
                lo, hi = m["vbox_min"], m["vbox_max"]
                wmin, wmax = _world_box(lo, hi, frame)
                out.append({
                    "label": f"{m['label']}{'' if PART_SEP in m['label'] else PART_SEP}@{k}",
                    "owner": m["owner"], "ref_of": m["label"],
                    "frame": frame, "bbox_min": wmin, "bbox_max": wmax,
                    "vbox_min": lo, "vbox_max": hi, "cuts": m["cuts"], "cutter_only": False,
                    "is_overlay": False, "is_subtractive": False, "field": None,
                    "copy": copy,
                })
        return out

    def _drop_copies(self, label, keep):
        """Forget the compiled fields of `label`'s drawn copies from number `keep` + 1 on."""
        from freecad.fields.core.render.render_label import copy_label
        n = keep + 1
        while self._retire(copy_label(label, n)):
            n += 1

    def _array_rows(self, visible, lifts, whole):
        """`visible` as rows [(row label, label, field)], an array split into one row per
        distinct copy, and {row label: [(frame, copy number), ...]} of the places each
        row is drawn at, its own first. `lifts` gains an entry per new row. A label in `whole`
        is not split: a cutter's volumes are sampled as one shape."""
        from freecad.fields.core.render.live_csg import Lifted, times
        from freecad.fields.core.render.render_label import copy_label, is_overlay_label
        from freecad.fields.core.sdf.sdf.array import SdfArrayField
        rows, places = [], {}
        for label, f in visible:
            lf = lifts[label]
            groups = None
            if (isinstance(lf.base, SdfArrayField) and object_label(label) not in whole
                    and not is_overlay_label(label)):
                self._stamp(label, lf.base)
                groups = lf.base.draw_copies()
            self._drop_copies(label, len(groups or ()) - 1 if groups else 0)
            if not groups:
                rows.append((label, label, f))
                continue
            # A copy draws in the source's own ids; the array's go to a source without one.
            self._stamp(label, lf.base.source)
            for n, (field, stands) in enumerate(groups):
                row = copy_label(label, n) if n else label
                lifts[row] = Lifted(base=field, frame=times(lf.frame, stands[0]),
                                    placement=lf.placement, cuts=lf.cuts)
                rows.append((row, label, f))
                # The numbers from this array: `_same_volume` may keep an older copy field.
                places[row] = [(times(lf.frame, p), i) for p, i in zip(stands, field.copies)]
        return rows, places

    def compile_visible(self, appearance, bbox_checker=None, doc_name=None):
        """Compile visible & dirty fields to GLSL.

        `doc_name` limits the scene to that document's labels; `None` filters
        nothing. Only labels actually compiled here lose their dirty flag, so an
        edit to a hidden or other-document field is still pending when it is
        next drawn. Overlay labels (`is_overlay_label`: ghosts and glass) come first;
        a ghost label draws only when `get_ghost_cutters()`, glass always. Each dict
        carries `is_overlay`.

        Returns (visible_compiled, analytical_data, compile_total_seconds).
        `visible_compiled` is `[(label, field), ...]`.
        """
        from freecad.fields.core.sdf.glsl_compiler import compile_field_to_glsl
        from freecad.fields.core.render.field_bbox import clamp_to_render_limit

        prefix = f"{doc_name}." if doc_name is not None else None
        visible = [(label, f) for label, (f, vis) in self._fields.items()
                   if vis and f is not None and (prefix is None or label.startswith(prefix))]
        from freecad.fields.core.render.render_label import is_ghost_label, is_overlay_label
        from freecad.fields.core.fld_settings import get_ghost_cutters
        ghosts_on = get_ghost_cutters()
        visible = ([(lb, f) for lb, f in visible
                    if is_overlay_label(lb) and (ghosts_on or not is_ghost_label(lb))]
                   + [(lb, f) for lb, f in visible if not is_overlay_label(lb)])
        self.renamed = {}
        if not visible:
            self._gone = {}
            return [], [], 0.0

        compiled = set()

        analytical_data = []
        visible_compiled = []
        t_compile_total = 0.0

        looks = {}                      # owner -> what its rows look like: the copies share it

        def appearance_of(owner):
            if owner not in looks:
                looks[owner] = {"vis_alpha": appearance.vis_alpha(owner),
                                "surface_ramps": appearance.surface_ramps(owner),
                                "surface_looks": appearance.surface_looks(owner),
                                "default_look": appearance.default_look(owner),
                                "selection_color": appearance.selection_color(owner)}
            return looks[owner]

        # Draw-time booleans (live_csg): the volume is the part's own `base` in its own frame;
        # the Placement and the cuts against other parts ride in the entry. A part named as a
        # cutter keeps a volume while hidden (`cutter_only`: sampled, never hit).
        from freecad.fields.core.render.live_csg import lift, ghost_refs, Lifted, Cut
        from freecad.fields.core.render.field_volumes import CUT_SUBTRACT
        # A ghost of a live cutter (item 4b) has no volume of its own: it draws the cutter
        # part's volumes, placed by each reference's `move`. It compiles nothing.
        ref_ghosts = {}
        for label, f in visible:
            if is_ghost_label(label):
                refs = ghost_refs(f)
                if refs is not None:
                    ref_ghosts[label] = refs
        lifts = {label: lift(f) for label, f in visible if label not in ref_ghosts}
        for label, refs in ref_ghosts.items():
            lifts[label] = Lifted(base=None, cuts=[Cut(CUT_SUBTRACT, 0.0, r.part, move=r.move)
                                                   for r in refs])
        cutter_only = self._hidden_cutters(lifts, visible)
        visible = [(lb, f) for lb, f in visible if lb not in ref_ghosts] + cutter_only
        cutter_labels = {lb for lb, _f in cutter_only}
        for lb, f in cutter_only:
            lifts[lb] = lift(f)
        cutters = {f"{object_label(lb).split('.', 1)[0]}.{c.part}"
                   for lb, lf in lifts.items() for c in lf.cuts}
        rows, places = self._array_rows(visible, lifts, cutters)
        # `label` is the row's own; `owner` the registered label it belongs to (the same but
        # for the second and later distinct copies of an array).
        for label, owner, f in rows:
            self._stamp(owner, lifts[label].base)
            cached = self._compiled_fields.get(label)
            if cached is not None and type(cached[4]) is not type(lifts[label].base):
                cached = None       # an array that just became (or stopped being) a cutter
            if cached is not None and (owner not in self._dirty_fields
                                       or cached[4] is lifts[label].base
                                       or self._equal_to.get(label) is lifts[label].base):
                # The baked object, not this lift's: they differ after `_same_volume` kept it.
                expr, ctx, raw_min, raw_max, lifts[label].base = cached
            else:
                t_comp_start = time.perf_counter()
                try:
                    base = lifts[label].base
                    # One prefix for every part: each bakes with a program of its own field
                    # only, and alike parts then share one (compiling is most of a load).
                    expr, ctx = compile_field_to_glsl(base, prefix="part")
                    _note_textures(ctx)
                    t_compile_total += (time.perf_counter() - t_comp_start)
                    try:
                        mn, mx = base.bounding_box()
                        raw_min = FreeCAD.Vector(mn)
                        raw_max = FreeCAD.Vector(mx)

                        if bbox_checker is not None:
                            try:
                                from freecad.fields.core.fld_settings import get_render_debug_mode
                                if get_render_debug_mode():
                                    bbox_checker(base, label,
                                                 *clamp_to_render_limit(raw_min, raw_max))
                            except Exception as e:
                                fld_logger.debug(
                                    f"compile_visible: render-debug bbox checker "
                                    f"failed for '{label}' ({e}); compilation "
                                    f"continues unaffected."
                                )
                    except Exception as e:
                        fld_logger.debug(f"compile_visible: no bounding box for '{label}': {e}")
                        raw_min = FreeCAD.Vector(-10, -10, -10)
                        raw_max = FreeCAD.Vector(10, 10, 10)
                    if cached is not None and _same_volume(cached, expr, ctx, raw_min, raw_max):
                        # An edit elsewhere in the graph (a scale) rebuilt this shape as it was:
                        # keep the object the volume was baked from, so nothing rebakes.
                        self._equal_to[label] = base
                        expr, ctx, raw_min, raw_max, base = cached
                        lifts[label].base = base
                    elif cached is None:
                        old, entry = self._same_under_new_name(label, expr, ctx, raw_min, raw_max, base)
                        if entry is not None:
                            self.renamed[label] = old
                            self._equal_to[label] = base
                            expr, ctx, raw_min, raw_max, base = entry
                            lifts[label].base = base
                        else:
                            old = self._changed_under_new_name(label, base)
                            if old is not None:
                                self.renamed[label] = old
                    self._compiled_fields[label] = (expr, ctx, raw_min, raw_max, base)
                except NotImplementedError:
                    fld_logger.warn(
                        f"SceneVoxel: '{label}' ({type(f).__name__}) has no to_glsl() — skipped."
                    )
                    continue
                except Exception as e:
                    fld_logger.error(f"SceneVoxel: GLSL compile failed for '{label}': {e}")
                    continue

            compiled.add(owner)
            # The cache holds the field's own box; the limit applies on every read, so a
            # changed setting needs no GLSL recompile.
            bmin, bmax = clamp_to_render_limit(raw_min, raw_max)
            lf = lifts[label]
            wmin, wmax = _world_box(bmin, bmax, lf.frame)
            analytical_data.append({
                "expr": expr,
                "ctx": ctx,
                "bbox_min": wmin,        # world: bounds, FieldMeta
                "bbox_max": wmax,
                "vbox_min": bmin,        # the volume's own frame: what is baked
                "vbox_max": bmax,
                "frame": lf.frame,
                "cuts": self._resolve_cuts(label, lf.cuts, lifts),
                "cutter_only": label in cutter_labels,
                "is_subtractive": False,   # no render group; a ghost's hatch comes from uniforms
                "is_overlay": is_overlay_label(label),
                **appearance_of(owner),
                "copy": places[label][0][1] if label in places else 0,   # a drawn copy's number
                "field": lf.base,        # what the volume bakes; `f` is the exact composed field
                # The part's VoxelSize is set on the composed field, not on the lifted base.
                "render_voxel": getattr(f, "render_voxel", 0.0),
                "label": label,
                "owner": owner,
            })
            visible_compiled.append((owner, f))

        ghost_rows = self._reference_rows(ref_ghosts, analytical_data, lifts)
        analytical_data.extend(self._copy_rows(places, analytical_data))
        analytical_data.extend(ghost_rows)
        compiled.update(ref_ghosts)       # nothing to compile: the dirty flag is spent
        self._dirty_fields.difference_update(compiled)
        self._forced.difference_update(compiled)
        self._gone = {}
        return visible_compiled, analytical_data, t_compile_total
