# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import contextlib

import FreeCAD
import FreeCADGui
from PySide import QtCore
import numpy as np

from freecad.fields.tools.fld_sdf_tool_base import FldSdfToolBase
from freecad.fields.tools.fld_base import DragTimerMixin, is_alive
from freecad.fields.tools.tool_mixins import HANDLE_TYPE_COLORS
from freecad.fields.core.input.input_manager import FldInputManager
from freecad.fields.core import fld_logger
from freecad.fields.core import fld_perf
from freecad.fields.core.sdf.sdf.cage_limits import (
    CageBudgetError, CageTopologyError, check_face_budget, predict_subdivide_faces,
)
from freecad.fields.core.sdf.sdf.cage_deform import SdfCageDeformField, HandleType
from freecad.fields.core.sdf.sdf import cage_edit
from freecad.fields.core.input.fld_menu_tree import MenuItem, SEPARATOR
from freecad.fields.core.input.gizmo.models import HandleId, Kind, AXES, Phase
from freecad.fields.core.graph.modifier_access import doc_step
from freecad.fields.core.graph.cage_access import (
    cage_params_from_field, deform_params_from_field, write_cage_deform, deform_node,
    node_cage, node_cage_world_field, params_to_local,
)
from freecad.fields.tools.cage_task_panel import CageTaskPanel, MESH_OPERATIONS
from freecad.fields.tools.cage_net_overlay import CageNetOverlay
from freecad.fields.ui_helpers import show_task_panel
from freecad.fields.tools.cage_rebuild import build_replacement_field
from freecad.fields.tools.cage_gizmo import CageGizmoMixin
from freecad.fields.tools.cage_extrude_session import CageExtrudeSession
from freecad.fields.tools.cage_picking import (
    pick_handle, pick_hover_edge_handle, pick_hover_vertex, closest_face, edge_param_at_ray,
)
from freecad.fields.tools.selection_gizmo import translate


#: The params the node's frame maps, so the only ones the trip to world and back can round.
_FRAMED_PARAMS = ("vertices", "handles", "rest_vertices", "rest_handles", "displacements")


def _keep_unmoved(params, node):
    """`params` with every point array that only differs from `node`'s by rounding (the trip
    to world and back through the node's frame) taken from the node, so writing an unedited
    field changes nothing and records no undo step."""
    current = (node or {}).get("params", {})
    out = dict(params)
    for key in _FRAMED_PARAMS:
        if key not in params or key not in current:
            continue
        new = np.asarray(params[key], dtype=np.float64)
        old = np.asarray(current[key], dtype=np.float64)
        if new.shape == old.shape and np.allclose(new, old, rtol=0.0, atol=1e-9):
            out[key] = current[key]
    return out


class CageEditTool(CageGizmoMixin, FldSdfToolBase, DragTimerMixin):
    """Interactive edit tool for deform cage control nets (vertices and handles)."""

    def get_command_id(self):
        """Return FreeCAD command identifier string."""
        return "Fields_EditObject"

    def get_handled_types(self):
        """Return handled document object types."""
        return []

    def update_preview(self):
        """Update live preview during tool active state."""
        pass

    def _do_full_preview_update(self, field=None):
        """Called on drag release by DragTimerMixin to commit final high-res state."""
        self._commit_changes(final=True)

    def __init__(self):
        """Initialize CageEditTool and Coin3D scene graph nodes."""
        super().__init__()
        self._target_obj = None
        self._is_editing = False
        self._last_clicked_vertex = None
        self._last_clicked_edge = None
        self._last_clicked_face = None
        self._handle_clicked = False
        self._cancelled = False
        self._dialog_open = False
        self._n_verts = 0
        self.points = []
        self._overlay = CageNetOverlay(self.view, self._point_color)

        self._pressed_point = None
        self._dragging_idx = None
        self._selection = []   # ordered control-point indices; last is the anchor
        self._session_open = False   # set by the first edit_object; a re-entry keeps the undo base
        self._extrude = CageExtrudeSession(self)
        self._node_id = None   # the Cage or deform node of the SDF part being edited
        self._node_kind = None # "cage", "deform", or None
        self._node_field = None   # that node's field while _node_id is set
        self._frame = None   # TransformValue a deform node's params are in (param_transform); None = identity
        self._select_node = None   # the branch's node, selected again on OK

    def _target_is_cage_field(self):
        """True when the target's field owns cage arrays we may mutate in place."""
        field = self._live_field()
        return field is not None and hasattr(field, "move_vertex")

    def _live_field(self):
        """The cage field this session edits: the node's own field, held in `_node_field`."""
        return self._node_field

    def _set_live_field(self, field):
        """Make `field` the edited cage field (`_node_field`)."""
        self._node_field = field

    def _show(self, field):
        """Draw `field` as the cage's current shape, writing nothing: the branch holding the
        node is previewed with `field` as that node's output (FldSdfGraphProxy.preview_branch)."""
        obj = self._target_obj
        if obj is None or field is None:
            return
        if self._frame is not None:
            # The tool's field is a world field; the branch takes the node's output in the branch's
            # frame (the part's for a Cage head; the carry then moves a deform's).
            from freecad.fields.core.sdf.sdf.transform import SdfTransformField
            field = SdfTransformField(field, self._frame.affine.inverse())
        obj.Proxy.preview_branch(obj, self._node_id, field)

    def _write_node(self, field, detach=False):
        """Write `field` into the node it is the field of: the deform node, or a Cage node.
        Returns whether it assigned FieldGraphJson; False when the target is neither."""
        obj = self._target_obj
        if self._node_kind == "cage":
            from freecad.fields.core.graph.cage_access import write_node_cage
            params = params_to_local(cage_params_from_field(field), self._frame)
            return write_node_cage(obj, self._node_id, detach_curves=detach,
                                   **_keep_unmoved(params, node_cage(obj, self._node_id)))
        if self._node_kind == "deform":
            params = deform_params_from_field(field, self._frame)
            return write_cage_deform(obj, node_id=self._node_id,
                                     **_keep_unmoved(params, deform_node(obj, self._node_id)))
        return False

    def edit_object(self, obj, node_id=None, select_node=None, undo_base=None):
        """Attach CageEditTool to target document object and build visual handles.

        `node_id`: the `cage_deform` or `cage` node of an SDF part to edit; required in
        practice (a missing or other node ends the tool). `select_node`: selected again on OK;
        None keeps the one already set (a re-entry after a topology rebuild).
        `undo_base`: the undo-list length a launching command read before its own step (Cage
        from Surfaces), so Cancel removes that step too. Used on the first entry only: the
        re-entries after a topology rebuild and after an undo keep the session's base."""
        super().edit_object(obj)
        self._target_obj = obj
        self._is_editing = True
        self._node_id = node_id
        if select_node is not None:
            self._select_node = select_node
        from freecad.fields.core.graph.cage_access import node_cage, deform_node, deform_node_field
        if node_id is not None and node_cage(obj, node_id) is not None:
            self._node_kind = "cage"
            from freecad.fields.core.graph.cage_access import deform_frame
            self._frame = deform_frame(obj, node_id)
            self._node_field = node_cage_world_field(obj, node_id, self._frame)
        elif node_id is not None and deform_node(obj, node_id) is not None:
            self._node_kind = "deform"
            # Taken on every open, and so again by _reload_after_undo (an undone move changes it).
            from freecad.fields.core.graph.cage_access import deform_frame
            self._frame = deform_frame(obj, node_id)
            self._node_field = deform_node_field(obj, node_id)
        else:
            fld_logger.error(f"CageEditTool: {getattr(obj, 'Label', '?')} has no Cage or "
                             f"deform cage node {node_id!r}")
            self._is_editing = False
            self.terminate()
            return

        # Session undo: Cancel undoes back to this base (first entry only).
        if not self._session_open:
            self._session_open = True
            if undo_base is not None:
                self._undo_base = undo_base
            else:
                self._mark_undo_base(obj.Document)

        net = self._live_field()
        if net is None or not hasattr(net, "vertices") or not hasattr(net, "_edges"):
            fld_logger.error("CageEditTool: target object has no cage net")
            self.terminate()
            return
        n_handles = 2 * len(net._edges)

        # A graph cage object has no properties of its own: the field carries the handle types.
        h_types = list(net._handle_types)

        field = self._live_field()
        if field and hasattr(field, "_handle_types"):
            field._handle_types = h_types
            field.geometry_version = getattr(field, "geometry_version", 0)

        local_pts = ([FreeCAD.Vector(p[0], p[1], p[2]) for p in net.vertices]
                     + [FreeCAD.Vector(p[0], p[1], p[2]) for p in net.handles])

        if len(local_pts) < n_handles + 3:
            fld_logger.error(f"CageEditTool: too few points on cage object: len(local_pts)={len(local_pts)}, n_handles={n_handles}")
            self.terminate()
            return

        self._n_verts = len(local_pts) - n_handles
        self.points = [FreeCAD.Vector(p.x, p.y, p.z) for p in local_pts]
        # A re-entry follows a topology rebuild or an undo: old indices name other points.
        self._selection = []
        self._last_clicked_vertex = None
        self._last_clicked_edge = None
        self._last_clicked_face = None

        # Draw handles
        r = self._compute_handle_radius()
        self._overlay.build(self.points, self._n_verts, r)
        self._update_lines()
        self._init_gizmo()
        self._refresh_panel()

    def set_xray(self, on):
        """Move the cage net between the always-on-top parent and the depth-tested one."""
        if self._overlay.set_xray(on):
            panel = getattr(self, "panel", None)
            if panel is not None and hasattr(panel, "sync_xray"):
                panel.sync_xray(on)

    def toggle_xray(self):
        """Flip the x-ray state of the cage overlay."""
        self.set_xray(not self._overlay.xray)

    @property
    def points_root(self):
        """The always-on-top overlay root."""
        return self._overlay.points_root

    def _update_point_colors(self, handle_types):
        """Update point and handle colors based on their current types."""
        self._overlay.update_point_colors(self.points, self._n_verts, handle_types)

    def _point_color(self, i):
        """Return the unselected display color for control point i."""
        if i < self._n_verts:
            return HANDLE_TYPE_COLORS["vertex"]
        hi = i - self._n_verts
        field = self._live_field()
        ht = field._handle_types[hi] if (field and hasattr(field, "_handle_types") and hi < len(field._handle_types)) else 1
        return HANDLE_TYPE_COLORS.get(ht, HANDLE_TYPE_COLORS["LINKED"])

    def _post_init(self):
        super()._post_init()
        if not getattr(self, "_terminated", False) and self._is_editing:
            self.panel = CageTaskPanel(self)
            gui_doc = FreeCADGui.getDocument(self.doc.Name)
            if not show_task_panel(self.panel, gui_doc):
                self.panel = None
                self.terminate()
                return
            self._dialog_open = True
            if self._target_obj:
                fld_logger.info(f"CageEditTool: editing {self._target_obj.Label}")

    def _report_refusal(self, message):
        """Surface a refused operation where the user is actually looking.

        fld_logger has no user-facing channel, so a warn-and-return refusal is
        indistinguishable from a dead button.
        """
        fld_logger.warn(f"CageEditTool: {message}")
        try:
            FreeCADGui.getMainWindow().statusBar().showMessage(message, 4000)
        except Exception as e:
            fld_logger.debug(f"CageEditTool: status bar unavailable: {e}",
                            category="tools")

    def on_button1_down(self, event_dict):
        """LMB. A live extrusion commits. Otherwise delegates to SelectionGizmoMixin."""
        if event_dict.get("Button") != QtCore.Qt.LeftButton:
            return False
        if self._extrude.active:
            self._end_extrusion_interaction(commit=True)
            return True
        return super().on_button1_down(event_dict)

    def on_button1_up(self, event_dict):
        """The gizmo's release (a drag ends and commits). Always consumed."""
        self._gizmo_release()
        return True

    def on_button1_double_click(self, event_dict):
        """Double-click on an edge selects its edge loop."""
        edge_idx = self._get_edge_under_mouse(event_dict)
        if edge_idx is None:
            return False

        field = self._live_field()
        topo = getattr(field, "topology", None) if field else None
        if not topo:
            return False

        try:
            loop_edges = topo.edge_loop(self._topology_edge(edge_idx)[0])
        except Exception as e:
            fld_logger.debug(f"CageEditTool: edge_loop failed on edge {edge_idx}: {e}")
            return False

        verts = []
        for ei in loop_edges:
            if ei < len(topo.edges):
                va, vb = topo.edges[ei]
                if va not in verts:
                    verts.append(va)
                if vb not in verts:
                    verts.append(vb)

        self._set_selection(verts)
        return True

    def on_mouse_move(self, event_dict):
        # Cage drag is handled by the timer, not on_mouse_move. Pass all moves
        # through so FreeCAD's navigation always has a current mouse position —
        # without this, orbit/pan jumps because FreeCAD's last known position
        # is stale from before the cage tool was opened.
        self.handle_move(event_dict)
        return False

    def on_button2_down(self, event_dict):
        # Explicit pass-through so middle mouse orbit/pan is never consumed.
        return False

    def on_context_menu(self, event_dict):
        # The RMB press opens the menu; what an RMB press did in this tool lives here.
        if self._extrude.active:
            # An RMB press during a face extrusion ends it without committing; no menu.
            self._end_extrusion_interaction(commit=False)
            return True

        self._context_menu_handle = None
        ctl = self.gizmo_controller
        if ctl is None or ctl.state.phase is Phase.IDLE:
            # (a non-idle transform: the menu that opens steps it back)
            ray_p, ray_d = FldInputManager.get_instance().get_ray(self.view, event_dict)
            if ray_p and ray_d:
                # Hit test handles only (index >= self._n_verts)
                best_idx = pick_handle(self, ray_p, ray_d, include_vertices=False)
                if best_idx is not None:
                    self._context_menu_handle = best_idx - self._n_verts
        try:
            return super().on_context_menu(event_dict)
        finally:
            self._context_menu_handle = None

    def _set_cage_handle_type(self, hi, new_type):
        obj = self._target_obj
        field = self._live_field()
        if not (obj and field is not None and self._target_is_cage_field()):
            return
        field._handle_types[hi] = new_type

        if new_type == HandleType.ALIGNED:
            ei = hi // 2
            owner_vi = field._edges[ei][0] if (hi % 2 == 0) else field._edges[ei][1]
            field.project_aligned_handles(owner_vi)

            # Sync positions
            all_verts = [FreeCAD.Vector(p[0], p[1], p[2]) for p in field.vertices]
            all_handles = [FreeCAD.Vector(p[0], p[1], p[2]) for p in field.handles]
            self.points = all_verts + all_handles
            for j, pt in enumerate(self.points):
                self._overlay.update_point(j, pt)

        # The net was mutated in place; the node is the only persisted
        # state a graph object has, so write it back.
        with doc_step(obj.Document, "Set Handle Type"):
            self._write_node(field, detach=True)

        self._update_point_colors(field._handle_types)
        self._update_lines()
        self._commit_changes()

    def get_context_menu(self, event_dict=None):
        if self._extrude.active:
            return [
                MenuItem("Commit Extrusion", action=lambda: self._end_extrusion_interaction(commit=True),
                         shortcut="Return", slot="right"),
                MenuItem("Cancel Extrusion", action=lambda: self._end_extrusion_interaction(commit=False),
                         shortcut="Esc", slot="left"),
            ]

        obj = self._target_obj
        field = self._live_field() if self._target_is_cage_field() else None

        items = []
        if getattr(self, "_context_menu_handle", None) is not None and field is not None:
            hi = self._context_menu_handle
            cur_type = field._handle_types[hi] if hi < len(field._handle_types) else None
            handle_type_children = [
                MenuItem("Linked", action=lambda h=hi: self._set_cage_handle_type(h, HandleType.LINKED), checked=(cur_type == HandleType.LINKED)),
                MenuItem("Free", action=lambda h=hi: self._set_cage_handle_type(h, HandleType.FREE), checked=(cur_type == HandleType.FREE)),
                MenuItem("Aligned", action=lambda h=hi: self._set_cage_handle_type(h, HandleType.ALIGNED), checked=(cur_type == HandleType.ALIGNED)),
            ]
            items.append(MenuItem("Handle Type", children=handle_type_children))

        if field is not None:
            ev = event_dict or {}
            items += [
                MenuItem(op.label, shortcut=op.shortcut,
                         action=lambda ev=ev, f=field, run=op.run: getattr(self, run)(ev, f))
                for op in MESH_OPERATIONS
            ]
        xray_checked = bool(getattr(getattr(self, "_overlay", None), "xray", False))
        items += [
            MenuItem("X-ray", action=self.toggle_xray, checked=xray_checked, shortcut="Alt+Z"),
        ]

        # The mesh operations share one Mesh entry, so the top level stays within the
        # pie's eight slots (the base tool's six entries + Mesh).
        base_items = super().get_context_menu(event_dict) if hasattr(super(), "get_context_menu") else []
        return [MenuItem("Mesh", children=items), SEPARATOR] + base_items

    def _drag_update(self):
        """The extrusion's drag while one is live, else the driver's (a gizmo drag)."""
        if self._extrude.active:
            self._extrude.update_drag()
            return
        super()._drag_update()


    def _sync_control_point_visuals(self):
        self._overlay.sync_visuals(self.points, self._selection)
        self._update_lines()

    def _commit_changes(self, final=False, force_high_res=False, detach=False):
        obj = self._target_obj
        field = self._live_field()
        if not obj or field is None:
            return

        if final:
            new_field = field.clone_bumped()
            self._set_live_field(new_field)

            # A graph cage object writes its node here, synchronously: gizmo_commit
            # runs inside the controller's "Transform" transaction, which commits
            # after this returns, so one drag is one undo step. The
            # recompute is what stays deferred.
            self._write_node(new_field, detach=detach)

            # Defer property/document writes to QTimer.singleShot per event-safety rules
            def deferred_write():
                if not is_alive(self._target_obj):
                    fld_logger.debug("CageEditTool: the object has gone; nothing to recompute")
                elif self._target_obj and not self._cancelled:
                    o = self._target_obj
                    o.touch()
                    o.Document.recompute([o])
            QtCore.QTimer.singleShot(0, deferred_write)
        else:
            new_field = field
            new_field.simplify = True
            self._set_live_field(new_field)

        self._show(new_field)

        if self.view:
            self.view.redraw()

    def cancel(self):
        """Cancel: undo this session's steps (drags, topology operations, and the cage's
        creation when Cage from Surfaces handed off) back to the base, then end the tool."""
        if getattr(self, "_terminated", False):
            return
        self._cancelled = True
        self._dispose_gizmo()    # a drag in progress is aborted first
        obj = self._target_obj
        doc = getattr(obj, "Document", None)
        self._undo_to_base(doc)
        from freecad.fields.core.graph.sdf_parts import still_in_document
        if obj is not None and still_in_document(obj):
            obj.Proxy.drop_preview(obj)
        if self.view:
            self.view.redraw()
        self.terminate()

    def _reload_after_undo(self):
        """Undo or redo rewrote the graph. On an SDF part the tool's field is its own copy
        of the deform/cage node's, so take it back from the node and rebuild the net and handles
        (the edit_object re-entry a topology rebuild uses); a node the undo removed
        ends the tool, writing nothing. Then the selection's check."""
        if self._is_editing:
            obj = self._target_obj
            node_gone = True
            if obj is not None and getattr(obj, "Document", None):
                if self._node_kind == "cage":
                    from freecad.fields.core.graph.cage_access import node_cage
                    node_gone = node_cage(obj, self._node_id) is None
                else:
                    node_gone = deform_node(obj, self._node_id) is None
            if node_gone:
                self._is_editing = False
                self.terminate()
                return
            kept = list(self._selection)
            self.edit_object(obj, node_id=self._node_id)
            self._selection = kept     # super() below drops keys the undo removed
        super()._reload_after_undo()

    def finish(self):
        self._dispose_gizmo(commit=True)
        # Every edit already wrote the node in its own step; this writes only what is still
        # unwritten, and records no step when that is nothing.
        with doc_step(getattr(self._target_obj, "Document", None), "Edit Cage"):
            self._commit_changes(final=True, force_high_res=True)
        self._is_editing = False
        obj, node =self._target_obj, self._select_node
        self.terminate()
        if obj is not None and node:
            FreeCADGui.Selection.clearSelection()
            FreeCADGui.Selection.addSelection(obj.Document.Name, obj.Name, node)

    def _do_terminate(self):
        self._dispose_gizmo()
        self._overlay.teardown()
        try:
            self._extrude.dispose()
        except Exception as e:
            fld_logger.warn(f"CageEditTool._do_terminate exception: {e}")
        super()._do_terminate()

    def _update_lines(self):
        if not self._overlay.has_lines or not self._target_obj:
            return

        net = self._live_field()
        if net is None or not hasattr(net, "_edges"):
            return
        self._overlay.update_lines(self.points, self._n_verts, net._edges)

    def _get_face_under_mouse(self, event_dict):
        ray_p, ray_d = FldInputManager.get_instance().get_ray(self.view, event_dict)
        if not ray_p or not ray_d:
            return None
        
        field = self._live_field()
        if not field:
            return None
        hit = field.ray_march(ray_p, ray_d)
        if hit is None:
            return None
        
        hit_pos, _ = hit
        q = np.array([hit_pos.x, hit_pos.y, hit_pos.z], dtype=np.float64)
        return closest_face(field, q)

    def _get_edge_under_mouse(self, event_dict):
        ray_p, ray_d = FldInputManager.get_instance().get_ray(self.view, event_dict)
        if not ray_p or not ray_d:
            return None

        best_hi = pick_hover_edge_handle(self, ray_p, ray_d)
        if best_hi is not None:
            return best_hi // 2
        return None

    def _get_vertex_under_mouse(self, event_dict):
        ray_p, ray_d = FldInputManager.get_instance().get_ray(self.view, event_dict)
        if not ray_p or not ray_d:
            return None

        return pick_hover_vertex(self, ray_p, ray_d)

    def _rebuild_cage_from_topology(self, new_topo, vertex_map=None, new_source=None,
                                    vertex_overrides=None,
                                    handles=None, handle_types=None, edge_sharpness=None,
                                    extrusions=None, tx_name=None, rest_handles=None,
                                    select=None, follow_new_edges=False, splits=None,
                                    merged=None):
        """Replace the cage with one of topology `new_topo` and write it, deferred, as one
        undo step named `tx_name`; then select the vertices `select`."""
        field = self._live_field()
        
        # Budget check. A refused rebuild must be visible -- a bare return here
        # reads to the user as a dead menu item.
        try:
            check_face_budget(len(new_topo.faces), "Cage rebuild")
        except CageBudgetError as e:
            self._report_refusal(str(e))
            return

        new_field = build_replacement_field(
            field, new_topo, vertex_map=vertex_map, new_source=new_source,
            vertex_overrides=vertex_overrides, handles=handles,
            handle_types=handle_types, edge_sharpness=edge_sharpness,
            rest_handles=rest_handles, follow_new_edges=follow_new_edges,
            splits=splits, merged=merged)
        self._set_live_field(new_field)

        def update_props():
            # Every topology edit is one undo step: the transaction wraps the single
            # node write and the recompute, which run here, after the caller returned.
            if getattr(self, "_cancelled", False):
                return    # Cancel came first and undid the session: write nothing after it
            if self._target_obj is None or not is_alive(self._target_obj):
                fld_logger.debug("CageEditTool: the object has gone; the edit is dropped")
                return
            doc =self._target_obj.Document
            name = tx_name or ("Extrude Face" if extrusions is not None else None)
            step = doc_step(doc, name) if name is not None else contextlib.nullcontext()
            with step, fld_perf.phase("cage rebuild: property write + recompute",
                                      category="cage"):
                update_props_inner()

        def update_props_inner():
            obj = self._target_obj
            if self._node_kind == "cage":
                from freecad.fields.core.graph.cage_access import write_node_cage
                write_node_cage(obj, self._node_id, detach_curves=True,
                                **params_to_local(cage_params_from_field(new_field), self._frame))
                self._set_live_field(new_field)
            elif self._node_kind == "deform":
                # The node is the only persisted state: write the rebuilt
                # topology into it. `extrusions`, when given, replaces the node's
                # list in this same write; otherwise the node's list is kept.
                params = deform_params_from_field(new_field, self._frame)
                if extrusions is not None:
                    params["extrusions"] = extrusions
                else:
                    cur_node = deform_node(obj, self._node_id)
                    if cur_node and "extrusions" in cur_node.get("params", {}):
                        params["extrusions"] = cur_node["params"]["extrusions"]
                write_cage_deform(obj, node_id=self._node_id, **params)
                self._set_live_field(new_field)

            self._show(new_field)
            
            obj.Document.recompute()
            self.edit_object(obj, node_id=self._node_id)
            if select:
                self._set_selection(select)

        QtCore.QTimer.singleShot(0, update_props)
        return new_field

    def trigger_subdivide(self):
        field = self._live_field()
        if not field or not hasattr(field, "topology"):
            return

        # Budget first: subdivide_smooth() allocates the whole refined cage, so
        # measuring its output is measuring work we already decided not to keep.
        if self._planned(self._plan_subdivide, None) is None:
            return

        new_topo, kwargs = cage_edit.subdivide(field)
        self._rebuild_cage_from_topology(new_topo, tx_name="Subdivide", **kwargs)

    def _end_extrusion_interaction(self, commit):
        """Leave modal extrusion: commit or cancel it, stop the drag, redraw."""
        self.clear_status_prompt()
        if commit:
            self._extrude.active = False
            self._stop_drag_timer()
            self._dragging_idx = None
            self._extrude.commit()
        else:
            self._extrude.cancel()
            self._extrude.active = False
            self._stop_drag_timer()
            self._dragging_idx = None
        self._update_gizmo()
        self._refresh_panel()
        if self.view:
            self.view.redraw()

    # --- Mesh operations ------------------------------------------------------------------
    # Each has a `_plan_*`, which raises with the reason when it can't work (the panel's
    # buttons show it), and a `_key_*`, which does it or shows that reason in the status bar.
    # `event_dict` is None from a panel button: nothing is under the mouse then.

    def _refresh_panel(self):
        refresh = getattr(getattr(self, "panel", None), "refresh", None)
        if refresh is not None:
            refresh()

    def operation_reason(self, op):
        """Why `op` (a MeshOp) can't work on what is selected, or None when it can."""
        if self._extrude.active:
            return translate("CageEditTool", "Finish the extrusion first.")
        if self._cage_field() is None:
            return translate("CageEditTool", "There is no cage to edit.")
        try:
            getattr(self, op.plan)(None)
        except (CageTopologyError, CageBudgetError) as e:
            return str(e)
        return None

    def _planned(self, plan, event_dict):
        """`plan(event_dict)`, or None with the refusal shown."""
        try:
            return plan(event_dict)
        except (CageTopologyError, CageBudgetError) as e:
            self._report_refusal(str(e))
            return None

    @staticmethod
    def _check_budget(faces, operation):
        try:
            check_face_budget(faces, operation)
        except CageBudgetError as e:
            raise CageBudgetError(str(e) + ". " + translate(
                "CageEditTool", "Dissolve an edge loop first.")) from e

    def _topology_copy(self):
        """A copy of the live cage's topology, to change without touching the field's."""
        return cage_edit.topology_copy(self._live_field())

    def _pick_face(self, event_dict):
        """The face under the mouse, else the last clicked face, the face holding the
        selection, or one at the last clicked vertex or edge; None when there is none."""
        faces = self._live_field()._face_verts
        fi = None if event_dict is None else self._get_face_under_mouse(event_dict)
        if fi is None and self._last_clicked_face is not None and self._last_clicked_face < len(faces):
            fi = self._last_clicked_face
        if fi is None:
            selected = {k for k in self._selection if k < self._n_verts}
            holding = [i for i, f in enumerate(faces) if selected and selected <= set(f)]
            fi = holding[0] if len(holding) == 1 else None
        if fi is None and self._last_clicked_vertex is not None:
            fi = next((i for i, f in enumerate(faces) if self._last_clicked_vertex in f), None)
        if fi is None and self._last_clicked_edge is not None:
            a, b = self._live_field()._edges[self._last_clicked_edge]
            fi = next((i for i, f in enumerate(faces) if a in f and b in f), None)
        return fi

    def _plan_extrude_face(self, event_dict):
        field = self._live_field()
        if not isinstance(field, SdfCageDeformField):
            raise CageTopologyError(translate(
                "CageEditTool",
                "Extrude Face needs a deform cage: use Convert to Deform Cage first."))
        fi = self._pick_face(event_dict)
        if fi is None:
            raise CageTopologyError(translate(
                "CageEditTool", "Extrude Face: point at or click a face first."))
        self._check_budget(len(field._face_verts) + len(field._face_verts[fi]), "Extrude Face")
        return fi

    def _key_extrude_face(self, event_dict, field):
        fi = self._planned(self._plan_extrude_face, event_dict)
        if fi is None:
            return True
        self._extrude.begin(self._live_field(), fi)
        self.set_status_prompt(
            "Move mouse to extrude face; Enter or click to commit, Esc or right-click to cancel.")
        self._update_gizmo()
        self._start_drag_timer()
        self._refresh_panel()
        return True

    def _plan_inset_face(self, event_dict):
        fi = self._pick_face(event_dict)
        if fi is None:
            raise CageTopologyError(translate(
                "CageEditTool", "Inset Face: point at or click a face first."))
        faces = self._live_field()._face_verts
        self._check_budget(len(faces) + len(faces[fi]), "Inset Face")
        return fi

    def _key_inset_face(self, event_dict, field, amount=0.3):
        fi = self._planned(self._plan_inset_face, event_dict)
        if fi is None:
            return True
        topo = self._topology_copy()
        inner, kwargs = cage_edit.inset(self._live_field(), topo, fi, amount)
        self._rebuild_cage_from_topology(topo, tx_name="Inset Face", select=inner, **kwargs)
        return True

    def _topology_edge(self, ei):
        """(topology edge index, True when it runs the other way) of the field's edge `ei`,
        the index the handles and the last clicked edge use."""
        return cage_edit.topology_edge(self._live_field(), ei)

    def _loop_target(self, event_dict):
        """(field edge index, t) for a loop cut: at the mouse on the hovered edge, else the
        middle of the last clicked edge."""
        ei = None if event_dict is None else self._get_edge_under_mouse(event_dict)
        t = 0.5
        if ei is not None:
            ray_p, ray_d = FldInputManager.get_instance().get_ray(self.view, event_dict)
            if ray_p and ray_d:
                a, b = self._live_field()._edges[ei]
                t = min(max(edge_param_at_ray(self, ei, a, b, ray_p, ray_d), 0.05), 0.95)
                if abs(t - 0.5) <= 0.04:
                    t = 0.5
        else:
            ei = self._last_clicked_edge
        if ei is None:
            raise CageTopologyError(translate(
                "CageEditTool", "Insert Edge Loop: point at or click an edge first."))
        return ei, t

    def _plan_insert_loop(self, event_dict):
        """(changed topology, its splits), the face budget checked before the cut."""
        ei, t = self._loop_target(event_dict)
        ti, flipped = self._topology_edge(ei)
        topo = self._topology_copy()
        if ti < len(topo.edges):    # else insert_edge_loop refuses it
            quads = topo.edge_ring(ti)[1]
            self._check_budget(len(topo.faces) + len(quads), "Insert Edge Loop")
        splits = topo.insert_edge_loop(ti, 1.0 - t if flipped else t)
        return topo, splits, 1.0 - t if flipped else t

    def _key_insert_loop(self, event_dict, field):
        plan = self._planned(self._plan_insert_loop, event_dict)
        if plan is None:
            return True
        topo, splits, t = plan
        self._rebuild_cage_from_topology(topo, tx_name="Insert Edge Loop",
                                         **cage_edit.loop_cut_kwargs(self._live_field(), splits, t))
        return True

    def _plan_dissolve_loop(self, event_dict):
        ei = None if event_dict is None else self._get_edge_under_mouse(event_dict)
        if ei is None:
            ei = self._last_clicked_edge
        if ei is None:
            raise CageTopologyError(translate(
                "CageEditTool", "Dissolve Edge Loop: point at or click an edge of the loop first."))
        topo = self._topology_copy()
        old_of_new = topo.dissolve_edge_loop(self._topology_edge(ei)[0])
        return topo, old_of_new

    def _key_dissolve_loop(self, event_dict, field):
        plan = self._planned(self._plan_dissolve_loop, event_dict)
        if plan is not None:
            topo, old_of_new = plan
            self._rebuild_cage_from_topology(topo, vertex_map=old_of_new.__getitem__,
                                             follow_new_edges=True,
                                             tx_name="Dissolve Edge Loop")
        return True

    def _plan_merge(self, event_dict):
        """(changed topology, old_of_new, merged old indices, into): the selected vertices
        at their centre, or with fewer than two, the last clicked onto the hovered."""
        group = [k for k in self._selection if k < self._n_verts]
        into = None
        if len(group) < 2:
            vi = self._last_clicked_vertex
            vj = None if event_dict is None else self._get_vertex_under_mouse(event_dict)
            if vi is None or vj is None or vi == vj:
                raise CageTopologyError(translate(
                    "CageEditTool",
                    "Merge: select two or more vertices (Shift+click), or click one and "
                    "point at another."))
            group, into = [vi, vj], vj
        topo = self._topology_copy()
        old_of_new = topo.merge_vertices(group, into=into)
        return topo, old_of_new, group, into

    def _key_merge(self, event_dict, field):
        plan = self._planned(self._plan_merge, event_dict)
        if plan is None:
            return True
        topo, old_of_new, group, into = plan
        self._rebuild_cage_from_topology(
            topo, tx_name="Merge", **cage_edit.merge_kwargs(self._live_field(), old_of_new, group, into))
        self._last_clicked_vertex = None
        return True

    def _plan_subdivide(self, event_dict):
        self._check_budget(predict_subdivide_faces(self._live_field().topology), "Subdivide")
        return True

    def _key_subdivide(self, event_dict, field):
        self.trigger_subdivide()
        return True


    def _log_drag_session_summary(self):
        super()._log_drag_session_summary()
        self._report_drag_metrics()

    def _report_drag_metrics(self):
        ticks = getattr(self, "_drag_session_ticks", 0)
        if ticks == 0:
            return
        total_update = getattr(self, "_drag_session_total_update_time", 0.0)
        avg_total = total_update / ticks
        
        # If the average total time per tick exceeds the 16 ms budget, log a warning
        if avg_total > 0.016:
            fld_logger.warn(
                f"CageEditTool: drag tick budget exceeded! "
                f"Avg tick: {avg_total*1000:.2f}ms (budget 16.0ms), ticks: {ticks}"
            )
        else:
            fld_logger.debug(
                f"CageEditTool: drag tick budget okay. "
                f"Avg tick: {avg_total*1000:.2f}ms (budget 16.0ms), ticks: {ticks}"
            )
