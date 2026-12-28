# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import FreeCAD
import FreeCADGui
from PySide import QtCore
from freecad.fields.core.input.gizmo.models import GizmoFrame, Kind, handle_set, world_axes
from freecad.fields.core.input.gizmo.transform import delta_rotation
from freecad.fields.tools.fld_base import FldBase, recompute_later
from freecad.fields.tools.gizmo_driver import GizmoDriverMixin
from freecad.fields.core import fld_logger
from freecad.fields.ui_helpers import param_key, set_param_key, show_task_panel


class DirectionGizmoTarget:
    """The universal gizmo's `GizmoTarget` for a DirectionGizmoMixin tool (noise,
    heightmap, array). Arrows and plane squares
    move the tool's centre, rings turn its direction; no scale cubes. Every apply is a
    total from the snapshot; the tool's `_gizmo_*` hooks say what changes."""

    def __init__(self, tool):
        self.tool = tool
        self._snapshot = None       # the latest, for gizmo_commit

    def gizmo_frame(self):
        t = self.tool
        if getattr(t, "_target_obj", None) is None or t._node_gone():
            return None
        o = FreeCAD.Vector(t._gizmo_pivot())
        return GizmoFrame(o, t._gizmo_axes(), FreeCAD.Vector(o))

    def gizmo_handles(self):
        return self.tool._gizmo_handles()

    def gizmo_snapshot(self):
        self._snapshot = self.tool._gizmo_snapshot()
        return self._snapshot

    def gizmo_apply(self, snap, delta):
        t = self.tool
        if delta.handle.kind is Kind.ROTATE:
            t._gizmo_apply_rotation(snap, delta)
        else:
            t._gizmo_apply_translation(snap, delta.translation)
        t._gizmo_changed()

    def gizmo_restore(self, snap):
        self.tool._gizmo_restore(snap)
        self.tool._gizmo_changed()

    def gizmo_commit(self):
        self.tool._gizmo_committed(self._snapshot)

    def gizmo_snap_points(self):
        return []


class DirectionGizmoMixin(GizmoDriverMixin):
    """
    Mixin for SDF modifier tools that expose DirectionX/Y/Z on their target object
    and want a 3-ring rotation gizmo + direction arrow visual. The gizmo is the universal
    gizmo controller (`GizmoDriverMixin` routes the mouse to it).

    Host class requirements:
        self._target_obj        — a ModifierNodeAdapter: DirectionX/Y/Z, param_transform()
        self.points_root        — coin.SoAnnotation scene node
        self.view               — the 3D view
        self._commit_changes()  — defined by the concrete tool
        self.panel              — optional; `update_ui()` is called after each apply

    Hooks to override in subclasses: `_gizmo_handles`, `_gizmo_pivot`, `_gizmo_axes`,
    `_gizmo_origin_prop_names`, `_gizmo_translate_target`, `_gizmo_snapshot_props`,
    `_gizmo_apply_rotation`, `_gizmo_committed` and `_on_direction_changed` (called after
    direction updates; the default redraws the direction arrow only).
    """

    ARROW_COLOR = (0.62, 0.28, 0.95)   # purple

    # ── Node removed ──────────────────────────────────────────────────────────

    def _node_gone(self):
        """True when the edited node has left the graph (an undo of its Add step): the
        adapter then reads the part's own properties, so nothing of the node can be read."""
        obj = getattr(self, "_target_obj", None)
        return (getattr(obj, "_is_node_adapter", False) is True
                and obj._get_node_and_graph()[0] is None)

    def _remove_node_visuals(self):
        """Take down what is drawn from the node's values. Override to add to the arrow."""
        if getattr(self, "_arrow_root", None):
            self.points_root.removeChild(self._arrow_root)
            self._arrow_root = None

    def _after_undo(self):
        """An undo that removed the node hides the gizmo and the node's drawings, reading
        nothing; a redo brings them back."""
        if getattr(self, "_terminated", False) or not self._node_gone():
            super()._after_undo()
            return
        self._remove_node_visuals()
        self._update_gizmo()
        if self.view and hasattr(self.view, "redraw"):
            self.view.redraw()

    # ── Initialise / draw ─────────────────────────────────────────────────────

    def _gizmo_pivot(self):
        """The world centre: the node's param-frame origin."""
        import FreeCAD
        obj = getattr(self, "_target_obj", None)
        if not obj:
            return FreeCAD.Vector(0, 0, 0)
        return obj.param_transform().world_point((0.0, 0.0, 0.0))

    def _gizmo_origin_prop_names(self):
        """Return tuple of property names (X, Y, Z) to modify on translation drag, or None for Placement.Base."""
        return None

    def _gizmo_translate_target(self):
        """Object whose Placement a translation drag moves, when
        `_gizmo_origin_prop_names()` returns None: the node adapter itself (dragging moves
        the node's Placement in its param frame)."""
        return getattr(self, "_target_obj", None)

    def _local_direction(self):
        """DirectionX/Y/Z as the field reads them: the unit vector in the param frame, +Z
        when zero (SdfHeightmapField)."""
        import FreeCAD
        obj = self._target_obj
        d = FreeCAD.Vector(obj.DirectionX, obj.DirectionY, obj.DirectionZ)
        if d.Length < 1e-8:
            return FreeCAD.Vector(0, 0, 1)
        d.normalize()
        return d

    def _gizmo_direction_vector(self):
        """World-space direction arrow drawn by `_draw_direction_arrow()`: the param-frame
        Direction mapped to world."""
        return self._target_obj.param_transform().rigid_placement().Rotation.multVec(self._local_direction())

    def _gizmo_axes(self):
        """The frame's axes: the node's param-frame axes."""
        rot = self._target_obj.param_transform().rigid_placement().Rotation
        return {k: rot.multVec(v) for k, v in world_axes().items()}

    def _make_gizmo_target(self):
        return DirectionGizmoTarget(self) if getattr(self, "_target_obj", None) else None

    def _gizmo_handles(self):
        """The handles this tool has; only these are drawn (`handle_set`).
        Default: the old gizmo's arrows, plane squares and rings; no scale. A tool that
        needs fewer or more overrides it."""
        return handle_set(move="xyz", planes=("xy", "xz", "yz"), rotate="xyz", free_move=True)

    def _gizmo_snapshot_props(self):
        """The properties a transform may change, which Esc restores: the origin
        properties, if any, and DirectionX/Y/Z."""
        return tuple(self._gizmo_origin_prop_names() or ()) + ("DirectionX", "DirectionY", "DirectionZ")

    def _gizmo_snapshot(self):
        """Those properties, plus the translate target's Placement when there are no
        origin properties (`_placement`, else None)."""
        obj = self._target_obj
        snap = {n: getattr(obj, n) for n in self._gizmo_snapshot_props()}
        target = None if self._gizmo_origin_prop_names() else self._gizmo_translate_target()
        snap["_placement"] = (FreeCAD.Placement(target.Placement)
                              if target is not None and hasattr(target, "Placement") else None)
        return snap

    def _gizmo_restore(self, snap):
        obj = self._target_obj
        for n in self._gizmo_snapshot_props():
            setattr(obj, n, snap[n])
        if snap["_placement"] is not None:
            self._gizmo_translate_target().Placement = FreeCAD.Placement(snap["_placement"])

    def _gizmo_apply_translation(self, snap, tr):
        """Arrow or plane square: the centre = the snapshot's + `tr` (world)."""
        names = self._gizmo_origin_prop_names()
        if names:
            obj = self._target_obj
            frame = obj.param_transform()
            lin = frame.matrix(inverse=True)[:3, :3] @ [tr.x, tr.y, tr.z]   # world -> frame, linear part
            delta = FreeCAD.Vector(float(lin[0]), float(lin[1]), float(lin[2]))
            for n, c in zip(names, (delta.x, delta.y, delta.z)):
                setattr(obj, n, snap[n] + c)
        elif snap["_placement"] is not None:
            # A whole Placement: `.Placement.Base += tr` would change a copy.
            moved = FreeCAD.Placement(snap["_placement"])
            moved.move(tr)
            self._gizmo_translate_target().Placement = moved

    def _gizmo_apply_rotation(self, snap, delta):
        """Ring: the direction = the snapshot's, turned by the total. The turn is a world
        rotation, so the snapshot's Direction goes to world, turns, and comes back into the
        param frame. A ring about the direction itself changes nothing here;
        NoiseTool keeps that spin as its roll."""
        d = FreeCAD.Vector(snap["DirectionX"], snap["DirectionY"], snap["DirectionZ"])
        if d.Length < 1e-8:
            d = FreeCAD.Vector(0, 0, 1)
        obj = self._target_obj
        rot = obj.param_transform().rigid_placement().Rotation
        new = rot.inverted().multVec(delta_rotation(delta).multVec(rot.multVec(d)))
        new.normalize()
        obj.DirectionX, obj.DirectionY, obj.DirectionZ = new.x, new.y, new.z

    def _gizmo_changed(self):
        """After an apply or a restore: the arrow, the panel, the deferred recompute."""
        self._on_direction_changed()
        panel = getattr(self, "panel", None)
        if panel:
            panel.update_ui()
        self._commit_changes()

    def _gizmo_committed(self, snap):
        """After a transform is kept. Nothing by default: every apply already committed."""

    def _on_before_redraw(self):
        """After every commit, the gizmo's or the panel's: the gizmo follows the target."""
        self._update_gizmo()
        super()._on_before_redraw()

    def _direction_arrow_length(self):
        """40% of the bounding-box diagonal of the field under the modifier, else 50 mm."""
        try:
            field = self._target_obj.Proxy._resolve_source_field(self._target_obj)
            if field:
                bb_min, bb_max = field.bounding_box()
                diag = (bb_max - bb_min).Length
                if diag > 1.0:
                    return diag * 0.4
        except Exception as e:  # safe: the arrow falls back to 50 mm
            fld_logger.debug(f"DirectionGizmoMixin._direction_arrow_length failed: {e}")
        return 50.0

    def _draw_direction_arrow(self):
        import FreeCAD
        from pivy import coin
        from freecad.fields.core.input.fld_gizmo import FldTransformGizmo
        if getattr(self, "_arrow_root", None):
            try:
                self.points_root.removeChild(self._arrow_root)
            except Exception as e:
                from freecad.fields.core import fld_logger
                fld_logger.debug(f"DirectionGizmoMixin._draw_direction_arrow failed to remove child: {e}")
        self._arrow_root = coin.SoSeparator()
        self.points_root.addChild(self._arrow_root)
        obj = self._target_obj
        if not obj or self._node_gone():
            return
        origin = self._gizmo_pivot()
        dir_vec = self._gizmo_direction_vector()
        if dir_vec.Length < 1e-8:
            dir_vec = FreeCAD.Vector(0, 0, 1)
        else:
            dir_vec.normalize()
        color = self.ARROW_COLOR
        mat = coin.SoMaterial()
        mat.diffuseColor.setValue(*color)
        mat.specularColor.setValue(0.5, 0.5, 0.5)
        mat.shininess.setValue(0.5)
        self._arrow_root.addChild(mat)
        length = self._direction_arrow_length()
        shaft_r = length * 0.03
        cone_r  = length * 0.07
        shaft_h = length * 0.75
        cone_h  = length * 0.25
        sb_rot = FldTransformGizmo._axis_sb_rot(dir_vec)
        shaft_ctr = origin + dir_vec * (shaft_h * 0.5)
        xf_shaft = coin.SoTransform()
        xf_shaft.translation.setValue(shaft_ctr.x, shaft_ctr.y, shaft_ctr.z)
        xf_shaft.rotation.setValue(sb_rot)
        cyl = coin.SoCylinder()
        cyl.radius = shaft_r
        cyl.height = shaft_h
        shaft_sep = coin.SoSeparator()
        shaft_sep.addChild(xf_shaft)
        shaft_sep.addChild(cyl)
        self._arrow_root.addChild(shaft_sep)
        cone_ctr = origin + dir_vec * (shaft_h + cone_h * 0.5)
        xf_cone = coin.SoTransform()
        xf_cone.translation.setValue(cone_ctr.x, cone_ctr.y, cone_ctr.z)
        xf_cone.rotation.setValue(sb_rot)
        cone = coin.SoCone()
        cone.bottomRadius = cone_r
        cone.height = cone_h
        cone_sep = coin.SoSeparator()
        cone_sep.addChild(xf_cone)
        cone_sep.addChild(cone)
        self._arrow_root.addChild(cone_sep)

    def _on_direction_changed(self):
        """Called after direction updates during gizmo drag. Override to update extra visuals."""
        self._draw_direction_arrow()

    # ── Cleanup ───────────────────────────────────────────────────────────────

    def _gizmo_teardown(self):
        self._dispose_gizmo()
        if getattr(self, "_arrow_root", None):
            try:
                self.points_root.removeChild(self._arrow_root)
            except Exception as e:
                from freecad.fields.core import fld_logger
                fld_logger.debug(f"DirectionGizmoMixin._gizmo_teardown failed to remove arrow: {e}")
            self._arrow_root = None


class FldSdfToolBase(FldBase):
    """Common base for all SDF editing tools (primitives, noise, etc.)."""

    def _get_sdf_obj(self):
        """Return the active SDF FreeCAD object. Override in subclasses."""
        return None

    def edit_object_from_creation(self, mod_obj, select_node=None, undo_base=None):
        """Launch this tool for a newly-created modifier node, setting creation context
        before edit_object() so cancel() can clean up correctly even on init failure.
        OK selects `select_node` of mod_obj's object (the branch it was added to). Cancel
        undoes back to `undo_base`, the undo-list length before the command's Add step."""
        self._came_from_creation = True
        self._select_node = select_node
        self._undo_base = undo_base
        self.edit_object(mod_obj)



class ExpressionBindingMixin:
    """Lets widgets with the expression API (DynamicLimitSlider(expressions=True) or
    ExpressionDoubleSpinBox) drive params of the node a tool edits. The tool supplies
    `_expression_target()`."""

    def _expression_target(self):
        """The ModifierNodeAdapter of the node this tool edits, or None (creating, or no node)."""
        return None

    def bind_expression(self, widget, key):
        """Let `widget` drive param `key` of the edited node. Keys the widget `key` too,
        unless it already has a key."""
        if param_key(widget) is None:
            set_param_key(widget, key)
        if not hasattr(self, "_expr_widgets"):
            self._expr_widgets = []
        self._expr_widgets.append((widget, key))
        widget.expressionTyped.connect(lambda text: self._on_expression_typed(widget, key, text))
        widget.expressionCleared.connect(lambda value: self._on_expression_cleared(key, value))

    def refresh_expressions(self):
        """Show every bound widget's expression state from the node (call after the panel loads)."""
        ad = self._expression_target()
        if ad is None:
            return
        for widget, key in getattr(self, "_expr_widgets", []):
            text = ad.expression(key)
            shown = widget.value()
            if text:
                try:
                    shown = ad.resolved(key)
                except KeyError as e:
                    fld_logger.debug(f"refresh_expressions: {key!r} names nothing in the node: {e}")
            widget.setDriven(text, shown)

    def unbind_expression(self, widget):
        """Stop `widget` driving a param: drop its entries from the bound list."""
        self._expr_widgets = [(w, k) for w, k in getattr(self, "_expr_widgets", []) if w is not widget]

    def _reset_expressions(self):
        self._expr_widgets = []

    def _on_expression_typed(self, widget, key, text):
        from freecad.fields.core.graph.param_expressions import ExpressionError
        ad = self._expression_target()
        if ad is None:
            fld_logger.warn("Expressions need a node being edited.")
            return
        try:
            # One action, one undo step: the expression and whatever the tool writes in
            # reply (Panel's LayoutLock, a recompute) share the step.
            with ad.edit_step(f"Expression {key}"):
                value = ad.set_expression(key, text)
                widget.setDriven(text.lstrip("="), value)
                self._after_expression_set(key)
        except ExpressionError as e:
            fld_logger.warn(f"{key}: {e} — the value is unchanged.")
            widget.setDriven(ad.expression(key), widget.value())

    def _after_expression_set(self, key):
        """Called after an expression was stored on param `key`; the tool redraws/recomputes here."""

    def _on_expression_cleared(self, key, value):
        ad = self._expression_target()
        if ad is not None:
            ad.clear_expression(key, value)


class FldSdfModifierToolBase(ExpressionBindingMixin, FldSdfToolBase):
    """
    Shared edit/cancel/commit lifecycle for SDF modifier tools (Twist, Bend, Lattice,
    Noise, Heightmap). Each concrete tool only needs to:
      - implement _make_panel()
      - override edit_object() to add tool-specific visuals,
        always calling super() first
      - override _on_before_redraw() for commit-time extras

    Recompute on every property edit is deferred via QTimer to avoid re-entrant
    recompute storms while a slider/gizmo drag is firing _commit_changes() rapidly.
    """

    def __init__(self):
        super().__init__()
        self._target_obj = None
        self._is_editing = False
        self._came_from_creation = False  # True when cmd created the object before opening the tool
        self._select_node = None            # the branch's node, selected again on OK

    def _make_panel(self):
        """Return a new task panel bound to this tool. Override in subclasses."""
        raise NotImplementedError("modifier tool must implement _make_panel()")

    def _post_init(self):
        super()._post_init()
        if not getattr(self, "_terminated", False) and self._is_editing:
            self.panel = self._make_panel()
            gui_doc = FreeCADGui.getDocument(self.doc.Name)
            if not show_task_panel(self.panel, gui_doc):
                self.panel = None
                self.terminate()
                return
            self._dialog_open = True
            self._wire_drag_steps()

    def _wire_drag_steps(self):
        """A whole slider drag on the panel is one undo step: press opens it, every
        handler call joins it, release commits it. The panel's own press/release slots
        were connected earlier, so this runs first on the widget's own signal."""
        from freecad.fields.core.input.fld_gui_utils import _DynamicLimitSliderBase
        form = getattr(self.panel, "form", None)
        if form is None:
            return
        for sl in form.findChildren(_DynamicLimitSliderBase):
            sl.dragStarted.connect(self.begin_edit_step)
            sl.dragFinished.connect(self.end_edit_step)

    def _graph_adapter(self):
        obj = self._target_obj
        return obj if getattr(obj, "_is_node_adapter", False) is True else None

    def begin_edit_step(self):
        """Open the undo step a slider drag shares; no-op for a legacy (non-graph) object."""
        ad = self._graph_adapter()
        if ad is not None:
            ad.begin_step()

    def end_edit_step(self, commit=True):
        """Close the drag's step: commit, or abort when `commit` is False or the drag
        ended where it began."""
        ad = self._graph_adapter()
        if ad is not None:
            ad.end_step(commit)

    def abort_edit_step(self):
        """Close whatever step is open, undoing it (Cancel mid-drag)."""
        ad = self._graph_adapter()
        if ad is not None:
            ad.abort_step()

    def _expression_target(self):
        """The ModifierNodeAdapter of the node this tool edits, or None (creating, or no node)."""
        return self._graph_adapter()

    def _after_expression_set(self, key):
        self._commit_changes()

    def _do_terminate(self):
        """Any other end of the tool mid-drag (Accept, a tool switch): keep what was drawn."""
        self._reset_expressions()
        ad = self._graph_adapter()
        if ad is not None:
            ad.end_step()
        super()._do_terminate()

    def _get_sdf_obj(self):
        return self._target_obj

    def edit_object(self, obj):
        super().edit_object(obj)
        self._target_obj = obj
        self._is_editing = True
        # Cancel undoes back here. A launching command that added the node passed its own
        # base (edit_object_from_creation), so its Add step goes too; keep that one.
        if getattr(self, "_undo_base", None) is None:
            self._mark_undo_base(getattr(obj, "Document", None))
        self._show_cutter_ghost()
        fld_logger.info(f"{type(self).__name__} activated for {obj.Label}")

    def _show_cutter_ghost(self):
        """A modified cutter is hidden: draw it as a ghost on what it cuts until the tool ends."""
        ad = self._graph_adapter()
        if ad is None:
            return
        from freecad.fields.core.graph.part_combine import live_cuts
        part = ad._obj
        cuts = live_cuts(part.Document, part.Name)
        if cuts:
            from freecad.fields.tools.cutter_session_tool import show_ghost_for
            show_ghost_for(self, cuts)

    def cancel(self):
        """Cancel: undo this session's steps back to `_undo_base` (marked by the launching
        command before its Add step, else when the tool opened), then end the tool. A
        document with no undo can't: the command's `_undo_fallback` takes its step back, or
        else the node it added is written away."""
        if getattr(self, "_terminated", False):
            return               # FreeCAD rejects the panel after the tool has ended
        self.abort_edit_step()   # Cancel mid-drag: the open step is undone, not left open
        if getattr(self, "_update_pending", False):
            self._fire_pending_update()
        target = self._target_obj
        doc = getattr(target, "Document", None)
        if getattr(self, "_undo_base", None) is not None or self._undo_fallback is not None:
            self._undo_to_base(doc)
        elif (getattr(self, "_came_from_creation", False)
                and getattr(target, "_is_node_adapter", False)):
            target.remove_node()
        self._came_from_creation = False
        if doc:
            recompute_later(doc)
        self._target_obj = None
        self._is_editing = False
        self.terminate()

    def handle_click(self, event_dict):
        return True

    def _on_before_redraw(self):
        """Hook called right before view.redraw() in _commit_changes(). Override to
        refresh tool-specific visuals (e.g. a direction arrow) that depend on the
        just-committed property values."""
        pass

    def _commit_changes(self, force=False):
        if force:
            if getattr(self, "_update_pending", False):
                self._update_pending = False
                self._pending_callback = None
            self._do_commit_changes()
        else:
            self._schedule_update(self._do_commit_changes)

    def _do_commit_changes(self):
        obj = self._target_obj
        if obj and hasattr(obj, "Proxy") and hasattr(obj.Proxy, "execute"):
            obj.touch()
            ad = self._graph_adapter()
            sdf = ad._obj if ad is not None else obj
            doc = getattr(sdf, "Document", None)
            if doc:
                recompute_later(doc, [sdf])
                # The SDF part draws per branch (<Doc>.<Obj>#<id>): rebuild, then send
                # only the branches that changed.
                sdf.Proxy.get_sdf_field(sdf)
                sdf.Proxy.publish_branches(sdf)
            self._on_before_redraw()
            if self.view:
                self.view.redraw()

    def finish(self):
        if getattr(self, "_update_pending", False):
            self._fire_pending_update()
        self.end_edit_step()   # Accept mid-drag: the step commits
        self._is_editing = False
        ad, node = self._graph_adapter(), self._select_node
        self.terminate()
        if ad is not None and node:
            FreeCADGui.Selection.clearSelection()
            FreeCADGui.Selection.addSelection(ad.Document.Name, ad.Name, node)

    def update_preview(self):
        """No-op: modifier tools have no click-drag placement preview to update."""
        pass
