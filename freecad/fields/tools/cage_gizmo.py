# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""The cage editor's universal gizmo: `CageGizmoTarget` and `CageGizmoMixin` (Round 14).

`CageGizmoMixin` also owns the cage's bulk geometry writer, `_set_all_control_points`.
"""
import FreeCAD
import numpy as np

from freecad.fields.core.input.gizmo.models import (
    ALL_HANDLES,
    GizmoFrame,
    world_axes,
)
from freecad.fields.core.input.gizmo.transform import array_map
from freecad.fields.core.sdf.sdf import cage_edit
from freecad.fields.tools.cage_picking import pick_handle
from freecad.fields.tools.selection_gizmo import SelectionGizmoMixin, SelectionGizmoTarget


class CageGizmoTarget(SelectionGizmoTarget):
    """The universal gizmo's `GizmoTarget` for the cage editor (Round 14). Every handle acts on
    the selection about its centroid, or on the whole cage about its vertex centroid when
    nothing is selected. No frame and no handles while an extrusion is live. Every apply is a
    total from the snapshot."""

    def live(self):
        return not self.tool._extrude.active and self.tool._cage_field() is not None

    def geometry(self):
        t = self.tool
        f = t._cage_field()
        straight = getattr(f, "_edge_straight", None)
        return {
            "vertices": f.vertices.copy(),
            "handles": f.handles.copy(),
            "types": list(f._handle_types),
            "straight": None if straight is None else list(straight),
        }

    def gizmo_apply(self, snap, delta):
        self.tool._map_control_points(snap, array_map(delta))

    def gizmo_restore(self, snap):
        t = self.tool
        f = t._cage_field()
        if f is None:
            return
        t._restore_types(f, snap)
        t._set_all_control_points(snap["vertices"].copy(), snap["handles"].copy())
        t._commit_changes(final=True)

    def gizmo_commit(self):
        self.tool._commit_changes(final=True, detach=True)


class CageGizmoMixin(SelectionGizmoMixin):
    """The gizmo half of `CageEditTool`. Comes before `FldSdfToolBase` in the MRO."""

    GIZMO_TARGET = CageGizmoTarget
    MARQUEE = True

    def _gizmo_editable(self):
        return self._cage_field() is not None

    def _pick_point(self, ray_p, ray_d):
        return pick_handle(self, ray_p, ray_d, include_vertices=True)

    def _point_world(self, key):
        return self.points[key] if 0 <= key < len(self.points) else None

    def _selectable_keys(self):
        """The marquee's keys: the cage vertices. Edge handles are click-only."""
        return list(range(self._n_verts))

    def _point_pressed(self, key):
        if key < self._n_verts:
            self._last_clicked_vertex = key
        else:
            self._last_clicked_edge = (key - self._n_verts) // 2
        self._last_clicked_face = None
        self._refresh_panel()

    def _press_missed(self, event_dict):
        """A press on no control point: remember the face under it, for the panel's buttons."""
        self._last_clicked_face = self._get_face_under_mouse(event_dict)
        self._refresh_panel()
        return super()._press_missed(event_dict)

    def _selection_changed(self):
        self._sync_control_point_visuals()
        self._refresh_panel()

    def _cage_field(self):
        """The target's cage field, or None when it is not one we may mutate."""
        field = self._live_field()
        if field is None or not self._target_is_cage_field():
            return None
        return field

    def _set_all_control_points(self, verts, handles, align=()):
        """Bulk-write cage geometry, refresh derived state and resync the view. `align`:
        vertices whose ALIGNED handles re-project after the write."""
        field = self._cage_field()
        if field is None:
            return
        cage_edit.set_control_points(field, verts, handles, align=align)
        self.points = ([FreeCAD.Vector(p[0], p[1], p[2]) for p in field.vertices]
                       + [FreeCAD.Vector(p[0], p[1], p[2]) for p in field.handles])
        self._sync_control_point_visuals()
        self._commit_changes()

    def _gizmo_exclude(self):
        """The cage's own control points never snap."""
        return [self._target_obj] if self._target_obj else []

    def _gizmo_unselected_centre(self):
        """The centroid of every vertex."""
        pts = self.points[:self._n_verts]
        if not pts:
            return None
        return sum(pts, FreeCAD.Vector()) * (1.0 / len(pts))

    @staticmethod
    def _restore_types(field, snap):
        """Handle types and straight edges back to the snapshot's."""
        field._handle_types[:] = snap["types"]
        straight = getattr(field, "_edge_straight", None)
        if straight is not None and snap["straight"] is not None:
            straight[:] = snap["straight"]

    def _map_control_points(self, snap, f):
        """Write `f` of the snapshot for the moved set (Round 14 design;
        `cage_edit.transform_control_points` says which points move)."""
        field = self._cage_field()
        if field is None:
            return
        self._restore_types(field, snap)
        verts, handles, align = cage_edit.transform_control_points(field, snap, f)
        self._set_all_control_points(verts, handles, align=align)
