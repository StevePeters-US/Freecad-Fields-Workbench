# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""The Fields Settings dialog.

Split out of commands/cmd_settings.py -- a single large, monolithic dialog
covering many unrelated settings groups (hatch/guide/detent/grid colors, warp
resolution, snap markers, etc.), all interleaved with color-picker logic and
ParamGet persistence in one class. Only file-level split done here; further
splitting the dialog's per-setting-group sections into their own builders is a
separate, lower-priority granularity the review flagged but did not ask for by
default.
"""
from PySide import QtWidgets, QtCore, QtGui
from freecad.fields.core import fld_logger
from freecad.fields.core.input.fld_gui_utils import CollapsibleSection
from freecad.fields.ui_helpers import (QT_TRANSLATE_NOOP, rich_tooltip, show_info_dialog,
                                       make_checkbox, make_int_spinbox, make_double_spinbox)

translate = QtWidgets.QApplication.translate

# One whole row label and one tooltip per debug category (never joined from pieces).
_DEBUG_CAT_LABELS = {
    "general": QT_TRANSLATE_NOOP("_SettingsDialog", "  Debug – General:"),
    "render": QT_TRANSLATE_NOOP("_SettingsDialog", "  Debug – Render:"),
    "cage": QT_TRANSLATE_NOOP("_SettingsDialog", "  Debug – Cage:"),
    "sdf": QT_TRANSLATE_NOOP("_SettingsDialog", "  Debug – SDF:"),
    "tools": QT_TRANSLATE_NOOP("_SettingsDialog", "  Debug – Tools:"),
    "input": QT_TRANSLATE_NOOP("_SettingsDialog", "  Debug – Input:"),
    "keys": QT_TRANSLATE_NOOP("_SettingsDialog", "  Debug – Keys:"),
}
_DEBUG_CAT_TOOLTIPS = {
    "general": QT_TRANSLATE_NOOP("_SettingsDialog",
        "Prints debug messages for the General subsystem.\n"
        "Requires Enable Debug Logging to be on."),
    "render": QT_TRANSLATE_NOOP("_SettingsDialog",
        "Logs detailed GPU ray-march and render pass operations.\n"
        "Produces very verbose output; leave off unless diagnosing rendering issues."),
    "cage": QT_TRANSLATE_NOOP("_SettingsDialog",
        "Prints debug messages for the Cage subsystem.\n"
        "Requires Enable Debug Logging to be on."),
    "sdf": QT_TRANSLATE_NOOP("_SettingsDialog",
        "Prints debug messages for the SDF subsystem.\n"
        "Requires Enable Debug Logging to be on."),
    "tools": QT_TRANSLATE_NOOP("_SettingsDialog",
        "Prints debug messages for the Tools subsystem.\n"
        "Requires Enable Debug Logging to be on."),
    "input": QT_TRANSLATE_NOOP("_SettingsDialog",
        "Prints debug messages for the Input subsystem.\n"
        "Requires Enable Debug Logging to be on."),
    "keys": QT_TRANSLATE_NOOP("_SettingsDialog",
        "Logs one line per key press Fields sees, and whether FreeCAD took it as a shortcut.\n"
        "Typed text is never logged. Requires Enable Debug Logging to be on."),
}


def _tip(text):
    """Rich tooltip in this dialog's translation context."""
    return rich_tooltip("_SettingsDialog", text)


class _SettingsDialog(QtWidgets.QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Fields Settings")
        self.setMinimumWidth(380)
        self.resize(400, 550)

        from freecad.fields.core.fld_settings import (get_show_wireframe, get_line_width, get_point_size,
                                    get_interactive_throttle_interval, get_picking_radius, get_max_bounds,
                                    get_sdf_selection_outline_size, get_drag_tick_rate,
                                    get_render_quality, get_show_cage_curves, get_cage_xray,
                                    get_cage_patch_type, get_simplify_cage_drag,
                                    get_heightmap_resolution, get_gpu_field_eval,
                                    get_sdf_warp_resolution,
                                    get_voxel_grid_resolution, get_voxel_memory_mb,
                                    get_model_tolerance,
                                    get_normal_tap_voxels,
                                    get_hatch_size, get_hatch_color, get_hatch_strength,
                                    get_ghost_cutters)
        current_wire = get_show_wireframe()
        current_show_cage_curves = get_show_cage_curves()
        current_cage_xray = get_cage_xray()
        current_simplify_cage_drag = get_simplify_cage_drag()
        current_lw = get_line_width()
        current_ps = get_point_size()
        current_pr = get_picking_radius()
        current_mb = get_max_bounds()
        current_sos = get_sdf_selection_outline_size()
        current_hatch_size     = get_hatch_size()
        current_hatch_color    = get_hatch_color()
        current_hatch_strength = get_hatch_strength()
        from freecad.fields.core.fld_settings import get_max_sdf_render_size
        current_mss = get_max_sdf_render_size()
        current_dtr = get_drag_tick_rate()

        # Near Clip Distance spinbox
        from freecad.fields.core.fld_settings import get_near_clip_distance, get_ray_march_cell_size
        self._near_clip_spin = make_double_spinbox(
            get_near_clip_distance(), 0.0, 10000.0, step=1.0, decimals=1,
            tooltip=_tip(QT_TRANSLATE_NOOP("_SettingsDialog",
                "Closest distance the camera draws, in mm.\n"
                "Raise it if nearby geometry disappears when you zoom in.\n"
                "0 uses FreeCAD's automatic value.\n"
                "<b>Default:</b> 0."
            )))

        self._tol_spin = make_double_spinbox(
            get_model_tolerance(), 0.001, 10.0, step=0.01, decimals=3,
            tooltip=_tip(QT_TRANSLATE_NOOP("_SettingsDialog",
                "Maximum surface deviation slicing and CAM toolpaths may leave behind, in mm.\n"
                "Seeds the tolerance field of the SDF Slice and SDF CAM panels.\n"
                "<b>Lower:</b> more accurate, more control points, slower slicing.\n"
                "<b>Higher:</b> faster slicing, fewer control points.\n"
                "<b>Default:</b> 0.1 mm. <b>Typical:</b> 0.05–0.5 mm."
            )))

        self._rm_res_spin = make_double_spinbox(
            get_ray_march_cell_size(), 0.1, 20.0, step=0.5, decimals=1,
            tooltip=_tip(QT_TRANSLATE_NOOP("_SettingsDialog",
                "Voxel cell size for the GPU ray march volume, in mm.\n"
                "<b>Lower:</b> smoother surface, uses more GPU memory.\n"
                "<b>Higher:</b> coarser surface, uses less GPU memory.\n"
                "<b>Default:</b> 2.0 mm. <b>Typical:</b> 1.0–5.0 mm."
            )))

        # Dialog main layout
        main_layout = QtWidgets.QVBoxLayout(self)
        main_layout.setContentsMargins(12, 12, 12, 12)
        main_layout.setSpacing(10)

        # Scroll Area for settings sections
        scroll_area = QtWidgets.QScrollArea(self)
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll_area.setStyleSheet("QScrollArea { background: transparent; }")
        scroll_area.viewport().setStyleSheet("background: transparent;")
        scroll_area.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        scroll_area.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)
        main_layout.addWidget(scroll_area)

        # Widget to hold sections in the Scroll Area
        scroll_widget = QtWidgets.QWidget()
        scroll_layout = QtWidgets.QVBoxLayout(scroll_widget)
        scroll_layout.setContentsMargins(0, 0, 0, 0)
        scroll_layout.setSpacing(6)
        scroll_area.setWidget(scroll_widget)

        # Define Collapsible Sections (all start expanded but Diagnostics)
        section_display = CollapsibleSection(translate("_SettingsDialog", "Display and Styling"), self)
        section_snapping = CollapsibleSection(translate("_SettingsDialog", "Snapping"), self)
        section_rendering = CollapsibleSection(
            translate("_SettingsDialog", "SDF Rendering and Meshing"), self)
        section_interaction = CollapsibleSection(
            translate("_SettingsDialog", "Interaction and Dragging"), self)
        section_diagnostics = CollapsibleSection(
            translate("_SettingsDialog", "Diagnostics"), self, expanded=False)

        scroll_layout.addWidget(section_display)
        scroll_layout.addWidget(section_snapping)
        scroll_layout.addWidget(section_rendering)
        scroll_layout.addWidget(section_interaction)
        scroll_layout.addWidget(section_diagnostics)

        # Push elements to the top of the scroll widget
        scroll_layout.addStretch()

        # ── Group 1: Display and Styling ──
        # Show Wireframe checkbox
        self._wire_check = make_checkbox("", checked=current_wire, tooltip=_tip(
            QT_TRANSLATE_NOOP("_SettingsDialog",
                "Draws triangle wireframes over NURBS surfaces."
            )))
        section_display.addRow(translate("_SettingsDialog", "Show Wireframe:"), self._wire_check)

        # Show Cage Curves checkbox
        self._cage_curves_check = make_checkbox("", checked=current_show_cage_curves, tooltip=_tip(
            QT_TRANSLATE_NOOP("_SettingsDialog",
                "Draws the patch edges of a selected cage. Nothing is drawn on cages that aren't selected."
            )))
        section_display.addRow(translate("_SettingsDialog", "Show Cage Curves:"),
                               self._cage_curves_check)

        # Cage X-ray checkbox
        self._cage_xray_check = make_checkbox("", checked=current_cage_xray, tooltip=_tip(
            QT_TRANSLATE_NOOP("_SettingsDialog",
                "Draws cage edit points and curves through the model surface."
            )))
        section_display.addRow(translate("_SettingsDialog", "Cage X-Ray:"), self._cage_xray_check)

        # Line Width spinbox
        self._lw_spin = make_double_spinbox(current_lw, 0.5, 20.0)
        section_display.addRow(translate("_SettingsDialog", "Line Width:"), self._lw_spin)

        # Point Size spinbox
        self._ps_spin = make_double_spinbox(current_ps, 1.0, 50.0)
        section_display.addRow(translate("_SettingsDialog", "Point Size:"), self._ps_spin)

        # Selection Outline Size spinbox
        self._sos_spin = make_int_spinbox(current_sos, 0, 8, tooltip=_tip(
            QT_TRANSLATE_NOOP("_SettingsDialog",
                "Width of the outline drawn around selected objects, in px.\n"
                "0 turns it off.\n"
                "<b>Default:</b> 2 px."
            )))
        section_display.addRow(translate("_SettingsDialog", "SDF Selection Outline (px):"),
                               self._sos_spin)

        # Crosshatch period spinbox
        self._hatch_size_spin = make_int_spinbox(current_hatch_size, 0, 64, suffix=" px",
            tooltip=_tip(QT_TRANSLATE_NOOP("_SettingsDialog",
                "Spacing between crosshatch pattern lines on subtractive SDF objects, in px.\n"
                "0 turns crosshatching off.\n"
                "<b>Default:</b> 8 px."
            )))
        section_display.addRow(translate("_SettingsDialog", "Subtractive Crosshatch:"),
                               self._hatch_size_spin)

        # Crosshatch colour button -- opens QColorDialog, paints its own swatch.
        self._hatch_color = tuple(current_hatch_color)
        self._hatch_color_btn = QtWidgets.QPushButton()
        self._hatch_color_btn.setToolTip(rich_tooltip("_SettingsDialog", QT_TRANSLATE_NOOP("_SettingsDialog",
            "Picks the line color for subtractive crosshatching."
        )))
        self._paint_hatch_swatch()
        self._hatch_color_btn.clicked.connect(self._on_pick_hatch_color)
        section_display.addRow(translate("_SettingsDialog", "Crosshatch Color:"),
                               self._hatch_color_btn)

        # Crosshatch strength
        self._hatch_strength_spin = make_double_spinbox(
            current_hatch_strength, 0.0, 1.0, step=0.05, decimals=2,
            tooltip=_tip(QT_TRANSLATE_NOOP("_SettingsDialog",
                "Opacity of the crosshatch lines over the body color.\n"
                "<b>Lower:</b> fainter lines, body color shows through.\n"
                "<b>Higher:</b> bolder, more opaque lines.\n"
                "<b>Default:</b> 1.0."
            )))
        section_display.addRow(translate("_SettingsDialog", "Crosshatch Strength:"),
                               self._hatch_strength_spin)

        # Ghost cutters checkbox
        self._ghost_check = make_checkbox("", checked=get_ghost_cutters(), tooltip=_tip(
            QT_TRANSLATE_NOOP("_SettingsDialog",
                "Draws a Cut or Common node's cutter as a see-through, hatched ghost you can click, where the node's ghost toggle is on.\n"
                "Off: ghosts are not drawn, and the extra GPU volume they need is not allocated.\n"
                "<b>Default:</b> on."
            )))
        section_display.addRow(translate("_SettingsDialog", "Ghost Cutters:"), self._ghost_check)

        # ── Group: Snapping ──
        from freecad.fields.core.fld_settings import (
            get_snap_grid_step, get_snap_angle_step,
            get_snap_vertex_enabled, get_snap_pixel_radius,
            get_snap_guide_enabled, get_snap_guide_line_color, get_snap_guide_line_width,
            get_snap_detent_color, get_snap_detent_size, get_snap_detent_interval,
            get_snap_grid_color, get_snap_grid_line_width,
            get_snap_guide_extent_px, get_snap_grid_extent_steps, get_snap_marker_size_px
        )
        self._snap_grid_spin = make_double_spinbox(
            get_snap_grid_step(), 0.0, 1000.0, step=0.5, decimals=2, suffix=" mm",
            tooltip=_tip(QT_TRANSLATE_NOOP("_SettingsDialog",
                "Step that moves snap to, in mm.\n"
                "0 turns grid snapping off.\n"
                "<b>Default:</b> 1.0 mm."
            )))
        section_snapping.addRow(translate("_SettingsDialog", "Grid Step:"), self._snap_grid_spin)

        self._snap_angle_spin = make_double_spinbox(
            get_snap_angle_step(), 0.0, 180.0, step=5.0, decimals=1, suffix=" °",
            tooltip=_tip(QT_TRANSLATE_NOOP("_SettingsDialog",
                "Angle that rotations snap to, in °.\n"
                "0 turns angle snapping off.\n"
                "<b>Default:</b> 15.0°."
            )))
        section_snapping.addRow(translate("_SettingsDialog", "Angle Step:"), self._snap_angle_spin)

        self._snap_vertex_check = make_checkbox("", checked=get_snap_vertex_enabled(), tooltip=_tip(
            QT_TRANSLATE_NOOP("_SettingsDialog",
                "Snaps cursor positions to nearby control points and primitive origins."
            )))
        section_snapping.addRow(translate("_SettingsDialog", "Vertex Snapping:"),
                                self._snap_vertex_check)

        self._snap_pixel_spin = make_double_spinbox(
            get_snap_pixel_radius(), 1.0, 100.0, step=1.0, decimals=1, suffix=" px",
            tooltip=_tip(QT_TRANSLATE_NOOP("_SettingsDialog",
                "Screen distance within which the cursor snaps to a point or origin, in px.\n"
                "<b>Lower:</b> requires more precise targeting.\n"
                "<b>Higher:</b> grabs points from farther away.\n"
                "<b>Default:</b> 12.0 px."
            )))
        section_snapping.addRow(translate("_SettingsDialog", "Pixel Radius:"),
                                self._snap_pixel_spin)

        self._snap_guide_enabled_check = make_checkbox("", checked=get_snap_guide_enabled())
        section_snapping.addRow(translate("_SettingsDialog", "Show Snap Guides:"),
                                self._snap_guide_enabled_check)

        self._guide_line_color = tuple(get_snap_guide_line_color())
        self._guide_line_color_btn = QtWidgets.QPushButton()
        self._guide_line_color_btn.setToolTip(rich_tooltip("_SettingsDialog", QT_TRANSLATE_NOOP("_SettingsDialog",
            "Picks the color for snap guide lines."
        )))
        self._paint_guide_line_swatch()
        self._guide_line_color_btn.clicked.connect(self._on_pick_guide_line_color)
        section_snapping.addRow(translate("_SettingsDialog", "Guide Line Color:"),
                                self._guide_line_color_btn)

        self._guide_line_width_spin = make_double_spinbox(
            get_snap_guide_line_width(), 0.5, 10.0, step=0.5, decimals=1, suffix=" px")
        section_snapping.addRow(translate("_SettingsDialog", "Guide Line Width:"),
                                self._guide_line_width_spin)

        self._detent_color = tuple(get_snap_detent_color())
        self._detent_color_btn = QtWidgets.QPushButton()
        self._detent_color_btn.setToolTip(rich_tooltip("_SettingsDialog", QT_TRANSLATE_NOOP("_SettingsDialog",
            "Picks the color for snap detent dots."
        )))
        self._paint_detent_swatch()
        self._detent_color_btn.clicked.connect(self._on_pick_detent_color)
        section_snapping.addRow(translate("_SettingsDialog", "Detent Color:"),
                                self._detent_color_btn)

        self._detent_size_spin = make_int_spinbox(
            get_snap_detent_size(), 0, 20, suffix=" px",
            tooltip=_tip(QT_TRANSLATE_NOOP("_SettingsDialog",
                "Diameter of the snap detent dots, in px.\n"
                "0 hides the dots.\n"
                "<b>Default:</b> 5 px."
            )))
        section_snapping.addRow(translate("_SettingsDialog", "Detent Size:"),
                                self._detent_size_spin)

        self._detent_interval_spin = make_int_spinbox(
            get_snap_detent_interval(), 1, 1000, suffix=" steps",
            tooltip=_tip(QT_TRANSLATE_NOOP("_SettingsDialog",
                "Number of snap steps between visible detent dots.\n"
                "Snapping still stops at every step; this only controls visual landmarks.\n"
                "<b>Default:</b> 10 steps."
            )))
        section_snapping.addRow(translate("_SettingsDialog", "Detent Every:"),
                                self._detent_interval_spin)

        self._grid_color = tuple(get_snap_grid_color())
        self._grid_color_btn = QtWidgets.QPushButton()
        self._grid_color_btn.setToolTip(rich_tooltip("_SettingsDialog", QT_TRANSLATE_NOOP("_SettingsDialog",
            "Picks the color for the planar snap grid lines."
        )))
        self._paint_grid_swatch()
        self._grid_color_btn.clicked.connect(self._on_pick_grid_color)
        section_snapping.addRow(translate("_SettingsDialog", "Grid Color:"), self._grid_color_btn)

        self._grid_line_width_spin = make_double_spinbox(
            get_snap_grid_line_width(), 0.5, 10.0, step=0.5, decimals=1, suffix=" px")
        section_snapping.addRow(translate("_SettingsDialog", "Grid Line Width:"),
                                self._grid_line_width_spin)

        self._guide_extent_spin = make_int_spinbox(
            get_snap_guide_extent_px(), 50, 2000, suffix=" px")
        section_snapping.addRow(translate("_SettingsDialog", "Guide Extent:"),
                                self._guide_extent_spin)

        self._grid_extent_spin = make_int_spinbox(
            get_snap_grid_extent_steps(), 1, 200, suffix=" steps")
        section_snapping.addRow(translate("_SettingsDialog", "Grid Extent:"),
                                self._grid_extent_spin)

        self._snap_marker_size_spin = make_int_spinbox(
            get_snap_marker_size_px(), 2, 40, suffix=" px")
        section_snapping.addRow(translate("_SettingsDialog", "Snap Marker Size:"),
                                self._snap_marker_size_spin)

        # ── Group 3: SDF Rendering and Meshing ──
        # Overall Rendering Quality combo box
        self._quality_combo = QtWidgets.QComboBox()
        self._quality_combo.addItem("Draft", 0)
        self._quality_combo.addItem("Balanced", 1)
        self._quality_combo.addItem("High", 2)
        self._quality_combo.addItem("Ultra", 3)
        idx = self._quality_combo.findData(get_render_quality())
        if idx >= 0:
            self._quality_combo.setCurrentIndex(idx)
        self._quality_combo.setToolTip(rich_tooltip("_SettingsDialog", QT_TRANSLATE_NOOP("_SettingsDialog",
            "SDF ray-marching quality preset.\n"
            "Draft: fastest navigation, lowest step count.\n"
            "Balanced: good balance of smoothness and interactive speed.\n"
            "High: detailed surfaces, higher GPU load.\n"
            "Ultra: full resolution without viewport downscaling.\n"
            "<b>Default:</b> Balanced."
        )))
        section_rendering.addRow(translate("_SettingsDialog", "Rendering Quality:"),
                                 self._quality_combo)

        # Project accuracy target (slicing / CAM)
        section_rendering.addRow(translate("_SettingsDialog", "Model Tolerance (mm):"),
                                 self._tol_spin)

        # GPU evaluation checkbox
        self._gpu_eval_check = make_checkbox("", checked=get_gpu_field_eval(), tooltip=_tip(
            QT_TRANSLATE_NOOP("_SettingsDialog",
                "Uses OpenGL compute shaders to accelerate SDF evaluation and volume baking where supported."
            )))
        section_rendering.addRow(translate("_SettingsDialog", "Enable GPU Evaluation:"),
                                 self._gpu_eval_check)

        # Voxel Grid Resolution combo box
        self._voxel_res_combo = QtWidgets.QComboBox()
        for res in (128, 256, 384, 512):
            self._voxel_res_combo.addItem(str(res), res)
        idx = self._voxel_res_combo.findData(get_voxel_grid_resolution())
        if idx >= 0:
            self._voxel_res_combo.setCurrentIndex(idx)
        self._voxel_res_combo.setToolTip(rich_tooltip("_SettingsDialog", QT_TRANSLATE_NOOP("_SettingsDialog",
            "Voxels across the shortest side of a shape that is drawn from voxels: voxel fields, "
            "cages, clear materials and very complex shapes. Primitives are drawn exactly, "
            "modifiers and noise included, and don't use it.\n"
            "<b>Lower:</b> faster volume bakes, less VRAM.\n"
            "<b>Higher:</b> sharper features, more VRAM, up to the memory budget below.\n"
            "<b>Default:</b> 256."
        )))
        section_rendering.addRow(translate("_SettingsDialog", "Voxel Grid Resolution:"),
                                 self._voxel_res_combo)

        self._voxel_mem_combo = QtWidgets.QComboBox()
        for mb in (256, 512, 1024, 2048, 4096):
            self._voxel_mem_combo.addItem(f"{mb} MB", mb)
        idx = self._voxel_mem_combo.findData(get_voxel_memory_mb())
        if idx >= 0:
            self._voxel_mem_combo.setCurrentIndex(idx)
        self._voxel_mem_combo.setToolTip(rich_tooltip("_SettingsDialog", QT_TRANSLATE_NOOP("_SettingsDialog",
            "GPU memory the scene volume may use. When the surfaces would need more, "
            "the voxel grows until they fit.\n"
            "<b>Lower:</b> safer on small GPUs; large scenes coarsen sooner.\n"
            "<b>Higher:</b> fine detail on large scenes.\n"
            "<b>Default:</b> 4096 MB."
        )))
        section_rendering.addRow(translate("_SettingsDialog", "Voxel Memory Budget:"),
                                 self._voxel_mem_combo)

        self._normal_tap_spin = make_double_spinbox(
            get_normal_tap_voxels(), 0.005, 4.0, step=0.1, decimals=3,
            tooltip=_tip(QT_TRANSLATE_NOOP("_SettingsDialog",
                "How far apart the points are that find each surface's direction, in scene voxels.\n"
                "This is <b>not</b> the voxel size (see Voxel Grid Resolution).\n"
                "<b>Lower:</b> crisper small features; deformed parts and smooth surfaces show banding.\n"
                "<b>Higher:</b> smoother shading; features smaller than a few voxels blur.\n"
                "<b>Default:</b> 0.1. <b>Typical:</b> 0.05–0.5."
            )))
        section_rendering.addRow(translate("_SettingsDialog", "Normal Sample Spacing:"),
                                 self._normal_tap_spin)

        # Warp Resolution combo box
        self._warp_res_combo = QtWidgets.QComboBox()
        self._warp_res_combo.addItem("16 (fast)", 16)
        self._warp_res_combo.addItem("32 (balanced)", 32)
        self._warp_res_combo.addItem("64 (smooth)", 64)
        idx = self._warp_res_combo.findData(get_sdf_warp_resolution())
        if idx >= 0:
            self._warp_res_combo.setCurrentIndex(idx)
        self._warp_res_combo.setToolTip(rich_tooltip("_SettingsDialog", QT_TRANSLATE_NOOP("_SettingsDialog",
            "Grid resolution for the 3D cage deformation warp volume.\n"
            "<b>Lower:</b> faster cage drag updates.\n"
            "<b>Higher:</b> smoother deformation transitions.\n"
            "<b>Default:</b> 32 (balanced)."
        )))
        section_rendering.addRow(translate("_SettingsDialog", "Warp Resolution:"),
                                 self._warp_res_combo)

        # Ray March cell size / resolution
        section_rendering.addRow(translate("_SettingsDialog", "Ray March Resolution (mm):"),
                                 self._rm_res_spin)

        # Max SDF Render Size spinbox (10mm to 100m)
        self._mss_spin = make_double_spinbox(
            current_mss, 10.0, 100000.0,
            tooltip=_tip(QT_TRANSLATE_NOOP("_SettingsDialog",
                "Largest dimension allowed for an individual SDF field, in mm.\n"
                "Fields exceeding this are clipped during preview rendering.\n"
                "<b>Default:</b> 2000.0 mm."
            )))
        section_rendering.addRow(translate("_SettingsDialog", "Max SDF Render Size (mm):"),
                                 self._mss_spin)

        # Near Clip Distance
        section_rendering.addRow(translate("_SettingsDialog", "Near Clip Distance (mm):"),
                                 self._near_clip_spin)

        # Cage Patch Type combo box
        self._cage_patch_combo = QtWidgets.QComboBox()
        self._cage_patch_combo.addItem("Bilinear Coons", 0)
        self._cage_patch_combo.addItem("Bicubic Coons", 1)
        self._cage_patch_combo.addItem("Gregory-Coons", 2)
        idx = self._cage_patch_combo.findData(get_cage_patch_type())
        if idx >= 0:
            self._cage_patch_combo.setCurrentIndex(idx)
        self._cage_patch_combo.setToolTip(rich_tooltip("_SettingsDialog", QT_TRANSLATE_NOOP("_SettingsDialog",
            "Surface interpolation method for quad faces in cage objects.\n"
            "Bilinear Coons: linear boundary blending, fastest.\n"
            "Bicubic Coons: C1 tangent continuity across patches.\n"
            "Gregory-Coons: compatible corner twists without twist artifacts.\n"
            "<b>Default:</b> Bilinear Coons."
        )))
        section_rendering.addRow(translate("_SettingsDialog", "Cage Patch Type:"),
                                 self._cage_patch_combo)

        # Heightmap Resolution combo box
        self._hmap_res_combo = QtWidgets.QComboBox()
        self._hmap_res_combo.addItem("128x128", 128)
        self._hmap_res_combo.addItem("256x256", 256)
        self._hmap_res_combo.addItem("512x512", 512)
        idx = self._hmap_res_combo.findData(get_heightmap_resolution())
        if idx >= 0:
            self._hmap_res_combo.setCurrentIndex(idx)
        self._hmap_res_combo.setToolTip(rich_tooltip("_SettingsDialog", QT_TRANSLATE_NOOP("_SettingsDialog",
            "Texture resolution used when baking heightmaps for curved surface extrusions.\n"
            "<b>Lower:</b> faster baking, uses less memory.\n"
            "<b>Higher:</b> finer displacement detail.\n"
            "<b>Default:</b> 256x256."
        )))
        section_rendering.addRow(translate("_SettingsDialog", "Heightmap Resolution:"),
                                 self._hmap_res_combo)

        # Max Bounds spinbox (100mm to 1km), last row of the section
        self._mb_spin = make_double_spinbox(current_mb, 100.0, 1000000.0)
        section_rendering.addRow(translate("_SettingsDialog", "Max Bounds (mm):"), self._mb_spin)

        # ── Group 2: Interaction and Dragging ──
        # Simplify Cage Drag checkbox
        self._simplify_cage_drag_check = make_checkbox(
            "", checked=current_simplify_cage_drag, tooltip=_tip(
                QT_TRANSLATE_NOOP("_SettingsDialog",
                    "Simplifies the cage surface and uses fewer iterations while dragging for smoother interaction."
                )))
        section_interaction.addRow(translate("_SettingsDialog", "Simplify Cage Drag:"),
                                   self._simplify_cage_drag_check)

        # Menu Style combo
        from freecad.fields.core.fld_settings import (get_menu_style, MENU_STYLE_LIST,
                                                      MENU_STYLE_RADIAL)
        self._menu_style_combo = QtWidgets.QComboBox()
        self._menu_style_combo.addItem("List", MENU_STYLE_LIST)
        self._menu_style_combo.addItem("Radial", MENU_STYLE_RADIAL)
        idx = self._menu_style_combo.findData(get_menu_style())
        if idx >= 0:
            self._menu_style_combo.setCurrentIndex(idx)
        self._menu_style_combo.setToolTip(rich_tooltip("_SettingsDialog", QT_TRANSLATE_NOOP("_SettingsDialog",
            "How the right-click menu opens.\n"
            "<b>List:</b> a drop-down list at the cursor.\n"
            "<b>Radial:</b> a ring at the cursor; click a slice, or press and drag to it and release.\n"
            "<b>Default:</b> Radial."
        )))
        section_interaction.addRow(translate("_SettingsDialog", "Menu Style:"),
                                   self._menu_style_combo)

        # Pie Radius spinbox
        from freecad.fields.core.fld_settings import (get_pie_radius, PIE_RADIUS_MIN,
                                                      PIE_RADIUS_MAX)
        self._pie_radius_spin = make_int_spinbox(
            get_pie_radius(), PIE_RADIUS_MIN, PIE_RADIUS_MAX, step=5, suffix=" px",
            tooltip=_tip(QT_TRANSLATE_NOOP("_SettingsDialog",
                "Distance from the centre of the radial menu to its buttons, in px.\n"
                "Applies when Menu Style is Radial, and to the long-press pick menu.\n"
                "<b>Default:</b> 105 px."
            )))
        section_interaction.addRow(translate("_SettingsDialog", "Pie Radius:"),
                                   self._pie_radius_spin)
        self._menu_style_combo.currentIndexChanged.connect(self._sync_pie_radius)
        self._sync_pie_radius()

        # Picking Radius spinbox
        self._pr_spin = make_double_spinbox(current_pr, 1.0, 50.0)
        section_interaction.addRow(translate("_SettingsDialog", "Picking Radius (mm):"),
                                   self._pr_spin)

        # Interactive Throttle spinbox
        self._throttle_spin = make_double_spinbox(
            get_interactive_throttle_interval(), 0.0, 1.0, step=0.005, decimals=3,
            tooltip=_tip(QT_TRANSLATE_NOOP("_SettingsDialog",
                "Shortest time between viewport updates while you drag, in s.\n"
                "<b>Lower:</b> smoother, more CPU.\n"
                "<b>Higher:</b> choppier, less CPU.\n"
                "<b>Default:</b> 0.025 s."
            )))
        section_interaction.addRow(translate("_SettingsDialog", "Interactive Throttle (s):"),
                                   self._throttle_spin)

        # Drag Tick Rate spinbox
        self._drag_tick_spin = make_int_spinbox(
            current_dtr, 1, 120, suffix=" Hz",
            tooltip=_tip(QT_TRANSLATE_NOOP("_SettingsDialog",
                "Target update rate for interactive dragging, in Hz.\n"
                "<b>Lower:</b> less CPU load, may feel sluggish.\n"
                "<b>Higher:</b> more responsive cursor tracking, more CPU load.\n"
                "<b>Default:</b> 30 Hz."
            )))
        section_interaction.addRow(translate("_SettingsDialog", "Drag Tick Rate:"),
                                   self._drag_tick_spin)

        # ── Group 4: Diagnostics ──
        # Debug Logging — master switch + per-category toggles
        from freecad.fields.core.fld_logger import (get_enable_debug_log, get_debug_category,
                                     DEBUG_CATEGORIES, get_enable_crash_log)
        self._debug_check = make_checkbox("", checked=get_enable_debug_log(), tooltip=_tip(
            QT_TRANSLATE_NOOP("_SettingsDialog",
                "Master toggle for debug output in the FreeCAD Report View and console.\n"
                "When off, suppresses all category debug messages."
            )))
        section_diagnostics.addRow(translate("_SettingsDialog", "Enable Debug Logging:"),
                                   self._debug_check)

        # Per-category checkboxes (Render is very verbose and off by default)
        self._debug_cat_checks = {}
        for cat in DEBUG_CATEGORIES:
            chk = make_checkbox("", checked=get_debug_category(cat),
                                tooltip=_tip(_DEBUG_CAT_TOOLTIPS[cat]))
            # Gray out category rows when the master switch is off
            chk.setEnabled(self._debug_check.isChecked())
            self._debug_cat_checks[cat] = chk
            section_diagnostics.addRow(translate("_SettingsDialog", _DEBUG_CAT_LABELS[cat]), chk)
        self._debug_check.toggled.connect(self._sync_debug_cats)

        # Crash Logging
        self._log_check = make_checkbox("", checked=get_enable_crash_log(), tooltip=_tip(
            QT_TRANSLATE_NOOP("_SettingsDialog",
                "Writes unexpected errors and crash tracebacks to Fields.log in the FreeCAD user data folder."
            )))
        section_diagnostics.addRow(translate("_SettingsDialog", "Enable Crash Logs:"),
                                   self._log_check)

        # Performance Profiler
        from freecad.fields.core.fld_settings import get_perf_profiler_enabled
        self._perf_check = make_checkbox("", checked=get_perf_profiler_enabled(), tooltip=_tip(
            QT_TRANSLATE_NOOP("_SettingsDialog",
                "Logs execution timings for mesh generation, volume baking, and render passes."
            )))
        section_diagnostics.addRow(translate("_SettingsDialog", "Enable Performance Profiler:"),
                                   self._perf_check)

        # Experimental features
        from freecad.fields.core.fld_settings import get_experimental_enabled
        self._experimental_check = make_checkbox("", checked=get_experimental_enabled(), tooltip=_tip(
            QT_TRANSLATE_NOOP("_SettingsDialog",
                "Shows tools that are not finished yet, with red-framed icons:\n"
                "SDF CNC Toolpath, SDF to Shape, Convert B-Rep / CSG to SDF,\n"
                "and the Session recording commands.\n"
                "Restart FreeCAD to apply."
            )))
        section_diagnostics.addRow(translate("_SettingsDialog", "Enable Experimental Features:"),
                                   self._experimental_check)

        # Something switched on in here must not be hidden.
        if any(box.isChecked() for box in (
                self._debug_check, self._perf_check, self._experimental_check)):
            section_diagnostics.setExpanded(True)

        # Dialog Button Box at the bottom
        btn_box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        btn_box.accepted.connect(self._on_accept)
        btn_box.rejected.connect(self.reject)
        main_layout.addWidget(btn_box)

    def _sync_debug_cats(self, checked: bool):
        """Grey the per-category debug boxes while Enable Debug Logging is off."""
        for c in self._debug_cat_checks.values():
            c.setEnabled(checked)

    def _sync_pie_radius(self, _index=None):
        """Pie Radius applies only while Menu Style is Radial (reads the index, not the text)."""
        from freecad.fields.core.fld_settings import MENU_STYLE_RADIAL
        self._pie_radius_spin.setEnabled(
            self._menu_style_combo.currentIndex() == MENU_STYLE_RADIAL)

    def _paint_hatch_swatch(self):
        """Show the current hatch colour as the button's background."""
        r, g, b = self._hatch_color
        self._hatch_color_btn.setStyleSheet(
            f"background-color: rgb({int(r * 255)}, {int(g * 255)}, {int(b * 255)});"
            " min-height: 18px;")

    def _on_pick_hatch_color(self):
        r, g, b = self._hatch_color
        initial = QtGui.QColor(int(r * 255), int(g * 255), int(b * 255))
        picked = QtWidgets.QColorDialog.getColor(initial, self, "Crosshatch Color")
        if picked.isValid():
            self._hatch_color = (picked.redF(), picked.greenF(), picked.blueF())
            self._paint_hatch_swatch()

    def _paint_guide_line_swatch(self):
        r, g, b = self._guide_line_color
        self._guide_line_color_btn.setStyleSheet(
            f"background-color: rgb({int(r * 255)}, {int(g * 255)}, {int(b * 255)});"
            " min-height: 18px;")

    def _on_pick_guide_line_color(self):
        r, g, b = self._guide_line_color
        initial = QtGui.QColor(int(r * 255), int(g * 255), int(b * 255))
        picked = QtWidgets.QColorDialog.getColor(initial, self, "Guide Line Color")
        if picked.isValid():
            self._guide_line_color = (picked.redF(), picked.greenF(), picked.blueF())
            self._paint_guide_line_swatch()

    def _paint_detent_swatch(self):
        r, g, b = self._detent_color
        self._detent_color_btn.setStyleSheet(
            f"background-color: rgb({int(r * 255)}, {int(g * 255)}, {int(b * 255)});"
            " min-height: 18px;")

    def _on_pick_detent_color(self):
        r, g, b = self._detent_color
        initial = QtGui.QColor(int(r * 255), int(g * 255), int(b * 255))
        picked = QtWidgets.QColorDialog.getColor(initial, self, "Detent Color")
        if picked.isValid():
            self._detent_color = (picked.redF(), picked.greenF(), picked.blueF())
            self._paint_detent_swatch()

    def _paint_grid_swatch(self):
        r, g, b = self._grid_color
        self._grid_color_btn.setStyleSheet(
            f"background-color: rgb({int(r * 255)}, {int(g * 255)}, {int(b * 255)});"
            " min-height: 18px;")

    def _on_pick_grid_color(self):
        r, g, b = self._grid_color
        initial = QtGui.QColor(int(r * 255), int(g * 255), int(b * 255))
        picked = QtWidgets.QColorDialog.getColor(initial, self, "Grid Color")
        if picked.isValid():
            self._grid_color = (picked.redF(), picked.greenF(), picked.blueF())
            self._paint_grid_swatch()

    def _on_accept(self):
        from freecad.fields.core.objects.fld_object import refresh_all_fld_objects
        from freecad.fields.core.fld_settings import (set_show_wireframe, set_line_width, set_point_size,
                                    set_picking_radius,
                                    set_max_bounds, set_perf_profiler_enabled,
                                     set_near_clip_distance, apply_near_clip_override,
                                     set_interactive_throttle_interval, set_ray_march_cell_size,
                                     set_max_sdf_render_size, set_sdf_selection_outline_size,
                                     set_hatch_size, set_hatch_color, set_hatch_strength,
                                     set_ghost_cutters,
                                      set_drag_tick_rate, set_render_quality,
                                      set_show_cage_curves, set_cage_xray, set_cage_patch_type, set_simplify_cage_drag,
                                      set_heightmap_resolution, set_gpu_field_eval,
                                      set_sdf_warp_resolution, set_voxel_grid_resolution,
                                      set_voxel_memory_mb,
                                      set_model_tolerance, set_normal_tap_voxels,
                                      set_menu_style, set_pie_radius,
                                      set_experimental_enabled, get_experimental_enabled)
        from freecad.fields.core.fld_logger import set_enable_crash_log
        wire = self._wire_check.isChecked()
        show_cage_curves = self._cage_curves_check.isChecked()
        cage_xray = self._cage_xray_check.isChecked()
        simplify_cage_drag = self._simplify_cage_drag_check.isChecked()
        lw = self._lw_spin.value()
        ps = self._ps_spin.value()
        pr = self._pr_spin.value()
        mb = self._mb_spin.value()
        sos = self._sos_spin.value()
        dtr = self._drag_tick_spin.value()

        set_show_wireframe(wire)
        set_show_cage_curves(show_cage_curves)
        set_cage_xray(cage_xray)
        set_simplify_cage_drag(simplify_cage_drag)
        set_line_width(lw)
        set_point_size(ps)
        set_picking_radius(pr)
        set_max_bounds(mb)
        set_max_sdf_render_size(self._mss_spin.value())
        set_perf_profiler_enabled(self._perf_check.isChecked())
        experimental = self._experimental_check.isChecked()
        if experimental != get_experimental_enabled():
            set_experimental_enabled(experimental)
            show_info_dialog(
                self, "Fields", "Restart FreeCAD to show or hide experimental features.")
        set_interactive_throttle_interval(self._throttle_spin.value())
        set_drag_tick_rate(dtr)


        set_enable_crash_log(self._log_check.isChecked())

        # Debug logging: master + per-category, then refresh the cached switches
        from freecad.fields.core.fld_logger import (set_enable_debug_log, set_debug_category,
                                     refresh_settings)
        set_enable_debug_log(self._debug_check.isChecked())
        for cat, chk in self._debug_cat_checks.items():
            set_debug_category(cat, chk.isChecked())
        refresh_settings()

        set_near_clip_distance(self._near_clip_spin.value())
        apply_near_clip_override()

        set_ray_march_cell_size(self._rm_res_spin.value())
        set_model_tolerance(self._tol_spin.value())
        set_sdf_selection_outline_size(sos)
        set_hatch_size(self._hatch_size_spin.value())
        set_hatch_color(self._hatch_color)
        set_hatch_strength(self._hatch_strength_spin.value())
        set_ghost_cutters(self._ghost_check.isChecked())
        set_render_quality(self._quality_combo.itemData(self._quality_combo.currentIndex()))
        set_cage_patch_type(self._cage_patch_combo.itemData(self._cage_patch_combo.currentIndex()))
        set_menu_style(self._menu_style_combo.itemData(self._menu_style_combo.currentIndex()))
        set_pie_radius(self._pie_radius_spin.value())
        set_heightmap_resolution(self._hmap_res_combo.itemData(self._hmap_res_combo.currentIndex()))

        set_gpu_field_eval(self._gpu_eval_check.isChecked())
        set_voxel_grid_resolution(self._voxel_res_combo.itemData(self._voxel_res_combo.currentIndex()))
        set_voxel_memory_mb(self._voxel_mem_combo.itemData(self._voxel_mem_combo.currentIndex()))
        set_normal_tap_voxels(self._normal_tap_spin.value())
        set_sdf_warp_resolution(self._warp_res_combo.itemData(self._warp_res_combo.currentIndex()))

        # Snapping preferences
        from freecad.fields.core.fld_settings import (
            set_snap_grid_step, set_snap_angle_step,
            set_snap_vertex_enabled, set_snap_pixel_radius,
            set_snap_guide_enabled, set_snap_guide_line_color, set_snap_guide_line_width,
            set_snap_detent_color, set_snap_detent_size, set_snap_detent_interval,
            set_snap_grid_color, set_snap_grid_line_width,
            set_snap_guide_extent_px, set_snap_grid_extent_steps, set_snap_marker_size_px,
        )
        set_snap_grid_step(self._snap_grid_spin.value())
        set_snap_angle_step(self._snap_angle_spin.value())
        set_snap_vertex_enabled(self._snap_vertex_check.isChecked())
        set_snap_pixel_radius(self._snap_pixel_spin.value())

        set_snap_guide_enabled(self._snap_guide_enabled_check.isChecked())
        set_snap_guide_line_color(self._guide_line_color)
        set_snap_guide_line_width(self._guide_line_width_spin.value())
        set_snap_detent_color(self._detent_color)
        set_snap_detent_size(self._detent_size_spin.value())
        set_snap_detent_interval(self._detent_interval_spin.value())
        set_snap_grid_color(self._grid_color)
        set_snap_grid_line_width(self._grid_line_width_spin.value())
        set_snap_guide_extent_px(self._guide_extent_spin.value())
        set_snap_grid_extent_steps(self._grid_extent_spin.value())
        set_snap_marker_size_px(self._snap_marker_size_spin.value())


        # Apply to all existing objects
        refresh_all_fld_objects()

        fld_logger.info(f"Fields Settings: wire={wire}, lw={lw}, ps={ps}, pr={pr}, mb={mb}")
        self.accept()
