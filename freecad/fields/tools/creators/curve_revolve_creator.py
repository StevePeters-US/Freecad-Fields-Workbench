# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/creators/curve_revolve_creator.py

CurveRevolveCreator: edits a Revolve (an Extrude node of mode "revolve"). Its working plane is
the axis frame, so the gizmo moves the axis (X/Y arrows, the XY square) and turns it (the Z
ring) within the curve's plane.
"""
import FreeCAD
from freecad.fields.core import fld_logger
from freecad.fields.core.input.gizmo.models import handle_set
from freecad.fields.tools.primitive_gizmo import PrimitiveGizmoTarget
from freecad.fields.tools.creators.extrusion_creator import _BaseExtrudeCreator


class RevolveAxisGizmoTarget(PrimitiveGizmoTarget):
    """Only the handles that keep the axis in the curve's plane."""

    _OFFERED = handle_set(move="xy", planes=("xy",), rotate="z")

    def offered(self):
        return self._OFFERED


class CurveRevolveCreator(_BaseExtrudeCreator):
    """Edits a Revolve node: the axis is the working plane's Y through its Base."""

    EXTRUDE_MODE = "revolve"
    GIZMO_TARGET = RevolveAxisGizmoTarget

    def __init__(self):
        super().__init__()
        self._curve_obj = None
        self._splines = None

    def get_command_id(self):
        return "Fields_CreateRevolve"

    def get_sdf_type(self):
        return "curve_revolve"

    def _primitive_name(self):
        return "Revolve"

    def _detect_selected_workplane(self):
        pass

    def _load_extrude_state(self, params):
        """The axis frame from the node's axis_base / axis_dir, Z on the curve plane's normal."""
        from freecad.fields.core.graph.curve_access import curve_splines
        from freecad.fields.core.sdf.curve_sampler import (
            largest_loop_points, compute_best_fit_placement)
        self._splines = curve_splines(self._curve_obj)
        base = FreeCAD.Vector(*params.get("axis_base", (0.0, 0.0, 0.0)))
        axis = FreeCAD.Vector(*params.get("axis_dir", (0.0, 1.0, 0.0)))
        plane = compute_best_fit_placement(largest_loop_points(self._splines),
                                           fallback_placement=None)
        n = (plane.Rotation.multVec(FreeCAD.Vector(0, 0, 1)) if plane is not None
             else FreeCAD.Vector(0, 0, 1))
        axis = axis - n * axis.dot(n)
        if axis.Length < 1e-9:
            fld_logger.warn("Revolve: the stored axis is perpendicular to the curve's plane; "
                            "showing the plane's Y axis instead.")
            axis = (plane.Rotation.multVec(FreeCAD.Vector(0, 1, 0)) if plane is not None
                    else FreeCAD.Vector(0, 1, 0))
        axis.normalize()
        self.working_plane = FreeCAD.Placement(
            base, FreeCAD.Rotation(axis.cross(n), axis, n, "ZXY"))
        self._working_plane_is_fallback = False
        self._anchor_pt = FreeCAD.Vector(base)

    def _axis(self):
        """(base, direction) of the axis as the working plane holds it."""
        wp = self.working_plane
        return FreeCAD.Vector(wp.Base), wp.Rotation.multVec(FreeCAD.Vector(0, 1, 0))

    def _revolve_field(self):
        if self._splines is None or not self.working_plane:
            return None
        from freecad.fields.core.sdf.sdf_revolution import revolve_curve_field
        base, axis = self._axis()
        try:
            return revolve_curve_field(self._splines, base, axis)
        except ValueError as e:
            fld_logger.warn(f"Revolve: {e}")
            return None

    def _get_preview_field(self):      return self._revolve_field()
    def _get_edit_preview_field(self): return self._revolve_field()
    def _get_final_field(self):        return self._revolve_field()

    def get_parameters(self):
        return {}

    def _apply_parameters(self, params):
        return True

    def _extrude_params(self):
        base, axis = self._axis()
        return ("revolve", self._curve_obj,
                {"axis_base": [base.x, base.y, base.z], "axis_dir": [axis.x, axis.y, axis.z]})
