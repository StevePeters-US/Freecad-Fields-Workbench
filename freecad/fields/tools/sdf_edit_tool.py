# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/sdf_edit_tool.py

Interactive editing tool for SDF direct-modeling modifications: dispatches
to the property-slider edit panel for the selected SDF document object.
"""
import FreeCAD
import FreeCADGui
from freecad.fields.tools.fld_base import FldBase
from freecad.fields.core import fld_logger


class SdfEditTool(FldBase):
    """
    Generic dispatcher for editing SDF primitives and modifier objects.
    Identifies the selected SDF object and launches the corresponding Creator tool in edit mode.
    """
    def get_command_id(self):
        return "Fields_EditObject"

    def activate(self, obj=None):
        if obj is None:
            sel = FreeCADGui.Selection.getSelection()
            if not sel:
                fld_logger.error("No object selected to edit.")
                self.terminate()
                return
            obj = sel[0]
        proxy = getattr(obj, "Proxy", None)
        if not proxy:
            fld_logger.error("Selected object has no Proxy.")
            self.terminate()
            return

        # Graph objects: the node names the tool, never the compiled field class.
        from freecad.fields.core.objects.fld_sdf_graph_object import FldSdfGraphProxy
        if isinstance(proxy, FldSdfGraphProxy):
            from freecad.fields.core.graph.modifier_access import is_graph_object
            if is_graph_object(obj):
                self._edit_part(obj)
                return
            fld_logger.error(f"SdfEditTool: '{getattr(obj, 'Label', '?')}' is not an "
                             f"SDF part.")
            self.terminate()
            return

        fld_logger.error(f"SdfEditTool: Object '{getattr(obj, 'Label', '?')}' is not an SDF graph object.")
        self.terminate()

    def _edit_part(self, sdf, node_id=None):
        """Double-click or Edit on the SDF part: the node last added to the
        selection opens its tool. On a branch topped by a Cage Deform, the cage tool opens
        (top of the stack wins); otherwise open_node_tool decides. With no
        node selected, a part made of one primitive opens that primitive's tool. A node
        with no tool, or none to choose, opens the graph editor on the SDF."""
        if node_id is None:
            from freecad.fields.core.input.fld_tool_manager import selected_sdf_node
            hit = selected_sdf_node()
            if (hit is not None and hit[0].Name == sdf.Name
                    and hit[0].Document.Name == sdf.Document.Name):
                node_id = hit[1]
            else:
                from freecad.fields.core.graph.primitive_access import only_primitive
                node_id = only_primitive(sdf)
        from freecad.fields.core.graph.cage_access import deform_on_branch
        deform_id = deform_on_branch(sdf, node_id)
        if deform_id is not None:
            from freecad.fields.tools.cage_tool import CageEditTool
            fld_logger.info(f"SdfEditTool: Dispatching deform node {deform_id} to CageEditTool")
            CageEditTool().edit_object(sdf, node_id=deform_id, select_node=node_id)
            return
        if open_node_tool(sdf, node_id):
            return
        from freecad.fields.core.gui.node_editor.field_graph_editor import (
            open_field_graph_editor)
        open_field_graph_editor(sdf)
        self.terminate()


def open_node_tool(sdf, node_id):
    """Open the tool that edits node `node_id` of the SDF part `sdf`, the node itself and
    not its branch's top (a Primitive under a Cage Deform opens its creator): a Fill node the
    face tool, a Cage or Cage Deform node the cage tool, a Voxel Field node the voxel tool, an
    instance the instance gizmo, a Primitive with a creator that creator, an Extrude node of
    any mode its creator, a modifier node its modifier tool on the existing node, a Noise 2D / 3D
    node feeding a Displace the Noise tool on that Displace.
    Returns True when a tool was opened; False, opening nothing, when `node_id` is None, is
    not a node of `sdf`, or its node has no tool (a Boolean, a Math node)."""
    if node_id is None:
        return False
    from freecad.fields.core.graph.fill_access import node_fill
    from freecad.fields.core.graph.cage_access import node_cage, deform_node
    from freecad.fields.core.graph.primitive_access import node_primitive_type
    from freecad.fields.core.graph.extrude_access import node_extrude_mode
    from freecad.fields.core.graph.voxel_access import node_voxel
    from freecad.fields.core.graph.part_combine import instance_frame
    from freecad.fields.core.graph.noise_access import NOISE_NODE_TYPES, displace_of_noise
    if deform_node(sdf, node_id) is not None:
        from freecad.fields.tools.cage_tool import CageEditTool
        fld_logger.info(f"open_node_tool: deform node {node_id} -> CageEditTool")
        CageEditTool().edit_object(sdf, node_id=node_id, select_node=node_id)
        return True
    if node_fill(sdf, node_id) is not None:
        from freecad.fields.tools.sdf_face_tool import SdfFaceEditTool
        fld_logger.info(f"open_node_tool: node {node_id} -> SdfFaceEditTool")
        SdfFaceEditTool().edit_node(sdf, node_id)
        return True
    if node_cage(sdf, node_id) is not None:
        from freecad.fields.tools.cage_tool import CageEditTool
        fld_logger.info(f"open_node_tool: node {node_id} -> CageEditTool")
        CageEditTool().edit_object(sdf, node_id=node_id, select_node=node_id)
        return True
    if node_voxel(sdf, node_id) is not None:
        from freecad.fields.tools.tool_voxel_field import VoxelFieldTool
        fld_logger.info(f"open_node_tool: node {node_id} -> VoxelFieldTool")
        VoxelFieldTool().edit_node(sdf, node_id)
        return True
    if instance_frame(sdf, node_id) is not None:
        from freecad.fields.tools.instance_gizmo_tool import InstanceGizmoTool
        fld_logger.info(f"open_node_tool: instance {node_id} -> InstanceGizmoTool")
        InstanceGizmoTool().edit_node(sdf, node_id)
        return True
    creator_cls = _primitive_creators().get(node_primitive_type(sdf, node_id))
    if creator_cls is None:
        creator_cls = _extrude_creators().get(node_extrude_mode(sdf, node_id))
    if creator_cls is not None:
        fld_logger.info(f"open_node_tool: node {node_id} -> {creator_cls.__name__}")
        creator_cls().edit_node(sdf, node_id)
        return True
    node_type = _node_type(sdf, node_id)
    if node_type in NOISE_NODE_TYPES:
        # The noise node of a Noise -> Displace pair opens the Noise tool on that pair.
        from freecad.fields.core.graph.modifier_access import ModifierNodeAdapter, _graph_of
        displace_id = displace_of_noise(_graph_of(sdf) or {}, node_id)
        if displace_id is None:
            return False
        fld_logger.info(f"open_node_tool: noise {node_id} -> its Displace {displace_id}")
        modifier_tool_class("displace")().edit_object(ModifierNodeAdapter(sdf, displace_id))
        return True
    tool_cls = modifier_tool_class(node_type)
    if tool_cls is not None:
        from freecad.fields.core.graph.modifier_access import ModifierNodeAdapter
        fld_logger.info(f"open_node_tool: modifier {node_id} -> {tool_cls.__name__}")
        tool_cls().edit_object(ModifierNodeAdapter(sdf, node_id))
        return True
    return False


# node_type -> (module, class) of the tool that edits a modifier node. The Add-modifier
# commands (commands/cmd_modifier_base.py) read this table too: there is no second one.
def _tool(module, cls):
    """One MODIFIER_TOOLS entry. Written as `module=` keyword calls on purpose: the test runner's
    import scan follows dotted strings passed as a `*module=` keyword."""
    return (module, cls)


MODIFIER_TOOLS = {
    "twist": _tool(module="freecad.fields.tools.modifiers.twist_tool", cls="TwistTool"),
    "bend": _tool(module="freecad.fields.tools.modifiers.bend_tool", cls="BendTool"),
    "gravity_well": _tool(module="freecad.fields.tools.modifiers.gravity_well_tool", cls="GravityWellTool"),
    "lattice": _tool(module="freecad.fields.tools.modifiers.lattice_tool", cls="LatticeTool"),
    "array": _tool(module="freecad.fields.tools.modifiers.array_tool", cls="ArrayTool"),
    "panel": _tool(module="freecad.fields.tools.modifiers.panel_tool", cls="PanelTool"),
    "heightmap": _tool(module="freecad.fields.tools.heightmap_tool", cls="HeightmapTool"),
    "displace": _tool(module="freecad.fields.tools.noise_tool", cls="NoiseTool"),
}


def modifier_tool_class(node_type):
    """The tool class that edits a modifier node of `node_type`; None for any other type."""
    entry = MODIFIER_TOOLS.get(node_type)
    if entry is None:
        return None
    import importlib
    return getattr(importlib.import_module(entry[0]), entry[1])


def _node_type(sdf, node_id):
    """The type of node `node_id` in `sdf`'s graph; None when there is no such node."""
    from freecad.fields.core.graph.sdf_parts import _graph_nodes
    for node in _graph_nodes(sdf):
        if node.get("id") == node_id:
            return node.get("type")
    return None


def _primitive_creators():
    """sdf_type -> the creator that edits a Primitive node of that type."""
    from freecad.fields.tools.creators.box_creator import BoxCreator
    from freecad.fields.tools.creators.sphere_creator import SphereCreator
    from freecad.fields.tools.creators.cylinder_creator import CylinderCreator
    from freecad.fields.tools.creators.torus_creator import TorusCreator
    return {"box": BoxCreator, "sphere": SphereCreator, "cylinder": CylinderCreator,
            "torus": TorusCreator}


def _extrude_creators():
    """mode -> the creator that edits an Extrude node of that mode."""
    from freecad.fields.tools.creators.extrusion_creator import CurveExtrude3DCreator
    from freecad.fields.tools.creators.path_extrude_creator import PathExtrudeCreator
    from freecad.fields.tools.creators.curve_revolve_creator import CurveRevolveCreator
    from freecad.fields.tools.creators.linear_extrude_creator import LinearExtrudeCreator
    return {
        "linear": LinearExtrudeCreator,
        "pipe": CurveExtrude3DCreator,
        "sweep": PathExtrudeCreator,
        "revolve": CurveRevolveCreator,
    }
