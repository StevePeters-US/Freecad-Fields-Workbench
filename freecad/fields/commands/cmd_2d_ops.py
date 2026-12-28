# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""FreeCAD commands for 2D operations."""

from __future__ import annotations

import os

import FreeCAD
import FreeCADGui

from freecad.fields import ICONS_DIR
from freecad.fields.core import fld_logger
from freecad.fields import api
from freecad.fields.core.graph.modifier_access import doc_step
from freecad.fields.core.graph.shape_2d_access import is_shape_2d
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip, show_reason


def _selected_target():
    """The selected 2D Design shape object, or None (logged, and shown at the cursor)."""
    sel = FreeCADGui.Selection.getSelection()
    if not sel or not is_shape_2d(sel[0]):
        fld_logger.warn("[2DOps] Select a 2D Fields shape first.")
        if FreeCAD.GuiUp:
            show_reason("Select a 2D Fields shape first.")
        return None
    return sel[0]


def _run(name, fn, obj):
    """Run `fn(obj)` as one undo step `name` (doc_step aborts it on failure); log a failure."""
    try:
        with doc_step(obj.Document, name):
            fn(obj)
    except Exception as exc:
        fld_logger.error(f"[{name}] failed: {exc}")


class _Base2DOpCommand:
    op_type: str = ""
    op_params: dict = {}
    menu_text: str = ""
    tool_tip: str = ""
    icon_name: str = ""

    def GetResources(self):
        return {
            "Pixmap": os.path.join(ICONS_DIR, self.icon_name),
            "MenuText": self.menu_text,
            "ToolTip": rich_tooltip("Fields", self.tool_tip),
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        obj = _selected_target()
        if obj is None:
            return
        _run(self.menu_text, lambda o: api.add_2d_op(o, self.op_type, params=dict(self.op_params)), obj)


class Fields_2DOffset(_Base2DOpCommand):
    op_type = "offset_2d"
    op_params = {"distance": 2.0}
    menu_text = QT_TRANSLATE_NOOP("Fields", "2D Offset")
    tool_tip = QT_TRANSLATE_NOOP("Fields", "Offsets the selected 2D shape.\nSelect one 2D shape.")
    icon_name = "Op2DOffset.svg"


class _Base2DPickCommand:
    """Start a 2D point-edit tool on the selected 2D shapes."""

    menu_text: str = ""
    tool_tip: str = ""
    icon_name: str = ""

    def GetResources(self):
        return {
            "Pixmap": os.path.join(ICONS_DIR, self.icon_name),
            "MenuText": self.menu_text,
            "ToolTip": rich_tooltip("Fields", self.tool_tip),
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def tool(self):
        raise NotImplementedError

    def Activated(self):
        if _selected_target() is not None:
            self.tool()()


class Fields_2DFillet(_Base2DPickCommand):
    menu_text = QT_TRANSLATE_NOOP("Fields", "2D Fillet")
    tool_tip = QT_TRANSLATE_NOOP("Fields", "Rounds corners of the selected 2D shapes.\nSelect one or more 2D shapes.\nClick a corner, or drag from it to set the radius.\nClick a fillet to remove it.")
    icon_name = "Op2DFillet.svg"

    def tool(self):
        from freecad.fields.tools.fld_2d_edit_tools import Fld2DFilletTool
        return Fld2DFilletTool


class Fields_2DTrim(_Base2DPickCommand):
    menu_text = QT_TRANSLATE_NOOP("Fields", "2D Trim")
    tool_tip = QT_TRANSLATE_NOOP("Fields", "Cuts a clicked segment back to where it crosses the selected 2D shapes.\nSelect one or more 2D shapes.")
    icon_name = "Op2DTrim.svg"

    def tool(self):
        from freecad.fields.tools.fld_2d_edit_tools import Fld2DTrimTool
        return Fld2DTrimTool


class Fields_2DFitCurves(_Base2DOpCommand):
    op_type = "fit_curves_2d"
    op_params = {"tolerance": 0.1}
    menu_text = QT_TRANSLATE_NOOP("Fields", "2D Fit Curves")
    tool_tip = QT_TRANSLATE_NOOP("Fields", "Fits smooth curves to the selected 2D shape.\nSelect one 2D shape.")
    icon_name = "Op2DFitCurves.svg"


FreeCADGui.addCommand("Fields_2DOffset", Fields_2DOffset())
FreeCADGui.addCommand("Fields_2DFillet", Fields_2DFillet())
FreeCADGui.addCommand("Fields_2DTrim", Fields_2DTrim())
FreeCADGui.addCommand("Fields_2DFitCurves", Fields_2DFitCurves())
