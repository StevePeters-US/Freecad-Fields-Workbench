# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""FreeCAD commands for the 3D Workplane Layer Stack and integrated 2.5D lock."""

from __future__ import annotations

import os

import FreeCAD
import FreeCADGui

from freecad.fields import ICONS_DIR
from freecad.fields.core import fld_logger
from freecad.fields.core.input.workplane_view_lock import WorkplaneViewLock
from freecad.fields.core.workplane_layer_stack import get_active_layer_stack
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip


class Fields_Toggle25DLock:
    """Toggle 2.5D view lock to the active workplane layer."""

    def GetResources(self):
        return {
            "Pixmap": os.path.join(ICONS_DIR, "Toggle25DLock.svg"),
            "MenuText": QT_TRANSLATE_NOOP("Fields", "Toggle 2.5D Lock"),
            "ToolTip": rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Locks viewport drawing to the active workplane layer.\n"
                "The view faces the plane and stops turning; pan and zoom still work.")),
            # FreeCAD reads the value as the state the button starts in.
            "Checkable": WorkplaneViewLock.is_locked(),
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self, index=0):
        stack = get_active_layer_stack()
        locked = WorkplaneViewLock.set_locked(not stack.lock_2_5d, stack)
        fld_logger.info(
            f"[WorkplaneLayerStack] 2.5D Lock {'enabled' if locked else 'disabled'} "
            f"(layer={stack.active_layer.name!r}, z={stack.active_layer.z_offset})"
        )


class Fields_WorkplaneLayerStack:
    """Inspect or manage the 3D Workplane Layer Stack."""

    def GetResources(self):
        return {
            "Pixmap": os.path.join(ICONS_DIR, "WorkplaneLayerStack.svg"),
            "MenuText": QT_TRANSLATE_NOOP("Fields", "Workplane Layer Stack"),
            "ToolTip": rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields", "Manages the 3D workplane layers and the active Z plane.")),
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        stack = get_active_layer_stack()
        ctrl = getattr(FreeCADGui, "Control", None)
        if ctrl is not None and hasattr(ctrl, "showDialog"):
            from freecad.fields.core.gui.workplane_layer_panel import WorkplaneLayerStackPanel

            ctrl.showDialog(WorkplaneLayerStackPanel(stack))
        fld_logger.info(
            f"[WorkplaneLayerStack] {len(stack.layers)} layer(s); "
            f"active={stack.active_layer.name!r} (z={stack.active_layer.z_offset}), "
            f"lock_2_5d={stack.lock_2_5d}"
        )


FreeCADGui.addCommand("Fields_Toggle25DLock", Fields_Toggle25DLock())
FreeCADGui.addCommand("Fields_WorkplaneLayerStack", Fields_WorkplaneLayerStack())
