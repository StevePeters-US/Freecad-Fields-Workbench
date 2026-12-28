# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.render.formula_draw

Which shapes are drawn from their formula, and drawing them. The shader is
`formula_shader.py`; `voxel_render_passes` calls `plan` before the bake and `draw` before the
march, which picks the hits up from the two pictures bound by `bind_hits`.

A field is drawn from its volume instead when it is a voxel field, when a cage is part of it,
when light goes through it, when its formula is a slow one (`SLOW_NS`), or when its shader does
not compile. Everything else is drawn from its formula: noise, deformers and sculpt layers
(the strokes of a voxel brush are a grid, over a formula) included. Voxel Resolution and a part's Voxel Size
mean nothing to it.
"""
import ctypes
import time

import numpy as np

from freecad.fields.core import fld_logger
from freecad.fields.core.render import formula_shader
from freecad.fields.core.render.formula_shader import kind_of
from freecad.fields.core.render.render_label import object_label

GL_TEXTURE_2D, GL_TEXTURE0 = 0x0DE1, 0x84C0
GL_RGBA32UI, GL_RGBA_INTEGER, GL_UNSIGNED_INT = 0x8D70, 0x8D99, 0x1405
GL_NEAREST, GL_CLAMP_TO_EDGE = 0x2600, 0x812F
GL_READ_WRITE = 0x88BA
GL_SHADER_STORAGE_BUFFER = 0x90D2
BARRIER = 0x00000020 | 0x00000008           # image access, texture fetch
#: Texture units the march reads the hits from (the volumes hold 10-12, the images 13).
UNIT_HIT, UNIT_OVER = 14, 15
#: Steps of a ray at most, jumps through empty space included. Few rays need many: those that skim
#: a surface with a large Lipschitz bound (the dragon's scales: 8) took up to 700.
MAX_STEPS = 1024
#: A formula that takes the GPU longer than this for a point of its bake is drawn from its volume:
#: a pixel asks about ten times, so at 2 ns a shape that fills a million pixels takes 20 ms.
#: A box takes 0.1, twisted or bent the same, with noise or in a lattice 0.5; a lathed chess piece
#: takes 14 and a barrel of 60 staves, each with grain of its own, 65.
SLOW_NS = 2.0
#: The same for a shape with analytic sculpt strokes, which are to stay sharp. A ball under lofted Sphere,
#: Clay Strip and Cube strokes with a smoothed place takes 5 to 10, the more the longer the graphics
#: card was idle before.
SLOW_STROKES_NS = 16.0
#: The bake's time says little about noise under strokes, whose rays take many short steps: a shape whose
#: drawing took the graphics card longer than this, twice running, goes back to its volume. Seconds.
SLOW_DRAW_S = 0.15
#: A new formula draws a strip of its picture first, one part in TRIAL of the height. At this many seconds
#: for the whole, it goes back without having drawn it. Longer than SLOW_DRAW_S, as the card may be asleep.
TRIAL, TRIAL_DRAW_S = 8, 0.6
#: Seconds an edited shape waits for its new shader before it is drawn from its volume until that is
#: ready: noise under strokes takes the compiler 2 s, and a held brush stood still for them.
COMPILE_WAIT_S = 0.25
#: First texture unit of the formulas' own pictures.
FIRST_UNIT = 16


def _gl(name, args, res=None):
    from freecad.fields.core.gl.gl_texture3d import _loader
    return _loader.get(name, args, res)


def has_formula(d):
    """True when analytical entry `d` can be drawn from its formula."""
    ctx = d.get("ctx")
    if ctx is None or not d.get("expr"):
        return False
    from freecad.fields.core.sdf.sdf.cage_deform import SdfCageDeformField
    from freecad.fields.core.sdf.sdf.smooth_layer import SdfSmoothedField
    from freecad.fields.core.sdf.sdf.voxel_field import SdfVoxelField
    if isinstance(d.get("field"), SdfVoxelField):
        return False
    providers = ctx.sampler3d_providers
    # A deform cage's texture says where space moves to, and a sculpt layer's holds only what the
    # strokes added or took: the shape under them is still a formula.
    return all(isinstance(providers.get(n), (SdfCageDeformField, SdfSmoothedField, SdfVoxelField))
               for n in ctx.sampler3d_names)


def _slow_ns(ctx):
    """How long a point of the formula compiled into `ctx` may take, ns."""
    from freecad.fields.core.sdf.sdf.dab_layer import DabPool
    strokes = any(isinstance(f, DabPool) for f in ctx.ssbo_fields.values())
    return SLOW_STROKES_NS if strokes else SLOW_NS


def _row_parts(d, by_label):
    """(body entry, cuts) of row `d`: `cuts` a tuple of tuples of member entries."""
    body = by_label.get(d["ref_of"]) if d.get("ref_of") else d
    cuts = tuple(tuple(by_label[m] for m in members if m in by_label)
                 for _op, _k, members, _move in d.get("cuts", ()))
    return body, tuple(c for c in cuts if c)


def _text(d):
    """What tells one kind of shape from another: its formula without its numbers."""
    return kind_of(d).text


def _length(text):
    """How long the formula with this `_text` is."""
    return len(text[0])


def _tag(i):
    """What formula number `i` of a shader has its names begin with."""
    return f"f{i}"


class _Group:
    """Rows drawn by one dispatch: `rows` is [(label, where its numbers begin)]. `parts` are the
    entries of the formulas in the shader; None unless they have pictures, buffers or uniforms
    of their own to bind."""
    __slots__ = ("what", "prog", "parts", "rows")

    def __init__(self, what, prog, parts):
        self.what, self.prog, self.parts, self.rows = what, prog, parts, []


class _DrawClock:
    """How long the graphics card took over each group, from timestamps read on a later frame, so that
    asking makes nobody wait."""
    TIMESTAMP, RESULT, AVAILABLE, MOST = 0x8E28, 0x8866, 0x8867, 16

    def __init__(self):
        self._free, self._pending, self._slow = [], [], set()

    def stamp(self):
        """A query that notes when the graphics card gets here."""
        if not self._free:
            ids = (ctypes.c_uint * 8)()
            _gl("glGenQueries", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])(8, ids)
            self._free = [int(i) for i in ids]
        q = self._free.pop()
        _gl("glQueryCounter", [ctypes.c_uint, ctypes.c_uint])(q, self.TIMESTAMP)
        return q

    def drew(self, what, rows, began, ended):
        """Formula `what` was drawn for `rows` shapes between two stamps."""
        self._pending.append((what, rows, began, ended))
        while len(self._pending) > self.MOST:
            self._free += self._pending.pop(0)[2:]

    def _read(self, q):
        out = ctypes.c_uint64(0)
        _gl("glGetQueryObjectui64v", [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_uint64)])(
            q, self.RESULT, ctypes.byref(out))
        return out.value

    def slow(self):
        """[(what, seconds)] of the formulas found too slow since the last call."""
        out = []
        while self._pending:
            what, rows, began, ended = self._pending[0]
            there = ctypes.c_int(0)
            _gl("glGetQueryObjectiv", [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_int)])(
                ended, self.AVAILABLE, ctypes.byref(there))
            if not there.value:
                break
            self._pending.pop(0)
            seconds = (self._read(ended) - self._read(began)) * 1e-9 / max(rows, 1)
            self._free += [began, ended]
            if self.judge(what, seconds):
                out.append((what, seconds))
        return out

    def judge(self, what, seconds):
        """True when `what` was too slow this time and the last: once, the card may have been asleep."""
        if seconds <= SLOW_DRAW_S:
            self._slow.discard(what)
            return False
        if what not in self._slow:
            self._slow.add(what)
            return False
        self._slow.discard(what)
        return True

    def destroy(self):
        ids = self._free + [q for p in self._pending for q in p[2:]]
        if ids:
            _gl("glDeleteQueries", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])(len(ids), (ctypes.c_uint * len(ids))(*ids))
        self.__init__()


class FormulaDrawer:
    """Programs, buffers and hit pictures; one per renderer."""

    def __init__(self):
        self._progs = None          # ComputeProgramCache
        self._failed = set()        # `_text` of the fields whose shader did not compile
        self._timed = set()         # `_text` of the fields whose bake was timed (`learn`)
        self._clock = _DrawClock()
        self._waiting = {}          # `_text` drawn from its volume until its shader is made -> source
        self._drawn_as = {}         # `_text` -> the objects that have it
        self._tried = set()         # `what` of the groups that drew their strip
        self._slow = {}             # object -> length of its shortest formula that was too slow to draw
        self._formula_now = set()   # objects drawn from their formula
        self._shown = set()         # objects that have been drawn, not only timed
        self._how = {}              # label -> what decided its volume's voxel at the last plan
        self.groups = []
        self._planned = None        # what `groups` was made for
        self._size = (0, 0)
        self._hit = self._over = 0
        self._resources = {}        # id(ctx) -> (ctx, 2D texture ids, buffer ids)
        self._loaded = {}           # program -> the group whose own uniforms it holds
        self._sources = {}          # `_program`'s `what` -> shader source
        self._numbers = np.zeros((0, 4), dtype=np.float32)      # of every row
        self._numbers_dirty = False
        self._number_buf = 0

    # ---- planning --------------------------------------------------------------------

    def plan(self, r, data):
        """Set `formula` on each entry of `data` (its field is drawn from its formula, so its
        volume is a coarse one) and `by_formula` (this row is this module's to draw), and
        collect the dispatches. Compiles what is new; needs the GL context. Returns the labels
        whose volume has to be baked anew because it now is, or no longer is, a coarse one."""
        looks = {cf.label: cf.surface_looks for cf in (getattr(r._scene, "fields", None) or ())}
        for d in data:
            programs = [k.program for k in looks.get(d.get("owner", d["label"]), {}).values()
                        if k.program is not None]
            # The lit view follows light through a clear shape in its volume, ripples and all.
            d["clear"] = any(p.is_clear for p in programs)
            d["formula_detail"] = min((0.5 * p.edge_width for p in programs if p.edge_width > 0.0),
                                      default=0.0)
        key = tuple((d["label"], id(d.get("ctx")), d.get("ref_of"), d["clear"], d["formula_detail"],
                     tuple(c[2] for c in d.get("cuts", ()))) for d in data)
        made = [t for t, src in self._waiting.items() if self._progs.start(src, src)]
        for t in made:
            del self._waiting[t]
        if key == self._planned and not made and all("formula" in d for d in data):
            self._ask_again(r)
            return []
        self._deadline = time.perf_counter() + COMPILE_WAIT_S
        while not self._try_plan(r, data):
            pass
        self._planned = key
        live = {id(p["ctx"]) for g in self.groups for p in g.parts or ()}
        for k in [k for k in self._resources if k not in live]:
            self._free_resources(k)
        how = {d["label"]: (d["formula"], d["formula_detail"] if d["formula"] else 0.0)
               for d in data if not d.get("ref_of")}
        changed = [lb for lb, h in how.items() if self._how.get(lb, h) != h]
        self._how = how
        here = lambda ds: {object_label(str(d["label"])) for d in ds}
        self._shown = (self._shown & here(data)) | here(d for d in data if not d["time_it"])
        self._formula_now = {object_label(str(d["label"])) for d in data if d["by_formula"]}
        self._ask_again(r)
        return changed

    def _ask_again(self, r):
        """Have another frame drawn soon while a shader is being made."""
        nav = getattr(r, "_nav_filter", None)
        if self._waiting and nav is not None:
            nav.request_catch_up(0.1)

    def _drop_slow(self, r):
        """The formulas that took too long to draw go back to their volumes, from the next frame on."""
        for what, seconds in self._clock.slow():
            self._too_slow(what, seconds)
            if getattr(r, "_nav_filter", None) is not None:
                r._nav_filter.request_catch_up(0.02)

    def learn(self, data):
        """Take in how long the formulas that were new to `plan` took in the bake (`volume_bake`
        leaves it in `ns_per_texel`). True when there was one: plan and bake again. The quick
        ones get their shader then, which for a long formula takes many seconds to compile; the
        slow ones go back to their volumes without."""
        news = False
        for d in data:
            ns = d.pop("ns_per_texel", 0.0)     # none: there was nothing of it to bake
            if not d.pop("time_it", False):
                continue
            self._timed.add(_text(d))
            self._planned, news = None, True
            if ns > _slow_ns(d["ctx"]):
                self._failed.add(_text(d))
                self._put_down(_text(d))
                fld_logger.render_debug(f"'{d['label']}' is drawn from voxels: its formula takes "
                                        f"{ns:.0f} ns a point")
        return news

    def _too_slow(self, what, seconds):
        """The longest formula of `what` is drawn from its volume from the next plan on, and so are the
        shapes it is in when more is put on them."""
        text = max(what[0], key=_length)
        self._failed.add(text)
        self._planned = None
        self._put_down(text)
        fld_logger.info(f"A shape is drawn from voxels: its formula took {seconds * 1e3:.0f} ms a frame")

    def _put_down(self, text):
        """Remember that formula `text` is too slow for the objects that have it."""
        for obj in self._drawn_as.get(text, ()):
            if obj.rsplit(".", 1)[-1].startswith("__"):
                continue                # a tool's preview, as a brush's ghost: the next is another shape
            self._slow[obj] = min(self._slow.get(obj, _length(text)), _length(text))

    def warm(self, d):
        """Have the shader made of entry `d`, a shape that is about to be drawn in the place of one that
        is drawn from its formula now. Nothing when it won't be."""
        obj = object_label(str(d["label"]))
        if (obj not in self._formula_now or not has_formula(d) or _text(d) in self._failed
                or _length(_text(d)) >= self._slow.get(obj, 1 << 60)):
            return
        what = ((_text(d),), (0, ()))
        self._cache().warm(self._source(what, [d]))

    def _try_plan(self, r, data):
        """One attempt; False when a shader failed and its shapes went back to their volumes."""
        for d in data:
            d["formula"] = has_formula(d) and not d["clear"] and _text(d) not in self._failed
            if d["formula"]:
                obj = object_label(str(d["label"]))
                if _length(_text(d)) >= self._slow.get(obj, 1 << 60):
                    d["formula"] = False
                self._drawn_as.setdefault(_text(d), set()).add(obj)
            d["time_it"] = d["formula"] and _text(d) not in self._timed
            if self._waiting and d["formula"] and _text(d) in self._waiting:
                d["formula"] = d["time_it"] = False
        by_label = {d["label"]: d for d in data}
        groups, open_, numbers, begins, count = [], {}, [], {}, 0
        for d in data:
            body, cuts = _row_parts(d, by_label)
            d["by_formula"] = False
            if body is None or d.get("cutter_only"):
                continue
            d["formula"] = d["formula"] or bool(d.get("ref_of") and body["formula"])
            parts = [p for p in (body, *(m for c in cuts for m in c)) if p["formula"]]
            if not parts:
                continue
            if any(p["time_it"] for p in parts):
                d["by_formula"] = True          # or not: `learn` will tell
                continue
            # Every formula once; `shape` says which of them, or a volume (-1), stands where.
            once = {}
            for p in parts:
                once.setdefault(id(p["ctx"]), (len(once), p))
            kinds = [kind_of(p) for _n, p in once.values()]
            place = lambda e: once[id(e["ctx"])][0] if e["formula"] else -1
            shape = (place(body), tuple(tuple(place(m) for m in c) for c in cuts))
            ids = tuple(once)
            if ids not in begins:
                begins[ids] = count
                numbers += [k.numbers for k in kinds]
                count += sum(len(k.numbers) for k in kinds)
            alone = any(k.alone for k in kinds)
            what = (tuple(k.text for k in kinds), shape)
            key = (what, ids if alone else None)
            g = open_.get(key)
            if g is None or len(g.rows) >= formula_shader.MAX_ROWS:
                try:
                    prog = self._program(what, [p for _n, p in once.values()],
                                         wait=object_label(str(d["label"])) not in self._shown)
                    if prog is None:
                        return False
                except RuntimeError as e:
                    # The longest is at fault, if one is: a box is no trouble to compile.
                    bad = max(parts, key=lambda p: sum(map(len, p["ctx"]._custom_helpers.values())))
                    fld_logger.warn(f"'{d['label']}' is drawn from voxels, its formula's shader did "
                                    f"not compile: {str(e)[:400]}")
                    self._failed.add(_text(bad))
                    return False
                g = open_[key] = _Group(what, prog, [p for _n, p in once.values()] if alone else None)
                groups.append(g)
            g.rows.append((d["label"], begins[ids]))
            d["by_formula"] = True
        self.groups = groups
        self._numbers = np.concatenate(numbers) if numbers else np.zeros((0, 4), dtype=np.float32)
        self._numbers_dirty = True
        self._loaded = {}
        return True

    def _program(self, what, parts, wait=True):
        """The program of the shape `what`: (the text of each formula, which of them stands
        where). `parts` are the entries of those formulas. Without `wait`, None when the compiler
        is not done with it in time: its longest formula is in `_waiting` then."""
        src = self._source(what, parts)
        while not wait and not self._cache().start(src, src):
            if time.perf_counter() > self._deadline:
                self._waiting[max(what[0], key=_length)] = src
                return None
            time.sleep(0.005)
        return self._cache().get(src)

    def _cache(self):
        if self._progs is None:
            from freecad.fields.core.render.compute_program_cache import ComputeProgramCache
            # Not `quick`: with its functions left as functions the ray misses the surface.
            self._progs = ComputeProgramCache(max_entries=256, dump_name="fld_formula_debug.glsl",
                                              quick=False)
        return self._progs

    def _source(self, what, parts):
        """The shader of `_program`'s arguments."""
        src = self._sources.get(what)
        if src is None:
            forms = [formula_shader.Formula(p, _tag(i)) for i, p in enumerate(parts)]
            body, cuts = what[1]
            pick = lambda i: forms[i] if i >= 0 else None
            src = self._sources[what] = formula_shader.build(
                pick(body), tuple(tuple(pick(i) for i in c) for c in cuts))
        return src

    # ---- drawing ---------------------------------------------------------------------

    def draw(self, r, ctx, vs, inv_mvp, mvp):
        """Fill the hit pictures. True when there is something in them for the march to read; None when a new
        formula was too slow to draw: plan and bake again, then call this again."""
        self._drop_slow(r)
        if not self.groups:
            return False
        from freecad.fields.core.gl.gl_program import bind_image_texture, memory_barrier
        from freecad.fields.core.render import voxel_render_passes as vp
        self._resize(ctx.w, ctx.h)
        self._clear()
        self._bind_numbers()
        boxes = pixel_boxes(vs.desc_data, mvp, ctx.target_w, ctx.target_h).tolist()
        place = {label: i for i, label in enumerate(vs.volumes)}
        too_slow = False
        for unit, tex in ((0, self._hit), (1, self._over)):
            bind_image_texture(unit, tex, GL_READ_WRITE, GL_RGBA32UI)
        flat = inv_mvp.flatten(order="F").astype(np.float32).tolist()
        ready = set()                           # programs that know this frame's camera
        for g in self.groups:
            rows = [(place[lb], boxes[place[lb]], at) for lb, at in g.rows
                    if lb in place and boxes[place[lb]][2]]
            if not rows:
                continue
            x0, y0 = min(b[0] for _i, b, _at in rows), min(b[1] for _i, b, _at in rows)
            x1, y1 = max(b[2] for _i, b, _at in rows), max(b[3] for _i, b, _at in rows)
            prog = g.prog
            prog.use()
            if id(prog) not in ready:
                if not ready:
                    vp.bind_volume_textures(ctx.gl, prog, vs)
                ready.add(id(prog))
                for name, unit in (("u_volume", vp.UNIT_VOLUME), ("u_id_volume", vp.UNIT_ID_VOLUME),
                                   ("u_norm_volume", vp.UNIT_NORM_VOLUME), ("u_max_steps", MAX_STEPS)):
                    prog.set_1i(name, unit)
                prog.set_3iv("u_atlas_slots", 1, list(vs.atlas))
                prog.set_2i("u_resolution", ctx.target_w, ctx.target_h)
                prog.set_mat4("u_inv_mvp", flat)
                prog.set_1i("u_grad_taps", 3)
                prog.set_1i("u_cage_quad_iters", 10)
                prog.set_1i("u_cage_tri_iters", 10)
            prog.set_2i("u_corner", x0, y0)
            _set_ints(prog, "u_rows", [i for i, _b, _at in rows])
            _set_ints(prog, "u_row_numbers", [at for _i, _b, at in rows])
            _set_ints(prog, "u_row_boxes", [n for _i, b, _at in rows for n in b], per=4)
            prog.set_1i("u_row_count", len(rows))
            if g.parts:
                self._load(r, ctx.gl, g)
            if g.what not in self._tried:
                self._tried.add(g.what)
                seconds = self._trial(prog, x0, y0, x1, y1) / len(rows)
                if seconds > TRIAL_DRAW_S:
                    self._too_slow(g.what, seconds)
                    too_slow = True
                    continue
            began = self._clock.stamp()
            prog.dispatch_compute((x1 - x0 + 7) // 8, (y1 - y0 + 7) // 8)
            memory_barrier(BARRIER)
            self._clock.drew(g.what, len(rows), began, self._clock.stamp())
        for unit in (0, 1):
            bind_image_texture(unit, 0, GL_READ_WRITE, GL_RGBA32UI)
        ctx.gl.check_error("formula_draw")
        return None if too_slow else True

    def _trial(self, prog, x0, y0, x1, y1):
        """Seconds the picture will take, from a strip across its middle. Nobody sees the strip: what it
        finds is found again."""
        high = max((y1 - y0) // TRIAL, 8)
        prog.set_2i("u_corner", x0, y0 + max((y1 - y0 - high) // 2, 0))
        finish = _gl("glFinish", [])
        prog.dispatch_compute(1, 1)     # the driver finishes a program the first time it runs: 0.2 s
        finish()
        began = time.perf_counter()
        prog.dispatch_compute((x1 - x0 + 7) // 8, (high + 7) // 8)
        finish()
        prog.set_2i("u_corner", x0, y0)
        return (time.perf_counter() - began) * max((y1 - y0) / high, 1.0)

    def bind_hits(self, gl, prog):
        for unit, tex, name in ((UNIT_HIT, self._hit, "u_hits"), (UNIT_OVER, self._over, "u_over_hits")):
            gl.glActiveTexture(GL_TEXTURE0 + unit)
            gl.glBindTexture(GL_TEXTURE_2D, tex)
            prog.set_1i(name, unit)

    def _load(self, r, gl, g):
        """The pictures, buffers and loose uniforms of group `g`'s formulas into its program."""
        new = self._loaded.get(id(g.prog)) is not g
        self._loaded[id(g.prog)] = g
        prog, unit, buffer = g.prog, FIRST_UNIT, formula_shader.FIRST_BUFFER
        bind_base = _gl("glBindBufferBase", [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint])
        for i, p in enumerate(g.parts):
            ctx = p["ctx"]
            rename = lambda n: n.replace(ctx.prefix, f"u_{_tag(i)}_", 1)
            if new:
                prog.set_uniforms_from_ctx([(rename(n), t, v) for n, t, v in kind_of(p).loose])
            textures, buffers = self._resources_of(ctx)
            for name, tex in zip(ctx.sampler2d_names, textures):
                gl.glActiveTexture(GL_TEXTURE0 + unit)
                gl.glBindTexture(GL_TEXTURE_2D, tex)
                prog.set_1i(rename(name), unit)
                unit += 1
            for name in ctx.sampler3d_names:
                entry = r._get_field_texture3d(p.get("owner", p["label"]), name,
                                               ctx.sampler3d_providers[name], r._last_action)
                if not entry:
                    continue
                gl.glActiveTexture(GL_TEXTURE0 + unit)
                gl.glBindTexture(0x806F, entry["tex"].id)
                prog.set_1i(rename(name), unit)
                unit += 1
                known = ctx.sampler3d_uniforms.get(name, {})
                for suffix, (gtype, value) in entry.get("uniforms", {}).items():
                    if suffix in known:
                        prog.set_uniform(rename(known[suffix]), gtype, value)
            for buf in buffers:
                bind_base(GL_SHADER_STORAGE_BUFFER, buffer, buf)
                buffer += 1
        gl.glActiveTexture(GL_TEXTURE0)

    def _bind_numbers(self):
        """Every row's numbers at NUMBERS_BINDING, uploaded when a plan changed them."""
        bind = _gl("glBindBuffer", [ctypes.c_uint, ctypes.c_uint])
        if not self._number_buf:
            ids = (ctypes.c_uint * 1)()
            _gl("glGenBuffers", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])(1, ids)
            self._number_buf, self._numbers_dirty = ids[0], True
        if self._numbers_dirty:
            data = np.ascontiguousarray(self._numbers if len(self._numbers) else np.zeros((1, 4), np.float32))
            bind(GL_SHADER_STORAGE_BUFFER, self._number_buf)
            _gl("glBufferData", [ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint])(
                GL_SHADER_STORAGE_BUFFER, data.nbytes, data.ctypes.data, 0x88E8)    # GL_DYNAMIC_DRAW
            bind(GL_SHADER_STORAGE_BUFFER, 0)
            self._numbers_dirty = False
        _gl("glBindBufferBase", [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint])(
            GL_SHADER_STORAGE_BUFFER, formula_shader.NUMBERS_BINDING, self._number_buf)

    def _resources_of(self, ctx):
        """(2D textures, buffers) of one compiled field, made once and kept while it is drawn."""
        held = self._resources.get(id(ctx))
        if held is not None:
            return held[1], held[2]
        from freecad.fields.core.render.volume_bake import _Ssbo
        from freecad.fields.core.sdf.gpu_field_eval import GpuFieldEvaluator
        textures = []
        if ctx.sampler2d_names:
            ids = GpuFieldEvaluator._bind_textures(None, None, ctx, base_unit=FIRST_UNIT)
            missing = len(getattr(ctx, "missing_images", ()))
            # A picture that can't be read has no texture: which one is not told, so none then.
            textures = ids if not missing else [0] * len(ctx.sampler2d_names)
        buffers = [_Ssbo(formula_shader.FIRST_BUFFER + i, data=ctx.ssbo_fields[n].ssbo_packer(n)).id
                   for i, n in enumerate(ctx.ssbo_names)]
        self._resources[id(ctx)] = (ctx, textures, buffers)
        return textures, buffers

    # ---- GL objects ------------------------------------------------------------------

    def _free_resources(self, key):
        _ctx, textures, buffers = self._resources.pop(key)
        for ids, name in ((textures, "glDeleteTextures"), (buffers, "glDeleteBuffers")):
            ids = [i for i in ids if i]
            if ids:
                _gl(name, [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])(
                    len(ids), (ctypes.c_uint * len(ids))(*ids))

    def _resize(self, w, h):
        if self._size == (w, h) and self._hit:
            return
        self._free_pictures()
        bind = _gl("glBindTexture", [ctypes.c_uint, ctypes.c_uint])
        param = _gl("glTexParameteri", [ctypes.c_uint, ctypes.c_uint, ctypes.c_int])
        ids = (ctypes.c_uint * 2)()
        _gl("glGenTextures", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])(2, ids)
        for tex in ids:
            bind(GL_TEXTURE_2D, tex)
            for name, value in ((0x2801, GL_NEAREST), (0x2800, GL_NEAREST),
                                (0x2802, GL_CLAMP_TO_EDGE), (0x2803, GL_CLAMP_TO_EDGE)):
                param(GL_TEXTURE_2D, name, value)
            _gl("glTexStorage2D", [ctypes.c_uint, ctypes.c_int, ctypes.c_uint, ctypes.c_int,
                                   ctypes.c_int])(GL_TEXTURE_2D, 1, GL_RGBA32UI, w, h)
        bind(GL_TEXTURE_2D, 0)
        self._hit, self._over = ids[0], ids[1]
        self._size = (w, h)

    def _clear(self):
        miss = np.array([np.float32(formula_shader.MISS_T).view(np.uint32), 0, 0, 0], dtype=np.uint32)
        clear = _gl("glClearTexImage", [ctypes.c_uint, ctypes.c_int, ctypes.c_uint, ctypes.c_uint,
                                        ctypes.c_void_p])
        for tex in (self._hit, self._over):
            clear(tex, 0, GL_RGBA_INTEGER, GL_UNSIGNED_INT, miss.ctypes.data)

    def _free_pictures(self):
        ids = [i for i in (self._hit, self._over) if i]
        if ids:
            _gl("glDeleteTextures", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])(
                len(ids), (ctypes.c_uint * len(ids))(*ids))
        self._hit = self._over = 0

    def destroy(self):
        """Free every GL object. Needs the GL context."""
        for key in list(self._resources):
            self._free_resources(key)
        self._free_pictures()
        self._clock.destroy()
        self._waiting.clear()
        if self._number_buf:
            _gl("glDeleteBuffers", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])(
                1, (ctypes.c_uint * 1)(self._number_buf))
        if self._progs is not None:
            self._progs.destroy_all()
        self.__init__()


def _set_ints(prog, name, values, per=1):
    """Fill the int (`per` 1) or ivec4 (4) array uniform `name` from its first element on."""
    _gl(f"glUniform{per}iv", [ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int)])(
        prog._loc(name), len(values) // per, (ctypes.c_int * len(values))(*values))


def pixel_boxes(desc, mvp, w, h):
    """(x0, y0, x1, y1) of the pixels the box of each row of `desc` (`pack_descriptors`) can
    cover, x0 and y0 on an 8 pixel grid; the whole picture when the box reaches the eye, x1 = 0
    when it is off the picture."""
    f = np.asarray(desc).view(np.float32).astype(np.float64)
    lo, hi = f[:, 0:3], f[:, 4:7]
    pick = np.array([(x, y, z) for x in (0, 1) for y in (0, 1) for z in (0, 1)], dtype=np.float64)
    corners = np.ones((len(f), 8, 4))
    corners[:, :, :3] = lo[:, None] + pick[None] * (hi - lo)[:, None]
    world = np.ones((len(f), 8, 4))
    world[:, :, :3] = np.einsum("nij,nkj->nki", f[:, 28:40].reshape(-1, 3, 4), corners)
    clip = world @ mvp.T
    near = (clip[:, :, 3] <= 1e-6).any(axis=1)
    ndc = clip[:, :, :2] / np.where(clip[:, :, 3:] <= 1e-6, 1.0, clip[:, :, 3:])
    size = np.array([w, h])
    a = np.clip(np.floor((ndc.min(axis=1) * 0.5 + 0.5) * size) - 1, 0, size).astype(int) // 8 * 8
    b = np.clip(np.ceil((ndc.max(axis=1) * 0.5 + 0.5) * size) + 1, 0, size).astype(int)
    a[near], b[near] = 0, size
    b[(b <= a).any(axis=1)] = 0
    return np.concatenate([a, b], axis=1)
