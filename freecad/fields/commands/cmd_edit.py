# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import FreeCADGui
from PySide import QtCore

class CommandFldEditObject:
    """Activates the lattice editor for modifying a lattice-driven SDF object.

    NOTE: Scope is lattice-driven SDF editing, NOT curve editing.
    Curve editing is accessed via the curve button when a curve is selected.
    """

    def GetResources(self):
        from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip
        return {
            'Pixmap': 'Fields_EditTool', # custom Fields icon
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'Edit Object'),
            'ToolTip': rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Edits the points, curve, lattice or modifier of the selected Fields object.\nSelect one Fields object or modifier.")),
        }

    def IsActive(self):
        if not FreeCADGui.ActiveDocument:
            return False

        sel = FreeCADGui.Selection.getSelection()
        if not sel: return False

        # Active for graph SDF objects, curves, and points.
        from freecad.fields.core.objects.fld_sdf_graph_object import FldSdfGraphProxy
        from freecad.fields.core.graph.curve_access import is_curve_object
        from freecad.fields.core.graph.points_access import is_point_object
        obj = sel[0]
        if isinstance(getattr(obj, "Proxy", None), FldSdfGraphProxy):
            return True
        return is_curve_object(obj) or is_point_object(obj)
        
    def Activated(self):
        # We must import inside Activated to avoid circular imports during FreeCAD init
        from freecad.fields.tools import edit_tool
        # Defer execution to allow the UI to finish its current event loop
        QtCore.QTimer.singleShot(0, edit_tool.activate)

    def getIsChecked(self):
        from freecad.fields.core.input.fld_tool_manager import FldToolManager
        active_tool = FldToolManager.get_instance().get_active_tool()
        return active_tool is not None and active_tool.get_command_id() == "Fields_EditObject"

FreeCADGui.addCommand('Fields_EditObject', CommandFldEditObject())
