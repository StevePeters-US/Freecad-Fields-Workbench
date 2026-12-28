# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/creators/sphere_creator.py

Interactive SDF sphere primitive creator tool.
"""
import FreeCAD
from freecad.fields.core.sdf.sdf.sphere import SdfSphereField
from freecad.fields.tools.fld_base import ToolState
from freecad.fields.tools.primitive_creator_base import (
    PrimitiveCreatorBase, StageEntry, MIN_PRIMITIVE_DIM_TYPED_MM
)


class SphereCreator(PrimitiveCreatorBase):

    CREATION_STEPS = [ToolState.PLACE_ANCHOR, ToolState.DRAG_XY]

    def get_command_id(self):
        return "Fields_CreateSphere"

    def get_sdf_type(self):
        return "sphere"

    def __init__(self):
        super().__init__()
        self.points = []
        self.current_point = None

    def _after_edit_loaded(self):
        self.state = ToolState.IDLE

        self._draw_point_handles()

    def _first_point(self):
        """The rim, not the centre.

        A sphere is drawn centre-first, so points[0] is its middle and "First
        Point" would be indistinguishable from "Center". points[1] is the point
        on the bounding circle the user dragged the radius out to.
        """
        if len(self.points) >= 2 and self.points[1] is not None:
            return FreeCAD.Vector(self.points[1])
        return super()._first_point()

    def _sync_edit_points(self):
        for i in range(len(self.fld_points)):
            if i < len(self.points):
                self.points[i] = self.fld_points[i].position

    def _frame_points(self):
        return {0: None}  # the centre

    POINT_PARAMETERS = {1: "Radius"}

    def _set_point_parameter(self, i, value):
        if i == 1:
            diff = self.points[1] - self.points[0]
            d_len = diff.Length
            direction = diff.normalize() if d_len > 1e-9 else self._plane_axes()[0]
            self.points[1] = self.points[0] + direction * value

    # ------------------------------------------------------------------
    # Creation stage hooks
    # ------------------------------------------------------------------

    def _on_stage_accept(self, state, pos):
        if state == ToolState.PLACE_ANCHOR:
            s = self._compute_default_size() * 0.5
            loc_p = self.to_local(pos)
            self.points = [pos, self.to_global(loc_p + FreeCAD.Vector(s, 0, 0))]
            self._anchor_pt = pos
        elif state == ToolState.DRAG_XY:
            if len(self.points) >= 2:
                self.points[1] = pos

    def _on_stage_preview(self, state, pos):
        if state == ToolState.DRAG_XY:
            if len(self.points) >= 2:
                self.points[1] = pos

    def _stage_entry(self, state):
        if state == ToolState.DRAG_XY and len(self.points) >= 2 and self.points[0] is not None and self.points[1] is not None:
            r = self._in_plane(self.points[0], self.points[1]).Length
            return StageEntry("Radius", "mm", [r], [1])
        return None

    def _stage_point_for(self, state, values):
        if state == ToolState.DRAG_XY:
            return self._radial_stage_point(self.points[0], self.points[1], values[0])
        raise NotImplementedError

    def _sphere_field_from_points(self):
        if len(self.points) < 2:
            return None
        loc_c = self.to_local(self.points[0])
        loc_r = self.to_local(self.points[1])
        radius = (loc_r - loc_c).Length
        if radius < MIN_PRIMITIVE_DIM_TYPED_MM:
            return None
        return SdfSphereField(loc_c, radius, placement=self._get_placement())

    def _get_preview_field(self):
        return self._sphere_field_from_points()

    def _get_edit_preview_field(self):
        return self._sphere_field_from_points()

    def _get_final_field(self):
        return self._sphere_field_from_points()

    def _get_final_points(self):
        if len(self.points) < 2:
            return None
        return [self.to_local(p) for p in self.points]

    def get_parameters(self):
        from freecad.fields.core.sdf.primitive_sizes import sizes_from_points
        local_pts = [self.to_local(p) for p in self.points]
        return sizes_from_points(self.get_sdf_type(), local_pts)

    def _apply_parameters(self, params):
        from freecad.fields.core.sdf.primitive_sizes import points_with_sizes
        local_pts = [self.to_local(p) for p in self.points]
        new_local = points_with_sizes(self.get_sdf_type(), local_pts, params)
        if not new_local:
            return False
        self.points = [self.to_global(p) for p in new_local]
        return True



