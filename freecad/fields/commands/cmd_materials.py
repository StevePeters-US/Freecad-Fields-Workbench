# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
Fields Materials Command -- opens the material picker for the selected Fields objects.

The dialog itself is core/gui/material_dialog.py; this file only registers the command.
"""

import FreeCAD
import FreeCADGui


class CommandFldMaterials:
    def GetResources(self):
        from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip
        return {
            'Pixmap':   'Fields_Materials',
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'Materials'),
            'ToolTip':  rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Picks the material of the selected Fields objects, and makes, edits and removes this document's materials.\nWith nothing selected, it sets the material new shapes get.")),
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        from freecad.fields.core.gui.material_dialog import MaterialDialog
        from freecad.fields.core.input.fld_tool_manager import selected_material_nodes
        dlg = MaterialDialog(FreeCAD.ActiveDocument, selected_material_nodes(),
                             FreeCADGui.getMainWindow())
        dlg.exec_()


FreeCADGui.addCommand('Fields_Materials', CommandFldMaterials())
