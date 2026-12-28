# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/primitive_panel.py

Task panel UI for SDF primitive creation/editing: QuantityLineEdit (a
mouse-wheel-adjustable unit-aware line edit) and PrimitiveTaskPanel (the
transform/parameters form shown while a PrimitiveCreatorBase tool is active).
"""
import re
import FreeCAD
from PySide import QtCore, QtWidgets
from freecad.fields.core import fld_logger
from freecad.fields.core.input.fld_gui_utils import show_driven
from freecad.fields.ui_helpers import set_param_key


class QuantityLineEdit(QtWidgets.QLineEdit):
    """A unit-aware line edit that also takes `=<expression>`.

    Mirrors the expression API of `ExpressionDoubleSpinBox`: `expressionTyped(text)` when an "="
    text is finished, `expressionCleared(v)` when a USER edit puts a plain number into a driven
    box (a programmatic `setText`/`setDriven` never clears it), `setDriven`/`isDriven`.
    """

    expressionTyped = QtCore.Signal(str)
    expressionCleared = QtCore.Signal(float)

    _expr_action = None    # FreeCAD's f(x) action while driven; see show_driven
    _driven = False
    _expr_event = False    # the current editingFinished was an "=" text
    _user_edit = False     # set by `textEdited` (typing) and the wheel; never by `setText`
    _free_tip = ""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.step = 1.0
        # Connected first, so these run before any owner's slots on the same signals.
        self.textEdited.connect(self._on_text_edited)
        self.editingFinished.connect(self._on_editing_finished)

    def lineEdit(self):
        """`show_driven` marks the box's line edit; for this widget that is itself."""
        return self

    def value(self):
        """The text as a number in mm; 0.0 when it is not a quantity (an "=" text)."""
        try:
            return float(FreeCAD.Units.Quantity(self.text()).Value)
        except Exception:
            return 0.0

    def isDriven(self):
        return self._driven

    def setDriven(self, text, value=None):
        """Mark the box driven by `text` showing `value` (mm), or (falsy `text`) free again.
        Emits nothing; the box stays editable."""
        if text and not self._driven:
            self._free_tip = self.toolTip()
        show_driven(self, text)
        if not text:
            self.setToolTip(self._free_tip)
        self._driven = bool(text)
        if value is not None:
            self.blockSignals(True)
            try:
                self.setText(f"{value:.2f} mm")
            finally:
                self.blockSignals(False)

    def _on_text_edited(self, _text=None):
        self._user_edit = True

    def _on_editing_finished(self):
        user, self._user_edit = self._user_edit, False
        self._expr_event = False
        text = self.text().strip()
        if text.startswith("="):
            # The binder replaces this text by the value; an owner's later slot on this same
            # editingFinished reads `_expr_event` to know it is not a number to apply.
            self._expr_event = True
            if len(text) > 1:
                self.expressionTyped.emit(text)
            return
        if self._driven and user:
            # Only a user edit frees the box; the binder hears the expression go first.
            self.expressionCleared.emit(self.value())
            self.setDriven(None)

    def wheelEvent(self, event):
        if self.isReadOnly():
            event.accept()
            return
        # angleDelta is the PySide6/Qt6 API; fallback to legacy delta() for Qt5
        try:
            dy = event.angleDelta().y()
        except AttributeError:
            dy = event.delta()
        if dy == 0:
            event.ignore()
            return
        try:
            q = FreeCAD.Units.Quantity(self.text())
            val = q.Value
            val += self.step if dy > 0 else -self.step
            unit_str = (q.getUserPreferred()[2] if hasattr(q, "getUserPreferred") else None) or "mm"
            self.setText(f"{val:.2f} {unit_str}")
            self._user_edit = True
            self.editingFinished.emit()
        except (ValueError, AttributeError) as e:
            fld_logger.warn(f"QuantityLineEdit.wheelEvent: Failed to parse/update quantity: {e}")
        # Always accept to prevent parent scroll area from stealing the event
        event.accept()


def _creator_params(creator):
    """The sizes to show: the tool's, or before its first click the defaults with any typed
    ones. {} when it has neither."""
    params = creator.get_parameters()
    if not params and hasattr(creator, "unplaced_parameters"):
        params = creator.unplaced_parameters()
    return params


class PrimitiveTaskPanel:
    """Task panel for SDF primitives (both creation and edit modes)."""
    def __init__(self, creator):
        self.creator = creator
        from PySide import QtWidgets, QtCore
        self.form = QtWidgets.QWidget()
        self.layout = QtWidgets.QVBoxLayout(self.form)
        self.layout.setContentsMargins(10, 10, 10, 10)

        self._build_ui()
        self.update_ui()

    def _build_ui(self):
        from PySide import QtWidgets, QtCore
        # Transform Group
        self.transform_group = QtWidgets.QGroupBox("Transform")
        t_layout = QtWidgets.QFormLayout(self.transform_group)
        self.pos_x = set_param_key(QuantityLineEdit(), "position.x")
        self.pos_y = set_param_key(QuantityLineEdit(), "position.y")
        self.pos_z = set_param_key(QuantityLineEdit(), "position.z")

        self.pos_x.editingFinished.connect(self._on_pos_changed)
        self.pos_y.editingFinished.connect(self._on_pos_changed)
        self.pos_z.editingFinished.connect(self._on_pos_changed)

        t_layout.addRow("X:", self.pos_x)
        t_layout.addRow("Y:", self.pos_y)
        t_layout.addRow("Z:", self.pos_z)
        self.layout.addWidget(self.transform_group)

        # Params Group
        self.params_group = QtWidgets.QGroupBox("Parameters")
        self.p_layout = QtWidgets.QFormLayout(self.params_group)
        self.layout.addWidget(self.params_group)

        self.param_inputs = {}
        self.edges_group = None     # built on first need (`_update_edges_ui`)

        # Buttons the creator offers (`panel_actions`); filled by `_sync_actions`.
        self.actions_widget = QtWidgets.QWidget()
        self.actions_layout = QtWidgets.QVBoxLayout(self.actions_widget)
        self.actions_layout.setContentsMargins(0, 0, 0, 0)
        self.layout.addWidget(self.actions_widget)
        self._actions_key = ()

        self.layout.addStretch()

    def _build_edges_group(self):
        """The "Edges" group (`EdgeEditMixin`): the picked edges' summary, Kind, Size,
        Clear blend and the clamp message. Shown only while the tool has edges."""
        from freecad.fields.core.sdf import sdf_edge_blend as eb
        from freecad.fields.tools.edge_edit import KIND_LABELS
        from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, make_double_spinbox, rich_tooltip
        ctx = "PrimitiveTaskPanel"
        self.edges_group = QtWidgets.QGroupBox("Edges")
        layout = QtWidgets.QVBoxLayout(self.edges_group)
        self.edge_summary_label = QtWidgets.QLabel()
        self.edge_summary_label.setWordWrap(True)
        layout.addWidget(self.edge_summary_label)

        form = QtWidgets.QFormLayout()
        self.edge_kind_combo = set_param_key(QtWidgets.QComboBox(), "edges.kind")
        for kind in eb.BLEND_KINDS:
            self.edge_kind_combo.addItem(KIND_LABELS[kind], kind)
        self.edge_kind_combo.setToolTip(rich_tooltip(ctx, QT_TRANSLATE_NOOP(
            "PrimitiveTaskPanel",
            "Fillet rounds the selected edges; Bevel cuts them flat at 45 degrees.")))
        self.edge_kind_combo.currentIndexChanged.connect(self._on_edge_kind)
        form.addRow("Kind:", self.edge_kind_combo)
        self.edge_size_spin = make_double_spinbox(
            0.0, 0.0, 1000.0, step=0.5, decimals=2, suffix=" mm",
            tooltip=rich_tooltip(ctx, QT_TRANSLATE_NOOP(
                "PrimitiveTaskPanel",
                "Fillet radius or bevel size of every selected edge. 0 leaves them sharp.\n"
                "Each edge allows at most half its shorter face; a larger value is clamped.")),
            key="edges.size")
        self.edge_size_spin.setKeyboardTracking(False)   # one undo step per committed value
        self.edge_size_spin.valueChanged.connect(self._on_edge_size)
        form.addRow("Size:", self.edge_size_spin)
        layout.addLayout(form)

        self.edge_clear_btn = set_param_key(QtWidgets.QPushButton("Clear blend"), "edges.clear")
        self.edge_clear_btn.setToolTip(rich_tooltip(ctx, QT_TRANSLATE_NOOP(
            "PrimitiveTaskPanel", "Makes the selected edges sharp again.")))
        self.edge_clear_btn.clicked.connect(self._on_edge_clear)
        layout.addWidget(self.edge_clear_btn)

        self.edge_clamp_label = QtWidgets.QLabel()
        self.edge_clamp_label.setWordWrap(True)
        layout.addWidget(self.edge_clamp_label)
        self.layout.insertWidget(self.layout.indexOf(self.params_group) + 1, self.edges_group)

    def _on_edge_kind(self, _index):
        from freecad.fields.core.sdf import sdf_edge_blend as eb
        kind = self.edge_kind_combo.currentData()
        if kind in eb.BLEND_KINDS:
            self.creator.set_kind(kind)
            self.update_ui()

    def _on_edge_size(self, value):
        self.show_edge_clamped(self.creator.set_blend(self.creator._kind, value))
        self.update_ui()

    def _on_edge_clear(self):
        self.creator.clear_blend()
        self.show_edge_clamped([])
        self.update_ui()

    def show_edge_clamped(self, names):
        """Say which edges a size was clamped on ([] clears the message)."""
        if not names:
            self.edge_clamp_label.setText("")
            return
        sizes = ", ".join(f"{n} ({self.creator.blend_of(n)[1]:.2f} mm)" for n in names)
        self.edge_clamp_label.setText(f"Clamped to the largest size the edge allows: {sizes}")

    def _update_edges_ui(self):
        """Show the group while the tool has edges and refresh it, signals blocked."""
        from freecad.fields.tools.edge_edit import KIND_LABELS
        creator = self.creator
        has_edges = bool(getattr(creator, "edge_names", lambda: [])())
        if self.edges_group is None:
            if not has_edges:
                return          # a creator without edges never gets the group (or its buttons)
            self._build_edges_group()
        self.edges_group.setVisible(has_edges)
        if not has_edges:
            return
        s = creator.selection_summary()
        if s["count"] == 0:
            text = ("Click an edge to pick it. Shift-click adds or removes one. "
                    "Right-click for Fillet or Bevel.")
        else:
            kind = {"mixed": "mixed kinds", None: "sharp"}.get(s["kind"], KIND_LABELS.get(s["kind"]))
            size = "mixed sizes" if s["size"] is None else f"{s['size']:.2f} mm"
            text = f"{s['count']} edge(s) selected: {kind}, {size}"
        self.edge_summary_label.setText(text)
        for w in (self.edge_kind_combo, self.edge_size_spin, self.edge_clear_btn):
            w.setEnabled(s["count"] > 0)
        was_k = self.edge_kind_combo.blockSignals(True)
        was_s = self.edge_size_spin.blockSignals(True)
        try:
            idx = self.edge_kind_combo.findData(creator._kind)
            if idx >= 0:
                self.edge_kind_combo.setCurrentIndex(idx)
            if not self.edge_size_spin.hasFocus():   # a value being typed stays
                self.edge_size_spin.setValue(creator._active_size())
        finally:
            self.edge_kind_combo.blockSignals(was_k)
            self.edge_size_spin.blockSignals(was_s)

    @staticmethod
    def _set_value(line_edit, value):
        """Write a mm value without emitting signals, leaving a field being typed in alone."""
        if line_edit is None or line_edit.hasFocus():
            return
        line_edit.blockSignals(True)
        line_edit.setText(f"{value:.2f} mm")
        line_edit.blockSignals(False)

    def update_ui(self):
        """Refresh every field from the tool's live state (called on each preview frame)."""
        origin = self._creator_origin()
        self._set_value(self.pos_x, origin.x)
        self._set_value(self.pos_y, origin.y)
        self._set_value(self.pos_z, origin.z)

        # Creators anchored to a linked curve/surface show their position read-only.
        editable = getattr(self.creator, "SUPPORTS_ORIGIN_EDIT", True)
        for le in (self.pos_x, self.pos_y, self.pos_z):
            if le.isReadOnly() != (not editable):
                le.setReadOnly(not editable)

        self._update_params_ui()
        self._update_edges_ui()
        self._sync_actions()

    def _sync_actions(self):
        """Show one button per `creator.panel_actions()` entry (label, tooltip, handler);
        rebuilt only when the offered labels change, e.g. creation turning into edit."""
        from PySide import QtWidgets
        offered = getattr(self.creator, "panel_actions", lambda: [])()
        key = tuple(label for label, _tip, _handler in offered)
        if key == self._actions_key:
            return
        self._actions_key = key
        while self.actions_layout.count():
            item = self.actions_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        for label, tip, handler in offered:
            button = set_param_key(QtWidgets.QPushButton(label),
                                   "action." + re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_"))
            button.setToolTip(tip)
            button.clicked.connect(lambda _checked=False, h=handler: h())
            self.actions_layout.addWidget(button)
        self.actions_widget.setVisible(bool(offered))

    def _creator_origin(self):
        """World-space origin of the primitive being created/edited."""
        creator = self.creator
        if hasattr(creator, "get_origin"):
            return creator.get_origin()
        wp = getattr(creator, "working_plane", None)
        return FreeCAD.Vector(wp.Base) if wp else FreeCAD.Vector()

    def _update_params_ui(self):
        from PySide import QtWidgets, QtCore
        creator = self.creator
        if not hasattr(creator, "get_parameters") or not hasattr(creator, "set_parameters"):
            self.params_group.hide()
            return

        params = _creator_params(creator)
        if not params:
            # No geometry yet and no defaults — the fields would be blank, so hide
            # the group rather than show empty boxes.
            self.params_group.hide()
            return

        self.params_group.show()

        # Add new fields if needed
        added = False
        for key in params.keys():
            if key not in self.param_inputs:
                if isinstance(params[key], bool):       # a yes/no setting is a check box
                    from freecad.fields.ui_helpers import make_checkbox
                    box = make_checkbox(key, params[key], key=key)
                    box.toggled.connect(lambda _on, k=key: self._on_param_changed(k))
                    self.p_layout.addRow(box)
                    self.param_inputs[key] = box
                    added = True
                    continue
                le = set_param_key(QuantityLineEdit(), key)
                le.editingFinished.connect(lambda k=key: self._on_param_changed(k))
                if hasattr(creator, "bind_expression"):
                    creator.bind_expression(le, key)   # `=<expression>` drives this size
                self.p_layout.addRow(f"{key}:", le)
                self.param_inputs[key] = le
                added = True

        if added and hasattr(creator, "load_driven_sizes"):
            # An edited node whose sizes are driven: show the resolved sizes, marked.
            creator.load_driven_sizes()
            params = _creator_params(creator)

        # Update values
        for key, val in params.items():
            if isinstance(val, bool):
                box = self.param_inputs.get(key)
                was = box.blockSignals(True)
                box.setChecked(val)
                box.blockSignals(was)
                continue
            self._set_value(self.param_inputs.get(key), val)

        if added and hasattr(creator, "refresh_expressions"):
            creator.refresh_expressions()

    def _on_pos_changed(self):
        import FreeCAD
        creator = self.creator
        try:
            x = FreeCAD.Units.Quantity(self.pos_x.text()).Value
            y = FreeCAD.Units.Quantity(self.pos_y.text()).Value
            z = FreeCAD.Units.Quantity(self.pos_z.text()).Value
        except Exception as e:
            fld_logger.debug(f"Error parsing position formula: {e}")
            return
        try:
            creator.set_origin(FreeCAD.Vector(x, y, z))
            if getattr(creator, "_in_node_session", lambda: False)():
                creator._record_node_step(f"Edit {creator._primitive_name()}")
        except Exception as e:
            fld_logger.debug(f"PrimitiveTaskPanel._on_pos_changed: {e}")

    def _on_param_changed(self, key):
        import FreeCAD
        creator = self.creator
        if not hasattr(creator, "get_parameters") or not hasattr(creator, "set_parameters"):
            return

        le = self.param_inputs.get(key)
        if le is None:
            return
        params = _creator_params(creator)
        if isinstance(params.get(key), bool):
            val = le.isChecked()
        else:
            if getattr(le, "_expr_event", False):
                return   # an "=" finish: the box's expressionTyped went to the creator's binder
            try:
                val = FreeCAD.Units.Quantity(le.text()).Value
            except Exception as e:
                fld_logger.debug(f"Error parsing parameter formula: {e}")
                return
        params[key] = val
        try:
            # `changed` pins only the value the user typed, so during creation the
            # mouse keeps driving the remaining dimensions.
            creator.set_parameters(params, changed=key)
            if getattr(creator, "_in_node_session", lambda: False)():
                creator._record_node_step(f"Edit {creator._primitive_name()}")
        except Exception as e:
            fld_logger.debug(f"PrimitiveTaskPanel._on_param_changed({key}): {e}")
        self.update_ui()

    def accept(self):
        self.creator._dialog_open = False
        if hasattr(self.creator, 'finish'):
            self.creator.finish()
        else:
            self.creator.terminate()
        return True

    def reject(self):
        self.creator._dialog_open = False
        self.creator.cancel()
        return True

