# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import FreeCAD
import FreeCADGui
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip, show_reason


def show_refusal(message):
    """Log `message` as an error and show it at the cursor and in the status bar."""
    from freecad.fields.core import fld_logger
    fld_logger.error(message)
    show_reason(message, 4000)


class CommandFldCurvePipe:
    def GetResources(self):
        return {
            'Pixmap':   'SDF_Sweep',
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'Pipe (3D Curve)'),
            'ToolTip':  rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Creates a round tube along the selected 3D curve.\nSelect one curve or 2D shape.")),
        }

    def IsActive(self):
        if FreeCAD.activeDocument() is None:
            return False
        from freecad.fields.core.graph.curve_access import is_curve_source
        return any(is_curve_source(o) for o in FreeCADGui.Selection.getSelection())

    def Activated(self):
        from freecad.fields.core.graph.curve_access import is_curve_source, curve_spline
        source = next((o for o in FreeCADGui.Selection.getSelection() if is_curve_source(o)),
                      None)
        if source is None:
            show_refusal("Pipe: select one curve first.")
            return
        try:
            curve_spline(source)
        except ValueError as e:
            show_refusal(f"Pipe: {e}.")
            return
        from freecad.fields.tools.creators.extrusion_creator import CurveExtrude3DCreator
        from freecad.fields.core.input.input_manager import FldInputManager
        FldInputManager.get_instance()
        self.tool = CurveExtrude3DCreator()

    def getIsChecked(self):
        from freecad.fields.core.input.fld_tool_manager import FldToolManager
        from freecad.fields.tools.creators.extrusion_creator import CurveExtrude3DCreator
        tool = FldToolManager.get_instance().get_active_tool()
        return isinstance(tool, CurveExtrude3DCreator)


FreeCADGui.addCommand('Fields_CurvePipe', CommandFldCurvePipe())


class CommandFldLoft:
    """A solid through the selected closed curves and 2D shapes, in selection order."""

    def GetResources(self):
        return {
            'Pixmap':   'SDF_Loft',
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'Loft'),
            'ToolTip':  rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields",
                "Makes a solid through two or more closed curves or 2D shapes.\n"
                "Select them in the order the solid runs through them.")),
        }

    def IsActive(self):
        """True while two or more curves or 2D shapes are selected."""
        if FreeCAD.ActiveDocument is None:
            return False
        from freecad.fields.core.graph.curve_access import is_curve_source
        return sum(1 for o in FreeCADGui.Selection.getSelection() if is_curve_source(o)) >= 2

    def Activated(self):
        from freecad.fields.core import fld_logger
        from freecad.fields.core.graph.curve_access import is_curve_source
        sources = [o for o in FreeCADGui.Selection.getSelection() if is_curve_source(o)]
        if len(sources) < 2:
            show_refusal("Loft: select two or more closed curves or 2D shapes, in order.")
            return
        from freecad.fields import api
        doc = sources[0].Document
        doc.openTransaction("Loft")
        try:
            sdf, node_id = api.loft_curves(sources, doc=doc, recompute=False)
        except ValueError as e:
            doc.abortTransaction()
            show_refusal(f"Loft: {e}.")
            return
        except Exception as e:
            doc.abortTransaction()
            fld_logger.error(f"Loft: could not loft the selection: {e}")
            return
        doc.commitTransaction()
        doc.recompute([sdf])
        from freecad.fields.core.objects.fld_object import apply_shaded_display_mode
        apply_shaded_display_mode(sdf)
        FreeCADGui.Selection.clearSelection()
        FreeCADGui.Selection.addSelection(doc.Name, sdf.Name, node_id)


FreeCADGui.addCommand('Fields_Loft', CommandFldLoft())


class CommandFldRevolve:
    """Revolve the selected closed curve a full turn about an axis in its plane."""

    def GetResources(self):
        return {
            'Pixmap':   'SDF_Revolve',
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'Revolve'),
            'ToolTip':  rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields",
                "Spins the selected closed curve or 2D shape a full turn about an axis in its plane.\n"
                "Select one closed curve or 2D shape. Move or turn the axis with the gizmo.")),
        }

    def IsActive(self):
        """True while exactly one closed curve or 2D shape is selected."""
        if FreeCAD.ActiveDocument is None:
            return False
        sel = FreeCADGui.Selection.getSelection()
        if len(sel) != 1:
            return False
        from freecad.fields.core.graph.curve_access import is_curve_source, source_loops
        if not is_curve_source(sel[0]):
            return False
        try:
            return source_loops(sel[0])[1]
        except ValueError:
            return False

    def Activated(self):
        from freecad.fields.core import fld_logger
        from freecad.fields.core.input.fld_tool_manager import resolve_command_target
        from freecad.fields.core.graph.curve_access import (
            is_curve_source, source_loops, curve_splines)
        obj = resolve_command_target()
        if obj is None or not is_curve_source(obj):
            show_refusal("Revolve: select one closed curve first.")
            return
        try:
            if not source_loops(obj)[1]:
                show_refusal(f"Revolve: '{obj.Label}' is not closed. Close it with the curve tool.")
                return
            splines = curve_splines(obj)
        except ValueError as e:
            show_refusal(f"Revolve: {e}")
            return
        from freecad.fields.core.sdf.sdf_revolution import default_revolve_axis
        base, axis = default_revolve_axis(splines, obj.Placement)
        from freecad.fields import api
        doc = obj.Document
        doc.openTransaction("Revolve")
        try:
            sdf, node_id = api.revolve_curve(obj, axis_base=base, axis_dir=axis,
                                             doc=doc, recompute=False)
        except Exception as e:
            doc.abortTransaction()
            fld_logger.error(f"Revolve: could not revolve '{obj.Label}': {e}")
            return
        doc.commitTransaction()
        doc.recompute([sdf])
        from freecad.fields.core.objects.fld_object import apply_shaded_display_mode
        apply_shaded_display_mode(sdf)
        FreeCADGui.Selection.clearSelection()
        FreeCADGui.Selection.addSelection(doc.Name, sdf.Name, node_id)
        try:
            from freecad.fields.tools.creators.curve_revolve_creator import CurveRevolveCreator
            CurveRevolveCreator().edit_node(sdf, node_id)
        except Exception as e:
            # The node is an undo step of its own; it stays.
            fld_logger.error(f"Revolve: the revolve was added, but its tool did not open: {e}")


FreeCADGui.addCommand('Fields_CreateRevolve', CommandFldRevolve())


class CommandFldExtrude:
    """One Extrude: straight from a closed curve, or along a path; the selection decides."""

    def GetResources(self):
        return {
            'Pixmap':   'SDF_Extrude',
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'Extrude'),
            'ToolTip':  rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields",
                "Extrudes the selected closed curve or 2D shape straight, or sweeps a profile along a path.\n"
                "Select a curve or 2D shape; or a path curve with a closed profile curve or a shape.")),
        }

    def IsActive(self):
        """True while a curve or a 2D shape is selected."""
        if FreeCAD.ActiveDocument is None:
            return False
        from freecad.fields.core.graph.curve_access import is_curve_source
        return any(is_curve_source(o) for o in FreeCADGui.Selection.getSelection())

    def Activated(self):
        from freecad.fields.core.input.fld_tool_manager import selected_sdf_node
        from freecad.fields.tools.extrude_selection import classify_extrude_selection
        try:
            pick = classify_extrude_selection(FreeCADGui.Selection.getSelection(),
                                              selected_sdf_node())
        except ValueError as e:
            show_refusal(str(e))
            return
        from freecad.fields.core.input.input_manager import FldInputManager
        FldInputManager.get_instance()
        if pick.mode == "linear":
            from freecad.fields.tools.creators.linear_extrude_creator import LinearExtrudeCreator
            self.tool = LinearExtrudeCreator(pick.profile_curve)
        else:
            from freecad.fields.tools.creators.path_extrude_creator import PathExtrudeCreator
            self.tool = PathExtrudeCreator(path=pick.path_curve,
                                           profile_curve=pick.profile_curve,
                                           section=pick.section)

    def getIsChecked(self):
        from freecad.fields.core.input.fld_tool_manager import FldToolManager
        from freecad.fields.tools.creators.linear_extrude_creator import LinearExtrudeCreator
        from freecad.fields.tools.creators.path_extrude_creator import PathExtrudeCreator
        tool = FldToolManager.get_instance().get_active_tool()
        return isinstance(tool, (LinearExtrudeCreator, PathExtrudeCreator))


FreeCADGui.addCommand('Fields_Extrude', CommandFldExtrude())



