# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import os

import FreeCAD
import FreeCADGui
import freecad.fields.tools as primitive_creators
from freecad.fields import ICONS_DIR, api
from freecad.fields.commands.cmd_curve_sdf import show_refusal
from freecad.fields.core import fld_logger
from freecad.fields.core.graph.modifier_access import doc_step
from freecad.fields.core.graph.shape_2d_access import is_shape_2d
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip

class CommandFldCreateCurve:
    """
    Click-to-place Bezier curve points.
    """
    def GetResources(self):
        return {
            'Pixmap': 'Fields_CreateCurve',
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'Create Curve'),
            'ToolTip': rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Creates a Bezier curve through the points you click in the view.\nEnter finishes the curve."))
        }

    def Activated(self):
        try:
            # FldBase now handles selection detection automatically in __init__
            self.creator = primitive_creators.CurveCreator()
        except Exception as e:
            fld_logger.error(f"CreateCurve: Error: {e}")

    def getIsChecked(self):
        from freecad.fields.core.input.fld_tool_manager import FldToolManager
        active_tool = FldToolManager.get_instance().get_active_tool()
        return isinstance(active_tool, primitive_creators.CurveCreator)

    def IsActive(self):
        return FreeCAD.activeDocument() is not None

FreeCADGui.addCommand('Fields_CreateCurve', CommandFldCreateCurve())


class CommandFldConvertToCurve:
    """One editable curve per loop of the selected 2D shapes."""

    def GetResources(self):
        return {
            'Pixmap': os.path.join(ICONS_DIR, 'ConvertToCurve.svg'),
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'Convert to Curve'),
            'ToolTip': rich_tooltip("Fields", QT_TRANSLATE_NOOP(
                "Fields",
                "Turns the selected 2D shape into curves you can edit, one per loop.\n"
                "Select one or more 2D shapes.\n"
                "The 2D shape is hidden.")),
        }

    def IsActive(self):
        if FreeCAD.activeDocument() is None:
            return False
        return any(is_shape_2d(o) for o in FreeCADGui.Selection.getSelection())

    def Activated(self):
        shapes = [o for o in FreeCADGui.Selection.getSelection() if is_shape_2d(o)]
        if not shapes:
            show_refusal("Convert to Curve: select a 2D shape first.")
            return
        doc = shapes[0].Document
        curves = []
        try:
            with doc_step(doc, "Convert to Curve"):
                for shape in shapes:
                    curves += api.shape_2d_to_curves(shape, recompute=False)
        except Exception as e:
            show_refusal(f"Convert to Curve: {e}")
            return
        doc.recompute()
        FreeCADGui.Selection.clearSelection()
        for curve in curves:
            FreeCADGui.Selection.addSelection(curve)


FreeCADGui.addCommand('Fields_ConvertToCurve', CommandFldConvertToCurve())
