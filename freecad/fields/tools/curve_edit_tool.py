# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/curve_edit_tool.py

Interactive editing tool for Bezier curve objects and point objects
(control-point and handle dragging, projection onto the work plane).
"""
import FreeCAD
import FreeCADGui
import Part
from PySide import QtCore, QtWidgets



def translate(context, text):
    """`QApplication.translate`, looked up when called."""
    return QtWidgets.QApplication.translate(context, text)
from freecad.fields.tools.fld_base import FldBase, DragTimerMixin, is_alive, recompute_later
from freecad.fields.core import fld_logger
from freecad.fields.core.graph.modifier_access import doc_step
from freecad.fields.core.graph.curve_access import (
    is_curve_object, read_curve, write_curve)
from freecad.fields.core.graph.points_access import (
    create_point_object, is_point_object, point_position)
from freecad.fields.core.input.fld_menu_tree import MenuItem, SEPARATOR
from freecad.fields.core.input.input_manager import FldInputManager


from freecad.fields.tools.curve_gizmo import CurveGizmoMixin, padded
from pivy import coin


class CurveEditTool(CurveGizmoMixin, FldBase, DragTimerMixin):
    """Edit a curve object's points and handles, or move a point object."""
    def get_command_id(self):
        return "Fields_EditObject"

    def __init__(self):
        super().__init__()
        self._target_obj = None
        self._is_editing = True
        self._selection = []
        self._sel_markers = []
        self.points_root = None

    def activate(self, obj=None, undo_base=None):
        """Open the editor on `obj` (default: the selection). `undo_base` is the undo-list
        length Cancel undoes back to; None means the length when the editor opens."""
        if obj is None:
            sel = FreeCADGui.Selection.getSelection()
            if not sel:
                fld_logger.error("No object selected to edit.")
                self.terminate()
                return
            obj = sel[0]

        if is_curve_object(obj) or is_point_object(obj):
            self._target_obj = obj
        elif getattr(obj, "Proxy", None) is None:
            fld_logger.error("Selected object is not a Fields object.")
            self.terminate()
            return
        else:
            fld_logger.error("Selected object is not an editable curve or point.")
            self.terminate()
            return

        fld_logger.info(f"CurveEditTool activated for {self._target_obj.Label}")

        if undo_base is not None:
            self._undo_base = undo_base
        else:
            self._mark_undo_base(obj.Document)

        # Toggle EditMode ON and force the control cage to rebuild directly —
        # updateData may not fire reliably for the EditMode property change.
        self._target_obj.EditMode = True
        vp = self._target_obj.ViewObject
        vp_proxy = getattr(vp, "Proxy", None)
        renderer = getattr(vp_proxy, "renderer", None) if vp_proxy else None
        if renderer:
            renderer.rebuild_control_cage(self._target_obj)
        vp.show()
        if self._target_obj.Document:
            doc = self._target_obj.Document
            recompute_later(doc)

        if coin is not None and hasattr(coin, "SoAnnotation"):
            self.points_root = coin.SoAnnotation()
            if getattr(self, "view", None) and self.view.getSceneGraph():
                self.view.getSceneGraph().addChild(self.points_root)
        else:
            self.points_root = None
        self._init_gizmo()

    def _get_ray(self, event_dict):
        """Delegate ray acquisition to FldInputManager."""
        return FldInputManager.get_instance().get_ray(self.view, event_dict)

    def _hit_test(self, ray_p, ray_d):
        if not self._target_obj or not ray_p or not ray_d: return None
        
        if is_point_object(self._target_obj):
            idx, _dist = self._hit_test_perp(ray_p, ray_d, [point_position(self._target_obj)])
            return (0, "Point") if idx is not None else None

        data = read_curve(self._target_obj)
        if data is None:
            return None
        inv_plac = self._target_obj.Placement.inverse()
        local_ray_p = inv_plac.multVec(ray_p)
        local_ray_d = inv_plac.Rotation.multVec(ray_d)

        elements = []
        for i, p in enumerate(data.points):
            elements.append((i, "Point", p))
            if i < len(data.h_in): elements.append((i, "HandleIn", data.h_in[i]))
            if i < len(data.h_out): elements.append((i, "HandleOut", data.h_out[i]))

        idx, dist = self._hit_test_perp(local_ray_p, local_ray_d, [e[2] for e in elements])
        if idx is not None:
            return (elements[idx][0], elements[idx][1])
        return None

    def _hit_test_edge(self, event_dict):
        """The point on the curve nearest the mouse ray, or None when the ray passes the curve
        farther than the hover tolerance there."""
        ray_p, ray_d = self._get_ray(event_dict)
        obj = self._target_obj
        if obj is None or ray_p is None or ray_d is None:
            return None
        shape = getattr(obj, "Shape", None)
        if shape is None or shape.isNull():
            return None
        d = FreeCAD.Vector(ray_d).normalize()
        far = shape.BoundBox.DiagonalLength + (ray_p - shape.BoundBox.Center).Length + 1.0
        ray = Part.LineSegment(ray_p - d * far, ray_p + d * far).toShape()
        dist, pairs, _info = shape.distToShape(ray)
        if not pairs:
            return None
        on_curve = pairs[0][0]
        if dist > 1.5 * self._compute_handle_radius(on_curve):
            return None
        return on_curve

    def on_button1_double_click(self, event_dict):
        """A double-click on the curve inserts a point there, but not when hitting a control point/handle."""
        ray_p, ray_d = self._get_ray(event_dict)
        if ray_p is not None and ray_d is not None and self._hit_test(ray_p, ray_d) is not None:
            return True
        hit = self._hit_test_edge(event_dict)
        if hit is None:
            return False
        self._insert_point(hit)
        return True

    def _tool_drag_update(self):
        if getattr(self, "_dragging_idx", None) == "marquee":
            return super()._tool_drag_update()
        if self._drag_check_lmb_released():
            return
        super()._tool_drag_update()

    def on_button1_up(self, _event_dict):
        self._gizmo_release()
        return False

    def on_button2_down(self, event_dict):
        # Allow middle mouse for view rotation
        return False

    def _insert_point(self, pos_global):
        """Insert a point into the curve at the given global position."""
        obj = self._target_obj
        data = read_curve(obj) if obj is not None else None
        if data is None:
            return

        pos_local = obj.Placement.inverse().multVec(pos_global)
        pts = list(data.points)

        if len(pts) < 2:
            idx = len(pts)
        else:
            closed = data.closed
            num_segs = len(pts) if closed else len(pts) - 1
            best_idx = 1
            min_d = float('inf')
            for i in range(num_segs):
                p1 = pts[i]
                p2 = pts[(i + 1) % len(pts)]
                v = p2 - p1
                w = pos_local - p1
                v_dot_v = v.dot(v)
                if v_dot_v > 1e-12:
                    t = w.dot(v) / v_dot_v
                    t = max(0.0, min(1.0, t))
                else:
                    t = 0.0
                proj = p1 + v * t
                d = (pos_local - proj).Length
                if d < min_d:
                    min_d = d
                    best_idx = len(pts) if (closed and i == len(pts) - 1) else i + 1
            idx = best_idx

        doc = getattr(self, "doc", None) or getattr(obj, "Document", None) or FreeCAD.ActiveDocument
        with doc_step(doc, "Insert Point"):
            kwargs = {}
            if data.nodes:
                # A node curve gets a new point object, passed in the same write.
                node_name = "Node_0"
                cnt = 0
                while doc.getObject(node_name):
                    cnt += 1
                    node_name = f"Node_{cnt}"
                node = create_point_object(node_name, pos_global, doc=doc)
                if hasattr(doc, "recompute"):
                    doc.recompute([node])
                nodes = list(data.nodes)
                nodes.insert(idx, node)
                kwargs["nodes"] = nodes

            pts.insert(idx, pos_local)
            h_in, h_out = list(data.h_in), list(data.h_out)
            h_in.insert(idx, FreeCAD.Vector(pos_local))
            h_out.insert(idx, FreeCAD.Vector(pos_local))
            p_types = padded(data.p_types, len(data.points), 0)
            p_types.insert(idx, 0)
            h_types = padded(data.h_types, 2 * len(data.points), 0)
            h_types[2 * idx:2 * idx] = [0, 0]
            self._auto_handles(pts, h_in, h_out, data.closed, idx, 0)

            write_curve(obj, points=pts, h_in=h_in, h_out=h_out, p_types=p_types,
                        h_types=h_types, **kwargs)

        self._set_selection([(idx, "Point")])
        self._update_gizmo()

        if doc and hasattr(doc, "recompute"):
            recompute_later(doc)

        fld_logger.info("Inserted new point into curve")

    def _delete_points(self, indices):
        obj = self._target_obj
        data = read_curve(obj) if obj is not None else None
        if data is None or not indices:
            return
        unique_indices = sorted(set(int(i) for i in indices))
        if len(data.points) - len(unique_indices) < 2:
            fld_logger.warn("Cannot delete point: curve must have at least 2 points.")
            return

        doc = getattr(self, "doc", None) or getattr(obj, "Document", None) or FreeCAD.ActiveDocument
        with doc_step(doc, "Delete Point"):
            nodes = list(data.nodes)
            points, h_in, h_out = list(data.points), list(data.h_in), list(data.h_out)
            p_types = padded(data.p_types, len(points), 0)
            h_types = padded(data.h_types, 2 * len(points), 0)

            removed_node_objs = []
            for i in reversed(unique_indices):
                if i < 0 or i >= len(points):
                    continue
                if i < len(nodes):
                    removed_node_objs.append(nodes.pop(i))
                points.pop(i)
                h_in.pop(i)
                h_out.pop(i)
                p_types.pop(i)
                del h_types[2 * i:2 * i + 2]

            kwargs = {"nodes": nodes} if data.nodes else {}
            write_curve(obj, points=points, h_in=h_in, h_out=h_out, p_types=p_types,
                        h_types=h_types, **kwargs)
            for node in removed_node_objs:
                if node is not None and not getattr(node, "InList", None):
                    if doc and hasattr(doc, "removeObject"):
                        doc.removeObject(node.Name)

        self._set_selection([])
        self._update_gizmo()

        if doc and hasattr(doc, "recompute"):
            recompute_later(doc)

        fld_logger.info(f"Deleted points at indices {unique_indices}")

    def on_context_menu(self, event_dict):
        ray_p, ray_d = self._get_ray(event_dict)
        hit = self._hit_test(ray_p, ray_d)
        self._context_menu_hit = hit if hit else None

        self._context_menu_pos = None
        if self._target_obj and not hit:
            try:
                vd = self.view.getViewDirection()
                n = FreeCAD.Vector(-vd.x, -vd.y, -vd.z)
                o = self._target_obj.Placement.Base
                self._context_menu_pos = self.get_mouse_world_pos(event_dict, n, o)
            except Exception as e:
                fld_logger.debug(f"CurveEditTool.on_context_menu: could not get cursor pos: {e}")

        try:
            return super().on_context_menu(event_dict)
        finally:
            self._context_menu_hit = None
            self._context_menu_pos = None

    def get_context_menu(self, event_dict=None):
        hit = getattr(self, "_context_menu_hit", None)
        data = read_curve(self._target_obj) if self._target_obj else None
        items = []

        if data is not None and hit is not None:
            idx, _ = hit
            cur = data.h_types[2 * idx] if len(data.h_types) > 2 * idx else 0
            items += [
                MenuItem("Handle Type", children=[
                    MenuItem("Auto",    action=lambda i=idx: self._set_handle_type(i, 0), checked=(cur == 0)),
                    MenuItem("Vector",  action=lambda i=idx: self._set_handle_type(i, 1), checked=(cur == 1)),
                    MenuItem("Aligned", action=lambda i=idx: self._set_handle_type(i, 2), checked=(cur == 2)),
                    MenuItem("Free",    action=lambda i=idx: self._set_handle_type(i, 3), checked=(cur == 3)),
                ]),
                SEPARATOR,
            ]
        elif data is not None:
            pos = getattr(self, "_context_menu_pos", None)
            if pos is not None:
                items += [MenuItem("Insert Point Here", action=lambda p=pos: self._insert_point(p))]

        if data is not None:
            hit_idx = hit[0] if hit else None
            sel_keys = getattr(self, "_selection", set())
            sel_indices = [k[0] if isinstance(k, tuple) else k for k in sel_keys]
            if hit_idx is not None and hit_idx not in sel_indices:
                del_targets = [hit_idx]
            else:
                del_targets = sel_indices
            items += [
                MenuItem(
                    "Delete",
                    action=lambda targets=list(del_targets): self._delete_points(targets),
                    enabled=bool(del_targets),
                    disabled_reason=(None if del_targets else translate(
                        "CurveEditTool", "Select a point or curve to delete first.")),
                    shortcut="Del",
                ),
                self._select_all_item(),
            ]

        items += [
            SEPARATOR,
            MenuItem("Accept", action=self.finish, shortcut="Return", slot="right"),
            MenuItem("Cancel", action=self.cancel, shortcut="Esc", slot="left"),
        ]
        return self._with_transform_space(items)

    def _set_handle_type(self, idx, val):
        obj = self._target_obj
        data = read_curve(obj)
        n = len(data.points)
        pts, h_in, h_out = list(data.points), list(data.h_in), list(data.h_out)
        h_types = padded(data.h_types, 2 * n, 0)
        h_types[2 * idx] = val
        h_types[2 * idx + 1] = val
        p_types = padded(data.p_types, n, 0)
        p_types[idx] = {3: 2, 2: 1}.get(val, 0)
        self._auto_handles(pts, h_in, h_out, data.closed, idx, val)
        doc = obj.Document
        doc.openTransaction("Set Handle Type")
        try:
            write_curve(obj, h_in=h_in, h_out=h_out, p_types=p_types, h_types=h_types)
        except Exception:
            doc.abortTransaction()
            raise
        doc.commitTransaction()
        view = self.view

        def _deferred_recompute():
            if not is_alive(obj):
                fld_logger.debug("Set Handle Type: the curve has gone; nothing to recompute")
                return
            if obj.Document:
                obj.Document.recompute()
            vp = obj.ViewObject
            if vp and hasattr(vp, "Proxy") and vp.Proxy:
                vp.Proxy.updateData(obj, "FieldGraphJson")
            if view:
                view.redraw()
        QtCore.QTimer.singleShot(0, _deferred_recompute)

    @staticmethod
    def _auto_handles(pts, h_in, h_out, closed, idx, handle_type):
        """Reset point `idx`'s two handles in place for Vector (1) or Auto (0); other types
        leave them."""
        n = len(pts)
        if idx >= n or idx >= len(h_in) or idx >= len(h_out):
            return
        p = pts[idx]
        if closed:
            prev_p = pts[(idx - 1) % n]
            next_p = pts[(idx + 1) % n]
        else:
            prev_p = pts[max(0, idx - 1)]
            next_p = pts[min(n - 1, idx + 1)]

        if handle_type == 1:  # Vector
            h_out[idx] = p + (next_p - p) * (1.0 / 3.0)
            h_in[idx]  = p + (prev_p - p) * (1.0 / 3.0)
        elif handle_type == 0:  # Auto
            chord_out = (next_p - p).Length
            chord_in  = (p - prev_p).Length
            tangent = next_p - prev_p
            tlen = tangent.Length
            if tlen > 1e-6:
                tangent = tangent * (1.0 / tlen)
            else:
                tangent = FreeCAD.Vector(0, 0, 0)
            h_out[idx] = p + tangent * (chord_out / 3.0)
            h_in[idx]  = p - tangent * (chord_in  / 3.0)

    def cancel(self):
        """Cancel: undo this session's steps (gizmo drags, Insert/Delete Point, Set Handle
        Type, and the curve's creation when the creator handed off), then end the tool."""
        if getattr(self, "_terminated", False):
            return
        self._dispose_gizmo()
        doc = getattr(self._target_obj, "Document", None)
        if self._target_obj:
            self._target_obj.EditMode = False
        self._is_editing = False
        self._restore_cursor()
        self._undo_to_base(doc)
        self.terminate()

    def finish(self):
        self._dispose_gizmo(commit=True)
        if self._target_obj:
            self._target_obj.EditMode = False
        self._is_editing = False
        self._restore_cursor()
        self.terminate()

    def _do_terminate(self):
        try:
            self._dispose_gizmo()
            if hasattr(self, "_sel_markers"):
                for m in self._sel_markers:
                    m.undraw()
                self._sel_markers = []
            if getattr(self, "points_root", None) is not None:
                if getattr(self, "view", None) and self.view.getSceneGraph():
                    self.view.getSceneGraph().removeChild(self.points_root)
                self.points_root = None
            if self._target_obj:
                self._target_obj.EditMode = False
        except Exception as e:
            fld_logger.debug(f"CurveEditTool._do_terminate exception: {e}")
        self._restore_cursor()
        super()._do_terminate()


