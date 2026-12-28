# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.objects.fld_material_object

The Material object: a node graph in `MaterialGraphJson` that gives shapes their
colour, roughness, metallic and bump. Nothing is baked and nothing depends on it in the
document: a change only redraws. Do not move these classes once a release has shipped: a
saved document names them by module path.
"""
import json
import os

import FreeCAD

from freecad.fields.core import fld_logger
from freecad.fields.core.graph.material_access import GRAPH_PROPERTY, material_program
from freecad.fields.core.graph.material_nodes import default_graph


def _refresh_view():
    if FreeCAD.GuiUp:
        from freecad.fields.core.render.fld_scene_voxel_renderer import FldSceneVoxelRenderer
        FldSceneVoxelRenderer.get_instance().refresh_appearance()


class FldMaterialProxy:
    """Proxy of a Material. The graph is the state; GraphError says why it can't be computed."""

    def __init__(self, obj, graph):
        obj.Proxy = self
        obj.addProperty("App::PropertyString", GRAPH_PROPERTY, "Material",
                        "Node graph that gives the material its look")
        obj.addProperty("App::PropertyString", "GraphError", "Material",
                        "Why the graph can't be computed; empty when it can")
        obj.setEditorMode("GraphError", 1)       # read-only
        setattr(obj, GRAPH_PROPERTY, json.dumps(graph))

    def __getstate__(self):
        return {}

    def __setstate__(self, state):
        pass

    def onChanged(self, obj, prop):
        # Undo and redo come through here too, without a recompute.
        if prop == GRAPH_PROPERTY and hasattr(obj, "GraphError"):
            self._check(obj)
            _refresh_view()

    def execute(self, obj):
        self._check(obj)

    @staticmethod
    def _check(obj):
        _program, err = material_program(obj)
        if obj.GraphError != err:
            if err:
                fld_logger.warn(f"{obj.Label}: {err}")
            obj.GraphError = err


class FldMaterialViewProvider:
    """A material is not in the tree (`create_material_object`): it is something a shape has, and
    is reached from the shape or from Materials. The icon and the double-click are for the tree's
    own "Show items hidden in tree view"."""

    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def getIcon(self):
        from freecad.fields import ICONS_DIR
        return os.path.join(ICONS_DIR, "Fields_Material.svg")

    def doubleClicked(self, vobj):
        from freecad.fields.core.gui.node_editor.field_graph_editor import open_field_graph_editor
        open_field_graph_editor(vobj.Object)
        return True

    def __getstate__(self):
        return {}

    def __setstate__(self, state):
        pass


def create_material_object(name="Material", graph=None, doc=None):
    """A new Material in `doc`. The transaction belongs to the caller."""
    doc = doc or FreeCAD.activeDocument() or FreeCAD.newDocument()
    obj = doc.addObject("App::FeaturePython", name)
    FldMaterialProxy(obj, graph if graph is not None else default_graph())
    if FreeCAD.GuiUp:
        FldMaterialViewProvider(obj.ViewObject)
        obj.ViewObject.ShowInTree = False       # saved with the document
    return obj
