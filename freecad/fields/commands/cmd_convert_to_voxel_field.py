# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
commands/cmd_convert_to_voxel_field.py

Command to discretize an analytic SDF solid into a discrete 3D voxel field.
"""
import FreeCAD
import FreeCADGui
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip, show_reason


class CommandFldConvertToVoxelField:
    """Discretizes the selected SDF solid into a discrete 3D voxel field via a bake node."""

    def GetResources(self):
        return {
            "Pixmap": "Fields_ConvertToVoxelField",
            "MenuText": QT_TRANSLATE_NOOP("Fields", "Convert to SDF Field"),
            "ToolTip": rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Converts the selected shape into a voxel field you can sculpt.\nSelect a shape in the 3D view.")),
        }

    def IsActive(self):
        return FreeCAD.activeDocument() is not None

    def Activated(self):
        from freecad.fields.core import fld_logger
        from freecad.fields.core.input.fld_tool_manager import resolve_command_node, selected_parts

        hit = resolve_command_node()
        if hit is None:
            whole = selected_parts()
            hit = (whole[0], None) if len(whole) == 1 else None
        if hit is None:
            fld_logger.error("Convert to SDF Field: select a shape in the 3D view first.")
            if FreeCAD.GuiUp:
                show_reason("Select a shape in the 3D view first.")
            return
        sdf, node_id = hit
        from freecad.fields import api
        try:
            api.convert_to_voxel_field(sdf, node_id, recompute=False, mode="realtime",
                                       resolution=[64, 64, 64], interpolation="trilinear")
        except ValueError as e:
            fld_logger.error(f"Convert to SDF Field: {e}")
            return
        sdf.Document.recompute()


class CommandFldCreateVoxelField:
    """Adds a part holding an empty voxel field and opens its editor."""

    def GetResources(self):
        return {
            "Pixmap": "Fields_CreateVoxelField",
            "MenuText": QT_TRANSLATE_NOOP("Fields", "Create SDF Field"),
            "ToolTip": rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Creates an empty voxel field to sculpt.")),
        }

    def Activated(self):
        from freecad.fields.core import fld_logger
        from freecad.fields import api
        doc = FreeCAD.ActiveDocument or FreeCAD.newDocument()
        # Cancel undoes back to here, so the part goes with it.
        from freecad.fields.tools.fld_base import undo_base_of, restore_without_undo
        undo_base = undo_base_of(doc)
        restore = restore_without_undo(doc, None)
        doc.openTransaction("Create SDF Field")
        try:
            sdf, node_id = api.create_voxel_field(doc=doc, recompute=False)
        except Exception as e:
            doc.abortTransaction()
            fld_logger.error(f"Create SDF Field: {e}")
            return
        doc.commitTransaction()
        doc.recompute([sdf])
        from freecad.fields.core.objects.fld_object import apply_shaded_display_mode
        apply_shaded_display_mode(sdf)
        if FreeCAD.GuiUp:
            FreeCADGui.Selection.clearSelection()
            FreeCADGui.Selection.addSelection(doc.Name, sdf.Name, node_id)
            try:
                from freecad.fields.tools.tool_voxel_field import VoxelFieldTool
                tool = VoxelFieldTool()
                tool._undo_fallback = restore
                tool.edit_node(sdf, node_id, undo_base=undo_base)
            except Exception as e:
                fld_logger.error(f"Create SDF Field: the field was added, but its panel did not open: {e}")

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None


FreeCADGui.addCommand("Fields_ConvertToVoxelField", CommandFldConvertToVoxelField())
FreeCADGui.addCommand("Fields_CreateVoxelField", CommandFldCreateVoxelField())
