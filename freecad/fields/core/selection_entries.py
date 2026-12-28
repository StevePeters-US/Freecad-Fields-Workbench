# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/selection_entries.py

The one way Fields reads FreeCAD's selection with its sub-elements (node ids).
"""

#: `Gui::ResolveMode::NewStyleElement`. The default mode (1) silently drops a node id such as
#: `extrude_1` or `noise_2d_1`, and mode 0 names the enclosing App::Part instead of the SDF
#: part (measured on 26.3).
_RESOLVE_NEW_STYLE = 2


def selection_entries(doc_name=""):
    """FreeCAD's selection entries (`Object`, `ObjectName`, `DocumentName`) of document
    `doc_name`, or of the active one. Read their sub-elements with `sub_names`."""
    import FreeCADGui
    return FreeCADGui.Selection.getSelectionEx(doc_name, _RESOLVE_NEW_STYLE)


def sub_names(entry):
    """The non-empty sub-element names of a selection entry, in the order they were added:
    node ids of an SDF part, `Face1` and the like of any other object (this mode reports a
    face of a Part boolean as `;Face1;:M;CUT;:Hc81:7,F.Face1`)."""
    names = getattr(entry, "SubElementNames", None) or ()
    return [s.rpartition(".")[2] if s.startswith(";") else s for s in names if s]
