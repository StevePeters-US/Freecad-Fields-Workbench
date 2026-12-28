# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""FreeCAD commands for 2D primitive tools on arbitrary 3D workplanes."""

from __future__ import annotations

import os

import FreeCAD
import FreeCADGui

from freecad.fields import ICONS_DIR

from freecad.fields.tools.fld_2d_primitives import (
    Fld2DCircleTool,
    Fld2DEllipseTool,
    Fld2DPolygonTool,
    Fld2DRectangleTool,
    Fld2DRoundedRectangleTool,
)
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip


class Fields_Create2DRectangle:
    """Launch the 2D Rectangle tool on the active workplane."""

    def GetResources(self):
        return {
            "Pixmap": os.path.join(ICONS_DIR, "Create2DRectangle.svg"),
            "MenuText": QT_TRANSLATE_NOOP("Fields", "2D Rectangle"),
            "ToolTip": rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Draws a 2D rectangle on the active work plane.")),
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        Fld2DRectangleTool()


class Fields_Create2DCircle:
    """Launch the 2D Circle tool on the active workplane."""

    def GetResources(self):
        return {
            "Pixmap": os.path.join(ICONS_DIR, "Create2DCircle.svg"),
            "MenuText": QT_TRANSLATE_NOOP("Fields", "2D Circle"),
            "ToolTip": rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Draws a 2D circle on the active work plane.")),
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        Fld2DCircleTool()


class Fields_Create2DPolygon:
    """Launch the 2D Polygon tool on the active workplane."""

    def GetResources(self):
        return {
            "Pixmap": os.path.join(ICONS_DIR, "Create2DPolygon.svg"),
            "MenuText": QT_TRANSLATE_NOOP("Fields", "2D Polygon"),
            "ToolTip": rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Draws a 2D regular polygon on the active work plane.")),
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        Fld2DPolygonTool()


class Fields_Create2DEllipse:
    """Launch the 2D Ellipse tool on the active workplane."""

    def GetResources(self):
        return {
            "Pixmap": os.path.join(ICONS_DIR, "Create2DEllipse.svg"),
            "MenuText": QT_TRANSLATE_NOOP("Fields", "2D Ellipse"),
            "ToolTip": rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Draws a 2D ellipse on the active work plane.")),
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        Fld2DEllipseTool()


class Fields_Create2DRoundedRectangle:
    """Launch the 2D Rounded Rectangle tool on the active workplane."""

    def GetResources(self):
        return {
            "Pixmap": os.path.join(ICONS_DIR, "Create2DRoundedRectangle.svg"),
            "MenuText": QT_TRANSLATE_NOOP("Fields", "2D Rounded Rectangle"),
            "ToolTip": rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Draws a 2D rounded rectangle on the active work plane.")),
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        Fld2DRoundedRectangleTool()


FreeCADGui.addCommand("Fields_Create2DRectangle", Fields_Create2DRectangle())
FreeCADGui.addCommand("Fields_Create2DCircle", Fields_Create2DCircle())
FreeCADGui.addCommand("Fields_Create2DPolygon", Fields_Create2DPolygon())
FreeCADGui.addCommand("Fields_Create2DEllipse", Fields_Create2DEllipse())
FreeCADGui.addCommand("Fields_Create2DRoundedRectangle", Fields_Create2DRoundedRectangle())
