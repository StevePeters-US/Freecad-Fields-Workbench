# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/primitive_gizmo.py

The edit-mode universal gizmo integration of the primitive creators:
`PrimitiveGizmoTarget` (the GizmoTarget protocol implementation), `PrimitiveGizmoMixin`
(supplies the driver's target and hooks: `_make_gizmo_target`, `_gizmo_exclude`,
`_gizmo_drag_ended`, snap indicator and guide).
"""

import FreeCAD
from freecad.fields.core import fld_logger
from freecad.fields.core.graph.param_expressions import expressions_of
from freecad.fields.core.graph.primitive_access import node_primitive
from freecad.fields.core.input.gizmo.models import ALL_HANDLES, AXES, HandleId, Kind, ParamEntry
from freecad.fields.core.input.gizmo.transform import delta_rotation, point_map, positive_scale
from freecad.fields.tools.fld_base import ToolState
from freecad.fields.tools.selection_gizmo import SelectionGizmoMixin, SelectionGizmoTarget


class PrimitiveGizmoTarget(SelectionGizmoTarget):
    """The universal gizmo's `GizmoTarget` for a primitive creator in edit mode.
    An arrow or plane square moves the selected
    points when there is a selection, else every point and the working plane; a ring acts on
    every point and the working plane about the origin point. A scale cube does the same about
    the origin point and writes the tool's per-axis `_edit_scale`: the drawn primitive
    stretches, its stored points (the sizes) don't move. Every apply is a total from the
    snapshot."""

    def scale_points(self):
        """The corners of the drawn shape, scale included. A preview field is unscaled, and its
        placement is the working plane, so its own corners go out as a stored point does."""
        from freecad.fields.core.sdf.sdf.transform import local_corners
        t = self.tool
        field = t._get_edit_preview_field()
        return [] if field is None else [t.to_global(c) for c in local_corners(field)[1]]

    _AXIS_SCALE = frozenset(h for h in ALL_HANDLES if h.kind is Kind.SCALE and not h.uniform)

    def live(self):
        return bool(self.tool.working_plane)

    def rotation(self):
        wp = self.tool.working_plane
        return FreeCAD.Rotation(wp.Rotation) if wp else FreeCAD.Rotation()

    def pivot(self, centre):
        return self.tool._origin_point()

    def _driven_keys(self):
        """The edited node's expression keys (`_expr`), read from the graph on every call
        (never cached, so removing an expression gives the handles back); empty when no
        node is edited."""
        t = self.tool
        sdf, node_id = getattr(t, "_sdf", None), getattr(t, "_node_id", None)
        if sdf is None or node_id is None:
            return {}
        node = node_primitive(sdf, node_id)
        return expressions_of(node["params"]) if node is not None else {}

    def _locked(self):
        """(handles driven expressions lock, {key: why}). `move.<a>` locks that arrow, every
        plane square containing `a` and the free move; any `rotate.*` locks the rings; `scale`
        locks every scale cube; `scale.<a>` locks that axis cube and the uniform cube. A size
        key locks nothing: the scale cubes don't change sizes."""
        keys = self._driven_keys()
        if not keys:
            return frozenset(), {}
        out, why = set(), {}
        for key in keys:
            head, _, tail = key.partition(".")
            if head == "move" and tail in AXES:
                out.add(HandleId(Kind.TRANSLATE, (tail,)))
                out.add(HandleId(Kind.TRANSLATE, AXES))
                out.update(h for h in ALL_HANDLES if h.kind is Kind.PLANE and tail in h.axes)
                why[key] = f"move {tail.upper()}"
            elif head == "rotate" and tail in ("yaw", "pitch", "roll"):
                out.update(h for h in ALL_HANDLES if h.kind is Kind.ROTATE)
                why[key] = "rotation"
            elif head == "scale" and not tail:
                out.update(h for h in ALL_HANDLES if h.kind is Kind.SCALE)
                why[key] = "scale"
            elif head == "scale" and tail in AXES:
                out.update(h for h in ALL_HANDLES
                           if h.kind is Kind.SCALE and (h.uniform or tail in h.axes))
                why[key] = f"scale {tail.upper()}"
        return frozenset(out), why

    def offered(self):
        """All 13, except the axis scale cubes in world space (scaling a primitive's
        points along axes that aren't its own would shear it) and whatever a driven
        parameter locks."""
        hs = ALL_HANDLES
        if self.tool._gizmo_space == "world":
            hs = hs - self._AXIS_SCALE
        locked, why = self._locked()
        if locked:
            hs = hs - locked
            note = tuple(sorted(why.items()))
            if note != getattr(self, "_logged_lock", None):
                self._logged_lock = note
                names = ", ".join(sorted(h.name for h in locked))
                fld_logger.info("Gizmo handles locked (driven by expression: "
                                + ", ".join(f"{k} -> {w}" for k, w in note) + f"): {names}")
        else:
            self._logged_lock = None
        return hs

    def geometry(self):
        t = self.tool
        wp = t.working_plane
        return {
            "points": [None if p is None else FreeCAD.Vector(p) for p in t.points],
            "wp": FreeCAD.Placement(wp) if wp else None,
            "centre": FreeCAD.Vector(t._gizmo_centre()),
            "scale": tuple(t._edit_scale),
        }

    def gizmo_apply(self, snap, delta):
        """Apply `delta` as a total from `snap`. A scale cube maps the world points and the
        working plane's Base as before, and also sets `tool._edit_scale` to the snapshot's scale
        times the delta's, so the drawn size changes and the stored sizes do not.

        Derivation: the new world map is D o P o diag(s0), D scaling by diag(k) along the
        frame's axes about the pivot c. That equals a placement with Base D(P.Base) and the same
        rotation, times diag(k * s0); `to_local` of every point is unchanged."""
        t = self.tool
        kind = delta.handle.kind
        scale = None
        if kind is Kind.SCALE:
            delta = positive_scale(delta)
            scale = self._scaled(snap, delta)
            if scale is None:
                return
        if kind in (Kind.TRANSLATE, Kind.PLANE) and snap["selection"]:
            t._drag_start_points = list(snap["points"])
            t._drag_start_wp = FreeCAD.Placement(snap["wp"]) if snap["wp"] is not None else None
            t._apply_selection_delta(delta.translation)
        else:
            f = point_map(delta)
            t.points = [None if p is None else f(p) for p in snap["points"]]
            wp0 = snap["wp"]
            if t.working_plane and wp0 is not None:
                t.working_plane.Base = f(wp0.Base)
                if kind is Kind.ROTATE:
                    t.working_plane.Rotation = delta_rotation(delta).multiply(wp0.Rotation)
            if scale is not None:
                t._edit_scale = scale
            t._gizmo_points_changed()
        self._snap_feedback(snap, delta)

    @staticmethod
    def _scaled(snap, delta):
        """The new per-axis `_edit_scale` of a scale cube, or None (an error is logged) when an
        axis cube's frozen axis k is not parallel to the frame's axis k."""
        wp0, s0 = snap["wp"], snap["scale"]
        if wp0 is None:
            return tuple(s0)
        if not delta.handle.uniform:
            for k, name in enumerate(AXES):
                want = wp0.Rotation.multVec(FreeCAD.Vector(*[1.0 if i == k else 0.0
                                                              for i in range(3)]))
                got = FreeCAD.Vector(delta.axes[name])
                if got.Length < 1e-12 or want.cross(got).Length > 1e-9 * got.Length:
                    fld_logger.error("PrimitiveGizmoTarget: a scale cube's axes are not the "
                                     "primitive's own; nothing applied")
                    return None
        return tuple(float(s0[k]) * float(delta.scale[name]) for k, name in enumerate(AXES))

    def gizmo_entry(self, snapshot, handle):
        """One selected point that drives one parameter shows that parameter."""
        if handle.kind not in (Kind.TRANSLATE, Kind.PLANE):
            return None
        t = self.tool
        sel = snapshot["selection"]
        if len(sel) != 1 or sel[0] not in t.POINT_PARAMETERS:
            return None
        name = t.POINT_PARAMETERS[sel[0]]
        if name in self._driven_keys():
            return None
        value = t.get_parameters().get(name)
        return None if value is None else ParamEntry(name, "mm", [value])

    def gizmo_apply_entry(self, snapshot, values):
        """Called right after gizmo_apply with the mouse's delta: set the
        parameter on the points as that apply left them."""
        t = self.tool
        t._set_point_parameter(snapshot["selection"][0], float(values[0]))
        t._gizmo_points_changed()

    def gizmo_restore(self, snap):
        t = self.tool
        t.points = [None if p is None else FreeCAD.Vector(p) for p in snap["points"]]
        wp0 = snap["wp"]
        if t.working_plane and wp0 is not None:
            t.working_plane.Base = FreeCAD.Vector(wp0.Base)
            t.working_plane.Rotation = FreeCAD.Rotation(wp0.Rotation)
        t._edit_scale = tuple(snap["scale"])
        t._drag_start_points = None
        t._drag_start_wp = None
        t._hide_snap_visuals()
        t._gizmo_points_changed()

    def gizmo_commit(self):
        t = self.tool
        t._drag_start_points = None
        t._drag_start_wp = None
        t._hide_snap_visuals()
        full = getattr(t, "_do_full_preview_update", None)
        if full:
            full()
        # Inside the controller's "Transform" transaction, which commits after this
        # returns: each drag or typed value is one undo step. A node is
        # written in a creation session too, as its creation is a step of its own
        if getattr(t, "_is_editing", False) and getattr(t, "_node_id", None) is not None:
            sdf = getattr(t, "_sdf", None)
            if sdf is not None and sdf.Document:
                t._write_node_edit()
            return

    def gizmo_project(self, pos):
        """Where a free point drag lands, by the Projection Surface setting. 'off'
        (the default): None, the camera-facing plane. Otherwise the working plane / SDF, or any
        geometry, under `pos`, never onto the edited object itself."""
        t = self.tool
        mode = getattr(t, "_edit_snap_mode", "off")
        if mode == "off" or pos is None:
            return None
        res = t.projector.get_mouse_plane_pt({"Position": pos}, place_on_geometry=(mode == "all"),
                                             working_plane=t.working_plane, skip_objects=None)
        return FreeCAD.Vector(res[0]) if res and res[0] is not None else None

    def _snap_feedback(self, snap, delta):
        """The snap indicator and guide the old drag showed: at the snapped point while
        Ctrl changed a translation, hidden otherwise. The delta doesn't say whether a
        vertex or the grid won, so the indicator shows "grid"."""
        t = self.tool
        h = delta.handle
        if not delta.snapped or h.kind not in (Kind.TRANSLATE, Kind.PLANE):
            t._hide_snap_visuals()
            return
        at = snap["centre"] + delta.translation
        ind = getattr(t, "_snap_indicator", None)
        if ind:
            ind.show(at, "grid", view=t.view)
        guide = getattr(t, "_snap_guide", None)
        if guide:
            if h.kind is Kind.TRANSLATE:
                if len(h.axes) == 1:
                    guide.show_axis(snap["centre"], delta.axes[h.axes[0]], t.view)
            else:
                normal = delta.axes[next(a for a in AXES if a not in h.axes)]
                guide.show_plane(snap["centre"], normal, t.view, u_hint=delta.axes[h.axes[0]])


class PrimitiveGizmoMixin(SelectionGizmoMixin):
    """The transform-gizmo half of PrimitiveCreatorBase: the driver's controller on a
    `PrimitiveGizmoTarget`, and the snap indicator and guide that target shows."""

    GIZMO_TARGET = PrimitiveGizmoTarget
    MARQUEE = True

    def _gizmo_editable(self):
        """No working plane: no frame, so no gizmo (Round 4 design)."""
        return bool(self.working_plane)

    def _gizmo_unselected_centre(self):
        return self._origin_point()

    def _gizmo_exclude(self):
        """What never snaps (Round 4 inventory 6): the edited node, as an (sdf, node id)
        pair that fld_snap reads, or empty."""
        if getattr(self, "_node_id", None) is not None:
            return [(self._sdf, self._node_id)]
        return []

    def _init_gizmo(self):
        """Edit mode: the driver's controller, then a fresh snap indicator and guide."""
        super()._init_gizmo()
        if self.gizmo_controller is None:
            return
        self._init_snap_visuals()

    def _init_snap_visuals(self):
        """A fresh snap indicator and guide under points_root, replacing any drawn ones.
        Creation builds them when it starts, so a Ctrl-snapped drag-out has
        feedback; edit mode builds them again in `_init_gizmo`."""
        if self._snap_indicator:
            self._snap_indicator.undraw()
        from freecad.fields.core.input.fld_snap import FldSnapIndicator
        self._snap_indicator = FldSnapIndicator()
        self._snap_indicator.draw(self.points_root)
        if getattr(self, "_snap_guide", None):
            self._snap_guide.undraw()
        from freecad.fields.core.input.fld_snap import FldSnapGuide
        self._snap_guide = FldSnapGuide()
        self._snap_guide.draw(self.points_root)

    def _gizmo_drag_ended(self, committed):
        """Back to the state the press left. A release that didn't commit ran no full
        update (Esc/RMB restored, or typing took over), so the preview is still the
        interactive one."""
        self.state = getattr(self, "_drag_return_state", ToolState.IDLE)
        if not committed:
            self._do_full_preview_update()

    def _reload_after_undo(self):
        """Undo or redo rewrote what is edited: take its points and frame back, then
        redraw handles, panel and preview, then the selection's own check. An edited
        node the undo removed (its Create step) ends the tool: nothing is left to edit."""
        node_id = getattr(self, "_node_id", None)
        if getattr(self, "_is_editing", False) and node_id is not None:
            from freecad.fields.core.graph.sdf_parts import still_in_document
            sdf = getattr(self, "_sdf", None)
            if not still_in_document(sdf) or not self._edited_node_exists():
                self._is_editing = False
                self._edit_scale = (1.0, 1.0, 1.0)
                self._undo_base = None
                self.terminate()
                return
            self._reload_edit_state(sdf.Document)
        super()._reload_after_undo()
        if not getattr(self, "_terminated", False) and hasattr(self, "_edge_after_undo"):
            self._edge_after_undo()

    def _reload_edit_state(self, doc):
        """`_reload_after_undo`'s reload of the edited node."""
        self._load_edit_state()
        if getattr(self, "_terminated", False):
            return
        self._arrange_loaded_points()
        names = getattr(doc, "UndoNames", None)
        base = getattr(self, "_undo_base", None)
        if base is not None and names is not None and len(names) < base:
            # Undone past the session's start: Cancel returns here, and the steps
            # below are the user's own.
            self._mark_undo_base(doc)
            self._snapshot_original()
        self._refresh_origin()
        self._gizmo_points_changed()
        self._do_full_preview_update()

    def _gizmo_points_changed(self):
        """After the gizmo moved or restored the points: handles, panel, preview.
        (The controller redraws the gizmo itself.)"""
        self._update_handle_positions(self.points)
        self.update_ui()
        self.update_preview()

    def _hide_snap_visuals(self):
        """Hide the snap indicator and the snap guide, whichever exist."""
        ind = getattr(self, "_snap_indicator", None)
        if ind:
            ind.hide()
        if getattr(self, "_snap_guide", None):
            self._snap_guide.hide()

    def _clear_drag_snapshot(self):
        """Forget the point and working-plane snapshot a gizmo drag measured from."""
        self._drag_start_points = None
        self._drag_start_wp = None
