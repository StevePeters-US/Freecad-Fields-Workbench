# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/primitive_preview.py

The live preview of the primitive creators and the typed-dimension locks that feed
it: the throttled field update, the boolean-parent renderer push, `update_ui`
(task-panel sync), and `set_parameters` / `_apply_param_locks`.

Stateless mixin. `update_preview` exists on `FldBase` and `FldSdfModifierToolBase`
too, so this mixin must precede `FldSdfToolBase` in the bases tuple or the primitive
override silently stops running. The subclass hook
stubs (`get_parameters`, `_apply_parameters`, `_update_ghost_visuals`) stay on
`PrimitiveCreatorBase`.
"""

import FreeCAD
from PySide import QtCore
from freecad.fields.core import fld_logger
from freecad.fields.core.render.fld_scene_voxel_renderer import FldSceneVoxelRenderer
from freecad.fields.core.objects.fld_surface_id import peek_surface_id, set_surface_id
from freecad.fields.core.sdf.sdf_constants import SURFACE_ID_UNSET
# No document object has the preview's name, so FldBase's orphan sweep also releases it when a tool ends.
from freecad.fields.core.render.field_appearance import CREATION_PREVIEW_NAME


#: Voxels across the shortest side of a shape still being drawn out. It is baked in full on every
#: mouse move, and a plain shape at a fine Voxel Resolution takes gigabytes.
PREVIEW_RESOLUTION = 128


def preview_voxel(field):
    """The voxel (mm) a creation preview bakes at: the part's own rule (`part_voxels`), at no more
    than PREVIEW_RESOLUTION; a shape that is still flat goes by its longest side."""
    from freecad.fields.core.fld_settings import get_voxel_grid_resolution
    lo, hi = field.bounding_box()
    sides = (hi.x - lo.x, hi.y - lo.y, hi.z - lo.z)
    return max(min(sides) / min(PREVIEW_RESOLUTION, max(8, get_voxel_grid_resolution())),
               max(sides) / (8 * PREVIEW_RESOLUTION))


class PrimitivePreviewMixin:
    """The live-preview half of PrimitiveCreatorBase: field push, boolean parents, panel sync, typed locks."""

    def update_preview(self):
        """Called on every mouse move by FldBase.handle_move. Updates the live mesh."""
        if getattr(self, "_terminated", False):
            return
        # In edit mode, use the edit-mode field builder which reads from self.points
        if getattr(self, "_is_editing", False):
            field = self._get_edit_preview_field()
        else:
            # _get_preview_field() rebuilds geometry from the creation state (mouse),
            # so any dimension the user typed has to be re-imposed on top of it.
            field = self._get_preview_field()
            if self._apply_param_locks():
                field = self._get_preview_field() or field
        # Panel mirrors the live geometry (position + dimensions) on every frame.
        self.update_ui()
        if field is None:
            return

        self._schedule_update(lambda: self._do_full_preview_update(field))

    def _do_full_preview_update(self, field=None):
        """Throttled update of both the mesh and the ghost visuals."""
        if field is None:
            field = (self._get_edit_preview_field()
                     if getattr(self, "_is_editing", False)
                     else self._get_preview_field())
        renderer = FldSceneVoxelRenderer.get_instance()
        renderer.begin_update_batch()
        try:
            self._apply_preview_field(field)
            self._update_ghost_visuals()
        finally:
            renderer.end_update_batch()
        if self.view:
            self.view.redraw()

    def _apply_preview_field(self, field):
        """Draw the live shape: an edited node through its SDF's branches (`_preview_node`);
        a primitive still being drawn under the creation preview label, as no node
        exists yet."""
        try:
            if getattr(self, "_node_id", None) is not None:
                self._preview_node()
                return
            doc = getattr(self, "doc", None) or FreeCAD.ActiveDocument
            if field is None or doc is None:
                return
            label = f"{doc.Name}.{CREATION_PREVIEW_NAME}"
            # No node yet, so the registry stamps nothing: reserve the document's next
            # unallocated id (read, not allocated) so the bake has a FieldMeta row.
            if getattr(field, "surface_id", SURFACE_ID_UNSET) == SURFACE_ID_UNSET:
                sid = peek_surface_id(doc)
                if sid != SURFACE_ID_UNSET:
                    set_surface_id(field, sid)
            field.render_voxel = preview_voxel(field)
            FldSceneVoxelRenderer.get_instance().update_field(label, field)
            self._creation_preview_label = label
        except Exception as e:
            fld_logger.debug(f"PrimitiveCreatorBase preview update error: {e}")
        finally:
            self._update_pending = False

    def _node_preview_graph(self):
        """Return the updated graph dict for previewing the edited node, or None."""
        from freecad.fields.core.graph.primitive_access import graph_with_primitive
        sdf = self._sdf
        if sdf is None or not sdf.Document:
            return None
        points = self._get_final_points()
        frame = self._get_placement()
        if points is None or frame is None:
            return None
        _graph, new = graph_with_primitive(sdf, self._node_id, points=points,
                                           origin_mode=self._origin_mode, frame=frame,
                                           scale=self._edit_scale)
        return new

    def _preview_node(self):
        """Draw the edited node as the tool holds it, through the SDF's branch build,
        writing nothing."""
        sdf = self._sdf
        if sdf is None or not sdf.Document:
            return
        new = self._node_preview_graph()
        if new is not None:
            sdf.Proxy.preview_graph(sdf, new)


    def _drop_creation_preview(self):
        """Release the creation preview label, if one is drawn (commit, reset, terminate)."""
        label = getattr(self, "_creation_preview_label", None)
        self._creation_preview_label = None
        self._pending_callback = None       # an update still waiting would draw it again
        if not label:
            return
        try:
            FldSceneVoxelRenderer.get_instance().unregister_field(label)
        except Exception as e:
            fld_logger.debug(f"{type(self).__name__}._drop_creation_preview: {e}")

    def update_ui(self):
        """Push the tool's current state into the task panel (no-op without one)."""
        panel = getattr(self, "panel", None)
        if panel is None:
            return
        try:
            panel.update_ui()
        except Exception as e:
            fld_logger.debug(f"{type(self).__name__}.update_ui: {e}")

    def set_parameters(self, params, changed=None):
        """Task panel entry point for typed dimensions.

        `changed` is the key the user actually edited; during creation only that
        key is pinned, so the mouse keeps driving the other dimensions.
        Before the first click there is no geometry: the value waits in `_locked_params`
        for the placement.
        """
        if self.is_unplaced():
            if changed is None:
                self._locked_params.update(params)
            elif changed in params:
                self._locked_params[changed] = params[changed]
            self.update_ui()
            return True
        if not self._apply_parameters(params):
            return False
        if not getattr(self, "_is_editing", False):
            if changed is None:
                self._locked_params.update(params)
            elif changed in params:
                self._locked_params[changed] = params[changed]
        if self.points:
            self._update_handle_positions(self.points)
        self._refresh_origin()
        self.update_preview()
        self.update_ui()
        if self.view:
            self.view.redraw()
        return True

    def _apply_param_locks(self):
        """Re-impose dimensions typed during creation. True if geometry changed."""
        if not self._locked_params or getattr(self, "_is_editing", False):
            return False
        params = self.get_parameters()
        if not params:
            return False
        merged = dict(params)
        dirty = False
        for key, val in self._locked_params.items():
            if key in merged:
                cur = merged[key]
                if isinstance(val, (int, float)) and isinstance(cur, (int, float)):
                    if abs(cur - val) > 1e-9:
                        merged[key] = val
                        dirty = True
                elif cur != val:
                    merged[key] = val
                    dirty = True
        if not dirty:
            return False
        return bool(self._apply_parameters(merged))
