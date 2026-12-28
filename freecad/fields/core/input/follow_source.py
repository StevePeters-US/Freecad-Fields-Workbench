# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""The RMB "Follow Source" action on an imported branch."""
import FreeCADGui

from freecad.fields.core import fld_logger


def toggle_follow_source(sdf, import_id, follow):
    """The RMB "Follow Source" item: switch imported branch `import_id` of `sdf` to follow its
    source (True) or to a fresh snapshot (False), as one undo step. Turning it on when the
    snapshot was edited since it was baked asks first, because following replaces those
    nodes; a No changes nothing. Returns whether the branch changed."""
    from freecad.fields.core.graph.import_access import is_edited, set_follow
    if follow and is_edited(sdf, import_id) and not _confirm_replace_edits():
        return False
    doc = sdf.Document
    from freecad.fields.core.graph.modifier_access import doc_step
    with doc_step(doc, "Follow Source" if follow else "Snapshot Source") as step:
        try:
            changed = set_follow(sdf, import_id, follow)
        except ValueError as e:
            fld_logger.error(f"Follow Source: {e}")
            step.cancel()
            return False
        if not changed:
            step.cancel()
            return False
    FreeCADGui.Selection.clearSelection()   # the selected node may be one that went
    doc.recompute([sdf])
    return True


def _confirm_replace_edits():
    """Ask whether following the source may replace an edited snapshot. True on Yes."""
    from freecad.fields.ui_helpers import show_question_dialog
    return show_question_dialog(
        FreeCADGui.getMainWindow(), "Follow Source",
        "This shape's nodes were edited since it was imported. Following the source "
        "replaces them with the live shape. Continue?")
