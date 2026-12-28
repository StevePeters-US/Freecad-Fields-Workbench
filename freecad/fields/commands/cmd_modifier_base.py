# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import FreeCAD
import FreeCADGui
from freecad.fields.core import fld_logger


class CommandFldModifierBase:
    """Base for SDF modifier commands (Twist, Bend, Lattice, Array, Panel, Noise, Heightmap):
    adds the modifier node on top of the selected branch's stack in the SDF part, or
    at the top of the part stack when a whole part is selected, and opens the edit
    tool on it."""

    def __init__(self, op_name, pixmap, menu_text, tooltip, node_type=None):
        self.op_name = op_name
        self.pixmap = pixmap
        self.menu_text = menu_text
        self.tooltip = tooltip
        self.node_type = node_type

    def GetResources(self):
        from freecad.fields.ui_helpers import rich_tooltip
        return {'Pixmap': self.pixmap, 'MenuText': self.menu_text, 'ToolTip': rich_tooltip("Fields", self.tooltip),
                # Usable while a Fields tool edits a shape: Activated ends that tool, keeping its
                # work, and modifies the shape. A cutter is hidden, so its tool is where it is seen.
                'CmdType': 'ForEdit'}

    def IsActive(self):
        """With a document open, but not over a task panel that isn't a Fields tool's."""
        if FreeCAD.activeDocument() is None:
            return False
        from freecad.fields.core.input.fld_tool_manager import FldToolManager
        return FldToolManager.get_instance().has_active_tool() or not FreeCADGui.Control.activeDialog()

    def creation_params(self, sdf, node_id):
        """Params the new node starts with, over its type's defaults; None cancels the Add
        and nothing is created. `node_id` is None for a whole part. Heightmap asks for its
        image here."""
        return {}

    def add_node(self, sdf, node_id, params):
        """Add the modifier's node(s) in one undo step and return the id of the node the edit
        tool opens on. `node_id` is None for a whole part. Noise adds its noise node as well."""
        from freecad.fields import api
        return api.add_modifier(sdf, self.node_type, node_id=node_id, params=params, recompute=False)

    @staticmethod
    def _open_modifier():
        """(SDF part, node id) of the modifier node an open modifier tool edits, so the next one
        goes on top of it; the id is None for a modifier of the whole part. None with no such tool."""
        from freecad.fields.core.graph.branch_graph import part_stack
        from freecad.fields.core.graph.modifier_access import ModifierNodeAdapter, _graph_of
        from freecad.fields.core.input.fld_tool_manager import FldToolManager
        target = FldToolManager.get_instance().get_active_tool_object()
        if not isinstance(target, ModifierNodeAdapter):
            return None
        sdf, node_id = target._obj, target._node_id
        try:
            whole = node_id in part_stack(_graph_of(sdf) or {})
        except ValueError as e:     # a hand-wired graph has no part stack
            fld_logger.debug(f"modifier command: {e}")
            whole = False
        return sdf, None if whole else node_id

    def Activated(self):
        if not self.node_type:
            fld_logger.error(f"{self.op_name}: modifier has no node type")
            return

        from freecad.fields.core.input.fld_tool_manager import resolve_command_node, selected_parts
        hit = resolve_command_node()
        if hit is None:
            whole = selected_parts()
            hit = (whole[0], None) if len(whole) == 1 else None
        if hit is None:
            hit = self._open_modifier()
        if hit is None:
            fld_logger.error(f"{self.op_name}: select a shape in the 3D view first.")
            if FreeCAD.GuiUp:
                from freecad.fields.ui_helpers import show_reason
                show_reason(f"{self.op_name}: select a part in the 3D view first.")
            return
        sdf, node_id = hit    # node_id is None for a whole part: the modifier covers all of it
        # A tool still open (a creator mid-session) ends through its OK path, so what it has
        # built is kept; the modifier's own tool then opens in its place.
        from freecad.fields.core.input.fld_tool_manager import FldToolManager
        active = FldToolManager.get_instance().get_active_tool()
        if active is not None and hasattr(active, "finish"):
            active.finish()
        from freecad.fields.core.graph.modifier_access import ModifierNodeAdapter
        params = self.creation_params(sdf, node_id)
        if params is None:
            return
        # Where Cancel undoes back to: the undo list as it is before the Add step
        # (None when the document keeps no undo).
        from freecad.fields.tools.fld_base import undo_base_of
        undo_base = undo_base_of(sdf.Document)
        try:
            new_id = self.add_node(sdf, node_id, params)
        except ValueError as e:
            fld_logger.error(f"{self.op_name}: {e}")
            return
        sdf.Document.recompute()
        from freecad.fields.tools.sdf_edit_tool import modifier_tool_class
        tool_cls = modifier_tool_class(self.node_type)
        tool_cls().edit_object_from_creation(ModifierNodeAdapter(sdf, new_id), select_node=node_id,
                                             undo_base=undo_base)
