# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import FreeCADGui
from freecad.fields.commands.cmd_modifier_base import CommandFldModifierBase
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP

FreeCADGui.addCommand('Fields_Twist', CommandFldModifierBase(
    op_name="Twist",
    pixmap='SDF_Twist', menu_text=QT_TRANSLATE_NOOP("Fields", 'Add Twist Modifier'),
    tooltip=QT_TRANSLATE_NOOP("Fields", "Twists the selected shape around an axis.\nSelect a shape in the 3D view."),
    node_type="twist",
))

FreeCADGui.addCommand('Fields_Bend', CommandFldModifierBase(
    op_name="Bend",
    pixmap='SDF_Bend', menu_text=QT_TRANSLATE_NOOP("Fields", 'Add Bend Modifier'),
    tooltip=QT_TRANSLATE_NOOP("Fields", "Bends the selected shape around an axis.\nSelect a shape in the 3D view."),
    node_type="bend",
))

FreeCADGui.addCommand('Fields_GravityWell', CommandFldModifierBase(
    op_name="Gravity Well",
    pixmap='Fields_GravityWell', menu_text=QT_TRANSLATE_NOOP("Fields", 'Add Gravity Well Modifier'),
    tooltip=QT_TRANSLATE_NOOP("Fields", "Pulls the selected shape toward a point, or pushes it away, fading to nothing at a radius.\nSelect a shape in the 3D view."),
    node_type="gravity_well",
))

FreeCADGui.addCommand('Fields_Lattice', CommandFldModifierBase(
    op_name="Lattice",
    pixmap='SDF_Lattice', menu_text=QT_TRANSLATE_NOOP("Fields", 'Add Lattice Modifier'),
    tooltip=QT_TRANSLATE_NOOP("Fields", "Deforms the selected shape with a lattice of control points.\nSelect a shape in the 3D view."),
    node_type="lattice",
))

FreeCADGui.addCommand('Fields_Array', CommandFldModifierBase(
    op_name="Array",
    pixmap='SDF_Array', menu_text=QT_TRANSLATE_NOOP("Fields", 'Add Array Modifier'),
    tooltip=QT_TRANSLATE_NOOP("Fields", "Repeats the selected shape in a grid or around an axis.\nSelect a shape in the 3D view."),
    node_type="array",
))

FreeCADGui.addCommand('Fields_Panel', CommandFldModifierBase(
    op_name="Panel",
    pixmap='SDF_Panel', menu_text=QT_TRANSLATE_NOOP("Fields", 'Add Panel Modifier'),
    tooltip=QT_TRANSLATE_NOOP("Fields", "Cuts the selected shape into flat panels along an axis, live.\nSelect a shape in the 3D view."),
    node_type="panel",
))
