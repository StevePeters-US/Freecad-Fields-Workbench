# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
commands/cmd_sdf_cam.py

Opens the CNC toolpath panel on one SDF part, or on one shape of it.
"""

import FreeCAD
import FreeCADGui
from freecad.fields.core import fld_logger
from freecad.fields.core.fld_experimental import experimental_command


class CommandFldSdfCam:
    """FreeCAD Command class for the SDF CNC toolpaths."""

    def GetResources(self):
        from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip
        return {
            'Pixmap': 'SDFCamProfile',
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'SDF CNC Toolpath'),
            'ToolTip': rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Creates CNC toolpaths for the selected object, in a FreeCAD CAM job: roughing with a flat bit, then smoothing with a ball bit.\nSelect one SDF object, or one shape of it.")),
        }

    @staticmethod
    def _target():
        """(part, field, node id) of the selection: one shape, or one whole part ("" for the node).

        Raises:
            ValueError: nothing usable is selected; the text is for the user.
        """
        from freecad.fields.core.graph.field_nodes import FieldGraphError, finished_field
        from freecad.fields.core.input.fld_tool_manager import resolve_drawn_shape
        try:
            hit = resolve_drawn_shape()
            if hit is None:
                raise ValueError("select one SDF object, or one shape of it, first.")
            sdf, node_id = hit
            field = finished_field(sdf, node_id) if node_id else sdf.Proxy.get_sdf_field(sdf)
        except (ValueError, FieldGraphError) as e:
            raise ValueError(f"SDF CNC Toolpath: {e}") from e
        if field is None:
            raise ValueError(f"SDF CNC Toolpath: '{sdf.Label}' has no shape to cut.")
        return sdf, field, node_id

    def Activated(self):
        from freecad.fields.ui_helpers import show_reason
        try:
            sdf, field, node_id = self._target()
        except ValueError as e:
            show_reason(str(e))
            return
        try:
            from freecad.fields.tools.sdf_cam_tool import SdfCamTool
            SdfCamTool().start_cam_panel(sdf, field, node_id)
        except Exception as e:
            fld_logger.exception(f"SDF CNC Toolpath: the panel did not open: {e}")

    def IsActive(self):
        return FreeCAD.activeDocument() is not None


FreeCADGui.addCommand('Fields_SDFCamProfile', experimental_command('Fields_SDFCamProfile', CommandFldSdfCam()))
