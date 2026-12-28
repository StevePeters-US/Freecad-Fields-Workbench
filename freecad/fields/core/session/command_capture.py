# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Command capture: each command the user triggers is one recorded `command` line.

`install` (called by the recorder's start) connects `triggered` of every `QAction` of the main
window that has an object name (FreeCAD names each command's action after the command);
`remove` (called by the recorder's close) disconnects them. Replay runs the line with
`FreeCADGui.runCommand(name)`.

Out of scope: actions created after `install` (a workbench switch builds new ones) are not
hooked. The two session commands are skipped, so a recording never holds its own controls.
"""
import FreeCADGui
from PySide import QtGui, QtWidgets

from freecad.fields.core import fld_logger
from freecad.fields.core.session import recorder

SKIPPED = ("Fields_SessionRecord", "Fields_SessionNote")
_hooked = []     # (action, slot) pairs connected by `install`


def _action_class():
    """QAction lives in QtGui under Qt6 and QtWidgets under Qt5."""
    return getattr(QtGui, "QAction", None) or QtWidgets.QAction


def _make_slot(name):
    def slot(*_):
        try:
            if recorder.ACTIVE:
                recorder.record("command", name=name)
        except Exception as e:
            fld_logger.error(f"[Session] command not recorded: {e}")
    return slot


def install():
    """Connect every named action of the main window (once)."""
    if _hooked:
        return
    mw = FreeCADGui.getMainWindow()
    if mw is None:
        return
    for action in mw.findChildren(_action_class()):
        name = str(action.objectName() or "")
        if not name or name in SKIPPED:
            continue
        slot = _make_slot(name)
        action.triggered.connect(slot)
        _hooked.append((action, slot))


def remove():
    """Disconnect what `install` connected."""
    pairs = list(_hooked)
    del _hooked[:]
    for action, slot in pairs:
        try:
            action.triggered.disconnect(slot)
        except Exception as e:
            fld_logger.debug(f"[Session] could not disconnect command {action.objectName()}: {e}")
