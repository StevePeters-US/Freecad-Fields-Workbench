# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import ctypes
import sys
import weakref
import numpy as np
from freecad.fields.core.gl.gl_texture3d import GL_UNPACK_ALIGNMENT, _loader
from freecad.fields.core.gl.gl_texture2d import upload_r32f
from freecad.fields.core.gl.gl_program import GLProgram, GL_COMPUTE_SHADER
from freecad.fields.core.gl.gl_constants import (
    GL_TEXTURE_2D, GL_TEXTURE_3D, GL_TEXTURE0, GL_RED, GL_RGBA, GL_FLOAT,
    GL_HALF_FLOAT, GL_UNSIGNED_BYTE, GL_R16F, GL_R32F, GL_RGBA32F,
    GL_LINEAR, GL_CLAMP_TO_EDGE, GL_TEXTURE_MIN_FILTER, GL_TEXTURE_MAG_FILTER,
    GL_TEXTURE_WRAP_S, GL_TEXTURE_WRAP_T, GL_TEXTURE_WRAP_R,
)
from freecad.fields.core import fld_logger

GL_SHADER_STORAGE_BUFFER = 0x90D2
GL_DYNAMIC_DRAW = 0x88E8
GL_DYNAMIC_READ = 0x88E9
GL_BUFFER_UPDATE_BARRIER_BIT = 0x00000200

# Load OpenGL functions
try:
    glGenBuffers = _loader.get("glGenBuffers", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)], None)
    glBindBuffer = _loader.get("glBindBuffer", [ctypes.c_uint, ctypes.c_uint], None)
    glBufferData = _loader.get("glBufferData", [ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint], None)
    glBindBufferBase = _loader.get("glBindBufferBase", [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint], None)
    glGetBufferSubData = _loader.get("glGetBufferSubData", [ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_ssize_t, ctypes.c_void_p], None)
    glDeleteBuffers = _loader.get("glDeleteBuffers", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)], None)
except Exception:
    glGenBuffers = None
    glBindBuffer = None
    glBufferData = None
    glBindBufferBase = None
    glGetBufferSubData = None
    glDeleteBuffers = None

_gl_context_resolved = False
_gl_context_func = None
_unknown_platform_warned = False

#: Heightmap image paths that failed to load and have been reported; a load clears the path.
_missing_images = set()

def has_active_context() -> bool:
    """Report whether a GL context is current, resolving the platform entry point once.

    `_gl_context_resolved` latches the one-time platform lookup below and means
    "the lookup has been attempted" -- not "a context was found", which is this
    function's return value. The lookup therefore runs before any early return:
    it used to sit behind the `glGenBuffers` guard, where a platform missing that
    entry point left the latch False forever and the lookup permanently un-run.

    That is not hypothetical. `glGenBuffers` is GL 1.5 and `opengl32.dll` exports
    only the GL 1.1 ABI, so on Windows the guard above always fires, and the
    resolution below -- which wants `wglGetCurrentContext`, a GL 1.1 entry point
    that *is* exported -- never got to run. Whether buffer entry points exist is a
    separate question from whether a context is current, and the two are now asked
    in that order.
    """
    global _gl_context_resolved, _gl_context_func, _unknown_platform_warned
    if not _gl_context_resolved:
        if sys.platform == "linux":
            for libname in ["libGL.so.1", "libGL.so"]:
                try:
                    lib = ctypes.CDLL(libname)
                    func = lib.glXGetCurrentContext
                    func.argtypes = []
                    func.restype = ctypes.c_void_p
                    _gl_context_func = func
                    break
                except (OSError, AttributeError) as e:
                    fld_logger.debug(f"Failed to load glXGetCurrentContext from {libname}: {e}")
            if _gl_context_func is None:
                fld_logger.warn("glXGetCurrentContext could not be resolved on Linux")
        elif sys.platform == "darwin":
            try:
                lib = ctypes.CDLL("/System/Library/Frameworks/OpenGL.framework/OpenGL")
                func = lib.CGLGetCurrentContext
                func.argtypes = []
                func.restype = ctypes.c_void_p
                _gl_context_func = func
            except (OSError, AttributeError) as e:
                fld_logger.warn(f"Failed to load CGLGetCurrentContext on macOS: {e}")
        elif sys.platform == "win32":
            try:
                lib = ctypes.windll.opengl32
                func = lib.wglGetCurrentContext
                func.argtypes = []
                func.restype = ctypes.c_void_p
                _gl_context_func = func
            except (AttributeError, OSError) as e:
                fld_logger.warn(f"Failed to load wglGetCurrentContext on Windows: {e}")
        else:
            if not _unknown_platform_warned:
                fld_logger.warn(f"Unknown platform '{sys.platform}' for OpenGL context detection")
                _unknown_platform_warned = True
        _gl_context_resolved = True

    # A context we cannot allocate buffers in is of no use to this evaluator, so the
    # answer is still False -- but it is False after the lookup ran, not instead of it.
    if glGenBuffers is None:
        return False

    if _gl_context_func is None:
        return False

    try:
        ctx = _gl_context_func()
        return ctx is not None and ctx != 0
    except Exception as e:
        fld_logger.warn(f"Error calling get current context function: {e}")
        return False

class GpuFieldEvaluator:
    # Program cache: source_hash -> GLProgram instance
    _program_cache = {}
    _PROGRAM_CACHE_MAX = 32
    #: As `_program_cache`: programs `warm` had the driver begin.
    _begun = {}

    @staticmethod
    def warm(field):
        """Have the driver make the program that evaluates `field` beside this thread: it is about to be
        asked. Needs the GL context."""
        from freecad.fields.core.sdf.glsl_compiler import GlslContext
        ctx = GlslContext(prefix="gpu_eval")
        src = GpuFieldEvaluator._point_shader(field.to_glsl(ctx, "p"), ctx)
        key, begun = hash(src), GpuFieldEvaluator._begun
        if key in GpuFieldEvaluator._program_cache or key in begun:
            return
        while len(begun) >= 4:
            begun.pop(next(iter(begun))).destroy()
        begun[key] = GLProgram()
        begun[key].begin_compute(src)

    @staticmethod
    def _program_for(shader_src):
        """The compiled program for `shader_src`: from the cache, else compiled and cached.

        Least recently used first out: past _PROGRAM_CACHE_MAX the oldest is dropped and
        destroyed. Evaluators call this on every evaluate rather than keeping a program
        between calls, so a destroyed program is never dispatched. A compile
        that raises caches nothing.
        """
        cache = GpuFieldEvaluator._program_cache
        key = hash(shader_src)
        prog = cache.pop(key, None)
        if prog is None and key in GpuFieldEvaluator._begun:
            prog = GpuFieldEvaluator._begun.pop(key)
            prog.finish_compute()
        if prog is None:
            prog = GLProgram()
            prog.compile_compute(shader_src)
        cache[key] = prog
        while len(cache) > GpuFieldEvaluator._PROGRAM_CACHE_MAX:
            old = cache.pop(next(iter(cache)))
            try:
                old.destroy()
            except Exception as e:
                fld_logger.warn(f"GpuFieldEvaluator: evicted program not destroyed: {e}")
        return prog

    @staticmethod
    def _set_texture_filtering(target, glTexParameteri, is_3d=False):
        # Call this as GpuFieldEvaluator._set_texture_filtering(...), never self._....
        # _bind_textures/_bind_textures3d are deliberately callable unbound --
        # volume_bake._FieldResources invokes them as GpuFieldEvaluator._bind_textures(None, ...)
        # with no evaluator instance -- so any `self.` inside them raises AttributeError.
        glTexParameteri(target, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
        glTexParameteri(target, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
        glTexParameteri(target, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE)
        glTexParameteri(target, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)
        if is_3d:
            glTexParameteri(target, GL_TEXTURE_WRAP_R, GL_CLAMP_TO_EDGE)

    def _bind_textures(self, program, ctx, base_unit=1):
        """Upload and bind sampler2D textures to GL texture units starting at base_unit.

        Raises RuntimeError, leaving no texture behind, when the GPU refuses one: an
        empty texture would evaluate as silently wrong geometry.

        An image that cannot be loaded leaves its unit empty, so the surface evaluates
        flat (as the CPU side does); its path is put in `ctx.missing_images`, which each
        call sets afresh, and logged once until the image loads again.
        """
        missing = []
        if ctx is not None:
            ctx.missing_images = missing
        sampler2d_names = getattr(ctx, "sampler2d_names", [])
        if not sampler2d_names:
            return []

        glGenTextures    = _loader.get("glGenTextures", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)], None)
        glBindTexture    = _loader.get("glBindTexture", [ctypes.c_uint, ctypes.c_uint], None)
        glActiveTexture  = _loader.get("glActiveTexture", [ctypes.c_uint], None)
        glTexParameteri  = _loader.get("glTexParameteri", [ctypes.c_uint, ctypes.c_uint, ctypes.c_int], None)

        if not (glGenTextures and glBindTexture and glActiveTexture):
            return []

        tex_ids = []
        data_map = getattr(ctx, "sampler2d_data_map", {})
        path_map = getattr(ctx, "sampler2d_paths", {})

        for idx, sname in enumerate(sampler2d_names):
            unit = base_unit + idx
            grid_z = None
            if sname in data_map:
                grid_z = data_map[sname]
            elif sname in path_map and path_map[sname]:
                path = path_map[sname]
                reason = "missing or unreadable"
                try:
                    from freecad.fields.core.sdf.sdf.heightmap import load_heightmap_grid
                    grid_z = load_heightmap_grid(path)
                except Exception as e:
                    reason = str(e)
                if grid_z is not None:
                    _missing_images.discard(path)
                else:
                    missing.append(path)
                    if path not in _missing_images:
                        _missing_images.add(path)
                        fld_logger.error(
                            f"Heightmap image '{path}' can't be loaded ({reason}); "
                            f"the surface is drawn flat.")

            if grid_z is None:
                # Whatever was left on this unit would be sampled in the image's place.
                glActiveTexture(GL_TEXTURE0 + unit)
                glBindTexture(GL_TEXTURE_2D, 0)
                glActiveTexture(GL_TEXTURE0)
                if program is not None:
                    program.set_1i(sname, unit)
                continue

            data = np.ascontiguousarray(grid_z, dtype=np.float32)

            tex = ctypes.c_uint(0)
            glGenTextures(1, ctypes.byref(tex))
            tex_id = tex.value

            glActiveTexture(GL_TEXTURE0 + unit)
            glBindTexture(GL_TEXTURE_2D, tex_id)
            if not upload_r32f(_loader, tex_id, data,
                               None if sname in data_map else path_map[sname]):
                glActiveTexture(GL_TEXTURE0)
                GpuFieldEvaluator._unbind_textures(None, tex_ids, base_unit)
                h, w = data.shape
                raise RuntimeError(f"the GPU refused the {w} x {h} heightmap for {sname}")
            tex_ids.append(tex_id)
            GpuFieldEvaluator._set_texture_filtering(GL_TEXTURE_2D, glTexParameteri, is_3d=False)

            if program is not None:
                program.set_1i(sname, unit)

        return tex_ids

    def _unbind_textures(self, tex_ids, base_unit=1):
        if not tex_ids:
            return
        glDeleteTextures = _loader.get("glDeleteTextures", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)], None)
        glBindTexture    = _loader.get("glBindTexture", [ctypes.c_uint, ctypes.c_uint], None)
        glActiveTexture  = _loader.get("glActiveTexture", [ctypes.c_uint], None)

        for idx, tex_id in enumerate(tex_ids):
            unit = base_unit + idx
            if glActiveTexture:
                glActiveTexture(GL_TEXTURE0 + unit)
            if glBindTexture:
                glBindTexture(GL_TEXTURE_2D, 0)
            if glDeleteTextures and tex_id:
                arr = (ctypes.c_uint * 1)(tex_id)
                glDeleteTextures(1, arr)

        if glActiveTexture:
            glActiveTexture(GL_TEXTURE0)

    # 3D texture cache: (key, sampler_name) -> {"tex_id": int, "key": Any, "uniforms": dict}
    _tex3d_cache = {}
    _TEX3D_CACHE_MAX = 8

    @staticmethod
    def _evict_tex3d(keep, slot=None):
        """Delete cached 3D textures and their cache entries, never one keyed in `keep`.

        With `slot` (a provider's `(field_uid, sampler)`), every entry of that slot goes: the
        provider has just uploaded a newer version. Without it, the least recently used go
        until the cache is back to _TEX3D_CACHE_MAX.
        """
        cache = GpuFieldEvaluator._tex3d_cache
        if slot is not None:
            doomed = [k for k, e in cache.items() if e.get("slot") == slot and k not in keep]
        else:
            excess = len(cache) - GpuFieldEvaluator._TEX3D_CACHE_MAX
            doomed = [k for k in cache if k not in keep][:max(0, excess)]
        if not doomed:
            return
        glDeleteTextures = _loader.get("glDeleteTextures",
            [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)], None)
        for k in doomed:
            entry = cache.pop(k)
            if glDeleteTextures and entry.get("tex_id"):
                glDeleteTextures(1, (ctypes.c_uint * 1)(entry["tex_id"]))

    def _bind_textures3d(self, program, ctx, base_unit=1):
        """Upload and bind sampler3D textures to GL texture units starting at base_unit."""
        sampler3d_names = getattr(ctx, "sampler3d_names", [])
        if not sampler3d_names:
            return []

        glGenTextures    = _loader.get("glGenTextures", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)], None)
        glBindTexture    = _loader.get("glBindTexture", [ctypes.c_uint, ctypes.c_uint], None)
        glActiveTexture  = _loader.get("glActiveTexture", [ctypes.c_uint], None)
        glTexImage3D     = _loader.get("glTexImage3D",
            [ctypes.c_uint, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
             ctypes.c_int, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p], None)
        glTexParameteri  = _loader.get("glTexParameteri", [ctypes.c_uint, ctypes.c_uint, ctypes.c_int], None)

        if not (glGenTextures and glBindTexture and glActiveTexture and glTexImage3D):
            return []

        bound_units = []
        providers = getattr(ctx, "sampler3d_providers", {})
        uni_maps = getattr(ctx, "sampler3d_uniforms", {})
        in_use = set()

        for idx, sname in enumerate(sampler3d_names):
            unit = base_unit + idx
            provider = providers.get(sname)
            if provider is None:
                continue

            try:
                key = provider.texture3d_key()
            except Exception as e:
                fld_logger.error(f"GpuFieldEvaluator: {sname} key failed: {e}")
                continue
            if key is None:
                continue

            cache_key = (key, sname)
            in_use.add(cache_key)
            entry = GpuFieldEvaluator._tex3d_cache.pop(cache_key, None)

            if entry is not None:
                GpuFieldEvaluator._tex3d_cache[cache_key] = entry   # now most recently used
                tex_id = entry["tex_id"]
                tdata_uniforms = entry.get("uniforms", {})
            else:
                try:
                    tdata = provider.texture3d_data()
                except Exception as e:
                    fld_logger.error(f"GpuFieldEvaluator: {sname} provider failed: {e}")
                    continue
                if not tdata:
                    continue

                nx, ny, nz = tdata["nx"], tdata["ny"], tdata["nz"]
                fmt = tdata.get("fmt", "r32f")
                raw_bytes = tdata["bytes"]

                if fmt == "r16f":
                    int_fmt, gl_fmt, gl_type = GL_R16F, GL_RED, GL_HALF_FLOAT
                elif fmt == "rgba32f":
                    int_fmt, gl_fmt, gl_type = GL_RGBA32F, GL_RGBA, GL_FLOAT
                elif fmt == "r32f":
                    int_fmt, gl_fmt, gl_type = GL_R32F, GL_RED, GL_FLOAT
                else:
                    int_fmt, gl_fmt, gl_type = GL_RGBA, GL_RGBA, GL_UNSIGNED_BYTE

                data_arr = (ctypes.c_ubyte * len(raw_bytes)).from_buffer_copy(raw_bytes)
                data_ptr = ctypes.cast(data_arr, ctypes.c_void_p)

                tex = ctypes.c_uint(0)
                glGenTextures(1, ctypes.byref(tex))
                tex_id = tex.value

                # In its own unit: the one before is still bound in the last one.
                glActiveTexture(GL_TEXTURE0 + unit)
                glBindTexture(GL_TEXTURE_3D, tex_id)
                # Rows follow each other without gaps. GL takes them to begin at multiples of 4 bytes,
                # which skews a half float grid of an odd width.
                align = _loader.get("glPixelStorei", [ctypes.c_uint, ctypes.c_int], None)
                align(GL_UNPACK_ALIGNMENT, 1)
                glTexImage3D(GL_TEXTURE_3D, 0, int_fmt, nx, ny, nz, 0, gl_fmt, gl_type, data_ptr)
                align(GL_UNPACK_ALIGNMENT, 4)
                GpuFieldEvaluator._set_texture_filtering(GL_TEXTURE_3D, glTexParameteri, is_3d=True)

                tdata_uniforms = tdata.get("uniforms", {})
                uid = getattr(provider, "field_uid", None)
                slot = (uid, sname) if uid is not None else None
                entry = {"tex_id": tex_id, "key": key, "uniforms": tdata_uniforms, "slot": slot}
                if slot is not None:
                    GpuFieldEvaluator._evict_tex3d(in_use, slot=slot)
                GpuFieldEvaluator._tex3d_cache[cache_key] = entry

            glActiveTexture(GL_TEXTURE0 + unit)
            glBindTexture(GL_TEXTURE_3D, tex_id)
            bound_units.append(unit)

            if program is not None:
                uni_map = uni_maps.get(sname, {})
                for suffix, (utype, val) in tdata_uniforms.items():
                    uname = uni_map.get(suffix)
                    if uname is None:
                        fld_logger.error(
                            f"GpuFieldEvaluator: {sname} supplied uniform '{suffix}' that its "
                            f"to_glsl never registered with ctx.sampler3d_uniform()")
                        continue
                    program.set_uniform(uname, utype, val)
                program.set_1i(sname, unit)

        GpuFieldEvaluator._evict_tex3d(in_use)
        return bound_units

    def _unbind_textures3d(self, bound_units, base_unit=1):
        if not bound_units:
            return
        glBindTexture    = _loader.get("glBindTexture", [ctypes.c_uint, ctypes.c_uint], None)
        glActiveTexture  = _loader.get("glActiveTexture", [ctypes.c_uint], None)

        for unit in bound_units:
            if glActiveTexture:
                glActiveTexture(GL_TEXTURE0 + unit)
            if glBindTexture:
                glBindTexture(GL_TEXTURE_3D, 0)

        if glActiveTexture:
            glActiveTexture(GL_TEXTURE0)

    def __init__(self, field):
        # Weak: field_eval caches evaluators in a WeakKeyDictionary keyed by the field,
        # and a strong back-reference would keep every evaluated field alive.
        self._field_ref = weakref.ref(field)
        self.program = None
        self._source = None
        self._build_shader(field)

    @property
    def field(self):
        """The evaluated field, or None once it has been collected."""
        return self._field_ref()

    def _generate_source(self, field=None):
        """Regenerate shader source + ctx from the field's current state.
        Fields may bake topology into the source (e.g. SdfCageField), so
        the source can change between evaluate() calls on the same field."""
        from freecad.fields.core.sdf.glsl_compiler import GlslContext

        field = field if field is not None else self.field
        if field is None:
            raise RuntimeError("GpuFieldEvaluator: the field was collected")
        ctx = GlslContext(prefix="gpu_eval")
        expr = field.to_glsl(ctx, "p")
        return GpuFieldEvaluator._point_shader(expr, ctx), ctx

    @staticmethod
    def _point_shader(expr, ctx):
        """The shader that evaluates `expr`. It reads the voxel grids in full precision: a texture's own
        filter has 8 bit weights, whose steps make a slope taken over 0.01 mm worthless."""
        from freecad.fields.core.sdf.glsl_compiler import build_compute_shader
        from freecad.fields.core.sdf.sdf.voxel_field import FINE_HELPER
        src = build_compute_shader(expr, ctx, mode="point")
        return src.replace("//FINE_ON", "fld_fine = true;" if FINE_HELPER in ctx._custom_helpers else "")

    def _build_shader(self, field):
        shader_src, ctx = self._generate_source(field)
        self.program = GpuFieldEvaluator._program_for(shader_src)
        self._source = shader_src

    def freeze(self):
        """Take the field's source and uniforms now and use them for every later `evaluate`. For a
        search that asks many small batches of a field nobody edits meanwhile: writing the
        source again costs more than such a batch."""
        self._frozen = self._generate_source()
        return self

    def evaluate(self, points_np) -> np.ndarray:
        N = len(points_np)
        if N == 0:
            return np.zeros(0, dtype=np.float32)

        # Refresh uniform values (and the program itself if the field's
        # generated source changed, e.g. a cage topology edit)
        shader_src, temp_ctx = getattr(self, "_frozen", None) or self._generate_source()
        self.program = GpuFieldEvaluator._program_for(shader_src)
        self._source = shader_src

        self.program.use()
        self.program.set_uniforms_from_ctx(temp_ctx.uniforms)
        sampler2d_names = getattr(temp_ctx, "sampler2d_names", [])
        base_3d = 1 + len(sampler2d_names)
        tex2d_ids, tex3d_ids = [], []

        ssbo_names = getattr(temp_ctx, "ssbo_names", [])
        K = len(ssbo_names)
        buf_ids = (ctypes.c_uint * (2 + K))()     # zeros: deleting them is a no-op
        out_data = np.zeros(N, dtype=np.float32)
        try:
            tex2d_ids = self._bind_textures(self.program, temp_ctx, base_unit=1)
            tex3d_ids = self._bind_textures3d(self.program, temp_ctx, base_unit=base_3d)

            self.program.set_1i("u_num_points", N)
            self.program.set_1i("u_cage_quad_iters", 10)
            self.program.set_1i("u_cage_tri_iters", 10)

            # Pad to vec4. Row after row in memory, whatever order the points come in (np.argwhere's
            # are column after column): the buffer is a copy of the memory.
            points_padded = np.ones((N, 4), dtype=np.float32)
            points_padded[:, :3] = points_np

            glGenBuffers(2 + K, buf_ids)
            ssbo_in = buf_ids[0]
            ssbo_out = buf_ids[1]

            glBindBuffer(GL_SHADER_STORAGE_BUFFER, ssbo_in)
            glBufferData(GL_SHADER_STORAGE_BUFFER, points_padded.nbytes, points_padded.ctypes.data, GL_DYNAMIC_DRAW)
            glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 0, ssbo_in)

            glBindBuffer(GL_SHADER_STORAGE_BUFFER, ssbo_out)
            glBufferData(GL_SHADER_STORAGE_BUFFER, out_data.nbytes, None, GL_DYNAMIC_READ)
            glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 1, ssbo_out)

            # Bind SSBOs
            for idx, sname in enumerate(ssbo_names):
                field = temp_ctx.ssbo_fields.get(sname)
                if field:
                    # A field that packs its own buffers says so once, through this hook.
                    packer = getattr(field, "ssbo_packer", None)
                    if packer is None:
                        fld_logger.warn(
                            f"GpuFieldEvaluator: {sname} was registered with ctx.ssbo() by "
                            f"{type(field).__name__}, which has no ssbo_packer(); "
                            f"the buffer will be left unbound.")
                        continue
                    packed_data = packer(sname)
                    buf_id = buf_ids[2 + idx]
                    glBindBuffer(GL_SHADER_STORAGE_BUFFER, buf_id)
                    glBufferData(GL_SHADER_STORAGE_BUFFER, packed_data.nbytes, packed_data.ctypes.data, GL_DYNAMIC_DRAW)
                    glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 4 + idx, buf_id)

            group_size = 256
            num_groups = (N + group_size - 1) // group_size
            self.program.dispatch_compute(num_groups, 1, 1)

            from freecad.fields.core.gl.gl_program import memory_barrier
            memory_barrier(GL_BUFFER_UPDATE_BARRIER_BIT)

            glBindBuffer(GL_SHADER_STORAGE_BUFFER, ssbo_out)
            glGetBufferSubData(GL_SHADER_STORAGE_BUFFER, 0, out_data.nbytes, out_data.ctypes.data)
        finally:
            glDeleteBuffers(2 + K, buf_ids)
            self._unbind_textures(tex2d_ids, base_unit=1)
            self._unbind_textures3d(tex3d_ids, base_unit=base_3d)
        return out_data

    @staticmethod
    def is_available() -> bool:
        if not has_active_context():
            return False
        from freecad.fields.core.gl.gl_compute import check_compute_support
        return check_compute_support()

