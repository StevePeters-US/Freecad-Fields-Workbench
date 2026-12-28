# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
commands/cmd_sdf_slice.py

Slice an SDF on a plane and create Fields curve objects.
"""
import FreeCAD
import FreeCADGui
from freecad.fields.core import fld_logger
from freecad.fields.ui_helpers import show_reason


class CommandFldSdfSlice:
    """Slice an SDF object to create cross-section curves."""

    def GetResources(self):
        from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip
        return {
            'Pixmap': 'SDFSlice',
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'SDF Slice'),
            'ToolTip': rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Creates cross-section curves where a plane cuts the selected shape.\nSelect a shape in the 3D view.")),
        }

    @staticmethod
    def _refuse(message):
        """Say why Slice did nothing, where the user is looking."""
        fld_logger.warn(f"SDF Slice: {message}")
        show_reason(message, 4000)

    def Activated(self):
        try:
            from freecad.fields.core.graph.field_nodes import (
                FieldGraphError, branch_section_frame, finished_field)
            from freecad.fields.core.input.fld_tool_manager import resolve_drawn_shape
            from freecad.fields.tools.sdf_slice_tool import SdfSliceTool, panel_slice_plan
            try:
                hit = resolve_drawn_shape()
            except ValueError as e:
                self._refuse(str(e))
                return
            if hit is None:
                self._refuse("select a shape in the 3D view.")
                return
            sdf, node_id = hit
            plan = panel_slice_plan(sdf, node_id) if node_id else None
            if plan is not None:
                layout_frame = branch_section_frame(sdf, plan.node_id)
                SdfSliceTool().start_slicing(sdf, plan.source, plan.origin, plan.normal,
                                             panel_plan=plan, layout_frame=layout_frame)
                return

            try:
                field = finished_field(sdf, node_id) if node_id else sdf.Proxy.get_sdf_field(sdf)
            except FieldGraphError as e:
                self._refuse(str(e))
                return
            if field is None:
                self._refuse("the selected shape has no field.")
                return

            # The slice plane starts at the shape's own frame
            frame = branch_section_frame(sdf, node_id) if node_id else FreeCAD.Placement(sdf.Placement)
            origin = FreeCAD.Vector(frame.Base)
            normal = frame.Rotation.multVec(FreeCAD.Vector(0, 0, 1))
            SdfSliceTool().start_slicing(sdf, field, origin, normal, layout_frame=frame)

        except Exception as e:
            fld_logger.exception(f"SDFSlice: Error: {e}")

    def IsActive(self):
        return FreeCAD.activeDocument() is not None


FreeCADGui.addCommand('Fields_SDFSlice', CommandFldSdfSlice())
