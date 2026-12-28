# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/modifiers/twist_tool.py

Edit tool and task panel for the Twist SDF modifier.
"""
import FreeCAD
from PySide import QtWidgets
from freecad.fields.core.graph.modifier_access import one_undo_step
from freecad.fields.tools.fld_sdf_tool_base import FldSdfModifierToolBase
from freecad.fields.core.input.fld_gui_utils import CompactVector3Widget, DynamicLimitSlider
from freecad.fields.tools.modifiers import axis_combo, BaseModifierTaskPanel


class TwistTaskPanel(BaseModifierTaskPanel):
    def __init__(self, tool):
        self.tool = tool
        self.form = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(self.form)
        layout.setContentsMargins(10, 10, 10, 10)

        grp = QtWidgets.QGroupBox("Twist Parameters")
        fl = QtWidgets.QFormLayout(grp)
        layout.addWidget(grp)

        self.axis_combo = axis_combo()
        self.axis_combo.currentIndexChanged.connect(self._on_changed)
        fl.addRow("Axis:", self.axis_combo)

        self.rate_slider = DynamicLimitSlider(value=1.0, min_val=-180.0, max_val=180.0,
                                              step=0.5, decimals=2, expressions=True,
                                              key="angle_per_unit")
        self.rate_slider.valueChanged.connect(self._on_changed)
        fl.addRow("Rate (°/mm):", self.rate_slider)
        self.tool.bind_expression(self.rate_slider, "angle_per_unit")

        self.pivot_vec = CompactVector3Widget(step=1.0, decimals=3, key="pivot",
                                              label="Pivot", suffix=" mm")
        self.pivot_vec.valuesChanged.connect(lambda *_: self._on_changed())
        fl.addRow("Pivot:", self.pivot_vec)

        layout.addStretch()
        self.update_ui()

    def update_ui(self):
        obj = self.tool._target_obj
        if not obj:
            return
        self.axis_combo.blockSignals(True)
        self.rate_slider.blockSignals(True)
        idx = self.axis_combo.findText(getattr(obj, "Axis", "Z"))
        if idx >= 0:
            self.axis_combo.setCurrentIndex(idx)
        self.rate_slider.setValue(getattr(obj, "AnglePerUnit", 1.0))
        pivot = getattr(obj, "Pivot", None)
        if pivot is not None:
            self.pivot_vec.setValues(pivot.x, pivot.y, pivot.z)
        self.axis_combo.blockSignals(False)
        self.rate_slider.blockSignals(False)
        self.tool.refresh_expressions()

    @one_undo_step
    def _on_changed(self):
        obj = self.tool._target_obj
        if not obj:
            return
        obj.Axis = self.axis_combo.currentText()
        obj.AnglePerUnit = self.rate_slider.value()
        obj.Pivot = FreeCAD.Vector(*self.pivot_vec.values())
        self.tool._commit_changes()


class TwistTool(FldSdfModifierToolBase):
    def get_command_id(self):
        return "Fields_EditObject"

    def _make_panel(self):
        return TwistTaskPanel(self)
