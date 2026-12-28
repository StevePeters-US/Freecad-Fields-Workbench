# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Copy Subgraph: a part in the Subgraphs folder copied into a new, independent part in the tree.
The graph work is core/graph/part_combine.copy_part."""

import FreeCAD
import FreeCADGui
from freecad.fields.core import fld_logger
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip, show_reason

TOOLTIP = QT_TRANSLATE_NOOP("Fields", "Copies a subgraph into a new object of its own.\n"
                                      "Select one object in the Subgraphs folder of the tree.")


class CommandFldCopySubgraph:
    def GetResources(self):
        return {"Pixmap": "Fields_CopySubgraph", "MenuText": QT_TRANSLATE_NOOP("Fields", "Copy Subgraph"),
                "ToolTip": rich_tooltip("Fields", TOOLTIP)}

    def IsActive(self):
        return FreeCAD.activeDocument() is not None

    def Activated(self):
        """Copy the one part selected whole in the Subgraphs folder (copy_part), in one
        "Copy Subgraph" transaction, and select the copy. Anything else selected: log, do nothing."""
        from freecad.fields import api
        from freecad.fields.core.graph.part_combine import subgraphs_folder
        from freecad.fields.core.input.fld_tool_manager import selected_parts
        whole = selected_parts()
        folder = subgraphs_folder(whole[0].Document) if len(whole) == 1 else None
        if folder is None or whole[0] not in folder.Group:
            fld_logger.error("Fields_CopySubgraph: select one object in the Subgraphs folder of the tree.")
            if FreeCAD.GuiUp:
                show_reason("Select one object in the Subgraphs folder of the tree.")
            return
        part = whole[0]
        doc = part.Document
        doc.openTransaction("Copy Subgraph")
        try:
            copy = api.copy_subgraph(part, doc=doc, recompute=False)
            doc.recompute()
        except Exception as e:
            doc.abortTransaction()
            fld_logger.error(f"Fields_CopySubgraph failed: {e}")
            return
        doc.commitTransaction()
        FreeCADGui.Selection.clearSelection()
        FreeCADGui.Selection.addSelection(doc.Name, copy.Name)


FreeCADGui.addCommand("Fields_CopySubgraph", CommandFldCopySubgraph())
