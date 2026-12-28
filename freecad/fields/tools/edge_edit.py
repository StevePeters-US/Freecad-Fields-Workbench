# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""tools/edge_edit.py -- a shape's edges in Edit Shape.

`EdgeEditMixin` is a cooperative layer over `PrimitiveCreatorBase` (every override calls
`super()`), reusable by any edge editor. It lives outside the `primitive_*` modules because
no method may be defined in two of them, and it must come
first in the bases so its overrides win. While the tool edits a node whose shape has edges
(`SdfField.blend_edges`: a box, a cylinder) it:

- draws the edges all the time (`EdgeBlendOverlay`: idle, hovered, picked looks);
- picks them with the mouse. Priority under the cursor: a point handle, then a gizmo
  handle, then an edge. Edge and point selections are exclusive: picking one clears the
  other, a click on nothing clears both (Shift keeps both);
- gives the picked edges a fillet or a bevel from the "Edge Blend" menu, the panel's Edges
  section, or the size arrow (`EdgeBlendGizmoTarget`, on the last-picked edge);
- follows Edit Shape's undo model: one "Edit Edge Blends" step per blend change, and Cancel
  undoes the session's steps (`primitive_commit`);
- builds its edges from the tool's own points (`_get_final_points()`), so they follow a
  resize live (`_preview_node`), and shows points and blends together in the preview
  (`_node_preview_graph`).

Inert (no overlay, no menu entry, the point gizmo) when the node's shape has no edges
(sphere, torus) or the tool is not editing a node.
"""
import math

import FreeCAD
from PySide import QtCore, QtWidgets



def translate(context, text):
    """`QApplication.translate`, looked up when called."""
    return QtWidgets.QApplication.translate(context, text)

from freecad.fields.core import fld_logger
from freecad.fields.core.graph.modifier_access import doc_step
from freecad.fields.core.graph.primitive_access import (
    graph_with_edge_blends, node_points, node_primitive, set_edge_blends_param,
    write_node_edge_blends)
from freecad.fields.core.input.fld_menu_tree import MenuItem
from freecad.fields.core.input.gizmo.models import GizmoFrame, Kind, ParamEntry, handle_set
from freecad.fields.core.sdf import sdf_edge_blend as eb

UNDO_NAME = "Edit Edge Blends"
DEFAULT_SIZE_FRACTION = 0.25     # a sharp edge's size under Fillet/Bevel, of its max_size
ENTRY_LABELS = {eb.FILLET: "Fillet Radius", eb.BEVEL: "Bevel Size"}
KIND_LABELS = {eb.FILLET: "Fillet", eb.BEVEL: "Bevel"}


def node_blend_edges(sdf, node_id):
    """[EdgeInfo] of Primitive `node_id`'s shape, in the node's frame: [] when it is not a
    Primitive node, its shape has no edges, or its points don't describe one."""
    from freecad.fields.core.sdf.point_primitives import build_point_primitive_field
    node = node_primitive(sdf, node_id)
    if node is None:
        return []
    try:
        field = build_point_primitive_field(node["params"].get("sdf_type", ""),
                                            node_points(sdf, node_id), None)
    except ValueError:
        return []
    return field.blend_edges() if field is not None else []


class EdgeBlendGizmoTarget:
    """The universal gizmo's target (`universal_gizmo` contracts): one Local arrow on the
    tool's active edge, along the inward bisector of its faces. A drag sets the picked
    edges' size, previewing only; its commit records the one "Edit Edge Blends" step
    (`_record_edge_step`)."""

    def __init__(self, tool):
        self.tool = tool

    def gizmo_frame(self):
        t = self.tool
        e = t._active_edge()
        place = t._get_placement() if e is not None else None
        if place is None:
            return None
        origin = t.to_global(FreeCAD.Vector(*e.handle_point))
        x = place.Rotation.multVec(FreeCAD.Vector(*e.handle_dir)) * -1.0
        x.normalize()
        ref = FreeCAD.Vector(0, 0, 1) if abs(x.z) < 0.9 else FreeCAD.Vector(1, 0, 0)
        y = ref.cross(x)
        y.normalize()
        z = x.cross(y)
        return GizmoFrame(origin, {"x": x, "y": y, "z": z}, FreeCAD.Vector(origin))

    def gizmo_handles(self):
        t = self.tool
        if t._active_edge() is None or getattr(t, "_gizmo_space", "local") != "local":
            return frozenset()
        return handle_set(move="x")

    def gizmo_snapshot(self):
        t = self.tool
        return {"blends": dict(t._blends), "size": t._active_size()}

    def gizmo_apply(self, snapshot, delta):
        t = self.tool
        t._blends = dict(snapshot["blends"])
        size = snapshot["size"] + delta.translation.dot(delta.axes["x"])
        t.set_blend(t._drag_kind(), max(0.0, size), record=False)

    def gizmo_restore(self, snapshot):
        t = self.tool
        t._blends = dict(snapshot["blends"])
        t.update_preview()

    def gizmo_commit(self):
        """The drag's one step. Outside a node session (nothing to write) it records none."""
        t = self.tool
        if t._in_node_session():
            t._record_edge_step()

    def gizmo_snap_points(self):
        return []

    def gizmo_entry(self, snapshot, handle):
        t = self.tool
        if handle.kind is not Kind.TRANSLATE or t._active_edge() is None:
            return None
        return ParamEntry(ENTRY_LABELS[t._drag_kind()], "mm", [t._active_size()])

    def gizmo_apply_entry(self, snapshot, values):
        t = self.tool
        t.set_blend(t._drag_kind(), max(0.0, float(values[0])), record=False)


class EdgeEditMixin:
    """The edges half of `PrimitiveCreatorBase`: picking, blends, the size arrow."""

    # Class defaults, so a tool that never ran `_enter_edge_edit` is inert. Never mutated in
    # place: every change assigns a new object.
    _edges = ()                 # [EdgeInfo], node coordinates
    _edge_selection = ()        # picked edge names, in click order (the last is active)
    _blends = {}                # {edge name: (kind, size)}: what the session holds
    _edge_overlay = None
    _kind = eb.FILLET           # the panel's kind, for edges that have no blend yet

    # --- session --------------------------------------------------------
    def _enter_edge_edit(self):
        """Load the node's edges and blends and draw them, when editing a node that has
        edges. The edges come from the node's stored points (the creator's own layout of
        its points is not done yet when edit mode is entered)."""
        self._leave_edge_edit()
        sdf, node_id = getattr(self, "_sdf", None), getattr(self, "_node_id", None)
        if not getattr(self, "_is_editing", False) or sdf is None or node_id is None:
            return
        self._edges = node_blend_edges(sdf, node_id)
        self._blends = self._node_blends()
        self._kind = eb.FILLET
        if self._edges and self.view is not None:
            from freecad.fields.tools.edge_blend_overlay import EdgeBlendOverlay
            self._edge_overlay = EdgeBlendOverlay(self.view, self._edges, self._edge_to_world)
            self._edge_overlay.set_selected(self._edge_selection)

    def _node_blends(self):
        """{edge name: (kind, size)} the edited node holds."""
        node = node_primitive(self._sdf, self._node_id)
        entries = (node["params"].get("edge_blends") or []) if node else []
        return eb.parse_edge_blends(entries, list(self._edges))

    def _leave_edge_edit(self):
        """Take the overlay out of the scene and forget the edges."""
        if self._edge_overlay is not None:
            self._edge_overlay.remove()
        self._edge_overlay = None
        self._edges = ()
        self._edge_selection = ()
        self._blends = {}

    def _live_edges(self):
        """[EdgeInfo] of the shape as the tool holds it now, [] when its points don't
        describe one."""
        from freecad.fields.core.graph.primitive_access import node_primitive_type
        from freecad.fields.core.sdf.point_primitives import build_point_primitive_field
        sdf_type = node_primitive_type(self._sdf, self._node_id)
        points = self._get_final_points()
        if not sdf_type or not points:
            return []
        try:
            field = build_point_primitive_field(sdf_type, points, None)
        except ValueError:
            return []
        return field.blend_edges() if field is not None else []

    def _edge_to_world(self, p):
        """A polyline point (node coordinates) in world space."""
        return self.to_global(FreeCAD.Vector(*p))

    def _refresh_edges(self):
        """Rebuild the edges from the tool's points and move the drawn lines: a resize
        keeps the names. A shape that doesn't build for a moment keeps the last edges."""
        live = self._live_edges()
        if live:
            self._edges = live
        if self._edge_overlay is not None and self._edges:
            self._edge_overlay.set_edges(self._edges, self._edge_to_world)

    # --- queries --------------------------------------------------------
    def edge_names(self):
        return [e.name for e in self._edges]

    def edge_selection(self):
        return list(self._edge_selection)

    def selection_summary(self):
        """{"count", "kind", "size"} of the picked edges: kind is "fillet", "bevel",
        None (all sharp) or "mixed"; size is the common size (0.0 when all sharp) or None
        when the sizes differ. Nothing picked: count 0, kind None, size None."""
        if not self._edge_selection:
            return {"count": 0, "kind": None, "size": None}
        blends = [self._blends.get(n) for n in self._edge_selection]
        kinds = {b[0] if b else None for b in blends}
        sizes = {round(b[1], 9) if b else 0.0 for b in blends}
        return {"count": len(blends),
                "kind": kinds.pop() if len(kinds) == 1 else "mixed",
                "size": sizes.pop() if len(sizes) == 1 else None}

    def blend_of(self, name):
        """(kind, size) on edge `name`, or None (sharp)."""
        return self._blends.get(name)

    def _active_edge(self):
        """The EdgeInfo of the last-picked edge, or None."""
        if not self._edge_selection:
            return None
        name = self._edge_selection[-1]
        return next((e for e in self._edges if e.name == name), None)

    def _active_size(self):
        e = self._active_edge()
        blend = self._blends.get(e.name) if e is not None else None
        return blend[1] if blend else 0.0

    def _drag_kind(self):
        """The active edge's own kind when it has a blend, else the panel's kind."""
        e = self._active_edge()
        blend = self._blends.get(e.name) if e is not None else None
        return blend[0] if blend else self._kind

    # --- selection ------------------------------------------------------
    def select_edge(self, name, toggle=False):
        """A click on edge `name` (None: a click that hit no edge), by the node-selection
        rule (`fld_tool_manager.try_sdf_selection`): with `toggle` (Shift or Ctrl) an
        unpicked edge is added and a picked one removed, and a miss changes nothing;
        without it the selection becomes [name], and a miss clears it. A non-empty edge
        selection clears the picked points. The panel's kind follows the active edge's
        blend. The gizmo's target changes (a rebuilt controller) only when the selection
        goes empty to non-empty or back."""
        if name is not None and name not in self.edge_names():
            name = None
        sel = list(self._edge_selection)
        if name is None:
            if not toggle:
                sel = []
        elif toggle:
            if name in sel:
                sel.remove(name)
            else:
                sel.append(name)
        else:
            sel = [name]
        if sel:
            self._set_selection([])         # edges and points are exclusive
        self._set_edge_selection(sel)
        self._kind = self._drag_kind()
        self.update_ui()

    def _set_edge_selection(self, sel):
        """Show `sel` as the picked edges; rebuild the gizmo when its target changes."""
        was = bool(self._edge_selection)
        self._edge_selection = list(sel)
        if self._edge_overlay is not None:
            self._edge_overlay.set_selected(self._edge_selection)
        if was != bool(self._edge_selection):
            self._init_gizmo()
        else:
            self._update_gizmo()
        if self.view is not None:
            self.view.redraw()

    # --- blends ---------------------------------------------------------
    def set_blend(self, kind, size, record=True):
        """Give every picked edge a `kind` blend ("fillet" or "bevel") of `size` mm, each
        clamped to its edge's max_size; 0 makes them sharp. Previews, then (`record`, in a
        node session) records one "Edit Edge Blends" step. Returns the names of the edges
        whose size was clamped.

        Raises:
            ValueError: `kind` is not a blend kind, or `size` is not a finite number >= 0.
        """
        if kind not in eb.BLEND_KINDS:
            raise ValueError(f"edge blend kind {kind!r} is not fillet or bevel")
        size = float(size)
        if not math.isfinite(size) or size < 0.0:
            raise ValueError(f"edge blend size {size} must be >= 0")
        by_name = {e.name: e for e in self._edges}
        blends, clamped = dict(self._blends), []
        for name in self._edge_selection:
            s = min(size, by_name[name].max_size)
            if s < size:
                clamped.append(name)
            if s > 0.0:
                blends[name] = (kind, s)
            else:
                blends.pop(name, None)
        self._blends = blends
        self._kind = kind
        self._blends_changed(record)
        return clamped

    def set_kind(self, kind, record=True):
        """The panel's kind becomes `kind`; every picked edge that has a blend changes to
        it at the same size. Sharp edges stay sharp.

        Raises:
            ValueError: `kind` is not a blend kind.
        """
        if kind not in eb.BLEND_KINDS:
            raise ValueError(f"edge blend kind {kind!r} is not fillet or bevel")
        self._kind = kind
        blends = dict(self._blends)
        for name in self._edge_selection:
            if name in blends:
                blends[name] = (kind, blends[name][1])
        self._blends = blends
        self._blends_changed(record)

    def clear_blend(self, record=True):
        """Make every picked edge sharp."""
        blends = dict(self._blends)
        for name in self._edge_selection:
            blends.pop(name, None)
        self._blends = blends
        self._blends_changed(record)

    def apply_kind(self, kind):
        """The menu's Fillet / Bevel: each picked blended edge changes kind at its size;
        each sharp one gets `DEFAULT_SIZE_FRACTION` of its max_size. One step.

        Raises:
            ValueError: `kind` is not a blend kind.
        """
        if kind not in eb.BLEND_KINDS:
            raise ValueError(f"edge blend kind {kind!r} is not fillet or bevel")
        by_name = {e.name: e for e in self._edges}
        blends = dict(self._blends)
        for name in self._edge_selection:
            current = blends.get(name)
            size = current[1] if current else DEFAULT_SIZE_FRACTION * by_name[name].max_size
            if size > 0.0:
                blends[name] = (kind, size)
        self._blends = blends
        self._kind = kind
        self._blends_changed(True)

    def _blends_changed(self, record):
        """After the session's blends changed: preview, then record the step."""
        self.update_preview()
        if record and self._in_node_session():
            self._record_edge_step()

    def _record_edge_step(self):
        """Write the session's blends to the edited node as one "Edit Edge Blends" undo
        step. Nothing (no transaction) when the node already holds them: FreeCAD 1.1 keeps
        an empty step. Aborts on error and re-raises. Returns whether it wrote. The caller
        checks `_in_node_session()`."""
        sdf, node_id = self._sdf, self._node_id
        entries = eb.blend_entries(self._blends)
        graph, new = graph_with_edge_blends(sdf, node_id, entries)
        if new == graph:
            return False
        with doc_step(sdf.Document, UNDO_NAME):
            write_node_edge_blends(sdf, node_id, entries)
        return True

    def _gizmo_in_open_step(self):
        """True while the edge arrow is the gizmo: its commit opens its own "Edit Edge
        Blends" transaction, so the controller's "Transform" one would only rename it."""
        if self._edge_selection and self._is_editing:
            return True
        return super()._gizmo_in_open_step()

    # --- preview --------------------------------------------------------
    def _node_preview_graph(self):
        """The creator's graph (the tool's points) with the session's blends on the node,
        so the preview shows both."""
        new = super()._node_preview_graph()
        if new is not None and self._edges:
            set_edge_blends_param(new, self._node_id, eb.blend_entries(self._blends))
        return new

    def _preview_node(self):
        """Draw the node, then move the edges to the shape's new size."""
        super()._preview_node()
        self._refresh_edges()

    # --- picking --------------------------------------------------------
    @staticmethod
    def _cursor(event_dict):
        from freecad.fields.core.input.input_manager import FldInputManager
        pos = FldInputManager.get_instance().get_mouse_pos(event_dict)
        return (float(pos[0]), float(pos[1]))

    def pick_edge(self, cursor):
        """Name of the edge under `cursor` ((x, y) logical pixels), or None. A visible edge
        beats a hidden one: an edge point is hidden when the SDF surface on the cursor's
        ray lies in front of it by more than two handle radii."""
        if not self._edges or self.view is None:
            return None
        from freecad.fields.core.input.edge_picking import nearest_polyline
        from freecad.fields.core.input.view_projector import ViewProjector
        polylines = [[self._edge_to_world(p) for p in e.polyline] for e in self._edges]
        vp = ViewProjector(self.view)
        hit = nearest_polyline(polylines, vp.project_to_screen, cursor,
                               visible=self._visibility(vp, cursor))
        return None if hit is None else self._edges[hit[0]].name

    def _visibility(self, vp, cursor):
        """world point -> visible?, from one ray through `cursor` and its SDF hit."""
        base, direction = vp.get_ray({"Position": cursor})
        if base is None or direction is None:
            return None
        hit = vp.get_sdf_hit({"Position": cursor})
        if hit is None:
            return None
        surface_depth = (hit[0] - base).dot(direction)

        def visible(world_pt):
            p = FreeCAD.Vector(*world_pt)
            tol = 2.0 * self._compute_handle_radius(p)
            return (p - base).dot(direction) <= surface_depth + tol
        return visible

    def _hover_edge(self, name):
        """Light edge `name` (None: none)."""
        if self._edge_overlay is not None and self._edge_overlay.set_hover(name) and self.view:
            self.view.redraw()

    def _tool_hover(self, event_dict):
        """A point under the mouse wins (True: the gizmo does not hover); else light the
        edge under it and return False, so the gizmo hovers as well."""
        if super()._tool_hover(event_dict):
            self._hover_edge(None)
            return True
        if self._edges:
            self._hover_edge(self.pick_edge(self._cursor(event_dict)))
        return False

    def _tool_press(self, event_dict):
        """Priority: a point (the creator's), then a gizmo handle (False: the gizmo takes
        it), then an edge."""
        if super()._tool_press(event_dict):
            if self._edge_selection:
                self._set_edge_selection([])
            return True
        if not self._edges:
            return False
        ctl = self.gizmo_controller
        pos = event_dict.get("Position")
        if ctl is not None and pos is not None:
            ctl.hover(pos)
            if ctl.highlighted:
                return False
        name = self.pick_edge(self._cursor(event_dict))
        if name is None:
            return False
        from freecad.fields.core.input.input_manager import FldInputManager
        im = FldInputManager.get_instance()
        self.select_edge(name, toggle=im.is_shift_down() or im.is_ctrl_down())
        return True

    def _press_missed(self, event_dict):
        """A press on nothing: without Shift the picked edges go, then the creator's rule
        clears the points."""
        shift = bool(event_dict.get("Modifiers", QtCore.Qt.NoModifier) & QtCore.Qt.ShiftModifier)
        if not shift and self._edge_selection:
            self.select_edge(None)
        return super()._press_missed(event_dict)

    # --- gizmo ----------------------------------------------------------
    def _make_gizmo_target(self):
        if self._edge_selection and self._is_editing:
            return EdgeBlendGizmoTarget(self)
        return super()._make_gizmo_target()

    # --- menu -----------------------------------------------------------
    def _edge_menu_item(self):
        """"Edge Blend" > Fillet, Bevel, Clear Blend while edges are picked; else None."""
        if not self._edge_selection:
            return None
        kind = self.selection_summary()["kind"]
        any_blend = any(n in self._blends for n in self._edge_selection)
        return MenuItem("Edge Blend", children=[
            MenuItem("Fillet", action=lambda: self.apply_kind(eb.FILLET),
                     checked=kind == eb.FILLET),
            MenuItem("Bevel", action=lambda: self.apply_kind(eb.BEVEL),
                     checked=kind == eb.BEVEL),
            MenuItem("Clear Blend", action=self.clear_blend, enabled=any_blend,
                     disabled_reason=(None if any_blend else translate(
                         "EdgeEditMixin", "No blend on the selected edges.")))])

    # --- undo -----------------------------------------------------------
    def _edge_after_undo(self):
        """An undo or redo landed: take the node's blends back, drop picked edges that
        are gone, redraw the edges and the preview."""
        if not self._edges and self._edge_overlay is None:
            return
        self._blends = self._node_blends()
        keep = [n for n in self._edge_selection if n in self.edge_names()]
        self._refresh_edges()
        self._set_edge_selection(keep)
        self._do_full_preview_update()
