# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import FreeCADGui
from freecad.fields.commands.cmd_modifier_base import CommandFldModifierBase
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP
from freecad.fields.core.objects.heightmap_paths import install_observer

install_observer()    # a save makes absolute image paths relative to the document


class CommandFldHeightmap(CommandFldModifierBase):
    """Add Heightmap: asks for the image first; Cancel adds nothing."""

    _pending_image_path = None

    def Activated(self, image_path=None):
        self._pending_image_path = image_path
        try:
            super().Activated()
        finally:
            self._pending_image_path = None

    def creation_params(self, sdf, node_id):
        """{"image_path": ...} for the image the user picks (or programmatic `image_path`), as
        the dialog gave it; api.add_modifier stores it relative to the document. None (nothing
        is added) when the dialog is cancelled."""
        from freecad.fields.tools import heightmap_tool
        path = self._pending_image_path
        if path is None:
            path = heightmap_tool.ask_heightmap_image(None, "")
        path = (path or "").strip()
        return {"image_path": path} if path else None


FreeCADGui.addCommand('Fields_CreateHeightmapModifier', CommandFldHeightmap(
    op_name="Heightmap",
    pixmap='SDF_Heightmap', menu_text=QT_TRANSLATE_NOOP("Fields", 'Add Heightmap Modifier'),
    tooltip=QT_TRANSLATE_NOOP("Fields",
        "Displaces the surface along a direction by a grayscale image; white moves it furthest.\n"
        "Select a shape, or a whole object to cover everything in it. You are asked for the image first.\n"
        "Keep the image in a folder with your project: its path is stored relative to the "
        "document, so a backed-up or moved project folder still finds it."),
    node_type="heightmap",
))
