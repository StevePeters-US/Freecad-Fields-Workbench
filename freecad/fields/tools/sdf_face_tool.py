# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import FreeCAD
import FreeCADGui
from PySide import QtWidgets
from freecad.fields.tools.fld_base import FldBase, recompute_later
from freecad.fields.tools.undo_reload import UndoReloadMixin
from freecad.fields.tools.fld_sdf_tool_base import ExpressionBindingMixin
from freecad.fields.core import fld_logger
from freecad.fields.core.graph.modifier_access import doc_step
from freecad.fields.core.input.fld_gui_utils import DynamicLimitSlider
from freecad.fields.ui_helpers import (
    QT_TRANSLATE_NOOP, rich_tooltip, make_checkbox, set_param_key, show_task_panel)

class SdfFaceTaskPanel:
    """Task panel for modifying the SDF face parameters."""
    def __init__(self, tool):
        self.tool = tool
        self.form = QtWidgets.QWidget()
        self.layout = QtWidgets.QVBoxLayout(self.form)
        self.layout.setContentsMargins(10, 10, 10, 10)

        # The panel shows only what the Fill node reads: tension, thickness and centred. Do not
        # re-add a widget here without a fill-node param that something reads. Tension
        # greys out on the flat curves whose fill never reaches the height-field solve.
        group = QtWidgets.QGroupBox("SDF Face Options")
        form_layout = QtWidgets.QFormLayout(group)
        self.layout.addWidget(group)

        # 1.0 = membrane (taut, creases into the boundary), 0.0 = thin plate (matches
        # the boundary slope and bulges). The plate takes many more relaxation sweeps,
        # so this re-solves rather than re-samples; see solve_boundary_height_field.
        self.tension_spin = DynamicLimitSlider(1.0, 0.0, 1.0, 0.05, 2, expressions=True, key="tension")
        self.tension_spin.valueChanged.connect(self._on_params_changed)
        # Kept as a handle so the label greys out with the slider; a lone greyed
        # control next to a black label reads as a glitch rather than as a state.
        self.tension_label = QtWidgets.QLabel("Tension:")
        form_layout.addRow(self.tension_label, self.tension_spin)

        self.thickness_spin = DynamicLimitSlider(0.1, 0.01, 100.0, 0.01, 2, expressions=True, key="thickness")
        self.thickness_spin.valueChanged.connect(self._on_params_changed)
        self.thickness_spin.setToolTip(rich_tooltip(
            "SdfFaceTaskPanel",
            QT_TRANSLATE_NOOP("SdfFaceTaskPanel", "Thickness of the filled slab in mm.\n<b>Default:</b> 0.1.")))
        form_layout.addRow("Thickness:", self.thickness_spin)

        self.centred_check = make_checkbox(
            "Centred",
            tooltip=rich_tooltip(
                "SdfFaceTaskPanel",
                QT_TRANSLATE_NOOP("SdfFaceTaskPanel", "Centre the slab on the patch instead of building it on one side.")),
            key="centred")
        self.centred_check.toggled.connect(self._on_params_changed)
        form_layout.addRow(self.centred_check)

        self.layout.addStretch()
        self.update_ui()

    def update_ui(self):
        """Show the tool's held values; writes nothing."""
        params = self.tool._params
        if not params:
            return
        for w in (self.tension_spin, self.thickness_spin, self.centred_check):
            w.blockSignals(True)
        self.tension_spin.setValue(float(params["tension"]))
        self.thickness_spin.setValue(float(params["thickness"]))
        self.centred_check.setChecked(bool(params["centred"]))
        for w in (self.tension_spin, self.thickness_spin, self.centred_check):
            w.blockSignals(False)

        self._sync_tension_enabled()

    def _sync_tension_enabled(self):
        """Tension only means something where a height field is actually solved.

        A flat curve is filled with an exact plane -- no relaxation runs, so the
        slider would move and the face would not. Grey it there rather than leave
        a control that silently does nothing, which is how Fill Type, Iterations
        and Center Offset came to be dropped from this panel.
        """
        from freecad.fields.core.objects.fld_curve_fill_geometry import curve_fill_is_planar
        from freecad.fields.core.graph.curve_access import curve_spline
        curve = self.tool.fill_curve()
        try:
            live = curve is None or not curve_fill_is_planar(curve_spline(curve))
        except Exception as e:
            fld_logger.debug(f"SdfFaceTaskPanel: planarity unknown ({e}); leaving Tension live")
            live = True

        for w in (self.tension_label, self.tension_spin):
            w.setEnabled(live)
        if live:
            tip = rich_tooltip(
                "SdfFaceTaskPanel",
                QT_TRANSLATE_NOOP(
                    "SdfFaceTaskPanel",
                    "Balance between membrane and thin-plate bending.\n1.0 is taut membrane (creases into boundary); 0.0 is thin plate (follows boundary slope and bulges).\n<b>Default:</b> 1.0.",
                ),
            )
        else:
            tip = rich_tooltip(
                "SdfFaceTaskPanel",
                QT_TRANSLATE_NOOP(
                    "SdfFaceTaskPanel",
                    "Curve is planar, so its fill is an exact flat plane with no height field to tension. Lift curve vertices out of plane to enable.",
                ),
            )
        self.tension_spin.setToolTip(tip)
        self.tension_label.setToolTip(self.tension_spin.toolTip())

    def _on_params_changed(self):
        self.tool.set_params(tension=float(self.tension_spin.value()),
                             thickness=float(self.thickness_spin.value()),
                             centred=bool(self.centred_check.isChecked()))

    def accept(self):
        self.tool._dialog_open = False
        self.tool.finish()
        return True

    def reject(self):
        self.tool._dialog_open = False
        self.tool.cancel()
        return True


class SdfFaceEditTool(ExpressionBindingMixin, UndoReloadMixin, FldBase):
    """Edits a Fill node of the SDF part: tension,
    thickness and centred. A panel change is drawn through preview_graph and writes
    nothing; OK writes the node once, as one "Edit Fill" undo step, and selects the node
    again; Cancel drops the preview. `_sdf` and `_node_id` are what resolve_command_node
    reads while the tool runs."""

    def get_command_id(self):
        return "Fields_EditObject"

    def get_handled_types(self):
        return ["Fill"]

    def __init__(self):
        super().__init__()
        self._sdf = None
        self._node_id = None
        self._is_editing = False
        self._original_params = None   # the node's values when the edit began
        self._params = None            # the values the panel shows and the preview draws

    def edit_node(self, sdf, node_id):
        """Open the panel on Fill node `node_id` of `sdf`. Logs and does nothing when it is not
        a Fill node; terminates when the panel cannot show."""
        from freecad.fields.core.graph.fill_access import node_fill_params
        params = node_fill_params(sdf, node_id)
        if not params:
            fld_logger.warn(f"SdfFaceEditTool.edit_node: {node_id!r} is not a Fill node of "
                            f"{getattr(sdf, 'Label', '?')!r}; nothing to edit.")
            return
        self.doc = sdf.Document
        self._sdf, self._node_id = sdf, node_id
        self._is_editing = True
        self._original_params = dict(params)
        self._params = dict(params)
        self._mark_undo_base(self.doc)   # Cancel undoes an expression step typed in this session
        self.panel = SdfFaceTaskPanel(self)
        self._bind_panel_expressions()
        gui_doc = FreeCADGui.getDocument(self.doc.Name)
        if not show_task_panel(self.panel, gui_doc):
            self.panel = None
            self.terminate()
            return
        self._dialog_open = True
        self._install_undo_observer()
        fld_logger.info(f"SdfFaceEditTool: editing fill node {node_id} of {sdf.Label}")

    def _bind_panel_expressions(self):
        """Let Tension and Thickness take `=<expression>`, then show the node's driven state."""
        self.bind_expression(self.panel.tension_spin, "tension")
        self.bind_expression(self.panel.thickness_spin, "thickness")
        self.refresh_expressions()

    def _expression_target(self):
        """The ModifierNodeAdapter of the Fill node this tool edits, or None."""
        from freecad.fields.core.graph.fill_access import node_fill
        from freecad.fields.core.graph.modifier_access import ModifierNodeAdapter
        if self._sdf is None or node_fill(self._sdf, self._node_id) is None:
            return None
        return ModifierNodeAdapter(self._sdf, self._node_id)

    def _after_expression_set(self, key):
        """An expression was stored on the node: draw it. The held values are unchanged (a driven
        key's stored number stays), so only the preview is redrawn."""
        self._preview()

    def fill_curve(self):
        """The curve the edited node fills, or None."""
        from freecad.fields.core.graph.fill_access import node_fill_curve
        if self._sdf is None:
            return None
        return node_fill_curve(self._sdf, self._node_id)

    def set_params(self, **params):
        """The panel's change: hold `params` (FILL_KEYS only; others are ignored) and draw the
        node with them, writing nothing. Returns whether the held values changed."""
        from freecad.fields.core.graph.fill_access import FILL_KEYS
        if self._params is None:
            return False
        new = dict(self._params, **{k: v for k, v in params.items() if k in FILL_KEYS})
        if new == self._params:
            return False
        self._params = new
        self._preview()
        return True

    def _preview(self):
        """Draw the held values through the SDF's branch build; writes no property."""
        from freecad.fields.core.graph.fill_access import graph_with_fill
        sdf = self._sdf
        if sdf is None or not sdf.Document:
            return
        _graph, new = graph_with_fill(sdf, self._node_id, **self._params)
        sdf.Proxy.preview_graph(sdf, new)
        if self.view:
            self.view.redraw()

    def restore_original(self):
        """Cancel: the node was never written; drop the preview when one was drawn."""
        sdf = self._sdf
        if (sdf is None or not sdf.Document or self._params is None
                or self._params == self._original_params):
            return
        sdf.Proxy.drop_preview(sdf)
        if self.view:
            self.view.redraw()

    def cancel(self):
        """Cancel: drop the preview and undo this session's own steps (an expression typed into
        Tension or Thickness is stored at once, as its own step), as the modifier tools do."""
        if getattr(self, "_terminated", False):
            return               # FreeCAD rejects the panel after the tool has ended
        self._is_editing = False   # the undo observer must not reload the panel while undoing
        sdf = self._sdf
        doc = getattr(sdf, "Document", None)
        undone = (doc is not None and getattr(self, "_undo_base", None) is not None
                  and len(getattr(doc, "UndoNames", None) or ()) > self._undo_base)
        if undone:
            self._undo_to_base(doc)
            sdf.Proxy.drop_preview(sdf)
            recompute_later(doc)
        super().cancel()

    def _do_terminate(self):
        """Forget the bound widgets, remove the undo observer, then the usual clean-up (which
        closes the panel). Finish and Cancel both end here."""
        self._reset_expressions()
        self._remove_undo_observer()
        super()._do_terminate()

    def _reload_after_undo(self):
        """An undo or redo landed: show the node's values again. When the undo removed the
        node, close the tool."""
        if not self._is_editing:
            return
        from freecad.fields.core.graph.fill_access import node_fill_params
        from freecad.fields.core.graph.sdf_parts import still_in_document
        sdf = self._sdf
        params = node_fill_params(sdf, self._node_id) if still_in_document(sdf) else None
        if not params:
            self._is_editing = False
            self.terminate()
            return
        self._original_params = dict(params)
        self._params = dict(params)
        if self.panel is not None:
            self.panel.update_ui()
            self.refresh_expressions()
        sdf.Proxy.drop_preview(sdf)
        if self.view:
            self.view.redraw()

    def finish(self):
        """OK: write the held values as one "Edit Fill" undo step when they differ from the
        start, recompute the SDF, end the tool, and select the node again. A failed write
        leaves the tool open."""
        from freecad.fields.core.graph.fill_access import write_node_fill
        sdf, node_id = self._sdf, self._node_id
        doc = getattr(sdf, "Document", None)
        if (doc is not None and self._params is not None
                and self._params != self._original_params):
            try:
                with doc_step(doc, "Edit Fill"):
                    write_node_fill(sdf, node_id, **self._params)
            except Exception as e:
                # doc_step aborted the step, so nothing changed. Stay open with the held
                # values: OK can be pressed again, Cancel ends the tool.
                fld_logger.error(f"Edit Fill: the fill could not be written; nothing changed ({e})")
                return
            doc.recompute([sdf])
            if self.view:
                self.view.redraw()
        self._is_editing = False
        self.terminate()
        if doc is not None and node_id:
            FreeCADGui.Selection.clearSelection()
            FreeCADGui.Selection.addSelection(doc.Name, sdf.Name, node_id)

    def update_preview(self):
        pass

    def handle_click(self, event_dict):
        return True
