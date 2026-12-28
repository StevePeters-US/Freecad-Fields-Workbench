# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/sdf_cam_tool.py

The CNC toolpath tool and its task panel: pick an operation and a tool from FreeCAD's CAM library,
generate it into a CAM Job, then the next one into the same Job. The toolpaths and the document
objects are core/cam/operations.py's; see commands/cmd_sdf_cam.py for the command.
"""

import html

import FreeCADGui
from PySide import QtCore, QtWidgets
from freecad.fields.core import fld_logger
from freecad.fields.core.cam import operations as ops
from freecad.fields.core.cam.bit_profile import stepover_to_scallop
from freecad.fields.core.cam.smoothing import _cusp_radius
from freecad.fields.core.cam.tool_library import suggest_feeds_speeds
from freecad.fields.core.fld_settings import get_model_tolerance
from freecad.fields.tools.fld_base import is_alive
from freecad.fields.tools.fld_sdf_tool_base import FldSdfToolBase
from freecad.fields.tools.sdf_cam_preview import SdfCamPreview
from freecad.fields.ui_helpers import (
    QT_TRANSLATE_NOOP, make_checkbox, make_double_spinbox, make_int_spinbox, rich_tooltip,
    set_param_key, show_info_dialog, show_task_panel, show_warning_dialog)

_CTX = "SdfCamTaskPanel"

_KINDS = ("cleanout", "smoothing", "profile", "flowline")
_KIND_LABELS = (
    QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Flat Cleanout (Roughing)"),
    QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Ball Smoothing (3D Finish)"),
    QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Z-Level Profile"),
    QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Cage Flowline 3D"),
)
_PATTERNS = ("offset", "zigzag_perimeter")
_DIRECTIONS = ("climb", "conventional")
_CUT_MODES = ("zigzag", "one_way")
_BOUNDARIES = ("silhouette", "stock_box")


def _tr(text):
    return QtWidgets.QApplication.translate(_CTX, text)


def _tip(text):
    return rich_tooltip(_CTX, text)


class SdfCamTaskPanel:
    """Task panel for the CNC operations. `tool` gives `obj`, `field` and `node_id`."""

    def __init__(self, tool):
        self.tool = tool
        self.generated_path = None
        self._specs = {}        # operation kind -> its ToolSpec
        self._values = {}       # operation kind -> its steps and feeds, while another one shows
        self._shown = None      # the operation kind the panel shows
        self._rows = []         # (kinds the row is for, label widget, field widget)
        self._jobs = []         # the Jobs in the combo, after "New CAM Job"
        self.form = QtWidgets.QWidget()
        self.form.setWindowTitle(_tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "SDF CNC Toolpath")))
        self._build()
        self._load_heights()
        self._refresh_jobs()
        self._on_operation_changed()

    # ── Layout ────────────────────────────────────────────────────────────────

    def _build(self):
        layout = QtWidgets.QVBoxLayout(self.form)
        top = QtWidgets.QFormLayout()
        self.operation_combo = self._combo("operation", _KIND_LABELS, QT_TRANSLATE_NOOP(
            "SdfCamTaskPanel", "What to cut.\nCleanout removes most of the material with a flat bit.\n"
            "Smoothing then finishes the surface with a ball bit.\n"
            "Profile follows the outline at each depth.\nFlowline needs a cage."))
        if not self._is_cage():
            self.operation_combo.removeItem(_KINDS.index("flowline"))
        self.operation_combo.currentIndexChanged.connect(self._on_operation_changed)
        top.addRow(_tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Operation:")), self.operation_combo)
        layout.addLayout(top)
        self._build_tool(layout)
        self._build_heights(layout)
        self._build_strategy(layout)
        self._build_output(layout)
        layout.addStretch()

    def _group(self, layout, title):
        box = QtWidgets.QGroupBox(_tr(title))
        form = QtWidgets.QFormLayout(box)
        layout.addWidget(box)
        return form

    def _combo(self, key, labels, tip):
        combo = QtWidgets.QComboBox()
        combo.addItems([_tr(t) for t in labels])
        combo.setToolTip(_tip(tip))
        return set_param_key(combo, key)

    def _mm(self, key, value, lo, hi, tip, step=0.1, decimals=2, suffix=" mm"):
        return make_double_spinbox(value, lo, hi, step=step, decimals=decimals, suffix=suffix,
                                   tooltip=_tip(tip), key=key)

    def _button(self, key, text, tip, slot):
        button = QtWidgets.QPushButton(_tr(text))
        button.setToolTip(_tip(tip))
        button.clicked.connect(slot)
        return set_param_key(button, key)

    def _row(self, form, kinds, label, widget):
        """A form row shown only for the operations in `kinds`."""
        lab = QtWidgets.QLabel(_tr(label))
        form.addRow(lab, widget)
        self._rows.append((kinds, lab, widget))
        return widget

    def _build_tool(self, layout):
        form = self._group(layout, QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Tool"))
        self.tool_label = QtWidgets.QLabel("")
        self.tool_label.setWordWrap(True)
        form.addRow(self.tool_label)
        buttons = QtWidgets.QHBoxLayout()
        buttons.addWidget(self._button(
            "pick_tool", QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Pick Tool…"),
            QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Picks the bit from FreeCAD's CAM tool library.\n"
                              "The step and feed values are set to suit it."), self._pick_tool))
        buttons.addWidget(self._button(
            "suggest_feeds", QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Suggest Feeds && Speeds"),
            QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Fills in the feeds and spindle speed FreeCAD suggests for this bit.\n"
                              "Needs presets on the bit, or a stock material in the job."), self._suggest_feeds))
        form.addRow(buttons)
        self.feed_spin = self._mm("feed_rate", 600.0, 1.0, 20000.0, QT_TRANSLATE_NOOP(
            "SdfCamTaskPanel", "How fast the bit moves while it cuts sideways, in mm/min."), 50.0, 0, " mm/min")
        form.addRow(_tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Feed Rate:")), self.feed_spin)
        self.plunge_spin = self._mm("plunge_feed", 150.0, 1.0, 10000.0, QT_TRANSLATE_NOOP(
            "SdfCamTaskPanel", "How fast the bit moves straight down into the material, in mm/min."), 10.0, 0, " mm/min")
        form.addRow(_tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Plunge Feed:")), self.plunge_spin)
        self.rpm_spin = make_int_spinbox(0, 0, 60000, step=500, suffix=" rpm", key="spindle_rpm", tooltip=_tip(
            QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Spindle speed written to the job, in turns per minute.\n"
                              "0 leaves it unset.")))
        form.addRow(_tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Spindle:")), self.rpm_spin)
        self.feeds_note = QtWidgets.QLabel("")
        self.feeds_note.setWordWrap(True)
        form.addRow(self.feeds_note)

    def _build_heights(self, layout):
        form = self._group(layout, QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Depths and Stock"))
        z = (-2000.0, 2000.0)
        self.start_spin = self._mm("start_depth", 0.0, *z, QT_TRANSLATE_NOOP(
            "SdfCamTaskPanel", "Height of the top of the stock, in mm.\nStarts at the top of the shape."), 1.0)
        self.final_spin = self._mm("final_depth", -5.0, *z, QT_TRANSLATE_NOOP(
            "SdfCamTaskPanel", "Lowest height the bit cuts to, in mm.\nStarts at the bottom of the shape."), 1.0)
        self.clearance_spin = self._mm("clearance_z", 10.0, *z, QT_TRANSLATE_NOOP(
            "SdfCamTaskPanel", "Height the bit travels at between cuts, in mm.\nKeep it above the stock and the clamps."), 1.0)
        self.margin_spin = self._mm("stock_margin", 0.0, 0.0, 500.0, QT_TRANSLATE_NOOP(
            "SdfCamTaskPanel", "How far the stock reaches past the shape on each side, in mm.\n"
            "0 is stock cut to the shape's own size.\n<b>Default:</b> 0 mm."), 1.0)
        for label, spin in ((QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Start Depth:"), self.start_spin),
                            (QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Final Depth:"), self.final_spin),
                            (QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Clearance Height:"), self.clearance_spin),
                            (QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Stock Margin:"), self.margin_spin)):
            form.addRow(_tr(label), spin)
            spin.valueChanged.connect(lambda *_: self._update_preview())

    def _build_strategy(self, layout):
        form = self._group(layout, QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Cutting"))
        clean, smooth, prof, flow = (("cleanout",), ("smoothing",), ("profile",), ("flowline",))
        self.pattern_combo = self._row(form, clean, QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Pattern:"), self._combo(
            "pattern", (QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Offset Pocket"),
                        QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Zigzag + Perimeter")),
            QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Offset follows the outline inward, ring by ring.\n"
                              "Zigzag runs back and forth, then once round the outline.")))
        self.direction_combo = self._row(form, clean, QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Cut Direction:"), self._combo(
            "cut_direction", (QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Climb"),
                              QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Conventional")),
            QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Climb leaves a cleaner edge.\n"
                              "Conventional suits a machine with backlash.")))
        self.scallop_spin = self._row(
            form, ("smoothing", "profile", "flowline"), QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Scallop Height:"),
            self._mm("scallop_height", 0.02, 0.001, 2.0, QT_TRANSLATE_NOOP(
                "SdfCamTaskPanel", "Height of the ridges left between passes, in mm. Sets Step Over in Ball Smoothing.\n"
                "<b>Lower:</b> smoother, slower.\n<b>Default:</b> 0.02 mm."), 0.005, 3))
        self.scallop_spin.valueChanged.connect(self._on_scallop_changed)
        self.step_over_spin = self._row(
            form, ("cleanout", "smoothing", "flowline"), QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Step Over:"),
            self._mm("step_over", 1.0, 0.01, 100.0, QT_TRANSLATE_NOOP(
                "SdfCamTaskPanel", "Sideways distance between passes, in mm.\n"
                "Starts at 45% of a flat bit's diameter."), 0.1, 3))
        self.step_over_spin.valueChanged.connect(self._on_step_over_changed)
        self.step_down_spin = self._row(
            form, ("cleanout", "profile"), QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Step Down:"),
            self._mm("step_down", 2.0, 0.01, 200.0, QT_TRANSLATE_NOOP(
                "SdfCamTaskPanel", "Depth of each layer, in mm.\nStarts at half the bit's diameter."), 0.5))
        self.leave_spin = self._row(
            form, ("cleanout", "smoothing"), QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Stock to Leave:"),
            self._mm("stock_to_leave", 0.5, 0.0, 50.0, QT_TRANSLATE_NOOP(
                "SdfCamTaskPanel", "Material left on every surface for a later pass, in mm.\n"
                "<b>Default:</b> 0.5 mm for cleanout, 0 for smoothing.")))
        self.ramp_spin = self._row(form, clean, QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Ramp Angle:"), self._mm(
            "ramp_angle", 3.0, 0.0, 45.0, QT_TRANSLATE_NOOP(
                "SdfCamTaskPanel", "Slope the bit enters the material at, in degrees.\n"
                "0 plunges straight down.\n<b>Default:</b> 3°."), 0.5, 1, "°"))
        self.angle_spin = self._row(form, smooth, QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Pass Angle:"), self._mm(
            "raster_angle", 0.0, 0.0, 180.0, QT_TRANSLATE_NOOP(
                "SdfCamTaskPanel", "Direction of the passes from X, in degrees.\nTurn it to follow the wood grain."), 5.0, 1, "°"))
        self.mode_combo = self._row(form, smooth, QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Cut Mode:"), self._combo(
            "cut_mode", (QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Zigzag"), QT_TRANSLATE_NOOP("SdfCamTaskPanel", "One Way")),
            QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Zigzag cuts in both directions.\n"
                              "One Way lifts and returns after each pass: slower, a more even finish.")))
        self.boundary_combo = self._row(form, smooth, QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Boundary:"), self._combo(
            "boundary", (QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Shape Outline"), QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Whole Stock")),
            QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Where the passes run: over the shape only, or over all of the stock.")))
        self.cross_check = self._row(form, smooth, "", make_checkbox(
            _tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Extra pass on steep walls")), checked=True, key="cross_pass",
            tooltip=_tip(QT_TRANSLATE_NOOP(
                "SdfCamTaskPanel", "Goes over steep walls a second time, crosswise, to take off the ridges.\n"
                "Turn it off to save time on blocky shapes: it can triple their cutting time.\n<b>Default:</b> on."))))
        self.finish_spin = self._row(form, prof, QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Finish Step:"), self._mm(
            "finish_step", 0.0, 0.0, 10.0, QT_TRANSLATE_NOOP(
                "SdfCamTaskPanel", "Depth of a last thin layer, in mm.\n0 leaves it out.")))
        self.adaptive_check = self._row(form, prof, "", make_checkbox(
            _tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Adaptive step down")), key="adaptive_step_down",
            tooltip=_tip(QT_TRANSLATE_NOOP(
                "SdfCamTaskPanel", "Uses thinner layers on shallow slopes, to keep to Scallop Height."))))
        self.min_down_spin = self._row(form, prof, QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Min Step Down:"), self._mm(
            "min_step_down", 0.2, 0.01, 10.0, QT_TRANSLATE_NOOP(
                "SdfCamTaskPanel", "Thinnest layer the adaptive step may use, in mm.\nNeeds Adaptive step down.")))
        self.min_down_spin.setEnabled(False)
        self.adaptive_check.toggled.connect(self.min_down_spin.setEnabled)
        self.max_pts_spin = self._row(form, prof, QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Max Curve Points:"), make_int_spinbox(
            200, 4, 1000, key="max_control_points", tooltip=_tip(QT_TRANSLATE_NOOP(
                "SdfCamTaskPanel", "Most points one outline may use.\nRaise it if Tolerance is not met."))))

    def _build_output(self, layout):
        form = self._group(layout, QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Output"))
        self.job_combo = self._combo("target_job", (), QT_TRANSLATE_NOOP(
            "SdfCamTaskPanel", "The FreeCAD CAM job the operation goes into.\n"
            "After the first operation it stays on that job, so the next one joins it."))
        form.addRow(_tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "CAM Job:")), self.job_combo)
        self.tolerance_spin = self._mm("tolerance", get_model_tolerance(), 0.001, 10.0, QT_TRANSLATE_NOOP(
            "SdfCamTaskPanel", "How closely the path follows the shape, in mm.\nStarts at the Model Tolerance setting."), 0.01, 3)
        form.addRow(_tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Tolerance:")), self.tolerance_spin)
        self.gouge_check = make_checkbox(
            _tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Check for gouges")), checked=True, key="check_gouging",
            tooltip=_tip(QT_TRANSLATE_NOOP(
                "SdfCamTaskPanel", "Tests the finished path against the shape and warns where the bit would cut into it.")))
        form.addRow("", self.gouge_check)
        self.generate_btn = self._button(
            "generate", QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Generate Operation"),
            QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Computes the toolpath and adds it to the CAM job, as one undo step."),
            self.do_generate)
        layout.addWidget(self.generate_btn)
        self.export_btn = self._button(
            "export_gcode", QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Export G-code…"),
            QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Saves the last operation as plain G-code.\n"
                              "For a machine's own dialect or several bits, post the job in the CAM workbench."),
            self.do_export)
        self.export_btn.setEnabled(False)
        layout.addWidget(self.export_btn)
        self.status = QtWidgets.QLabel("")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

    # ── State ─────────────────────────────────────────────────────────────────

    def _is_cage(self):
        from freecad.fields.core.sdf.sdf.cage import SdfCageField
        return isinstance(self.tool.field, SdfCageField)

    def kind(self):
        return _KINDS[max(0, self.operation_combo.currentIndex())]

    def _set_quietly(self, spin, value):
        spin.blockSignals(True)
        spin.setValue(value)
        spin.blockSignals(False)

    def _load_heights(self):
        self._box = ops.part_box(self.tool.field)
        h = ops.heights_of(self._box)
        self._set_quietly(self.start_spin, h["start_depth"])
        self._set_quietly(self.final_spin, h["final_depth"])
        self._set_quietly(self.clearance_spin, h["clearance_z"])
        self._update_preview()

    def _refresh_jobs(self, select=None):
        """List the document's CAM jobs, on `select` when it is among them, else as it was."""
        from freecad.fields.core.cam.job_bridge import list_document_jobs
        current = select if select is not None else self._job()
        self._jobs = list_document_jobs(getattr(self.tool.obj, "Document", None))
        self.job_combo.clear()
        self.job_combo.addItems([_tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "New CAM Job"))]
                                + [j.Label for j in self._jobs])
        self.job_combo.setCurrentIndex(self._jobs.index(current) + 1 if current in self._jobs else 0)

    def _job(self):
        """The Job picked in the combo; None for a new one."""
        i = self.job_combo.currentIndex()
        return self._jobs[i - 1] if 0 < i <= len(self._jobs) else None

    def params(self):
        """The panel's values, by core/cam/operations.py's names."""
        return {
            "start_depth": self.start_spin.value(), "final_depth": self.final_spin.value(),
            "clearance_z": self.clearance_spin.value(), "stock_margin": self.margin_spin.value(),
            "feed_rate": self.feed_spin.value(), "plunge_feed": self.plunge_spin.value(),
            "spindle_rpm": float(self.rpm_spin.value()), "tolerance": self.tolerance_spin.value(),
            "step_over": self.step_over_spin.value(), "step_down": self.step_down_spin.value(),
            "stock_to_leave": self.leave_spin.value(), "ramp_angle": self.ramp_spin.value(),
            "pattern": _PATTERNS[max(0, self.pattern_combo.currentIndex())],
            "cut_direction": _DIRECTIONS[max(0, self.direction_combo.currentIndex())],
            "scallop_height": self.scallop_spin.value(), "raster_angle": self.angle_spin.value(),
            "cut_mode": _CUT_MODES[max(0, self.mode_combo.currentIndex())],
            "boundary": _BOUNDARIES[max(0, self.boundary_combo.currentIndex())],
            "cross_pass": self.cross_check.isChecked(), "finish_step": self.finish_spin.value(),
            "adaptive": self.adaptive_check.isChecked(), "min_step_down": self.min_down_spin.value(),
            "max_ctrl_pts": self.max_pts_spin.value(),
        }

    def _update_preview(self):
        preview = getattr(self.tool, "preview", None)
        if preview is None:
            return
        p = {"start_depth": self.start_spin.value(), "final_depth": self.final_spin.value(),
             "stock_margin": self.margin_spin.value()}
        preview.update(*ops.stock_box(self._box, p), self.clearance_spin.value())

    # ── Operation, tool and the values that follow them ───────────────────────

    def _own_spins(self):
        """The values each operation keeps for itself."""
        return (self.step_over_spin, self.step_down_spin, self.leave_spin, self.feed_spin,
                self.plunge_spin, self.rpm_spin, self.scallop_spin)

    def _on_operation_changed(self, *_):
        kind = self.kind()
        if self._shown is not None:
            self._values[self._shown] = [s.value() for s in self._own_spins()]
        self._shown = kind
        for kinds, label, widget in self._rows:
            label.setVisible(kind in kinds)
            widget.setVisible(kind in kinds)
        if kind not in self._specs:
            self._specs[kind] = ops.default_tool(kind)
        self._use_tool(self._specs[kind])
        for spin, value in zip(self._own_spins(), self._values.get(kind, ())):
            self._set_quietly(spin, value)      # back to what the user left it at

    def _use_tool(self, spec):
        """Show `spec` as the operation's tool, and start its steps and feeds from it."""
        kind = self.kind()
        self._specs[kind] = spec
        self.tool_label.setText(f"<b>{html.escape(spec.label)}</b><br>{html.escape(spec.summary)}")
        start = ops.tool_params(kind, spec, self.scallop_spin.value())
        for key, spin in (("step_over", self.step_over_spin), ("step_down", self.step_down_spin),
                          ("stock_to_leave", self.leave_spin)):
            if key in start:
                self._set_quietly(spin, start[key])
        self._suggest_feeds()

    def _pick_tool(self):
        from freecad.fields.tools.cam_tool_picker import pick_tool
        spec = pick_tool(ops.KINDS[self.kind()][1], self.form)
        if spec is not None:
            self._use_tool(spec)

    def _suggest_feeds(self):
        kind = self.kind()
        fs = suggest_feeds_speeds(self._specs[kind], ops.KINDS[kind][2], job=self._job())
        for value, spin in ((fs.horiz_feed_mm_min, self.feed_spin), (fs.vert_feed_mm_min, self.plunge_spin)):
            if value:
                spin.setValue(value)
        if fs.spindle_rpm:
            self.rpm_spin.setValue(int(round(fs.spindle_rpm)))
        if fs.horiz_feed_mm_min:
            note = _tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Feeds from: {source}")).format(source=fs.source)
        else:
            note = _tr(QT_TRANSLATE_NOOP(
                "SdfCamTaskPanel", "No suggested feeds for this bit: check that the values above suit your machine."))
        self.feeds_note.setText(html.escape(note))

    def _on_scallop_changed(self, value):
        """In Ball Smoothing the scallop height and the step-over are one setting."""
        if self.kind() == "smoothing":
            self._set_quietly(self.step_over_spin,
                              ops.tool_params("smoothing", self._specs["smoothing"], value)["step_over"])

    def _on_step_over_changed(self, value):
        if self.kind() == "smoothing":
            self._set_quietly(self.scallop_spin,
                              stepover_to_scallop(_cusp_radius(self._specs["smoothing"].profile), value))

    # ── Generate and export ───────────────────────────────────────────────────

    def _progress(self, title):
        """(dialog, progress callback); the callback answers False once Cancel is pressed."""
        dialog = QtWidgets.QProgressDialog(title, _tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Cancel")), 0, 100, self.form)
        dialog.setWindowModality(QtCore.Qt.ApplicationModal)
        dialog.setMinimumDuration(300)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)

        def progress(done, total):
            dialog.setValue(int(100 * done / max(1, total)))
            return not dialog.wasCanceled()
        return dialog, progress

    def do_generate(self):
        kind, params = self.kind(), self.params()
        spec, field = self._specs[kind], self.tool.field
        label = _tr(_KIND_LABELS[_KINDS.index(kind)])
        dialog, progress = self._progress(_tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Computing {operation}…")).format(operation=label))
        hits = []
        try:
            path = ops.make_path(kind, field, self._box, spec, params, progress=progress)
            if path is not None and not path.Commands:
                raise ValueError(_tr(QT_TRANSLATE_NOOP(
                    "SdfCamTaskPanel", "there is nothing to cut with these depths and this bit")))
            if path is not None and self.gouge_check.isChecked():
                dialog.setLabelText(_tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Checking for gouges…")))
                hits = ops.gouges(kind, field, path, spec, params, progress=progress)
                path = None if hits is None else path
        except ValueError as e:
            self.status.setText(html.escape(f"{label}: {e}."))
            fld_logger.error(f"CNC {kind}: {e}")
            return
        except Exception as e:
            fld_logger.exception(f"CNC {kind} failed: {e}")
            self.status.setText(html.escape(_tr(QT_TRANSLATE_NOOP(
                "SdfCamTaskPanel", "{operation} failed; see the Report view.")).format(operation=label)))
            return
        finally:
            dialog.close()
        if path is None:
            self.status.setText(_tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Cancelled; nothing was added.")))
            return
        self.generated_path = path
        self.generate_btn.setEnabled(False)     # until the deferred commit has run
        QtCore.QTimer.singleShot(0, lambda: self._commit(kind, label, path, spec, params, hits))

    def _commit(self, kind, label, path, spec, params, hits):
        if not is_alive(self.tool.obj):     # its document closed, and this panel with it
            fld_logger.debug(f"CNC {kind}: the part has gone; nothing is added")
            return
        self.generate_btn.setEnabled(True)
        try:
            from freecad.fields.core.cam.job_bridge import list_document_jobs
            doc, job = self.tool.obj.Document, self._job()
            if job is not None and job not in list_document_jobs(doc):
                job = None      # deleted or undone since it was listed
            job, op = ops.add_to_document(doc, kind, self._box, path, spec, params,
                                          sdf=self.tool.obj, node_id=self.tool.node_id, job=job)
        except Exception as e:
            fld_logger.exception(f"CNC {kind}: the operation was not added: {e}")
            self.status.setText(html.escape(_tr(QT_TRANSLATE_NOOP(
                "SdfCamTaskPanel", "{operation} failed; see the Report view.")).format(operation=label)))
            return
        self._refresh_jobs(select=job)
        self.export_btn.setEnabled(True)
        text = _tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "{operation} added to {job}.")).format(
            operation=op.Label, job=job.Label if job is not None else doc.Label)
        if getattr(op, "CycleTime", ""):
            text += " " + _tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Cutting time about {time}.")).format(time=op.CycleTime)
        self.status.setText(html.escape(text))
        if hits:
            show_warning_dialog(
                self.form, _tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Gouge Warning")),
                _tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "The bit cuts into the shape in {n} place(s). "
                                      "The Report view lists them.")).format(n=len(hits)))

    def do_export(self):
        if not self.generated_path:
            return
        filename, _ = QtWidgets.QFileDialog.getSaveFileName(
            self.form, _tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Export G-code")), "",
            "G-code Files (*.gcode *.ngc);;All Files (*)")
        if not filename:
            return
        from freecad.fields.core.cam.job_bridge import export_cam_gcode
        try:
            export_cam_gcode(self.generated_path, filename)
        except OSError as e:
            fld_logger.exception(f"CNC: G-code not written: {e}")
            show_warning_dialog(self.form, _tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Export Error")),
                                html.escape(str(e)))
            return
        show_info_dialog(self.form, _tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "Export Successful")),
                         _tr(QT_TRANSLATE_NOOP("SdfCamTaskPanel", "G-code saved to {file}.")).format(
                             file=html.escape(filename)))

    # ── Task panel protocol ───────────────────────────────────────────────────

    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Close

    def reject(self):
        self.tool._dialog_open = False
        self.tool.cancel()
        return True

    def accept(self):
        self.tool._dialog_open = False
        self.tool.finish()
        return True


class SdfCamTool(FldSdfToolBase):
    """Holds the CNC panel, the part it cuts and the stock box in the view."""

    def __init__(self):
        super().__init__()
        self.obj = None
        self.field = None
        self.node_id = ""
        self.preview = None

    def get_command_id(self):
        return "Fields_SDFCamProfile"

    def _get_sdf_obj(self):
        return self.obj

    def start_cam_panel(self, obj, field, node_id=""):
        """Open the panel on `field`: the whole part `obj`, or its node `node_id`."""
        self.obj, self.field, self.node_id = obj, field, node_id or ""
        self._is_editing = True
        self.preview = SdfCamPreview(self.view)
        self.panel = SdfCamTaskPanel(self)
        if not show_task_panel(self.panel, FreeCADGui.getDocument(obj.Document.Name)):
            self.panel = None
            self.terminate()
            return
        self._dialog_open = True

    def finish(self):
        self._is_editing = False
        self.terminate()

    def terminate(self):
        if self.preview is not None:
            self.preview.cleanup()
            self.preview = None
        super().terminate()

    def update_preview(self):
        pass
