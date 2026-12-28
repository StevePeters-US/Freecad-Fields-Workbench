# SPDX-License-Identifier: CC-BY-NC-SA-4.0
try:
    import shapely
except ImportError:
    # Bare Qt on purpose: this box must work even if a Fields module fails to import.
    from PySide.QtGui import QMessageBox
    from PySide import QtCore

    title = "Fields Workbench - Missing Dependency"
    message = """
<p>The 'shapely' library is not installed.</p>
<p>This is a required dependency for the Fields Workbench to function correctly.</p>
<p><b>Instructions:</b></p>
<ol>
<li>Open a terminal (Command Prompt on Windows).</li>
<li>Navigate to the 'bin' directory of your FreeCAD installation (C:\\Program Files\\FreeCAD 26.3\\bin).</li>
<li>If 'pip' is not available, first run: <code>python -m ensurepip</code></li>
<li>Install shapely by running: <code>python -m pip install shapely</code></li>
</ol>
<p>Please restart FreeCAD after the installation is complete.</p>
"""
    msgBox = QMessageBox()
    msgBox.setWindowTitle(title)
    msgBox.setTextFormat(QtCore.Qt.RichText)
    msgBox.setText(message)
    msgBox.setStandardButtons(QMessageBox.Ok)
    msgBox.exec_()

import FreeCAD
import FreeCADGui
import os
import sys

from freecad.fields import ADDON_DIR, ICONS_DIR

# Every leaf command by category, in the toolbars' order; the Fields menu is these groups in
# order, separated.
MENU_GROUPS = (
    ("Fields - Settings", (
        'Fields_Settings',
        'Fields_SVGImport',
        'Fields_SVGExport',
    )),
    ("Fields - Look", (
        'Fields_LitView',
        'Fields_RenderSettings',
        'Fields_Materials',
        'Fields_NewMaterial',
    )),
    ("Fields - 2D", (
        'Fields_WorkPlane',
        'Fields_WorkplaneLayerStack',
        'Fields_Toggle25DLock',
        'Fields_CreateCurve',
        'Fields_CreatePoint',
        'Fields_ConvertToCurve',
        'Fields_OpenSketcher',
        'Fields_Create2DRectangle',
        'Fields_Create2DRoundedRectangle',
        'Fields_Create2DCircle',
        'Fields_Create2DEllipse',
        'Fields_Create2DPolygon',
        'Fields_Create2DStar',
        'Fields_Create2DText',
        'Fields_Create2DBanner',
        'Fields_Create2DVine',
        'Fields_2DOffset',
        'Fields_2DFillet',
        'Fields_2DTrim',
        'Fields_2DFitCurves',
    )),
    ("Fields - Curves to 3D", (
        'Fields_Extrude',
        'Fields_CreateRevolve',
        'Fields_Loft',
        'Fields_CurvePipe',
        'Fields_FillCurve',
    )),
    ("Fields - 3D Primitives", (
        'Fields_CreateBox',
        'Fields_CreateSphere',
        'Fields_CreateCylinder',
        'Fields_CreateTorus',
    )),
    ("Fields - Combine", (
        'Fields_Fuse',
        'Fields_Cut',
        'Fields_Common',
        'Fields_XOR',
        'Fields_EditCutter',
        'Fields_CopySubgraph',
    )),
    ("Fields - Modify", (
        'Fields_CreateNoiseModifier',
        'Fields_CreateHeightmapModifier',
        'Fields_Twist',
        'Fields_Bend',
        'Fields_Lattice',
        'Fields_GravityWell',
        'Fields_Array',
        'Fields_Panel',
    )),
    ("Fields - Cage", (
        'Fields_DeformCageFromPrimitive',
        'Fields_CageFromSurfaces',
        'Fields_EditCage',
    )),
    ("Fields - Voxel", (
        'Fields_SculptBrush',
        'Fields_ConvertToVoxelField',
        'Fields_CreateVoxelField',
        'Fields_ConvertToBrush',
    )),
    ("Fields - Inspect & Output", (
        'Fields_EditObject',
        'Fields_EditGraph',
        'Fields_SDFSlice',
        'Fields_SDFToShape',
        'Fields_ConvertShapeToSdf',
        'Fields_SDFCamProfile',
    )),
    ("Fields - About", (
        'Fields_About',
    )),
)
# The session recorder, for bug reports: its own toolbar and the Fields > Session submenu,
# not part of the flat Fields menu above.
SESSION_COMMANDS = (
    'Fields_SessionRecord',
    'Fields_SessionNote',
    'Fields_SessionRecordings',
    'Fields_SessionSketchMenu',
)
COMMANDS = tuple(cmd for _, cmds in MENU_GROUPS for cmd in cmds) + SESSION_COMMANDS
# The toolbars, left to right (Session comes last). A *Group entry is a dropdown
# (commands/cmd_groups.py).
TOOLBARS = (
    ("Fields - Settings & Look", (
        'Fields_Settings',
        'Fields_SVGIOGroup',
        'Fields_LitView',
        'Fields_RenderSettings',
        'Fields_MaterialGroup',
    )),
    ("Fields - Workplane & 2D", (
        'Fields_WorkplaneGroup',
        'Fields_Toggle25DLock',
        'Fields_CurveGroup',
        'Fields_2DPrimitiveGroup',
        'Fields_2DDrawingGroup',
        'Fields_2DOpGroup',
    )),
    ("Fields - 3D Create", (
        'Fields_CurvesTo3DGroup',
        'Fields_CreateBox',
        'Fields_CreateSphere',
        'Fields_CreateCylinder',
        'Fields_CreateTorus',
    )),
    ("Fields - Combine & Modify", (
        'Fields_Fuse',
        'Fields_Cut',
        'Fields_BooleanMoreGroup',
        'Fields_SurfaceModGroup',
        'Fields_DeformModGroup',
        'Fields_PatternModGroup',
    )),
    ("Fields - Cage & Voxel", (
        'Fields_CageGroup',
        'Fields_SculptBrush',
        'Fields_VoxelGroup',
    )),
    ("Fields - Inspect & Output", (
        'Fields_EditObject',
        'Fields_EditGraph',
        'Fields_SDFSlice',
        'Fields_SDFToShape',
        'Fields_ConvertShapeToSdf',
        'Fields_SDFCamProfile',
    )),
)


class FieldsWorkbench(FreeCADGui.Workbench):
    "Fields workbench object"
    Icon = os.path.join(ICONS_DIR, 'Fields_Workbench.svg')
    MenuText = "Fields"
    ToolTip = "Implicit modeling with signed distance fields"

    def GetClassName(self):
        return "Gui::PythonWorkbench"

    def Initialize(self):
        """This function is executed when the workbench is activated for the first time."""
        FreeCADGui.addIconPath(ICONS_DIR)

        from freecad.fields.core import fld_logger
        fld_logger.log(f"Fields: Loading from {ADDON_DIR}")
        try:
            import freecad.fields.commands.cmd_point
            import freecad.fields.commands.cmd_curve
            import freecad.fields.commands.cmd_workplane
            import freecad.fields.commands.cmd_boolean
            import freecad.fields.commands.cmd_settings
            import freecad.fields.commands.cmd_about
            import freecad.fields.commands.cmd_svg_io
            import freecad.fields.commands.cmd_materials
            import freecad.fields.commands.cmd_render_view
            import freecad.fields.commands.cmd_sketcher
            import freecad.fields.commands.cmd_fill_curve
            import freecad.fields.commands.cmd_edit
            import freecad.fields.commands.cmd_edit_graph
            import freecad.fields.commands.cmd_part_copy
            import freecad.fields.commands.cmd_primitive
            import freecad.fields.commands.cmd_curve_sdf
            import freecad.fields.commands.cmd_sdf_export
            import freecad.fields.commands.cmd_sdf_import
            import freecad.fields.commands.cmd_sdf_slice
            import freecad.fields.commands.cmd_sdf_cam
            import freecad.fields.commands.cmd_noise
            import freecad.fields.commands.cmd_heightmap
            import freecad.fields.commands.cmd_deform
            import freecad.fields.commands.cmd_cage
            import freecad.fields.commands.cmd_cage_from_surfaces
            import freecad.fields.commands.cmd_convert_to_voxel_field
            import freecad.fields.commands.cmd_convert_to_brush
            import freecad.fields.commands.cmd_sculpt
            import freecad.fields.commands.cmd_session
            import freecad.fields.commands.cmd_workplane_layers
            import freecad.fields.commands.cmd_2d_primitives
            import freecad.fields.commands.cmd_2d_drawing_tools
            import freecad.fields.commands.cmd_2d_ops

            import freecad.fields.core as FCFields
            import freecad.fields.tools

            from freecad.fields.core.fld_experimental import is_hidden, visible
            from freecad.fields.core.input import fld_menu
            fld_menu.set_hidden_predicate(is_hidden)
            # After every leaf command module above: a group only names registered commands.
            from freecad.fields.commands import cmd_groups
            cmd_groups.register_groups()
            for name, cmds in TOOLBARS:
                entries = cmd_groups.toolbar_entries(cmds)
                if entries:
                    self.appendToolbar(name, entries)
            menu = []
            for _, cmds in MENU_GROUPS:
                if menu:
                    menu.append("Separator")
                menu.extend(visible(cmds))
            self.appendMenu("Fields", menu)
            session = visible(SESSION_COMMANDS)
            if session:
                self.appendToolbar("Fields - Session", session)
                self.appendMenu(["Fields", "Session"], session)
        except Exception as e:
            from freecad.fields.core import fld_logger
            import traceback
            fld_logger.error(
                f"Error importing Fields commands: {e}\n"
                f"{traceback.format_exc()}")

    def Activated(self):
        """This function is executed when the workbench is activated."""
        try:
            from freecad.fields.core.input.input_manager import FldInputManager
            FldInputManager.get_instance().initialize()
        except Exception as e:
            from freecad.fields.core import fld_logger
            fld_logger.error(f"Fields Activated Error: {e}")
        try:
            from freecad.fields.core.input.fld_tool_manager import FldToolManager
            FldToolManager.get_instance().install_document_observer()
        except Exception:
            from freecad.fields.core import fld_logger
            fld_logger.exception("Fields Activated: tool document observer failed")
        try:
            from freecad.fields.core.input import key_log
            key_log.install()   # after FldInputManager, so Qt calls it first
        except Exception:
            from freecad.fields.core import fld_logger
            fld_logger.exception("Fields Activated: key log install failed")
        try:
            from freecad.fields import ui_helpers
            from freecad.fields.commands import cmd_groups
            ui_helpers.set_status_tips(COMMANDS)
            cmd_groups.copy_status_tips()
        except Exception as e:
            from freecad.fields.core import fld_logger
            fld_logger.error(f"Fields set_status_tips Error: {e}")
        try:
            from freecad.fields.commands import cmd_session
            cmd_session._sync_ui()      # grey until something records
        except Exception as e:
            from freecad.fields.core import fld_logger
            fld_logger.error(f"Fields Activated: record button not updated: {e}")
        try:
            # The first view it finds has the driver compile the long shaders, before a shape
            # needs them.
            from freecad.fields.core.render.fld_scene_voxel_renderer import FldSceneVoxelRenderer
            observer = FldSceneVoxelRenderer.get_instance()._view_observer
            if observer is not None:
                observer.slotViewActivated()
        except Exception as e:
            from freecad.fields.core import fld_logger
            fld_logger.error(f"Fields Activated: renderer start failed: {e}")

    def Deactivated(self):
        """This function is executed when the workbench is deactivated."""
        try:
            from freecad.fields.core.input.fld_tool_manager import FldToolManager
            tool = FldToolManager.get_instance().get_active_tool()
            if tool is not None:
                tool.cancel()
        except Exception as e:
            from freecad.fields.core import fld_logger
            fld_logger.error(f"Fields Deactivated: tool cancel failed: {e}")
        try:
            from freecad.fields.core.input.fld_tool_manager import FldToolManager
            FldToolManager.get_instance().remove_document_observer()
        except Exception:
            from freecad.fields.core import fld_logger
            fld_logger.exception("Fields Deactivated: tool document observer removal failed")
        try:
            from freecad.fields.core.input import key_log
            key_log.remove()   # before FldInputManager.restore(), mirroring install order
        except Exception:
            from freecad.fields.core import fld_logger
            fld_logger.exception("Fields Deactivated: key log removal failed")
        try:
            # Separate try: a tool whose cancel() raises must not leave the filter installed.
            from freecad.fields.core.input.input_manager import FldInputManager
            FldInputManager.get_instance().restore()
        except Exception as e:
            from freecad.fields.core import fld_logger
            fld_logger.error(f"Fields Deactivated Error: {e}")
        try:
            from freecad.fields.core.render.fld_scene_voxel_renderer import FldSceneVoxelRenderer
            FldSceneVoxelRenderer.destroy()
        except Exception as e:
            from freecad.fields.core import fld_logger
            fld_logger.error(f"Fields Deactivated SceneRM Error: {e}")


FreeCADGui.addWorkbench(FieldsWorkbench())
