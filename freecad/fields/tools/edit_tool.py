# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/edit_tool.py

Top-level dispatcher: inspects the selected document object's ShapeType
and proxy class, then routes to the appropriate editing tool (NURBS
curve/point/surface editing, SDF primitive/modifier editing).
"""
import FreeCADGui
from freecad.fields.core import fld_logger


def activate(obj=None, cut=None):
    """Dispatch function for editing curves, SDF primitives, noise fields, and modifiers.

    A live cutter part (part_combine.live_cuts) opens the Edit Cutter session instead
    (AUP-018F), ghosted on `cut` = (target part, Boolean id) when given, else on its first cut.
    A cutter that is one primitive opens that primitive's own tool, ghosted the same way."""
    if obj is None:
        sel = FreeCADGui.Selection.getSelection()
        if not sel:
            fld_logger.error("edit_tool.activate: No object selected.")
            return
        obj = sel[0]

    from freecad.fields.core.graph.curve_access import is_curve_object
    from freecad.fields.core.graph.points_access import is_point_object
    from freecad.fields.core.input.fld_tool_manager import FldToolManager

    from freecad.fields.core.graph.part_combine import live_cuts
    doc = getattr(obj, "Document", None)
    cuts = live_cuts(doc, obj.Name) if doc is not None else []
    if cuts:
        from freecad.fields.tools.cutter_session_tool import CutterSessionTool, edit_primitive_cutter
        target, bid = cut if cut is not None else cuts[0]
        CutterSessionTool.select_cutter(obj)       # before the tool starts: it blocks selecting
        if edit_primitive_cutter(obj, target, bid):
            return
        CutterSessionTool().edit_cutter(obj, target, bid)
        return

    # A curve or point object is a geometry graph object with no ShapeType: the two
    # predicates are the dispatch.
    if is_curve_object(obj) or is_point_object(obj):
        from freecad.fields.tools.curve_edit_tool import CurveEditTool
        tool = CurveEditTool()
        tool.activate(obj=obj)
        fld_logger.debug(
            f"edit_tool.activate: started={type(tool).__name__} active={type(FldToolManager.get_instance().get_active_tool()).__name__ if FldToolManager.get_instance().get_active_tool() else None}",
            category="input",
        )
        return

    from freecad.fields.tools.sdf_edit_tool import SdfEditTool
    tool = SdfEditTool()
    tool.activate(obj=obj)
    fld_logger.debug(
        f"edit_tool.activate: started={type(tool).__name__} active={type(FldToolManager.get_instance().get_active_tool()).__name__ if FldToolManager.get_instance().get_active_tool() else None}",
        category="input",
    )
