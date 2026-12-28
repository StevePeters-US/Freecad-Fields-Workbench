# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.render.material_pictures

Pictures of balls made of Materials, for the material picker: the material's own program
(`material_vm`) in the unlit view's light (`studio_light`), run on the graphics card. So a
picture shows the pattern, the pictures and the bumps the 3D view will.

It has a GL context of its own: a dialog is no moment to borrow the 3D view's.
"""
import ctypes

import numpy as np

from freecad.fields.core import fld_logger
from freecad.fields.core.gl.gl_program import (
    GLProgram, memory_barrier)
from freecad.fields.core.gl.offscreen import OffscreenContext
from freecad.fields.core.render.material_images import MaterialImages
from freecad.fields.core.render.material_vm import MATERIAL_BINDING, MATERIAL_GLSL
from freecad.fields.core.render.studio_light import MATERIALS, STUDIO_GLSL, light_index

#: Radius of the ball in mm: the library's patterns are sized for things about 100 mm large, and
#: a thumbnail shows them best somewhat closer.
RADIUS = 30.0
#: Rays per pixel, each way.
SAMPLES = 2
#: The ball is seen from the front, a little from the right and from above (camera to world).
_VIEW = ((0.906308, -0.144544, 0.397131), (0.422618, 0.309976, -0.851651), (0.0, 0.939693, 0.342020))

_SSBO, _DRAW, _READ, _BUFFER_UPDATE_BARRIER = 0x90D2, 0x88E8, 0x88E9, 0x200

_SOURCE = """#version 430
layout(local_size_x = 8, local_size_y = 8) in;
""" + MATERIAL_GLSL + STUDIO_GLSL + """
layout(std430, binding = 0) writeonly buffer OutBlock { vec4 u_out[]; };
uniform int   u_size;
uniform int   u_rows;       // vec4s of the program, which starts at 0
uniform int   u_light;
uniform float u_specular;
uniform float u_radius;
uniform vec3  u_view0;      // rows of the turn from camera to world
uniform vec3  u_view1;
uniform vec3  u_view2;

void main() {
    ivec2 pixel = ivec2(gl_GlobalInvocationID.xy);
    if (pixel.x >= u_size || pixel.y >= u_size) return;
    vec2 at = (vec2(pixel) + 0.5) / float(u_size) * 2.0 - 1.0;
    at.y = -at.y;
    float r2 = dot(at, at);
    vec4 made = vec4(0.0);
    if (r2 <= 1.0) {
        vec3 n = vec3(at, sqrt(1.0 - r2));
        vec3 w = vec3(dot(u_view0, n), dot(u_view1, n), dot(u_view2, n));
        float px = 2.0 * u_radius / float(u_size);
        int  o = u_rows - MAT_OUT_VECS;
        bool bump = u_mat[o + 1].w >= 0.0 && u_mat[o + 2].z != 0.0;
        float e = max(max(px, 0.02), u_mat[o + 4].x);
        MatLook m;
        vec3 g = vec3(0.0);
        for (int k = 0; k < (bump ? 4 : 1); ++k) {
            vec3 step_ = vec3(k == 1, k == 2, k == 3);
            MatLook q = material_look(0, u_rows, w * u_radius + e * step_, w, 0, px);
            if (k == 0) m = q;
            else g += (q.height - m.height) / e * step_;
        }
        if (bump) {
            g -= w * dot(g, w);
            w = normalize(w - g);
            n = u_view0 * w.x + u_view1 * w.y + u_view2 * w.z;      // back to the camera's axes
        }
        made = vec4(studio_shade(u_light, m.color, m.metallic, m.roughness, u_specular,
                                 m.subsurface, n, vec3(0.0, 0.0, -1.0)) + m.emission, 1.0);
    }
    u_out[pixel.y * u_size + pixel.x] = made;
}
"""


class _Painter:
    """The shader and its buffers in an `OffscreenContext`."""

    def __init__(self):
        self._context = OffscreenContext()
        self._images = MaterialImages()
        with self._context:
            self._prog = GLProgram()
            self._prog.compile_compute(_SOURCE)

    def paint(self, program, size):
        """(size, size, 4) float: linear colour times coverage, and coverage."""
        from freecad.fields.core.gl.gl_texture3d import _loader
        from freecad.fields.core.render.field_meta_ssbo import FieldMetaBuffer
        u, n, p = ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_void_p
        gl = lambda name, *args: _loader.get(name, list(args), None)
        bind, fill = gl("glBindBuffer", u, u), gl("glBufferData", u, n, p, u)
        base, delete = gl("glBindBufferBase", u, u, u), gl("glDeleteBuffers", ctypes.c_int, ctypes.POINTER(u))
        full = size * SAMPLES
        out = np.zeros((full * full, 4), dtype=np.float32)
        with self._context:
            self._images.ensure(ref for _i, ref in program.images)
            rows = FieldMetaBuffer.program_rows(program, self._images.layer_of)
            ids = (u * 2)()
            gl("glGenBuffers", ctypes.c_int, ctypes.POINTER(u))(2, ids)
            try:
                for buf, at, data, use in ((ids[0], MATERIAL_BINDING, rows, _DRAW), (ids[1], 0, out, _READ)):
                    bind(_SSBO, buf)
                    fill(_SSBO, data.nbytes, data.ctypes.data, use)
                    base(_SSBO, at, buf)
                prog = self._prog
                prog.use()
                prog.set_1i("u_size", full)
                prog.set_1i("u_rows", len(rows))
                prog.set_1i("u_light", light_index(program.light))
                prog.set_1f("u_specular", MATERIALS[program.light].specular)
                prog.set_1f("u_radius", RADIUS)
                for i, row in enumerate(_VIEW):
                    prog.set_3f(f"u_view{i}", *row)
                if self._images.tex_id:
                    self._images.bind()
                prog.dispatch_compute((full + 7) // 8, (full + 7) // 8, 1)
                memory_barrier(_BUFFER_UPDATE_BARRIER)
                bind(_SSBO, ids[1])
                gl("glGetBufferSubData", u, n, n, p)(_SSBO, 0, out.nbytes, out.ctypes.data)
                bind(_SSBO, 0)
            finally:
                delete(2, ids)
        out = out.reshape(size, SAMPLES, size, SAMPLES, 4)
        return out.mean(axis=(1, 3))


_painter = None         # the _Painter, or False once it could not be made
_made = {}              # (program key, size) -> picture


def ball(program, size, keep=True):
    """The (size, size, 4) uint8 RGBA picture of a ball of MaterialProgram `program`, or None when
    the graphics card can't paint it (logged once). `keep` it for the next time it is asked for."""
    global _painter
    key = (program.key, program.light, size)
    if key in _made:
        return _made[key]
    if _painter is False:
        return None
    try:
        if _painter is None:
            _painter = _Painter()
        rgba = _painter.paint(program, size)
    except Exception as e:
        _painter = False
        fld_logger.warn(f"Materials: the pictures are drawn without their patterns: {e}")
        return None
    cover = rgba[..., 3:]
    lin = np.clip(rgba[..., :3] / np.maximum(cover, 1e-6), 0.0, 1.0)
    srgb = np.where(lin <= 0.0031308, lin * 12.92, 1.055 * np.power(lin, 1 / 2.4) - 0.055)
    img = np.concatenate([srgb, cover], axis=-1)
    img = np.clip(np.round(img * 255.0), 0, 255).astype(np.uint8)
    if keep:
        _made[key] = img
    return img
