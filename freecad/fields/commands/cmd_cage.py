# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import FreeCAD
import FreeCADGui
from PySide import QtCore
from freecad.fields.ui_helpers import show_reason


class CommandFldEditCage:
    """FreeCAD command: edit the selected cage with the interactive edit tool."""

    def GetResources(self):
        from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip
        return {
            "Pixmap":   "Fields_EditCage",
            "MenuText": QT_TRANSLATE_NOOP("Fields", "Edit Cage"),
            "ToolTip":  rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Opens the control net of the selected cage for editing.\nSelect a cage, or a shape with a deform cage, in the 3D view.")),
        }

    def IsActive(self):
        if not FreeCADGui.ActiveDocument:
            return False
        from freecad.fields.core.input.fld_tool_manager import selected_sdf_node
        from freecad.fields.core.graph.cage_access import deform_on_branch, node_cage
        hit = selected_sdf_node()
        if hit is None:
            return False
        sdf, node_id = hit
        return node_cage(sdf, node_id) is not None or deform_on_branch(sdf, node_id) is not None

    def Activated(self):
        from freecad.fields.tools import edit_tool
        QtCore.QTimer.singleShot(0, edit_tool.activate)

    def getIsChecked(self):
        from freecad.fields.core.input.fld_tool_manager import FldToolManager
        active_tool = FldToolManager.get_instance().get_active_tool()
        return active_tool is not None and active_tool.get_command_id() == "Fields_EditObject"


# DM_CageFromPrimitive (patch-cage-from-primitive) retired: the patch cage's
# analytic GLSL was removed in favor of the FFD deform cage, so a
# patch cage created from a primitive can no longer render. Use
# Fields_DeformCageFromPrimitive instead.
FreeCADGui.addCommand("Fields_EditCage", CommandFldEditCage())


def _refuse(message, command="Convert to Deform Cage"):
    """Say why `command` did nothing, where the user is looking."""
    from freecad.fields.core import fld_logger
    fld_logger.warn(f"{command}: {message}")
    show_reason(message, 4000)


def add_deform_cage_to_branch(sdf, node_id):
    """The id of the deform cage on top of node `node_id`'s branch in the SDF part `sdf`,
    adding one when the branch's stack does not end in one; None, with the reason shown, when
    it can't.

    A stack whose top node is a `cage_deform` already has its cage: that node's id, nothing
    written, no undo step. Otherwise a `cage_deform` seeded from the field at the top of the
    stack (deform_seed_params, in the branch's frame) goes on top of it (add_modifier_to_branch:
    one undo step), and the document recomputes.
    """
    import json
    from freecad.fields.core.graph.sdf_parts import part_context
    from freecad.fields.core.graph.cage_access import deform_seed_params
    from freecad.fields.core.graph.field_compiler import compile_branch
    from freecad.fields.core.graph.branch_graph import branch_stack

    try:
        graph = json.loads(getattr(sdf, "FieldGraphJson", "") or "{}")
        stack = branch_stack(graph, node_id)
    except ValueError as e:
        _refuse(str(e))
        return None
    top = next(n for n in graph["nodes"] if n.get("id") == stack[-1])
    if top.get("type") == "cage_deform":
        return top["id"]
    # The new node's params are in the branch's frame (param_transform), so seed from the branch
    # field before the primitive's placement is applied (carries={}), with no conversion.
    field = compile_branch(graph, stack[-1], part_context(sdf), carries={}).field
    params = deform_seed_params(field) if field is not None else None
    if params is None:
        _refuse("this shape has no cage to start from.")
        return None
    try:
        from freecad.fields import api
        new_id = api.add_modifier(sdf, "cage_deform", node_id=node_id, params=params, recompute=False)
    except ValueError as e:
        _refuse(str(e))
        return None
    sdf.Document.recompute()
    return new_id


def _branch_to_deform_cage(sdf, node_id):
    """Add (or find) the deform cage on top of `node_id`'s branch, then open the cage tool on
    that deform node; OK selects `node_id` again."""
    from freecad.fields.tools.fld_base import undo_base_of, restore_without_undo
    undo_base = undo_base_of(sdf.Document)
    restore = restore_without_undo(sdf.Document, sdf)
    deform_id = add_deform_cage_to_branch(sdf, node_id)
    if deform_id is None:
        return
    from freecad.fields.tools.cage_tool import CageEditTool
    tool = CageEditTool()
    tool._undo_fallback = restore
    tool.edit_object(sdf, node_id=deform_id, select_node=node_id, undo_base=undo_base)


class CommandFldDeformCageFromPrimitive:
    """FreeCAD command: convert selected SDF primitive to an editable deform cage."""

    def GetResources(self):
        from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip
        return {
            "Pixmap":   "Fields_DeformCageFromPrimitive",
            "MenuText": QT_TRANSLATE_NOOP("Fields", "Convert to Deform Cage"),
            "ToolTip":  rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Wraps the selected shape in a cage that deforms it.\nSelect a shape in the 3D view.")),
        }

    def IsActive(self):
        return FreeCADGui.ActiveDocument is not None

    def Activated(self):
        from freecad.fields.core.input.fld_tool_manager import resolve_command_node
        hit = resolve_command_node()
        if hit is None:
            _refuse("select a shape in the 3D view.")
            return
        sdf, node_id = hit
        QtCore.QTimer.singleShot(0, lambda: _branch_to_deform_cage(sdf, node_id))


FreeCADGui.addCommand("Fields_DeformCageFromPrimitive", CommandFldDeformCageFromPrimitive())
