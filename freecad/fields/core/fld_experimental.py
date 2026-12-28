# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Experimental commands: one preference hides them, and frames their icons in red when shown.

The flag is the ExperimentalFeatures preference (fld_settings). While it is off,
every command in EXPERIMENTAL_COMMANDS is left off the toolbars, the Fields menu
and the right-click menu, and cannot run (IsActive is False). While it is on, the
commands appear with a red-framed icon. Toolbars and icons are built once, at
workbench Initialize, so toggling the flag takes a restart.
"""
import os

from freecad.fields.core import fld_logger

EXPERIMENTAL_COMMANDS = frozenset({
    'Fields_SDFCamProfile',
    'Fields_SDFToShape',
    'Fields_ConvertShapeToSdf',
    'Fields_SessionSketchMenu',
})

# A rounded red frame around the 64 px icon; the drawing itself is untouched.
_FRAME_RGB = (220, 38, 38)
_FRAME_WIDTH = 4
_FRAME_RADIUS = 8
_ICON_PREFIX = "Fields_Experimental_"
_FRAMED = {}


def is_hidden(command):
    """Whether `command` is experimental and the flag is off."""
    from freecad.fields.core.fld_settings import get_experimental_enabled
    return command in EXPERIMENTAL_COMMANDS and not get_experimental_enabled()


def visible(commands):
    """`commands` without the hidden ones, order kept."""
    return [c for c in commands if not is_hidden(c)]


def framed_icon(pixmap):
    """Register a red-framed copy of icon `pixmap` and return the copy's name.

    The copy gets its own name, so commands that share the SVG keep the original.
    Returns `pixmap` unchanged, and logs, when the SVG can't be read or drawn.
    """
    if pixmap in _FRAMED:
        return _FRAMED[pixmap]
    from freecad.fields import ICONS_DIR
    path = os.path.join(ICONS_DIR, pixmap + ".svg")
    name = pixmap
    try:
        import FreeCADGui
        from PySide import QtCore, QtGui
        image = QtGui.QIcon(path).pixmap(64, 64).toImage()
        if image.isNull():
            raise ValueError(f"no icon at {path}")
        painter = QtGui.QPainter(image)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        painter.setPen(QtGui.QPen(QtGui.QColor(*_FRAME_RGB), _FRAME_WIDTH))
        painter.setBrush(QtCore.Qt.NoBrush)
        # The painter works in logical units: on a 1.5x screen the image is 96 px but
        # 64 units wide, so a frame sized from image.rect() overshoots on two edges.
        size = image.width() / image.devicePixelRatio()
        inset = _FRAME_WIDTH / 2
        painter.drawRoundedRect(QtCore.QRectF(inset, inset, size - _FRAME_WIDTH, size - _FRAME_WIDTH),
                                _FRAME_RADIUS, _FRAME_RADIUS)
        painter.end()
        data = QtCore.QByteArray()
        buf = QtCore.QBuffer(data)
        buf.open(QtCore.QIODevice.WriteOnly)
        image.save(buf, "PNG")
        buf.close()
        FreeCADGui.addIcon(_ICON_PREFIX + pixmap, bytes(data), "PNG")
        name = _ICON_PREFIX + pixmap
    except Exception as e:
        fld_logger.error(f"Experimental icon for {pixmap} not framed: {e}")
    _FRAMED[pixmap] = name
    return name


class ExperimentalCommand:
    """A registry command as FreeCAD sees it: gated by the flag, red-framed icon when shown.

    Everything not defined here (getIsChecked, ...) is the wrapped command's.
    """

    def __init__(self, name, command):
        self._name = name
        self._command = command

    def __getattr__(self, attr):
        command = self.__dict__.get("_command")
        if command is None:
            raise AttributeError(attr)
        return getattr(command, attr)

    def GetResources(self):
        res = dict(self._command.GetResources())
        if not is_hidden(self._name) and res.get('Pixmap'):
            res['Pixmap'] = framed_icon(res['Pixmap'])
        return res

    def IsActive(self):
        if is_hidden(self._name):
            return False
        is_active = getattr(self._command, 'IsActive', None)
        return True if is_active is None else bool(is_active())

    def Activated(self, *args):
        if is_hidden(self._name):
            fld_logger.warn(f"{self._name} is experimental: turn on Settings → "
                            f"Diagnostics → Enable Experimental Features")
            return None
        return self._command.Activated(*args)


def experimental_command(name, command):
    """Wrap `command` for `FreeCADGui.addCommand(name, ...)`.

    Raises:
        ValueError: `name` is not in EXPERIMENTAL_COMMANDS (the registry is the truth).
    """
    if name not in EXPERIMENTAL_COMMANDS:
        raise ValueError(f"{name} is not in EXPERIMENTAL_COMMANDS")
    return ExperimentalCommand(name, command)
