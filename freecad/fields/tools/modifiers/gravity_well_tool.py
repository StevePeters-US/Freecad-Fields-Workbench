# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/modifiers/gravity_well_tool.py

Edit tool and task panel for the Gravity Well SDF modifier: a move gizmo on the centre, a
circle at the radius, and boxes for centre, radius and strength.
"""
import math

import FreeCAD
from PySide import QtWidgets
from pivy import coin

from freecad.fields.core.graph.modifier_access import one_undo_step
from freecad.fields.core.input.fld_gui_utils import CompactVector3Widget, DynamicLimitSlider
from freecad.fields.core.input.gizmo.models import handle_set
from freecad.fields.tools.fld_sdf_tool_base import DirectionGizmoMixin, FldSdfModifierToolBase
from freecad.fields.tools.modifiers import BaseModifierTaskPanel, block_signals
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip

_CIRCLE_SEGMENTS = 96
_CIRCLE_COLOR = (1.0, 0.67, 0.0)

_CENTER_TIP = QT_TRANSLATE_NOOP(
    "GravityWellTaskPanel", "The point the shape is pulled toward or pushed away from.\n"
    "Drag the gizmo in the view to move it.")
_RADIUS_TIP = QT_TRANSLATE_NOOP(
    "GravityWellTaskPanel", "How far the well reaches, in mm: the circle in the view.\n"
    "The effect fades to nothing there.")
_STRENGTH_TIP = QT_TRANSLATE_NOOP(
    "GravityWellTaskPanel", "Above 0 pulls the shape toward the centre, below 0 pushes it away.\n"
    "From -1 to 1; beyond that the shape would fold through itself.\n<b>Default:</b> 0.5.")


class GravityWellTaskPanel(BaseModifierTaskPanel):
    def __init__(self, tool):
        self.tool = tool
        self.form = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(self.form)
        layout.setContentsMargins(10, 10, 10, 10)

        grp = QtWidgets.QGroupBox("Gravity Well Parameters")
        fl = QtWidgets.QFormLayout(grp)
        layout.addWidget(grp)

        self.center_vec = CompactVector3Widget(step=1.0, decimals=3, key="center",
                                               label="Center", suffix=" mm")
        self.center_vec.setToolTip(rich_tooltip("GravityWellTaskPanel", _CENTER_TIP))
        self.center_vec.valuesChanged.connect(lambda *_: self._on_changed())
        fl.addRow("Center:", self.center_vec)

        self.radius_slider = DynamicLimitSlider(value=50.0, min_val=0.1, max_val=200.0,
                                                step=1.0, decimals=2, expressions=True,
                                                key="radius")
        self.radius_slider.setToolTip(rich_tooltip("GravityWellTaskPanel", _RADIUS_TIP))
        self.radius_slider.valueChanged.connect(self._on_changed)
        fl.addRow("Radius (mm):", self.radius_slider)
        self.tool.bind_expression(self.radius_slider, "radius")

        self.strength_slider = DynamicLimitSlider(value=0.5, min_val=-1.0, max_val=1.0,
                                                  step=0.05, decimals=2, expressions=True,
                                                  key="strength")
        self.strength_slider.setToolTip(rich_tooltip("GravityWellTaskPanel", _STRENGTH_TIP))
        self.strength_slider.valueChanged.connect(self._on_changed)
        fl.addRow("Strength:", self.strength_slider)
        self.tool.bind_expression(self.strength_slider, "strength")

        layout.addStretch()
        self.update_ui()

    def update_ui(self):
        obj = self.tool._target_obj
        if not obj:
            return
        with block_signals(self.radius_slider, self.strength_slider):
            self.center_vec.setValues(*obj.Center)
            self.radius_slider.setValue(obj.Radius)
            self.strength_slider.setValue(obj.Strength)
        self.tool.refresh_expressions()

    @one_undo_step
    def _on_changed(self, *_):
        obj = self.tool._target_obj
        if not obj:
            return
        radius, strength = self.radius_slider.value(), self.strength_slider.value()
        obj.Center = FreeCAD.Vector(*self.center_vec.values())
        obj.Radius = radius
        obj.Strength = strength
        if obj.Radius != radius or obj.Strength != strength:
            self.update_ui()    # typed past what the field takes: show what was stored
        self.tool._commit_changes()


class GravityWellTool(DirectionGizmoMixin, FldSdfModifierToolBase):
    def __init__(self):
        super().__init__()
        self._circle_root = None
        self.points_root = coin.SoAnnotation()
        if self.view and self.view.getSceneGraph():
            self.view.getSceneGraph().addChild(self.points_root)

    def get_command_id(self):
        return "Fields_EditObject"

    def _make_panel(self):
        return GravityWellTaskPanel(self)

    def edit_object(self, obj):
        super().edit_object(obj)
        self._init_gizmo()
        self._draw_circle()

    # ── The centre's gizmo: move only ─────────────────────────────────────────

    def _gizmo_pivot(self):
        obj = self._target_obj
        if not obj:
            return FreeCAD.Vector(0, 0, 0)
        return obj.param_transform().world_point(obj.Center)

    def _gizmo_handles(self):
        return handle_set(move="xyz", planes=("xy", "xz", "yz"), free_move=True)

    def _gizmo_translate_target(self):
        return None     # the drag moves Center, never a Placement

    def _gizmo_snapshot_props(self):
        return ("Center",)

    def _gizmo_apply_translation(self, snap, tr):
        """The centre = the snapshot's + `tr` (world), written once."""
        obj = self._target_obj
        frame = obj.param_transform()
        obj.Center = frame.local_point(frame.world_point(snap["Center"]) + tr)

    def _on_direction_changed(self):
        self._draw_circle()

    def _on_before_redraw(self):
        super()._on_before_redraw()
        self._draw_circle()

    def _reload_after_undo(self):
        if self.panel is not None:
            self.panel.update_ui()
        self._draw_circle()

    # ── The radius circle ─────────────────────────────────────────────────────

    def _circle_points(self):
        """The circle at the radius about the centre, in the XY plane of the node's param
        frame, as world points; the last repeats the first."""
        obj = self._target_obj
        frame, c, r = obj.param_transform(), obj.Center, obj.Radius
        out = []
        for i in range(_CIRCLE_SEGMENTS + 1):
            a = 2.0 * math.pi * (i % _CIRCLE_SEGMENTS) / _CIRCLE_SEGMENTS
            out.append(frame.world_point(c + FreeCAD.Vector(r * math.cos(a), r * math.sin(a), 0.0)))
        return out

    def _remove_circle(self):
        if self._circle_root is not None:
            self.points_root.removeChild(self._circle_root)
            self._circle_root = None

    def _remove_node_visuals(self):
        super()._remove_node_visuals()
        self._remove_circle()

    def _draw_circle(self):
        self._remove_circle()
        if not self._target_obj or self._node_gone():
            return
        root = coin.SoSeparator()
        light = coin.SoLightModel()
        light.model.setValue(coin.SoLightModel.BASE_COLOR)
        root.addChild(light)
        color = coin.SoBaseColor()
        color.rgb.setValue(*_CIRCLE_COLOR)
        root.addChild(color)
        style = coin.SoDrawStyle()
        style.lineWidth.setValue(1.5)
        root.addChild(style)
        points = [(p.x, p.y, p.z) for p in self._circle_points()]
        coords = coin.SoCoordinate3()
        coords.point.setValues(0, len(points), points)
        root.addChild(coords)
        line = coin.SoLineSet()
        line.numVertices.setValue(len(points))
        root.addChild(line)
        self.points_root.addChild(root)
        self._circle_root = root

    def _do_terminate(self):
        self._gizmo_teardown()
        self._remove_circle()
        super()._do_terminate()
