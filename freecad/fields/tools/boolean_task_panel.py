# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Task panel for the boolean Fuse/Cut/Common/XOR commands: internal edge radius and
edge-bevel table, with live viewport preview. An XOR is always sharp, so its panel only says so.

Split out of commands/cmd_boolean.py -- matches this codebase's own
convention (SculptBrushTaskPanel lives in tools/sculpt_brush_tool.py, not
commands/cmd_sculpt.py); cmd_boolean.py was the one commands/*.py file with a
TaskPanel class defined in commands/ at all.

`Bevel` MUST be imported at true module level here, not inside a function -- this
file's __init__/_on_add_bevel/reject all construct Bevel() from class-body scope,
where a function-local import elsewhere in a DIFFERENT function's scope is not
visible. Don't undo this by moving the import inside a method.
"""
import FreeCADGui
from PySide import QtWidgets, QtCore

from freecad.fields.core import fld_logger
from freecad.fields.core.input.fld_gui_utils import ExpressionDoubleSpinBox
from freecad.fields.core.sdf.sdf_rewriter import Bevel
from freecad.fields.core.graph.boolean_access import boolean_params, write_boolean_params
from freecad.fields.tools.fld_sdf_tool_base import ExpressionBindingMixin
from freecad.fields.ui_helpers import (
    QT_TRANSLATE_NOOP, rich_tooltip, set_param_key, make_double_spinbox, make_int_spinbox)


class BooleanTaskPanel(ExpressionBindingMixin):
    """
    Task panel for setting the internal edge radius and edge bevels with live viewport preview.
    Works for both creation (initial k=0) and editing (initial k=existing value). The radius
    box also takes `=<expression>` for `k`.
    """

    _XOR_NOTE = QT_TRANSLATE_NOOP("BooleanTaskPanel", "XOR edges are always sharp.")
    _LABEL = {
        "Fuse":          "Global Blend Radius (mm):",
        "Cut":     "Global Cutter Radius (mm):",
        "Common": "Global Blend Radius (mm):",
    }
    _TIP = {
        "Fuse": QT_TRANSLATE_NOOP(
            "BooleanTaskPanel",
            "Polynomial smooth-union blend width k in mm (blends where |b - a| < k, seam offset k/4).\n"
            "Values of k larger than the distance from an outer face to the other shape widen the part.\n"
            "0 leaves a sharp seam.\n<b>Default:</b> 0 mm.",
        ),
        "Cut": QT_TRANSLATE_NOOP(
            "BooleanTaskPanel",
            "Radius of the cavity's internal corners, in mm, like a corner-radius end mill leaves.\nThe rim where the cut meets the surface stays sharp.\nClamped to what the cutter can hold: 3 mm in a 4 mm slot gives a 2 mm stadium.\n0 leaves sharp corners.\n<b>Default:</b> 0 mm.",
        ),
        "Common": QT_TRANSLATE_NOOP(
            "BooleanTaskPanel",
            "Polynomial smooth-intersection blend width k in mm (blends where |b - a| < k, inward offset k/4).\n"
            "0 leaves a sharp intersection.\n<b>Default:</b> 0 mm.",
        ),
    }

    def __init__(self, operation, result_obj, graph_node_id, select_node):
        """Edits Boolean node graph_node_id of the SDF part result_obj; OK selects its
        node select_node. The caller has opened a document transaction and the panel owns
        it: accept commits it, reject aborts it.
        """
        from freecad.fields.core.graph.modifier_access import is_graph_object
        if not is_graph_object(result_obj):
            raise ValueError(f"{getattr(result_obj, 'Label', result_obj)!r} is not an "
                             f"SDF part")
        self._select_node   = select_node
        self._graph_node_id = graph_node_id
        self._operation     = operation
        self._result_obj    = result_obj

        params = boolean_params(result_obj, graph_node_id)
        if params is None:
            raise ValueError(f"{getattr(result_obj, 'Label', result_obj)!r} has no "
                             f"Boolean node {graph_node_id!r}")
        _, self._original_k, node_bevels = params
        self._bevels = [Bevel(id_a=int(b["id_a"]), id_b=int(b["id_b"]),
                              radius=float(b["radius"]), chamfer=float(b["chamfer"]))
                        for b in node_bevels]

        self.form = QtWidgets.QWidget()
        main_layout = QtWidgets.QVBoxLayout(self.form)
        main_layout.setContentsMargins(10, 10, 10, 10)

        # 80 ms debounce so rapid spin-box changes don't each trigger a rebuild
        self._preview_timer = QtCore.QTimer(self.form)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(80)
        self._preview_timer.timeout.connect(self._apply_preview)

        self._smooth_spin = None        # an XOR has no radius and no bevels
        if operation == "XOR":
            self.form.setWindowTitle("Boolean XOR")
            main_layout.addWidget(QtWidgets.QLabel(QtWidgets.QApplication.translate(
                "BooleanTaskPanel", self._XOR_NOTE)))
            main_layout.addStretch()
            return
        self.form.setWindowTitle(f"Boolean {operation} & Bevels")
        self._build_blend_controls(main_layout)

    def _build_blend_controls(self, main_layout):
        """The radius box and the edge-bevel table."""
        operation = self._operation
        form_layout = QtWidgets.QFormLayout()
        self._smooth_spin = ExpressionDoubleSpinBox()
        set_param_key(self._smooth_spin, "k")
        # A k set past 500 elsewhere (graph editor, api) must survive OK unedited.
        self._smooth_spin.setRange(0.0, max(500.0, float(self._original_k)))
        self._smooth_spin.setSingleStep(1.0)
        self._smooth_spin.setDecimals(1)
        self._smooth_spin.setValue(self._original_k)
        tip_image = "Fields_BooleanRadius.svg" if operation == "Fuse" else None
        tip = rich_tooltip("BooleanTaskPanel", self._TIP[operation], image=tip_image)
        self._smooth_spin.setToolTip(tip)
        form_layout.addRow(self._LABEL.get(operation, "Radius (mm):"), self._smooth_spin)
        main_layout.addLayout(form_layout)

        # Edge Bevels section
        bevel_group = QtWidgets.QGroupBox("Edge Bevels (Surface Pairs)")
        bevel_layout = QtWidgets.QVBoxLayout(bevel_group)

        self._bevel_table = QtWidgets.QTableWidget(0, 5)
        self._bevel_table.setHorizontalHeaderLabels(["Surface A", "Surface B", "R (mm)", "Chamfer", ""])
        header = self._bevel_table.horizontalHeader()
        header.setStretchLastSection(False)
        # The four data columns share the table's width; the delete column keeps its button's.
        for col in range(4):
            header.setSectionResizeMode(col, QtWidgets.QHeaderView.Stretch)
        header.setSectionResizeMode(4, QtWidgets.QHeaderView.ResizeToContents)
        self._bevel_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        bevel_layout.addWidget(self._bevel_table)

        # Controls to add new bevel
        add_layout = QtWidgets.QHBoxLayout()
        self._id_a_spin = make_int_spinbox(0, 0, 65534, key="bevel_a")
        self._id_a_spin.setPrefix("A: ")
        self._id_b_spin = make_int_spinbox(0, 0, 65534, key="bevel_b")
        self._id_b_spin.setPrefix("B: ")
        self._bev_rad_spin = make_double_spinbox(2.0, 0.1, 500.0, step=0.5, key="bevel_radius")
        self._bev_rad_spin.setPrefix("R: ")

        self._add_bev_btn = QtWidgets.QPushButton("Add Bevel")
        set_param_key(self._add_bev_btn, "add_bevel")
        self._add_bev_btn.clicked.connect(self._on_add_bevel)

        add_layout.addWidget(self._id_a_spin)
        add_layout.addWidget(self._id_b_spin)
        add_layout.addWidget(self._bev_rad_spin)
        bevel_layout.addLayout(add_layout)
        bevel_layout.addWidget(self._add_bev_btn)       # its own row: the three spin boxes fill the one above

        main_layout.addWidget(bevel_group)
        main_layout.addStretch()

        self._rebuild_bevel_table()

        self._smooth_spin.valueChanged.connect(lambda _: self._preview_timer.start())

        self.bind_expression(self._smooth_spin, "k")
        self.refresh_expressions()

    def _expression_target(self):
        """The Boolean node this panel edits, as a ModifierNodeAdapter. The panel is only ever
        built on an existing Boolean node (__init__ refuses a missing one; a new Boolean is
        created in the same transaction), so this is never None."""
        from freecad.fields.core.graph.modifier_access import ModifierNodeAdapter
        return ModifierNodeAdapter(self._result_obj, self._graph_node_id)

    def _after_expression_set(self, key):
        """An expression drives k now: the debounced preview recomputes with its value."""
        self._preview_timer.start()

    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def _rebuild_bevel_table(self):
        self._bevel_table.setRowCount(len(self._bevels))
        for row, b in enumerate(self._bevels):
            item_a = QtWidgets.QTableWidgetItem(str(b.id_a))
            item_b = QtWidgets.QTableWidgetItem(str(b.id_b))
            item_r = QtWidgets.QTableWidgetItem(f"{b.radius:.1f}")
            item_c = QtWidgets.QTableWidgetItem("Yes" if b.chamfer > 0.0 else "No")
            item_a.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsSelectable)
            item_b.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsSelectable)
            item_r.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsSelectable)
            item_c.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsSelectable)

            del_btn = QtWidgets.QPushButton("X")
            set_param_key(del_btn, f"bevels.delete.{row}")
            del_btn.setMaximumWidth(30)
            del_btn.clicked.connect(lambda _, r=row: self._on_delete_bevel(r))

            self._bevel_table.setItem(row, 0, item_a)
            self._bevel_table.setItem(row, 1, item_b)
            self._bevel_table.setItem(row, 2, item_r)
            self._bevel_table.setItem(row, 3, item_c)
            self._bevel_table.setCellWidget(row, 4, del_btn)

    def _on_add_bevel(self):
        ida = self._id_a_spin.value()
        idb = self._id_b_spin.value()
        rad = self._bev_rad_spin.value()
        if ida == idb:
            return
        self._bevels.append(Bevel(id_a=ida, id_b=idb, radius=rad, chamfer=0.0))
        self._rebuild_bevel_table()
        self._preview_timer.start()

    def _on_delete_bevel(self, row):
        if 0 <= row < len(self._bevels):
            self._bevels.pop(row)
            self._rebuild_bevel_table()
            self._preview_timer.start()

    # ------------------------------------------------------------------ preview

    def _apply_preview(self):
        if self._smooth_spin is None:
            return
        self._push_graph_preview(self._smooth_spin.value(), self._bevels)

    def _push_graph_preview(self, k, bevels):
        """Write k and bevels to the Boolean node, then send the branches that changed."""
        obj = self._result_obj
        try:
            write_boolean_params(obj, self._graph_node_id, k, bevels)
            obj.Proxy.get_sdf_field(obj)
            obj.Proxy.publish_branches(obj)
        except Exception as e:
            fld_logger.error(f"BooleanTaskPanel preview failed: {e}")

    # ------------------------------------------------------------------ accept / reject

    def accept(self):
        """OK: flush any pending debounced edit, select the start node, commit, and close."""
        self._preview_timer.stop()
        self._reset_expressions()
        self._apply_preview()
        FreeCADGui.Selection.clearSelection()
        doc = self._result_obj.Document
        FreeCADGui.Selection.addSelection(doc.Name, self._result_obj.Name, self._select_node)
        doc.commitTransaction()
        k = "" if self._smooth_spin is None else f" k={self._smooth_spin.value():.1f} mm"
        fld_logger.info(f"SDF {self._operation}:{k} OK")
        return True

    def reject(self):
        """Cancel: abort the transaction, which undoes the creation or the edits."""
        self._preview_timer.stop()
        self._reset_expressions()
        doc = self._result_obj.Document
        FreeCADGui.Selection.clearSelection()
        doc.abortTransaction()
        doc.recompute()
        from freecad.fields.core.render.fld_scene_voxel_renderer import FldSceneVoxelRenderer
        from freecad.fields.core.render.renderer_observers import register_missing_fields
        register_missing_fields(FldSceneVoxelRenderer.get_instance(), doc)
        return True
