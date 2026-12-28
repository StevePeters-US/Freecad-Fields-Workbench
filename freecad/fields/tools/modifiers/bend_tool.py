# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/modifiers/bend_tool.py

Edit tool and task panel for the Bend SDF modifier.
"""
from PySide import QtCore, QtWidgets
from freecad.fields.core.graph.modifier_access import one_undo_step
from freecad.fields.tools.fld_sdf_tool_base import FldSdfModifierToolBase
from freecad.fields.core.input.fld_gui_utils import DynamicLimitSlider
from freecad.fields.tools.modifiers import axis_combo, BaseModifierTaskPanel


class BendTaskPanel(BaseModifierTaskPanel):
    def __init__(self, tool):
        self.tool = tool
        self._commit_timer = QtCore.QTimer()
        self._commit_timer.setSingleShot(True)
        self._commit_timer.setInterval(50)
        self._commit_timer.timeout.connect(self._flush_commit)
        self.form = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(self.form)
        layout.setContentsMargins(10, 10, 10, 10)

        grp = QtWidgets.QGroupBox("Bend Parameters")
        fl = QtWidgets.QFormLayout(grp)
        layout.addWidget(grp)

        self.axis_combo = axis_combo()
        self.axis_combo.currentIndexChanged.connect(self._on_axis_changed)
        fl.addRow("Axis:", self.axis_combo)

        self.angle_slider = DynamicLimitSlider(value=45.0, min_val=-360.0, max_val=360.0,
                                               step=1.0, decimals=1, expressions=True,
                                               key="bend_angle")
        self.angle_slider.valueChanged.connect(self._on_changed)
        fl.addRow("Bend Angle:", self.angle_slider)
        self.tool.bind_expression(self.angle_slider, "bend_angle")

        self.origin_slider = DynamicLimitSlider(value=0.0, min_val=-500.0, max_val=500.0,
                                                step=1.0, decimals=1, expressions=True,
                                                key="bend_origin")
        self.origin_slider.valueChanged.connect(self._on_changed)
        fl.addRow("Bend Origin:", self.origin_slider)
        self.tool.bind_expression(self.origin_slider, "bend_origin")

        layout.addStretch()
        self.update_ui()

    def update_ui(self):
        obj = self.tool._target_obj
        if not obj:
            return
        self.axis_combo.blockSignals(True)
        self.angle_slider.blockSignals(True)
        self.origin_slider.blockSignals(True)
        idx = self.axis_combo.findText(getattr(obj, "Axis", "Z"))
        if idx >= 0:
            self.axis_combo.setCurrentIndex(idx)
        self.angle_slider.setValue(getattr(obj, "BendAngle", 45.0))
        self.origin_slider.setValue(getattr(obj, "BendOrigin", 0.0))
        self.axis_combo.blockSignals(False)
        self.angle_slider.blockSignals(False)
        self.origin_slider.blockSignals(False)
        self.tool.refresh_expressions()

    def _on_changed(self):
        self._commit_timer.start()

    def _on_axis_changed(self):
        self._commit_timer.stop()
        self._flush_commit()

    @one_undo_step
    def _flush_commit(self):
        obj = self.tool._target_obj
        if not obj:
            return
        obj.Axis = self.axis_combo.currentText()
        obj.BendAngle = self.angle_slider.value()
        obj.BendOrigin = self.origin_slider.value()
        self.tool._commit_changes()

    def accept(self):
        self._commit_timer.stop()
        self._flush_commit()
        return super().accept()

    def reject(self):
        self._commit_timer.stop()
        return super().reject()


class BendTool(FldSdfModifierToolBase):
    def get_command_id(self):
        return "Fields_EditObject"

    def _make_panel(self):
        return BendTaskPanel(self)
