# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Task panel of the 2D creation tools: one form row per `Fld2DToolBase.PANEL_ROWS` entry.

The rows set the tool's `values`; a drag fills the same rows. OK makes the part from them,
so a part can be made by typing only.
"""

from __future__ import annotations

from PySide import QtWidgets

from freecad.fields.ui_helpers import (
    make_checkbox,
    make_double_spinbox,
    make_int_spinbox,
    rich_tooltip,
    set_param_key,
)

_CONTEXT = "Fld2DTaskPanel"


class Fld2DTaskPanel:
    """Typed entry for a 2D tool. Its controls are named `fld_<row key>` (`set_param_key`)."""

    def __init__(self, tool):
        self.tool = tool
        self.inputs: dict[str, QtWidgets.QWidget] = {}
        self.form = QtWidgets.QWidget()
        self.form.setWindowTitle(getattr(tool, "PANEL_TITLE", "") or f"Create {tool.OBJECT_NAME}")
        layout = QtWidgets.QVBoxLayout(self.form)
        group = QtWidgets.QGroupBox("Parameters")
        rows = QtWidgets.QFormLayout(group)
        for row in tool.PANEL_ROWS:
            widget = self._make_input(row)
            self.inputs[row.key] = widget
            rows.addRow(f"{row.label}:", widget)
        layout.addWidget(group)
        layout.addStretch()
        self.refresh()

    def _make_input(self, row):
        tip = rich_tooltip(_CONTEXT, row.tip) if row.tip else None
        value = self.tool.values[row.key]
        key = row.key
        if row.kind in ("length", "float"):
            suffix = " mm" if row.kind == "length" else (" °" if "angle" in key else "")
            widget = make_double_spinbox(value, row.lo, row.hi, step=1.0, decimals=2,
                                         suffix=suffix, tooltip=tip, key=key)
            widget.valueChanged.connect(lambda v, k=key: self.tool.set_value(k, float(v)))
        elif row.kind == "int":
            widget = make_int_spinbox(value, int(row.lo), int(row.hi), tooltip=tip, key=key)
            widget.valueChanged.connect(lambda v, k=key: self.tool.set_value(k, int(v)))
        elif row.kind == "bool":
            widget = make_checkbox("", checked=value, tooltip=tip, key=key)
            widget.toggled.connect(lambda on, k=key: self.tool.set_value(k, bool(on)))
        elif row.kind == "text":
            widget = set_param_key(QtWidgets.QLineEdit(), key)
            widget.setText(str(value))
            if tip:
                widget.setToolTip(tip)
            widget.textChanged.connect(lambda t, k=key: self.tool.set_value(k, t))
        else:   # "choice" or "object": a combo whose item data is the value
            widget = set_param_key(QtWidgets.QComboBox(), key)
            for choice in (row.choices if row.kind == "choice" else self._object_names()):
                value, label = choice if isinstance(choice, tuple) else (
                    choice, str(choice).replace("_", " ").capitalize())
                widget.addItem(label, value)
            if tip:
                widget.setToolTip(tip)
            widget.currentIndexChanged.connect(
                lambda _i, k=key, w=widget: self.tool.set_value(k, w.currentData() or ""))
        return widget

    def _object_names(self) -> list:
        """Names of the document objects with a shape (a guide curve), plus a blank first."""
        doc = self.tool.doc
        names = [o.Name for o in getattr(doc, "Objects", []) if hasattr(o, "Shape")]
        return [""] + names

    def refresh(self) -> None:
        """Show the tool's current values (after a drag) without firing the rows' signals."""
        for row in self.tool.PANEL_ROWS:
            widget = self.inputs[row.key]
            value = self.tool.values[row.key]
            was = widget.blockSignals(True)
            try:
                if row.kind in ("length", "float", "int"):
                    widget.setValue(value)
                elif row.kind == "bool":
                    widget.setChecked(bool(value))
                elif row.kind == "text":
                    if widget.text() != value:
                        widget.setText(value)
                else:
                    idx = widget.findData(value)
                    if idx >= 0:
                        widget.setCurrentIndex(idx)
            finally:
                widget.blockSignals(was)

    def accept(self) -> bool:
        """OK: make the part. A tool that cannot yet (no guide) stays open."""
        self.tool._dialog_open = False
        self.tool.finish()
        if not getattr(self.tool, "_terminated", False):
            self.tool._dialog_open = True
            return False
        return True

    def reject(self) -> bool:
        """Cancel: make nothing."""
        self.tool._dialog_open = False
        self.tool.cancel()
        return True
