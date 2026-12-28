# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Command groups: the dropdown buttons on the Fields toolbars.

The right-click menu's Add submenus read GROUPS too (core/input/fld_menu.py), so both list
the same commands in the same order.

A group only bundles leaf commands that are already registered; the Fields menu lists the
leaves themselves. Call register_groups() after every leaf command module is imported.
"""
import FreeCAD
import FreeCADGui

from freecad.fields.core import fld_logger
from freecad.fields.core.fld_experimental import visible
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip

#: Group ID: (leaf command IDs, menu text, tooltip). The group ID is the translation context.
GROUPS = {
    'Fields_WorkplaneGroup': (
        ('Fields_WorkPlane', 'Fields_WorkplaneLayerStack'),
        QT_TRANSLATE_NOOP("Fields_WorkplaneGroup", "Work Plane"),
        QT_TRANSLATE_NOOP("Fields_WorkplaneGroup", "Places work planes and manages their layers.")),
    'Fields_CurveGroup': (
        ('Fields_CreateCurve', 'Fields_CreatePoint', 'Fields_ConvertToCurve', 'Fields_OpenSketcher'),
        QT_TRANSLATE_NOOP("Fields_CurveGroup", "Curves and Points"),
        QT_TRANSLATE_NOOP("Fields_CurveGroup", "Draws or converts curves and points.")),
    'Fields_2DPrimitiveGroup': (
        ('Fields_Create2DRectangle', 'Fields_Create2DRoundedRectangle', 'Fields_Create2DCircle',
         'Fields_Create2DEllipse', 'Fields_Create2DPolygon', 'Fields_Create2DStar'),
        QT_TRANSLATE_NOOP("Fields_2DPrimitiveGroup", "2D Shapes"),
        QT_TRANSLATE_NOOP("Fields_2DPrimitiveGroup", "Draws a basic 2D shape on the work plane.")),
    'Fields_2DDrawingGroup': (
        ('Fields_Create2DText', 'Fields_Create2DBanner', 'Fields_Create2DVine'),
        QT_TRANSLATE_NOOP("Fields_2DDrawingGroup", "2D Text and Ornaments"),
        QT_TRANSLATE_NOOP("Fields_2DDrawingGroup", "Draws 2D text, banners and vines.")),
    'Fields_2DOpGroup': (
        ('Fields_2DOffset', 'Fields_2DFillet', 'Fields_2DTrim', 'Fields_2DFitCurves'),
        QT_TRANSLATE_NOOP("Fields_2DOpGroup", "2D Operations"),
        QT_TRANSLATE_NOOP("Fields_2DOpGroup", "Changes existing 2D shapes.")),
    'Fields_SVGIOGroup': (
        ('Fields_SVGImport', 'Fields_SVGExport'),
        QT_TRANSLATE_NOOP("Fields_SVGIOGroup", "SVG Import and Export"),
        QT_TRANSLATE_NOOP("Fields_SVGIOGroup", "Reads and writes SVG files.")),
    'Fields_CurvesTo3DGroup': (
        ('Fields_Extrude', 'Fields_CreateRevolve', 'Fields_Loft', 'Fields_CurvePipe',
         'Fields_FillCurve'),
        QT_TRANSLATE_NOOP("Fields_CurvesTo3DGroup", "Curves to 3D"),
        QT_TRANSLATE_NOOP("Fields_CurvesTo3DGroup", "Builds shapes from curves.")),
    'Fields_BooleanMoreGroup': (
        ('Fields_Common', 'Fields_XOR', 'Fields_EditCutter', 'Fields_CopySubgraph'),
        QT_TRANSLATE_NOOP("Fields_BooleanMoreGroup", "More Boolean Operations"),
        QT_TRANSLATE_NOOP("Fields_BooleanMoreGroup",
                          "Common, XOR, cutter editing and subgraph copies.")),
    'Fields_SurfaceModGroup': (
        ('Fields_CreateNoiseModifier', 'Fields_CreateHeightmapModifier'),
        QT_TRANSLATE_NOOP("Fields_SurfaceModGroup", "Surface Modifiers"),
        QT_TRANSLATE_NOOP("Fields_SurfaceModGroup", "Adds detail to the surface of a shape.")),
    'Fields_DeformModGroup': (
        ('Fields_Twist', 'Fields_Bend', 'Fields_Lattice', 'Fields_GravityWell'),
        QT_TRANSLATE_NOOP("Fields_DeformModGroup", "Deform Modifiers"),
        QT_TRANSLATE_NOOP("Fields_DeformModGroup", "Twists, bends or warps a shape.")),
    'Fields_PatternModGroup': (
        ('Fields_Array', 'Fields_Panel'),
        QT_TRANSLATE_NOOP("Fields_PatternModGroup", "Pattern Modifiers"),
        QT_TRANSLATE_NOOP("Fields_PatternModGroup", "Repeats or slices a shape.")),
    'Fields_CageGroup': (
        ('Fields_DeformCageFromPrimitive', 'Fields_CageFromSurfaces', 'Fields_EditCage'),
        QT_TRANSLATE_NOOP("Fields_CageGroup", "Cages"),
        QT_TRANSLATE_NOOP("Fields_CageGroup", "Creates and edits control cages.")),
    'Fields_VoxelGroup': (
        ('Fields_ConvertToVoxelField', 'Fields_CreateVoxelField', 'Fields_ConvertToBrush'),
        QT_TRANSLATE_NOOP("Fields_VoxelGroup", "Voxel Fields"),
        QT_TRANSLATE_NOOP("Fields_VoxelGroup", "Creates voxel fields and brushes.")),
    'Fields_MaterialGroup': (
        ('Fields_Materials', 'Fields_NewMaterial'),
        QT_TRANSLATE_NOOP("Fields_MaterialGroup", "Materials"),
        QT_TRANSLATE_NOOP("Fields_MaterialGroup", "Manages and creates materials.")),
}
GROUP_COMMANDS = tuple(GROUPS)
#: Groups whose commands work while a Fields tool is open (CmdType ForEdit); FreeCAD greys the
#: whole dropdown out when the group itself doesn't say so.
FOR_EDIT_GROUPS = ('Fields_SurfaceModGroup', 'Fields_DeformModGroup', 'Fields_PatternModGroup')


class CommandFldGroup:
    """One dropdown toolbar button, described by its GROUPS entry.

    It has no icon of its own: FreeCAD shows the default sub-command's.
    """

    def __init__(self, name: str):
        self._name = name
        self.menu_text = GROUPS[name][1]

    def GetCommands(self) -> tuple:
        """The leaf command IDs on the dropdown, without hidden experimental ones."""
        return tuple(visible(GROUPS[self._name][0]))

    def GetDefaultCommand(self) -> int:
        """Index of the command the button starts with."""
        return 0

    def GetResources(self) -> dict:
        """Menu text (FreeCAD translates it) and rich tooltip of the group."""
        res = {
            'MenuText': self.menu_text,
            'ToolTip': rich_tooltip(self._name, GROUPS[self._name][2]),
        }
        if self._name in FOR_EDIT_GROUPS:
            res['CmdType'] = 'ForEdit'
        return res

    def IsActive(self) -> bool:
        """A group is usable whenever a document is open."""
        return FreeCAD.ActiveDocument is not None


def visible_groups() -> tuple:
    """IDs of the groups that have at least one command to show."""
    return tuple(name for name, (cmds, _, _) in GROUPS.items() if visible(cmds))


def toolbar_entries(commands) -> list:
    """`commands` without hidden commands and without groups that have nothing to show."""
    shown = visible_groups()
    return [c for c in visible(commands) if c not in GROUPS or c in shown]


def copy_status_tips() -> None:
    """Give each dropdown entry its own command's status tip.

    getAction() of a group returns its entries' actions, in GetCommands() order, so
    ui_helpers.set_status_tips on a group would put the group's text on every entry. Call it
    after set_status_tips has set the leaf commands.
    """
    for name in visible_groups():
        leaves = visible(GROUPS[name][0])
        actions = FreeCADGui.Command.get(name).getAction()
        if len(actions) != len(leaves):
            fld_logger.debug(f"{name}: {len(actions)} actions for {len(leaves)} commands, "
                             "status tips left alone")
            continue
        for leaf, action in zip(leaves, actions):
            own = FreeCADGui.Command.get(leaf).getAction()
            if own:
                action.setStatusTip(own[0].statusTip())


def register_groups() -> None:
    """Register every group that has something to show."""
    for name in visible_groups():
        FreeCADGui.addCommand(name, CommandFldGroup(name))
