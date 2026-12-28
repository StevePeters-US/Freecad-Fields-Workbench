# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
commands/cmd_sculpt.py

Fields_SculptBrush command -- activates SculptBrushTool on the selected SDF object.
"""
import FreeCAD
import FreeCADGui
from freecad.fields.core import fld_logger
from freecad.fields.ui_helpers import show_reason


class CommandFldSculptBrush:
    """Command to start the interactive sculpt brush tool on the selected SDF object."""

    def GetResources(self):
        from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip
        return {
            'Pixmap': 'SDF_SculptBrush',
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'Sculpt Brush'),
            'ToolTip': rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Sculpts the selected shape with a 3D brush.\nSelect a shape in the 3D view.\nDeposit or Carve from the panel or the right-click menu; [ and ] resize the brush.")),
            'Accel': '',
        }

    def IsActive(self):
        import FreeCAD
        return FreeCAD.activeDocument() is not None

    def Activated(self):
        from freecad.fields.core.graph.branch_graph import ROOT_ID
        from freecad.fields.core.input.fld_tool_manager import resolve_command_node, selected_parts
        from freecad.fields.tools.sculpt_brush_tool import SculptBrushTool
        hit = resolve_command_node()
        if hit is None:
            whole = selected_parts()
            hit = (whole[0], ROOT_ID) if len(whole) == 1 else None
        if hit is not None:
            SculptBrushTool().edit_object(hit[0], node_id=hit[1])
            return
        fld_logger.warn("Fields_SculptBrush: select a shape in the 3D view")
        if FreeCAD.GuiUp:
            show_reason("Select a shape in the 3D view first.")


FreeCADGui.addCommand('Fields_SculptBrush', CommandFldSculptBrush())
