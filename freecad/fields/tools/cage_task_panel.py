# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""The cage editor's task panel, and the table of mesh operations it shares with the menu."""
from collections import namedtuple

from PySide import QtWidgets

from freecad.fields.ui_helpers import (
    MARGINS_NONE, QT_TRANSLATE_NOOP, rich_tooltip, make_checkbox, set_param_key,
)

#: One mesh operation of the cage editor. `run(event_dict, field)` does it; `plan(event_dict)`
#: raises with the reason when it can't work. Both name methods of CageEditTool.
MeshOp = namedtuple("MeshOp", "key label shortcut run plan tip")

MESH_OPERATIONS = (
    MeshOp("extrude_face", QT_TRANSLATE_NOOP("CageTaskPanel", "Extrude Face"), "E",
           "_key_extrude_face", "_plan_extrude_face",
           QT_TRANSLATE_NOOP("CageTaskPanel", "Pulls a new box out of a face of a deform cage.")),
    MeshOp("inset_face", QT_TRANSLATE_NOOP("CageTaskPanel", "Inset Face"), "I",
           "_key_inset_face", "_plan_inset_face",
           QT_TRANSLATE_NOOP("CageTaskPanel", "Puts a smaller face inside a face.")),
    MeshOp("insert_edge_loop", QT_TRANSLATE_NOOP("CageTaskPanel", "Insert Edge Loop"), "Ctrl+R",
           "_key_insert_loop", "_plan_insert_loop",
           QT_TRANSLATE_NOOP("CageTaskPanel", "Cuts a loop of edges across an edge.")),
    MeshOp("dissolve_edge_loop", QT_TRANSLATE_NOOP("CageTaskPanel", "Dissolve Edge Loop"), "Del",
           "_key_dissolve_loop", "_plan_dissolve_loop",
           QT_TRANSLATE_NOOP("CageTaskPanel", "Removes a loop of edges and joins the faces.")),
    MeshOp("merge", QT_TRANSLATE_NOOP("CageTaskPanel", "Merge"), "M",
           "_key_merge", "_plan_merge",
           QT_TRANSLATE_NOOP("CageTaskPanel", "Merges the selected vertices into one.")),
    MeshOp("subdivide", QT_TRANSLATE_NOOP("CageTaskPanel", "Subdivide"), "Ctrl+D",
           "_key_subdivide", "_plan_subdivide",
           QT_TRANSLATE_NOOP("CageTaskPanel", "Splits every face and smooths the cage.")),
)

_BUTTONS_PER_ROW = 2


def _translate(text):
    return QtWidgets.QApplication.translate("CageTaskPanel", text)


class CageTaskPanel:
    def __init__(self, tool):
        self.tool = tool
        self.form = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(self.form)

        self.buttons = {}
        row = None
        for n, op in enumerate(MESH_OPERATIONS):
            if n % _BUTTONS_PER_ROW == 0:
                row = QtWidgets.QHBoxLayout()
                row.setContentsMargins(*MARGINS_NONE)
                layout.addLayout(row)
            button = QtWidgets.QPushButton(_translate(op.label))
            set_param_key(button, op.key)
            button.clicked.connect(lambda _checked=False, o=op: self._run(o))
            row.addWidget(button)
            self.buttons[op.key] = button

        label = QtWidgets.QLabel(_translate(QT_TRANSLATE_NOOP(
            "CageTaskPanel",
            "<b>Handle colors</b><br>"
            "<span style='color: #888888;'><b>Grey, linked</b></span>: moves with its vertex.<br>"
            "<span style='color: #ff8000;'><b>Orange, free</b></span>: moves on its own.<br>"
            "<span style='color: #0088ff;'><b>Blue, aligned</b></span>: stays in one plane.")))
        label.setWordWrap(True)
        layout.addWidget(label)

        self.xray_check = make_checkbox(
            "X-ray (draw net through the surface)",
            checked=tool._overlay.xray,
            tooltip=rich_tooltip(
                "CageTaskPanel",
                QT_TRANSLATE_NOOP(
                    "CageTaskPanel",
                    "Draws the control net through the surface so control points and curves stay visible.\nShortcut: Alt+Z.",
                ),
            ),
            key="xray",
        )
        self.xray_check.toggled.connect(self.tool.set_xray)
        layout.addWidget(self.xray_check)
        layout.addStretch()
        self.refresh()

    def _run(self, op):
        getattr(self.tool, op.run)(None, self.tool._live_field())
        self.refresh()

    def refresh(self):
        """Enable each button that can work on what is selected; a disabled one says why."""
        for op in MESH_OPERATIONS:
            reason = self.tool.operation_reason(op)
            button = self.buttons[op.key]
            button.setEnabled(reason is None)
            if reason is None:
                tip = rich_tooltip("CageTaskPanel", op.tip)
                key = _translate(QT_TRANSLATE_NOOP("CageTaskPanel", "Shortcut: {key}."))
                button.setToolTip(tip + "<p>" + key.format(key=op.shortcut) + "</p>")
            else:
                button.setToolTip(reason)

    def sync_xray(self, on):
        """Reflect a hotkey-driven x-ray change without re-emitting toggled()."""
        was = self.xray_check.blockSignals(True)
        self.xray_check.setChecked(bool(on))
        self.xray_check.blockSignals(was)

    def accept(self):
        self.tool._dialog_open = False
        self.tool.finish()
        return True

    def reject(self):
        self.tool._dialog_open = False
        self.tool.cancel()
        return True
