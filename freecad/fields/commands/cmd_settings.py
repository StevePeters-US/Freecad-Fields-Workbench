# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
Fields Settings Command — configure the SDF meshing algorithm and resolution.

The dialog itself is core/gui/settings_dialog.py; this file only registers the command.
"""

import FreeCADGui
from freecad.fields.core.gui.settings_dialog import _SettingsDialog


class CommandFldSettings:
    def GetResources(self):
        from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip
        return {
            'Pixmap':   'Fields_Settings',
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'Fields Settings'),
            'ToolTip':  rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Opens the Fields settings for display, snapping, rendering and logging.")),
            # Usable in the middle of a tool: FreeCAD disables every other command
            # while a task panel is open, and every Fields tool has one.
            'CmdType':  'ForEdit',
        }

    def IsActive(self):
        return True

    def Activated(self):
        dlg = _SettingsDialog(FreeCADGui.getMainWindow())
        dlg.exec_()


FreeCADGui.addCommand('Fields_Settings', CommandFldSettings())
