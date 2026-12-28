# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import FreeCAD
from PySide import QtGui, QtWidgets, QtCore
from freecad.fields.core.graph.modifier_access import one_undo_step
from freecad.fields.tools.fld_base import DragTimerMixin
from freecad.fields.tools.fld_sdf_tool_base import FldSdfModifierToolBase, DirectionGizmoMixin
import os
from freecad.fields.core import fld_logger
from freecad.fields.core.input.fld_gui_utils import DynamicLimitSlider
from freecad.fields.tools.primitive_creator_base import GIZMO_HIT_TOLERANCE_MULT
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip, set_param_key, make_checkbox
from pivy import coin


def heightmap_start_dir(current_path="") -> str:
    """Where the image browser opens: the folder of the image already chosen,
    else the addon's bundled textures. Passing "" drops the dialog in whatever
    the process's cwd happens to be, which for FreeCAD is rarely useful."""
    from freecad.fields import RESOURCES_DIR
    if current_path:
        folder = os.path.dirname(current_path)
        if os.path.isdir(folder):
            return folder
    textures = os.path.join(RESOURCES_DIR, "Textures")
    return textures if os.path.isdir(textures) else ""


def ask_heightmap_image(parent=None, current_path="", title="Open Heightmap Image") -> str:
    """The image file the user picks for a heightmap or a material, or "" when cancelled. The one
    place the image file dialog opens (the Add command, the panel's Browse, the Image Texture
    card); tests replace it."""
    from PySide import QtWidgets
    path, _ = QtWidgets.QFileDialog.getOpenFileName(
        parent, title, heightmap_start_dir(current_path),
        "Images (*.png *.jpg *.jpeg *.bmp *.tif *.tiff);;All Files (*)")
    return path or ""


class PlainNumberLineEdit(QtWidgets.QLineEdit):
    """A bare-float line edit with mouse-wheel nudging -- no FreeCAD units.

    Was `_QuantityLineEdit`: despite the old name, this never parsed
    `FreeCAD.Units.Quantity` the way `primitive_panel.QuantityLineEdit` does --
    it always used a plain `float(self.text())`. Its 3 call sites (`dir_x`/
    `dir_y`/`dir_z`) hold direction-vector components, which are genuinely
    unitless, so the rename fixes the misleading name rather than changing
    behavior to match it.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.step = 0.1

    def wheelEvent(self, event):
        try:
            dy = event.angleDelta().y()
        except AttributeError:
            dy = event.delta()
        if dy == 0:
            event.ignore()
            return
        try:
            val = float(self.text())
            val += self.step if dy > 0 else -self.step
            self.setText(f"{val:.3f}")
            self.editingFinished.emit()
        except Exception as e:
            fld_logger.debug(f"PlainNumberLineEdit.wheelEvent: Failed to apply wheel step: {e}")
        event.accept()


class HeightmapTaskPanel:
    def __init__(self, tool):
        self.tool = tool
        self.form = QtWidgets.QWidget()
        self.layout = QtWidgets.QVBoxLayout(self.form)
        self.layout.setContentsMargins(10, 10, 10, 10)

        # ── Image ──────────────────────────────────────────────────────────────
        img_group = QtWidgets.QGroupBox("Heightmap Image")
        img_layout = QtWidgets.QVBoxLayout(img_group)
        self.layout.addWidget(img_group)

        self._img_name_label = QtWidgets.QLabel("No image loaded")
        self._img_name_label.setWordWrap(True)
        img_layout.addWidget(self._img_name_label)

        self._img_preview = QtWidgets.QLabel()
        self._img_preview.setFixedHeight(80)
        self._img_preview.setAlignment(QtCore.Qt.AlignCenter)
        self._img_preview.setStyleSheet("background: #222; border: 1px solid #444;")
        img_layout.addWidget(self._img_preview)

        browse_btn = QtWidgets.QPushButton("Browse…")
        set_param_key(browse_btn, "browse")
        browse_btn.clicked.connect(self._on_browse)
        img_layout.addWidget(browse_btn)

        # ── Displacement ────────────────────────────────────────────────────────
        params_group = QtWidgets.QGroupBox("Displacement")
        p_layout = QtWidgets.QFormLayout(params_group)
        self.layout.addWidget(params_group)

        self.amp_slider = DynamicLimitSlider(value=0.5, min_val=0.0, max_val=1.0, step=0.01, decimals=3, expressions=True,
                                             key="amplitude")
        self.amp_slider.valueChanged.connect(self._on_params_changed)
        self.amp_slider.limitsChanged.connect(self._on_limits_changed)
        p_layout.addRow("Amplitude:", self.amp_slider)
        self.tool.bind_expression(self.amp_slider, "amplitude")

        self.sizex_slider = DynamicLimitSlider(value=100.0, min_val=1.0, max_val=500.0, step=1.0, decimals=1, expressions=True,
                                               key="size_x")
        self.sizex_slider.valueChanged.connect(self._on_params_changed)
        self.sizex_slider.limitsChanged.connect(self._on_limits_changed)
        p_layout.addRow("Size X:", self.sizex_slider)
        self.tool.bind_expression(self.sizex_slider, "size_x")

        self.sizey_slider = DynamicLimitSlider(value=100.0, min_val=1.0, max_val=500.0, step=1.0, decimals=1, expressions=True,
                                               key="size_y")
        self.sizey_slider.valueChanged.connect(self._on_params_changed)
        self.sizey_slider.limitsChanged.connect(self._on_limits_changed)
        p_layout.addRow("Size Y:", self.sizey_slider)
        self.tool.bind_expression(self.sizey_slider, "size_y")

        self.cutoff_slider = DynamicLimitSlider(value=0.0, min_val=-1.0, max_val=1.0, step=0.05, decimals=2, expressions=True,
                                                key="facing_cutoff")
        self.cutoff_slider.setToolTip(
            rich_tooltip(
                "HeightmapTaskPanel",
                QT_TRANSLATE_NOOP(
                    "HeightmapTaskPanel",
                    "Angle threshold for displacement.\n-1 displaces all surfaces, 0 front hemisphere only, 0.5 within ~60° of direction.\n<b>Default:</b> 0.0.",
                ),
            )
        )
        self.cutoff_slider.valueChanged.connect(self._on_params_changed)
        p_layout.addRow("Facing Cutoff:", self.cutoff_slider)
        self.tool.bind_expression(self.cutoff_slider, "facing_cutoff")

        self.tile_check = make_checkbox(
            "Tile texture",
            checked=True,
            tooltip=rich_tooltip(
                "HeightmapTaskPanel",
                QT_TRANSLATE_NOOP(
                    "HeightmapTaskPanel",
                    "Repeats the heightmap image across the surface. Unchecked clamps to the edges.",
                ),
            ),
            key="tile",
        )
        self.tile_check.toggled.connect(self._on_params_changed)
        p_layout.addRow("", self.tile_check)

        # ── Direction ──────────────────────────────────────────────────────────
        dir_group = QtWidgets.QGroupBox("Displacement Direction")
        dir_layout = QtWidgets.QFormLayout(dir_group)
        self.layout.addWidget(dir_group)

        self.dir_x = PlainNumberLineEdit()
        set_param_key(self.dir_x, "direction.x")
        self.dir_x.step = 0.1
        self.dir_x.editingFinished.connect(self._on_dir_changed)
        dir_layout.addRow("X:", self.dir_x)

        self.dir_y = PlainNumberLineEdit()
        set_param_key(self.dir_y, "direction.y")
        self.dir_y.step = 0.1
        self.dir_y.editingFinished.connect(self._on_dir_changed)
        dir_layout.addRow("Y:", self.dir_y)

        self.dir_z = PlainNumberLineEdit()
        set_param_key(self.dir_z, "direction.z")
        self.dir_z.step = 0.1
        self.dir_z.editingFinished.connect(self._on_dir_changed)
        dir_layout.addRow("Z:", self.dir_z)

        self.layout.addStretch()
        self.update_ui()

    # ── UI sync ───────────────────────────────────────────────────────────────

    def update_ui(self):
        obj = self.tool._target_obj
        if not obj:
            return

        self.amp_slider.blockSignals(True)
        self.sizex_slider.blockSignals(True)
        self.sizey_slider.blockSignals(True)
        self.cutoff_slider.blockSignals(True)
        self.tile_check.blockSignals(True)
        for w in (self.dir_x, self.dir_y, self.dir_z):
            w.blockSignals(True)

        # Limits are already initialized by the modifier node

        self.amp_slider.setLimits(obj.AmplitudeMin, obj.AmplitudeMax)
        self.amp_slider.setValue(getattr(obj, "Amplitude", 5.0))
        self.sizex_slider.setLimits(obj.SizeMin, obj.SizeMax)
        self.sizex_slider.setValue(getattr(obj, "SizeX", 100.0))
        self.sizey_slider.setLimits(obj.SizeMin, obj.SizeMax)
        self.sizey_slider.setValue(getattr(obj, "SizeY", 100.0))
        self.cutoff_slider.setValue(getattr(obj, "FacingCutoff", 0.0))
        self.tile_check.setChecked(getattr(obj, "Tile", True))
        self.dir_x.setText(f"{getattr(obj, 'DirectionX', 0.0):.3f}")
        self.dir_y.setText(f"{getattr(obj, 'DirectionY', 0.0):.3f}")
        self.dir_z.setText(f"{getattr(obj, 'DirectionZ', 1.0):.3f}")

        self.amp_slider.blockSignals(False)
        self.sizex_slider.blockSignals(False)
        self.sizey_slider.blockSignals(False)
        self.cutoff_slider.blockSignals(False)
        self.tile_check.blockSignals(False)
        for w in (self.dir_x, self.dir_y, self.dir_z):
            w.blockSignals(False)
        self.tool.refresh_expressions()

        self._update_image_preview(getattr(obj, "ImagePath", "") or "")

    def _update_image_preview(self, stored):
        """Show the image stored as `stored` (relative to the document, or absolute): its name
        and a thumbnail; "Image not found: <name>" when it is set but the file is missing."""
        from freecad.fields.core.sdf.sdf.heightmap import resolve_heightmap_path
        path = resolve_heightmap_path(stored, self._doc()) if stored else ""
        if path and os.path.isfile(path):
            self._img_name_label.setText(os.path.basename(path))
            pix = QtGui.QPixmap(path)
            if not pix.isNull():
                scaled = pix.scaled(240, 78, QtCore.Qt.KeepAspectRatio,
                                    QtCore.Qt.SmoothTransformation)
                self._img_preview.setPixmap(scaled)
                return
        elif stored:
            self._img_name_label.setText(f"Image not found: {os.path.basename(str(stored))}")
            self._img_preview.setPixmap(QtGui.QPixmap())
            return
        self._img_name_label.setText("No image loaded")
        self._img_preview.setPixmap(QtGui.QPixmap())

    # ── Signal handlers ───────────────────────────────────────────────────────

    def _doc(self):
        """The document of the node being edited, or None."""
        return getattr(self.tool._target_obj, "Document", None)

    def _on_browse(self):
        from freecad.fields.core.sdf.sdf.heightmap import (
            heightmap_store_path, resolve_heightmap_path)
        obj = self.tool._target_obj
        if not obj:
            return
        current = resolve_heightmap_path(getattr(obj, "ImagePath", "") or "", self._doc())
        import freecad.fields.tools.heightmap_tool as heightmap_tool
        path = heightmap_tool.ask_heightmap_image(self.form, current)
        if not path:
            return
        obj.ImagePath = heightmap_store_path(path, self._doc())
        self._update_image_preview(obj.ImagePath)
        self.tool._commit_changes()

    @one_undo_step
    def _on_params_changed(self, *_):
        obj = self.tool._target_obj
        if not obj:
            return
        obj.Amplitude = self.amp_slider.value()
        obj.SizeX = self.sizex_slider.value()
        obj.SizeY = self.sizey_slider.value()
        obj.FacingCutoff = self.cutoff_slider.value()
        obj.Tile = self.tile_check.isChecked()
        self.tool._commit_changes()

    @one_undo_step
    def _on_limits_changed(self, _min, _max):
        obj = self.tool._target_obj
        if not obj:
            return
        obj.AmplitudeMin = self.amp_slider._min_spin.value()
        obj.AmplitudeMax = self.amp_slider._max_spin.value()
        obj.SizeMin = self.sizex_slider._min_spin.value()
        obj.SizeMax = self.sizex_slider._max_spin.value()
        self.tool._commit_changes()

    @one_undo_step
    def _on_dir_changed(self):
        import math
        try:
            obj = self.tool._target_obj
            if not obj:
                return
            x = float(self.dir_x.text())
            y = float(self.dir_y.text())
            z = float(self.dir_z.text())
            length = math.sqrt(x * x + y * y + z * z)
            if length < 1e-8:
                return
            obj.DirectionX = x / length
            obj.DirectionY = y / length
            obj.DirectionZ = z / length
            for w in (self.dir_x, self.dir_y, self.dir_z):
                w.blockSignals(True)
            self.dir_x.setText(f"{obj.DirectionX:.3f}")
            self.dir_y.setText(f"{obj.DirectionY:.3f}")
            self.dir_z.setText(f"{obj.DirectionZ:.3f}")
            for w in (self.dir_x, self.dir_y, self.dir_z):
                w.blockSignals(False)
            self.tool._commit_changes()
        except Exception as e:
            fld_logger.debug(f"HeightmapTaskPanel._on_dir_changed: Failed to commit direction change: {e}")

    def set_amplitude(self, val):
        self.amp_slider.blockSignals(True)
        self.amp_slider.setValue(val)
        self.amp_slider.blockSignals(False)

    def accept(self):
        self.tool._dialog_open = False
        self.tool.finish()
        return True

    def reject(self):
        self.tool._dialog_open = False
        self.tool.cancel()
        return True


# ── Tool ──────────────────────────────────────────────────────────────────────

class HeightmapTool(DirectionGizmoMixin, FldSdfModifierToolBase, DragTimerMixin):
    def get_command_id(self):
        return "Fields_EditObject"

    def _gizmo_pivot(self):
        """The world centre: the node's Origin, mapped out of its param frame."""
        obj = self._target_obj
        if not obj:
            return FreeCAD.Vector(0, 0, 0)
        return obj.param_transform().world_point(FreeCAD.Vector(obj.OriginX, obj.OriginY, obj.OriginZ))

    def _gizmo_origin_prop_names(self):
        return ("OriginX", "OriginY", "OriginZ")

    def __init__(self):
        super().__init__()
        self._arrow_root = None
        self._amp_sphere_root = None
        self._amp_sphere_node = None

        self.points_root = coin.SoAnnotation()
        if self.view and self.view.getSceneGraph():
            self.view.getSceneGraph().addChild(self.points_root)

    def _make_panel(self):
        return HeightmapTaskPanel(self)

    def edit_object(self, obj):
        super().edit_object(obj)
        self._init_gizmo()
        self._draw_visuals()

    def _tool_refresh(self):
        if getattr(self, "_amp_sphere_node", None) is not None:
            self._amp_sphere_node.radius = self._compute_handle_radius() * 1.8

    # ── Visuals: direction arrow (from mixin) + amplitude sphere ─────────────

    def _on_direction_changed(self):
        self._draw_visuals()

    def _draw_visuals(self):
        self._draw_direction_arrow()
        self._draw_amp_sphere()

    def _remove_node_visuals(self):
        super()._remove_node_visuals()
        if self._amp_sphere_root:
            self.points_root.removeChild(self._amp_sphere_root)
            self._amp_sphere_root = self._amp_sphere_node = None

    def _draw_amp_sphere(self):
        """Draw a draggable sphere at origin + direction * amplitude."""
        if self._amp_sphere_root:
            try:
                self.points_root.removeChild(self._amp_sphere_root)
            except Exception as e:
                fld_logger.debug(f"HeightmapTool._draw_amp_sphere: Failed to remove old amp sphere: {e}")
        self._amp_sphere_root = coin.SoSeparator()
        self.points_root.addChild(self._amp_sphere_root)

        obj = self._target_obj
        if not obj or self._node_gone():
            return

        sphere_pos = self._get_amp_sphere_pos()

        color = (1.0, 0.9, 0.2)

        mat = coin.SoMaterial()
        mat.diffuseColor.setValue(*color)
        mat.specularColor.setValue(0.8, 0.8, 0.8)
        mat.shininess.setValue(0.8)
        self._amp_sphere_root.addChild(mat)

        radius = self._compute_handle_radius()
        xf = coin.SoTransform()
        xf.translation.setValue(sphere_pos.x, sphere_pos.y, sphere_pos.z)
        sphere = coin.SoSphere()
        sphere.radius = radius * 1.8
        self._amp_sphere_node = sphere
        self._amp_sphere_root.addChild(xf)
        self._amp_sphere_root.addChild(sphere)

    def _get_amp_sphere_pos(self):
        obj = self._target_obj
        if not obj or self._node_gone():
            return None
        origin, dir_vec = self._get_origin_and_dir()
        return origin + dir_vec * getattr(obj, "Amplitude", 5.0)

    def _get_origin_and_dir(self):
        """The amplitude sphere's base and axis, in world: the gizmo pivot (the node's Origin)
        and the arrow's unit direction (the param-frame Direction, +Z when zero)."""
        obj = self._target_obj
        if not obj:
            return FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1)
        return self._gizmo_pivot(), self._gizmo_direction_vector()

    # ── Input handling ────────────────────────────────────────────────────────

    def _amp_sphere_hit(self, event_dict):
        """True if the ray under the mouse passes within pick tolerance of the sphere."""
        from freecad.fields.core.input.input_manager import FldInputManager
        ray_p, ray_d = FldInputManager.get_instance().get_ray(self.view, event_dict)
        sph = self._get_amp_sphere_pos()
        if not ray_p or not ray_d or not sph:
            return False
        tol = self._compute_handle_radius(self._gizmo_pivot()) * GIZMO_HIT_TOLERANCE_MULT
        return (sph - ray_p).cross(ray_d).Length / max(ray_d.Length, 1e-10) < tol

    def _tool_hover(self, event_dict):
        if not self._amp_sphere_hit(event_dict):
            return False
        self._set_cursor(QtCore.Qt.SizeVerCursor)
        return True

    def _tool_press(self, event_dict):
        """The amplitude sphere: drag Amplitude along the direction."""
        if not self._amp_sphere_hit(event_dict):
            return False
        self._dragging_idx = "amp_sphere"
        origin, dir_vec = self._get_origin_and_dir()
        self._drag_origin = origin
        self._drag_dir = dir_vec
        ref = FreeCAD.Vector(1, 0, 0) if abs(dir_vec.x) < 0.9 else FreeCAD.Vector(0, 1, 0)
        u = dir_vec.cross(ref)
        if u.Length > 1e-8:
            u.normalize()
        self._drag_plane_normal = u
        self._start_drag_timer()
        return True

    def _tool_drag_update(self):
        if self._drag_check_lmb_released():
            return
        if getattr(self, "_dragging_idx", None) == "amp_sphere":
            from freecad.fields.core.input.input_manager import FldInputManager
            self._update_amp_drag(FldInputManager.get_instance()._last_qt_pos)

    def _update_amp_drag(self, mouse_pos):
        origin = getattr(self, "_drag_origin", None)
        dir_vec = getattr(self, "_drag_dir", None)
        plane_normal = getattr(self, "_drag_plane_normal", None)
        if not origin or not dir_vec or not plane_normal:
            return
        pt = self.projector.get_mouse_world_pos(
            {"Position": mouse_pos}, plane_normal, origin, place_on_geometry=False)
        if not pt:
            return
        t = (pt - origin).dot(dir_vec)
        from freecad.fields.core.input import fld_snap
        from freecad.fields.core.fld_settings import get_snap_grid_step
        step = get_snap_grid_step() if fld_snap.snap_active() else 0.0
        t = fld_snap.snap_length(t, step)
        obj = self._target_obj
        if not obj:
            return
        obj.Amplitude = max(0.0, t)
        if hasattr(self, "panel") and self.panel:
            self.panel.set_amplitude(obj.Amplitude)
        self._draw_amp_sphere()
        self._commit_changes()

    # ── Commit / restore ──────────────────────────────────────────────────────

    def _do_terminate(self):
        try:
            try:
                self._gizmo_teardown()  # cleans _gizmo and _arrow_root
            except Exception as e:
                fld_logger.debug(f"HeightmapTool._do_terminate: Failed to teardown gizmo: {e}")
            root = getattr(self, "_amp_sphere_root", None)
            if root:
                try:
                    self.points_root.removeChild(root)
                except Exception as e:
                    fld_logger.debug(f"HeightmapTool._do_terminate: Failed to remove amp sphere: {e}")
                self._amp_sphere_root = None
            if self.points_root and self.view and self.view.getSceneGraph():
                self.view.getSceneGraph().removeChild(self.points_root)
        except Exception as e:
            fld_logger.debug(f"HeightmapTool._do_terminate exception: {e}")
        super()._do_terminate()
