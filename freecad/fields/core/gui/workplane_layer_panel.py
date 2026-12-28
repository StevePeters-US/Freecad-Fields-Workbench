# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Task panel for managing the 3D Workplane Layer Stack and 2.5D lock."""

from __future__ import annotations

import FreeCAD
import FreeCADGui
from PySide import QtWidgets

from freecad.fields.core import fld_logger
from freecad.fields.core.input.workplane_view_lock import WorkplaneViewLock
from freecad.fields.core.workplane_layer_stack import (
    WorkplaneFrame,
    get_active_layer_stack,
    remove_layer_workplane,
    spawn_layer_workplane,
)
from freecad.fields.ui_helpers import make_checkbox


class WorkplaneLayerStackPanel:
    """FreeCAD task panel for ``WorkplaneLayerStack``."""

    def __init__(self, stack=None, base_wp=None):
        self.stack = stack if stack is not None else get_active_layer_stack()
        self._base_placement = None
        self._wp_length = 100.0
        self._wp_width = 100.0

        if base_wp is None and hasattr(FreeCADGui, "Selection"):
            try:
                for obj in FreeCADGui.Selection.getSelection():
                    if getattr(getattr(obj, "Proxy", None), "is_fld_workplane", False):
                        base_wp = obj
                        break
            except Exception as exc:
                fld_logger.debug(f"[WorkplaneLayerStackPanel] selection check failed: {exc}")

        if base_wp is not None and hasattr(base_wp, "Placement"):
            self._base_placement = base_wp.Placement
            self.stack.base_frame = WorkplaneFrame.from_placement(base_wp.Placement)
            l_val = getattr(base_wp, "Length", 100.0)
            w_val = getattr(base_wp, "Width", 100.0)
            self._wp_length = float(l_val.Value if hasattr(l_val, "Value") else l_val)
            self._wp_width = float(w_val.Value if hasattr(w_val, "Value") else w_val)
            if self.stack.layers and not self.stack.layers[0].workplane_name:
                self.stack.layers[0].workplane_name = base_wp.Name
        self.form = QtWidgets.QWidget()
        self.form.setWindowTitle("Workplane Layer Stack")
        layout = QtWidgets.QVBoxLayout(self.form)

        self.layer_list = QtWidgets.QListWidget()
        layout.addWidget(self.layer_list)

        btn_row = QtWidgets.QHBoxLayout()
        self.add_btn = QtWidgets.QPushButton("Add Layer")
        self.remove_btn = QtWidgets.QPushButton("Remove Layer")
        btn_row.addWidget(self.add_btn)
        btn_row.addWidget(self.remove_btn)
        layout.addLayout(btn_row)

        self.lock_check = make_checkbox("2.5D View Lock", checked=self.stack.lock_2_5d)
        layout.addWidget(self.lock_check)

        self.add_btn.clicked.connect(self._on_add_layer)
        self.remove_btn.clicked.connect(self._on_remove_layer)
        self.layer_list.currentRowChanged.connect(self._on_row_changed)
        self.lock_check.toggled.connect(self._on_lock_toggled)

        self.refresh()

    def refresh(self) -> None:
        """Sync list widget and lock checkbox with ``self.stack``."""
        self.layer_list.blockSignals(True)
        self.layer_list.clear()
        for layer in self.stack.layers:
            self.layer_list.addItem(f"{layer.name} (z={layer.z_offset:.2f} mm)")
        self.layer_list.setCurrentRow(self.stack.active_index)
        self.layer_list.blockSignals(False)

        self.lock_check.blockSignals(True)
        self.lock_check.setChecked(bool(self.stack.lock_2_5d))
        self.lock_check.blockSignals(False)

    def _on_add_layer(self) -> None:
        layer = self.stack.add_layer(f"Layer {len(self.stack.layers) + 1}")
        idx = len(self.stack.layers) - 1
        self.stack.set_active(idx)
        doc = getattr(FreeCAD, "ActiveDocument", None)
        if doc is not None:
            spawn_layer_workplane(
                doc,
                layer,
                self.stack.layer_frame(idx),
                length=self._wp_length,
                width=self._wp_width,
                base_placement=self._base_placement,
            )
        self.refresh()

    def _on_remove_layer(self) -> None:
        if len(self.stack.layers) <= 1:
            return
        removed = self.stack.remove_layer(self.stack.active_index)
        doc = getattr(FreeCAD, "ActiveDocument", None)
        if doc is not None:
            remove_layer_workplane(doc, removed)
        self.refresh()

    def _on_row_changed(self, row: int) -> None:
        if 0 <= row < len(self.stack.layers):
            self.stack.set_active(row)
            if self.stack.lock_2_5d:
                WorkplaneViewLock.set_locked(True, self.stack, adopt=False)

    def _on_lock_toggled(self, checked: bool) -> None:
        if WorkplaneViewLock.set_locked(checked, self.stack, adopt=False) != bool(checked):
            self.refresh()

    def accept(self) -> bool:
        return True

    def reject(self) -> bool:
        return True
