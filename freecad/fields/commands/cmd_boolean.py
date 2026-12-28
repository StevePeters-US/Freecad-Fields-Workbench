# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Fields Boolean commands: Fuse / Cut / Common / XOR on the branches of the SDF part, in
selection order. The panel is tools/boolean_task_panel.py; the
graph work is core/graph/boolean_access.py.
"""

import FreeCAD
import FreeCADGui
from freecad.fields.core import fld_logger
from freecad.fields.tools.boolean_task_panel import BooleanTaskPanel
from freecad.fields.ui_helpers import (
    QT_TRANSLATE_NOOP, finish_open_panel, rich_tooltip, show_reason, show_task_panel)


class CommandFldBoolean:
    _ICONS = {
        "Fuse":          "Fields_Fuse",
        "Cut":     "Fields_Cut",
        "Common": "Fields_Common",
        "XOR":          "Fields_XOR",
    }
    _MENU_TEXTS = {
        "Fuse":   QT_TRANSLATE_NOOP("Fields", "Fuse"),
        "Cut":    QT_TRANSLATE_NOOP("Fields", "Cut"),
        "Common": QT_TRANSLATE_NOOP("Fields", "Common"),
        "XOR":    QT_TRANSLATE_NOOP("Fields", "XOR"),
    }
    _TOOLTIPS = {
        "Fuse":        QT_TRANSLATE_NOOP("Fields", "Joins two shapes into one.\nSelect the two shapes in the 3D view.\nOr select two or more objects to join them into a new object; they are kept, hidden, inside it.\nSelect one shape of a Fuse to edit it."),
        "Cut":     QT_TRANSLATE_NOOP("Fields", "Cuts the second selected shape out of the first.\nSelect the shape to keep, then the cutter.\nOr select two or more objects: the last one cuts all the others and is hidden.\nEach object stays its own; Edit Cutter changes the cut live.\nSelect one shape of a Cut to edit it."),
        "Common": QT_TRANSLATE_NOOP("Fields", "Keeps only the volume two shapes share.\nSelect the two shapes in the 3D view.\nOr select two or more objects: each keeps only what it shares with the last one, which is hidden.\nEach object stays its own; Edit Cutter changes it live.\nSelect one shape of a Common to edit it."),
        "XOR":          QT_TRANSLATE_NOOP("Fields", "Keeps what is in one shape or the other, but not where they overlap.\nSelect the two shapes in the 3D view.\nOr select two or more objects to combine them into a new object; they are kept, hidden, inside it.\nThe edges are always sharp.\nSelect one shape of an XOR to edit it."),
    }

    def __init__(self, operation="Fuse"):
        self.operation = operation

    def GetResources(self):
        return {
            'Pixmap':  self._ICONS.get(self.operation, 'Part_Booleans.svg'),
            'MenuText': self._MENU_TEXTS[self.operation],
            'ToolTip':  rich_tooltip("Fields", self._TOOLTIPS[self.operation]),
        }

    def IsActive(self):
        return FreeCAD.activeDocument() is not None

    def Activated(self):
        from freecad.fields.core.graph.boolean_access import branch_boolean
        from freecad.fields.core.input.fld_tool_manager import (
            selected_node_parts, selected_parts, selected_sdf_nodes)
        by_shape = selected_node_parts()
        if len(by_shape) >= 2:
            self._combine_parts_interactive(by_shape)
            return
        hit = selected_sdf_nodes()
        ids = hit[1] if hit else []
        if not ids:
            whole = selected_parts()
            if len(whole) >= 2:
                self._combine_parts_interactive(whole)
                return
        if len(ids) == 1:
            node_id = branch_boolean(hit[0], ids[0], self.operation)
            if node_id is not None:
                self._edit_boolean(hit[0], node_id, ids[0])
                return
        if len(ids) != 2:
            self._refuse_selection()
            return
        self._combine_interactive(hit[0], ids[0], ids[1])

    def _refuse_selection(self):
        """Log the one "select two shapes..." error and show it at the cursor: the
        selection can't be combined or edited."""
        msg = ("Select two shapes in the 3D view, two or more objects in the tree, "
               f"or one shape of a {self.operation} to edit it.")
        fld_logger.error(f"Fld_{self.operation}: {msg[0].lower()}{msg[1:]}")
        if FreeCAD.GuiUp:
            show_reason(msg)

    def _combine_interactive(self, sdf, a_id, b_id):
        """Combine branch `a_id` with branch `b_id` of `sdf`, then show the live-preview panel;
        when both branches already feed one Boolean, that Boolean takes the operation and A's
        place instead (recombine_branches). No document object is made (_open_combine)."""
        from freecad.fields.core.graph.boolean_access import combine_branches, recombine_branches

        def run():
            bid = recombine_branches(sdf, a_id, b_id, self.operation)
            if bid is None:
                bid = combine_branches(sdf, a_id, b_id, self.operation)
            return sdf, bid
        self._open_combine(sdf.Document, run, a_id)

    def _combine_parts_interactive(self, parts):
        """Two or more whole parts, in selection order. Fuse and XOR make a new part of them all
        (part_combine.fuse_parts) and shows the live-preview panel on its last Boolean
        (_open_combine); Cancel removes the new part and puts the parts back. Cut and Common
        cut every part but the last with the last, live (_cut_live)."""
        if self.operation not in ("Fuse", "XOR"):
            self._cut_live(parts)
            return
        from freecad.fields import api
        from freecad.fields.core.graph.part_combine import subgraphs_folder
        doc = parts[0].Document

        def run():
            out = api.fuse_parts(parts, op=self.operation, doc=doc, recompute=False)
            FreeCADGui.Selection.clearSelection()
            _collapse_in_tree(doc, subgraphs_folder(doc))
            return out
        self._open_combine(doc, run, None)

    def _cut_live(self, parts):
        """Cut (or intersect) every part of `parts` but the last with the last, the cutter
        (part_combine.cut_with_part), in one "Fields <Op>" undo step; the cutter is hidden and
        the selection cleared. Fields_EditCutter edits the cutter afterwards. When the cutter
        already cuts them all this way, that session opens instead. A refusal (ValueError) or
        failure aborts and logs."""
        from freecad.fields import api
        from freecad.fields.core.render.field_publish import one_scene_update
        if not finish_open_panel():
            return
        doc = parts[0].Document
        before = [p.FieldGraphJson for p in parts]
        doc.openTransaction(f"Fields {self.operation}")
        try:
            with one_scene_update():
                done = api.cut_with_part(parts[:-1], parts[-1], op=self.operation, doc=doc, recompute=False)
                doc.recompute()
        except ValueError as e:
            doc.abortTransaction()
            fld_logger.error(f"Fld_{self.operation}: {e}")
            return
        except Exception as e:
            doc.abortTransaction()
            fld_logger.error(f"Fld_{self.operation} failed: {e}")
            return
        doc.commitTransaction()
        FreeCADGui.Selection.clearSelection()
        if [p.FieldGraphJson for p in parts] == before:
            from freecad.fields.tools import edit_tool
            target, bids = done[0]
            fld_logger.info(f"{target.Label} is already cut by {parts[-1].Label}: editing that cut.")
            edit_tool.activate(parts[-1], cut=(target, bids[0]))

    def _open_combine(self, doc, combine, select_node):
        """Run `combine` (-> (part, Boolean id)) in a new "Fields <Op>" transaction, recompute, and
        show the live-preview panel on that Boolean; OK selects `select_node` (the Boolean itself
        when None). One transaction covers the combine and the panel: Cancel aborts it; OK
        commits one undo step. A refusal (ValueError) or failure aborts it and logs."""
        if not finish_open_panel():
            return
        doc.openTransaction(f"Fields {self.operation}")
        try:
            sdf, bid = combine()
            doc.recompute()
            panel = BooleanTaskPanel(self.operation, sdf, bid,
                                     select_node if select_node is not None else bid)
            if not show_task_panel(panel, FreeCADGui.getDocument(doc.Name)):
                fld_logger.info(f"Fld_{self.operation}: task dialog could not be shown.")
                doc.abortTransaction()
                doc.recompute()
        except ValueError as e:
            doc.abortTransaction()
            fld_logger.error(f"Fld_{self.operation}: {e}")
        except Exception as e:
            doc.abortTransaction()
            fld_logger.error(f"Fld_{self.operation} failed: {e}")

    def _edit_boolean(self, sdf, node_id, select_node):
        """Reopen the panel on Boolean node `node_id` of `sdf`, inside a new transaction."""
        if not finish_open_panel():
            return
        doc = sdf.Document
        doc.openTransaction(f"Edit {self.operation}")
        try:
            panel = BooleanTaskPanel(self.operation, sdf, node_id, select_node)
            if not show_task_panel(panel, FreeCADGui.getDocument(doc.Name)):
                fld_logger.info(f"Fld_{self.operation}: task dialog could not be shown.")
                doc.abortTransaction()
        except Exception as e:
            doc.abortTransaction()
            fld_logger.error(f"Fld_{self.operation} edit failed: {e}")


def _cutter_and_cut(part):
    """(cutter, target, Boolean id) for Edit Cutter from the part selected whole: its first
    live cutter (part_combine.cutters_of) and that cutter's first cut in `part`; or, when
    `part` is itself a live cutter, it and its first cut anywhere. None when neither."""
    from freecad.fields.core.graph.part_combine import cutters_of, live_cuts
    doc = part.Document
    for cutter in cutters_of(part):
        for target, bid in live_cuts(doc, cutter.Name):
            if target is part:
                return cutter, target, bid
    cuts = live_cuts(doc, part.Name)
    return (part, cuts[0][0], cuts[0][1]) if cuts else None


class CommandFldEditCutter:
    """Select a part's live cutter and draw it as a hatched ghost while it is edited."""

    _TIP = QT_TRANSLATE_NOOP(
        "Fields",
        "Edits the hidden cutter of a Cut or Common.\n"
        "Select an object it cuts, or the cutter.\n"
        "Opens its node graph; the cutter is hatched, selected and has the move gizmo.\n"
        "Drag it or edit the graph: every object it cuts updates live.\n"
        "Double-clicking the cutter, or a hole's face, does the same.")

    def GetResources(self):
        return {"Pixmap": "Fields_EditCutter",
                "MenuText": QT_TRANSLATE_NOOP("Fields", "Edit Cutter"),
                "ToolTip": rich_tooltip("Fields", self._TIP)}

    def IsActive(self):
        from freecad.fields.core.input.fld_tool_manager import selected_parts
        whole = selected_parts() if FreeCAD.activeDocument() is not None else []
        return len(whole) == 1 and _cutter_and_cut(whole[0]) is not None

    def Activated(self):
        """Open the Edit Cutter session (tools/cutter_session_tool.py) on the cutter and its cut:
        the same session a double-click on the cutter or a hole face opens."""
        from freecad.fields.core.input.fld_tool_manager import selected_parts
        from freecad.fields.tools import edit_tool
        whole = selected_parts()
        found = _cutter_and_cut(whole[0]) if len(whole) == 1 else None
        if found is None:
            fld_logger.error("Fields_EditCutter: select one part that a cutter cuts, or the cutter.")
            return
        if not finish_open_panel():
            return
        cutter, target, bid = found
        edit_tool.activate(cutter, cut=(target, bid))


def _collapse_in_tree(doc, obj):
    """Collapse `obj`'s item in the tree (the Subgraphs folder starts collapsed).
    Gui.Document.toggleTreeItem(obj, 1) collapses. No object, or no GUI document: nothing."""
    if obj is None:
        return
    gdoc = FreeCADGui.getDocument(doc.Name)
    if gdoc is not None:
        gdoc.toggleTreeItem(obj, 1)


# ──────────────────────────────────────────────────────────────────────────────
# Register commands
# ──────────────────────────────────────────────────────────────────────────────


FreeCADGui.addCommand('Fields_Fuse',          CommandFldBoolean("Fuse"))
FreeCADGui.addCommand('Fields_Cut',     CommandFldBoolean("Cut"))
FreeCADGui.addCommand('Fields_Common', CommandFldBoolean("Common"))
FreeCADGui.addCommand('Fields_XOR',          CommandFldBoolean("XOR"))
FreeCADGui.addCommand('Fields_EditCutter',   CommandFldEditCutter())
