# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/tool_voxel_field.py

Editor tool and task panel for the discrete 3D voxel SDF field: dimensions,
grid resolution, sampling mode, and in-place carve/deposit sculpting.
"""
import copy
import FreeCAD
from PySide import QtWidgets, QtCore
from freecad.fields.tools.fld_sdf_tool_base import FldSdfModifierToolBase
from freecad.fields.core.input.fld_gui_utils import DynamicLimitSlider, DynamicLimitIntSlider
from freecad.fields.core.graph.voxel_access import node_voxel, node_voxel_params, write_node_voxel
from freecad.fields.core.graph.modifier_access import ModifierNodeAdapter
from freecad.fields.core.graph.field_nodes import placement_from_param
from freecad.fields.core.objects import sculpt_store
from freecad.fields.core import fld_logger
from freecad.fields.ui_helpers import set_param_key

_DEFAULT_BRUSH = ("carve", 15.0, 0.0)  # mode, radius mm, smooth k


class VoxelFieldTaskPanel:
    def __init__(self, tool):
        self.tool = tool
        self._shown = ([100.0] * 3, [32] * 3)   # slider values _on_changed last acted on
        self.form = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(self.form)
        layout.setContentsMargins(10, 10, 10, 10)

        # ── Size Group ──────────────────────────────────────────────────────────
        size_grp = QtWidgets.QGroupBox("Dimensions (mm)")
        sl = QtWidgets.QFormLayout(size_grp)
        layout.addWidget(size_grp)

        self.sizex_slider = DynamicLimitSlider(value=100.0, min_val=1.0, max_val=500.0, step=1.0, decimals=1,
                                               key="size.x")
        self.sizex_slider.valueChanged.connect(self._on_changed)
        sl.addRow("Size X:", self.sizex_slider)

        self.sizey_slider = DynamicLimitSlider(value=100.0, min_val=1.0, max_val=500.0, step=1.0, decimals=1,
                                               key="size.y")
        self.sizey_slider.valueChanged.connect(self._on_changed)
        sl.addRow("Size Y:", self.sizey_slider)

        self.sizez_slider = DynamicLimitSlider(value=100.0, min_val=1.0, max_val=500.0, step=1.0, decimals=1,
                                               key="size.z")
        self.sizez_slider.valueChanged.connect(self._on_changed)
        sl.addRow("Size Z:", self.sizez_slider)

        # ── Resolution Group ────────────────────────────────────────────────────
        res_grp = QtWidgets.QGroupBox("Grid Resolution (voxels)")
        rl = QtWidgets.QFormLayout(res_grp)
        layout.addWidget(res_grp)

        self.resx_slider = DynamicLimitIntSlider(value=32, min_val=4, max_val=128, step=2, key="resolution.x")
        self.resx_slider.valueChanged.connect(self._on_changed)
        rl.addRow("Res X:", self.resx_slider)

        self.resy_slider = DynamicLimitIntSlider(value=32, min_val=4, max_val=128, step=2, key="resolution.y")
        self.resy_slider.valueChanged.connect(self._on_changed)
        rl.addRow("Res Y:", self.resy_slider)

        self.resz_slider = DynamicLimitIntSlider(value=32, min_val=4, max_val=128, step=2, key="resolution.z")
        self.resz_slider.valueChanged.connect(self._on_changed)
        rl.addRow("Res Z:", self.resz_slider)

        # ── Mode & Appearance Group ─────────────────────────────────────────────
        opt_grp = QtWidgets.QGroupBox("Sampling & Mode")
        ol = QtWidgets.QFormLayout(opt_grp)
        layout.addWidget(opt_grp)

        self.interp_combo = QtWidgets.QComboBox()
        set_param_key(self.interp_combo, "interpolation")
        self.interp_combo.addItems(["Cubic", "Trilinear", "Nearest"])
        self.interp_combo.currentIndexChanged.connect(self._on_changed)
        ol.addRow("Interpolation:", self.interp_combo)

        # ── Sculpting / Carving Group ───────────────────────────────────────────
        sculpt_grp = QtWidgets.QGroupBox("Sculpting & Carving")
        scl = QtWidgets.QFormLayout(sculpt_grp)
        layout.addWidget(sculpt_grp)

        self.brush_mode_combo = QtWidgets.QComboBox()
        set_param_key(self.brush_mode_combo, "brush_mode")
        self.brush_mode_combo.addItems(["Carve (Cut)", "Deposit (Fuse)"])
        scl.addRow("Brush Mode:", self.brush_mode_combo)

        self.radius_slider = DynamicLimitSlider(value=15.0, min_val=1.0, max_val=100.0, step=1.0, decimals=1,
                                                key="brush_radius")
        scl.addRow("Brush Radius:", self.radius_slider)

        self.smooth_k_slider = DynamicLimitSlider(value=0.0, min_val=0.0, max_val=20.0, step=0.5, decimals=1,
                                                  key="smooth_k")
        scl.addRow("Smooth K:", self.smooth_k_slider)

        self.stamp_btn = QtWidgets.QPushButton("Apply Stamp at Center")
        set_param_key(self.stamp_btn, "stamp_at_center")
        self.stamp_btn.clicked.connect(self._on_stamp_center)
        scl.addRow("", self.stamp_btn)

        layout.addStretch()
        self.update_ui()

    def update_ui(self):
        tool = self.tool
        if not getattr(tool, "_sdf", None) or not getattr(tool, "_node_id", None):
            return
        self.sizex_slider.blockSignals(True)
        self.sizey_slider.blockSignals(True)
        self.sizez_slider.blockSignals(True)
        self.resx_slider.blockSignals(True)
        self.resy_slider.blockSignals(True)
        self.resz_slider.blockSignals(True)
        self.interp_combo.blockSignals(True)

        params = node_voxel_params(tool._sdf, tool._node_id)
        sz = params.get("size", [100.0] * 3)
        res = params.get("resolution", [32] * 3)
        interp = str(params.get("interpolation", "cubic")).capitalize()

        self.sizex_slider.setValue(float(sz[0]))
        self.sizey_slider.setValue(float(sz[1]))
        self.sizez_slider.setValue(float(sz[2]))
        self.resx_slider.setValue(int(res[0]))
        self.resy_slider.setValue(int(res[1]))
        self.resz_slider.setValue(int(res[2]))

        idx = self.interp_combo.findText(interp)
        if idx >= 0:
            self.interp_combo.setCurrentIndex(idx)

        self.sizex_slider.blockSignals(False)
        self.sizey_slider.blockSignals(False)
        self.sizez_slider.blockSignals(False)
        self.resx_slider.blockSignals(False)
        self.resy_slider.blockSignals(False)
        self.resz_slider.blockSignals(False)
        self.interp_combo.blockSignals(False)
        self._shown = self._slider_values()

    def _slider_values(self):
        """(size, resolution) as the sliders show them."""
        sz = [self.sizex_slider.value(), self.sizey_slider.value(), self.sizez_slider.value()]
        res = [self.resx_slider.value(), self.resy_slider.value(), self.resz_slider.value()]
        return sz, res

    def _set_resolution_sliders(self, res):
        """Show `res` on the resolution sliders without firing _on_changed."""
        sliders = (self.resx_slider, self.resy_slider, self.resz_slider)
        for sl, r in zip(sliders, res):
            sl.blockSignals(True)
            sl.setValue(int(r))
            sl.blockSignals(False)

    def _on_changed(self):
        tool = self.tool
        sdf = getattr(tool, "_sdf", None)
        node_id = getattr(tool, "_node_id", None)
        if not sdf or node_voxel(sdf, node_id) is None:
            return
        sz, res = self._slider_values()
        interp = self.interp_combo.currentText().lower()
        shown_sz, shown_res = self._shown
        self._shown = (list(sz), list(res))

        if sz != shown_sz:
            # A size change crops or extends with the spacing kept, so it also changes the
            # resolution: write both, and show the one the grid really has.
            size, resolution = self.tool.reframe_to(sz)
            self._set_resolution_sliders(resolution)
            self._shown = (list(sz), list(resolution))
        else:
            curr_params = node_voxel_params(sdf, node_id)
            if res != shown_res:
                self.tool.resample_frame_base(res)
            elif interp != curr_params.get("interpolation", "cubic"):
                self.tool.update_interpolation(interp)
        self.tool._commit_changes()

    def brush_settings(self):
        """(mode, radius, smooth_k) as the Sculpting group's widgets set them."""
        mode = "carve" if self.brush_mode_combo.currentIndex() == 0 else "deposit"
        return mode, self.radius_slider.value(), self.smooth_k_slider.value()

    def _on_stamp_center(self):
        mode, radius, smooth_k = self.brush_settings()
        self.tool.apply_sculpt_at(center=None, radius=radius, mode=mode, smooth_k=smooth_k)

    def accept(self):
        self.tool._dialog_open = False
        self.tool.finish()
        return True

    def reject(self):
        self.tool._dialog_open = False
        self.tool.cancel()
        return True


class VoxelFieldTool(FldSdfModifierToolBase):
    def __init__(self):
        super().__init__()
        self._sdf = None
        self._node_id = None

    def get_command_id(self):
        return "Fields_EditObject"

    def get_handled_types(self):
        return []

    def _make_panel(self):
        return VoxelFieldTaskPanel(self)

    def _brush_settings(self):
        """The open panel's brush settings, or the panel's own defaults when none is open."""
        panel = getattr(self, "panel", None)
        return panel.brush_settings() if panel is not None else _DEFAULT_BRUSH

    def edit_node(self, sdf, node_id, undo_base=None):
        """Edit a voxel_field node of an SDF part. A launching command that added the node
        passes `undo_base`, the undo-list length before its step: Cancel then undoes back to it
        and the node goes. Without one the session's base is marked when the tool opens."""
        if node_voxel(sdf, node_id) is None:
            fld_logger.warn(f"VoxelFieldTool.edit_node: {node_id!r} is not a voxel_field node of "
                            f"{getattr(sdf, 'Label', '?')!r}; nothing to edit.")
            return
        self._sdf = sdf
        self._node_id = node_id
        self._select_node = node_id
        if undo_base is not None:
            self._came_from_creation = True
            self._undo_base = undo_base
        self.edit_object(ModifierNodeAdapter(sdf, node_id))

    def edit_object(self, obj):
        super().edit_object(obj)
        self._initial_voxel_params = copy.deepcopy(node_voxel_params(self._sdf, self._node_id)) if self._sdf and self._node_id else None
        self._initial_grid = self._copy_of_current_grid()
        # Size changes in this session reframe from this grid, not from the last slider
        # position, so dragging a size down and back up brings the content back.
        self._frame_base = self._initial_grid
        self._frame_base_stale = False
        if self._initial_grid is not None and self._sdf and self._node_id:
            doc = getattr(self._sdf, "Document", None)
            params = node_voxel_params(self._sdf, self._node_id)
            key = params.get("storage_key")
            ver = int(params.get("grid_version", 0))
            if doc and key and sculpt_store.voxel_grid(doc, key, ver) is None:
                sculpt_store.put_voxel_grid(doc, key, ver, self._initial_grid, dirty=False)

    def _next_grid_version(self):
        params = node_voxel_params(self._sdf, self._node_id)
        return int(params.get("grid_version", 0)) + 1

    def _copy_of_current_grid(self, obj=None):
        """An independent copy of the grid the node builds now, or None."""
        sdf = self._sdf
        node_id = self._node_id
        if not sdf or node_voxel(sdf, node_id) is None:
            return None
        params = node_voxel_params(sdf, node_id)
        key = params.get("storage_key")
        doc = getattr(sdf, "Document", None)
        if not (doc and key):
            return None
        sz = params.get("size")
        res = params.get("resolution")
        sculpt_store.grid_for(
            doc, key,
            size=sz if sz is not None else [100.0, 100.0, 100.0],
            resolution=res if res is not None else [32, 32, 32],
            interpolation=params.get("interpolation", "cubic"),
        )
        src = sculpt_store.cached_grid(doc, key)
        if src is None:
            return None
        from freecad.fields.core.sdf.sdf.voxel_field import SdfVoxelField
        return SdfVoxelField(
            size=tuple(src.size),
            resolution=tuple(src.resolution),
            data=src.data.copy(),
            interpolation=src.interpolation,
            placement=src.placement,
        )

    def reframe_to(self, size):
        """Crop or extend the grid to `size` from the session's frame base.

        Puts the reframed grid in the store and returns the (size, resolution) the node must
        hold so that the next build finds nothing to change.
        """
        sdf = self._sdf
        node_id = self._node_id
        params = node_voxel_params(sdf, node_id)
        key = params.get("storage_key")
        doc = getattr(sdf, "Document", None)
        if self._frame_base_stale:
            # a stamp landed after the snapshot: reframe from the live grid so it is kept
            self._frame_base = sculpt_store.cached_grid(doc, key) or self._frame_base
            self._frame_base_stale = False
        base = self._frame_base
        if base is None or not (doc and key):
            return tuple(size), tuple(params.get("resolution", [32, 32, 32]))
        snapped_size, snapped_res = sculpt_store.snap_size(base, size)
        grid = sculpt_store.crop_or_extend_grid(base, size)
        current = sculpt_store.cached_grid(doc, key)
        if current is not None:
            # a fresh version, so a renderer holding the previous content refreshes
            grid.geometry_version = max(grid.geometry_version, current.geometry_version) + 1
        new_ver = self._next_grid_version()
        if doc and key:
            sculpt_store.put_voxel_grid(doc, key, new_ver, grid)
        interp = params.get("interpolation", "cubic")
        write_node_voxel(sdf, node_id, size=list(snapped_size), resolution=list(snapped_res),
                         interpolation=interp, grid_version=new_ver)
        return snapped_size, snapped_res

    def resample_frame_base(self, resolution=None):
        """After a resolution-only change: resample and store the new grid version."""
        sdf = self._sdf
        node_id = self._node_id
        params = node_voxel_params(sdf, node_id)
        key = params.get("storage_key")
        doc = getattr(sdf, "Document", None)
        curr = sculpt_store.cached_grid(doc, key) or self._copy_of_current_grid()
        if curr is None:
            return
        res = resolution if resolution is not None else params.get("resolution", [32, 32, 32])
        if tuple(curr.resolution) != tuple(res):
            order = 0 if curr.interpolation == "nearest" else 1
            res_tuple = tuple(int(r) for r in res)
            resampled = curr.resampled(res_tuple, order=order)
            resampled.geometry_version = curr.geometry_version + 1
        else:
            resampled = curr
        new_ver = self._next_grid_version()
        if doc and key:
            sculpt_store.put_voxel_grid(doc, key, new_ver, resampled)
        self._frame_base = resampled
        self._frame_base_stale = False
        sz = params.get("size", [100.0, 100.0, 100.0])
        interp = params.get("interpolation", "cubic")
        write_node_voxel(sdf, node_id, size=sz, resolution=list(res), interpolation=interp, grid_version=new_ver)

    def update_interpolation(self, interp):
        """After an interpolation-only change: update and store the new grid version."""
        sdf = self._sdf
        node_id = self._node_id
        params = node_voxel_params(sdf, node_id)
        key = params.get("storage_key")
        doc = getattr(sdf, "Document", None)
        curr = sculpt_store.cached_grid(doc, key) or self._copy_of_current_grid()
        if curr is None:
            return
        from freecad.fields.core.sdf.sdf.voxel_field import SdfVoxelField
        updated = SdfVoxelField(
            size=tuple(curr.size),
            resolution=tuple(curr.resolution),
            data=curr.data.copy(),
            interpolation=interp,
            placement=curr.placement,
        )
        updated.geometry_version = curr.geometry_version + 1
        new_ver = self._next_grid_version()
        if doc and key:
            sculpt_store.put_voxel_grid(doc, key, new_ver, updated)
        self._frame_base = updated
        self._frame_base_stale = False
        write_node_voxel(sdf, node_id, interpolation=interp, grid_version=new_ver)

    def finish(self):
        if self.panel:
            self.panel._on_changed()
        super().finish()

    def apply_sculpt_at(self, center=None, radius=None, mode="carve", smooth_k=0.0):
        """Applies an in-place carve or deposit operation to the voxel grid."""
        sdf = self._sdf
        node_id = self._node_id
        if not sdf or node_voxel(sdf, node_id) is None:
            return

        params = node_voxel_params(sdf, node_id)
        key = params.get("storage_key")
        doc = getattr(sdf, "Document", None)
        if not doc or not key:
            return

        pl_param = params.get("placement")
        pl_obj = None
        if pl_param is not None:
            try:
                pl_obj = pl_param if isinstance(pl_param, FreeCAD.Placement) else placement_from_param(pl_param)
            except Exception as e:
                fld_logger.debug(f"apply_sculpt_at: placement_from_param error: {e}")
                pl_obj = None

        fld = sculpt_store.cached_grid(doc, key)
        if fld is None:
            fld = sculpt_store.grid_for(
                doc, key,
                size=params.get("size", [100.0, 100.0, 100.0]),
                resolution=params.get("resolution", [32, 32, 32]),
                interpolation=params.get("interpolation", "cubic"),
                placement=pl_obj,
            )

        from freecad.fields.core.sdf.sdf.voxel_field import SdfVoxelField
        new_grid = SdfVoxelField(
            size=tuple(fld.size),
            resolution=tuple(fld.resolution),
            data=fld.data.copy(),
            interpolation=fld.interpolation,
            placement=fld.placement,
        )
        new_grid.geometry_version = fld.geometry_version + 1

        if center is None:
            center = FreeCAD.Vector(pl_obj.Base) if pl_obj is not None else FreeCAD.Vector(0, 0, 0)

        if radius is None:
            radius = self._brush_settings()[1]

        from freecad.fields.core.sdf.sdf.sphere import SdfSphereField
        sphere = SdfSphereField(center, radius)
        res = new_grid.stamp_local(sphere, operation="cut" if mode == "carve" else "add", smooth_k=smooth_k)
        if res is None:
            return

        new_ver = self._next_grid_version()
        sculpt_store.put_voxel_grid(doc, key, new_ver, new_grid)
        self._frame_base = new_grid
        self._frame_base_stale = True

        write_node_voxel(sdf, node_id, grid_version=new_ver)
        self._commit_changes(force=True)

    def _get_mouse_hit(self, event_dict):
        """Where on the surface the cursor is, or None when it is over nothing."""
        if not self.projector:
            return None
        return self.projector.get_surface_hit(event_dict)

    def on_button1_down(self, event_dict):
        """A click on the surface stamps there. The hit is world and the grid is in the node's
        param frame (the part's frame for a Voxel head), so the centre goes through
        param_transform's local_point first, and the radius and smooth width through
        local_length, as the sculpt brush's do."""
        pos = self._get_mouse_hit(event_dict)
        if pos is not None:
            from freecad.fields.core.graph.primitive_access import param_transform
            frame = param_transform(self._sdf, self._node_id)
            centre = frame.local_point(pos) if frame is not None else pos
            mode, radius, smooth_k = self._brush_settings()
            if frame is not None:
                radius = frame.local_length(radius)
                smooth_k = frame.local_length(smooth_k)   # the smooth width is a length in mm too
            self.apply_sculpt_at(center=centre, radius=radius, mode=mode, smooth_k=smooth_k)
            return True
        return super().on_button1_down(event_dict)

