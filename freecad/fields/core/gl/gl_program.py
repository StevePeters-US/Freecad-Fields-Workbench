# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core/gl/gl_program.py

Thin ctypes wrapper for OpenGL shader programs.
Reuses the GLFunctionLoader from gl_texture3d.py.
"""
import ctypes
import re

import numpy as np

from freecad.fields.core.gl.gl_texture3d import _loader
from freecad.fields.core import fld_logger

GL_SHADER_STORAGE_BUFFER = 0x90D2

GL_VERTEX_SHADER   = 0x8B31
GL_FRAGMENT_SHADER = 0x8B30
GL_COMPUTE_SHADER  = 0x91B9
GL_COMPILE_STATUS  = 0x8B81
GL_LINK_STATUS     = 0x8B82
GL_INFO_LOG_LENGTH = 0x8B84
GL_COMPLETION_STATUS = 0x91B1

#: False = `GLProgram.ready` lets its caller wait for the compiler, so that the first frame shows
#: everything. The live tests set it, which read the frame they draw.
background_compiles = True

# Image / compute constants not shared with another gl_*.py module
GL_WRITE_ONLY = 0x88B9
GL_SHADER_IMAGE_ACCESS_BARRIER_BIT = 0x00000020
GL_TEXTURE_FETCH_BARRIER_BIT       = 0x00000008


def _compiler_threads(count):
    """Have the driver compile what is started from here on in `count` threads of its own; 0 = in
    this one. False when it can't. NVIDIA's can, but doesn't until it is asked to, and then hands
    even a small shader back only after 0.2 s, against 5 ms."""
    from PySide import QtGui
    gl = QtGui.QOpenGLContext.currentContext()
    for kind in ("KHR", "ARB"):
        if gl is not None and gl.hasExtension(f"GL_{kind}_parallel_shader_compile".encode()):
            try:
                _loader.get(f"glMaxShaderCompilerThreads{kind}", [ctypes.c_uint], None)(count)
            except RuntimeError as e:
                fld_logger.render_debug(f"no {kind} compiler threads: {e}")
                continue
            return True
    return False


def _compile_shader_stage(shader_type, src, error_label="Shader", check=True):
    """Compile one shader stage; raises RuntimeError with the GL info log on failure.
    `check=False` returns without waiting for the compiler: call `_check_shader_stage` later.

    Shared by `GLProgram.compile()` (vertex+fragment) and `.begin_compute()`.
    `error_label` keeps each caller's own error-message wording ("Shader" vs
    "Compute shader").
    """
    glCreateShader     = _loader.get("glCreateShader",     [ctypes.c_uint], ctypes.c_uint)
    glShaderSource     = _loader.get("glShaderSource",     [ctypes.c_uint, ctypes.c_int,
                            ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(ctypes.c_int)], None)
    glCompileShader    = _loader.get("glCompileShader",    [ctypes.c_uint], None)

    sid = glCreateShader(shader_type)
    src_bytes = src.encode('utf-8')
    src_p = ctypes.c_char_p(src_bytes)
    glShaderSource(sid, 1, ctypes.byref(src_p), None)
    glCompileShader(sid)
    if check:
        _check_shader_stage(sid, error_label)
    return sid


def _check_shader_stage(sid, error_label):
    """Wait for shader `sid` to compile; delete it and raise RuntimeError when it did not."""
    glGetShaderiv      = _loader.get("glGetShaderiv",      [ctypes.c_uint, ctypes.c_uint,
                            ctypes.POINTER(ctypes.c_int)], None)
    glGetShaderInfoLog = _loader.get("glGetShaderInfoLog", [ctypes.c_uint, ctypes.c_int,
                            ctypes.POINTER(ctypes.c_int), ctypes.c_char_p], None)
    glDeleteShader     = _loader.get("glDeleteShader",     [ctypes.c_uint], None)
    status = ctypes.c_int(0)
    glGetShaderiv(sid, GL_COMPILE_STATUS, ctypes.byref(status))
    if not status.value:
        buf_len = ctypes.c_int(0)
        glGetShaderiv(sid, GL_INFO_LOG_LENGTH, ctypes.byref(buf_len))
        buf = ctypes.create_string_buffer(max(buf_len.value, 256))
        glGetShaderInfoLog(sid, buf_len.value, None, buf)
        glDeleteShader(sid)
        raise RuntimeError(f"{error_label} compile error:\n{buf.value.decode(errors='replace')}")


#: vec4s a uniform takes, per type that can move into the pool, and how the shader reads it there.
_POOLED = {"float": (1, "u_pool[{0}].x"), "vec2": (1, "u_pool[{0}].xy"), "vec3": (1, "u_pool[{0}].xyz"),
           "int": (1, "floatBitsToInt(u_pool[{0}].x)"), "uint": (1, "floatBitsToUint(u_pool[{0}].x)"),
           "mat3": (3, "mat3(u_pool[{0}].xyz, u_pool[{1}].xyz, u_pool[{2}].xyz)"),
           "mat4": (4, "mat4(u_pool[{0}], u_pool[{1}], u_pool[{2}], u_pool[{3}])")}
_UNIFORM_LINE = re.compile(r"^uniform[ \t]+(%s)[ \t]+(\w+)[ \t]*;[^\n]*$" % "|".join(_POOLED), re.M)
#: More vec4s of uniforms than this go into a buffer: a compute shader has room for 512 on NVIDIA,
#: and one that needs more does not link, so a shape of many pieces was not drawn at all.
POOL_ABOVE = 380
POOL_BINDING = 15


def pool_uniforms(src):
    """(source, {uniform name: its first vec4}, vec4s): `src` with its plain uniforms read from a
    storage buffer; unchanged, {} and 0 when they fit."""
    found = _UNIFORM_LINE.findall(src)
    if sum(_POOLED[t][0] for t, _n in found) <= POOL_ABOVE:
        return src, {}, 0
    where, size = {}, 0
    for gtype, name in found:
        where[name] = size
        size += _POOLED[gtype][0]
    head = f"layout(std430, binding = {POOL_BINDING}) readonly buffer UniformPool {{ vec4 u_pool[]; }};\n"
    first = iter([head])

    def macro(m):
        at = where[m.group(2)]
        return next(first, "") + f"#define {m.group(2)} {_POOLED[m.group(1)][1].format(*range(at, at + 4))}"
    return _UNIFORM_LINE.sub(macro, src), where, size


class GLProgram:
    """Manages a compiled GLSL vertex+fragment shader program."""

    _beside = set()             # of all programs: those the driver compiles beside this thread
    _pool_at = {}               # uniforms that are in the pool (`pool_uniforms`)
    _pool = None                # (vec4s, 4) float32: their values
    _pool_buf = 0
    _pool_dirty = False

    def __init__(self):
        self._prog_id = 0
        self._begun = None      # (program, shader) of a compute program that may still compile
        self._threads = False   # the driver compiles that beside this thread
        self._job = None        # or the CompileJob (`shader_thread`) that does
        self._locs = {}         # (program id, uniform name) -> its location

    def _pooled(self, name, values, dtype=np.float32, per_vec=4):
        """Put `values` in the pool and return True when uniform `name` is there; `per_vec` of
        them to a vec4."""
        at = self._pool_at.get(name)
        if at is None:
            return False
        v = np.asarray(values, dtype=dtype).reshape((-1, min(per_vec, np.size(values))))
        self._pool[at:at + len(v), :v.shape[1]] = v.view(np.float32)
        self._pool_dirty = True
        return True

    def _bind_pool(self):
        """Upload the pool when a value changed, and bind it for the dispatch."""
        if self._pool is None:
            return
        bind = _loader.get("glBindBuffer", [ctypes.c_uint, ctypes.c_uint], None)
        if not self._pool_buf:
            ids = (ctypes.c_uint * 1)()
            _loader.get("glGenBuffers", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)], None)(1, ids)
            self._pool_buf = ids[0]
        if self._pool_dirty:
            bind(GL_SHADER_STORAGE_BUFFER, self._pool_buf)
            _loader.get("glBufferData", [ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint], None)(
                GL_SHADER_STORAGE_BUFFER, self._pool.nbytes, self._pool.ctypes.data, 0x88E8)    # GL_DYNAMIC_DRAW
            bind(GL_SHADER_STORAGE_BUFFER, 0)
            self._pool_dirty = False
        _loader.get("glBindBufferBase", [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint], None)(
            GL_SHADER_STORAGE_BUFFER, POOL_BINDING, self._pool_buf)

    def compile(self, vert_src: str, frag_src: str):
        """Compile and link shaders. Must be called inside an active GL context."""
        glCreateProgram    = _loader.get("glCreateProgram",    [], ctypes.c_uint)
        glAttachShader     = _loader.get("glAttachShader",     [ctypes.c_uint, ctypes.c_uint], None)
        glLinkProgram      = _loader.get("glLinkProgram",      [ctypes.c_uint], None)
        glGetProgramiv     = _loader.get("glGetProgramiv",     [ctypes.c_uint, ctypes.c_uint,
                                ctypes.POINTER(ctypes.c_int)], None)
        glGetProgramInfoLog = _loader.get("glGetProgramInfoLog", [ctypes.c_uint, ctypes.c_int,
                                ctypes.POINTER(ctypes.c_int), ctypes.c_char_p], None)
        glDeleteShader     = _loader.get("glDeleteShader",     [ctypes.c_uint], None)
        glDeleteProgram    = _loader.get("glDeleteProgram",    [ctypes.c_uint], None)

        if self._prog_id:
            self.destroy()

        vsid = _compile_shader_stage(GL_VERTEX_SHADER,   vert_src)
        try:
            fsid = _compile_shader_stage(GL_FRAGMENT_SHADER, frag_src)
        except Exception:
            glDeleteShader(vsid)
            raise
        prog = glCreateProgram()
        try:
            glAttachShader(prog, vsid)
            glAttachShader(prog, fsid)
            glLinkProgram(prog)

            status = ctypes.c_int(0)
            glGetProgramiv(prog, GL_LINK_STATUS, ctypes.byref(status))
            if not status.value:
                buf_len = ctypes.c_int(0)
                glGetProgramiv(prog, GL_INFO_LOG_LENGTH, ctypes.byref(buf_len))
                buf = ctypes.create_string_buffer(max(buf_len.value, 256))
                glGetProgramInfoLog(prog, buf_len.value, None, buf)
                glDeleteProgram(prog)
                raise RuntimeError(f"Program link error:\n{buf.value.decode(errors='replace')}")
        finally:
            glDeleteShader(vsid)
            glDeleteShader(fsid)
        self._prog_id = prog

    def use(self):
        glUseProgram = _loader.get("glUseProgram", [ctypes.c_uint], None)
        glUseProgram(self._prog_id)

    def _loc(self, name: str) -> int:
        held = self._locs.get((self._prog_id, name))
        if held is None:
            glGetUniformLocation = _loader.get("glGetUniformLocation",
                [ctypes.c_uint, ctypes.c_char_p], ctypes.c_int)
            held = self._locs[(self._prog_id, name)] = glGetUniformLocation(
                self._prog_id, name.encode('utf-8'))
        return held

    def set_1i(self, name: str, v: int):
        if self._pooled(name, [int(v)], np.int32):
            return
        f = _loader.get("glUniform1i", [ctypes.c_int, ctypes.c_int], None)
        f(self._loc(name), int(v))

    def set_1ui(self, name: str, v: int):
        if self._pooled(name, [int(v)], np.uint32):
            return
        f = _loader.get("glUniform1ui", [ctypes.c_int, ctypes.c_uint], None)
        f(self._loc(name), int(v))

    def set_1f(self, name: str, v: float):
        if self._pooled(name, [float(v)]):
            return
        f = _loader.get("glUniform1f", [ctypes.c_int, ctypes.c_float], None)
        f(self._loc(name), float(v))

    def set_2f(self, name: str, x: float, y: float):
        if self._pooled(name, [float(x), float(y)]):
            return
        f = _loader.get("glUniform2f", [ctypes.c_int, ctypes.c_float, ctypes.c_float], None)
        f(self._loc(name), float(x), float(y))

    def set_3f(self, name: str, x: float, y: float, z: float):
        if self._pooled(name, [float(x), float(y), float(z)]):
            return
        f = _loader.get("glUniform3f",
            [ctypes.c_int, ctypes.c_float, ctypes.c_float, ctypes.c_float], None)
        f(self._loc(name), float(x), float(y), float(z))

    def set_3fv(self, name: str, count: int, flat_list):
        """Set a vec3 array. flat_list is [x0,y0,z0, x1,y1,z1, ...] (count*3 floats)."""
        f = _loader.get("glUniform3fv",
            [ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_float)], None)
        arr = (ctypes.c_float * len(flat_list))(*flat_list)
        f(self._loc(name), count, arr)

    def set_2i(self, name: str, x: int, y: int):
        f = _loader.get("glUniform2i", [ctypes.c_int, ctypes.c_int, ctypes.c_int], None)
        f(self._loc(name), int(x), int(y))

    def set_mat4(self, name: str, mat16):
        """Set a mat4 from a flat 16-float column-major sequence."""
        if self._pooled(name, list(mat16)):
            return
        f = _loader.get("glUniformMatrix4fv",
            [ctypes.c_int, ctypes.c_int, ctypes.c_bool,
             ctypes.POINTER(ctypes.c_float)], None)
        arr = (ctypes.c_float * 16)(*mat16)
        f(self._loc(name), 1, False, arr)

    def set_mat3(self, name: str, mat9):
        """Set a mat3 from a flat 9-float column-major sequence."""
        if self._pooled(name, list(mat9), per_vec=3):
            return
        f = _loader.get("glUniformMatrix3fv",
            [ctypes.c_int, ctypes.c_int, ctypes.c_bool,
             ctypes.POINTER(ctypes.c_float)], None)
        arr = (ctypes.c_float * 9)(*mat9)
        f(self._loc(name), 1, False, arr)

    def set_int(self, name: str, v: int):
        self.set_1i(name, v)

    def set_1fv(self, name: str, count: int, float_list):
        """Set a float array. float_list is [v0, v1, ...] (count floats)."""
        f = _loader.get("glUniform1fv",
            [ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_float)], None)
        arr = (ctypes.c_float * len(float_list))(*float_list)
        f(self._loc(name), count, arr)

    def set_3iv(self, name: str, count: int, flat_list):
        """Set an ivec3 array. flat_list is [x0,y0,z0, x1,y1,z1, ...] (count*3 ints)."""
        f = _loader.get("glUniform3iv",
            [ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int)], None)
        arr = (ctypes.c_int * len(flat_list))(*[int(v) for v in flat_list])
        f(self._loc(name), count, arr)

    def set_uniform(self, name: str, glsl_type: str, value):
        """Set a single uniform by name, glsl_type, and value."""
        if glsl_type == "float":
            self.set_1f(name, value)
        elif glsl_type == "vec2":
            self.set_2f(name, value[0], value[1])
        elif glsl_type == "vec3":
            self.set_3f(name, value[0], value[1], value[2])
        elif glsl_type == "mat4":
            if isinstance(value[0], list):
                flat = [0.0] * 16
                for r in range(4):
                    for c in range(4):
                        flat[c * 4 + r] = value[r][c]
                self.set_mat4(name, flat)
            else:
                self.set_mat4(name, value)
        elif glsl_type == "mat3":
            if isinstance(value[0], (list, tuple)):
                flat = [0.0] * 9
                for r in range(3):
                    for c in range(3):
                        flat[c * 3 + r] = value[r][c]
                self.set_mat3(name, flat)
            else:
                self.set_mat3(name, value)
        elif glsl_type == "int":
            self.set_int(name, value)
        elif glsl_type == "uint":
            self.set_1ui(name, value)
        elif glsl_type.startswith("vec3["):
            self.set_3fv(name, len(value) // 3, value)
        elif glsl_type.startswith("ivec3["):
            self.set_3iv(name, len(value) // 3, value)
        elif glsl_type.startswith("float["):
            self.set_1fv(name, len(value), value)
        else:
            fld_logger.error(
                f"GLProgram.set_uniform: no setter for GLSL type {glsl_type!r} "
                f"(uniform {name!r}); the uniform keeps its previous value.")

    def set_uniforms_from_ctx(self, ctx_uniforms):
        """Set all uniforms from a GlslContext.uniforms list."""
        for name, glsl_type, value in ctx_uniforms:
            self.set_uniform(name, glsl_type, value)

    def compile_compute(self, src: str):
        """Compile and link a compute-only shader program. Requires GL 4.3+."""
        self.begin_compute(src, beside=False)
        self.finish_compute()

    def begin_compute(self, src: str, beside=True):
        """Start `compile_compute` without waiting for it, where the driver can compile `beside`
        this thread: a long shader takes it many seconds. Ask `ready` from time to time, then
        `finish_compute`."""
        glCreateProgram     = _loader.get("glCreateProgram",     [], ctypes.c_uint)
        glAttachShader      = _loader.get("glAttachShader",      [ctypes.c_uint, ctypes.c_uint], None)
        glLinkProgram       = _loader.get("glLinkProgram",       [ctypes.c_uint], None)

        if self._prog_id or self._begun or self._job:
            self.destroy()

        src, self._pool_at, size = pool_uniforms(src)
        self._pool = np.zeros((size, 4), dtype=np.float32) if size else None
        self._pool_dirty = bool(size)
        self._threads = False
        if beside and background_compiles:
            from freecad.fields.core.gl import shader_thread
            if shader_thread.wanted():
                self._job = shader_thread.start(
                    lambda: _compile_shader_stage(GL_COMPUTE_SHADER, src, check=False))
                if self._job is not None:
                    return
        # Setting the number waits for what is compiling: only when nothing is.
        self._threads = beside and (bool(GLProgram._beside) or _compiler_threads(4))
        sid = _compile_shader_stage(GL_COMPUTE_SHADER, src, check=False)
        prog = glCreateProgram()
        glAttachShader(prog, sid)
        glLinkProgram(prog)
        self._begun = (prog, sid)
        if self._threads:
            GLProgram._beside.add(prog)

    def _take_begun(self):
        """(program, shader) `begin_compute` started, no longer counted as compiling."""
        if self._job is not None:
            job, self._job = self._job, None
            job.wait()
            if job.made is None:
                raise RuntimeError(f"Compute shader: {job.error}")
            return job.made
        begun, self._begun = self._begun, None
        if self._threads:
            GLProgram._beside.discard(begun[0])
            if not GLProgram._beside:
                _compiler_threads(0)
        return begun

    def ready(self):
        """True when `finish_compute` won't have to wait, or when there is no telling."""
        if self._job is not None:
            return self._job.isFinished() or not background_compiles
        if self._begun is None or not (self._threads and background_compiles):
            return True
        done = ctypes.c_int(1)
        _loader.get("glGetProgramiv", [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_int)], None)(
            self._begun[0], GL_COMPLETION_STATUS, ctypes.byref(done))
        return bool(done.value)

    def finish_compute(self):
        """Wait for the program `begin_compute` started; RuntimeError when it is not valid."""
        glGetProgramiv      = _loader.get("glGetProgramiv",      [ctypes.c_uint, ctypes.c_uint,
                                ctypes.POINTER(ctypes.c_int)], None)
        glGetProgramInfoLog = _loader.get("glGetProgramInfoLog", [ctypes.c_uint, ctypes.c_int,
                                ctypes.POINTER(ctypes.c_int), ctypes.c_char_p], None)
        glDeleteShader      = _loader.get("glDeleteShader",      [ctypes.c_uint], None)
        glDeleteProgram     = _loader.get("glDeleteProgram",     [ctypes.c_uint], None)
        prog, sid = self._take_begun()
        try:
            _check_shader_stage(sid, "Compute shader")
        except RuntimeError:
            glDeleteProgram(prog)
            raise
        try:
            status = ctypes.c_int(0)
            glGetProgramiv(prog, GL_LINK_STATUS, ctypes.byref(status))
            if not status.value:
                buf_len = ctypes.c_int(0)
                glGetProgramiv(prog, GL_INFO_LOG_LENGTH, ctypes.byref(buf_len))
                buf = ctypes.create_string_buffer(max(buf_len.value, 256))
                glGetProgramInfoLog(prog, buf_len.value, None, buf)
                glDeleteProgram(prog)
                raise RuntimeError(f"Compute program link error:\n{buf.value.decode(errors='replace')}")
        finally:
            glDeleteShader(sid)
        self._prog_id = prog

    def dispatch_compute(self, nx: int, ny: int, nz: int = 1):
        """Dispatch this compute program. Must call use() first."""
        self._bind_pool()
        glDispatchCompute = _loader.get("glDispatchCompute",
            [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint], None)
        glDispatchCompute(nx, ny, nz)

    def draw_fullscreen_quad(self):
        """Draw a CCW triangle strip covering NDC [-1,1]×[-1,1]."""
        glBegin   = _loader.get("glBegin",    [ctypes.c_uint], None)
        glEnd     = _loader.get("glEnd",      [], None)
        glVertex2f = _loader.get("glVertex2f", [ctypes.c_float, ctypes.c_float], None)
        glBegin(0x0005)      # GL_TRIANGLE_STRIP
        glVertex2f(-1.0, -1.0)
        glVertex2f( 1.0, -1.0)
        glVertex2f(-1.0,  1.0)
        glVertex2f( 1.0,  1.0)
        glEnd()

    def destroy(self):
        if self._job is not None:
            self._job.drop()
            self._job = None
        if self._begun:
            prog, sid = self._take_begun()
            _loader.get("glDeleteShader", [ctypes.c_uint], None)(sid)
            _loader.get("glDeleteProgram", [ctypes.c_uint], None)(prog)
        if self._prog_id:
            f = _loader.get("glDeleteProgram", [ctypes.c_uint], None)
            f(self._prog_id)
            self._prog_id = 0
            self._locs = {}             # the driver may give the number to another program
        if self._pool_buf:
            _loader.get("glDeleteBuffers", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)], None)(
                1, (ctypes.c_uint * 1)(self._pool_buf))
            self._pool_buf = 0


def bind_image_texture(unit: int, tex_id: int, access: int, fmt: int, layered: bool = False):
    """Bind a texture to an image unit for compute shader imageLoad/imageStore.
    Pass tex_id=0 to unbind.

    layered must be True to bind a whole 3D texture as an `image3D` written with
    3D coordinates; with layered=False only the single 2D slice at layer 0 is
    bound (correct for 2D image targets, wrong for a 3D volume bake — every
    coords.z != 0 store would be dropped).
    """
    glBindImageTexture = _loader.get("glBindImageTexture",
        [ctypes.c_uint, ctypes.c_uint, ctypes.c_int, ctypes.c_uint,
         ctypes.c_int, ctypes.c_uint, ctypes.c_uint], None)
    # (unit, texture, level=0, layered, layer=0, access, format)
    glBindImageTexture(unit, tex_id, 0, 1 if layered else 0, 0, access, fmt)


def memory_barrier(bits: int):
    """Insert a GL memory barrier for compute→sampler synchronization."""
    glMemoryBarrier = _loader.get("glMemoryBarrier", [ctypes.c_uint], None)
    glMemoryBarrier(bits)
