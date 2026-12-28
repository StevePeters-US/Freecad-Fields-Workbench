# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Observe-only key log: one `keys` debug line per key the workbench sees.

Installed on the QApplication after FldInputManager, so Qt calls it first, and removed
before it. It always returns False.
"""
import time

from PySide import QtCore, QtGui, QtWidgets

from freecad.fields.core import fld_logger

_SAME_EVENT_S = 0.1  # receivers of one propagating event arrive well inside this

_MODIFIER_NAMES = (
    (QtCore.Qt.ControlModifier, "Ctrl"),
    (QtCore.Qt.ShiftModifier, "Shift"),
    (QtCore.Qt.AltModifier, "Alt"),
    (QtCore.Qt.MetaModifier, "Meta"),
)
_TEXT_WIDGETS = (QtWidgets.QLineEdit, QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit,
                 QtWidgets.QAbstractSpinBox)

_filter = None


def key_line(kind, key_text, modifiers, target):
    """Build one key-log line.

    Args:
        kind: "key" for a KeyPress, "shortcut" for a ShortcutOverride.
        key_text: QKeySequence(key).toString(), e.g. "A" or "F5".
        modifiers: modifier names in Ctrl, Shift, Alt, Meta order.
        target: class name of the object the event was sent to.

    Returns:
        "[Keys] <kind> <combo> -> <target>", the combo joined by "+".
    """
    combo = "+".join(list(modifiers) + [key_text])
    return f"[Keys] {kind} {combo} -> {target}"


class KeyLogFilter(QtCore.QObject):
    """Logs key presses and shortcut overrides once each; never consumes an event.

    Qt calls an application filter once per receiver while a key event propagates
    (focus widget, then its parents). The first widget receiver decides for the whole
    event: it logs, or it skips (auto-repeat, a text widget, or focus in a text widget),
    and later receivers of the same event do nothing.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._last = None   # ((kind, key, modifier names, timestamp), time.monotonic())

    def eventFilter(self, obj, event):
        try:
            if not fld_logger.is_debug_enabled("keys"):
                return False
            etype = event.type()
            if etype == QtCore.QEvent.KeyPress:
                kind = "key"
            elif etype == QtCore.QEvent.ShortcutOverride:
                kind = "shortcut"
            else:
                return False
            if not isinstance(obj, QtWidgets.QWidget):
                return False            # a QWindow sees the event before any widget
            mods = event.modifiers()
            names = tuple(name for flag, name in _MODIFIER_NAMES if mods & flag)
            stamp = (kind, event.key(), names, event.timestamp())
            now = time.monotonic()
            if (self._last is not None and self._last[0] == stamp
                    and now - self._last[1] < _SAME_EVENT_S):
                return False            # a later receiver of an event already decided
            self._last = (stamp, now)
            if (event.isAutoRepeat() or isinstance(obj, _TEXT_WIDGETS)
                    or isinstance(QtWidgets.QApplication.focusWidget(), _TEXT_WIDGETS)):
                return False            # typed text never reaches the log
            key_text = QtGui.QKeySequence(event.key()).toString()
            # A bare modifier press already names itself as the key ("Alt", not "Alt+Alt").
            shown = [n for n in names if n != key_text]
            fld_logger.debug(key_line(kind, key_text, shown, type(obj).__name__),
                             category="keys")
        except Exception:
            fld_logger.exception("[Keys] key log failed")
        return False


def install():
    """Install the filter on the QApplication; a second call does nothing."""
    global _filter
    if _filter is not None:
        return
    app = QtWidgets.QApplication.instance()
    if app is None:
        return
    _filter = KeyLogFilter()
    app.installEventFilter(_filter)


def remove():
    """Remove the filter; safe when it was never installed."""
    global _filter
    if _filter is None:
        return
    app = QtWidgets.QApplication.instance()
    if app is not None:
        app.removeEventFilter(_filter)
    _filter = None
