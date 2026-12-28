# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""FreeCAD commands for 2D Star, Text, Banner, and Vine tools."""

from __future__ import annotations

import os

import FreeCAD
import FreeCADGui

from freecad.fields import ICONS_DIR

from freecad.fields.tools.fld_2d_drawing_tools import (
    Fld2DBannerTool,
    Fld2DStarTool,
    Fld2DTextTool,
    Fld2DVineTool,
)
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip


class Fields_Create2DStar:
    """Launch the 2D Star tool on the active workplane."""

    def GetResources(self):
        return {
            "Pixmap": os.path.join(ICONS_DIR, "Create2DStar.svg"),
            "MenuText": QT_TRANSLATE_NOOP("Fields", "2D Star"),
            "ToolTip": rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Draws a 2D star on the active work plane.")),
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        Fld2DStarTool()


class Fields_Create2DText:
    """Launch the 2D Text tool on the active workplane."""

    def GetResources(self):
        return {
            "Pixmap": os.path.join(ICONS_DIR, "Create2DText.svg"),
            "MenuText": QT_TRANSLATE_NOOP("Fields", "2D Text"),
            "ToolTip": rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Places 2D text on the active work plane.")),
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        Fld2DTextTool()


class Fields_Create2DBanner:
    """Launch the 2D Banner tool on the active workplane."""

    def GetResources(self):
        return {
            "Pixmap": os.path.join(ICONS_DIR, "Create2DBanner.svg"),
            "MenuText": QT_TRANSLATE_NOOP("Fields", "2D Banner"),
            "ToolTip": rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Draws a 2D banner on the active work plane.")),
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        Fld2DBannerTool()


class Fields_Create2DVine:
    """Launch the 2D Vine tool on the active workplane."""

    def GetResources(self):
        return {
            "Pixmap": os.path.join(ICONS_DIR, "Create2DVine.svg"),
            "MenuText": QT_TRANSLATE_NOOP("Fields", "2D Vine"),
            "ToolTip": rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Draws a 2D vine or scrollwork on the active work plane.")),
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        Fld2DVineTool()


FreeCADGui.addCommand("Fields_Create2DStar", Fields_Create2DStar())
FreeCADGui.addCommand("Fields_Create2DText", Fields_Create2DText())
FreeCADGui.addCommand("Fields_Create2DBanner", Fields_Create2DBanner())
FreeCADGui.addCommand("Fields_Create2DVine", Fields_Create2DVine())
