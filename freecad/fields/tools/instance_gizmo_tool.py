# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""tools/instance_gizmo_tool.py

Edit on an instance: the universal gizmo moves and rotates one
`part_instance` node in its instancing part's frame. The node's `placement` param is the one
thing written; the instanced part's own Placement is never touched.
"""
import json

import FreeCAD
import FreeCADGui
from pivy import coin

from freecad.fields.core import fld_logger
from freecad.fields.core.input.gizmo.models import Kind, handle_set
from freecad.fields.core.input.gizmo.transform import delta_rotation
from freecad.fields.tools.fld_base import FldBase
from freecad.fields.tools.selection_gizmo import SelectionGizmoMixin, SelectionGizmoTarget
from freecad.fields.ui_helpers import show_task_panel


class InstanceGizmoTarget(SelectionGizmoTarget):
    """The universal gizmo's target for one instance: arrows and plane squares move
    it, rings turn it about its shape's origin (part_combine.instance_pivot); no scale (placing a part doesn't scale it). Every apply
    is a total from the snapshot, written as the node's `placement` param."""

    LOCAL = handle_set(move="xyz", planes=("xy", "xz", "yz"), rotate="xyz",
                       free_move=True)
    WORLD = LOCAL

    def live(self):
        return self.tool._frame() is not None

    def rotation(self):
        f = self.tool._frame()
        return FreeCAD.Rotation(f.Rotation) if f is not None else FreeCAD.Rotation()

    def pivot(self, centre):
        p = self.tool._pivot()
        return FreeCAD.Vector(p) if p is not None else centre

    def offered(self):
        return self.WORLD if self.tool._gizmo_space == "world" else self.LOCAL

    def geometry(self):
        return {"placement": FreeCAD.Placement(self.tool._frame()),
                "pivot": FreeCAD.Vector(self.tool._pivot())}

    def gizmo_apply(self, snap, delta):
        pl0 = snap["placement"]
        pl = FreeCAD.Placement(pl0)
        if delta.handle.kind is Kind.ROTATE:
            turn = delta_rotation(delta)
            pl.Rotation = turn.multiply(pl0.Rotation)
            pl.Base = snap["pivot"] + turn.multVec(pl0.Base - snap["pivot"])
        else:
            pl.move(delta.translation)
        self.tool._write(pl)

    def gizmo_restore(self, snap):
        self.tool._write(FreeCAD.Placement(snap["placement"]))

    def gizmo_commit(self):
        self.tool._changed()


class InstanceTaskPanel:
    """Task panel of the instance gizmo: Enter finishes, Esc cancels."""

    def __init__(self, tool, part_label):
        self.tool = tool
        from PySide import QtWidgets
        self.form = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(self.form)
        layout.addWidget(QtWidgets.QLabel(
            f"Moving an instance of {part_label}.\n\n"
            "Drag the gizmo. Enter to finish, Esc to cancel."))

    def accept(self):
        self.tool.finish()
        return True

    def reject(self):
        self.tool.cancel()
        return True


class InstanceGizmoTool(SelectionGizmoMixin, FldBase):
    """Moves and rotates one instance of a part with the universal gizmo."""

    GIZMO_TARGET = InstanceGizmoTarget
    MULTI_SELECT = False

    _sdf = None
    _node_id = None
    _root = None

    def get_command_id(self):
        return "Fields_EditObject"

    def get_handled_types(self):
        return []

    # --- lifecycle ------------------------------------------------------------------

    def edit_node(self, sdf, node_id):
        """Open the gizmo on instance `node_id` of part `sdf`; refuse when it has no frame."""
        from freecad.fields.core.graph.part_combine import _instance_node, instance_frame
        if instance_frame(sdf, node_id) is None:
            fld_logger.warn(f"InstanceGizmoTool: {getattr(sdf, 'Label', sdf)!r} has no "
                            f"instance {node_id!r}")
            return
        self._sdf, self._node_id = sdf, node_id
        self.doc = sdf.Document
        node = _instance_node(json.loads(sdf.FieldGraphJson or "{}"), node_id)
        params = node.get("params") or {}
        self._mark_undo_base(sdf.Document)    # Cancel undoes back to here
        target = sdf.Document.getObject(params.get("part") or "")
        label = getattr(target, "Label", None) or node_id
        self._is_editing = True
        self.task_panel = self._make_panel(label)
        gui_doc = FreeCADGui.getDocument(sdf.Document.Name)
        if not show_task_panel(self.task_panel, gui_doc):
            self.task_panel = None
            self.terminate()
            return
        self._dialog_open = True
        self._root = coin.SoSeparator()
        sg = self.view.getSceneGraph() if self.view else None
        if sg is not None:
            sg.addChild(self._root)
        self._init_gizmo()

    def _make_panel(self, label):
        """The task panel for the instance of part `label`; a subclass swaps it."""
        return InstanceTaskPanel(self, label)

    def _gizmo_root(self):
        return self._root

    def _frame(self):
        """The instance's world placement while editing, else None."""
        if self._sdf is None or getattr(self, "_terminated", False):
            return None
        from freecad.fields.core.graph.sdf_parts import still_in_document
        from freecad.fields.core.graph.part_combine import instance_frame
        if not still_in_document(self._sdf):
            return None
        return instance_frame(self._sdf, self._node_id)

    def _pivot(self):
        """The world origin of the instance's shape while editing, else None."""
        if self._frame() is None:
            return None
        from freecad.fields.core.graph.part_combine import instance_pivot
        return instance_pivot(self._sdf, self._node_id)

    def _write(self, pl):
        """Write world placement `pl` as the instance's param, then recompute and redraw."""
        from freecad.fields.core.graph.part_combine import set_instance_placement
        from freecad.fields.core.render.field_publish import one_scene_update
        with one_scene_update():        # moving a cutter's part publishes that part by itself
            set_instance_placement(self._sdf, self._node_id, pl)
            self._sdf.Document.recompute([self._sdf])
        self._update_gizmo()

    def _changed(self):
        from freecad.fields.core.render.field_publish import one_scene_update
        with one_scene_update():
            self._sdf.Document.recompute([self._sdf])
        self._update_gizmo()

    def _gizmo_editable(self):
        return self._frame() is not None

    def _gizmo_unselected_centre(self):
        return self._pivot()

    def _point_world(self, key):
        return None

    def _reload_after_undo(self):
        if self._frame() is None:
            self.terminate()
            return
        self._update_gizmo()

    def finish(self):
        """Keep the placement as it is, then end."""
        if getattr(self, "_terminated", False):
            return
        self._dispose_gizmo(commit=True)
        self.terminate()

    def cancel(self):
        """Undo this session's moves back to the base `edit_node` marked, then end."""
        if getattr(self, "_terminated", False):
            return
        self._dispose_gizmo()    # a drag in progress is restored first
        self._undo_to_base(getattr(self._sdf, "Document", None))
        self.terminate()

    def _do_terminate(self):
        self._stop_drag_timer()
        self._dispose_gizmo()
        if self._root is not None:
            try:
                sg = self.view.getSceneGraph() if self.view else None
                if sg is not None:
                    sg.removeChild(self._root)
            except Exception as e:
                fld_logger.debug(f"InstanceGizmoTool._do_terminate: Failed to remove root: {e}")
            self._root = None
        super()._do_terminate()
