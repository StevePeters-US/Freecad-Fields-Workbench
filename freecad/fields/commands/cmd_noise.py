# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import FreeCADGui
from freecad.fields.commands.cmd_modifier_base import CommandFldModifierBase
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP


class CommandFldNoise(CommandFldModifierBase):
    """Add Noise: a Noise 3D node wired into a Displace node on top of the selected branch (the
    whole part when a part is selected), as one "Add Noise" undo step, then the Noise tool on it.
    Active like the other modifiers; with nothing selected, Activated shows the reason."""

    def add_node(self, sdf, node_id, params):
        """The Displace node's id (api.add_noise_modifier: noise centred on the branch's origin)."""
        from freecad.fields import api
        return api.add_noise_modifier(sdf, node_id=node_id, displace=params, recompute=False)[0]


FreeCADGui.addCommand('Fields_CreateNoiseModifier', CommandFldNoise(
    op_name="Noise",
    pixmap='SDF_Noise', menu_text=QT_TRANSLATE_NOOP("Fields", 'Add Noise Modifier'),
    tooltip=QT_TRANSLATE_NOOP("Fields",
        "Adds procedural noise to the surface of the selected shape: a Noise 3D node and a Displace node.\n"
        "Select a shape in the 3D view. Edit the pattern in the panel, or later in the graph editor."),
    node_type="displace",
))
