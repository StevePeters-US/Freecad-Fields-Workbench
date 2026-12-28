# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/creators/linear_extrude_creator.py

LinearExtrudeCreator: extrudes a closed curve straight along its best-fit plane's normal
(an Extrude node of mode "linear"). One DRAG_Z stage sets the height; the panel shows it.
"""
import FreeCAD
from freecad.fields.core import fld_logger
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip
from freecad.fields.tools.fld_base import ToolState, is_alive
from freecad.fields.tools.primitive_creator_base import StageEntry
from freecad.fields.tools.creators.extrusion_creator import _BaseExtrudeCreator, ExtrudeGizmoTarget
from freecad.fields.core.graph.extrude_access import node_extrude
from freecad.fields.core.graph.param_expressions import expressions_of
from freecad.fields.core.input.gizmo.models import ParamEntry, handle_set
from freecad.fields.core.input.gizmo.transform import positive_scale

MIN_HEIGHT_MM = 0.1


def _not_flat(height):
    """`height` at least MIN_HEIGHT_MM from the plane, on its own side of it."""
    return min(height, -MIN_HEIGHT_MM) if height < 0 else max(height, MIN_HEIGHT_MM)


class LinearExtrudeGizmoTarget(ExtrudeGizmoTarget):
    """One cube, along the curve's normal: it sets Height. The curve's plane stays still, so the
    solid grows on its own side of it, or on both when the panel's Centered is on."""

    _OFFERED = handle_set(scale="z")
    MIRRORS = False         # Centered says it

    def offered(self):
        node = node_extrude(self.tool._sdf, self.tool._node_id)
        driven = node is not None and "height" in expressions_of(node.get("params") or {})
        return frozenset() if driven or self.tool._gizmo_space == "world" else self._OFFERED

    def geometry(self):
        return {"height": self.tool._height}

    def gizmo_scale_pivot(self, handle, axes):
        return None

    def gizmo_apply(self, snap, delta):
        self._set_height(_not_flat(snap["height"] * positive_scale(delta).scale["z"]))

    def gizmo_restore(self, snap):
        self._set_height(snap["height"])

    def _set_height(self, height):
        self.tool._height = height
        self.tool._gizmo_points_changed()

    def gizmo_entry(self, snapshot, handle):
        return ParamEntry("Height", "mm", [self.tool._height])

    def gizmo_apply_entry(self, snapshot, values):
        self._set_height(_not_flat(float(values[0])))


class LinearExtrudeCreator(_BaseExtrudeCreator):
    """Creates and edits a straight Extrude of one closed curve; the drag sets the height."""

    GIZMO_TARGET = LinearExtrudeGizmoTarget
    CREATION_STEPS = [ToolState.DRAG_Z]
    SUPPORTS_ORIGIN_EDIT = False
    EXTRUDE_MODE = "linear"

    def __init__(self, curve=None):
        super().__init__()
        self._curve_obj = curve
        self._height = 10.0
        self._centered = False
        self._splines = None
        if curve is not None:
            self._setup_from_curve()

    def _setup_from_curve(self):
        """The splines, and the working plane and anchor `linear_extrude_field` extrudes from."""
        from freecad.fields.core.graph.curve_access import curve_splines
        from freecad.fields.core.sdf.curve_sampler import (
            largest_loop_points, compute_best_fit_placement)
        self._splines = curve_splines(self._curve_obj)
        plane = compute_best_fit_placement(largest_loop_points(self._splines),
                                           fallback_placement=FreeCAD.Placement())
        if plane is None:
            plane = FreeCAD.Placement()
        self.working_plane = plane
        self._working_plane_is_fallback = False
        self._anchor_pt = FreeCAD.Vector(plane.Base)

    def get_command_id(self):
        return "Fields_Extrude"

    def get_sdf_type(self):
        return "linear_extrude"

    def _primitive_name(self):
        return f"{self._curve_obj.Label}_Extrude"

    def _detect_selected_workplane(self):
        pass

    # ── Along path ──────────────────────────────────────────────────────────

    def panel_actions(self):
        """The "Along path" button, while creating (not editing): it turns this lone closed
        curve into a sweep path instead of a straight extrude's profile."""
        if (getattr(self, "_is_editing", False) or getattr(self, "_terminated", False)
                or len(self._splines or ()) > 1):
            return []
        return [("Along path",
                 rich_tooltip("LinearExtrudeCreator", QT_TRANSLATE_NOOP(
                     "LinearExtrudeCreator",
                     "Sweeps along this curve instead of extruding it straight.\n"
                     "Ends this tool without creating anything.")),
                 self._switch_to_path)]

    def _switch_to_path(self):
        """End this tool, creating nothing, and start a sweep with the same curve as its path.
        The new tool starts on the next event-loop turn, after this one's panel has closed."""
        from PySide import QtCore
        curve = self._curve_obj
        try:
            self.cancel()
        except Exception:
            fld_logger.exception("[LinearExtrudeCreator] cancel failed during _switch_to_path")
            if not getattr(self, "_terminated", False):
                try:
                    self.terminate()
                except Exception:
                    fld_logger.exception("[LinearExtrudeCreator] terminate failed during _switch_to_path")
            return
        if getattr(self, "_terminated", False):
            QtCore.QTimer.singleShot(0, lambda: self._start_path_tool(curve))

    @staticmethod
    def _start_path_tool(curve):
        from freecad.fields.tools.creators.path_extrude_creator import PathExtrudeCreator
        if not is_alive(curve):
            fld_logger.debug("LinearExtrudeCreator: the path has gone")
            return
        PathExtrudeCreator(path=curve)

    # ── stages ──────────────────────────────────────────────────────────────

    def _set_height_from_drag(self, state, pos):
        if state == ToolState.DRAG_Z and pos and self._anchor_pt:
            # Below the plane is a negative height. A centered solid has half its height on
            # this side: the end stays under the mouse.
            reach = (pos - self._anchor_pt).dot(self._plane_axes()[2])
            self._height = _not_flat(2.0 * reach if self._centered else reach)

    def _on_stage_preview(self, state, pos):
        self._set_height_from_drag(state, pos)

    def _on_stage_accept(self, state, pos):
        self._set_height_from_drag(state, pos)

    def _stage_entry(self, state):
        if state == ToolState.DRAG_Z and self._anchor_pt is not None:
            h = self._height
            return StageEntry("Height", "mm", [abs(h)], [-1 if h < 0 else 1], signed=True)
        return None

    def _stage_point_for(self, state, values):
        if state == ToolState.DRAG_Z:
            return self._normal_stage_point(values[0] / 2.0 if self._centered else values[0])
        raise NotImplementedError

    # ── field ───────────────────────────────────────────────────────────────

    def _linear_field(self):
        if self._splines is None:
            return None
        from freecad.fields.core.sdf.sdf_extrusion import linear_extrude_field
        try:
            return linear_extrude_field(self._splines, self._height, self._centered)
        except ValueError as e:
            fld_logger.warn(f"Extrude: {e}")
            return None

    def _get_preview_field(self):      return self._linear_field()
    def _get_edit_preview_field(self): return self._linear_field()
    def _get_final_field(self):        return self._linear_field()

    # ── parameters and node state ───────────────────────────────────────────

    def get_parameters(self):
        return {"Height": self._height, "Centered": self._centered}

    def _apply_parameters(self, params):
        self._height = _not_flat(float(params.get("Height", self._height)))
        self._centered = bool(params.get("Centered", self._centered))
        return True

    def _load_extrude_state(self, params):
        self._height = float(params.get("height", 10.0))
        self._centered = bool(params.get("centered", False))
        if self._curve_obj is not None:
            self._setup_from_curve()

    def _extrude_params(self):
        return ("linear", self._curve_obj,
                {"height": self._height, "centered": self._centered})

    def _after_edit_loaded(self):
        self.update_ui()    # creation has become an edit: the panel drops "Along path"
