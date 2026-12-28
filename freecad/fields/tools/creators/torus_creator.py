# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/creators/torus_creator.py

Interactive SDF torus primitive creator tool.
"""
import FreeCAD
from freecad.fields.core.sdf.sdf.torus import SdfTorusField
from freecad.fields.tools.fld_base import ToolState
from freecad.fields.tools.primitive_creator_base import (
    PrimitiveCreatorBase, StageEntry, MIN_PRIMITIVE_DIM_MM, MIN_PRIMITIVE_DIM_TYPED_MM
)
from freecad.fields.tools.primitive_selection import RingTubePointsMixin


class TorusCreator(RingTubePointsMixin, PrimitiveCreatorBase):
    """3-click torus creation: anchor → major radius → tube radius."""

    CREATION_STEPS = [ToolState.PLACE_ANCHOR, ToolState.DRAG_XY, ToolState.CUSTOM_1]

    def get_command_id(self):
        return "Fields_CreateTorus"

    def get_sdf_type(self):
        return "torus"

    def __init__(self):
        super().__init__()
        self.points = []
        self.current_point = None

    def _after_edit_loaded(self):
        self.state = ToolState.IDLE
        self._draw_point_handles()

    def _first_point(self):
        """The ring, not the centre. points[0] is the torus's middle, so 'First Point'
        would duplicate 'Center'; points[1] is the point the major radius was dragged to.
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

    POINT_PARAMETERS = {1: "Major Radius", 2: "Tube Radius"}

    # ------------------------------------------------------------------
    # Creation stage hooks
    # ------------------------------------------------------------------

    def _on_stage_accept(self, state, pos):
        if state == ToolState.PLACE_ANCHOR:
            self._anchor_pt = pos
            self.points = [pos, pos, pos]
            self._field_placement = self._get_placement()
        elif state == ToolState.DRAG_XY:
            if len(self.points) >= 2:
                self.points[1] = pos
            # Start CUSTOM_1 from the same plane; keep tube point at ring edge
            self.points[2] = pos
        elif state == ToolState.CUSTOM_1:
            if len(self.points) >= 3:
                self.points[2] = pos

    def _on_stage_preview(self, state, pos):
        if state == ToolState.DRAG_XY:
            if len(self.points) >= 2:
                self.points[1] = pos
                self.points[2] = pos
        elif state == ToolState.CUSTOM_1:
            if len(self.points) >= 3:
                self.points[2] = pos

    def _stage_entry(self, state):
        if state == ToolState.DRAG_XY and len(self.points) >= 2 and self.points[0] is not None and self.points[1] is not None:
            r = self._ring_tube_distances()[0]
            return StageEntry("Major Radius", "mm", [r], [1])
        if state == ToolState.CUSTOM_1 and len(self.points) >= 3 and self.points[0] is not None and self.points[1] is not None and self.points[2] is not None:
            R, dist_t = self._ring_tube_distances()
            tube = abs(dist_t - R)
            return StageEntry("Tube Radius", "mm", [tube], [1])
        return None

    def _stage_point_for(self, state, values):
        if state == ToolState.DRAG_XY:
            return self._radial_stage_point(self.points[0], self.points[1], values[0])
        if state == ToolState.CUSTOM_1:
            R = self._ring_tube_distances()[0]
            return self._radial_stage_point(self.points[0], self.points[2], R + values[0])
        raise NotImplementedError

    # ------------------------------------------------------------------
    # Field builders
    # ------------------------------------------------------------------

    def _torus_field_from_points(self):
        if len(self.points) < 3:
            return None
        loc_c = self.to_local(self.points[0])
        major_r, dist_t = self._ring_tube_distances()
        if major_r < MIN_PRIMITIVE_DIM_MM:
            return None
        tube_r = max(abs(dist_t - major_r), MIN_PRIMITIVE_DIM_MM)
        fp = self._get_placement()
        return SdfTorusField(loc_c, major_r, tube_r, placement=fp)

    def _get_preview_field(self):
        if len(self.points) < 2:
            return None
        loc_c = self.to_local(self.points[0])
        major_r = self._ring_tube_distances()[0]
        if major_r < MIN_PRIMITIVE_DIM_MM:
            return None
        # During DRAG_XY only 2 unique points: show a thin ring as preview
        if len(self.points) < 3 or self.points[1] == self.points[2]:
            tube_r = self.preview_minor_radius(major_r)
            fp = self._get_placement()
            return SdfTorusField(loc_c, major_r, tube_r, placement=fp)
        return self._torus_field_from_points()

    def _get_edit_preview_field(self):
        return self._torus_field_from_points()

    def _get_final_field(self):
        return self._torus_field_from_points()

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

