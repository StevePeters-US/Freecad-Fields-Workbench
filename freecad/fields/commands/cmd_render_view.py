# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
The lit view and materials: the view's switch, its light settings and New Material.

The view itself is core/render/lit_pass.py, the material graph core/graph/material_nodes.py.
"""

import FreeCAD
import FreeCADGui

from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip


def redraw():
    from freecad.fields.core.render.fld_scene_voxel_renderer import FldSceneVoxelRenderer
    from freecad.fields.core.render.lit_pass import view_changed
    view_changed(FldSceneVoxelRenderer.get_instance())


class CommandFldLitView:
    def GetResources(self):
        return {
            'Pixmap':   'Fields_LitView',
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'Lit View'),
            'ToolTip':  rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields",
                "Switches the 3D view between lit and unlit.\n"
                "Lit: sun, sky, shadows, reflections, glass and glow. The picture gets clean while the "
                "view stands still. Ordinary FreeCAD objects are lit too.\n"
                "Unlit: no sun or shadows, only an even shading that turns with the view. Best for modeling.")),
            'Checkable': self._on(),
        }

    @staticmethod
    def _on():
        from freecad.fields.core.fld_settings import get_render_view
        return get_render_view("LitView")

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self, checked=0):
        from freecad.fields.core.fld_settings import set_render_view
        set_render_view("LitView", not self._on())
        redraw()


class CommandFldRenderSettings:
    def GetResources(self):
        return {
            'Pixmap':   'Fields_RenderSettings',
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'Light Settings'),
            'ToolTip':  rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields",
                "Sets the sky, sun, brightness and floor shadow of the lit view.\n"
                "Turns the lit view on, so you see each change.")),
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        from freecad.fields import ui_helpers
        from freecad.fields.tools.render_settings_panel import RenderSettingsPanel
        ui_helpers.finish_open_panel()
        ui_helpers.show_task_panel(RenderSettingsPanel(), FreeCADGui.ActiveDocument)


class CommandFldNewMaterial:
    def GetResources(self):
        return {
            'Pixmap':   'Fields_Material',
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'New Material'),
            'ToolTip':  rich_tooltip("Fields", QT_TRANSLATE_NOOP("Fields",
                "Makes a material with its own node graph and opens the graph.\n"
                "With shapes selected, they get the material. Change one material and every shape "
                "that uses it changes.")),
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        from freecad.fields import api
        from freecad.fields.core.graph.modifier_access import doc_step
        from freecad.fields.core.gui.node_editor.field_graph_editor import open_field_graph_editor
        from freecad.fields.core.input.fld_tool_manager import selected_material_nodes
        doc = FreeCAD.ActiveDocument
        nodes = selected_material_nodes()
        with doc_step(doc, "New Material"):
            material = api.add_material(doc=doc)
            for part, node_id in nodes:
                api.set_material(part, [node_id], material)
        open_field_graph_editor(material)


FreeCADGui.addCommand('Fields_LitView', CommandFldLitView())
FreeCADGui.addCommand('Fields_RenderSettings', CommandFldRenderSettings())
FreeCADGui.addCommand('Fields_NewMaterial', CommandFldNewMaterial())
