# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/primitive_selection.py

Picking, selecting and drawing a primitive creator's control-point handles:
hit test, click / shift-click / marquee / select-all, the selection delta a
gizmo drag applies, and the handle colours and radii.

Stateless mixin: all selection state (`_selected_indices`, `_marquee_*`, ...) is
set in `PrimitiveCreatorBase.__init__`. It must precede `FldSdfToolBase` in the
bases tuple, and subclass overrides (`BoxCreator._apply_selection_delta`) still
win over it. `GIZMO_HIT_TOLERANCE_MULT` lives here, and
`primitive_creator_base` imports it back so its four other importers keep working.
"""

import math

import FreeCAD
import FreeCADGui
from PySide.QtCore import Qt
from PySide import QtWidgets
from freecad.fields.core import fld_logger
from freecad.fields.core.input.input_manager import FldInputManager
from freecad.fields.core.input.gizmo.models import AXES, HandleId, Kind
from freecad.fields.core.objects.fld_point import FldPoint

GIZMO_HIT_TOLERANCE_MULT = 2.5     # tolerance multiplier for gizmo hit testing


class PrimitiveSelectionMixin:
    """The selection and handle half of PrimitiveCreatorBase."""

    @property
    def _selected_indices(self):
        return set(self._selection)

    @_selected_indices.setter
    def _selected_indices(self, value):
        self._selection = sorted(value) if value else []

    @property
    def _selected_point_idx(self):
        return self._selection[-1] if self._selection else None

    @_selected_point_idx.setter
    def _selected_point_idx(self, value):
        if value is None:
            self._selection = []
        else:
            cur = [k for k in self._selection if k != value]
            cur.append(value)
            self._selection = cur

    def _pick_point(self, ray_p, ray_d):
        self._drag_axis_override = None
        hit_idx, _ = self._hit_test_control_points(ray_p, ray_d)
        return hit_idx

    def _point_world(self, i):
        return self.points[i] if 0 <= i < len(self.points) else None

    def _frame_points(self):
        """Hook: {index: pivot} for the points that carry the primitive's frame.

        Dragging one never changes a radius. Pivot None: the point is the primitive's
        centre, and dragging it translates the primitive -- every point and the working
        plane. Pivot an index: the point is an endcap, and dragging it alone swings the
        primitive rigidly about that point (see `_swing_about`). A point not listed is a
        radius point and moves alone.
        """
        return {}

    def _derived_point_indices(self):
        """Hook: indices in `points` that are computed or carry data rather than being
        placed by the user (a box's centroid). They get no handle
        and are never picked or selected."""
        return frozenset()

    #: {point index: parameter name from get_parameters()} for the points that drive one
    #: parameter alone. Not listed: the point keeps the move entry (centres, box corners).
    POINT_PARAMETERS = {}

    def _place_radial(self, i, dist):
        """Put point `i` `dist` from points[0] in the frame's XY, keeping its direction
        there (+X when it has none) and its local z."""
        c, p = self.to_local(self.points[0]), self.to_local(self.points[i])
        dx, dy = p.x - c.x, p.y - c.y
        h = math.hypot(dx, dy)
        ux, uy = (dx / h, dy / h) if h > 1e-9 else (1.0, 0.0)
        self.points[i] = self.to_global(FreeCAD.Vector(c.x + ux * dist, c.y + uy * dist, p.z))

    def _set_point_parameter(self, i, value):
        """Move point `i` so its parameter is `value`, changing nothing else."""
        raise NotImplementedError

    def _carry_dependents(self, start, moved):
        """Hook: after the radius points in `moved` moved alone from `start`, re-place
        any point whose parameter is measured from them, so that parameter is kept."""
        pass

    def _is_selectable(self, i):
        return bool(self.points and 0 <= i < len(self.points) and self.points[i] is not None
                    and i not in self._derived_point_indices())

    def _selectable_keys(self):
        derived = self._derived_point_indices()
        return [i for i, pt in enumerate(self.points) if pt is not None and i not in derived]

    def _point_pressed(self, key):
        self._drag_axis_override = None

    def _point_drag_handle(self, i):
        return HandleId(Kind.TRANSLATE, AXES), None

    def _selection_changed(self):
        self._update_handle_positions(self.points)

    def _tool_drag_update(self):
        """The drag timer outside a gizmo drag: the parent's marquee. On the release the
        snap visuals go first."""
        if not FldInputManager.get_instance().is_left_mouse_down():
            self._hide_snap_visuals()
        super()._tool_drag_update()

    def _handle_color(self, i, base=None):
        """Colour for control-point handle `i`.

        Selected outranks origin outranks plain. Every point is drawn at the same
        size; the origin is told apart by colour alone.
        """
        if i in getattr(self, "_selected_indices", ()):
            return self.HANDLE_COLOR_SELECTED
        if i == self._origin_idx():
            return self.HANDLE_COLOR_ORIGIN
        return base or self.HANDLE_COLOR

    def _draw_point_handles(self, points=None):
        """Draw a sphere handle per point and refresh the preview and panel.

        The tail every subclass `edit_object()` shares. `points` defaults to
        `self.points`; pass a slice when only some points get a handle (a box
        with a centroid draws eight). `None` entries are skipped -- a partially reconstructed
        point list is normal in edit mode.
        """
        r = self._compute_handle_radius()
        derived = self._derived_point_indices()
        for i, pt in enumerate(self.points if points is None else points):
            if pt is None:
                continue
            fld_pt = FldPoint(pt)
            if i not in derived:
                fld_pt.draw_point(self.points_root, r,
                                  color=self._handle_color(i))
            self.fld_points.append(fld_pt)
        self.update_preview()
        self.update_ui()

    def _hit_test_control_points(self, ray_p, ray_d):
        """Hit test all *selectable* control points with Z-depth sorting.

        Control points take absolute priority over gizmo handles (axes and
        rotation rings) — a precise click always wins. But the *tolerance* is
        not uniform: selected points keep a generous pick radius (`near_tol`,
        easy to grab without pixel-perfect aim), while every other point is
        held to its plain visual radius (`r`).

        That distinction matters because `near_tol` is a world-space disk
        with no falloff along the ray (see `_hit_test_perp`): once it is
        bigger than "roughly on this handle", an *unrelated* point's halo can
        reach clear across the gizmo parked on the selection — worst right
        after dragging out a small primitive, where the view is zoomed out
        relative to it. A precise click still resolves correctly either way;
        only the generous margin is selection-gated.

        Returns (best_idx, 'point'), or (None, None).
        """
        if not ray_p or not ray_d or not getattr(self, "points", None):
            return None, None

        r = self._compute_handle_radius(self._gizmo_centre())
        near_tol = r * GIZMO_HIT_TOLERANCE_MULT
        privileged = set(getattr(self, "_selected_indices", ()))
        derived = self._derived_point_indices()

        best_idx, best_perp, best_depth = None, float('inf'), float('inf')
        for i, pt in enumerate(self.points):
            if pt is None or i in derived:
                continue
            tol = near_tol if (not privileged or i in privileged) else r
            idx, perp = self._hit_test_perp(ray_p, ray_d, [pt], tolerance=tol)
            if idx is None:
                continue
            proj = (FreeCAD.Vector(pt) - ray_p).dot(ray_d)
            if proj < best_depth - 1e-4 or (abs(proj - best_depth) <= 1e-4 and perp < best_perp):
                best_depth, best_perp, best_idx = proj, perp, i

        if best_idx is not None:
            return best_idx, 'point'

        return None, None

    def _tool_refresh(self):
        if self.points:
            self._update_handle_positions(self.points)

    def _apply_selection_delta(self, delta):
        """Move the selected points by `delta`, a total from the press.

        `delta` is recomputed fresh every tick, never a per-tick increment, so this reads
        the snapshot the gizmo drag started from (`_drag_start_points`,
        `_drag_start_wp`) rather than the live, already-moved points.

        The selection decides the freedom (`_frame_points`): one endcap alone swings
        the primitive about its pivot; a centre, or two frame points, translates it; radius
        points alone move alone.
        Frame motion carries every radius point rigidly, so dragging a centre or an endcap
        never changes a radius. Override in subclasses whose points can't move
        independently without breaking a shape invariant (BoxCreator).
        """
        start = getattr(self, "_drag_start_points", None) or self.points
        sel = [i for i in sorted(self._selected_indices)
               if i < len(start) and i < len(self.points) and start[i] is not None]
        if not sel:
            return
        frame = self._frame_points()
        moving = [i for i in sel if i in frame]
        if len(moving) == 1 and frame[moving[0]] is not None and frame[moving[0]] not in sel:
            if not self._swing_about(moving[0], frame[moving[0]], start, delta):
                return
        elif moving:
            self._translate_from_snapshot(start, delta)
        else:
            for i in sel:
                self.points[i] = start[i] + delta
            self._carry_dependents(start, set(sel))
        self._update_handle_positions(self.points)
        self._refresh_origin()
        self.update_ui()
        self.update_preview()
        if self.view:
            self.view.redraw()

    def _translate_from_snapshot(self, start, delta):
        """Every point and the working plane moved by `delta` from the press."""
        self.points = [None if p is None else FreeCAD.Vector(p) + delta for p in start]
        wp0 = getattr(self, "_drag_start_wp", None)
        if self.working_plane and wp0 is not None:
            self.working_plane.Base = wp0.Base + delta

    def _swing_about(self, k, p, start, delta):
        """Endcap `k` to `start[k] + delta`, the primitive turning rigidly about point `p`.

        The rotation takes pivot->endcap onto pivot->new endcap; every point and the
        working plane turn with it, so lengths across the axis (radii) are kept and the
        frame's local Z stays on the axis. A drag along the axis, through the pivot or not,
        turns nothing: the length follows (signed). Returns False, changing nothing, when
        the endcap would land on the pivot or `delta` isn't finite.
        """
        if not all(math.isfinite(c) for c in (delta.x, delta.y, delta.z)):
            return False
        pivot = FreeCAD.Vector(start[p])
        old = FreeCAD.Vector(start[k]) - pivot
        new = FreeCAD.Vector(start[k]) + delta - pivot
        if old.Length < 1e-9 or new.Length < 1e-6:
            return False
        # Axis-angle, not Rotation(old, new): FreeCAD returns a NaN quaternion for some
        # nearly antiparallel pairs, and for an exact one a 180-degree turn about an
        # arbitrary axis. Along the cap's own axis, either way, is a length change.
        cross = old.cross(new)
        if cross.Length <= 1e-9 * old.Length * new.Length:
            rot = FreeCAD.Rotation()
        else:
            rot = FreeCAD.Rotation(cross, math.degrees(math.atan2(cross.Length, old.dot(new))))

        def turn(q):
            return pivot + rot.multVec(FreeCAD.Vector(q) - pivot)

        self.points = [None if q is None else turn(q) for q in start]
        self.points[k] = pivot + new
        wp0 = getattr(self, "_drag_start_wp", None)
        if self.working_plane and wp0 is not None:
            self.working_plane.Base = turn(wp0.Base)
            self.working_plane.Rotation = rot.multiply(wp0.Rotation)
        return True

    def _update_handle_positions(self, world_pts, color=None):
        """Update fld_points to match the given world-space positions.
        
        Creates new FldPoint objects as needed, updates existing ones.
        """
        if color is None:
            color = self.HANDLE_COLOR
        while len(self.fld_points) < len(world_pts):
            self.fld_points.append(FldPoint(world_pts[len(self.fld_points)]))
        
        r = self._compute_handle_radius(ref_pt=world_pts[0] if world_pts else None)
        derived = self._derived_point_indices()
        for i, pt in enumerate(world_pts):
            if i >= len(self.fld_points):
                break
            if i in derived:
                self.fld_points[i].position = pt
                continue
            self.fld_points[i].position = pt
            pt_color = self._handle_color(i, base=color)
            if self.fld_points[i]._point_sep is None:
                self.fld_points[i].draw_point(self.points_root, radius=r, color=pt_color)
            else:
                self.fld_points[i].update_draw(radius=r)
                self.fld_points[i].set_color(pt_color)
        self._add_transform_handles()


class RingTubePointsMixin:
    """points[0] centre, points[1] on the ring, points[2] on the tube: the tube point keeps its
    signed offset from the ring when the ring moves."""

    def _ring_tube_distances(self):
        """(ring_d, tube_d): in-plane distances from the centre points[0] to the ring
        point points[1] and to the tube point points[2]. tube_d is None until
        points[2] exists."""
        ring_d = self._in_plane(self.points[0], self.points[1]).Length
        if len(self.points) < 3 or self.points[2] is None:
            return ring_d, None
        return ring_d, self._in_plane(self.points[0], self.points[2]).Length

    def _set_point_parameter(self, i, value):
        if i == 1:
            ring_curr, dist_t = self._ring_tube_distances()
            self._place_radial(1, value)
            if dist_t is not None:
                s = dist_t - ring_curr
                self._place_radial(2, value + s)
        elif i == 2:
            ring_d, dist_t = self._ring_tube_distances()
            dist = (ring_d + value) if dist_t >= ring_d else (ring_d - value)
            self._place_radial(2, dist)

    def _carry_dependents(self, start, moved):
        if 1 in moved and 2 not in moved and len(self.points) >= 3 and self.points[2] is not None:
            loc_c_start = self.to_local(start[0])
            loc_r_start = self.to_local(start[1])
            loc_t_start = self.to_local(start[2])
            ring_start = math.hypot(loc_r_start.x - loc_c_start.x, loc_r_start.y - loc_c_start.y)
            dist_t_start = math.hypot(loc_t_start.x - loc_c_start.x, loc_t_start.y - loc_c_start.y)
            s = dist_t_start - ring_start

            loc_c = self.to_local(self.points[0])
            loc_r = self.to_local(self.points[1])
            r_new = math.hypot(loc_r.x - loc_c.x, loc_r.y - loc_c.y)
            self._place_radial(2, r_new + s)
