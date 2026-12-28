# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import FreeCAD
import FreeCADGui
from freecad.fields.core import fld_logger
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip

class CommandFldFillCurve:
    """Command to fill a closed Fields curve with an SDF face."""
    
    def GetResources(self):
        return {
            'Pixmap': 'Fields_MakeFace', # Use custom icon
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'Fill Curve'),
            'ToolTip': rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Creates an SDF face that fills the selected closed curve.\nSelect one closed curve or 2D shape.")),
            'Accel': 'Ctrl+F'
        }

    def Activated(self):
        from freecad.fields.core.input.fld_tool_manager import resolve_command_target
        from freecad.fields.commands.cmd_curve_sdf import show_refusal

        obj = resolve_command_target()
        if obj is None:
            show_refusal("Fill Curve: Select a closed curve first.")
            return

        from freecad.fields.core.graph.curve_access import (
            is_curve_source, read_curve, curve_spline)
        if not is_curve_source(obj):
            show_refusal(f"Fill Curve: '{obj.Label}' is not a Fields curve or 2D shape.")
            return

        try:
            spline = curve_spline(obj)
        except ValueError as e:
            show_refusal(f"Fill Curve: {e}.")
            return

        if not spline.closed:
            # Named, with the point count, because "must be closed" on a curve that
            # looks closed on screen says nothing about which of the two it is: a
            # curve whose ends merely coincide, or one whose Closed flag was lost.
            data = read_curve(obj)
            points = "" if data is None else f" (closed=False, {len(data.points)} points)"
            show_refusal(
                f"Fill Curve: '{obj.Label}' is not marked closed{points}. "
                "Close it with the curve tool, or toggle Closed from its right-click menu.")
            return

        from freecad.fields import api
        doc = obj.Document
        # One Fill node over the source curve, in one undo step.
        doc.openTransaction("Fill Curve")
        try:
            sdf, node_id = api.fill_curve(obj, doc=doc, recompute=False)
        except Exception as e:
            doc.abortTransaction()
            fld_logger.error(f"Fill Curve: could not fill '{obj.Label}': {e}")
            return
        doc.commitTransaction()
        sdf.Document.recompute([sdf])
        from freecad.fields.core.objects.fld_object import apply_shaded_display_mode
        apply_shaded_display_mode(sdf)
        fld_logger.debug(f"Fill Curve: added {node_id} to {sdf.Label} from {obj.Name}.")

        # Select the node and open the face tool on it.
        FreeCADGui.Selection.clearSelection()
        FreeCADGui.Selection.addSelection(doc.Name, sdf.Name, node_id)
        try:
            from freecad.fields.tools.sdf_face_tool import SdfFaceEditTool
            SdfFaceEditTool().edit_node(sdf, node_id)
        except Exception as e:
            # The node is an undo step of its own; it stays.
            fld_logger.error(f"Fill Curve: the fill was added, but its panel did not open: {e}")

    def IsActive(self):
        """True while a closed Fields curve is selected."""
        if FreeCAD.ActiveDocument is None:
            return False
        sel = FreeCADGui.Selection.getSelection()
        if not sel:
            return False
        obj = sel[0]
        from freecad.fields.core.graph.curve_access import is_curve_source, source_loops
        if not is_curve_source(obj):
            return False
        try:
            return source_loops(obj) == (1, True)
        except ValueError:
            return False

FreeCADGui.addCommand('Fields_FillCurve', CommandFldFillCurve())
