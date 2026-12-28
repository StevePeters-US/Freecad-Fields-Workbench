# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
commands/cmd_sdf_export.py

Export an SDF field to a meshed Part.Shape solid.
"""

import FreeCAD
import FreeCADGui
from PySide import QtWidgets
from freecad.fields.core import fld_logger
from freecad.fields import api
from freecad.fields.core.graph.export_access import _field_of
from freecad.fields.core.mesh import export_budget
from freecad.fields.ui_helpers import (
    QT_TRANSLATE_NOOP, rich_tooltip, make_checkbox, make_double_spinbox, show_warning_dialog)
import numpy as np
from freecad.fields.core.fld_experimental import experimental_command


class CommandFldSdfToShape:
    """Export a Fields SDF object to a triangulated Part.Shape."""

    def GetResources(self):
        return {
            'Pixmap': 'SDFToShape',
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'SDF to Shape'),
            'ToolTip': rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Creates a Part solid from the selected SDF object by meshing it.\nSelect one SDF object.")),
        }

    def IsActive(self):
        sel = FreeCADGui.Selection.getSelection()
        if len(sel) != 1:
            return False
        return getattr(sel[0], "ShapeType", None) == "sdf"

    def Activated(self):
        sel = FreeCADGui.Selection.getSelection()
        if len(sel) != 1:
            fld_logger.error("SDF to Shape: Select exactly one SDF object.")
            return

        obj = sel[0]
        field = _field_of(obj)
        if field is None:
            fld_logger.error(f"SDF to Shape: '{obj.Label}' has no SdfField.")
            return

        # Show local export dialog
        dlg = _ExportDialog(FreeCADGui.getMainWindow(), obj.Label, field)
        if not dlg.exec_():
            return

        params = dlg.get_params()

        try:
            new_obj = api.sdf_to_shape(obj, cell_size=params['cell_size'],
                                       algorithm=params['meshing_type'],
                                       decimate=params['decimate'],
                                       deduplicate=params['deduplicate'],
                                       doc=FreeCAD.activeDocument())
            FreeCADGui.Selection.clearSelection()
            FreeCADGui.Selection.addSelection(new_obj)
        except ValueError as e:
            fld_logger.error(f"SDF to Shape: {e}")
        except Exception as e:
            import traceback
            fld_logger.error(f"SDF to Shape failed: {e}\n{traceback.format_exc()}")


class _ExportDialog(QtWidgets.QDialog):
    def __init__(self, parent, label, field=None):
        super().__init__(parent)
        self._field = field
        self._ram = export_budget.physical_memory_bytes()
        self.setWindowTitle(f"Mesh Export: {label}")
        self.setMinimumWidth(350)
        
        layout = QtWidgets.QFormLayout(self)
        
        # Meshing Type
        self._type_combo = QtWidgets.QComboBox()
        self._type_combo.addItems([
            "Marching Cubes",
            "Surface Nets",
            "Dual Contouring"
        ])
        self._type_combo.setToolTip(
            rich_tooltip(
                "_ExportDialog",
                QT_TRANSLATE_NOOP(
                    "_ExportDialog",
                    "How the surface is turned into triangles.\n<b>Default:</b> Marching Cubes.",
                ),
            )
        )
        layout.addRow("Algorithm:", self._type_combo)

        # Resolution (Cell Size)
        self._default_cell = export_budget.default_cell_size(field)
        self._res_spin = make_double_spinbox(
            self._default_cell, 0.01, 10.0, step=0.1, decimals=2,
            tooltip=rich_tooltip(
                "_ExportDialog",
                QT_TRANSLATE_NOOP(
                    "_ExportDialog",
                    "Size of one mesh cell, in mm.\n<b>Lower:</b> more detail, slower, larger file.\n<b>Higher:</b> coarser, faster.\n<b>Default:</b> a coarse mesh, 1/50 of the shape's longest side. Smaller cells make a much larger mesh.",
                ),
            ),
        )
        layout.addRow("Resolution (mm):", self._res_spin)
        self._estimate_label = QtWidgets.QLabel()
        self._estimate_label.setWordWrap(True)
        layout.addRow("", self._estimate_label)
        self._res_spin.valueChanged.connect(self._update_estimate)

        # Decimate
        self._decimate_check = make_checkbox(
            "",
            checked=True,
            tooltip=rich_tooltip(
                "_ExportDialog",
                QT_TRANSLATE_NOOP(
                    "_ExportDialog",
                    "Removes redundant triangles from flat areas.",
                ),
            ),
        )
        layout.addRow("Decimate Mesh:", self._decimate_check)

        # Deduplicate 
        self._dedup_check = make_checkbox(
            "",
            checked=True,
            tooltip=rich_tooltip(
                "_ExportDialog",
                QT_TRANSLATE_NOOP(
                    "_ExportDialog",
                    "Merges vertices that sit at the same position.",
                ),
            ),
        )
        layout.addRow("Deduplicate Vertices:", self._dedup_check)

        # Buttons
        btn_box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        btn_box.accepted.connect(self.accept)
        btn_box.rejected.connect(self.reject)
        layout.addRow(btn_box)
        self._update_estimate()

    def _update_estimate(self, *_):
        """Show what the octree build will need at the current cell size."""
        if self._field is None:
            self._estimate_label.setText("")
            return
        leaves, peak = export_budget.estimate_export(self._field, self._res_spin.value())
        if peak is None:
            self._estimate_label.setText("est. unknown")
            self._estimate_label.setStyleSheet("")
            return
        verdict = export_budget.export_verdict(peak, self._ram)
        text = (f"est. ~{export_budget.format_bytes(peak)}, {leaves / 1e6:.0f} M cells"
                if leaves >= 1e6 else
                f"est. ~{export_budget.format_bytes(peak)}, {leaves:,} cells")
        finer = self._res_spin.value() < self._default_cell
        if finer:
            text += "\nSmaller cells than the default make a much larger mesh."
        self._estimate_label.setText(text)
        self._estimate_label.setStyleSheet("color: #c0392b;" if finer or verdict != "ok" else "")

    def accept(self):
        """OK: mesh; refuse above the installed RAM. Fine meshes are warned about inline."""
        if self._field is not None:
            _leaves, peak = export_budget.estimate_export(self._field, self._res_spin.value())
            verdict = export_budget.export_verdict(peak, self._ram)
            if verdict == "refuse":
                show_warning_dialog(
                    self, "Mesh Export",
                    f"This export needs about {export_budget.format_bytes(peak)}, more than "
                    f"this computer's {export_budget.format_bytes(self._ram)}.\n"
                    "Use a larger Resolution value.")
                return
        super().accept()

    def get_params(self):
        return {
            'meshing_type': self._type_combo.currentIndex(),
            'cell_size': self._res_spin.value(),
            'decimate': self._decimate_check.isChecked(),
            'deduplicate': self._dedup_check.isChecked()
        }


FreeCADGui.addCommand('Fields_SDFToShape', experimental_command('Fields_SDFToShape', CommandFldSdfToShape()))
