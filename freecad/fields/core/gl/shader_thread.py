# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.gl.shader_thread

Compiles a compute shader in a thread of Fields' own, for drivers that would do it in the calling
one: Mesa (Intel, AMD) says it compiles beside it, but links in it, 8 s for the march and 24 for
the lit view the first time ever. `GLProgram.begin_compute` is the only user.

The thread has a GL context that shares its objects with the view's, so the program it makes is
the view's too.
"""
import ctypes
import sys
import threading

from PySide import QtCore, QtGui, QtWidgets

from freecad.fields.core import fld_logger
from freecad.fields.core.gl.gl_texture3d import _loader

GL_VENDOR, GL_LINK_STATUS = 0x1F00, 0x8B82

_jobs = []              # a QThread must outlive its run
_quit_connected = False


def wanted():
    """True when the current context's driver is one that compiles in the calling thread. Only on
    Linux: nothing else was tried."""
    if not sys.platform.startswith("linux") or QtGui.QOpenGLContext.currentContext() is None:
        return False
    if not QtGui.QOpenGLContext.supportsThreadedOpenGL():
        return False
    vendor = _loader.get("glGetString", [ctypes.c_uint], ctypes.c_char_p)(GL_VENDOR) or b""
    return b"NVIDIA" not in vendor


def start(compile_stage):
    """A running CompileJob, or None when no context can be shared with the current one.
    `compile_stage()` makes the shader object in the thread, and returns its number."""
    global _quit_connected
    _jobs[:] = [j for j in _jobs if not j.isFinished()]
    try:
        job = CompileJob(compile_stage)
    except RuntimeError as e:
        fld_logger.debug(f"Shaders are compiled in FreeCAD's own thread: {e}")
        return None
    if not _quit_connected and QtWidgets.QApplication.instance() is not None:
        QtWidgets.QApplication.instance().aboutToQuit.connect(_wait_for_all)
        _quit_connected = True
    _jobs.append(job)
    job.start()
    return job


def _wait_for_all():
    """FreeCAD is closing: the driver must not be left at work in a process that ends."""
    for job in _jobs:
        job.wait()


class CompileJob(QtCore.QThread):
    def __init__(self, compile_stage):
        super().__init__()
        view = QtGui.QOpenGLContext.currentContext()
        self._compile_stage = compile_stage
        self._gl = QtGui.QOpenGLContext()
        self._gl.setFormat(view.format())
        self._gl.setShareContext(view)
        if not self._gl.create() or self._gl.shareContext() is None:
            raise RuntimeError("no OpenGL context that shares with the view's")
        self._surface = QtGui.QOffscreenSurface()       # must be made in the main thread
        self._surface.setFormat(self._gl.format())
        self._surface.create()
        self._home = self.thread()
        self._gl.moveToThread(self)
        self._lock = threading.Lock()
        self._over = self._dropped = False
        self.made = None        # (program, shader), linked or not, once the thread is done
        self.error = ""

    def run(self):
        try:
            if not self._gl.makeCurrent(self._surface):
                raise RuntimeError("the shader thread's OpenGL context can't be made current")
            sid = self._compile_stage()
            prog = _loader.get("glCreateProgram", [], ctypes.c_uint)()
            _loader.get("glAttachShader", [ctypes.c_uint, ctypes.c_uint], None)(prog, sid)
            _loader.get("glLinkProgram", [ctypes.c_uint], None)(prog)
            linked = ctypes.c_int(0)
            _loader.get("glGetProgramiv", [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_int)], None)(
                prog, GL_LINK_STATUS, ctypes.byref(linked))         # waits for the link
            _loader.get("glFinish", [], None)()                     # the view's context sees it now
            self.made = (prog, sid)
        except Exception as e:
            self.error = str(e) or type(e).__name__
        with self._lock:
            self._over = True
            if self._dropped and self.made:
                _delete(*self.made)
        self._gl.doneCurrent()
        self._gl.moveToThread(self._home)

    def drop(self):
        """Nobody wants the program any more. The view's context is current."""
        with self._lock:
            self._dropped = True
            if self._over and self.made:
                _delete(*self.made)


def _delete(prog, sid):
    _loader.get("glDeleteShader", [ctypes.c_uint], None)(sid)
    _loader.get("glDeleteProgram", [ctypes.c_uint], None)(prog)
