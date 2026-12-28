# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/noise_tool.py

Edit tool and task panel for a Noise -> Displace pair.

The Add Noise command (`cmd_noise.py`) puts a Noise 3D node and a Displace node on the selected
branch; this tool edits the pair through `NoiseDisplaceAdapter` (the Displace node plus the noise
node feeding its Value or Vector socket). The universal gizmo moves and turns the noise node's
frame (`center`, `direction`, `roll`). A Displace whose Value comes from anything else has no
noise pair: the panel then shows the Displace section only, and there is no gizmo.
"""
import random

import FreeCAD
from PySide import QtCore, QtWidgets
from pivy import coin

from freecad.fields.core import fld_logger
from freecad.fields.core.graph.modifier_access import one_undo_step
from freecad.fields.core.graph.noise_access import NoiseDisplaceAdapter, visible_noise_params
from freecad.fields.core.input.fld_gui_utils import (
    CollapsibleSection, CompactVector3Widget, DynamicLimitSlider)
from freecad.fields.core.input.gizmo.transform import delta_rotation
from freecad.fields.core.sdf.sdf.displace import NOISE_COMBINE_MODES
from freecad.fields.core.sdf.sdf.noise_kernels import NOISE_MODES, NOISE_TYPES
from freecad.fields.core.sdf.sdf.noise_kernels.base import METRICS
from freecad.fields.core.sdf.value.noise_value import make_basis, roll_from_basis
from freecad.fields.tools.fld_base import DragTimerMixin
from freecad.fields.tools.fld_sdf_tool_base import DirectionGizmoMixin, FldSdfModifierToolBase
from freecad.fields.tools.modifiers import BaseModifierTaskPanel, block_signals
from freecad.fields.ui_helpers import (
    QT_TRANSLATE_NOOP, make_checkbox, make_double_spinbox, make_int_spinbox, rich_tooltip,
    set_param_key)

_METRIC_MINKOWSKI = METRICS.index("Minkowski")
_MAX_SEED = 2 ** 31 - 1
#: What the panel calls the stored combine modes: the Boolean buttons' names.
_COMBINE_LABELS = {"Intersect": "Common", "Union": "Fuse"}
_NOTE = "Value is wired in the graph editor"


def _tip(text):
    """A panel tooltip: `text` is the QT_TRANSLATE_NOOP-marked source."""
    return rich_tooltip("NoiseTaskPanel", text)


class NoiseTaskPanel(BaseModifierTaskPanel):
    """Noise, Displace and Frame sections for the Displace node `tool._target_obj` and its noise
    node. Every handler writes through the adapter's `apply` inside one undo step."""

    def __init__(self, tool):
        self.tool = tool
        self._rows = {}     # param key -> (label, widget): hidden and shown together
        self.form = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(self.form)
        layout.setContentsMargins(10, 10, 10, 10)

        self.noise_group = QtWidgets.QGroupBox("Noise")
        noise_form = QtWidgets.QFormLayout(self.noise_group)
        layout.addWidget(self.noise_group)
        self._build_noise(noise_form)

        self.displace_group = QtWidgets.QGroupBox("Displace")
        displace_form = QtWidgets.QFormLayout(self.displace_group)
        layout.addWidget(self.displace_group)
        self._build_displace(displace_form)

        self.frame_group = CollapsibleSection("Frame", expanded=False, key="section.frame")
        frame_form = self.frame_group.content_layout
        layout.addWidget(self.frame_group)
        self._build_frame(frame_form)

        self.note_label = QtWidgets.QLabel(_NOTE)
        self.note_label.setWordWrap(True)
        layout.insertWidget(0, self.note_label)

        layout.addStretch()
        self.update_ui()

    # ── building ─────────────────────────────────────────────────────────────

    def _row(self, form, key, text, widget):
        label = QtWidgets.QLabel(text)
        form.addRow(label, widget)
        self._rows[key] = (label, widget)

    def _slider(self, key, value, lo, hi, step, decimals, tip):
        s = DynamicLimitSlider(value=value, min_val=lo, max_val=hi, step=step, decimals=decimals,
                               key=key)
        s.setToolTip(tip)
        s.valueChanged.connect(self._on_changed)
        return s

    def _combo(self, key, items, tip, handler, current=0):
        """`current` is chosen before `handler` is connected: the handlers read the whole panel."""
        c = QtWidgets.QComboBox()
        set_param_key(c, key)
        c.addItems(list(items))
        c.setCurrentIndex(current if c.count() else -1)
        c.setToolTip(tip)
        c.currentIndexChanged.connect(handler)
        return c

    def _build_noise(self, form):
        self.dims_combo = self._combo(
            "dims", ["2D", "3D"],
            _tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
                 "2D stamps the pattern straight through the part along the arrow; 3D varies it with depth.\n"
                 "Switching keeps every value.\n<b>Default:</b> 3D.")),
            self._on_dims_changed, current=1)
        self._row(form, "dims", "Dimension:", self.dims_combo)

        self.type_combo = self._combo(
            "noise_type", list(NOISE_TYPES),
            _tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
                 "The noise pattern.\n<b>Default:</b> Perlin.")),
            self._on_type_changed)
        self._row(form, "noise_type", "Type:", self.type_combo)

        self.mode_combo = self._combo(
            "mode", [],
            _tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
                 "Which Voronoi feature or Wave profile to draw.\nRings needs 3D.")),
            self._on_mode_changed)
        self._row(form, "mode", "Mode:", self.mode_combo)

        self.metric_combo = self._combo(
            "metric", METRICS,
            _tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
                 "How Voronoi measures distance to a cell point.\n<b>Default:</b> Euclidean.")),
            self._on_metric_changed)
        self._row(form, "metric", "Metric:", self.metric_combo)

        self.exponent_spin = make_double_spinbox(
            2.0, 0.1, 16.0, step=0.5, decimals=2, key="exponent",
            tooltip=_tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
                 "The power of the Minkowski distance: 1 is Manhattan, 2 Euclidean.\n<b>Default:</b> 2.")))
        self.exponent_spin.valueChanged.connect(self._on_changed)
        self._row(form, "exponent", "Exponent:", self.exponent_spin)

        seed_row = QtWidgets.QWidget()
        seed_lay = QtWidgets.QHBoxLayout(seed_row)
        seed_lay.setContentsMargins(0, 0, 0, 0)
        self.seed_spin = make_int_spinbox(
            0, 0, _MAX_SEED, key="seed",
            tooltip=_tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
                 "Picks a different pattern of the same kind.\n<b>Default:</b> 0.")))
        self.seed_spin.valueChanged.connect(self._on_changed)
        seed_lay.addWidget(self.seed_spin, 1)
        self.seed_button = QtWidgets.QPushButton("\U0001F3B2")
        set_param_key(self.seed_button, "seed_random")
        self.seed_button.setToolTip(_tip(QT_TRANSLATE_NOOP("NoiseTaskPanel", "Picks a random seed.")))
        self.seed_button.clicked.connect(self._on_random_seed)
        seed_lay.addWidget(self.seed_button)
        self._row(form, "seed", "Seed:", seed_row)
        self.seed_row = seed_row

        self.scale_slider = self._slider(
            "scale", 10.0, 0.5, 200.0, 0.5, 2,
            _tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
                 "The size of one feature, in mm.\n<b>Lower:</b> finer, busier detail.\n"
                 "<b>Default:</b> 10 mm. <b>Typical:</b> 2-50 mm.")))
        self._row(form, "scale", "Scale (mm):", self.scale_slider)

        self.amp_slider = self._slider(
            "amplitude", 1.0, 0.0, 20.0, 0.1, 2,
            _tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
                 "The noise's height, in mm; the surface moves by up to this times Strength.\n"
                 "<b>Default:</b> 1 mm. <b>Typical:</b> 0.2-5 mm.")))
        self._row(form, "amplitude", "Amplitude (mm):", self.amp_slider)

        self.detail_slider = self._slider(
            "detail", 2.0, 0.0, 15.0, 0.1, 1,
            _tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
                 "The number of finer layers added on top; a fraction blends the last one in.\n"
                 "0 is one smooth layer.\n<b>Default:</b> 2. <b>Typical:</b> 0-6.")))
        self._row(form, "detail", "Detail:", self.detail_slider)

        self.roughness_slider = self._slider(
            "roughness", 0.5, 0.0, 1.0, 0.05, 2,
            _tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
                 "How strongly each finer layer counts. For Voronoi Smooth F1 it sets the smoothness.\n"
                 "<b>Default:</b> 0.5.")))
        self._row(form, "roughness", "Roughness:", self.roughness_slider)

        self.lacunarity_slider = self._slider(
            "lacunarity", 2.0, 1.0, 4.0, 0.1, 2,
            _tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
                 "How much finer each layer is than the one before.\n<b>Default:</b> 2.")))
        self._row(form, "lacunarity", "Lacunarity:", self.lacunarity_slider)

        self.distortion_slider = self._slider(
            "distortion", 0.0, 0.0, 2.0, 0.05, 2,
            _tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
                 "Warps the pattern with more noise, in units of Scale.\n0 turns it off.\n"
                 "<b>Default:</b> 0.")))
        self._row(form, "distortion", "Distortion:", self.distortion_slider)

        self.randomness_slider = self._slider(
            "randomness", 1.0, 0.0, 1.0, 0.05, 2,
            _tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
                 "How far Voronoi cell points stray from a regular grid.\n0 is a perfect grid.\n"
                 "<b>Default:</b> 1.")))
        self._row(form, "randomness", "Randomness:", self.randomness_slider)

        self.offset_slider = self._slider(
            "offset", 0.0, -2.0, 2.0, 0.05, 2,
            _tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
                 "Shifts the value before each layer is combined (Ridged, Hybrid, Hetero).\n"
                 "<b>Default:</b> 0.")))
        self._row(form, "offset", "Offset:", self.offset_slider)

        self.gain_slider = self._slider(
            "gain", 1.0, 0.0, 4.0, 0.1, 2,
            _tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
                 "Scales how much one layer feeds the next (Ridged, Hybrid, Hetero).\n"
                 "<b>Default:</b> 1.")))
        self._row(form, "gain", "Gain:", self.gain_slider)

    def _build_displace(self, form):
        self.strength_slider = self._slider(
            "strength", 1.0, -10.0, 10.0, 0.1, 2,
            _tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
                 "Multiplies the noise before it moves the surface.\nNegative pushes the other way.\n"
                 "<b>Default:</b> 1.")))
        self._row(form, "strength", "Strength:", self.strength_slider)

        self.slide_check = make_checkbox(
            "Slide sideways", checked=False, key="slide",
            tooltip=_tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
                 "Moves the surface in all three directions by three noise values, not along the arrow only.")))
        self.slide_check.toggled.connect(self._on_changed)
        form.addRow("", self.slide_check)
        self._rows["slide"] = (None, self.slide_check)

        self.combine_combo = self._combo(
            "combine_mode", [_COMBINE_LABELS.get(m, m) for m in NOISE_COMBINE_MODES],
            _tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
                 "Displace moves the surface along the noise direction, so faces parallel to it "
                 "stay flat.\nOffset moves every face along its own normal: texture for curved "
                 "sides.\nCut, Common and Fuse combine the part with the noise as a solid, to "
                 "carve or add foam and caves.\n<b>Default:</b> Displace.")),
            self._on_combine_changed)
        self._row(form, "combine_mode", "Combine:", self.combine_combo)

        self.threshold_slider = self._slider(
            "threshold", 0.0, -5.0, 5.0, 0.1, 2,
            _tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
                 "The noise level, in mm, where the combined surface lies.\n"
                 "Needs Combine other than Displace.\n<b>Default:</b> 0.")))
        self._row(form, "threshold", "Threshold:", self.threshold_slider)

        self.smooth_slider = self._slider(
            "smooth_k", 0.0, 0.0, 10.0, 0.1, 2,
            _tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
                 "Blends the part and the noise over this distance, in mm.\n0 is a sharp join.\n"
                 "Needs Combine Cut, Common or Fuse.\n<b>Default:</b> 0.")))
        self._row(form, "smooth_k", "Smooth k:", self.smooth_slider)

    def _build_frame(self, form):
        self.center_vec = CompactVector3Widget(step=1.0, decimals=3, key="center", label="Center",
                                               suffix=" mm")
        self.center_vec.setToolTip(_tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
            "Where the pattern is centred, in mm. The gizmo moves it.")))
        self.center_vec.valuesChanged.connect(lambda *_: self._on_changed())
        form.addRow("Center:", self.center_vec)

        self.direction_vec = CompactVector3Widget(step=0.1, decimals=3, key="direction",
                                                  label="Direction")
        self.direction_vec.setToolTip(_tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
            "The arrow: the way a 2D pattern is stamped through the part and a Value pushes.\n"
            "Any length is turned into a direction.")))
        self.direction_vec.valuesChanged.connect(lambda *_: self._on_changed())
        form.addRow("Direction:", self.direction_vec)

        self.roll_spin = make_double_spinbox(
            0.0, -360.0, 360.0, step=1.0, decimals=2, suffix=" °", key="roll",
            tooltip=_tip(QT_TRANSLATE_NOOP("NoiseTaskPanel",
                 "Spins the pattern about the arrow, in degrees.\n<b>Default:</b> 0°.")))
        self.roll_spin.valueChanged.connect(self._on_changed)
        form.addRow("Roll:", self.roll_spin)

    # ── small readers ────────────────────────────────────────────────────────

    def _dims(self):
        return 3 if self.dims_combo.currentIndex() == 1 else 2

    def _type_name(self):
        names = list(NOISE_TYPES)
        i = self.type_combo.currentIndex()
        return names[i] if 0 <= i < len(names) else names[0]

    def _mode_name(self):
        modes = NOISE_MODES[self._type_name()]
        i = self.mode_combo.currentIndex()
        return modes[i] if modes and 0 <= i < len(modes) else None

    def _set_row_visible(self, key, visible):
        label, widget = self._rows[key]
        if label is not None:
            label.setVisible(visible)
        widget.setVisible(visible)

    def _fill_modes(self, select=None):
        """The mode combo for the current type, `select` (a name) chosen, else the first."""
        modes = NOISE_MODES[self._type_name()]
        with block_signals(self.mode_combo):
            self.mode_combo.clear()
            self.mode_combo.addItems(list(modes))
            if modes:
                self.mode_combo.setCurrentIndex(modes.index(select) if select in modes else 0)
        self._refresh_ring_item()

    def _refresh_ring_item(self):
        """Rings needs 3D: its row is greyed, with a reason, while the dimension is 2D."""
        modes = NOISE_MODES[self._type_name()]
        if "Rings" not in modes:
            return
        i = modes.index("Rings")
        item = self.mode_combo.model().item(i)
        if item is None:
            return
        enabled = self._dims() == 3
        item.setEnabled(enabled)
        item.setToolTip("" if enabled else "Rings needs 3D")

    def _update_visibility(self):
        """Show the rows the current type, mode and metric use (`visible_noise_params`)."""
        shown = visible_noise_params(self._type_name(), self._mode_name())
        for key in ("mode", "metric", "detail", "roughness", "lacunarity", "distortion",
                    "randomness", "offset", "gain"):
            self._set_row_visible(key, key in shown)
        self._set_row_visible(
            "exponent", "metric" in shown and self.metric_combo.currentIndex() == _METRIC_MINKOWSKI)
        mode = NOISE_COMBINE_MODES[max(0, self.combine_combo.currentIndex())]
        self._set_row_visible("threshold", mode != "Displace")
        self._set_row_visible("smooth_k", mode not in ("Displace", "Offset"))

    # ── loading ──────────────────────────────────────────────────────────────

    def update_ui(self):
        obj = self.tool._target_obj
        if not obj:
            return
        dv = obj.displace_values()
        nv = obj.noise_values()
        widgets = (self.dims_combo, self.type_combo, self.mode_combo, self.metric_combo,
                   self.exponent_spin, self.seed_spin, self.scale_slider, self.amp_slider,
                   self.detail_slider, self.roughness_slider, self.lacunarity_slider,
                   self.distortion_slider, self.randomness_slider, self.offset_slider,
                   self.gain_slider, self.strength_slider, self.slide_check, self.combine_combo,
                   self.threshold_slider, self.smooth_slider, self.center_vec, self.direction_vec,
                   self.roll_spin)
        with block_signals(*widgets):
            self.strength_slider.setValue(float(dv["strength"]))
            mode_i = NOISE_COMBINE_MODES.index(dv["combine_mode"]) if dv["combine_mode"] in NOISE_COMBINE_MODES else 0
            self.combine_combo.setCurrentIndex(mode_i)
            self.threshold_slider.setValue(float(dv["threshold"]))
            self.smooth_slider.setValue(float(dv["smooth_k"]))
            if nv is not None:
                self.dims_combo.setCurrentIndex(1 if nv["dims"] == 3 else 0)
                names = list(NOISE_TYPES)
                self.type_combo.setCurrentIndex(names.index(nv["noise_type"]) if nv["noise_type"] in names else 0)
                self._fill_modes(nv["mode"])
                self.metric_combo.setCurrentIndex(METRICS.index(nv["metric"]) if nv["metric"] in METRICS else 0)
                self.exponent_spin.setValue(float(nv["exponent"]))
                self.seed_spin.setValue(int(nv["seed"]))
                self.scale_slider.setValue(float(nv["scale"]))
                self.amp_slider.setValue(float(nv["amplitude"]))
                self.detail_slider.setValue(float(nv["detail"]))
                self.roughness_slider.setValue(float(nv["roughness"]))
                self.lacunarity_slider.setValue(float(nv["lacunarity"]))
                self.distortion_slider.setValue(float(nv["distortion"]))
                self.randomness_slider.setValue(float(nv["randomness"]))
                self.offset_slider.setValue(float(nv["offset"]))
                self.gain_slider.setValue(float(nv["gain"]))
                self.slide_check.setChecked(bool(nv["slide"]))
                self.center_vec.setValues(*nv["center"])
                self.direction_vec.setValues(*nv["direction"])
                self.roll_spin.setValue(float(nv["roll"]))
        has_noise = nv is not None
        self.noise_group.setVisible(has_noise)
        self.frame_group.setVisible(has_noise)
        self.slide_check.setVisible(has_noise)
        self.note_label.setVisible(not has_noise)
        if has_noise:
            self._refresh_ring_item()
        self._update_visibility()
        self.tool.refresh_expressions()

    # ── writing ──────────────────────────────────────────────────────────────

    def _noise_values(self, obj):
        """The noise node's params as the widgets show them."""
        direction = self.direction_vec.values()
        length = sum(c * c for c in direction) ** 0.5
        if length < 1e-8:                         # a zero arrow keeps the stored direction
            direction = tuple(obj.noise_values()["direction"])
        else:
            direction = tuple(c / length for c in direction)
        return {
            "noise_type": self._type_name(), "mode": self._mode_name(),
            "metric": METRICS[max(0, self.metric_combo.currentIndex())],
            "exponent": self.exponent_spin.value(), "seed": self.seed_spin.value(),
            "scale": self.scale_slider.value(), "amplitude": self.amp_slider.value(),
            "detail": self.detail_slider.value(), "roughness": self.roughness_slider.value(),
            "lacunarity": self.lacunarity_slider.value(), "distortion": self.distortion_slider.value(),
            "randomness": self.randomness_slider.value(), "offset": self.offset_slider.value(),
            "gain": self.gain_slider.value(),
            "center": [float(c) for c in self.center_vec.values()],
            "direction": [float(c) for c in direction], "roll": self.roll_spin.value(),
        }

    @one_undo_step
    def _on_changed(self):
        obj = self.tool._target_obj
        if not obj:
            return
        displace = {"strength": self.strength_slider.value(),
                    "combine_mode": NOISE_COMBINE_MODES[max(0, self.combine_combo.currentIndex())],
                    "threshold": self.threshold_slider.value(), "smooth_k": self.smooth_slider.value()}
        if obj.noise_id is None:
            obj.apply(displace=displace)
        else:
            noise = self._noise_values(obj)
            obj.apply(noise=noise, displace=displace, dims=self._dims(),
                      slide=self.slide_check.isChecked())
            with block_signals(self.direction_vec):
                self.direction_vec.setValues(*noise["direction"])
        self._update_visibility()
        self.tool._commit_changes()

    def _on_type_changed(self):
        self._fill_modes()
        self._update_visibility()
        self._on_changed()

    def _on_mode_changed(self):
        self._update_visibility()
        self._on_changed()

    def _on_metric_changed(self):
        self._update_visibility()
        self._on_changed()

    def _on_combine_changed(self):
        self._update_visibility()
        self._on_changed()

    def _on_dims_changed(self):
        """Switching to 2D leaves Rings (3D only) for the type's first mode."""
        if self._dims() == 2 and self._mode_name() == "Rings":
            self._fill_modes()
        self._refresh_ring_item()
        self._on_changed()

    def _on_random_seed(self):
        self.seed_spin.setValue(random.randrange(1, 1000000))   # its valueChanged writes it


# ── Tool ──────────────────────────────────────────────────────────────────────

class NoiseTool(DirectionGizmoMixin, FldSdfModifierToolBase, DragTimerMixin):
    """Edits a Displace node and the noise node feeding it. The gizmo is the noise node's frame:
    its centre is the origin, its arrow the direction, and the ring about the arrow the roll."""

    def get_command_id(self):
        return "Fields_EditObject"

    def __init__(self):
        super().__init__()
        self._arrow_root = None
        self.points_root = coin.SoAnnotation()
        if self.view and self.view.getSceneGraph():
            self.view.getSceneGraph().addChild(self.points_root)

    def _make_panel(self):
        return NoiseTaskPanel(self)

    def edit_object(self, obj):
        """`obj` is a ModifierNodeAdapter on the Displace node; the tool edits it as a pair."""
        if not isinstance(obj, NoiseDisplaceAdapter):
            obj = NoiseDisplaceAdapter(obj._obj, obj._node_id)
        super().edit_object(obj)
        if obj.noise_id is not None:
            self._init_gizmo()
            self._draw_direction_arrow()

    # ── the gizmo: the noise node's frame ────────────────────────────────────

    def _gizmo_pivot(self):
        """The noise node's centre, mapped out of its param frame to world."""
        obj = self._target_obj
        if not obj:
            return FreeCAD.Vector(0, 0, 0)
        return obj.param_transform().world_point(FreeCAD.Vector(obj.OriginX, obj.OriginY, obj.OriginZ))

    def _gizmo_origin_prop_names(self):
        return ("OriginX", "OriginY", "OriginZ")

    def _gizmo_snapshot_props(self):
        return super()._gizmo_snapshot_props() + ("Roll",)

    def _frame_local(self, direction=None, roll=None):
        """The noise frame (u, d) in the param frame; `direction` and `roll` default to the node's."""
        d = self._local_direction() if direction is None else direction
        r = self._target_obj.Roll if roll is None else roll
        u, _w = make_basis(d, r)
        return u, d

    def _gizmo_axes(self):
        """x = the pattern's u axis, z = its direction, y completing a right-handed frame, all in
        world (the ring about z is the roll)."""
        rot = self._target_obj.param_transform().rigid_placement().Rotation
        u, d = self._frame_local()
        return {"x": rot.multVec(u), "y": rot.multVec(d.cross(u)), "z": rot.multVec(d)}

    def _gizmo_apply_rotation(self, snap, delta):
        """Ring: the snapshot's frame (direction and u axis) turned by the total, which is a world
        rotation. The new direction is stored, and the roll is what turns the basis made for it
        back onto the turned u axis (`roll_from_basis`), so Ctrl snapping lands on the roll the
        panel shows. A typed value is exact: never snapped."""
        d0 = FreeCAD.Vector(snap["DirectionX"], snap["DirectionY"], snap["DirectionZ"])
        if d0.Length < 1e-8:
            d0 = FreeCAD.Vector(0, 0, 1)
        d0.normalize()
        u0, _ = self._frame_local(direction=d0, roll=snap["Roll"])
        obj = self._target_obj
        frame = obj.param_transform().rigid_placement().Rotation
        turn = delta_rotation(delta)

        def moved(v):
            return frame.inverted().multVec(turn.multVec(frame.multVec(v)))

        new_d = moved(d0)
        new_d.normalize()
        roll = roll_from_basis(new_d, moved(u0))
        from freecad.fields.core.input import fld_snap
        from freecad.fields.core.fld_settings import get_snap_angle_step
        if not delta.typed and fld_snap.snap_active():
            step = get_snap_angle_step()
            if step > 0:
                roll = fld_snap.snap_angle_deg(roll, step)
        obj.DirectionX, obj.DirectionY, obj.DirectionZ = new_d.x, new_d.y, new_d.z
        obj.Roll = roll

    def _on_before_redraw(self):
        self._draw_direction_arrow()
        super()._on_before_redraw()

    def _reload_after_undo(self):
        panel = getattr(self, "panel", None)
        if panel is not None:
            panel.update_ui()
        if self._target_obj is not None and self._target_obj.noise_id is not None:
            self._draw_direction_arrow()
            self._update_gizmo()

    def _do_terminate(self):
        try:
            self._gizmo_teardown()
        except Exception as e:
            fld_logger.debug(f"NoiseTool._do_terminate: Failed to teardown gizmo: {e}")
        try:
            if self.points_root and self.view and self.view.getSceneGraph():
                self.view.getSceneGraph().removeChild(self.points_root)
        except Exception as e:
            fld_logger.debug(f"NoiseTool._do_terminate exception: {e}")
        super()._do_terminate()
