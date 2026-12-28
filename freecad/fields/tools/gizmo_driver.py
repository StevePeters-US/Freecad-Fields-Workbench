# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""`GizmoDriverMixin`: a tool's mouse to its universal gizmo controller.

Hover, press, the drag timer's ticks, the release and RMB go to `gizmo_controller`;
keys reach it through the input filter,
which looks for that attribute. The tool supplies `_make_gizmo_target()` and
`points_root`, and lists this mixin before its tool base so these methods win.
The primitive creators drive it too: their
control points win through `_tool_press`, as the work plane's spheres do.
"""
import math

from PySide import QtCore

from freecad.fields.core import fld_logger
from freecad.fields.core.input.fld_menu_tree import MenuItem, SEPARATOR
from freecad.fields.core.input.gizmo.models import HandleId, Kind, Phase, handle_label
from freecad.fields.core.input.input_manager import FldInputManager
from freecad.fields.tools.undo_reload import UndoReloadMixin


class GizmoSpaceMixin:
    """World/Local for a tool's gizmo, the same in every tool: `T` and the "Transform
    Space" menu. Starts in Local."""

    _gizmo_space = "local"      # 'world' | 'local'
    _scale_mirrored = False     # an axis scale cube moves its own side only; True: both sides

    def _set_gizmo_space(self, space):
        self._gizmo_space = space
        ctl = getattr(self, "gizmo_controller", None)
        if ctl is not None:
            ctl.set_space(space)
        if self.view:
            self.view.redraw()

    def _toggle_gizmo_space(self):
        self._set_gizmo_space("local" if self._gizmo_space == "world" else "world")

    def _toggle_scale_mirrored(self):
        self._scale_mirrored = not self._scale_mirrored

    def _mirrored_scaling_item(self):
        """The on/off "Mirrored Scaling" entry; disabled while no axis cube can be mirrored."""
        target = getattr(getattr(self, "gizmo_controller", None), "_target", None)
        can = (getattr(target, "gizmo_scale_pivot", None) is not None
               and getattr(target, "MIRRORS", True)
               and any(h.kind is Kind.SCALE and not h.uniform for h in target.gizmo_handles()))
        return MenuItem("Mirrored Scaling", action=self._toggle_scale_mirrored,
                        checked=self._scale_mirrored, enabled=can,
                        disabled_reason=None if can else "No scale cube here can be mirrored")

    def get_transform_space_menu(self):
        """Checkable World/Local entries for the right-click menu (the same toggle as `T`), and
        Mirrored Scaling."""
        return [
            MenuItem("World", action=lambda: self._set_gizmo_space("world"),
                     checked=self._gizmo_space == "world"),
            MenuItem("Local", action=lambda: self._set_gizmo_space("local"),
                     checked=self._gizmo_space == "local"),
            self._mirrored_scaling_item(),
        ]


class GizmoDriverMixin(GizmoSpaceMixin, UndoReloadMixin):
    """See the module docstring."""

    gizmo_controller = None
    _POINT_DRAG_PX = 4.0
    _point_press = None   # (press pos, handle, space) while a point press may become a drag
    # True from a long-press pick until the next click: the picked handle or point follows
    # the pointer with no button held. Set only by the two `_long_press_take_*`.
    _pick_follow = False
    _swallow_release = False   # the release of the click that ended a follow reaches nothing

    def reset_state(self):
        """Drop a pick-follow along with the tool's other transient state."""
        self._pick_follow = False
        self._swallow_release = False
        super().reset_state()

    def _end_pick_follow(self):
        """Leave pick-follow: stop the timer and pass the end to the controller, which
        commits an open drag (a click) or finds it already gone (Esc, RMB)."""
        self._pick_follow = False
        self._gizmo_release()

    # --- lifecycle ------------------------------------------------------------------

    def _make_gizmo_target(self):
        """The tool's GizmoTarget, or None for no gizmo. Override."""
        return None

    def _gizmo_root(self):
        """The Coin node the gizmo draws under. Default `points_root`."""
        return self.points_root

    def _gizmo_exclude(self):
        """Objects whose vertices never snap (the host's `exclude`). Default none."""
        return ()

    def _gizmo_in_open_step(self):
        """True while the tool holds one undo step open for its whole session, so a drag
        joins it instead of opening a transaction of its own. Default False."""
        return False

    def _init_gizmo(self):
        """A controller on `_make_gizmo_target()`, in the tool's current space. Any
        previous one is disposed first."""
        from freecad.fields.core.input.gizmo.controller import GizmoController
        from freecad.fields.core.input.gizmo.fld_host import FldGizmoHost
        self._dispose_gizmo()
        target = self._make_gizmo_target()
        if target is None:
            return
        ctl = GizmoController(FldGizmoHost(self.view, self._gizmo_root(),
                                           exclude=self._gizmo_exclude(),
                                           in_open_step=self._gizmo_in_open_step))
        ctl.space = self._gizmo_space
        ctl.attach(target)
        self.gizmo_controller = ctl
        self._install_undo_observer()

    def _dispose_gizmo(self, commit=False):
        """Drop the controller. A transform in progress is committed (`commit`) or
        restored; the annotation layer and the readout go."""
        self._remove_undo_observer()
        self._pick_follow = False
        ctl = self.gizmo_controller
        if ctl is None:
            return
        if commit:
            ctl.commit()
        ctl.detach()
        ctl.host.dispose()
        self.gizmo_controller = None

    def _after_undo(self):
        if getattr(self, "_terminated", False):
            return
        ctl = self.gizmo_controller
        if ctl is None or ctl.state.phase != Phase.IDLE:
            return
        self._reload_after_undo()
        self._update_gizmo()
        if self.view and hasattr(self.view, "redraw"):
            self.view.redraw()

    def _update_gizmo(self):
        """Redraw the gizmo where the target now is."""
        if self.gizmo_controller is not None:
            self.gizmo_controller.refresh()

    def _with_transform_space(self, items):
        if self.gizmo_controller is None:
            return list(items or [])
        return [MenuItem("Transform Space", children=self.get_transform_space_menu()),
                SEPARATOR] + list(items or [])

    def get_context_menu(self, event_dict=None):
        """The tool's menu with "Transform Space" on top while the gizmo is up, as the
        primitives have it (`primitive_creator_base.py:301-308`)."""
        items = list(super().get_context_menu(event_dict) or [])
        return self._with_transform_space(items)


    def cancel(self):
        """Restore a transform in progress before the tool reverts its own edits: the
        other order would write the drag's snapshot over `restore_original()`."""
        self._dispose_gizmo()
        super().cancel()

    def finish(self):
        """Keep a transform in progress, then finish."""
        self._dispose_gizmo(commit=True)
        super().finish()

    # --- the tool's own handles (heightmap's amplitude sphere) -----------------------

    def _tool_hover(self, event_dict):
        """True if a tool handle is under the mouse (the tool set the cursor)."""
        return False

    def _tool_press(self, event_dict):
        """True if an LMB press started a drag of a tool handle."""
        return False

    def _tool_point_drag(self, event_dict):
        """After `_tool_press` took a press on a point: `(handle, space)` to drag that point
        through the gizmo once the mouse moves `_POINT_DRAG_PX`, or None. Override."""
        return None

    def _tool_drag_update(self):
        """The drag timer during a tool-handle drag."""

    def _tool_refresh(self):
        """Re-size the tool's own handles for the current zoom, on the same IDLE moves that
        refresh the gizmo. Override."""

    def _gizmo_drag_ended(self, committed):
        """After the release that ended a gizmo drag; the timer is already stopped.
        `committed` is False when the drag was no longer open at the release: Esc/RMB
        restored it, or digits moved it to TYPED. Override."""

    # --- the mouse ------------------------------------------------------------------

    def handle_move(self, event_dict):
        """While the mouse drives the controller a move ticks it, unless the drag
        timer does (a gizmo drag). Otherwise refresh the gizmo, then the tool's handles, then the
        gizmo's hover."""
        ctl = self.gizmo_controller
        if ctl is None:
            return
        if ctl.mouse_drives:
            if getattr(self, "_dragging_idx", None) != "gizmo":
                ctl.tick()
            return
        if getattr(self, "_is_dragging", False):
            return
        if self._point_press is not None and self._point_drag_tick(event_dict.get("Position")):
            return
        ctl.refresh()       # re-measures the gizmo's size, so it stays steady while zooming
        self._tool_refresh()
        if self._tool_hover(event_dict):
            if ctl.clear_hover() and self.view:
                self.view.redraw()
            return
        if ctl.hover(event_dict.get("Position")) and self.view:
            self.view.redraw()
        if ctl.highlighted:
            self._set_cursor(QtCore.Qt.PointingHandCursor)
        else:
            self._restore_cursor()

    def _point_drag_tick(self, pos):
        """A pending point press: with LMB released it lapses (False), unless a pick
        follows the pointer. Under 4 px it waits, and the move is consumed (True).
        At 4 px it becomes a gizmo drag from the press (True)."""
        press, handle, space = self._point_press
        if not self._pick_follow and not FldInputManager.get_instance().is_left_mouse_down():
            self._point_press = None
            return False
        if pos is None or math.hypot(pos[0] - press[0], pos[1] - press[1]) < self._POINT_DRAG_PX:
            return True
        self._point_press = None
        if not self.gizmo_controller.press_handle(handle, press, space):
            self._pick_follow = False
            return False
        self._dragging_idx = "gizmo"
        self._start_drag_timer()
        return True

    def on_button1_down(self, event_dict):
        """LMB. In TYPED it commits the typed value. Otherwise a tool handle first,
        then a gizmo handle, which starts a drag; with the scale key held the centre box comes
        before a tool handle on it. True = consumed."""
        ctl = self.gizmo_controller
        if ctl is None:
            return False
        pos = event_dict.get("Position")
        self._swallow_release = False
        if self._pick_follow and ctl.state.phase is not Phase.TYPED:
            # The click that ends a pick-follow commits the move and reaches
            # nothing else, release included.
            self._end_pick_follow()
            self._swallow_release = True
            return True
        if ctl.state.phase is Phase.TYPED:
            fld_logger.debug(
                f"{type(self).__name__}.on_button1_down: pos={pos} phase={ctl.state.phase} branch=typed",
                category="input",
            )
            ctl.press(pos)
            if self._pick_follow:
                self._end_pick_follow()
            return True
        ctl.clear_prompt()          # Any LMB press
        if not ctl.scales_at(pos) and self._tool_press(event_dict):
            fld_logger.debug(
                f"{type(self).__name__}.on_button1_down: pos={pos} phase={ctl.state.phase} branch=tool",
                category="input",
            )
            spec = self._tool_point_drag(event_dict)
            self._point_press = (pos,) + tuple(spec) if spec else None
            return True
        if ctl.press(pos):
            fld_logger.debug(
                f"{type(self).__name__}.on_button1_down: pos={pos} phase={ctl.state.phase} branch=gizmo",
                category="input",
            )
            self._dragging_idx = "gizmo"
            self._start_drag_timer()
            return True
        fld_logger.debug(
            f"{type(self).__name__}.on_button1_down: pos={pos} phase={ctl.state.phase} branch=missed",
            category="input",
        )
        return False

    def on_button1_up(self, event_dict):
        """The release of a press the gizmo took is the gizmo's. The
        release of the click that ended a pick-follow is swallowed."""
        if self._swallow_release:
            self._swallow_release = False
            return True
        return self._gizmo_release()

    _LONG_PRESS_MAX = 8      # a pick pie is one level (PIE_SLOTS)

    def long_press_items(self, event_dict):
        """The long-press pick: every gizmo handle and tool point under the
        press, nearest the eye first, at most _LONG_PRESS_MAX, as leaves whose action takes
        that thing as a press on it would. [] unless IDLE with two or more under it."""
        ctl = self.gizmo_controller
        pos = event_dict.get("Position")
        if ctl is None or pos is None or ctl.state.phase is not Phase.IDLE:
            return []
        hits = [(depth, "handle", name) for name, depth in ctl.hits(pos)]
        ray_p, ray_d = FldInputManager.get_instance().get_ray(self.view, event_dict)
        if ray_p is not None and ray_d is not None:
            hits += [(depth, "point", key) for key, depth in self._long_press_points(ray_p, ray_d)]
        if len(hits) < 2:
            return []
        hits.sort(key=lambda h: h[0])
        items = []
        for _depth, what, ref in hits[:self._LONG_PRESS_MAX]:
            if what == "handle":
                items.append(MenuItem(handle_label(ref),
                                      action=lambda n=ref: self._long_press_take_handle(n, event_dict)))
            else:
                items.append(MenuItem(self._point_label(ref),
                                      action=lambda k=ref: self._long_press_take_point(k, event_dict)))
        return items

    def _long_press_take_handle(self, name, event_dict):
        """The pick pie chose handle `name`: drag it from the press, as a press on it does.
        Nothing is held (the pick ran on the LMB release), so it follows the pointer until
        the next click."""
        ctl = self.gizmo_controller
        if ctl is not None and ctl.press_handle(HandleId.from_name(name), event_dict.get("Position")):
            self._dragging_idx = "gizmo"
            self._pick_follow = True
            self._start_drag_timer()

    def _long_press_points(self, ray_p, ray_d):
        """Hook: [(key, depth)] of tool points under the ray, nearest first. None here;
        SelectionGizmoMixin lists its points."""
        return []

    def _point_label(self, key):
        """Hook: the pick-menu label of tool point `key`."""
        return f"Point {key}"

    def _drag_update(self):
        """Drag timer: the gizmo's drag, else the tool's."""
        if getattr(self, "_dragging_idx", None) == "gizmo":
            self._gizmo_timer_tick()
        else:
            self._tool_drag_update()

    def _gizmo_timer_tick(self):
        """Tick while LMB is down. A release the filter never delivered (let go outside the
        view) ends the drag here. A pick-follow ignores the button: it ticks while
        the drag is open, waits in TYPED, and ends once Esc or RMB closed the drag."""
        ctl = self.gizmo_controller
        if ctl is not None and self._pick_follow:
            phase = ctl.state.phase
            if phase is Phase.DRAG:
                ctl.tick()
            elif phase is not Phase.TYPED:
                self._end_pick_follow()
            return
        if ctl is not None and FldInputManager.get_instance().is_left_mouse_down():
            ctl.tick()
            return
        self._gizmo_release()

    def _gizmo_release(self):
        """End a gizmo drag (stop the timer), pass the release to the controller, then
        `_gizmo_drag_ended`. True when the release is the gizmo's."""
        self._point_press = None
        ctl = self.gizmo_controller
        ended = getattr(self, "_dragging_idx", None) == "gizmo"
        if ended:
            self._stop_drag_timer()
            self._dragging_idx = None
        if ctl is None:
            return False
        committed = ctl.state.phase is Phase.DRAG
        took = ctl.release()
        if ended:
            self._gizmo_drag_ended(committed)
        return took

    def _gizmo_step_back(self):
        ctl = self.gizmo_controller
        if ctl is not None and ctl.step_back():
            if self._pick_follow:
                self._end_pick_follow()     # no release will come to end it
            return True
        return False

    def on_context_menu(self, event_dict):
        """RMB while a transform is open is Esc and opens no menu."""
        if self._gizmo_step_back():
            return True
        return super().on_context_menu(event_dict)

    def on_ctrl_wheel(self, notches):
        """Ctrl + wheel steps the active handle's snap increment (universal_gizmo). With no
        controller, or one with no target, it falls through to FldBase's grid step."""
        ctl = self.gizmo_controller
        if ctl is not None and ctl.wheel(notches):
            return
        super().on_ctrl_wheel(notches)


