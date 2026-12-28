# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.render.material_images

The pictures material graphs use: what a stored path names, and the one GL texture
array that holds them for the march and the lighting pass.

A program names a picture by an `ImageRef`; `MaterialImages.layer_of` turns it into a layer
when the programs are uploaded (`field_meta_ssbo`). Every layer has the same square size, so a
picture is stretched to it: the program carries its real width and height.
"""
import ctypes
import os
from dataclasses import dataclass

import numpy as np

from freecad.fields.core import fld_logger

#: Texture unit of the array; the march and `lit_pass` use none of their own above 12.
IMAGE_UNIT = 13
#: A layer's side: the largest picture's, up to this. 2048 is about 22 MB a layer.
MAX_SIDE = 2048

GL_TEXTURE0 = 0x84C0
GL_TEXTURE_2D_ARRAY = 0x8C1A
GL_RGBA, GL_RGBA8, GL_UNSIGNED_BYTE = 0x1908, 0x8058, 0x1401
GL_REPEAT, GL_LINEAR, GL_LINEAR_MIPMAP_LINEAR = 0x2901, 0x2601, 0x2703
_PARAMETERS = ((0x2802, GL_REPEAT), (0x2803, GL_REPEAT),                    # wrap S, T
               (0x2801, GL_LINEAR_MIPMAP_LINEAR), (0x2800, GL_LINEAR))      # min, mag filter


@dataclass(frozen=True)
class ImageRef:
    """One picture file as it was when looked at: a changed file is another ImageRef."""
    path: str
    stamp: int
    width: int
    height: int


_sizes = {}         # (path, stamp) -> (width, height), or None when Qt can't read it


def find_image(path):
    """The ImageRef of the file at `path`, or None when it isn't there or is no picture."""
    try:
        stamp = os.stat(path).st_mtime_ns
    except OSError:
        return None
    key = (path, stamp)
    if key not in _sizes:
        from PySide import QtGui
        size = QtGui.QImageReader(path).size()
        _sizes[key] = (size.width(), size.height()) if size.width() > 0 and size.height() > 0 else None
    return ImageRef(path, stamp, *_sizes[key]) if _sizes[key] else None


def load_pixels(ref, side):
    """(side, side, 4) uint8 RGBA of `ref`, first row at the top, or None when it can't be read."""
    from PySide import QtCore, QtGui
    img = QtGui.QImage(ref.path)
    if img.isNull():
        return None
    img = img.convertToFormat(QtGui.QImage.Format_RGBA8888)
    if (img.width(), img.height()) != (side, side):
        img = img.scaled(side, side, QtCore.Qt.IgnoreAspectRatio, QtCore.Qt.SmoothTransformation)
        img = img.convertToFormat(QtGui.QImage.Format_RGBA8888)
    data = img.constBits()
    if hasattr(data, "setsize"):
        data.setsize(side * side * 4)
    return np.frombuffer(data, dtype=np.uint8, count=side * side * 4).reshape(side, side, 4).copy()


def layer_side(refs):
    """The side every layer of an array holding `refs` gets: a power of two."""
    largest = max((max(r.width, r.height) for r in refs), default=1)
    side = 64
    while side < largest and side < MAX_SIDE:
        side *= 2
    return side


class MaterialImages:
    """The texture array. `ensure` fills it, `layer_of` names a layer, `bind` shows it to the
    shaders. All but `layer_of` need the GL context."""

    def __init__(self):
        self.tex_id = 0
        self._layers = {}       # ImageRef -> layer; an unreadable one has -1

    def layer_of(self, ref):
        """The layer of `ref`, or -1: the shader then shows plain grey."""
        return self._layers.get(ref, -1)

    @staticmethod
    def _gl(name, args):
        from freecad.fields.core.gl.gl_texture3d import _loader
        return _loader.get(name, args, None)

    def ensure(self, refs):
        """Make the array hold `refs`. Nothing is loaded while it already does."""
        refs = sorted(set(refs), key=lambda r: (r.path, r.stamp))
        if all(r in self._layers for r in refs) and (refs or not self.tex_id):
            return
        self.destroy()
        if not refs:
            return
        side = layer_side(refs)
        pixels = []
        for ref in refs:
            data = load_pixels(ref, side)
            if data is None:
                fld_logger.warn(f"Material: can't read the image {ref.path}")
                self._layers[ref] = -1
            else:
                self._layers[ref] = len(pixels)
                pixels.append(data)
        if pixels:
            self._upload(np.stack(pixels), side)

    def _upload(self, pixels, side):
        u, i = ctypes.c_uint, ctypes.c_int
        name = u(0)
        self._gl("glGenTextures", [i, ctypes.POINTER(u)])(1, ctypes.byref(name))
        self.tex_id = name.value
        self._gl("glActiveTexture", [u])(GL_TEXTURE0 + IMAGE_UNIT)
        bind = self._gl("glBindTexture", [u, u])
        bind(GL_TEXTURE_2D_ARRAY, self.tex_id)
        self._gl("glPixelStorei", [u, i])(0x0CF5, 4)            # GL_UNPACK_ALIGNMENT
        self._gl("glTexImage3D", [u, i, i, i, i, i, i, u, u, ctypes.c_void_p])(
            GL_TEXTURE_2D_ARRAY, 0, GL_RGBA8, side, side, len(pixels), 0, GL_RGBA, GL_UNSIGNED_BYTE,
            pixels.ctypes.data)
        self._gl("glGenerateMipmap", [u])(GL_TEXTURE_2D_ARRAY)
        parameter = self._gl("glTexParameteri", [u, u, i])
        for key, value in _PARAMETERS:
            parameter(GL_TEXTURE_2D_ARRAY, key, value)
        bind(GL_TEXTURE_2D_ARRAY, 0)
        self._gl("glActiveTexture", [u])(GL_TEXTURE0)

    def bind(self):
        """Bind the array at its unit (`voxel_render_passes.unbind_volumes` takes it off)."""
        u = ctypes.c_uint
        self._gl("glActiveTexture", [u])(GL_TEXTURE0 + IMAGE_UNIT)
        self._gl("glBindTexture", [u, u])(GL_TEXTURE_2D_ARRAY, self.tex_id)
        self._gl("glActiveTexture", [u])(GL_TEXTURE0)

    def destroy(self):
        if self.tex_id:
            self._gl("glDeleteTextures", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)])(
                1, ctypes.byref(ctypes.c_uint(self.tex_id)))
        self.forget_gl()

    def forget_gl(self):
        """Drop the texture without deleting it: its context is gone."""
        self.tex_id = 0
        self._layers = {}
