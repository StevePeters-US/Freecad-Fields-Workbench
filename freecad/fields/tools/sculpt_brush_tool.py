# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/sculpt_brush_tool.py

SculptBrushTool -- interactive volumetric brush tool for sculpting SDF objects
via bounded sub-box stamping into discrete sculpt layers.
"""
from functools import partial

import FreeCAD
import FreeCADGui
import numpy as np
from PySide import QtWidgets, QtCore

from freecad.fields.core import fld_logger
from freecad.fields.core.objects import sculpt_strokes
from freecad.fields.tools.fld_sdf_tool_base import FldSdfModifierToolBase
from freecad.fields.core.render.fld_scene_voxel_renderer import FldSceneVoxelRenderer
from freecad.fields.core.sdf.sdf.brush_library import default_brush
from freecad.fields.core.sdf.sdf import brush_library
from freecad.fields.core.sdf.sdf.sculpt_brush import SculptBrush, FALLOFF_MIN, FALLOFF_MAX
from freecad.fields.core.sdf.sdf.sphere import SdfSphereField
from freecad.fields.core.objects.fld_surface_id import stamp_surface_id
from freecad.fields.core.input.fld_gui_utils import DynamicLimitSlider
from freecad.fields.core.gui.brush_editor_panel import FalloffCurveWidget, render_cross_section_pixmap
from freecad.fields.core.input.fld_menu_tree import MenuItem, SEPARATOR
from freecad.fields.ui_helpers import (
    QT_TRANSLATE_NOOP, make_checkbox, rich_tooltip, set_param_key)


translate = QtWidgets.QApplication.translate

#: Most places a fast stroke is filled in at between two ticks.
MAX_FILL = 24


def _tip(text):
    """A panel tooltip: `text` is the QT_TRANSLATE_NOOP-marked source."""
    return rich_tooltip("SculptBrushTaskPanel", text)


class SculptBrushTaskPanel:
    """Task panel for SculptBrushTool inside FreeCAD's Tasks view."""

    def __init__(self, tool):
        self.tool = tool
        self.form = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(self.form)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        # ── 1. Brush Library ──────────────────────────────────────────────
        brush_grp = QtWidgets.QGroupBox("Brush Library")
        bl = QtWidgets.QVBoxLayout(brush_grp)

        self.brush_combo = QtWidgets.QComboBox()
        set_param_key(self.brush_combo, "brush")
        self.brush_combo.setToolTip(_tip(QT_TRANSLATE_NOOP("SculptBrushTaskPanel",
            "The shape a dab leaves.\n"
            "<b>Analytic brushes</b> are formulas. Their strokes are too, and stay sharp at any size.\n"
            "<b>Voxel brushes</b> are made from your own shapes with Convert to Brush. Their strokes are voxels.")))
        self.brush_combo.currentTextChanged.connect(self._on_brush_selected)
        bl.addWidget(self.brush_combo)
        self.kind_lbl = QtWidgets.QLabel()
        self.kind_lbl.setWordWrap(True)
        bl.addWidget(self.kind_lbl)

        btn_row = QtWidgets.QHBoxLayout()
        self.save_as_btn = QtWidgets.QPushButton("Save As…")
        set_param_key(self.save_as_btn, "save_as")
        self.save_as_btn.clicked.connect(self._on_save_as)
        btn_row.addWidget(self.save_as_btn)

        self.refresh_btn = QtWidgets.QPushButton("Refresh")
        set_param_key(self.refresh_btn, "refresh")
        self.refresh_btn.clicked.connect(self.refresh_brush_list)
        btn_row.addWidget(self.refresh_btn)
        bl.addLayout(btn_row)
        layout.addWidget(brush_grp)

        # ── 2. Visual Previews (Cross Section + Falloff) ──────────────────
        vis_grp = QtWidgets.QGroupBox("Cross Section & Falloff")
        vl = QtWidgets.QHBoxLayout(vis_grp)
        self.cross_section_lbl = QtWidgets.QLabel()
        self.cross_section_lbl.setFixedSize(80, 80)
        self.cross_section_lbl.setScaledContents(True)
        self.cross_section_lbl.setStyleSheet("border: 1px solid #334155; background: #0f172a;")
        vl.addWidget(self.cross_section_lbl)

        self.falloff_widget = FalloffCurveWidget(brush=tool._brush, size=tool._size)
        vl.addWidget(self.falloff_widget)

        layout.addWidget(vis_grp)

        # ── 3. Stroke & Brush Parameters ──────────────────────────────────
        param_grp = QtWidgets.QGroupBox("Parameters")
        pl = QtWidgets.QFormLayout(param_grp)

        self.mode_combo = QtWidgets.QComboBox()
        set_param_key(self.mode_combo, "mode")
        for mode in sculpt_strokes.MODES:
            self.mode_combo.addItem(mode)
        self.mode_combo.setCurrentIndex(sculpt_strokes.MODES.index(tool.mode))
        self.mode_combo.setToolTip(_tip(QT_TRANSLATE_NOOP("SculptBrushTaskPanel",
            "Deposit adds material, Carve removes it.\n"
            "Smooth relaxes all that is under the brush: strokes, the shape and the joins between.\n"
            "Go over a place again to smooth it more. <b>Strength</b> sets how much one pass does.")))
        self.mode_combo.currentIndexChanged.connect(lambda idx: self.tool.set_mode(sculpt_strokes.MODES[idx]))
        pl.addRow("Mode:", self.mode_combo)

        self.radius_slider = DynamicLimitSlider(value=tool._radius, min_val=1.0, max_val=200.0, step=1.0, decimals=1,
                                              key="radius")
        self.radius_slider.setToolTip(_tip(QT_TRANSLATE_NOOP("SculptBrushTaskPanel",
            "The brush's reach, in mm.")))
        self.radius_slider.valueChanged.connect(self._on_param_changed)
        pl.addRow("Radius (mm):", self.radius_slider)

        self.depth_slider = DynamicLimitSlider(value=tool.depth(), min_val=0.0, max_val=50.0, step=0.5, decimals=2,
                                             key="depth")
        self.depth_slider.setToolTip(_tip(QT_TRANSLATE_NOOP("SculptBrushTaskPanel",
            "How far a dab stands out of the surface (Deposit) or cuts into it (Carve), in mm.\n"
            "The brush keeps its shape and is moved in or out: the line in the cross section is the surface.\n"
            "Radius scales the depth with it. 0 puts the middle of the brush on the surface.")))
        self.depth_slider.valueChanged.connect(self._on_depth_changed)
        pl.addRow("Depth (mm):", self.depth_slider)

        self.size_slider = DynamicLimitSlider(value=tool._size, min_val=0.05, max_val=1.0, step=0.05, decimals=2,
                                            key="size")
        self.size_slider.setToolTip(_tip(QT_TRANSLATE_NOOP("SculptBrushTaskPanel",
            "Deposit size as a fraction of Radius (0.5: half the radius for the Sphere brush).")))
        self.size_slider.valueChanged.connect(self._on_param_changed)
        pl.addRow("Size:", self.size_slider)

        self.strength_slider = DynamicLimitSlider(value=1.0, min_val=0.01, max_val=1.0, step=0.05, decimals=2,
                                              key="strength")
        self.strength_slider.setToolTip(_tip(QT_TRANSLATE_NOOP("SculptBrushTaskPanel",
            "How much of the brush shape is pushed in (1: all of it).\n<b>Default:</b> 1.")))
        self.strength_slider.valueChanged.connect(self._on_param_changed)
        pl.addRow("Strength:", self.strength_slider)

        self.falloff_slider = DynamicLimitSlider(value=1.0, min_val=FALLOFF_MIN, max_val=FALLOFF_MAX, step=0.1, decimals=2,
                                              key="falloff")
        self.falloff_slider.setToolTip(_tip(QT_TRANSLATE_NOOP("SculptBrushTaskPanel",
            "Edge softness: low is a hard edge, high blends the dab into the surface.\n"
            "<b>Default:</b> 1.")))
        self.falloff_slider.valueChanged.connect(self._on_param_changed)
        pl.addRow("Falloff:", self.falloff_slider)

        self.spacing_slider = DynamicLimitSlider(value=0.35, min_val=0.05, max_val=2.0, step=0.05, decimals=2,
                                              key="spacing")
        self.spacing_slider.setToolTip(_tip(QT_TRANSLATE_NOOP("SculptBrushTaskPanel",
            "Distance between dabs as a fraction of Radius.\n<b>Default:</b> 0.35.")))
        self.spacing_slider.valueChanged.connect(self._on_param_changed)
        pl.addRow("Spacing:", self.spacing_slider)

        self.follow_check = make_checkbox(
            "Follow surface normal", key="follow",
            tooltip=_tip(QT_TRANSLATE_NOOP("SculptBrushTaskPanel",
                "Turns the brush to the surface: it stands on it and points along the stroke.\n"
                "Off, it keeps the document's axes. <b>Default:</b> on, for all but the Sphere, which looks the same.")))
        self.follow_check.toggled.connect(self._on_param_changed)
        pl.addRow("", self.follow_check)

        self.loft_check = make_checkbox(
            "Loft", key="loft",
            tooltip=_tip(QT_TRANSLATE_NOOP("SculptBrushTaskPanel",
                "Sweeps the brush along the stroke: one smooth body instead of a row of marks.\n"
                "Off, every mark stays a shape of its own, <b>Spacing</b> apart. Only for analytic brushes.")))
        self.loft_check.toggled.connect(self._on_param_changed)
        pl.addRow("", self.loft_check)

        self.jitter_slider = DynamicLimitSlider(value=0.0, min_val=0.0, max_val=1.0, step=0.05, decimals=2,
                                              key="jitter")
        self.jitter_slider.setToolTip(_tip(QT_TRANSLATE_NOOP("SculptBrushTaskPanel",
            "Random turn and smaller random size per dab (0: none).\n<b>Default:</b> 0.")))
        self.jitter_slider.valueChanged.connect(self._on_param_changed)
        pl.addRow("Jitter:", self.jitter_slider)

        self.smooth_k_slider = DynamicLimitSlider(value=0.0, min_val=0.0, max_val=20.0, step=0.5, decimals=1,
                                              key="smooth_k")
        self.smooth_k_slider.setToolTip(_tip(QT_TRANSLATE_NOOP("SculptBrushTaskPanel",
            "Blends the sculpted layer into the shape over this distance, in mm.\n0 is a sharp join.\n"
            "<b>Default:</b> 0.")))
        self.smooth_k_slider.valueChanged.connect(self._on_param_changed)
        pl.addRow("Smooth K:", self.smooth_k_slider)

        layout.addWidget(param_grp)

        # ── 4. Instructions ───────────────────────────────────────────────
        info_lbl = QtWidgets.QLabel(
            "<b>Controls:</b><br>"
            "• <b>Left Drag:</b> Sculpt<br>"
            "• <b>Mode:</b> Deposit adds material, Carve removes it, Smooth relaxes the shape<br>"
            "• <b>[ / ]:</b> Adjust Radius<br>"
            "• <b>Enter:</b> Keep the strokes | <b>Esc:</b> Cancel, takes them back"
        )
        info_lbl.setStyleSheet("color: #94a3b8; font-size: 11px; padding: 4px;")
        layout.addWidget(info_lbl)

        layout.addStretch()

        self.refresh_brush_list()
        self.update_ui()

    def refresh_brush_list(self):
        exact, voxel = brush_library.brushes_by_kind()
        self.brush_combo.blockSignals(True)
        self.brush_combo.clear()
        for title, names in ((translate("SculptBrushTaskPanel", "Analytic brushes"), exact),
                             (translate("SculptBrushTaskPanel", "Voxel brushes"), voxel)):
            if names:
                self.brush_combo.addItem(title)
                self.brush_combo.model().item(self.brush_combo.count() - 1).setFlags(QtCore.Qt.NoItemFlags)
            for b in names:
                self.brush_combo.addItem(b)
        active_name = getattr(self.tool._brush, "name", "")
        if active_name and active_name in exact + voxel:
            idx = self.brush_combo.findText(active_name)
            if idx >= 0:
                self.brush_combo.setCurrentIndex(idx)
        self.brush_combo.blockSignals(False)
        self._update_preview()

    def update_ui(self):
        if getattr(self, "_updating", False):
            return
        self._updating = True
        try:
            self.mode_combo.blockSignals(True)
            self.mode_combo.setCurrentIndex(sculpt_strokes.MODES.index(self.tool.mode))
            self.mode_combo.blockSignals(False)

            brush = self.tool._brush
            if brush:
                self.strength_slider.blockSignals(True)
                self.falloff_slider.blockSignals(True)
                self.spacing_slider.blockSignals(True)
                self.radius_slider.blockSignals(True)
                self.size_slider.blockSignals(True)
                self.smooth_k_slider.blockSignals(True)

                self.follow_check.blockSignals(True)
                self.follow_check.setChecked(brush.follow)
                self.follow_check.blockSignals(False)
                self.loft_check.blockSignals(True)
                self.loft_check.setChecked(brush.loft)
                self.loft_check.setEnabled(brush.exact)
                self.loft_check.blockSignals(False)
                self.jitter_slider.blockSignals(True)
                self.jitter_slider.setValue(brush.jitter)
                self.jitter_slider.blockSignals(False)

                self.strength_slider.setValue(brush.strength)
                self.falloff_slider.setValue(brush.falloff)
                self.spacing_slider.setValue(brush.spacing)
                self.radius_slider.setValue(self.tool._radius)
                self.size_slider.setValue(self.tool._size)
                self.smooth_k_slider.setValue(self.tool._smooth_k)

                self.strength_slider.blockSignals(False)
                self.falloff_slider.blockSignals(False)
                self.spacing_slider.blockSignals(False)
                self.radius_slider.blockSignals(False)
                self.size_slider.blockSignals(False)
                self.smooth_k_slider.blockSignals(False)

                self.falloff_widget.set_params(brush, self.tool._size, brush.strength, brush.falloff)
                self._show_depth()
                self._update_preview()
        finally:
            self._updating = False

    def _show_depth(self):
        """The depth of the next dab, which the brush, radius, size, strength and mode change."""
        self.depth_slider.blockSignals(True)
        self.depth_slider.setValue(self.tool.depth())
        self.depth_slider.blockSignals(False)
        self.depth_slider.setEnabled(self.tool.mode != "Smooth")

    def _on_depth_changed(self, value):
        if getattr(self, "_updating", False):
            return
        self.tool.set_depth(value)

    def _on_brush_selected(self, name):
        if not name:
            return
        brush = brush_library.load_brush(name)
        if brush is None:
            brush = brush_library.default_brush()
        self.tool.set_brush(brush)
        self.tool.set_carve(brush.carve)
        self.update_ui()

    def _on_param_changed(self):
        if getattr(self, "_updating", False):
            return
        self._updating = True
        try:
            self.tool.set_radius(self.radius_slider.value())
            self.tool.set_size(self.size_slider.value())
            self.tool.set_smooth_k(self.smooth_k_slider.value())
            brush = self.tool._brush
            if brush:
                brush.strength = self.strength_slider.value()
                brush.falloff = self.falloff_slider.value()
                brush.spacing = self.spacing_slider.value()
                brush.follow = self.follow_check.isChecked()
                brush.loft = brush.exact and self.loft_check.isChecked()
                brush.jitter = self.jitter_slider.value()
                self.falloff_widget.set_params(brush, self.tool._size, brush.strength, brush.falloff)
            self._show_depth()
            self._update_preview()
        finally:
            self._updating = False


    def _update_preview(self):
        brush = self.tool._brush
        if brush:
            pix = render_cross_section_pixmap(brush, size=80, carve=self.tool.mode == "Carve",
                                              line=self.tool.surface_line())
            self.cross_section_lbl.setPixmap(pix)
            self.kind_lbl.setText(
                translate("SculptBrushTaskPanel", "Analytic brush: strokes are formulas, sharp at any size.")
                if brush.exact else
                translate("SculptBrushTaskPanel", "Voxel brush, {n} voxels wide: softer when large.").format(
                    n=max(brush.grid.resolution)))

    def _on_save_as(self):
        brush = self.tool._brush
        if not brush:
            return
        name, ok = QtWidgets.QInputDialog.getText(self.form, "Save Brush As", "Enter new brush name:")
        if ok and name.strip():
            name = name.strip()
            new_brush = SculptBrush(
                name, brush.grid,
                strength=brush.strength,
                falloff=brush.falloff,
                spacing=brush.spacing,
                follow=brush.follow,
                jitter=brush.jitter,
                carve=self.tool._carve,
                shape=brush.shape,
                depth=brush.depth,
                loft=brush.loft
            )
            if brush_library.save_brush(new_brush):
                self.refresh_brush_list()
                idx = self.brush_combo.findText(name)
                if idx >= 0:
                    self.brush_combo.setCurrentIndex(idx)

    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def accept(self):
        self.tool._dialog_open = False
        self.tool.finish()
        return True

    def reject(self):
        self.tool._dialog_open = False
        self.tool.cancel()
        return True


class SculptBrushTool(FldSdfModifierToolBase):
    """Interactive sculpting brush tool."""

    restartable = False   # it sculpts a picked shape: nothing to Reset or repeat
    _active_brush = None  # Class variable holding last chosen brush across sessions
    _session_carve = False
    _session_smooth = False

    def __init__(self):
        super().__init__()
        if SculptBrushTool._active_brush is None:
            SculptBrushTool._active_brush = default_brush()
        self._brush = SculptBrushTool._active_brush
        self._radius = 15.0
        self._size = 0.5
        self._smooth_k = 0.0
        self._is_dragging = False
        self._drag_timer = None
        self._last_dab_pos = None
        self._current_layer = None
        self._active_live = None      # the held stroke of an analytic brush (LiveStroke)
        self._ghost_label = None
        self._carve = SculptBrushTool._session_carve
        self._smooth = SculptBrushTool._session_smooth   # Smooth mode, over the Deposit/Carve switch
        self._active_surface = None   # the surface as the held stroke found it, in the layer's frame
        self._active_drawn = None     # the drawn shape as the held stroke found it, in the world
        self._active_rng = None
        self._active_track = None     # what the held stroke has drawn and moved off (OwnTrack)
        self._on_path = False         # the held stroke has not left the shape since its last dab
        self._last_px = None          # where the cursor was on the last tick that hit the shape
        self._hover_surface = None    # (key, field) the ghost takes its normal from
        self._hover_drawn = None      # (key, field) the cursor meets between strokes
        self._warmed = None           # what `_warm_up` was last done for
        self._target = None
        self._node_id = None
        self._stroke_doc = None   # the document whose "Sculpt Brush" step this stroke holds open

    def get_command_id(self):
        return "Fields_SculptBrush"

    def get_handled_types(self):
        return []

    def _make_panel(self):
        return SculptBrushTaskPanel(self)

    def edit_object(self, obj, node_id=None):
        """Sculpt the branch `node_id` of the SDF part `obj` (its layer goes on top of
        that branch's stack). With no node there is nothing to sculpt: warn, terminate."""
        if node_id is None:
            fld_logger.warn("Sculpt Brush: no shape to sculpt; select a shape in the 3D view")
            self.terminate()
            return
        super().edit_object(obj)
        self._target = obj
        self._node_id = node_id
        doc = getattr(self._target, "Document", None) or FreeCAD.activeDocument()
        if doc and not getattr(self, "doc", None):
            self.doc = doc
        doc_name = doc.Name if doc else "Doc"
        self._ghost_label = f"{doc_name}.__brush_ghost"
        self._update_status()

    def set_brush(self, brush):
        """Set active brush asset for this tool and the class session."""
        self._brush = brush
        SculptBrushTool._active_brush = brush
        if getattr(self, "panel", None) and hasattr(self.panel, "update_ui"):
            self.panel.update_ui()

    def set_radius(self, radius):
        self._radius = max(1.0, float(radius))
        if getattr(self, "panel", None) and hasattr(self.panel, "update_ui"):
            self.panel.update_ui()
        self._update_status()

    def set_size(self, size):
        self._size = min(max(float(size), 0.05), 1.0)
        if getattr(self, "panel", None) and hasattr(self.panel, "update_ui"):
            self.panel.update_ui()

    def depth(self):
        """How far a dab stands out of the surface or cuts into it, mm."""
        own, most = self._brush.depths(self._radius, self._size, self._brush.strength, self._carve)
        return max(own, 0.0) if self._brush.depth is None else min(self._brush.depth * self._radius, most)

    def surface_line(self):
        """How high the surface runs through the brush, in widths of its box from its middle."""
        up = 1.0 if not self._carve else -1.0
        own, _most = self._brush.depths(self._radius, self._size, self._brush.strength, self._carve)
        step = self.depth() - own if self._brush.depth is not None else 0.0
        return -up * step / (4.0 * self._radius * self._size)

    def set_depth(self, depth):
        """Dabs of `depth` mm; 0 puts the brush's middle on the surface again."""
        self._brush.depth = float(depth) / self._radius if float(depth) > 0.0 else None
        if getattr(self, "panel", None) and hasattr(self.panel, "update_ui"):
            self.panel.update_ui()

    def _set_depth_mm(self):
        """The depth to stamp with, mm: None leaves the brush's middle on the surface."""
        return None if self._brush.depth is None else self._brush.depth * self._radius

    def set_smooth_k(self, smooth_k):
        self._smooth_k = max(0.0, float(smooth_k))
        if getattr(self, "panel", None) and hasattr(self.panel, "update_ui"):
            self.panel.update_ui()

    @property
    def mode(self):
        """"Deposit", "Carve" or "Smooth"."""
        return "Smooth" if self._smooth else "Carve" if self._carve else "Deposit"

    def set_mode(self, mode):
        if mode != "Smooth":
            self._carve = mode == "Carve"
            SculptBrushTool._session_carve = self._carve
        self._smooth = mode == "Smooth"
        SculptBrushTool._session_smooth = self._smooth
        if getattr(self, "panel", None) and hasattr(self.panel, "update_ui"):
            self.panel.update_ui()
        self._update_status()

    def set_carve(self, on):
        self.set_mode("Carve" if on else "Deposit")

    def _update_status(self):
        msg = f"Sculpt Brush | Radius: {self._radius:.1f} mm | Mode: {self.mode}"
        if FreeCAD.GuiUp:
            mw = FreeCADGui.getMainWindow()
            if mw and mw.statusBar():
                mw.statusBar().showMessage(msg, 3000)

    # -- Hover Ghost -----------------------------------------------------------

    def _hide_ghost(self):
        if self._ghost_label:
            try:
                FldSceneVoxelRenderer.get_instance().unregister_field(self._ghost_label)
            except Exception as e:
                fld_logger.debug(f"SculptBrushTool._hide_ghost failed: {e}")

    def _update_ghost(self, hit_pos):
        if hit_pos is None or self._brush is None or not self._ghost_label:
            self._hide_ghost()
            return
        try:
            if self._smooth:
                ghost_field = SdfSphereField(hit_pos, 2.0 * self._radius * self._size)
            else:
                normal = self._ghost_normal(hit_pos)
                rotation = (sculpt_strokes.dab_rotation(normal)
                            if normal is not None and self._brush.follow else None)
                ghost_field = self._brush.stamp_field(
                    hit_pos, self._radius, rotation=rotation, size=self._size, strength=self._brush.strength,
                    depth=self._set_depth_mm(), normal=normal, carve=self._carve)
            stamp_surface_id(self._target, ghost_field)
            renderer = FldSceneVoxelRenderer.get_instance()
            renderer.update_field(self._ghost_label, ghost_field)
        except Exception as e:
            fld_logger.debug(f"SculptBrushTool._update_ghost failed: {e}")

    def _needs_normal(self):
        return self._brush.follow or self._brush.jitter > 0.0 or self._brush.depth is not None

    def _shape_key(self):
        """What the target's fields between strokes depend on."""
        return getattr(self._target, "FieldGraphJson", ""), str(getattr(self._target, "Placement", ""))

    def _ghost_normal(self, hit_pos):
        """The surface's world normal under the hover ghost, or None when the brush needs none."""
        if not self._needs_normal() or self._target is None or self._node_id is None:
            return None
        key = self._shape_key()
        if self._hover_surface is None or self._hover_surface[0] != key:
            self._hover_surface = (key, sculpt_strokes.surface_field(self._target, self._node_id))
        surface = self._hover_surface[1]
        if surface is None:
            return None
        from freecad.fields.core.graph.primitive_access import param_transform
        frame = param_transform(self._target, self._node_id)
        if frame is None or frame.is_identity():
            frame = None
        centre = frame.local_point(hit_pos) if frame is not None else hit_pos
        radius = frame.local_length(self._radius) if frame is not None else self._radius
        normal = sculpt_strokes.surface_normals(surface, [centre.x, centre.y, centre.z],
                                                sculpt_strokes.NORMAL_SPAN * radius)[0]
        if frame is not None:
            tip = frame.world_point((centre.x + normal[0], centre.y + normal[1], centre.z + normal[2]))
            normal = (tip.x - hit_pos.x, tip.y - hit_pos.y, tip.z - hit_pos.z)
        length = float(np.linalg.norm(normal))
        return tuple(float(c) / length for c in normal) if length > 1e-9 else None

    def _drawn_shape(self):
        """The field the cursor meets: the sculpted shape as it is drawn, and nothing else in the
        scene. During a stroke, as the stroke found it: the brush would climb its own dabs. Where it
        goes over itself, `_active_track` lifts it."""
        if self._active_drawn is not None:
            return self._active_drawn
        key = self._shape_key()
        if self._hover_drawn is None or self._hover_drawn[0] != key:
            from freecad.fields.core.graph.field_nodes import finished_field
            self._hover_drawn = (key, self._quick(finished_field(self._target, self._node_id)))
        return self._hover_drawn[1]

    @staticmethod
    def _quick(field):
        """`field` for looking up where the cursor meets it: on the graphics card where there is one. A
        shape under many strokes takes the processor a fifth of a second for one place."""
        from freecad.fields.core.sdf.field_eval import FastField
        return FastField(field) if field is not None and FastField.helps() else field

    def _get_mouse_hit(self, event_dict):
        """Where on the sculpted shape the cursor is, or None when it is beside it."""
        if not self.projector or self._target is None:
            return None
        origin, direction = self.projector.get_ray(event_dict)
        field = self._drawn_shape() if origin and direction else None
        hit = field.ray_march(origin, direction) if field is not None else None
        return hit[0] if hit else None

    def handle_move(self, event_dict):
        if self._is_dragging:
            return True
        hit = self._get_mouse_hit(event_dict)
        self._update_ghost(hit)
        self._warm_up()
        return True

    def _warm_up(self):
        """Have the shaders made that the next stroke needs, when it makes a new layer or brings a new
        brush into one: they took a second under the first dab."""
        if self._target is None or self._brush is None or not FreeCAD.GuiUp:
            return
        reach = 2.0 * self._radius * self._size
        key = (self._shape_key(), self.mode == "Smooth", self._brush.shape, reach if self._smooth else 0.0)
        if key == self._warmed:
            return
        self._warmed = key
        try:
            fields = sculpt_strokes.coming_fields(self._target, self._node_id, self.mode, self._brush, reach)
            if fields is not None and fields[0] is not None:
                label = f"{self._target.Document.Name}.{self._target.Name}"
                FldSceneVoxelRenderer.get_instance().warm(label, fields[0], [f for f in fields[1:] if f is not None])
        except Exception as e:      # they are made when they are needed, then
            fld_logger.debug(f"SculptBrushTool: shaders not made ahead: {e}")

    # -- Stroke Drag Loop ------------------------------------------------------

    def _find_or_insert_layer_node(self, target_obj, sculpt_mode, smooth_k):
        """(node id, params) of the layer a `sculpt_mode` stroke on this tool's branch uses
        (sculpt_strokes.find_or_add_layer)."""
        return sculpt_strokes.find_or_add_layer(target_obj, self._node_id, sculpt_mode, smooth_k)

    def on_button1_down(self, event_dict):
        pos = self._get_mouse_hit(event_dict)
        if pos is None and isinstance(event_dict, dict):
            pos = event_dict.get("pos", None)
        if pos is None:
            return False

        self._hide_ghost()
        sculpt_strokes.write_now()

        # One stroke is one "Sculpt Brush" step, the layer a first stroke adds included:
        # opened here, committed by _end_stroke's _commit, aborted by a stroke that lands nothing.
        stroke_doc = getattr(self._target, "Document", None)
        if stroke_doc is not None and hasattr(stroke_doc, "openTransaction"):
            stroke_doc.openTransaction("Sculpt Brush")
            self._stroke_doc = stroke_doc
        try:
            stroke = sculpt_strokes.open_stroke(self._target, self._node_id, self.mode, self._smooth_k,
                                                brush=self._brush, radius=2.0 * self._radius * self._size)
            from freecad.fields.core.graph.field_nodes import finished_field
            still = sculpt_strokes.frozen_grid(stroke.grid) if stroke.live is None else None
            drawn = finished_field(self._target, self._node_id,
                                   frozen_grids=None if still is None else {stroke.storage_key: still})
            surface = None
            if not self._smooth and self._needs_normal():
                surface = sculpt_strokes.frozen_surface(self._target, self._node_id, stroke.layer_id,
                                                        stroke.storage_key, still)
        except ValueError as e:
            self._abort_stroke_step()
            fld_logger.error(f"Sculpt Brush: {e}")
            return False
        except BaseException:
            self._abort_stroke_step()
            raise

        self._active_node_id = stroke.layer_id
        self._active_storage_key = stroke.storage_key
        self._active_grid = stroke.grid
        self._active_live = stroke.live
        self._last_dab_pos = None
        # The layer's params (its grid placement) are in its param frame: dabs are mapped into it.
        self._active_frame = stroke.frame
        self._active_surface = surface
        self._active_drawn = self._quick(drawn)
        self._last_px = event_dict.get("Position") if isinstance(event_dict, dict) else None
        self._active_rng = np.random.default_rng([0, stroke.stroke])
        self._active_track = None if self._smooth else sculpt_strokes.OwnTrack()

        self._start_drag_timer()
        self._dab_at(pos)
        return True

    @staticmethod
    def _world_box(frame, bb_min, bb_max):
        """The world bounding box of the param-frame box (`bb_min`, `bb_max`): the box itself
        when `frame` is None, else the bounds of its eight corners through `frame`."""
        if frame is None:
            return bb_min, bb_max
        corners = [frame.world_point((x, y, z))
                   for x in (bb_min[0], bb_max[0]) for y in (bb_min[1], bb_max[1])
                   for z in (bb_min[2], bb_max[2])]
        lo = FreeCAD.Vector(min(c.x for c in corners), min(c.y for c in corners), min(c.z for c in corners))
        hi = FreeCAD.Vector(max(c.x for c in corners), max(c.y for c in corners), max(c.z for c in corners))
        return lo, hi

    def _dab_at(self, pos):
        """Place a dab at world `pos` and show it."""
        self._show_dabs([self._place_dab(pos)])

    def _place_dab(self, pos):
        """Place a dab at world `pos` unless it is too near the last one. Returns its world box,
        or None when none landed."""
        if self._brush is None or (getattr(self, "_active_grid", None) is None and self._active_live is None):
            return None
        dist = 0.0
        if self._last_dab_pos is not None:
            dist = (pos - self._last_dab_pos).Length
            if dist < sculpt_strokes.dab_step(self._brush.spacing, self._radius):
                return None

        frame = getattr(self, "_active_frame", None)
        # The grid is in the param frame: the centre and every length go through it. `_size` is a
        # dimensionless factor of the radius (stamp_field, dab_smooth_k), so it stays as is.
        centre = frame.local_point(pos) if frame is not None else pos
        radius = frame.local_length(self._radius) if frame is not None else self._radius
        doc = getattr(self._target, "Document", None)
        storage_key = self._active_storage_key

        grid = self._active_grid
        if self._smooth:
            from freecad.fields.core.sdf.sdf import smooth_layer
            box = self._active_live.add(smooth_layer.dab_row(centre, 2.0 * radius * self._size, self._brush.strength))
        else:
            rotation, factor, normal = self._orient(pos, centre, radius)
            track = self._active_track
            if track is not None:
                centre = track.stand(centre, lambda: normal if normal is not None else self._normal_at(pos, centre),
                                     self._carve)
            depth = self._set_depth_mm()
            if depth is not None and frame is not None:
                depth = frame.local_length(depth)
            dab = (self._brush, centre, radius, self._size * factor, self._brush.strength,
                   self._brush.falloff, rotation, depth, normal, self._carve)
            if self._active_live is not None:
                join = frame.local_length(self._smooth_k) if frame is not None else self._smooth_k
                lofted = (self._last_dab_pos is not None and self._on_path
                          and sculpt_strokes.lofts(self._brush, dist, self._radius, self._size))
                put = sculpt_strokes.dab_row(*dab, join, lofted)
                box = self._active_live.add(put)
            else:
                grid, box = sculpt_strokes.place_dab(doc, storage_key, grid, *dab)
                put = partial(self._brush.stamp_field, centre, radius, rotation=rotation, size=self._size * factor,
                              strength=self._brush.strength, depth=depth, normal=normal, carve=self._carve)
            if track is not None and box is not None:
                track.add(centre, sculpt_strokes.brush_reach(self._brush, radius, self._size * factor), put)
        self._active_grid = grid
        if box is None:
            return None
        self._last_dab_pos, self._on_path = pos, True
        return self._world_box(frame, *box)

    def _normal_at(self, pos, centre):
        """The normal, in the layer's frame, of the shape as the held stroke found it, at world `pos`
        (`centre` in that frame)."""
        n = sculpt_strokes.surface_normals(self._active_drawn, [pos.x, pos.y, pos.z],
                                           sculpt_strokes.NORMAL_SPAN * self._radius)[0]
        frame = self._active_frame
        if frame is None:
            return n
        tip = frame.local_point(pos + FreeCAD.Vector(*(float(c) for c in n)))
        way = np.array([tip.x - centre.x, tip.y - centre.y, tip.z - centre.z])
        return way / max(float(np.linalg.norm(way)), 1e-9)

    def _show_dabs(self, boxes):
        """Rebuild and redraw what the dabs with the world `boxes` changed (None: no dab)."""
        boxes = [b for b in boxes if b is not None]
        if not boxes:
            return
        proxy = getattr(self._target, "Proxy", None)
        if proxy is not None:
            proxy._stale = True
        if FreeCAD.GuiUp:
            renderer = FldSceneVoxelRenderer.get_instance()
            if proxy is not None:
                proxy.get_sdf_field(self._target)
                proxy.publish_branches(self._target)
                if self._active_live is not None:
                    return          # its field can tell where it changed (`changed_region`)
                # Only this part's volumes re-bake, and only the dabs' bricks.
                dname = getattr(getattr(self._target, "Document", None), "Name", None)
                oname = getattr(self._target, "Name", None)
                label = f"{dname}.{oname}" if dname and oname else "*"
                box = tuple(FreeCAD.Vector(*(pick(getattr(b[side], a) for b in boxes) for a in "xyz"))
                            for side, pick in ((0, min), (1, max)))
                renderer.mark_world_region(box, label)

    def _orient(self, pos, centre, radius):
        """(rotation, size factor, surface normal or None) of the dab at world `pos`; `centre`,
        `radius` and the normal are in the layer's frame."""
        surface = getattr(self, "_active_surface", None)
        turn, factor = sculpt_strokes.dab_jitter(self._brush.jitter, getattr(self, "_active_rng", None))
        if surface is None:
            return None, factor, None
        normal = sculpt_strokes.surface_normals(
            surface, [centre.x, centre.y, centre.z], sculpt_strokes.NORMAL_SPAN * radius)[0]
        direction = None
        if self._last_dab_pos is not None:
            frame = self._active_frame
            last = frame.local_point(self._last_dab_pos) if frame is not None else self._last_dab_pos
            direction = (centre.x - last.x, centre.y - last.y, centre.z - last.z)
        return sculpt_strokes.dab_rotation(normal, direction, self._brush.follow, turn), factor, normal

    def _drag_update(self):
        """Per-tick stroke update; called by DragTimerMixin._drag_update_wrapper."""
        if FreeCAD.GuiUp:
            buttons = QtWidgets.QApplication.mouseButtons()
            if not (buttons & QtCore.Qt.LeftButton):
                self._end_stroke()
                return
        from freecad.fields.core.input.input_manager import FldInputManager
        px = FldInputManager.get_instance()._last_qt_pos
        self._show_dabs([self._place_dab(pos) for pos in self._stroke_points(px)])

    def _stroke_points(self, px):
        """The points on the shape from where the cursor was on the last tick to `px`, close enough
        together that a fast stroke leaves no gaps. Off the shape there are none, and the stroke
        starts afresh where it comes back."""
        from freecad.fields.core.input.input_manager import FldInputManager
        hit, was = self._get_mouse_hit({"Position": px}), self._last_px
        self._last_px = px if hit is not None else None
        if hit is None:
            self._on_path = False
            return []
        points = []
        if was is not None and self._last_dab_pos is not None:
            step = sculpt_strokes.dab_step(self._brush.spacing, self._radius)
            n = min(int((hit - self._last_dab_pos).Length / step * 1.5), MAX_FILL)
            for i in range(1, n):
                t = i / n
                between = self._get_mouse_hit({"Position": (was[0] + (px[0] - was[0]) * t,
                                                            was[1] + (px[1] - was[1]) * t)})
                if between is not None:
                    points.append(between)
            FldInputManager.get_instance()._last_qt_pos = px     # the rays between moved it
        return points + [hit]

    def on_button1_up(self, event_dict):
        self._end_stroke()
        return True

    def _end_stroke(self):
        if not self._is_dragging:
            return
        self._stop_drag_timer()

        grid = getattr(self, "_active_grid", None)
        storage_key = getattr(self, "_active_storage_key", None)
        node_id = getattr(self, "_active_node_id", None)
        target, live = self._target, self._active_live

        self._active_grid = self._active_live = None
        self._active_storage_key = None
        self._active_node_id = None
        self._last_dab_pos = None
        self._active_surface = self._active_drawn = self._active_track = self._last_px = None
        stroke_doc, self._stroke_doc = self._stroke_doc, None   # finish_stroke owns the step from here

        if (live is not None or (grid is not None and storage_key)) and node_id and target:
            # Smoothing leaves the layer's own blend width; a stamp stroke writes the tool's.
            sculpt_strokes.finish_stroke(target, node_id, storage_key, grid,
                                         smooth_k=None if self._smooth else self._smooth_k,
                                         stroke_doc=stroke_doc, defer=bool(FreeCAD.GuiUp), live=live)
        elif stroke_doc is not None:
            stroke_doc.abortTransaction()

    def _abort_stroke_step(self):
        """Abort a stroke still held open: its dabs leave the layer (sculpt_strokes.abort_stroke),
        the tool forgets the stroke, and the "Sculpt Brush" step is aborted (removing a
        layer the press added)."""
        grid = getattr(self, "_active_grid", None)
        storage_key = getattr(self, "_active_storage_key", None)
        if self._active_live is not None or (grid is not None and storage_key):
            sculpt_strokes.abort_stroke(self._target, storage_key, grid, self._active_live)
            proxy = getattr(self._target, "Proxy", None)
            if proxy is not None:
                proxy._stale = True
        self._active_grid = self._active_live = None
        self._active_storage_key = None
        self._active_node_id = None
        self._last_dab_pos = None
        self._active_surface = self._active_drawn = self._active_track = self._last_px = None
        stroke_doc, self._stroke_doc = self._stroke_doc, None
        if stroke_doc is not None:
            stroke_doc.abortTransaction()

    # -- Termination / Cleanup -------------------------------------------------

    def _do_terminate(self):
        self._stop_drag_timer()
        self._abort_stroke_step()
        self._hide_ghost()
        super()._do_terminate()

    def _forget_document(self):
        # A held stroke goes with the document: neither its grid nor its step is aborted.
        if self._active_live is not None:
            self._active_live.drop()
        self._active_grid = self._active_live = self._active_storage_key = self._stroke_doc = None
        super()._forget_document()

    def cancel(self):
        """Cancel takes back every stroke made since the tool was opened, as other tools do theirs;
        redo brings them back. OK, and starting another tool, keep them."""
        if getattr(self, "_terminated", False):
            return
        self._stop_drag_timer()
        self._abort_stroke_step()
        self._hide_ghost()
        sculpt_strokes.write_now()
        super().cancel()

    def get_context_menu(self, event_dict=None):
        items = [
            MenuItem("Smaller Brush", action=lambda: self.set_radius(self._radius * 0.9), shortcut="["),
            MenuItem("Larger Brush", action=lambda: self.set_radius(self._radius * 1.1), shortcut="]"),
            MenuItem(
                "Mode",
                children=[
                    MenuItem("Deposit", action=lambda: self.set_carve(False), checked=self.mode == "Deposit"),
                    MenuItem("Carve", action=lambda: self.set_carve(True), checked=self.mode == "Carve"),
                    MenuItem("Smooth", action=lambda: self.set_mode("Smooth"), checked=self.mode == "Smooth"),
                ],
            ),
            SEPARATOR,
        ]
        return items + super().get_context_menu(event_dict)
