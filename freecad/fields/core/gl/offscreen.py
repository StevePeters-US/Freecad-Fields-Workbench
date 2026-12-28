# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.gl.offscreen

A GL context nobody sees, for work outside the 3D view, and what it says about the graphics card.
"""
import ctypes
import glob
import sys

from freecad.fields.core import fld_logger
from freecad.fields.core.gl.gl_texture3d import _loader

_GL_VENDOR, _GL_RENDERER, _GL_VERSION = 0x1F00, 0x1F01, 0x1F02
#: PCI vendor numbers of the makers of separate graphics cards.
_CARD_MAKERS = {"0x10de": "NVIDIA", "0x1002": "AMD"}


class OffscreenContext:
    """Current while in a `with`; the context that was before comes back."""

    def __init__(self):
        from PySide import QtGui
        fmt = QtGui.QSurfaceFormat()
        fmt.setVersion(4, 3)
        fmt.setProfile(QtGui.QSurfaceFormat.CoreProfile)
        self._gl = QtGui.QOpenGLContext()
        self._gl.setFormat(fmt)
        self._surface = QtGui.QOffscreenSurface()
        self._surface.setFormat(fmt)
        self._surface.create()
        if not self._gl.create():
            raise RuntimeError("no OpenGL 4.3 context")
        self._current = QtGui.QOpenGLContext.currentContext
        self._before = None

    def __enter__(self):
        before = self._current()
        self._before = (before, before.surface()) if before is not None else None
        if not self._gl.makeCurrent(self._surface):
            raise RuntimeError("the OpenGL context can't be made current")
        return self

    def __exit__(self, *_exc):
        self._gl.doneCurrent()
        if self._before is not None:
            self._before[0].makeCurrent(self._before[1])


def graphics_card():
    """(name of the graphics card FreeCAD runs on, OpenGL version), as the driver gives them; None
    for both when there is no telling. The 3D view is on the same card: a process has one."""
    try:
        with OffscreenContext():
            get = _loader.get("glGetString", [ctypes.c_uint], ctypes.c_char_p)
            text = [(get(what) or b"").decode(errors="replace") for what in (_GL_RENDERER, _GL_VERSION)]
    except Exception as e:
        fld_logger.warn(f"The graphics card is not known: {e}")
        return None, None
    return text[0].replace("/PCIe/SSE2", "") or None, text[1] or None


def unused_card(running, vendors=None):
    """The maker ("NVIDIA", "AMD") of a separate graphics card this computer has while FreeCAD runs
    on the built-in Intel one, `running`; else None. Linux only: `vendors` are the PCI vendor
    numbers of its cards."""
    if not running or "Intel" not in running:
        return None
    if vendors is None:
        if not sys.platform.startswith("linux"):
            return None
        vendors = []
        for path in glob.glob("/sys/class/drm/card*/device/vendor"):
            with open(path, encoding="ascii") as f:
                vendors.append(f.read().strip())
    return next((name for number, name in _CARD_MAKERS.items() if number in vendors), None)
