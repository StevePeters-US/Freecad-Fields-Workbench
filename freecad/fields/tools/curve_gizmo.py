# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""The curve editor's universal gizmo: the handle-follow rule and `CurveGizmoMixin`'s hooks (Round 15)."""

import FreeCAD
from FreeCAD import Vector

from freecad.fields.core.graph.curve_access import curve_nodes, read_curve, write_curve
from freecad.fields.core.graph.points_access import (
    is_point_object, point_position, write_point)
from freecad.fields.core.input.gizmo.models import ALL_HANDLES, handle_set
from freecad.fields.core.input.gizmo.transform import point_map
from freecad.fields.core.objects.fld_point import FldPoint
from freecad.fields.tools.fld_base import recompute_later
from freecad.fields.tools.selection_gizmo import SelectionGizmoMixin, SelectionGizmoTarget

MOVE_HANDLES = handle_set(move="xyz", planes=("xy", "xz", "yz"), free_move=True)


def padded(values, n, fill=0):
    """`values` as a list of at least `n` entries, `fill` appended."""
    values = list(values)
    return values + [fill] * (n - len(values))


def follow_handle(pts, h_in, h_out, p_types, h_types, idx, which):
    """After handle `which` ("HandleIn" or "HandleOut") of point `idx` moved on its own, its
    partner follows the point's type and both handle types change, as a hand drag of that
    handle does. Tangent (PointTypes 0) mirrors the partner through the point; Split (1) turns
    it opposite, keeping its length; Custom (2) leaves it. Both HandleTypes become Free (3)
    for Custom, else Aligned (2). Edits the lists in place; `p_types` and `h_types` must
    already be padded to the curve's length (`padded`)."""
    moved, other = (h_in, h_out) if which == "HandleIn" else (h_out, h_in)
    pt_type = p_types[idx]
    delta = moved[idx] - pts[idx]
    if pt_type == 0:
        other[idx] = pts[idx] - delta
    elif pt_type == 1 and delta.Length > 1e-6:
        length = (other[idx] - pts[idx]).Length
        other[idx] = pts[idx] - delta * (length / delta.Length)
    new_type = 3 if pt_type == 2 else 2
    h_types[2 * idx] = new_type
    h_types[2 * idx + 1] = new_type


class CurveGizmoTarget(SelectionGizmoTarget):
    def offered(self):
        sel = self.tool._selection
        if len(sel) == 1:
            key = sel[0]
            if isinstance(key, tuple):
                idx, elem_type = key
                if elem_type in ("HandleIn", "HandleOut"):
                    return MOVE_HANDLES
                if elem_type == "Point":
                    data = read_curve(self.tool._target_obj)
                    h_in = data.h_in if data else []
                    h_out = data.h_out if data else []
                    if idx >= len(h_in) and idx >= len(h_out):
                        return MOVE_HANDLES
            else:
                # Point object key (or non-tuple)
                return MOVE_HANDLES
        return ALL_HANDLES

    def geometry(self):
        obj = self.tool._target_obj
        if obj is None:
            return {}
        data = {"placement": FreeCAD.Placement(obj.Placement)}
        if is_point_object(obj):
            data["coords"] = point_position(obj)
        else:
            curve = read_curve(obj)
            if curve is None:
                return {}
            pts = [Vector(v) for v in curve.points]
            data["points"] = pts
            data["h_in"] = [Vector(v) for v in curve.h_in]
            data["h_out"] = [Vector(v) for v in curve.h_out]
            data["p_types"] = padded(curve.p_types, len(pts), 0)
            data["h_types"] = padded(curve.h_types, 2 * len(pts), 0)
        return data

    def gizmo_apply(self, snap, delta):
        obj = self.tool._target_obj
        if obj is None:
            return
        h = point_map(delta)
        pl = snap["placement"]
        inv = pl.inverse()

        def g(v):
            return inv.multVec(h(pl.multVec(v)))

        if "coords" in snap:
            self.tool._write_elements({"coords": h(snap["coords"])})
            return

        pts = [Vector(v) for v in snap["points"]]
        h_in = [Vector(v) for v in snap["h_in"]]
        h_out = [Vector(v) for v in snap["h_out"]]
        p_types = list(snap["p_types"])
        h_types = list(snap["h_types"])

        selected_points = set()
        selected_handles = {}  # idx -> set of ("HandleIn", "HandleOut")

        sel = snap["selection"]
        for key in sel:
            if isinstance(key, tuple):
                idx, elem_type = key
                if elem_type == "Point":
                    selected_points.add(idx)
                elif elem_type in ("HandleIn", "HandleOut"):
                    selected_handles.setdefault(idx, set()).add(elem_type)

        # Map each selected Point i, pts[i], h_in[i], h_out[i]
        for i in selected_points:
            if i < len(pts):
                pts[i] = g(pts[i])
            if i < len(h_in):
                h_in[i] = g(h_in[i])
            if i < len(h_out):
                h_out[i] = g(h_out[i])

        # Loose handles (handles whose point is not selected)
        for idx, handle_set_types in selected_handles.items():
            if idx in selected_points:
                continue
            if "HandleIn" in handle_set_types and "HandleOut" in handle_set_types:
                # Both handles selected, no point: both map on their own, neither follows
                if idx < len(h_in):
                    h_in[idx] = g(h_in[idx])
                if idx < len(h_out):
                    h_out[idx] = g(h_out[idx])
                pt_type = p_types[idx] if idx < len(p_types) else 0
                new_type = 3 if pt_type == 2 else 2
                h_types[2 * idx] = new_type
                h_types[2 * idx + 1] = new_type
            elif "HandleIn" in handle_set_types:
                if idx < len(h_in):
                    h_in[idx] = g(h_in[idx])
                    follow_handle(pts, h_in, h_out, p_types, h_types, idx, "HandleIn")
            elif "HandleOut" in handle_set_types:
                if idx < len(h_out):
                    h_out[idx] = g(h_out[idx])
                    follow_handle(pts, h_in, h_out, p_types, h_types, idx, "HandleOut")

        lists = {
            "points": pts,
            "h_in": h_in,
            "h_out": h_out,
            "p_types": p_types,
            "h_types": h_types,
        }
        self.tool._write_elements(lists)

    def gizmo_restore(self, snap):
        if "coords" in snap:
            self.tool._write_elements({"coords": snap["coords"]})
        else:
            lists = {
                "points": [Vector(v) for v in snap["points"]],
                "h_in": [Vector(v) for v in snap["h_in"]],
                "h_out": [Vector(v) for v in snap["h_out"]],
                "p_types": list(snap["p_types"]),
                "h_types": list(snap["h_types"]),
            }
            self.tool._write_elements(lists)
        doc = getattr(self.tool._target_obj, "Document", None)
        if doc is not None:
            recompute_later(doc)

    def gizmo_commit(self):
        doc = getattr(self.tool._target_obj, "Document", None)
        if doc is not None:
            recompute_later(doc)


class CurveGizmoMixin(SelectionGizmoMixin):
    GIZMO_TARGET = CurveGizmoTarget
    MARQUEE = True

    @property
    def _selected_element(self):
        return self._selection[-1] if self._selection else None

    @_selected_element.setter
    def _selected_element(self, val):
        self._selection = [] if val is None else [val]

    @property
    def _selected_point_idx(self):
        el = self._selected_element
        if el is None:
            return None
        if isinstance(el, tuple):
            return el[0]
        return el

    def _selection_changed(self):
        self._sel_point_count = len(self._local_points())
        markers = getattr(self, "_sel_markers", None)
        if markers is not None:
            for m in markers:
                m.undraw()
            self._sel_markers = []
        else:
            self._sel_markers = []

        root = getattr(self, "points_root", None)
        if root is None:
            return

        for k in self._selection:
            pos = self._point_world(k)
            if pos is not None:
                r = 1.3 * self._compute_handle_radius(pos)
                pt = FldPoint(pos)
                pt.draw_point(root, radius=r, color=(1.0, 1.0, 1.0))
                self._sel_markers.append(pt)

    def _local_points(self):
        """The curve's points in its own frame (shared point objects included); [] for a
        point object or anything that is not a curve."""
        data = read_curve(self._target_obj) if self._target_obj is not None else None
        return list(data.points) if data else []

    def _gizmo_editable(self):
        return self._target_obj is not None

    def _pick_point(self, ray_p, ray_d):
        return self._hit_test(ray_p, ray_d)

    def _point_world(self, key):
        obj = self._target_obj
        if obj is None:
            return Vector()
        if is_point_object(obj):
            return point_position(obj)
        data = read_curve(obj)
        if data is not None and isinstance(key, tuple):
            idx, elem_type = key
            pl = obj.Placement
            lists = {"Point": data.points, "HandleIn": data.h_in, "HandleOut": data.h_out}
            if elem_type in lists and 0 <= idx < len(lists[elem_type]):
                return pl.multVec(lists[elem_type][idx])
        return Vector()

    def _selectable_keys(self):
        """The marquee's keys: the curve's points. Handles are click-only."""
        obj = self._target_obj
        if obj is None:
            return []
        if is_point_object(obj):
            return [(0, "Point")]
        return [(i, "Point") for i in range(len(self._local_points()))]

    def _gizmo_unselected_centre(self):
        return None

    def _key_exists(self, key):
        obj = self._target_obj
        if obj is None:
            return False
        if is_point_object(obj):
            return key == (0, "Point")
        data = read_curve(obj)
        if data is None or not isinstance(key, tuple) or len(key) != 2:
            return False
        idx, elem_type = key
        lists = {"Point": data.points, "HandleIn": data.h_in, "HandleOut": data.h_out}
        return elem_type in lists and 0 <= idx < len(lists[elem_type])

    def _reload_after_undo(self):
        if len(self._local_points()) != getattr(self, "_sel_point_count", None):
            self._set_selection([])
        super()._reload_after_undo()

    def _gizmo_exclude(self):
        """The edited object and its shared point objects, which the gizmo ray skips."""
        if self._target_obj is None:
            return []
        return [self._target_obj] + [n for n in curve_nodes(self._target_obj) if n is not None]

    def _write_elements(self, data):
        """Write a gizmo result: `coords` (world) for a point object, else the curve's
        `points`, `h_in`, `h_out`, `p_types`, `h_types` in one `write_curve`, which moves
        only the shared points that changed."""
        obj = self._target_obj
        if obj is None:
            return
        if is_point_object(obj):
            write_point(obj, data["coords"])
        else:
            write_curve(obj, points=data["points"], h_in=data["h_in"], h_out=data["h_out"],
                        p_types=data["p_types"], h_types=data["h_types"])
            vp = getattr(obj, "ViewObject", None)
            if vp is not None and hasattr(vp, "Proxy") and hasattr(vp.Proxy, "updateData"):
                vp.Proxy.updateData(obj, "FieldGraphJson")
        self._selection_changed()
        if getattr(self, "view", None) is not None:
            self.view.redraw()
