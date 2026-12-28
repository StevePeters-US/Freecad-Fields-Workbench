# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Base class for 2D tools operating in 3D space on any ``WorkplaneFrame``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from freecad.fields.core import fld_logger
from freecad.fields.core.graph.shape_2d_access import create_shape_2d_graph
from freecad.fields.core.input.input_manager import FldInputManager
from freecad.fields.core.workplane_layer_stack import (
    WorkplaneFrame,
    current_frame,
)
from freecad.fields.tools.fld_base import FldBase, ToolState


def _to_xyz(pt: Any) -> tuple[float, float, float]:
    if hasattr(pt, "x") and hasattr(pt, "y") and hasattr(pt, "z"):
        return (float(pt.x), float(pt.y), float(pt.z))
    return (float(pt[0]), float(pt[1]), float(pt[2]))


@dataclass(frozen=True)
class Row:
    """One task-panel row of a 2D tool.

    `kind`: "length" (mm), "float", "int", "bool", "text", "choice" (`choices`: values, or
    (value, label) pairs) or "object"
    (the name of a document object). `key` is the node parameter the row sets.
    """

    key: str
    label: str
    kind: str
    default: Any
    lo: float = 0.0
    hi: float = 100000.0
    tip: str = ""
    choices: tuple = ()


def center_rows(what: str = "shape") -> tuple[Row, Row]:
    """The Center X / Center Y rows every 2D tool starts with."""
    tip = f"Where the {what} sits on the workplane, along its X axis, in mm."
    tip_y = f"Where the {what} sits on the workplane, along its Y axis, in mm."
    return (
        Row("center_x", "Center X", "length", 0.0, -100000.0, 100000.0, tip),
        Row("center_y", "Center Y", "length", 0.0, -100000.0, 100000.0, tip_y),
    )


FILLED_ROW = Row("filled", "Filled", "bool", True, tip="Checked makes a solid area; unchecked only its outline.")


class Fld2DToolBase(FldBase):
    """Base for 2D creation tools that project 3D points onto a ``WorkplaneFrame``.

    A part is made by dragging (anchor click, then a second click) or by typing the
    `PANEL_ROWS` values in the task panel and pressing OK; the drag fills the same values.

    It is drawn on the current work plane (`current_frame`). With
    none, the first click chooses the plane as it does for the 3D primitives: the surface under
    the mouse, or in empty space the plane facing the view.
    """

    node_type: str = ""
    OBJECT_NAME: str = "Shape2D"
    PANEL_ROWS: tuple = ()
    #: Status bar guidance while the tool waits for its first click.
    PLACE_PROMPT = "Click on the work plane or a surface to place anchor, or enter values in panel and press Enter."
    DRAG_PROMPT = "Drag or type dimensions, click or press Enter to finish."

    def __init__(self, frame: WorkplaneFrame | None = None, **initial: Any):
        super().__init__()
        chosen = frame if frame is not None else current_frame(self.doc)
        self._frame_from_click = chosen is None
        self.frame: WorkplaneFrame = chosen if chosen is not None else WorkplaneFrame.xy()
        self.state = ToolState.PLACE_ANCHOR
        self.anchor_2d: tuple[float, float] | None = None
        self.current_2d: tuple[float, float] | None = None
        self._preview_params: dict[str, Any] | None = None
        self._preview_sep = None
        self.values: dict[str, Any] = {r.key: r.default for r in self.PANEL_ROWS}
        self.values.update(initial)
        self.panel = None
        self.set_status_prompt(self.PLACE_PROMPT)

    def _post_init(self) -> None:
        """Show the task panel (after the subclass is built), when there is a view."""
        super()._post_init()
        if getattr(self, "_terminated", False) or self.view is None or self.doc is None:
            return
        import FreeCADGui
        from freecad.fields.tools.fld_2d_panel import Fld2DTaskPanel
        from freecad.fields.ui_helpers import show_task_panel

        self.panel = Fld2DTaskPanel(self)
        if not show_task_panel(self.panel, FreeCADGui.getDocument(self.doc.Name)):
            self.panel = None
            self.terminate()
            return
        self._dialog_open = True

    def set_value(self, key: str, value: Any) -> None:
        """Task-panel entry: set one parameter and redraw the outline."""
        self.values[key] = value
        self._update_preview_overlay()

    def update_ui(self) -> None:
        """Push the dragged values into the task panel."""
        if self.panel is not None:
            self.panel.refresh()

    def missing_input(self) -> str:
        """Why OK cannot make a part yet, or "" (a tool that needs a pick overrides it)."""
        return ""

    def _take_clicked_frame(self, event: Any) -> None:
        """Draw on what the first click is on (`_resolve_wp_click`), its point the origin."""
        if self.projector is None or not isinstance(event, dict):
            return
        self.working_plane = None
        self._resolve_wp_click(event)
        if self.working_plane is not None:
            self.frame = WorkplaneFrame.from_placement(self.working_plane)

    def world_to_local_2d(self, point_3d: Any) -> tuple[float, float]:
        """Project a 3D world point onto ``self.frame``'s local ``(u, v)`` plane."""
        px, py, pz = _to_xyz(point_3d)
        ox, oy, oz = self.frame.origin
        dx, dy, dz = px - ox, py - oy, pz - oz
        ux, uy, uz = self.frame.u_axis
        vx, vy, vz = self.frame.v_axis
        return (dx * ux + dy * uy + dz * uz, dx * vx + dy * vy + dz * vz)

    def local_2d_to_world(self, u: float, v: float) -> tuple[float, float, float]:
        """Map local ``(u, v)`` coordinates on ``self.frame`` back to 3D world space."""
        ox, oy, oz = self.frame.origin
        ux, uy, uz = self.frame.u_axis
        vx, vy, vz = self.frame.v_axis
        return (
            ox + u * ux + v * vx,
            oy + u * uy + v * vy,
            oz + u * uz + v * vz,
        )

    def _point_on_frame(self, event: Any = None, frame: WorkplaneFrame | None = None,
                        snap: bool = True) -> tuple[float, float, float] | None:
        """The mouse on `frame`'s plane (the tool's own by default), snapped as every tool
        snaps (`FldBase.resolve_world_point`). `event` is an event dict, a screen position,
        or None for where the mouse is."""
        import FreeCAD

        if self.projector is None:
            return None
        frame = frame or self.frame
        if event is not None and not isinstance(event, dict):
            event = {"Position": tuple(event)}
        pt = self.resolve_world_point(
            event, plane_normal=FreeCAD.Vector(*frame.normal),
            plane_origin=FreeCAD.Vector(*frame.origin), allow_snap=snap)
        return None if pt is None else _to_xyz(pt)

    def _apply_snap(self, pt: Any, event_dict: Any, **kwargs: Any) -> Any:
        """The grid is the workplane's own: steps along its axes from its origin."""
        import FreeCAD

        if kwargs.get("origin") is None:
            kwargs["origin"] = FreeCAD.Vector(*self.frame.origin)
            kwargs["frame_axes"] = tuple(
                FreeCAD.Vector(*a)
                for a in (self.frame.u_axis, self.frame.v_axis, self.frame.normal))
        return super()._apply_snap(pt, event_dict, **kwargs)

    def set_anchor_world(self, point_3d: Any) -> tuple[float, float]:
        """Record the first 3D click on the workplane and enter ``DRAG_XY``."""
        uv = self.world_to_local_2d(point_3d)
        self.anchor_2d = uv
        self.current_2d = uv
        self.state = ToolState.DRAG_XY
        for key, val in zip(("center_x", "center_y"), uv):
            if key in self.values:
                self.values[key] = val
        self.set_status_prompt(self.DRAG_PROMPT)
        self.update_ui()
        return uv

    def reset_state(self) -> None:
        """Start over: forget the anchor and the preview, wait for a new anchor."""
        self._stop_drag_timer()
        self.anchor_2d = None
        self.current_2d = None
        self._preview_params = {}
        self._clear_preview_overlay()
        self.state = ToolState.PLACE_ANCHOR
        self.set_status_prompt(self.PLACE_PROMPT)
        self.on_state_change(self.state)
        self.update_ui()
        if self.view is not None:
            self.view.redraw()

    def update_drag_world(self, point_3d: Any) -> dict[str, Any] | None:
        """Update preview parameters during drag without touching the document."""
        if self.anchor_2d is None:
            return None
        self.current_2d = self.world_to_local_2d(point_3d)
        self._preview_params = self.build_params(self.anchor_2d, self.current_2d)
        self.values.update(self._preview_params)
        self.update_ui()
        return self._preview_params

    def on_button1_down(self, *args: Any) -> None:
        """Handle LMB click: first click sets anchor, second click finishes."""
        if self.state == ToolState.PLACE_ANCHOR and self._frame_from_click:
            self._take_clicked_frame(args[0] if args else None)
        pt = self._point_on_frame(args[0] if args else None)
        if pt is None:
            return
        if self.state == ToolState.PLACE_ANCHOR:
            self.set_anchor_world(pt)
            if hasattr(self, "start_drag_timer"):
                try:
                    self.start_drag_timer()
                except Exception as exc:
                    fld_logger.debug(f"[{self.__class__.__name__}] start_drag_timer: {exc}")
        elif self.state == ToolState.DRAG_XY:
            self.update_drag_world(pt)
            self.finish()

    def handle_move(self, pos: Any = None) -> None:
        """Update drag preview on mouse move while in ``DRAG_XY``."""
        if self.state != ToolState.DRAG_XY:
            return
        pt = self._point_on_frame(pos)
        if pt is None:
            return
        self.update_drag_world(pt)
        self._update_preview_overlay()

    def _preview_outlines_2d(self) -> list[list[tuple[float, float]]]:
        """The lines the preview draws: the outline of the shape these values make."""
        if self.anchor_2d is None or self.current_2d is None or not self.node_type:
            return []
        from freecad.fields.core.graph.shape_2d_access import outline_points_2d

        try:
            return outline_points_2d(self.node_type, dict(self.values), self.doc)
        except ValueError as exc:
            fld_logger.debug(f"[{self.__class__.__name__}] no outline to preview: {exc}")
            return []

    def _update_preview_overlay(self) -> None:
        if self.view is None or not hasattr(self.view, "getSceneGraph"):
            return
        try:
            outlines = [line for line in self._preview_outlines_2d() if len(line) > 1]
            if not outlines:
                self._clear_preview_overlay()
                return
            from pivy import coin

            sg = self.view.getSceneGraph()
            if sg is None:
                return
            if self._preview_sep is None:
                sep = coin.SoSeparator()
                color = coin.SoBaseColor()
                color.rgb.setValue(0.2, 0.85, 1.0)
                coords = coin.SoCoordinate3()
                lines = coin.SoLineSet()
                sep.addChild(color)
                sep.addChild(coords)
                sep.addChild(lines)
                sg.addChild(sep)
                self._preview_sep = (sep, coords, lines)
            _, coords, lines = self._preview_sep
            world_pts = [self.local_2d_to_world(u, v) for line in outlines for u, v in line]
            lines.numVertices.setNum(0)     # never more lines than points, whichever shrinks
            coords.point.setNum(len(world_pts))
            coords.point.setValues(0, len(world_pts), world_pts)
            lines.numVertices.setValues(0, len(outlines), [len(line) for line in outlines])
        except Exception as exc:
            fld_logger.debug(f"[{self.__class__.__name__}] preview overlay failed: {exc}")

    def _clear_preview_overlay(self) -> None:
        if self._preview_sep is None or self.view is None:
            self._preview_sep = None
            return
        try:
            sg = self.view.getSceneGraph()
            if sg is not None:
                sg.removeChild(self._preview_sep[0])
        except Exception as exc:
            fld_logger.debug(f"[{self.__class__.__name__}] clear preview failed: {exc}")
        self._preview_sep = None

    def build_params(
        self,
        anchor_2d: tuple[float, float],
        current_2d: tuple[float, float],
    ) -> dict[str, Any]:
        """Return 2D node parameters from local ``anchor_2d`` and ``current_2d``."""
        raise NotImplementedError

    def commit_shape_2d(self, label: str | None = None) -> Any:
        """Make the 2D part from the tool's values (dragged or typed) in the active document.

        Goes through `api.create_shape_2d`, so the part is a real Fields 2D object (its
        graph builds and shows), placed on the tool's workplane frame.
        """
        if not self.node_type:
            return None
        params = dict(self.values)
        if self.doc is None:
            return create_shape_2d_graph(self.node_type, params)
        from freecad.fields import api
        from freecad.fields.core.graph.modifier_access import doc_step

        with doc_step(self.doc, f"Create {self.OBJECT_NAME}"):
            obj = self._create_part(api, params)
        if label:
            obj.Label = label
        return obj

    def _create_part(self, api: Any, params: dict[str, Any]) -> Any:
        """Create the document object for `params` (a tool with its own graph overrides)."""
        return api.create_shape_2d(
            self.node_type, params=params, name=self.OBJECT_NAME,
            placement=self.frame.placement(), doc=self.doc,
        )

    def finish(self) -> Any:
        """Make the part (OK, or the second click) and terminate the tool."""
        reason = self.missing_input() if self.doc is not None else ""
        if reason:
            from freecad.fields.ui_helpers import show_reason

            show_reason(reason)    # the tool and its panel stay open
            return None
        result = self.commit_shape_2d()
        self.state = ToolState.FINALIZED
        self.terminate()
        return result

    def cancel(self) -> None:
        """Discard preview state and terminate the tool."""
        self._preview_params = None
        self.state = ToolState.IDLE
        fld_logger.debug(f"[{self.__class__.__name__}] cancelled")
        self.terminate()

    def terminate(self) -> None:
        """Clear preview overlay and delegate to ``FldBase.terminate``."""
        self._clear_preview_overlay()
        super().terminate()
