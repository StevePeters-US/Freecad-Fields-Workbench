# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
Fields Edit Graph Command -- opens the graph editor for the selected graph object.

The editor itself is core/gui/node_editor/field_graph_editor.py; this file only registers
the command.
"""

import FreeCAD
import FreeCADGui


def _selected_graph_object():
    """The one selected SDF, curve or point graph object, or None."""
    sel = FreeCADGui.Selection.getSelection()
    if len(sel) != 1:
        return None
    from freecad.fields.core.objects.fld_sdf_graph_object import FldSdfGraphProxy
    from freecad.fields.core.objects.fld_geometry_graph_object import FldGeometryGraphProxy
    from freecad.fields.core.objects.fld_material_object import FldMaterialProxy
    if not isinstance(getattr(sel[0], "Proxy", None),
                      (FldSdfGraphProxy, FldGeometryGraphProxy, FldMaterialProxy)):
        return None
    return sel[0]


def _target():
    """(object, node ids to frame or None) to open: what the open Fields tool edits, else the
    selected object; None when there is neither."""
    from freecad.fields.core.input.fld_tool_manager import FldToolManager
    tool = FldToolManager.get_instance().get_active_tool()
    edited = tool.edited_graph() if hasattr(tool, "edited_graph") else None
    if edited is not None:
        obj, node_id = edited
        return obj, [node_id] if node_id else None
    obj = _selected_graph_object()
    return None if obj is None else (obj, None)


class CommandFldEditGraph:
    def GetResources(self):
        from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip
        return {
            'Pixmap':   'Fields_EditGraph',
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'Edit Graph'),
            'ToolTip':  rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Opens the node graph of the selected SDF, curve, point or material object.\nSelect one such object, or press it while a tool edits one: the tool stays open.")),
            # Usable in the middle of a tool: the graph opens beside it.
            'CmdType':  'ForEdit',
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None and _target() is not None

    def Activated(self):
        from freecad.fields.core.gui.node_editor.field_graph_editor import open_field_graph_editor
        target = _target()
        if target is not None:
            open_field_graph_editor(*target)


FreeCADGui.addCommand('Fields_EditGraph', CommandFldEditGraph())
