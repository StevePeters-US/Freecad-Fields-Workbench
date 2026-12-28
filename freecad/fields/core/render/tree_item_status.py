# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/render/tree_item_status.py

Qt tree-widget error coloring, pulled out of the volume bake's failure
path because it is pure GUI bookkeeping unrelated to GL/volume state.
"""
from freecad.fields.core import fld_logger

#: (document name, object name) -> the colours the object had before it was marked.
_saved = {}

#: (document name, object name) -> the branch labels of the part that are failing now.
_failing = {}

_VIEW_COLOURS = ("TextColor", "TreeTextColor")


def _mark_tree_item_failed(label, failed=True):
    """Record whether branch `label` is failing and colour its part's tree row.

    The row is red while any branch of the part is failing; `failed=False` (the branch
    recovered, or was removed) gives the row its own colour back once none is.

    Only rows showing the object's Label under its own document are touched. The
    tree gives Python nothing but the text, so when two objects of the document
    share that Label, or two open documents share theirs, no row is coloured.
    """
    if not label:
        return
    try:
        import FreeCAD
        from freecad.fields.core.render.render_label import object_label
        parts = object_label(label).split(".", 1)
        if len(parts) == 2:
            doc_name, name = parts
        else:
            active = getattr(FreeCAD, "ActiveDocument", None)
            doc_name, name = (active.Name if active else ""), label
        key = (doc_name, name)
        if failed:
            _failing.setdefault(key, set()).add(label)
        else:
            labels = _failing.get(key)
            if labels is None:
                return
            labels.discard(label)
            if labels:
                return
            del _failing[key]
        # Popped before the object is looked up: a closed document leaves nothing behind.
        saved = None if failed else _saved.pop(key, {})
        doc = FreeCAD.getDocument(doc_name) if doc_name else None
        obj = doc.getObject(name) if doc else None
        if obj is None:
            return
        if failed:
            saved = _saved.setdefault(key, {})

        view = getattr(obj, "ViewObject", None)
        if view:
            for attr in _VIEW_COLOURS:
                if not hasattr(view, attr):
                    continue
                if failed:
                    saved.setdefault(attr, getattr(view, attr))
                    setattr(view, attr, (1.0, 0.2, 0.2))
                elif attr in saved:
                    setattr(view, attr, saved[attr])

        _colour_rows(FreeCAD, doc, obj, failed, saved)
    except Exception as e:
        fld_logger.render_debug(f"tree_item_status: _mark_tree_item_failed for {label} failed: {e}")


def _colour_rows(FreeCAD, doc, obj, failed, saved):
    """Colour or restore `obj`'s tree rows; `saved["row"]` is their own foreground."""
    import FreeCADGui
    from PySide import QtGui, QtCore, QtWidgets
    mw = FreeCADGui.getMainWindow() if hasattr(FreeCADGui, "getMainWindow") else None
    if not mw:
        return
    if (sum(o.Label == obj.Label for o in doc.Objects) > 1
            or sum(d.Label == doc.Label for d in FreeCAD.listDocuments().values()) > 1):
        fld_logger.render_debug(
            f"tree_item_status: {doc.Name}.{obj.Name}: the tree row is ambiguous by Label")
        return

    role = QtCore.Qt.ForegroundRole
    # Every ancestor row is held until the end: when PySide drops a parent row's wrapper it
    # invalidates the wrappers of the rows below it ("Internal C++ object already deleted").
    held = []
    # Every tree is looked in: the status bar's notification list is one too, and may come first.
    for item in [i for tree in mw.findChildren(QtWidgets.QTreeWidget)
                 for i in tree.findItems(obj.Label, QtCore.Qt.MatchExactly | QtCore.Qt.MatchRecursive)]:
        above = _ancestors(item)
        held.append(above)
        # The document row is one of the two outermost: it sits under the "Application" root,
        # or is itself the top.
        if doc.Label not in [row.text(0) for row in above[-2:]]:
            continue
        if failed:
            saved.setdefault("row", item.data(0, role))
            item.setForeground(0, QtGui.QBrush(QtGui.QColor(255, 50, 50)))
        elif "row" in saved:
            item.setData(0, role, saved["row"])


def _ancestors(item):
    """The rows above `item`, nearest first."""
    above = []
    parent = item.parent()
    while parent:
        above.append(parent)
        parent = parent.parent()
    return above
