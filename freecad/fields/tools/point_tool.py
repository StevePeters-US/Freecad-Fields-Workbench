# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import FreeCAD
from PySide import QtCore
from pivy import coin
from .fld_base import NURBSPrimitiveCreator
from freecad.fields.core import fld_logger
from freecad.fields.core.objects.fld_point import FldPoint

class PointCreator(NURBSPrimitiveCreator):
    """Tool to create a FldPoint object at a clicked location."""

    def get_command_id(self):
        return "Fields_CreatePoint"

    def __init__(self):
        super().__init__()
        self.created_points = []
        self.state = 0
        self.working_plane = None
        self._working_plane_is_fallback = True
        self._cursor_fld_pt = None
        self.fld_points = []
        self.sg = self.view.getSceneGraph() if self.view else None
        self.points_root = coin.SoSeparator()
        if self.sg:
            self.sg.addChild(self.points_root)
        fld_logger.debug("PointCreator initialized")

    def _do_terminate(self):
        try:
            if self._cursor_fld_pt:
                try:
                    self._cursor_fld_pt.undraw()
                except Exception as e:
                    fld_logger.debug(f"PointCreator._do_terminate: Failed to undraw cursor point: {e}")
                self._cursor_fld_pt = None
            for fld_pt in self.fld_points:
                try:
                    fld_pt.undraw()
                except Exception as e:
                    fld_logger.debug(f"PointCreator._do_terminate: Failed to undraw point: {e}")
            self.fld_points.clear()
            if self.sg and self.points_root:
                self.sg.removeChild(self.points_root)
        except Exception as e:
            fld_logger.debug(f"PointCreator._do_terminate: {e}")
        super()._do_terminate()

    def is_in_progress(self):
        """Returns True if points have been created in this session."""
        return len(self.created_points) > 0

    def handle_click(self, event_dict):
        try:
            if event_dict.get("Button") != QtCore.Qt.LeftButton:
                return False

            pt = self._resolve_wp_click(event_dict, debug=False)
            if pt is None:
                return False
            pt = self.resolve_world_point(event_dict, base_pt=pt)
            if pt is None:
                return False

            hit_desc = getattr(self, "_last_hit_desc", "Unknown")
            # fld_logger.info(f"Placing point at: ({pt.x:.2f}, {pt.y:.2f}, {pt.z:.2f}) on {hit_desc}")

            # One "Create Point" step per click. Nothing else may open a transaction while
            # this one is open (a nested openTransaction commits ours early).
            doc = self.doc or FreeCAD.ActiveDocument
            if not self.created_points:
                self._mark_undo_base(doc)     # the session's first click: Cancel undoes back to here
            doc.openTransaction("Create Point")
            try:
                self.update_active_object("point", {"Position": pt, "debug_pt": pt})
            except Exception:
                doc.abortTransaction()
                self._active_obj = None
                raise
            if not self._active_obj:
                doc.abortTransaction()
                return False
            self._active_obj.Label = "Point"
            self.created_points.append(self._active_obj.Name)
            self._active_obj = None
            doc.commitTransaction()

            # Permanent sphere at committed position
            fld_pt = FldPoint(pt)
            fld_pt.draw_point(self.points_root, self._compute_handle_radius(ref_pt=pt))
            self.fld_points.append(fld_pt)

            return True
        except Exception:
            fld_logger.exception("PointCreator.handle_click error")
            return False

    def handle_move(self, event_dict):
        pt = self._resolve_wp_click(event_dict)
        if pt:
            pt = self.resolve_world_point(event_dict, base_pt=pt)
        if pt:
            # The Coin cursor only: no document object exists before a click.
            if self._cursor_fld_pt is None:
                self._cursor_fld_pt = FldPoint(pt)
                self._cursor_fld_pt.draw_point(self.points_root, self._compute_handle_radius(ref_pt=pt))
            else:
                self._cursor_fld_pt.position = pt
                self._cursor_fld_pt.update_draw(radius=self._compute_handle_radius(ref_pt=pt))

    def cancel_points(self):
        """Cancel: undo the session's "Create Point" steps, so the document and its undo list
        are as the session found them."""
        doc = self.doc or FreeCAD.ActiveDocument
        if doc:
            self._undo_to_base(doc)
            # A document with no undo list can't undo: write what is left of the session away.
            for pt_name in self.created_points:
                if doc.getObject(pt_name) is not None:
                    try:
                        doc.removeObject(pt_name)
                    except Exception as e:
                        fld_logger.error(f"Failed to remove point {pt_name}: {e}")
        self.created_points.clear()
        self.terminate()

    def cancel(self):
        self.cancel_points()
