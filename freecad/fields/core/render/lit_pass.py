# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.render.lit_pass

The lit view: draws ordinary FreeCAD geometry into the march's G-buffer, lights
the result and settles it, sample by sample, while the view stands still. The shaders are in
`lit_shaders.py`; `voxel_render_passes.render_frame` calls `begin_frame`, `draw_meshes` and
`light`. One `LitView` per renderer holds the GL objects.
"""
import ctypes
import math
import time

import numpy as np

from freecad.fields.core import fld_logger

GL_TEXTURE_2D, GL_TEXTURE0 = 0x0DE1, 0x84C0
GL_FRAMEBUFFER, GL_ARRAY_BUFFER, GL_STATIC_DRAW = 0x8D40, 0x8892, 0x88E4
GL_FLOAT, GL_TRIANGLES = 0x1406, 0x0004
GL_COLOR_BUFFER_BIT, GL_DEPTH_BUFFER_BIT = 0x4000, 0x0100
GL_DEPTH_TEST, GL_CULL_FACE, GL_LESS = 0x0B71, 0x0B44, 0x0201
GL_WRITE_ONLY, GL_READ_WRITE = 0x88B9, 0x88BA
GL_RGBA16F, GL_RGBA32F, GL_R32F = 0x881A, 0x8814, 0x822E

#: (attribute slot, floats, offset) of position, normal, colour, material in a mesh vertex.
#: Not slots 2-5 or 8 up: the driver keeps glNormal, glColor and the rest there, and an array on
#: one leaves its last value behind as the current colour FreeCAD goes on drawing with.
MESH_ATTRIBUTES = ((0, 3, 0), (1, 3, 3), (6, 3, 6), (7, 2, 9))
SHADOW_SIZE = 2048
#: About how long one frame may spend on a random sample.
STRIP_SECONDS = 0.035
#: Texture units of the lighting pass; the volumes keep theirs (10-12).
_INPUTS = ("u_color", "u_pos", "u_norm", "u_material", "u_depth", "u_ssao", "u_shadow_map")


def _gl(name, args, res=None):
    from freecad.fields.core.gl.gl_texture3d import _loader
    return _loader.get(name, args, res)


def settings():
    """The lit view's settings that change the picture, as one comparable tuple."""
    from freecad.fields.core.fld_settings import RENDER_VIEW_DEFAULTS, get_render_view
    return tuple(get_render_view(k) for k in RENDER_VIEW_DEFAULTS)


def is_on():
    from freecad.fields.core.fld_settings import get_render_view
    return get_render_view("LitView")


def switch_without_fields():
    """The scene switch's child when no field is drawn: the lit view still draws the
    ordinary shapes, the unlit view nothing."""
    return 0 if is_on() else -1


def view_changed(r):
    """The lit view was switched on or off, or its light set: draw the active view so."""
    import FreeCADGui
    from freecad.fields.core.render.delegates.cage_surface_renderer_delegate import show_guides_for_view
    show_guides_for_view()
    gdoc = FreeCADGui.ActiveDocument
    view = gdoc.ActiveView if gdoc is not None else None
    if view is None or not hasattr(view, "getSceneGraph"):
        return
    if is_on() and r._scene_doc != gdoc.Document.Name and not r._registry:
        r._scene_doc = gdoc.Document.Name       # no field has named the document yet
    r._active_graph = view.getSceneGraph()
    if is_on():
        r._attach()
    if not (r._active_uniforms or {}).get("n_fields", 0):
        r._switch.whichChild = switch_without_fields()
    view.redraw()


def sun_direction():
    """Unit vector towards the sun. Angle counts from +X towards +Y, so 270 is behind the
    viewer of the front view; Height is above the floor."""
    from freecad.fields.core.fld_settings import get_render_view
    a, h = (math.radians(get_render_view(k)) for k in ("RenderSunAngle", "RenderSunHeight"))
    return np.array([math.cos(h) * math.cos(a), math.cos(h) * math.sin(a), math.sin(h)])


def scene_sphere(analytical_data, vertices):
    """(centre, radius, lowest z) of the drawn fields and the meshes."""
    lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
    for d in analytical_data or ():
        a, b = d["bbox_min"], d["bbox_max"]
        lo = np.minimum(lo, (a.x, a.y, a.z))
        hi = np.maximum(hi, (b.x, b.y, b.z))
    if len(vertices):
        lo = np.minimum(lo, vertices[:, :3].min(axis=0))
        hi = np.maximum(hi, vertices[:, :3].max(axis=0))
    if not np.all(np.isfinite(lo)):
        return np.zeros(3), 1.0, 0.0
    return (lo + hi) / 2.0, max(float(np.linalg.norm(hi - lo)) / 2.0, 1e-3), float(lo[2])


def clear_volumes(volumes, fields):
    """The places in `volumes` of those that light goes through somewhere, at most MAX_CLEAR."""
    from freecad.fields.core.render.lit_shaders import MAX_CLEAR
    clear = {cf.label for cf in fields for look in cf.surface_looks.values()
             if look.program is not None and look.program.is_clear}
    return [i for i, fv in enumerate(volumes)
            if fv.label in clear and not fv.no_trace and not fv.is_overlay][:MAX_CLEAR]


def sun_matrix(sun, centre, radius):
    """World to the shadow map's clip space: an orthographic view from the sun."""
    z = np.asarray(sun, dtype=np.float64)
    x = np.cross((0.0, 0.0, 1.0) if abs(z[2]) < 0.99 else (1.0, 0.0, 0.0), z)
    x /= np.linalg.norm(x)
    m = np.eye(4)
    m[:3, :3] = np.stack([x, np.cross(z, x), -z]) / (radius * 1.01)
    m[:3, 3] = -m[:3, :3] @ np.asarray(centre)
    return m


def disc_point(sun, size, sample):
    """The direction to point number `sample` of the sun's disc (`size`: the tangent of its
    angular radius), spread evenly; sample 0 is its middle."""
    if sample == 0:
        return np.asarray(sun, dtype=np.float64)
    m = sun_matrix(sun, np.zeros(3), 1.0)[:3, :3] * 1.01
    r = size * math.sqrt((sample * 0.7548776662) % 1.0)
    a = 2.0 * math.pi * ((sample * 0.5698402910) % 1.0)
    d = np.asarray(sun) + m[0] * r * math.cos(a) + m[1] * r * math.sin(a)
    return d / np.linalg.norm(d)


class LitView:
    """GL objects and state of the lit view, for one renderer."""

    def __init__(self):
        self.sample = 0             # random samples in the running mean; 0 = the steady picture
        self._row = 0               # where the running sample goes on; 0 = it is complete
        self._pace = 0.25           # the share of the picture a frame lights in time
        self.done = False           # the last sample wanted has been drawn
        self.mesh_dirty = True      # the ordinary geometry changed since it was read
        self.vertices = np.zeros((0, 11), dtype=np.float32)
        self._mesh_of = None        # (document, scene graph) the vertices were read from
        self._key = self._next_key = None
        self._shadow_key = None
        self._sphere = None         # scene_sphere of what the last steady picture showed
        self._progs = {}
        self._coming = {}           # name -> lighting program the driver is compiling (`ready`)
        self._broken = set()        # lighting programs that did not compile
        self._size = (0, 0)
        self._out = self._mesh = self._shadow = None        # GLFramebuffers
        self._vbo = 0
        self._observers = None

    # ---- what changed ----------------------------------------------------------------

    def begin_frame(self, r, ctx):
        """Decide this frame's sample. True when the G-buffer of the last frame still holds:
        only another sample of light is wanted (none, once `finished`)."""
        from freecad.fields.core.fld_settings import (
            get_voxel_band_voxels, get_voxel_grid_resolution, get_voxel_memory_mb)
        self._watch()
        if any([self.ready(name) for name in list(self._coming)]):
            self._key = None                        # the picture so far was the stand-in's
        voxels = (get_voxel_grid_resolution(), get_voxel_band_voxels(), get_voxel_memory_mb())
        key = (bytes(ctx.mv_data), bytes(ctx.proj_data), ctx.target_w, ctx.target_h, ctx.w, ctx.h,
               r._scene_doc, getattr(r, "_scene_serial", 0), settings(), voxels, self.mesh_dirty)
        # A bake that is waiting, or other voxel settings, need the passes: the bake is one of them.
        same = (key == self._key and not ctx.interactive and self._out is not None
                and not getattr(r, "_dirty", None))
        self._key, self._next_key = None, key       # `end_frame` puts it back: the passes ran
        if not same:
            self.sample, self.done, self._row = 0, False, 0
        elif self._row == 0 and not self.finished():
            self.sample += 1
        return same

    def _strip(self, height):
        """(first row, rows) of the picture this frame lights. The steady picture is done in one
        go; a sample in as many strips as keep a frame near STRIP_SECONDS, so that a scene full
        of glass doesn't freeze the view."""
        if self.sample == 0:
            return 0, height
        rows = min(max(int(self._pace * height) // 8 * 8, 8), height - self._row)
        return self._row, rows

    def _strip_done(self, row, rows, height, seconds):
        self._row = 0 if row + rows >= height else row + rows
        if self.sample:
            at_best = rows / height * STRIP_SECONDS / max(seconds, 1e-4)
            self._pace = min(max(at_best, 0.5 * self._pace), 2.0 * self._pace, 1.0)

    def end_frame(self):
        """The frame `begin_frame` began was drawn without an error: its G-buffer holds."""
        self._key = self._next_key

    def forget_frame(self):
        """The unlit view drew over the G-buffer: the next lit frame draws it anew."""
        self._key = None

    @staticmethod
    def wanted():
        from freecad.fields.core.fld_settings import get_render_view
        return get_render_view("RenderSamples")

    def finished(self):
        return self.sample >= self.wanted() and self._row == 0

    def _watch(self):
        """Hear about ordinary objects changing, from the first lit frame on."""
        if self._observers is None:
            import FreeCAD
            import FreeCADGui
            self._observers = (_AppObserver(self), _GuiObserver(self))
            FreeCAD.addDocumentObserver(self._observers[0])
            FreeCADGui.addDocumentObserver(self._observers[1])

    def note_mesh_change(self):
        self.mesh_dirty = True

    # ---- GL objects ------------------------------------------------------------------

    def _program(self, name):
        prog = self._progs.get(name)
        if prog is None:
            from freecad.fields.core.gl.gl_program import GLProgram
            from freecad.fields.core.render import lit_shaders as s
            prog = GLProgram()
            if name == "mesh":
                prog.compile(s.MESH_VERT, s.MESH_FRAG)
            elif name == "shadow":
                prog.compile(s.SHADOW_VERT, s.SHADOW_FRAG)
            else:
                prog.compile_compute(s.MERGE_SRC)
            self._progs[name] = prog
        return prog

    def ready(self, name="lit"):
        """True when the lighting program `name` can be used. A new one is started, and the driver
        compiles it beside this thread: the first time ever "lit" takes it 9 s and "lit clear" 25.
        Until then the unlit view stands in for the one, solid glass for the other."""
        if name in self._progs:
            return True
        if name in self._broken:
            return False
        from freecad.fields.core.gl.gl_program import GLProgram
        from freecad.fields.core.render import lit_shaders as s
        prog = self._coming.pop(name, None)
        try:
            if prog is None:
                prog = GLProgram()
                prog.begin_compute({"lit": s.LIT_SRC, "lit clear": s.LIT_CLEAR_SRC}[name])
            if not prog.ready():
                self._coming[name] = prog
                return False
            prog.finish_compute()
        except RuntimeError as e:
            self._broken.add(name)
            fld_logger.warn(f"The lit view's shader '{name}' did not compile: {str(e)[:400]}")
            return False
        self._progs[name] = prog
        return True

    def waiting(self):
        """True while the driver compiles a lighting program: draw again soon."""
        return bool(self._coming)

    def _resize(self, w, h):
        if self._size == (w, h) and self._out is not None:
            return
        from freecad.fields.core.gl.gl_framebuffer import GLFramebuffer
        self._out = self._out or GLFramebuffer()
        self._out.create(w, h, ['rgba16f', 'rgba32f'], ['linear', 'nearest'])
        self._mesh = self._mesh or GLFramebuffer()
        self._mesh.create(w, h, ['rgba16f', 'rgba32f', 'rgba32f', 'rgba16f', 'depth24'], ['nearest'] * 5)
        if self._shadow is None:
            self._shadow = GLFramebuffer()
            self._shadow.create(SHADOW_SIZE, SHADOW_SIZE, ['r16f', 'depth24'], ['nearest', 'nearest'])
        self._size = (w, h)
        self._shadow_key = None

    def _load_meshes(self, r):
        """Read the document's ordinary geometry again when something changed it."""
        import FreeCAD
        source = (r._scene_doc, r._active_graph)
        if not self.mesh_dirty and self._mesh_of is not None and self._mesh_of[0] == source[0]:
            return
        self.mesh_dirty = False
        self._mesh_of = source
        self._shadow_key = None
        doc = FreeCAD.listDocuments().get(r._scene_doc)
        try:
            from freecad.fields.core.render.mesh_scene import collect
            self.vertices = (collect(doc, r._active_graph)
                             if doc is not None and r._active_graph is not None
                             else np.zeros((0, 11), dtype=np.float32))
        except Exception:
            fld_logger.exception("Lit view: could not read the ordinary shapes")
            self.vertices = np.zeros((0, 11), dtype=np.float32)
        if not len(self.vertices):
            return
        if not self._vbo:
            names = (ctypes.c_uint * 1)()
            _gl("glGenBuffers", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])(1, names)
            self._vbo = names[0]
        bind = _gl("glBindBuffer", [ctypes.c_uint, ctypes.c_uint])
        bind(GL_ARRAY_BUFFER, self._vbo)
        _gl("glBufferData", [ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint])(
            GL_ARRAY_BUFFER, self.vertices.nbytes, self.vertices.ctypes.data, GL_STATIC_DRAW)
        bind(GL_ARRAY_BUFFER, 0)

    def _draw(self):
        """Draw the vertices. The vertex array is made for this draw: unlike the buffer, it
        belongs to one GL context, and every 3D view has its own."""
        vao = (ctypes.c_uint * 1)()
        _gl("glGenVertexArrays", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])(1, vao)
        bind_vao = _gl("glBindVertexArray", [ctypes.c_uint])
        bind = _gl("glBindBuffer", [ctypes.c_uint, ctypes.c_uint])
        point = _gl("glVertexAttribPointer", [ctypes.c_uint, ctypes.c_int, ctypes.c_uint,
                                              ctypes.c_ubyte, ctypes.c_int, ctypes.c_void_p])
        enable = _gl("glEnableVertexAttribArray", [ctypes.c_uint])
        bind_vao(vao[0])
        bind(GL_ARRAY_BUFFER, self._vbo)
        for slot, size, at in MESH_ATTRIBUTES:
            enable(slot)
            point(slot, size, GL_FLOAT, 0, self.vertices.shape[1] * 4, at * 4)
        _gl("glDrawArrays", [ctypes.c_uint, ctypes.c_int, ctypes.c_int])(
            GL_TRIANGLES, 0, len(self.vertices))
        bind(GL_ARRAY_BUFFER, 0)
        bind_vao(0)
        _gl("glDeleteVertexArrays", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])(1, vao)

    # ---- passes ----------------------------------------------------------------------

    def draw_meshes(self, r, ctx):
        """The ordinary geometry into the march's G-buffer, wherever it is nearer."""
        from freecad.fields.core.gl.gl_program import bind_image_texture, memory_barrier
        gl = ctx.gl
        self._resize(ctx.w, ctx.h)
        self._load_meshes(r)
        if not len(self.vertices):
            return
        cull = _gl("glIsEnabled", [ctypes.c_uint], ctypes.c_ubyte)(GL_CULL_FACE)
        clear_color = _gl("glClearColor", [ctypes.c_float] * 4)
        old_clear = (ctypes.c_float * 4)()
        gl.glGetFloatv(0x0C22, old_clear)                   # GL_COLOR_CLEAR_VALUE
        gl.glDisable(GL_CULL_FACE)
        gl.glEnable(GL_DEPTH_TEST)
        gl.glDepthMask(1)
        self._mesh.bind()
        gl.glViewport(0, 0, ctx.target_w, ctx.target_h)
        clear_color(0.0, 0.0, 0.0, 0.0)
        gl.glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)
        prog = self._program("mesh")
        prog.use()
        prog.set_mat4("u_mv", list(ctx.mv_data))
        prog.set_mat4("u_proj", list(ctx.proj_data))
        self._draw()
        clear_color(*old_clear)
        if cull:
            gl.glEnable(GL_CULL_FACE)
        gl.glBindFramebuffer(GL_FRAMEBUFFER, 0)

        prog = self._program("merge")
        prog.use()
        prog.set_2i("u_resolution", ctx.target_w, ctx.target_h)
        textures = [self._mesh.color_texture(i) for i in range(4)] + [self._mesh.depth_texture()]
        for unit, (tex, name) in enumerate(zip(textures, ("u_color", "u_pos", "u_norm", "u_material",
                                                          "u_mesh_depth"))):
            gl.glActiveTexture(GL_TEXTURE0 + unit)
            gl.glBindTexture(GL_TEXTURE_2D, tex)
            prog.set_1i(name, unit)
        images = [(r._gbuf_fbo.color_texture(0), GL_WRITE_ONLY, GL_RGBA16F),
                  (r._gbuf_fbo.color_texture(1), GL_WRITE_ONLY, GL_RGBA32F),
                  (r._gbuf_fbo.color_texture(2), GL_WRITE_ONLY, GL_RGBA32F),
                  (r._depth_img_tex, GL_READ_WRITE, GL_R32F),
                  (r._gbuf_fbo.color_texture(5), GL_WRITE_ONLY, GL_RGBA16F)]
        for unit, (tex, access, fmt) in enumerate(images):
            bind_image_texture(unit, tex, access, fmt)
        prog.dispatch_compute((ctx.target_w + 7) // 8, (ctx.target_h + 7) // 8)
        memory_barrier(0x00000020 | 0x00000008)
        for unit, (_tex, _access, fmt) in enumerate(images):
            bind_image_texture(unit, 0, GL_WRITE_ONLY, fmt)
        gl.check_error("lit_merge")

    def _draw_shadow_map(self, gl, matrix):
        """The meshes' depth as the sun sees them through `matrix`; kept while that is the same."""
        key = matrix.tobytes()
        if key == self._shadow_key or not len(self.vertices):
            return
        self._shadow_key = key
        cull = _gl("glIsEnabled", [ctypes.c_uint], ctypes.c_ubyte)(GL_CULL_FACE)
        gl.glDisable(GL_CULL_FACE)
        gl.glEnable(GL_DEPTH_TEST)
        gl.glDepthMask(1)
        self._shadow.bind()
        gl.glViewport(0, 0, SHADOW_SIZE, SHADOW_SIZE)
        gl.glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)
        prog = self._program("shadow")
        prog.use()
        prog.set_mat4("u_shadow_mvp", _flat(matrix))
        self._draw()
        if cull:
            gl.glEnable(GL_CULL_FACE)
        gl.glBindFramebuffer(GL_FRAMEBUFFER, 0)

    def light(self, r, ctx):
        """Light the G-buffer into this view's picture (`texture`)."""
        from freecad.fields.core.fld_settings import RENDER_SKIES, get_render_view
        from freecad.fields.core.gl.gl_program import bind_image_texture, memory_barrier
        from freecad.fields.core.render import voxel_render_passes as vp
        gl, vs, get = ctx.gl, r._field_volumes, get_render_view
        proj = np.array(list(ctx.proj_data), dtype=np.float64).reshape(4, 4, order="F")
        mv = np.array(list(ctx.mv_data), dtype=np.float64).reshape(4, 4, order="F")
        sun = sun_direction()
        if self.sample == 0 or self._sphere is None:
            self._sphere = scene_sphere(r._last_analytical_data, self.vertices)
        centre, radius, floor_z = self._sphere
        sun_size = math.tan(math.radians(max(get("RenderSunSoftness"), 0.05) / 2.0))
        # Another point of the sun's disc for each sample: their mean is a soft shadow.
        shadow = sun_matrix(disc_point(sun, sun_size, self.sample), centre, radius)
        self._draw_shadow_map(gl, shadow)

        clear = clear_volumes(vs.ordered(), r._scene.fields if r._scene else ())
        prog = self._progs["lit clear" if clear and self.ready("lit clear") else "lit"]
        prog.use()
        prog.set_2i("u_resolution", ctx.target_w, ctx.target_h)
        prog.set_mat4("u_inv_mvp", _flat(np.linalg.inv(proj @ mv)))
        prog.set_mat4("u_mv", list(ctx.mv_data))
        prog.set_mat4("u_mvp", _flat(proj @ mv))
        prog.set_1i("u_sample", self.sample)
        zenith, horizon, ground, key_light, sun_color = RENDER_SKIES[get("RenderSky")]
        prog.set_3f("u_sun_dir", *map(float, sun))
        prog.set_3f("u_sun_color", *(c * get("RenderSunStrength") * math.pi / 2.0 for c in sun_color))
        prog.set_1f("u_sun_size", sun_size)
        prog.set_3f("u_zenith", *zenith)
        prog.set_3f("u_horizon", *horizon)
        prog.set_3f("u_ground", *ground)
        prog.set_3f("u_key", *key_light)
        prog.set_1f("u_exposure", get("RenderExposure"))
        prog.set_1i("u_has_meshes", 1 if len(self.vertices) else 0)
        prog.set_mat4("u_shadow_mvp", _flat(shadow))
        prog.set_1f("u_shadow_bias", 1.0 / SHADOW_SIZE)
        prog.set_1f("u_shadow_texel", 2.02 * radius / SHADOW_SIZE)
        prog.set_1i("u_floor", 1 if get("RenderFloor") else 0)
        prog.set_1f("u_floor_z", floor_z)
        _set_4f(prog, "u_scene", (*centre, radius))
        prog.set_1i("u_clear_count", len(clear))
        for i, v in enumerate(clear):
            prog.set_1i(f"u_clear[{i}]", v)
        vp.set_volume_uniforms(prog, vs)

        textures = [r._gbuf_fbo.color_texture(i) for i in (0, 1, 2, 5)]
        textures += [r._depth_img_tex, r._blur_fbo.color_texture(0), self._shadow.depth_texture()]
        for unit, (tex, name) in enumerate(zip(textures, _INPUTS)):
            gl.glActiveTexture(GL_TEXTURE0 + unit)
            gl.glBindTexture(GL_TEXTURE_2D, tex)
            prog.set_1i(name, unit)
        vp.bind_volume_textures(gl, prog, vs)
        r._field_meta.bind(r._gl_buf)
        images = [(self._out.color_texture(0), GL_WRITE_ONLY, GL_RGBA16F),
                  (self._out.color_texture(1), GL_READ_WRITE, GL_RGBA32F),
                  (r._gbuf_fbo.color_texture(3), GL_WRITE_ONLY, GL_RGBA16F),
                  (r._gbuf_fbo.color_texture(4), GL_WRITE_ONLY, GL_R32F)]
        for unit, (tex, access, fmt) in enumerate(images):
            bind_image_texture(unit, tex, access, fmt)
        row, rows = self._strip(ctx.target_h)
        prog.set_1i("u_row", row)
        if self.sample and gl.glFinish:
            gl.glFinish()                       # what was queued before is not this strip's time
        began = time.perf_counter()
        prog.dispatch_compute((ctx.target_w + 7) // 8, (rows + 7) // 8)
        memory_barrier(0x00000020 | 0x00000008)
        if self.sample and gl.glFinish:
            gl.glFinish()
        self._strip_done(row, rows, ctx.target_h, time.perf_counter() - began)
        for unit, (_tex, _access, fmt) in enumerate(images):
            bind_image_texture(unit, 0, GL_WRITE_ONLY, fmt)
        vp.unbind_volumes(gl)
        gl.check_error("lit")

    @property
    def texture(self):
        return self._out.color_texture(0) if self._out is not None else 0

    def destroy(self):
        """Free every GL object and stop listening. Needs the GL context for the former."""
        for obj in (*self._progs.values(), *self._coming.values(), self._out, self._mesh, self._shadow):
            if obj is not None:
                try:
                    obj.destroy()
                except Exception as e:
                    fld_logger.render_debug(f"LitView.destroy: {e}")
        if self._vbo:
            _gl("glDeleteBuffers", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])(
                1, (ctypes.c_uint * 1)(self._vbo))
        if self._observers is not None:
            import FreeCAD
            import FreeCADGui
            for module, observer in zip((FreeCAD, FreeCADGui), self._observers):
                try:
                    module.removeDocumentObserver(observer)
                except Exception as e:
                    fld_logger.render_debug(f"LitView.destroy: observer: {e}")
        self.__init__()


def _is_fields(vobj):
    """True for a Fields part, curve or point: `mesh_scene` reads nothing from it, and a drag
    changes one with every mouse move."""
    from freecad.fields.core.objects.fld_view_provider import FldViewProvider
    return isinstance(getattr(vobj, "Proxy", None), FldViewProvider)


class _AppObserver:
    """Ordinary geometry changed, moved, came or went."""
    _PROPS = frozenset(("Shape", "Mesh", "Placement", "Group", "LinkedObject", "LinkPlacement",
                        "ElementCount", "PlacementList", "ScaleVector", "LinkTransform"))

    def __init__(self, view):
        self._view = view

    def slotChangedObject(self, obj, prop):
        if prop in self._PROPS and not _is_fields(getattr(obj, "ViewObject", None)):
            self._view.note_mesh_change()

    def slotCreatedObject(self, obj):
        self._view.note_mesh_change()

    def slotDeletedObject(self, obj):
        self._view.note_mesh_change()

    def slotUndoDocument(self, doc):
        self._view.note_mesh_change()

    def slotRedoDocument(self, doc):
        self._view.note_mesh_change()


class _GuiObserver:
    """An ordinary object was shown, hidden or given another look."""
    _PROPS = frozenset(("Visibility", "ShapeAppearance", "ShapeColor", "Transparency", "DisplayMode",
                        "OverrideMaterial"))

    def __init__(self, view):
        self._view = view

    def slotChangedObject(self, vobj, prop):
        if prop in self._PROPS and not _is_fields(vobj):
            self._view.note_mesh_change()


def _flat(m):
    return np.asarray(m, dtype=np.float32).flatten(order="F").tolist()


def _set_4f(prog, name, v):
    _gl("glUniform4f", [ctypes.c_int] + [ctypes.c_float] * 4)(prog._loc(name), *map(float, v))
