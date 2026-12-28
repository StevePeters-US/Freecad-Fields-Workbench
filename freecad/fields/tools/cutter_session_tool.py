# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""tools/cutter_session_tool.py

The Edit Cutter session (AUP-018F): double-click a live cutter in the tree, double-click a hole's
face in the 3D view, or run Fields_EditCutter. One session opens the cutter's node graph, draws the
cutter hatched (the cut Boolean's `"ghost": True`) on the part it cuts, selects the
cutter and puts the universal gizmo on it. Dragging the gizmo moves the CUTTER PART's
Placement (part_combine.set_instance_placement on a live cut), so every hole it makes moves live;
a scale cube writes the cutter part's output scale (api.set_part_output_scale). A cutter made
from another object is moved by the Transform on top of its graph (LinkedCutterGizmoTarget).
Close, Esc or ending the tool clears the ghost; everything done is one "Edit Cutter" undo step.

A cutter that is one primitive is edited with the primitive's own tool instead
(edit_primitive_cutter), so its radius or side lengths are there to drag and type.
"""
import json

import FreeCAD
import FreeCADGui

from freecad.fields.core import fld_logger
from freecad.fields.core.input.gizmo.models import AXES, Kind, handle_set, world_axes
from freecad.fields.core.input.gizmo.transform import delta_rotation, positive_scale
from freecad.fields.tools.instance_gizmo_tool import (
    InstanceGizmoTarget, InstanceGizmoTool, InstanceTaskPanel)


def set_ghost(part, bid, on):
    """Set (`on`) or clear Boolean `bid`'s `"ghost"` param in `part`'s graph and touch `part`.
    No such node: nothing. Does not recompute; the caller owns the transaction."""
    from freecad.fields.api import _write_node_params

    graph = json.loads(part.FieldGraphJson or "{}")
    if not any(n.get("id") == bid for n in graph.get("nodes", [])):
        return

    def upd(params):
        if on:
            params["ghost"] = True
        else:
            params.pop("ghost", None)

    _write_node_params(part, bid, upd, step=None)


_ghost_tool = {}        # (document, part) -> the tool the part's ghost is drawn for


def show_ghost_for(tool, cuts):
    """Draw the ghost of each (part, Boolean id) of `cuts` until `tool` ends. A tool that opens
    before the last one has finished ending takes the ghost over."""
    from freecad.fields.core.graph.sdf_parts import still_in_document
    keys = {(part.Document.Name, part.Name): part for part, _bid in cuts}

    def end():
        for key, part in keys.items():
            if _ghost_tool.get(key) is tool:
                del _ghost_tool[key]
                if still_in_document(part):
                    part.Proxy.show_tool_ghost(part, None)
    tool.on_end = end
    for key in keys:
        _ghost_tool[key] = tool
    for part, bid in cuts:
        part.Proxy.show_tool_ghost(part, bid)


def edit_primitive_cutter(cutter, target, bid) -> bool:
    """Edit a cutter that is one primitive with that primitive's own tool (its size handles, panel,
    gizmo and undo steps), the cutter drawn as a ghost on `target` meanwhile. False, opening
    nothing, for any other cutter, and for a target moved since it was cut: the hole then stands
    elsewhere than the cutter part, whose place the tool's handles go by."""
    from freecad.fields.core.graph.part_combine import cut_instance_id, instance_frame
    from freecad.fields.core.graph.primitive_access import node_primitive_type, only_primitive
    from freecad.fields.tools.sdf_edit_tool import _primitive_creators
    node_id = only_primitive(cutter)
    creator = _primitive_creators().get(node_primitive_type(cutter, node_id)) if node_id else None
    inst = cut_instance_id(target, bid)
    frame = instance_frame(target, inst) if inst is not None else None
    if creator is None or frame is None or not creator._same_placement(frame, cutter.Placement, 1e-6):
        return False
    tool = creator()
    show_ghost_for(tool, [(target, bid)])
    tool.edit_node(cutter, node_id)
    return True


class CutterSessionPanel(InstanceTaskPanel):
    """Task panel of the cutter session: OK/Enter keeps it, Cancel/Esc reverts it."""

    def __init__(self, tool, cutter_label):
        super().__init__(tool, cutter_label)
        label = self.form.layout().itemAt(0).widget()
        label.setText(f"Editing cutter {cutter_label}.\n\n"
                      "Drag the gizmo to move it, or edit its graph: every part it cuts "
                      "updates live.\nOK keeps it, Cancel reverts; the cutter stays hidden.")
        label.setWordWrap(True)

    def getStandardButtons(self):
        from PySide import QtWidgets
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def reject(self):
        self.tool.cancel()
        return True


class CutterGizmoTarget(InstanceGizmoTarget):
    """The instance gizmo plus scale cubes on the cutter.

    A scale is written to the cutter part's output (api.set_part_output_scale): a Transform with
    an identity placement at the top of the cutter's own part stack. It scales the cutter about
    the PART's origin and along its local axes, which are the gizmo's. The delta's pivot is
    elsewhere (the shape's far side, or its origin for the uniform cube), so a scale also moves
    the cutter part to keep that point still. In world space only the uniform cube is offered: a world axis cube would
    shear a turned cutter."""

    LOCAL = handle_set(move="xyz", planes=("xy", "xz", "yz"), rotate="xyz", scale="xyz",
                       uniform_scale=True, free_move=True)
    WORLD = handle_set(move="xyz", planes=("xy", "xz", "yz"), rotate="xyz", uniform_scale=True,
                       free_move=True)

    def geometry(self):
        from freecad.fields import api
        out = super().geometry()
        out["scale"] = api.part_output_scale(self.tool._cutter)
        return out

    def scale_points(self):
        """The corners of the cutter's box, where this cut has it."""
        from freecad.fields.core.sdf.sdf.transform import box_corners
        cutter = self.tool._cutter
        field = cutter.Proxy.get_sdf_field(cutter)
        frame = self.tool._frame()
        if field is None or frame is None:
            return []
        here = FreeCAD.Placement(frame).multiply(FreeCAD.Placement(cutter.Placement).inverse())
        return [here.multVec(c) for c in box_corners(field)]

    def gizmo_apply(self, snap, delta):
        """A scale cube sets the cutter's output scale to the snapshot's times the delta's, a
        total, not cumulative. Every other kind is the instance gizmo's."""
        if delta.handle.kind is not Kind.SCALE:
            super().gizmo_apply(snap, delta)
            return
        delta = positive_scale(delta)
        scale = tuple(float(snap["scale"][k]) * float(delta.scale[name])
                      for k, name in enumerate(AXES))
        # The pivot, in the part's frame, goes from q to q * scale / old scale.
        pl0 = snap["placement"]
        q = pl0.inverse().multVec(delta.pivot)
        old = snap["scale"]
        moved = FreeCAD.Vector(q.x * scale[0] / old[0], q.y * scale[1] / old[1],
                               q.z * scale[2] / old[2])
        pl = FreeCAD.Placement(pl0)
        pl.move(pl0.Rotation.multVec(q - moved))
        try:
            self.tool._write_scale(scale, pl)
        except ValueError as e:
            fld_logger.error(f"CutterGizmoTarget: scale {scale} refused: {e}")

    def gizmo_restore(self, snap):
        self.tool._write_scale(snap["scale"])
        super().gizmo_restore(snap)


class LinkedCutterGizmoTarget(CutterGizmoTarget):
    """The gizmo of a cutter made from another object: an extruded sketch, a pipe along a curve.
    Such a shape stays where that object is, whatever the cutter part's Placement, so every handle
    writes the Transform on top of the cutter's own graph instead (api._output_transform). The
    gizmo sits in the middle of the shape. Its local axes are the sketch's, Z along the extrusion,
    and turn with the shape."""

    def _lean(self):
        """The FreeCAD.Rotation from the Transform's axes to the shape's own; None when they are the
        same, or when the Transform stretches the shape along its axes already."""
        from freecad.fields import api
        from freecad.fields.core.graph.part_combine import source_rotation
        cutter = self.tool._cutter
        scale = api._output_transform(cutter)[1]
        world = source_rotation(cutter)
        if world is None or max(scale) - min(scale) > 1e-9:
            return None
        _below, under = api._turn_below(json.loads(cutter.FieldGraphJson))
        lean = under.multiply(cutter.Placement.Rotation.inverted().multiply(world))
        same = all((lean.multVec(v) - v).Length < 1e-6 for v in world_axes().values())
        return None if same else lean

    def rotation(self):
        from freecad.fields import api
        turned = api._output_transform(self.tool._cutter)[0].Rotation
        lean = self._lean()
        return super().rotation().multiply(turned if lean is None else turned.multiply(lean))

    def geometry(self):
        from freecad.fields import api
        own, scale = api._output_transform(self.tool._cutter)
        lean = self._lean()
        if lean is not None:
            own = own.multiply(FreeCAD.Placement(FreeCAD.Vector(), lean))
        return {"frame": FreeCAD.Placement(self.tool._frame()), "own": own, "scale": scale,
                "graph": self.tool._cutter.FieldGraphJson}

    def gizmo_apply(self, snap, delta):
        from freecad.fields import api
        lean = self._lean()
        if lean is not None:                # the first change: the Transform takes the shape's axes
            api._turn_output_transform(self.tool._cutter, lean)
        own, scale = FreeCAD.Placement(snap["own"]), snap["scale"]
        there = snap["frame"].multiply(own)             # the Transform's frame in the world
        if delta.handle.kind is Kind.SCALE:
            by = positive_scale(delta).scale
            q = there.inverse().multVec(delta.pivot)
            own.Base = own.multVec(FreeCAD.Vector(q.x * (1.0 - by["x"]), q.y * (1.0 - by["y"]),
                                                  q.z * (1.0 - by["z"])))
            scale = tuple(float(s) * float(by[a]) for s, a in zip(scale, AXES))
        else:
            if delta.handle.kind is Kind.ROTATE:
                turn = delta_rotation(delta)
                there = FreeCAD.Placement(delta.pivot + turn.multVec(there.Base - delta.pivot),
                                          turn.multiply(there.Rotation))
            else:
                there.move(delta.translation)
            own = snap["frame"].inverse().multiply(there)
        self.tool._write_output(own, scale)

    def gizmo_restore(self, snap):
        """The graph as it was, so a drag taken back leaves no Transform behind."""
        from freecad.fields import api
        if api._write_graph(self.tool._cutter, json.loads(snap["graph"]), None):
            self.tool._recompute_cut()


class CutterSessionTool(InstanceGizmoTool):
    """The Edit Cutter session: InstanceGizmoTool on the cut's instance node, plus the ghost,
    the cutter's selection and graph editor, and one "Edit Cutter" transaction around it all."""

    GIZMO_TARGET = CutterGizmoTarget
    _session = None            # (target part, Boolean id) while the transaction is open
    _cutter = None             # the cutter part being edited (set by edit_cutter)

    def edited_graph(self):
        """The cutter's own graph, not the one of the part it cuts."""
        return None if self._cutter is None else (self._cutter, None)

    def _linked(self):
        from freecad.fields.core.graph.part_combine import stands_by_objects
        return self._cutter is not None and stands_by_objects(self._cutter)

    def _make_gizmo_target(self):
        target = super()._make_gizmo_target()
        return LinkedCutterGizmoTarget(self) if target is not None and self._linked() else target

    def _pivot(self):
        """A cutter made from another object has no origin of its own: the middle of its box."""
        if self._frame() is None or not self._linked():
            return super()._pivot()
        corners = CutterGizmoTarget(self).scale_points()
        return sum(corners, FreeCAD.Vector()) * (1.0 / len(corners)) if corners else super()._pivot()

    def _write_output(self, placement, scale):
        """Write the Transform on top of the cutter's graph, inside the session's transaction, then
        _recompute_cut. Nothing happens when it is that already."""
        from freecad.fields import api
        try:
            changed = api._write_output_transform(self._cutter, placement, scale)
        except ValueError as e:
            fld_logger.error(f"Edit Cutter: {self._cutter.Label}: {e}")
            return
        if changed:
            self._recompute_cut()

    def _recompute_cut(self, before=None):
        """Call `before` (when given), then recompute the cutter and the part it cuts (both
        touched) as one scene update, and redraw the gizmo."""
        from freecad.fields.core.render.field_publish import one_scene_update
        with one_scene_update():
            if before is not None:
                before()
            self._cutter.touch()
            self._sdf.touch()
            self._sdf.Document.recompute([self._cutter, self._sdf])
        self._update_gizmo()

    def _write_scale(self, scale, placement=None):
        """Write `scale` as the cutter's output scale, and world placement `placement` (when
        given) as the cut's, inside the session's transaction; then recompute the cutter and
        the part it cuts (both touched) and redraw the gizmo. Nothing happens when the scale is
        already that."""
        from freecad.fields import api
        from freecad.fields.core.graph.part_combine import set_instance_placement
        if api.set_part_output_scale(self._cutter, scale, step=None):
            self._recompute_cut(None if placement is None else
                                lambda: set_instance_placement(self._sdf, self._node_id, placement))

    def edit_cutter(self, cutter, target, bid) -> bool:
        """Open the session on `cutter`, ghosted through Boolean `bid` of `target`. Returns False,
        having opened nothing (the transaction aborted), when it can't start."""
        from freecad.fields.core.graph.part_combine import cut_instance_id
        inst = cut_instance_id(target, bid)
        if inst is None:
            fld_logger.warn(f"CutterSessionTool: {getattr(target, 'Label', target)!r} has no cut "
                            f"{bid!r}")
            self.terminate()
            return False
        doc = target.Document
        doc.openTransaction("Edit Cutter")
        self._session = (target, bid)
        self._cutter = cutter
        try:
            set_ghost(target, bid, True)
            doc.recompute()
            self.edit_node(target, inst)
            if getattr(self, "_terminated", False) or getattr(self, "task_panel", None) is None:
                raise RuntimeError("the task panel could not be shown")
            from freecad.fields.core.gui.node_editor.field_graph_editor import (
                open_field_graph_editor)
            open_field_graph_editor(cutter)
        except Exception as e:
            fld_logger.error(f"Fields_EditCutter failed: {e}")
            self._abort_session()
            self.terminate()
            return False
        return True

    @staticmethod
    def select_cutter(cutter):
        """Select the cutter alone. Call it BEFORE constructing the tool: FldSelectionObserver
        removes any object selected while a Fields tool is active (fld_tool_manager.py)."""
        FreeCADGui.Selection.clearSelection()
        FreeCADGui.Selection.addSelection(cutter.Document.Name, cutter.Name)

    def _make_panel(self, label):
        return CutterSessionPanel(self, label)

    def _gizmo_in_open_step(self):
        """The session holds "Edit Cutter" open from start to end; a drag joins it rather
        than opening "Transform", which would commit the session early."""
        return self._session is not None


    def _end_session(self):
        """Clear the ghost, recompute and commit the one "Edit Cutter" step; once."""
        session, self._session = self._session, None
        if session is None:
            return
        target, bid = session
        doc = target.Document
        try:
            set_ghost(target, bid, False)
            doc.recompute()
        except Exception as e:
            fld_logger.error(f"Edit Cutter: clearing the ghost failed: {e}")
        doc.commitTransaction()

    def _abort_session(self):
        """Roll the session back (it couldn't start)."""
        session, self._session = self._session, None
        if session is None:
            return
        doc = session[0].Document
        doc.abortTransaction()
        doc.recompute()

    def finish(self):
        """Keep everything done, clear the ghost, commit, end."""
        if getattr(self, "_terminated", False):
            return
        self._dispose_gizmo(commit=True)
        self._end_session()
        self.terminate()

    def cancel(self):
        """Cancel / Esc: revert the session (placement, graph edits, ghost) and leave no undo
        entry, as FldBase.cancel does for other tools."""
        if getattr(self, "_terminated", False):
            return
        self._dispose_gizmo()
        self._abort_session()
        self.terminate()

    def _forget_document(self):
        self._session = None            # the "Edit Cutter" step goes with the document
        super()._forget_document()

    def _do_terminate(self):
        self._end_session()          # another tool starting, or a click away: still one step
        super()._do_terminate()
