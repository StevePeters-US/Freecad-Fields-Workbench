# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""2D Fillet and 2D Trim: pick tools that edit the selected 2D shapes' paths point by point.

Each acts on the 2D shapes selected when it starts. Hovering highlights what a click would
change on the nearest of them; a click changes that shape only, as one undo step (api.fillet_2d /
api.trim_2d). A primitive silently becomes an editable path on its first edit
(path_edit_access). The tool stays until Esc, Enter or the panel's OK/Cancel.
"""

from __future__ import annotations

import json
from typing import Any

from freecad.fields.core import fld_logger
from freecad.fields.core.graph import path_edit_access as pea
from freecad.fields.core.graph.shape_2d_access import is_shape_2d
from freecad.fields.core.input.input_manager import FldInputManager
from freecad.fields.core.workplane_layer_stack import WorkplaneFrame
from freecad.fields.tools.fld_2d_tool_base import Fld2DToolBase, Row
from freecad.fields.tools.fld_base import ToolState

HIT_PX = 10          # how near, in screen pixels, the cursor must be to a corner or segment
DRAG_PX = 4          # a press that moves further than this is a radius drag


def selected_shapes_2d() -> list:
    """The selected 2D Design shape objects, in selection order."""
    import FreeCADGui

    return [o for o in FreeCADGui.Selection.getSelection() if is_shape_2d(o)]


class Fld2DPathEditTool(Fld2DToolBase):
    """Base of the 2D point-edit tools: hover highlight, nearest selected shape, one step a click."""

    OBJECT_NAME = "Shape2D"
    PANEL_TITLE = ""
    STEP_NAME = ""
    restartable = False

    def __init__(self, shapes=None, **initial: Any):
        shapes = list(shapes) if shapes is not None else selected_shapes_2d()
        frame = WorkplaneFrame.from_placement(shapes[0].Placement) if shapes else WorkplaneFrame.xy()
        super().__init__(frame=frame, **initial)
        self.shapes = shapes
        self.state = ToolState.IDLE
        self._hover: list[tuple[float, float]] = []
        if not shapes:
            from freecad.fields.ui_helpers import show_reason

            show_reason(f"{self.PANEL_TITLE}: select one or more 2D shapes first.")
            self.terminate()

    # -- geometry ---------------------------------------------------------------------------

    def _paths(self, obj) -> list:
        """`obj`'s editable paths (a primitive's as it would convert); [] if it has none."""
        try:
            return pea.editable_paths(json.loads(obj.FieldGraphJson))[2]
        except (ValueError, StopIteration) as exc:
            fld_logger.debug(f"[{self.__class__.__name__}] {obj.Name} has no paths: {exc}")
            return []

    def _local_hit(self, obj, qt_pos):
        """`(x, y, hit radius)`: the cursor on `obj`'s plane in its own frame, and HIT_PX in mm.
        Unsnapped: it picks what is under the cursor."""
        if qt_pos is None:
            return None
        frame = WorkplaneFrame.from_placement(obj.Placement)
        im = FldInputManager.get_instance()
        keep = im._last_qt_pos
        try:
            pa = self._point_on_frame(qt_pos, frame, snap=False)
            pb = self._point_on_frame((qt_pos[0] + HIT_PX, qt_pos[1]), frame, snap=False)
        finally:
            im._last_qt_pos = keep      # the second point is not where the mouse is
        if pa is None or pb is None:
            return None
        self.frame = frame
        x, y = self.world_to_local_2d(pa)
        xb, yb = self.world_to_local_2d(pb)
        return x, y, max(1e-6, ((xb - x) ** 2 + (yb - y) ** 2) ** 0.5)

    def _nearest(self, qt_pos):
        """`(obj, paths, x, y, hit radius)` of the selected shape the cursor is nearest, or None."""
        best = None
        for obj in self.shapes:
            hit = self._local_hit(obj, qt_pos)
            if hit is None:
                continue
            paths = self._paths(obj)
            d = self.distance(paths, *hit) if paths else None
            if d is not None and (best is None or d < best[0]):
                best = (d, obj, paths, *hit)
        if best is None:
            return None
        _, obj, paths, x, y, r = best
        self.frame = WorkplaneFrame.from_placement(obj.Placement)
        return obj, paths, x, y, r

    # -- what a subclass supplies -------------------------------------------------------------

    def distance(self, paths, x, y, r):
        raise NotImplementedError

    def preview(self, obj, paths, x, y, r) -> list:
        raise NotImplementedError

    def apply(self, obj, x, y, r):
        raise NotImplementedError

    # -- events -------------------------------------------------------------------------------

    @staticmethod
    def _qt_pos():
        return FldInputManager.get_instance()._last_qt_pos

    def handle_move(self, event_dict=None):
        """Highlight what a click here would change."""
        near = self._nearest(self._qt_pos())
        self._hover = self.preview(*near) if near else []
        self._redraw_hover()

    def _redraw_hover(self):
        if self._hover:
            self._update_preview_overlay()
        else:
            self._clear_preview_overlay()

    def _preview_outlines_2d(self):
        return [self._hover] if self._hover else []

    def on_button1_down(self, event_dict=None):
        near = self._nearest(self._qt_pos())
        if near is None:
            return True
        obj, _paths, x, y, r = near
        self.edit(obj, lambda: self.apply(obj, x, y, r))
        return True

    def edit(self, obj, fn):
        """Run `fn` as one undo step; a refusal shows its reason and changes nothing."""
        from freecad.fields.core.graph.modifier_access import doc_step
        from freecad.fields.ui_helpers import show_reason

        try:
            with doc_step(obj.Document, self.STEP_NAME):
                fn()
        except ValueError as exc:
            show_reason(str(exc))
            return
        self._hover = []
        self._clear_preview_overlay()

    def finish(self):
        """OK / Enter: every click is already committed; close the tool."""
        self.state = ToolState.FINALIZED
        self.terminate()

    def cancel(self):
        """Cancel / Esc: close the tool (each click is its own undo step)."""
        self.state = ToolState.IDLE
        self.terminate()


class Fld2DFilletTool(Fld2DPathEditTool):
    """Click a corner to round it (drag sets the radius); click a fillet arc to remove it."""

    OBJECT_NAME = "Fillet"
    PANEL_TITLE = "2D Fillet"
    STEP_NAME = "Fillet 2D"
    PLACE_PROMPT = "Click or drag a 2D corner to fillet; click a fillet arc to remove; Enter to finish."
    PANEL_ROWS = (
        Row("radius", "Radius", "length", 2.0, 0.1, 1000.0,
            "The radius a click rounds a corner to. Dragging from a corner sets it."),
        Row("fillet_type", "Type", "choice", "normal",
            tip="Normal rounds the corner. Dog-bone and T-bone cut a relief into an inside "
                "corner so a round CNC cutter can reach it.",
            choices=("normal", "dog_bone", "t_bone")),
    )

    def __init__(self, shapes=None, **initial: Any):
        self._press = None
        super().__init__(shapes, **initial)

    def distance(self, paths, x, y, r):
        return pea.fillet_distance(paths, x, y, r)

    def preview(self, obj, paths, x, y, r):
        return pea.fillet_preview(paths, x, y, self.values["radius"], self.values["fillet_type"], r)

    def apply(self, obj, x, y, r):
        from freecad.fields import api

        api.fillet_2d(obj, (x, y), self.values["radius"], self.values["fillet_type"], r)

    def on_button1_down(self, event_dict=None):
        """Press: remember the corner (or arc) under the cursor; the release applies it."""
        qt = self._qt_pos()
        near = self._nearest(qt)
        if near is None:
            self._press = None
            return True
        obj, paths, x, y, r = near
        self._press = {"obj": obj, "paths": paths, "xy": (x, y), "r": r, "qt": tuple(qt),
                       "corner": pea.corner_at(paths, x, y, r), "dragging": False}
        return True

    def handle_move(self, event_dict=None):
        press = self._press
        if press is None or press["corner"] is None:
            return super().handle_move(event_dict)
        qt = self._qt_pos()
        if not press["dragging"]:
            if max(abs(qt[0] - press["qt"][0]), abs(qt[1] - press["qt"][1])) <= DRAG_PX:
                return
            press["dragging"] = True
        hit = self._local_hit(press["obj"], qt)
        if hit is None:
            return
        self.values["radius"] = pea.drag_radius(press["paths"], press["corner"], hit[0], hit[1],
                                                self.values["fillet_type"])
        self.update_ui()
        p_idx, n_idx = press["corner"]
        node = press["paths"][p_idx]["nodes"][n_idx]
        self._hover = pea.fillet_preview(press["paths"], node["x"], node["y"], self.values["radius"],
                                         self.values["fillet_type"], press["r"])
        self._redraw_hover()

    def on_button1_up(self, event_dict=None):
        """Release: fillet the pressed corner (at the dragged radius) or remove the pressed arc."""
        press, self._press = self._press, None
        if press is None:
            return True
        x, y = press["xy"]
        if press["corner"] is not None:
            p_idx, n_idx = press["corner"]
            node = press["paths"][p_idx]["nodes"][n_idx]
            x, y = node["x"], node["y"]
        self.edit(press["obj"], lambda: self.apply(press["obj"], x, y, press["r"]))
        return True


class Fld2DTrimTool(Fld2DPathEditTool):
    """Click a segment to cut it back to where it crosses its shape or the other selected shapes."""

    OBJECT_NAME = "Trim"
    PANEL_TITLE = "2D Trim"
    STEP_NAME = "Trim 2D"
    PLACE_PROMPT = "Click a 2D segment to trim; Enter to finish."
    PANEL_ROWS = (
        Row("auto_rejoin", "Auto-rejoin", "bool", True,
            tip="Checked joins the trimmed ends back into one path where they touch."),
    )

    def _cutters(self, obj):
        """The other selected shapes as paths in `obj`'s frame (cached until the next edit)."""
        from freecad.fields import api

        cache = self.__dict__.setdefault("_cut_cache", {})
        if obj.Name not in cache:
            cache[obj.Name] = api.cutter_paths_2d(obj, [o for o in self.shapes if o is not obj])
        return cache[obj.Name]

    def edit(self, obj, fn):
        super().edit(obj, fn)
        self.__dict__.pop("_cut_cache", None)

    def distance(self, paths, x, y, r):
        return pea.trim_distance(paths, x, y, r)

    def preview(self, obj, paths, x, y, r):
        return pea.trim_preview(paths, x, y, self._cutters(obj), r)

    def apply(self, obj, x, y, r):
        from freecad.fields import api

        api.trim_2d(obj, (x, y), [o for o in self.shapes if o is not obj],
                    self.values["auto_rejoin"], r)
