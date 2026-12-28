# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""About Fields: command registration; the dialog is core/gui/about_dialog.py."""
import FreeCADGui


class CommandFldAbout:
    def GetResources(self):
        from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip
        return {
            'Pixmap':   'Fields_About',
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'About Fields…'),
            'ToolTip':  rich_tooltip("Fields", QT_TRANSLATE_NOOP(
                "Fields", "Shows the version of Fields and the graphics card FreeCAD runs on.")),
            'CmdType':  'ForEdit',      # also in the middle of a tool, like Fields Settings
        }

    def IsActive(self):
        return True

    def Activated(self):
        from freecad.fields.core.gui.about_dialog import AboutDialog
        AboutDialog(FreeCADGui.getMainWindow()).exec_()


FreeCADGui.addCommand('Fields_About', CommandFldAbout())
