# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/primitive_commit.py

Everything the primitive creators write to the document: finalising a creation,
commit-and-enter-edit, persisting an edit session, and restoring the original
state on cancel.

Stateless mixin; `finish` itself stays on `PrimitiveCreatorBase` as the dispatcher
because `extrusion_creator.py` and `path_extrude_creator.py` override it and call
`_finalize_object`. `_on_committed` is `FldBase`'s hook, which creators override;
the commit code calls it through `self.`. The mixin must precede `FldSdfToolBase`
in the bases tuple, because `restore_original` exists on `FldBase` too.

The primitive creators commit a node of the SDF part
(`_commit_node`).
"""

import FreeCAD
import FreeCADGui
from PySide import QtCore
from freecad.fields.core import fld_logger
from freecad.fields.core.graph.primitive_access import (
    add_primitive_to_part, node_origin_mode, node_primitive, write_node_edge_blends,
    write_node_primitive)
from freecad.fields.core.render.fld_scene_voxel_renderer import FldSceneVoxelRenderer
from freecad.fields.core.objects.fld_object import apply_shaded_display_mode
from freecad.fields.core.mesh.fld_mesher import mesh_timer
from freecad.fields.core.sdf.primitive_sizes import default_sizes
from freecad.fields.tools.fld_base import ToolState, is_alive, undo_base_of

# Cell size for the preview timer label in `_do_commit`, in mm.
_PREVIEW_CELL_SIZE = 20.0


class PrimitiveCommitMixin:
    """The commit half of PrimitiveCreatorBase: finalize, commit-and-edit, persist an edit, restore."""

    # ------------------------------------------------------------------
    # OK before any viewport click
    # ------------------------------------------------------------------

    # `_pending_origin` (the Position typed before the first click, world, or None) and
    # `_default_len` (the default length, fixed on first use so the panel and the part agree)
    # are set in `PrimitiveCreatorBase.__init__`: a mixin carries no state.

    def is_unplaced(self):
        """True while a creation that starts with a placement click has had no click."""
        steps = self.CREATION_STEPS
        return (not getattr(self, "_is_editing", False) and bool(steps)
                and steps[0] == ToolState.PLACE_ANCHOR and self.state == steps[0])

    def default_parameters(self):
        """The panel sizes of an unplaced creation: `default_sizes` of this primitive."""
        if self._default_len is None:
            self._default_len = self._compute_default_size()
        return default_sizes(self.get_sdf_type(), self._default_len)

    def unplaced_parameters(self):
        """What the panel shows before the first click: the defaults, overridden by typed
        sizes. {} once placed, or for a primitive with no default sizes."""
        if not self.is_unplaced():
            return {}
        params = self.default_parameters()
        params.update({k: v for k, v in self._locked_params.items() if k in params})
        return params

    def _default_stage_point(self, state, origin, sizes):
        """The point accepted for creation stage `state` when nothing was dragged."""
        u, v, n = self._plane_axes()
        if state == ToolState.DRAG_XY:
            if "Length" in sizes:
                return origin + u * sizes["Length"] + v * sizes["Width"]
            return origin + u * sizes.get("Radius", sizes.get("Major Radius", 1.0))
        if state == ToolState.DRAG_Z:
            base = getattr(self, "_height_drag_base", None) or self._anchor_pt
            return base + n * sizes.get("Height", 1.0)
        # The torus' third click: the tube's outer edge.
        return origin + u * (sizes.get("Major Radius", 1.0) + sizes.get("Tube Radius", 1.0))

    def _place_default(self):
        """Run the creation stages with no drag: first point at the typed Position (the
        drawing plane's origin if none), then the default sizes, then the typed sizes."""
        wp = getattr(self, "working_plane", None)
        origin = (FreeCAD.Vector(self._pending_origin) if self._pending_origin is not None
                  else FreeCAD.Vector(wp.Base) if wp is not None else FreeCAD.Vector())
        sizes = self.unplaced_parameters()
        steps = self.CREATION_STEPS
        for i, state in enumerate(steps):
            pos = origin if i == 0 else self._default_stage_point(state, origin, sizes)
            self._on_stage_accept(state, pos)
            if i + 1 < len(steps):
                self.state = steps[i + 1]
        self._locked_params.update(sizes)
        self._apply_param_locks()

    def _undo_session_steps(self):
        """Cancel: undo the steps this session's drags added, back to the count
        recorded, so neither the document nor its undo list keeps them.
        A step the user already undid isn't undone twice, and nothing older is touched.
        """
        self._undo_to_base(self._edit_doc())

    def restore_original(self):
        self._restore_node()

    def _restore_node(self):
        """Cancel on an edited node: write the snapshot back (compare-first, so after
        `_undo_session_steps` it usually writes nothing), rebuild the SDF's branches from
        FieldGraphJson, which drops the live preview, then recompute. A node the undo
        removed (Cancel after creation) is not written."""
        sdf = getattr(self, "_sdf", None)
        if (sdf is None or not sdf.Document or not getattr(self, "_is_editing", False)
                or not hasattr(self, "_original_props")):
            return
        props = self._original_props
        try:
            self._write_node_snapshot(props)
            sdf.Proxy.drop_preview(sdf)
        except Exception as e:
            fld_logger.debug(f"PrimitiveCreatorBase._restore_node: {e}")
        view = self.view
        def _deferred_recompute(o=sdf, v=view):
            if not is_alive(o):
                fld_logger.debug("PrimitiveCreatorBase._restore_node: the object has gone")
                return
            try:
                if o.Document:
                    o.Document.recompute()
            except Exception as e:
                fld_logger.debug(f"PrimitiveCreatorBase._restore_node: {e}")
            if v:
                v.redraw()
        QtCore.QTimer.singleShot(0, _deferred_recompute)

    def _write_node_snapshot(self, props):
        """Write back snapshot props during cancel / restore."""
        if self._edited_node_exists():
            write_node_primitive(self._sdf, self._node_id, points=props.get("Points"),
                                 origin_mode=props.get("OriginMode"),
                                 frame=props.get("Placement"), scale=props.get("Scale"))
            if "EdgeBlends" in props:
                write_node_edge_blends(self._sdf, self._node_id, props["EdgeBlends"])

    def _edited_node_exists(self) -> bool:
        """Whether the edited node still exists in the graph."""
        return node_primitive(self._sdf, self._node_id) is not None

    @staticmethod
    def _same_placement(a, b, tol=1e-12):
        """Component-wise Placement equality: base and rotation quaternion (q and -q are
        the same rotation). Not `Placement.isSame`, which the headless mock lacks."""
        if (a.Base - b.Base).Length > tol:
            return False
        qa, qb = a.Rotation.Q, b.Rotation.Q
        dot = sum(x * y for x, y in zip(qa, qb))
        return abs(abs(dot) - 1.0) <= tol

    def _write_node_edit(self) -> bool:
        """Write the session's points, origin mode and frame to the edited node, compare-
        first (write_node_primitive), after settling the origin.
        The caller owns the transaction and the recompute. True if it assigned."""
        self._rebase_to_origin()
        points = self._get_final_points()
        if points is None:
            return False
        # A node with no origin_mode reads as the default, so writing the default back
        # would only turn an untouched node into an edit (and an undo step).
        mode = self._origin_mode
        if mode == self.DEFAULT_ORIGIN_MODE and node_origin_mode(self._sdf, self._node_id) is None:
            mode = None
        return write_node_primitive(self._sdf, self._node_id, points=points,
                                    origin_mode=mode,
                                    frame=self._get_placement(), scale=self._edit_scale)

    def _in_node_session(self):
        """True while the tool edits an existing node of a live part (the gizmo commit's test)."""
        sdf = getattr(self, "_sdf", None)
        return (getattr(self, "_is_editing", False) and getattr(self, "_node_id", None) is not None
                and sdf is not None and bool(sdf.Document))

    def _record_node_step(self, name):
        """Write the session's state to the edited node as one `name` undo step
        (`_write_node_edit`, compare-first: FreeCAD 26.3 drops the step when nothing
        changed). Aborts on error and re-raises. The recompute and the selection are
        deferred. The caller checks `_in_node_session()`."""
        sdf, node_id = self._sdf, self._node_id
        doc = sdf.Document
        doc.openTransaction(name)
        try:
            self._write_node_edit()
        except Exception:
            doc.abortTransaction()
            raise
        doc.commitTransaction()
        QtCore.QTimer.singleShot(0, lambda: self._commit_node_deferred(sdf, node_id))

    def _persist_node_edit(self):
        """Finish's write for a node: one "Edit <Name>" step (`_record_node_step`), empty
        and so dropped when every edit already recorded its own step.
        Recorded in a creation session too, since the node's creation is a step of
        its own."""
        try:
            self._record_node_step(f"Edit {self._primitive_name()}")
        except Exception as e:
            fld_logger.error(f"finish(): failed to commit the node edit: {e}")

    def _commit_node_deferred(self, sdf, node_id):
        """After a node edit: recompute the SDF, then select the node."""
        if not is_alive(sdf):
            fld_logger.debug("_commit_node_deferred: the object has gone")
            return
        try:
            sdf.touch()
            sdf.Document.recompute([sdf])
            self._select_node(sdf, node_id)
        except Exception as e:
            fld_logger.error(f"_commit_node_deferred: {e}")

    @staticmethod
    def _select_node(sdf, node_id):
        """Make node `node_id` of `sdf` the whole selection (the sub-element form)."""
        FreeCADGui.Selection.clearSelection()
        FreeCADGui.Selection.addSelection(sdf.Document.Name, sdf.Name, node_id)

    def _add_node(self, doc, points, placement):
        """Add the node to a new part. Returns (sdf, node_id)."""
        return add_primitive_to_part(
            doc, self.get_sdf_type(), points or [], frame=placement,
            origin_mode=self._origin_mode)

    def _commit_node(self, points, placement):
        """Add the drawn primitive to the SDF part as one
        "Create <Name>" undo step, then recompute the SDF and give it the shaded display
        mode. The creation preview label is released first. Returns (sdf, node id, the
        length of UndoNames before the step), the last None when the document keeps no
        undo list.

        Raises:
            ValueError: from add_primitive_to_part; the transaction is aborted.
        """
        doc = getattr(self, "doc", None) or FreeCAD.ActiveDocument
        self._drop_creation_preview()
        base = undo_base_of(doc)
        if placement is None:
            placement = self._get_placement()
        doc.openTransaction(f"Create {self._primitive_name()}")
        try:
            sdf, node_id = self._add_node(doc, points, placement)
        except Exception:
            doc.abortTransaction()
            raise
        doc.commitTransaction()
        sdf.Document.recompute([sdf])
        apply_shaded_display_mode(sdf)
        return sdf, node_id, base

    def _finalize_object(self, name, terminate=True):
        """Commit the preview object as the final result, upgrading its mesh resolution."""
        self._rebase_to_origin()   # obj.Placement lands on the chosen origin
        field = self._get_final_field()
        points = self._get_final_points()
        # Captured here, not read inside the deferred commit: with Auto Repeat on,
        # reset_state() runs synchronously right after this and hands the drawing
        # plane back, so a later read would store points and a placement from two
        # different frames and the solid would jump.
        placement = self._get_placement()
        if field is None:
            if terminate: self.terminate()
            return
        
        QtCore.QTimer.singleShot(0, lambda: self._do_commit(name, field, points, placement))
        if terminate:
            self.terminate()

    def _do_commit(self, name, field, points, placement=None):
        if not is_alive(getattr(self, "doc", None)):
            fld_logger.debug(f"_do_commit: the document has gone; {name} is not added")
            return
        try:
            sdf, node_id, _base = self._commit_node(points, placement)
        except Exception as e:
            fld_logger.error(f"_do_commit: failed to add {name}: {e}")
            return
        self._select_node(sdf, node_id)
        primitive_name = type(self).__name__.replace("Creator", "")
        mesh_timer.summary(f"{primitive_name} preview ({_PREVIEW_CELL_SIZE}mm)")


