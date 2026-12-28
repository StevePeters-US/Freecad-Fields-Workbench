# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import FreeCAD
import FreeCADGui
from PySide import QtCore
from pivy import coin
from .fld_base import NURBSPrimitiveCreator, DragTimerMixin, ToolState, is_alive, undo_base_of
from freecad.fields.core import fld_logger
from freecad.fields.core.objects.fld_point import FldPoint
from freecad.fields.core.input.input_manager import FldInputManager
from freecad.fields.core.graph.points_access import (
    create_point_object, is_point_object, point_position, write_point)

class CurveCreator(NURBSPrimitiveCreator, DragTimerMixin):
    """Tool to create a curve object (a graph-backed Fields curve) from clicked points."""
    PROMPT = "Click to add curve points; click first point to close; Enter to finish, Esc to cancel."

    def get_command_id(self):
        return "Fields_CreateCurve"

    def __init__(self):
        super().__init__()
        self.points = []      # FreeCAD.Vector — committed curve point data
        self.linked_nodes = [] # FldObject point nodes linked to this curve
        self.created_nodes = [] # FldObject point nodes created by this session
        self.fld_points = []   # FldPoint — visual spheres, parallel to self.points
        self.handle_fld_points = []  # FldPoint spheres for bezier in/out handles
        self.is_closed = False
        self._curve_tx_doc = None   # the document holding the open "Create Curve" step
        self.current_point = None
        self.dragged_index = -1
        self._drag_start_pos = None

        self._hovered_idx = -1
        self._hovered_type = None
        self._cached_radius = None

        self._curve_undo_base = None   # undo-list length before the "Create Curve" step

        self.state = ToolState.IDLE
        self.set_status_prompt(self.PROMPT)
        self._panel = None
        self.sg = self.view.getSceneGraph() if self.view else None
        self.points_root = coin.SoSeparator()
        if self.sg:
            self.sg.addChild(self.points_root)
        if FreeCAD.GuiUp and self.view is not None:
            try:
                from freecad.fields.ui_helpers import show_task_panel
                self._panel = CurveTaskPanel(self)
                show_task_panel(self._panel)
                self._dialog_open = True
            except Exception as e:
                fld_logger.debug(f"CurveCreator: failed to open task panel: {e}")

    def get_handled_types(self):
        return ["curve"]

    def edit_object(self, obj):
        """A curve selected when Create Curve starts: open CurveEditTool on it."""
        self._hand_off_to_edit(obj)

    def _hand_off_to_edit(self, obj, undo_base=None):
        """End the creator and open CurveEditTool on `obj` once the creator's deferred
        cleanup has run. `undo_base` is where the edit session's Cancel undoes back to
        (before "Create Curve" after a close; None means the edit's own start)."""
        self._active_obj = None          # the creator's cleanup must not touch EditMode
        self.terminate()
        from freecad.fields.tools.curve_edit_tool import CurveEditTool

        def edit():
            if not is_alive(obj):
                fld_logger.debug("CurveCreator: the curve has gone; no edit session")
                return
            CurveEditTool().activate(obj=obj, undo_base=undo_base)

        QtCore.QTimer.singleShot(0, edit)

    # ------------------------------------------------------------------
    # The "Create Curve" undo step: first click to commit
    # ------------------------------------------------------------------

    def _open_curve_transaction(self):
        """Open the drawing's one undo step on the tool's document."""
        doc = self.doc or FreeCAD.ActiveDocument
        self._curve_undo_base = undo_base_of(doc)
        doc.openTransaction("Create Curve")
        self._curve_tx_doc = doc

    def _commit_curve_transaction(self):
        """Close the drawing's step, keeping the curve and its new point objects."""
        doc, self._curve_tx_doc = self._curve_tx_doc, None
        if doc is not None:
            doc.commitTransaction()

    def _abort_curve_transaction(self):
        """Abort the open step (if any): the curve object and the point objects this drawing
        created are removed and the undo list is as it was. The tool forgets them."""
        doc, self._curve_tx_doc = self._curve_tx_doc, None
        if doc is None:
            return
        doc.abortTransaction()
        self._active_obj = None
        self.created_nodes = []
        self.linked_nodes = []

    def _forget_document(self):
        self._curve_tx_doc = None       # the open step goes with the document
        self.created_nodes = []
        self.linked_nodes = []
        super()._forget_document()

    def terminate(self):
        """A tool that ends before the curve is committed aborts its step at once, not on the
        deferred cleanup: no other transaction may open meanwhile and commit it early."""
        self._abort_curve_transaction()
        super().terminate()

    def _do_terminate(self):
        try:
            try:
                self._clear_handle_spheres()
            except Exception as e:
                fld_logger.debug(f"CurveCreator._do_terminate: failed to clear handle spheres: {e}")
            for fld_pt in self.fld_points:
                try:
                    fld_pt.undraw()
                except Exception as e:
                    fld_logger.debug(f"CurveCreator._do_terminate: failed to undraw point: {e}")
            self.fld_points.clear()
            if self._active_obj:
                try:
                    self._active_obj.EditMode = False
                    self._active_obj.touch()
                    self._active_obj.Document.recompute([self._active_obj])
                except Exception as e:
                    fld_logger.debug(f"CurveCreator._do_terminate: failed to exit edit mode and recompute: {e}")
            
            self.created_nodes = []
            self.linked_nodes = []
            if self.sg and self.points_root:
                self.sg.removeChild(self.points_root)
            if self._panel is not None:
                self._panel = None
                if getattr(self, "_dialog_open", False):
                    self._dialog_open = False
                    try:
                        FreeCADGui.Control.closeDialog()
                    except Exception as e:
                        fld_logger.debug(f"CurveCreator._do_terminate: closeDialog failed: {e}")
        except Exception as e:
            fld_logger.debug(f"CurveCreator._do_terminate exception: {e}")
        super()._do_terminate()

    def is_in_progress(self):
        """True once the curve has a point (editing is CurveEditTool's)."""
        return len(self.points) > 0

    # ------------------------------------------------------------------
    # Sphere helpers
    # ------------------------------------------------------------------

    def _add_point_sphere(self, pt):
        """Create a FldPoint sphere for a newly committed point."""
        # Lock the radius on the first point so all spheres stay the same size.
        if self._cached_radius is None:
            self._cached_radius = self._compute_handle_radius(ref_pt=pt)

        fld_pt = FldPoint(pt)
        fld_pt.draw_point(self.points_root, self._cached_radius)
        self.fld_points.append(fld_pt)

    def _clear_handle_spheres(self):
        """Remove all bezier handle spheres from the scene."""
        for fld_pt in self.handle_fld_points:
            fld_pt.undraw()
        self.handle_fld_points.clear()

    def _update_handle_spheres(self, hi, ho, ctrl_pts):
        """Sync bezier handle spheres to match current handle positions.

        Only shows handles that are visually distinct from their control point.
        """
        if self._cached_radius is None:
            return

        r = self._cached_radius * 0.65
        threshold = 0.01

        # Drawing makes every handle Auto (light blue); other types are CurveEditTool's.
        color = (0.2, 0.7, 1.0)

        # Build list of visible handle positions (skip degenerate handles at ctrl pt)
        visible = []
        for i in range(len(hi)):
            if i < len(ctrl_pts):
                cp = ctrl_pts[i]
                if hi[i] and (hi[i] - cp).Length > threshold:
                    visible.append(hi[i])
                if ho[i] and (ho[i] - cp).Length > threshold:
                    visible.append(ho[i])

        # Remove excess spheres
        while len(self.handle_fld_points) > len(visible):
            self.handle_fld_points.pop().undraw()

        # Create new spheres if needed
        while len(self.handle_fld_points) < len(visible):
            fld_pt = FldPoint(visible[len(self.handle_fld_points)])
            fld_pt.draw_point(self.points_root, r, color=color)
            self.handle_fld_points.append(fld_pt)

        # Update positions and colors
        for i, pos in enumerate(visible):
            self.handle_fld_points[i].position = pos
            self.handle_fld_points[i].update_draw(radius=r)
            self.handle_fld_points[i].set_color(color)

    def _hit_test(self, ray_p, ray_d):
        """Perpendicular distance hit test against placed control point spheres."""
        return self._hit_test_perp(ray_p, ray_d, self.points)

    def _set_hover(self, idx):
        """Recolour point spheres and update OS cursor for hovered index (-1 = none)."""
        if idx == self._hovered_idx:
            return
        if self._hovered_idx is not None and self._hovered_idx != -1 and self._hovered_idx < len(self.fld_points):
            self.fld_points[self._hovered_idx].set_color((1, 0.5, 0))
        self._hovered_idx = idx
        if idx == -1 or idx is None:
            self._restore_cursor()
        else:
            if idx < len(self.fld_points):
                self.fld_points[idx].set_color((0.3, 1.0, 0.3))
            self._set_cursor(QtCore.Qt.CrossCursor)

    def on_button1_up(self, event_dict):
        for fld_pt in self.fld_points:
            fld_pt.set_color((1, 0.5, 0))
        self._hovered_idx = -1
        return False

    # ------------------------------------------------------------------
    # Input handling
    # ------------------------------------------------------------------

    def on_button1_down(self, event_dict):
        """A left press places a point (or closes the curve)."""
        return self.handle_click(event_dict)

    def _new_point_node(self, pt):
        """Create the shared point object for a new control point at `pt` and keep it in
        `created_nodes`. Creation only touches: the one node is recomputed so it
        gets a Shape."""
        doc = FreeCAD.ActiveDocument
        node_name = "Node_0"
        idx = 0
        while doc.getObject(node_name):
            idx += 1
            node_name = f"Node_{idx}"
        node = create_point_object(node_name, pt, doc=self.doc)
        if node is not None and self.doc:
            self.doc.recompute([node])
        self.created_nodes.append(node)
        return node

    def handle_click(self, event_dict):
        try:
            # Check for existing point node under cursor
            hit_node = None
            x, y = FldInputManager.get_instance().get_gl_pos_phys(self.view, event_dict)
            if x is not None and y is not None:
                info = self.view.getObjectInfo((x, y))
                if info and "Object" in info:
                    obj_name = info["Object"]
                    doc = FreeCAD.ActiveDocument
                    obj = doc.getObject(obj_name) if doc else None
                    if obj and is_point_object(obj):
                        hit_node = obj

            if hit_node is not None:
                pt = point_position(hit_node)
            else:
                pt = self._resolve_wp_click(event_dict)

            if pt is None:
                return False

            if self.state == ToolState.IDLE and self._curve_tx_doc is None:
                # The first click of a new curve opens its one "Create Curve" step: the curve
                # object and every new shared point object are written inside it. Nothing the
                # draw calls may open another transaction (that commits this one early).
                self._open_curve_transaction()

            if hit_node is None:
                hit_node = self._new_point_node(pt)   # a new shared node at the projection

            if self.state == ToolState.IDLE:
                if not self.working_plane:
                    # _resolve_wp_click already set it
                    pass
                else:
                    n, _ = self.get_base_plane()
                    rot = FreeCAD.Rotation(FreeCAD.Vector(0, 0, 1), n)
                    self.working_plane = FreeCAD.Placement(pt, rot)
                    # Re-project onto the locked plane for exact alignment.
                    if hit_node not in self.created_nodes:
                        pass
                    else:
                        pt = self.get_mouse_plane_pt(event_dict)
                        if pt is None:
                            self.working_plane = None
                            self._abort_curve_transaction()   # no point placed: no node kept
                            return False
                        write_point(hit_node, pt)

                self.start_point = pt
                self.points.append(pt)
                self.linked_nodes.append(hit_node)
                self._add_point_sphere(pt)
                self.state = ToolState.ACTIVE
                self.set_status_prompt(self.PROMPT)
                self.update_preview()
                self.update_ui()
                return True

            elif self.state == ToolState.ACTIVE:
                if len(self.points) >= 2:
                    from freecad.fields.core.fld_settings import get_picking_radius
                    is_closing = (pt - self.points[0]).Length < get_picking_radius()
                    if not is_closing and self.linked_nodes and hit_node == self.linked_nodes[0]:
                        is_closing = True
                    
                    if is_closing:
                        self.is_closed = True
                        self.current_point = None
                        if hit_node in self.created_nodes and hit_node not in self.linked_nodes:
                            # The closing click's own node: the step keeps no node the curve
                            # doesn't use, so it goes inside the open transaction.
                            (self.doc or FreeCAD.ActiveDocument).removeObject(hit_node.Name)
                            self.created_nodes.remove(hit_node)

                        # Commit the curve and hand off to CurveEditTool
                        self.current_point = None
                        self._update_pending = False
                        self._do_update_preview()
                        self._on_committed(self._active_obj)
                        self._commit_curve_transaction()

                        committed_obj = self._active_obj
                        self._hand_off_to_edit(committed_obj, self._curve_undo_base)
                        fld_logger.info("Curve closed. Handing off to the curve editor.")
                        self.view.redraw()
                        return True

                self.points.append(pt)
                self.linked_nodes.append(hit_node)
                self._add_point_sphere(pt)
                self.set_status_prompt(self.PROMPT)
                self.update_preview()
                self.update_ui()
                return True

            return False
        except Exception:
            fld_logger.exception("Curve handle_click error")
            if not self.points:
                self._abort_curve_transaction()   # the first click failed: nothing to keep
            return False

    def handle_move(self, event_dict):
        if self.state == ToolState.IDLE:
            super().handle_move(event_dict)
        elif self.state == ToolState.ACTIVE:
            ray_p, ray_d = FldInputManager.get_instance().get_ray(self.view, event_dict)
            hit_idx, _ = self._hit_test(ray_p, ray_d)
            self._set_hover(hit_idx)

            pt = self.resolve_world_point(event_dict, extra_points=self.points)
            if pt is None:
                return

            if len(self.points) >= 2:
                from freecad.fields.core.fld_settings import get_picking_radius
                if (pt - self.points[0]).Length < get_picking_radius():
                    pt = self.points[0]
            self.current_point = pt
            self.update_preview()
            self.update_ui()


    # ------------------------------------------------------------------
    # Curve geometry
    # ------------------------------------------------------------------

    def _get_auto_handles(self, points):
        """Compute automatic smooth handles for each point in the list."""
        n = len(points)
        if n < 2:
            return [], []

        h_in = [p for p in points]
        h_out = [p for p in points]

        for i in range(n):
            p = points[i]
            if self.is_closed:
                prev_p = points[(i - 1) % n]
                next_p = points[(i + 1) % n]
            else:
                prev_p = points[i-1] if i > 0 else (points[1] - (points[1]-points[0]) if n > 1 else p)
                next_p = points[i+1] if i < n-1 else (points[-1] + (points[-1]-points[-2]) if n > 1 else p)

            tangent = (next_p - prev_p) * 0.5
            if tangent.Length > 0.0001:
                h_out[i] = p + (tangent * 0.33)
                h_in[i] = p - (tangent * 0.33)

            if not self.is_closed:
                if i == 0:
                    h_in[i] = p
                if i == n - 1:
                    h_out[i] = p

        return h_in, h_out

    def update_preview(self, drag_pt=None):
        self._schedule_update(self._do_update_preview)

    def _do_update_preview(self):
        self._update_pending = False
        if self._terminated:
            return
        if not self.points:
            return
        pts = list(self.points)
        if self.current_point and self.dragged_index == -1:
            pts.append(self.current_point)

        params = {"Points": pts, "Closed": self.is_closed}
        if hasattr(self, "linked_nodes") and self.linked_nodes:
            # Match elements of pts
            params["ControlNodes"] = list(self.linked_nodes)
        if len(pts) >= 2:
            hi, ho = self._get_auto_handles(pts)
            self.handle_in, self.handle_out = hi, ho
            params["HandleIn"] = hi
            params["HandleOut"] = ho
            params["PointTypes"] = [0] * len(pts)
            params["HandleTypes"] = [0] * (2 * len(pts))
        else:
            self.handle_in, self.handle_out = pts, pts
            params["HandleIn"] = pts
            params["HandleOut"] = pts
            params["PointTypes"] = [0] * len(pts)
            params["HandleTypes"] = [0] * (2 * len(pts))

        self.update_active_object("curve", params)

        # Update handle sphere positions during creation
        if len(pts) >= 2:
            self._update_handle_spheres(params["HandleIn"], params["HandleOut"], pts)

    def add_point_coords(self, x, y, z):
        """Programmatically append a control point at (x, y, z) and update preview."""
        pt = FreeCAD.Vector(float(x), float(y), float(z))
        if not self.points:
            self._open_curve_transaction()
            self.start_point = pt
        self.points.append(pt)
        self.linked_nodes.append(self._new_point_node(pt))   # the curve links its shared points
        self.state = ToolState.ACTIVE
        self._add_point_sphere(pt)
        self.set_status_prompt(self.PROMPT)
        self._do_update_preview()
        self.update_ui()

    def update_ui(self):
        if self._panel is not None:
            self._panel.update_ui()

    def finish(self):
        """Finalize an open curve (Enter): commit its one step and end, or restart."""
        if len(self.points) < 2:
            self.terminate()
            return

        # Drop the trailing mouse-follow point and do a synchronous final
        # update so the object is correct before we enter edit mode.
        self.current_point = None
        self._update_pending = False
        self._do_update_preview()
        self._on_committed(self._active_obj)
        self._commit_curve_transaction()

        if self.autorepeat:
            super().finish()
            return

        # If autorepeat is disabled, accept/finalize the curve and terminate the tool completely.
        self.terminate()

    def reset_state(self):
        """Override to clear internal curve state (points, visuals)."""
        super().reset_state()
        self._abort_curve_transaction()   # the unfinished curve and its new nodes go with it
        self.created_nodes = []
        self.linked_nodes = []
        self.points = []
        self._clear_handle_spheres()
        for fld_pt in self.fld_points:
            fld_pt.undraw()
        self.fld_points.clear()
        self.is_closed = False
        self.set_status_prompt(self.PROMPT)
        self.view.redraw()
        self.update_ui()


class CurveTaskPanel:
    """Task panel for CurveCreator providing coordinate entry and status."""

    def __init__(self, tool):
        from PySide import QtWidgets
        from freecad.fields.ui_helpers import make_checkbox, make_double_spinbox

        self.tool = tool
        self.form = QtWidgets.QWidget()
        self.form.setWindowTitle("Create Curve")
        layout = QtWidgets.QVBoxLayout(self.form)
        layout.setContentsMargins(10, 10, 10, 10)

        grp = QtWidgets.QGroupBox("Point Coordinates")
        fl = QtWidgets.QFormLayout(grp)
        layout.addWidget(grp)

        # (value, minimum, maximum, step, decimals, suffix): the range must hold negative coordinates.
        self.x_spin = make_double_spinbox(0.0, -10000.0, 10000.0, 1.0, 2, " mm")
        self.y_spin = make_double_spinbox(0.0, -10000.0, 10000.0, 1.0, 2, " mm")
        self.z_spin = make_double_spinbox(0.0, -10000.0, 10000.0, 1.0, 2, " mm")
        fl.addRow("X:", self.x_spin)
        fl.addRow("Y:", self.y_spin)
        fl.addRow("Z:", self.z_spin)

        self.add_btn = QtWidgets.QPushButton("Add Point")
        self.add_btn.clicked.connect(self._on_add_point)
        layout.addWidget(self.add_btn)

        self.closed_cb = make_checkbox("Closed")
        self.closed_cb.toggled.connect(self._on_closed_toggled)
        layout.addWidget(self.closed_cb)

        self.count_label = QtWidgets.QLabel("Points: 0")
        layout.addWidget(self.count_label)
        layout.addStretch()
        self.update_ui()

    def _on_add_point(self):
        self.tool.add_point_coords(
            self.x_spin.value(), self.y_spin.value(), self.z_spin.value()
        )

    def _on_closed_toggled(self, checked):
        self.tool.is_closed = bool(checked)
        if self.tool.points:
            self.tool._do_update_preview()

    def update_ui(self):
        self.count_label.setText(f"Points: {len(self.tool.points)}")
        self.closed_cb.blockSignals(True)
        self.closed_cb.setChecked(bool(self.tool.is_closed))
        self.closed_cb.blockSignals(False)

    def accept(self):
        self.tool._dialog_open = False
        self.tool.finish()
        return True

    def reject(self):
        self.tool._dialog_open = False
        self.tool.cancel()
        return True
