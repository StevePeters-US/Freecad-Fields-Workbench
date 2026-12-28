# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Synthesized input for replay: a logged `input` line back into the Qt event.

`post` sends the event with `QApplication.sendEvent` to the 3D view's GL widget, so the
application event filter (and with it `FldInputManager`) sees it as it saw the original.
Events sent this way are not spontaneous, which is how the replay's own input filter
tells them from the user's real mouse and keys.
"""
from PySide import QtCore, QtGui, QtWidgets

from freecad.fields.core import fld_logger

_MOUSE_TYPES = {"press": "MouseButtonPress", "release": "MouseButtonRelease",
                "dblclick": "MouseButtonDblClick", "move": "MouseMove"}
_KEY_TYPES = {"key_press": "KeyPress", "key_release": "KeyRelease"}


def map_pos(pos, rec_view, cur_view):
    """`pos` recorded in a view of size `rec_view`, in a view of size `cur_view`.

    Scales x by the width ratio and y by the height ratio; the same point when either size
    is unknown (None, short or zero). Returns ints.
    """
    x, y = float(pos[0]), float(pos[1])
    if (not rec_view or not cur_view or len(rec_view) < 2 or len(cur_view) < 2
            or not rec_view[0] or not rec_view[1]):
        return int(round(x)), int(round(y))
    return (int(round(x * cur_view[0] / rec_view[0])),
            int(round(y * cur_view[1] / rec_view[1])))


def _flags(name, value):
    """An int back into the Qt flag enum `name` (MouseButton, KeyboardModifier).

    PySide 6 enums reject raw ints in some calls; PySide 2 has the plural flags class.
    """
    value = int(value or 0)
    enum = getattr(QtCore.Qt, name, None)
    if enum is not None:
        try:
            return enum(value)
        except Exception as e:
            fld_logger.debug(f"[Session] {name}({value}) failed, trying the flags class: {e}")
    plural = getattr(QtCore.Qt, name + "s", None)
    if plural is not None:
        return plural(value)
    return value


# (modifier bit, its key): Shift, Control, Alt (Qt's values, as ints).
_MODIFIER_KEYS = ((0x02000000, 0x01000020), (0x04000000, 0x01000021), (0x08000000, 0x01000023))
MODIFIER_MASK = 0x02000000 | 0x04000000 | 0x08000000


def modifier_key_lines(held, wanted):
    """The key lines that take the held modifiers `held` to `wanted` (Qt modifier ints).

    The recording logs a modifier only in the mouse line's `mods`, not as a key press, but
    the input manager tracks Shift and Ctrl from their key events (Shift-click adds an edge
    to the pick). Each line carries the modifiers held after it, as a real key event does.
    """
    lines = []
    mods = held & MODIFIER_MASK
    wanted &= MODIFIER_MASK
    for bit, key in _MODIFIER_KEYS:
        if wanted & bit and not mods & bit:
            mods |= bit
            lines.append({"type": "key_press", "key": key, "mods": mods, "text": ""})
        elif mods & bit and not wanted & bit:
            mods &= ~bit
            lines.append({"type": "key_release", "key": key, "mods": mods, "text": ""})
    return lines


def build_event(line, pos, global_pos=None):
    """The Qt event for logged `input` line `line`, at view position `pos` (x, y).

    `global_pos` is the screen position (defaults to `pos`). Raises ValueError for an
    input type it doesn't know.
    """
    kind = line.get("type")
    mods = _flags("KeyboardModifier", line.get("mods", 0))
    gx, gy = global_pos if global_pos is not None else pos
    if kind in _MOUSE_TYPES:
        etype = getattr(QtCore.QEvent, _MOUSE_TYPES[kind])
        return QtGui.QMouseEvent(etype, QtCore.QPointF(pos[0], pos[1]), QtCore.QPointF(gx, gy),
                                 _flags("MouseButton", line.get("button", 0)),
                                 _flags("MouseButton", line.get("buttons", 0)), mods)
    if kind == "wheel":
        return QtGui.QWheelEvent(QtCore.QPointF(pos[0], pos[1]), QtCore.QPointF(gx, gy),
                                 QtCore.QPoint(0, 0), QtCore.QPoint(0, int(line.get("delta", 0))),
                                 _flags("MouseButton", 0), mods,
                                 QtCore.Qt.NoScrollPhase, False)
    if kind in _KEY_TYPES:
        etype = getattr(QtCore.QEvent, _KEY_TYPES[kind])
        return QtGui.QKeyEvent(etype, int(line.get("key", 0)), mods, str(line.get("text", "")))
    raise ValueError(f"unknown input type {kind!r}")


def view_widget():
    """The active 3D view's GL widget (the one the input manager records against), or None."""
    import FreeCADGui
    from freecad.fields.core.input.input_manager import _is_view3d_gl_widget
    view = FreeCADGui.activeView()
    if view is None:
        return None
    # The view's Python object has no widget accessor in FreeCAD 26.3 (no getWidget or
    # graphicsView), so look in the active MDI sub-window, which holds the active view.
    mw = FreeCADGui.getMainWindow()
    mdi = mw.findChild(QtWidgets.QMdiArea) if mw is not None else None
    sub = mdi.activeSubWindow() if mdi is not None else None
    if sub is None:
        return None
    for w in sub.findChildren(QtWidgets.QWidget):
        cls = w.metaObject().className() if hasattr(w, "metaObject") else ""
        if ("OpenGL" in cls or "Quarter" in cls) and _is_view3d_gl_widget(w):
            return w
    return None


def post(line, widget, cur_view=None):
    """Send logged `input` line `line` to `widget`, at its position mapped into `widget`.

    `cur_view` is the widget's [width, height] (read from the widget when None). A mouse
    event also puts the pointer there, since menus open at the pointer. Returns the event.
    """
    if cur_view is None:
        cur_view = [widget.width(), widget.height()]
    pos = map_pos(line.get("pos") or (0, 0), line.get("view"), cur_view)
    global_pos = pos
    if line.get("type") in _MOUSE_TYPES or line.get("type") == "wheel":
        try:
            g = widget.mapToGlobal(QtCore.QPoint(pos[0], pos[1]))
            global_pos = (g.x(), g.y())
            if line.get("type") in _MOUSE_TYPES:
                QtGui.QCursor.setPos(g)
        except Exception as e:
            fld_logger.debug(f"[Session] replay pointer not placed: {e}")
    event = build_event(line, pos, global_pos)
    QtWidgets.QApplication.sendEvent(widget, event)
    return event
