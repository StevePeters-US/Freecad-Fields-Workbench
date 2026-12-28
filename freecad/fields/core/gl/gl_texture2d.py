# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/gl/gl_texture2d.py

The checked R32F 2D upload, shared by the renderer's heightmap cache and the
field bake / GPU evaluator.
"""
import ctypes
import hashlib

from freecad.fields.core import fld_logger
from freecad.fields.core.gl.gl_constants import GL_TEXTURE_2D, GL_R32F, GL_RED, GL_FLOAT

#: Textures whose refusal has been logged and that have not uploaded since.
_reported = set()


def heightmap_key(grid32):
    """The content key of an in-memory heightmap (a contiguous float32 grid)."""
    digest = hashlib.sha1(grid32.tobytes()).hexdigest()[:16]
    return f"hmap_{grid32.shape[0]}x{grid32.shape[1]}_{digest}"


def upload_r32f(loader, tex_id, grid32, name=None):
    """Fill the bound 2D texture `tex_id` from a contiguous float32 grid.

    When the GPU refuses (a side over GL_MAX_TEXTURE_SIZE, out of memory), the
    texture is unbound and deleted, one error is logged per texture, and False
    is returned. `name` is the texture's key; None means `heightmap_key`.
    """
    glGetError = loader.get("glGetError", [], ctypes.c_uint)
    glTexImage2D = loader.get("glTexImage2D",
        [ctypes.c_uint, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
         ctypes.c_int, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p], None)
    h, w = grid32.shape
    # Drain earlier errors so they aren't blamed on this upload. Bounded: a lost
    # context can report an error for ever.
    for _ in range(32):
        if not (glGetError and glGetError()):
            break
    glTexImage2D(GL_TEXTURE_2D, 0, GL_R32F, w, h, 0, GL_RED, GL_FLOAT,
                 grid32.ctypes.data_as(ctypes.c_void_p))
    err = glGetError() if glGetError else 0
    if not err:
        if _reported:
            _reported.discard(name or heightmap_key(grid32))
        return True

    glBindTexture = loader.get("glBindTexture", [ctypes.c_uint, ctypes.c_uint], None)
    glDeleteTextures = loader.get("glDeleteTextures",
        [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)], None)
    glBindTexture(GL_TEXTURE_2D, 0)
    if glDeleteTextures:
        glDeleteTextures(1, (ctypes.c_uint * 1)(tex_id))
    key = name or heightmap_key(grid32)
    if key not in _reported:
        _reported.add(key)
        fld_logger.error(f"The GPU refused the {w} x {h} heightmap texture {key} "
                         f"(GL error {err:#x})")
    return False
