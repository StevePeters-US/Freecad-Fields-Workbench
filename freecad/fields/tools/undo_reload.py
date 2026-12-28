# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""`UndoReloadMixin`: a tool reloads from the document when an undo or redo lands.

The tool that wants the reload installs the observer (`_install_undo_observer`, called by
`GizmoDriverMixin._init_gizmo` for the gizmo tools and by `SdfFaceEditTool.edit_node`) and
removes it when it ends (`_remove_undo_observer`, called by `_dispose_gizmo` and
`SdfFaceEditTool._do_terminate`). The observer posts `_after_undo` on the next event-loop turn.
"""
from PySide import QtCore

from freecad.fields.core import fld_logger


class _UndoObserver:
    """Document observer: posts the tool's `_after_undo` when its document undoes or redoes."""

    def __init__(self, tool):
        self._tool = tool

    def _on_step(self, doc):
        if doc is getattr(self._tool, "doc", None):
            QtCore.QTimer.singleShot(0, self._tool._after_undo)

    def slotUndoDocument(self, doc):
        self._on_step(doc)

    def slotRedoDocument(self, doc):
        self._on_step(doc)


class UndoReloadMixin:
    """An undo observer for a tool, and the `_after_undo` -> `_reload_after_undo` hook it
    drives. The tool installs and removes the observer; see the module docstring."""

    _undo_observer = None

    def _install_undo_observer(self):
        """Add the document observer; a second call while one is installed adds nothing."""
        if self._undo_observer is not None:
            return
        import FreeCAD
        if hasattr(FreeCAD, "addDocumentObserver"):
            obs = _UndoObserver(self)
            self._undo_observer = obs
            FreeCAD.addDocumentObserver(obs)

    def _remove_undo_observer(self):
        """Remove the document observer if one is installed."""
        if self._undo_observer is None:
            return
        try:
            import FreeCAD
            if hasattr(FreeCAD, "removeDocumentObserver"):
                FreeCAD.removeDocumentObserver(self._undo_observer)
        except Exception as e:
            fld_logger.debug(f"UndoReloadMixin._remove_undo_observer: {e}")
        self._undo_observer = None

    def _reload_after_undo(self):
        """Hook called by `_after_undo` to sync tool selection/nodes with document."""
        pass

    def _after_undo(self):
        if getattr(self, "_terminated", False):
            return
        self._reload_after_undo()
