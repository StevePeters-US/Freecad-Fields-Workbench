# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.tools/modifiers — per-modifier edit tools (Twist, Bend, Lattice)."""
from contextlib import contextmanager
from PySide import QtWidgets
from freecad.fields.ui_helpers import set_param_key


def axis_combo(key="axis"):
    c = QtWidgets.QComboBox()
    set_param_key(c, key)
    c.addItems(["X", "Y", "Z"])
    c.setCurrentIndex(2)  # default Z
    return c


@contextmanager
def block_signals(*widgets):
    """Context manager to temporarily block Qt signals on given widgets."""
    for w in widgets:
        w.blockSignals(True)
    try:
        yield
    finally:
        for w in widgets:
            w.blockSignals(False)


class BaseModifierTaskPanel:
    """Shared accept/reject behaviour for modifier task panels."""

    def accept(self):
        self.tool._dialog_open = False
        self.tool.finish()
        return True

    def reject(self):
        self.tool._dialog_open = False
        self.tool.cancel()
        return True
