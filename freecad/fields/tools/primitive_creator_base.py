# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/primitive_creator_base.py

Shared base class for interactive SDF primitive creator tools
(BoxCreator, SphereCreator, CylinderCreator, etc.) — handles the
creation-stage state machine, live mesh preview, edit-mode handle
dragging, and the transform gizmo.
"""
from dataclasses import dataclass

import FreeCAD
import FreeCADGui
from PySide import QtCore
from pivy import coin
from freecad.fields.core import fld_logger
from freecad.fields.core.graph.primitive_access import (
    node_origin_mode, node_points, node_primitive, node_primitive_type, node_transform)
from freecad.fields.core.sdf.point_primitives import POINT_BUILT_SDF_TYPES
from freecad.fields.core.input.fld_menu_tree import MenuItem, SEPARATOR
from freecad.fields.core.input.input_manager import FldInputManager
from freecad.fields.core.input.gizmo import typed
from freecad.fields.core.mesh.fld_mesher import mesh_timer
from freecad.fields.core.sdf.primitive_sizes import (  # noqa: F401  re-exported: creators import the constants from here
    MIN_PRIMITIVE_DIM_MM, MIN_PRIMITIVE_DIM_TYPED_MM, box_corners_local, preview_minor_radius)
from freecad.fields.tools.edge_edit import EdgeEditMixin
from freecad.fields.tools.fld_base import DragTimerMixin, ToolState
from freecad.fields.tools.fld_sdf_tool_base import ExpressionBindingMixin, FldSdfToolBase
from freecad.fields.tools.primitive_commit import PrimitiveCommitMixin
from freecad.fields.tools.primitive_gizmo import PrimitiveGizmoMixin
from freecad.fields.tools.primitive_origin import PrimitiveOriginMixin
from freecad.fields.tools.primitive_preview import PrimitivePreviewMixin
from freecad.fields.tools.primitive_selection import (  # noqa: F401  re-imported: tools import it from here
    GIZMO_HIT_TOLERANCE_MULT, PrimitiveSelectionMixin)
from freecad.fields.tools.primitive_panel import PrimitiveTaskPanel
from freecad.fields.ui_helpers import show_task_panel
import math

_STAGE_HINTS = {
    ToolState.PLACE_ANCHOR: "Click to place anchor",
    ToolState.DRAG_XY:      "Move mouse and click to set profile",
    ToolState.DRAG_Z:       "Move mouse and click to set height",
    ToolState.CUSTOM_1:     "Move mouse and click to set parameter 1",
    ToolState.CUSTOM_2:     "Move mouse and click to set parameter 2",
    ToolState.CUSTOM_3:     "Move mouse and click to set parameter 3",
}

_CREATION_PREVIEW_STAGES = frozenset({
    ToolState.DRAG_XY, ToolState.DRAG_Z,
    ToolState.CUSTOM_1, ToolState.CUSTOM_2, ToolState.CUSTOM_3,
})


@dataclass
class StageEntry:
    """A creation stage's readout and typed entry."""
    label: str      # "Size", "Height"
    unit: str       # "mm"
    values: list    # the live sizes, each >= 0
    signs: list     # +1 / -1 per size: the side of the anchor the drag is on
    signed: bool = False   # True: a typed number is the signed value itself (a height along
                           # the plane normal), whichever side the mouse is on


class PrimitiveCreatorBase(EdgeEditMixin, PrimitiveOriginMixin, PrimitiveSelectionMixin,
                           PrimitiveGizmoMixin, PrimitivePreviewMixin,
                           PrimitiveCommitMixin, ExpressionBindingMixin, FldSdfToolBase,
                           DragTimerMixin):
    """Base class for SDF primitive creator tools with live mesh preview."""

    # Subclasses declare their step sequence, e.g.:
    #   CREATION_STEPS = [ToolState.PLACE_ANCHOR, ToolState.DRAG_XY, ToolState.DRAG_Z]
    CREATION_STEPS = []

    @staticmethod
    def preview_minor_radius(major_r: float) -> float:
        """Fallback minor/tube radius shown before the user's third click sets it explicitly."""
        return preview_minor_radius(major_r)

    def _get_sdf_obj(self):
        return getattr(self, "_preview_obj", None)

    def __init__(self):
        super().__init__()
        self._preview_obj = None     # Live FreeCAD object for preview
        self._sdf = None             # The SDF part whose node is edited
        self._node_id = None         # That node's id; None when no node is edited
        self._creation_preview_label = None  # Render label of the creation-stage preview
        self._update_pending = False  # Throttle rapid updates
        self._creating_obj = False    # Re-entrancy guard
        # Reset the shared timer so preview calls for this tool session are isolated
        mesh_timer.reset()

        self.fld_points = []
        self.fld_line_set = None
        self.points_root = coin.SoAnnotation()
        if self.view and self.view.getSceneGraph():
            self.view.getSceneGraph().addChild(self.points_root)

        # Edit mode drag state
        self._dragging_idx = None
        self._current_point_idx = None
        self._drag_plane_n = None
        self._drag_plane_o = None

        self._stage_typed = None        # while sizes are typed: {"buffers", "index", "mouse", "signs", "held"}
        self._stage_readout = None      # FldReadout, made on first use
        self._is_editing = False
        self._edit_scale = (1.0, 1.0, 1.0)
        self._drag_return_state = ToolState.IDLE
        self._edit_pivot = None
        self._edit_last_angle = 0.0

        # Snap mode for edit drag (mirrors first-point snap pipeline when active)
        self._edit_snap_mode = 'off'    # 'off' | 'workplane_sdf' | 'all'

        # Transform gizmo (edit mode only)
        self.gizmo_controller = None    # GizmoController in edit mode; the input filter's hook
        self._drag_start_points = None  # snapshot of points
        self._drag_start_wp = None      # snapshot of the working plane
        self._snap_indicator = None     # FldSnapIndicator visual
        self._snap_guide = None         # FldSnapGuide visual
        self._init_snap_visuals()       # creation drags need them from the first stage

        # Per-drag axis override (set by subclasses for constrained handles)
        self._drag_axis_override = None

        # Creation-phase anchor (set on PLACE_ANCHOR accept)
        self._anchor_pt = None

        # Which point of itself the primitive's origin sits on. See ORIGIN_MODES.
        self._origin_mode = self.DEFAULT_ORIGIN_MODE

        # The plane the user is drawing on, snapshotted before _rebase_to_origin
        # moves working_plane onto this primitive's origin. reset_state() puts it
        # back, so an Auto Repeat run draws the next primitive on the plane the
        # user picked and not on the last one's centre.
        self._drawing_plane = None

        # Dimensions typed into the task panel during creation. The stage preview
        # re-derives geometry from the mouse on every move, so typed values are
        # pinned here and re-imposed by _apply_param_locks().
        self._locked_params = {}
        self._pending_origin = None     # the Position typed before the first click
        self._default_len = None        # the default length, fixed on first use

        self.points = []

        # Unified workplane pre-load logic
        self._init_working_plane()

        # Enter first creation step
        if self.CREATION_STEPS:
            self.state = self.CREATION_STEPS[0]
            # The class name: a subclass's _primitive_name() may read what its __init__
            # has not set yet (the extrude tools' curve).
            self._log_stage_hint(type(self).__name__.replace("Creator", ""))

        # Panel is shown after _post_init runs (after edit_object detection)
        self.panel = None

    def get_sdf_type(self):
        return ""

    def _post_init(self):
        """Override: detect selected object first, THEN show the task panel."""
        super()._post_init()  # runs _detect_selected_object() + updateGui()
        # Now show the panel (after _is_editing is correctly set)
        if not getattr(self, "_terminated", False):
            self.panel = PrimitiveTaskPanel(self)
            gui_doc = FreeCADGui.getDocument(self.doc.Name)
            if not show_task_panel(self.panel, gui_doc):
                self.panel = None
                self.terminate()
                return
            self._dialog_open = True

    def get_command_id(self):
        if self.state == ToolState.EDIT_MODE:
            return "Fields_EditObject"
        return super().get_command_id()

    def get_handled_types(self):
        return []

    def _edits_node(self, sdf, node_id) -> bool:
        """Whether this creator edits node_id of sdf."""
        return node_primitive_type(sdf, node_id) == self.get_sdf_type()

    def _edit_doc(self):
        """The document of what the session edits: the SDF of an edited node, else None."""
        obj = getattr(self, "_sdf", None)
        return getattr(obj, "Document", None) if obj is not None else None

    def _detect_selected_object(self):
        """A selected node of this creator's type is edited: the node
        last added to the selection. Otherwise FldBase's detection (e.g. workplane). A
        new shape never joins the selection: it is a part of its own."""
        if not getattr(self, "_is_editing", False):
            from freecad.fields.core.input.fld_tool_manager import selected_sdf_node
            try:
                hit = selected_sdf_node()
                if hit is not None and self._edits_node(*hit):
                    self.edit_node(*hit)
                    FreeCADGui.updateGui()
                    return
            except Exception:
                fld_logger.exception(f"{type(self).__name__}: entering edit on a node failed")
                self._is_editing = False
                self._edit_scale = (1.0, 1.0, 1.0)
                self.terminate()
                return
        super()._detect_selected_object()

    def _stored_points(self):
        """The edited points in their frame from the node."""
        if getattr(self, "_node_id", None) is not None:
            return node_points(self._sdf, self._node_id)
        return []

    def _stored_origin_mode(self):
        """The saved origin mode: the edited node's `origin_mode` param; None when unset."""
        if getattr(self, "_node_id", None) is not None:
            return node_origin_mode(self._sdf, self._node_id)
        return None

    def edit_node(self, sdf, node_id):
        """Load node `node_id` of the SDF part `sdf` for editing:
        its frame, points and origin mode, then `_after_edit_loaded`, where each creator
        rebuilds its own state and draws its handles. The caller checks the node's type
        (SdfEditTool, `_detect_selected_object`)."""
        frame = node_transform(sdf, node_id)
        if frame is not None:
            try:
                frame.affine.placement_and_scale()
            except ValueError:
                fld_logger.warn(
                    f"{type(self).__name__}: node {node_id} of {sdf.Label} has a skewed frame "
                    "(an uneven scale under a turned wired Transform); edit its scale on the "
                    "node card")
                self.terminate()
                return
        self._is_editing = True
        self._sdf, self._node_id = sdf, node_id
        self._preview_obj = None
        fld_logger.debug(f"{type(self).__name__}: Editing node {node_id} of {sdf.Label}")
        self._enter_edit()
        self._after_edit_loaded()

    def _after_edit_loaded(self):
        """Subclass hook, run by edit_node once the node is loaded: the creator's own
        layout of the points, its state, its handles."""

    def _enter_edit(self):
        """State, frame and points, origin mode, the Cancel snapshot, the gizmo,
        and the undo count Cancel returns to."""
        self.state = ToolState.EDIT_MODE
        self.clear_status_prompt()    # the creation hint no longer applies
        self._selection = []
        self._drag_return_state = ToolState.EDIT_MODE

        self._load_edit_state()
        if getattr(self, "_terminated", False):
            return
        self._field_placement = None # Clear stale creation placement
        self._working_plane_is_fallback = False

        # The frame already sits on the chosen origin (set_origin_mode re-based it
        # before the commit); this only restores the check mark.
        stored_mode = self._stored_origin_mode()
        if stored_mode == "First Point":
            stored_mode = "Current Point"
        if stored_mode in self.ORIGIN_MODES:
            self._origin_mode = stored_mode

        if self._origin_mode == "Current Point" and self.points:
            origin = FreeCAD.Vector(self.working_plane.Base)
            tol = self._compute_handle_radius(origin)
            nearest = None   # distance of the best handle so far; ties keep the first
            for i, pt in enumerate(self.points):
                if pt is None:
                    continue
                dist = (FreeCAD.Vector(pt) - origin).Length
                if dist <= tol and (nearest is None or dist < nearest):
                    nearest = dist
                    self._current_point_idx = i

        self._snapshot_original()

        self._add_transform_handles()
        self._init_gizmo()
        # None when there is no document, or the document keeps no undo list (the
        # headless mock): `_undo_session_steps` then leaves the document alone.
        self._mark_undo_base(self._edit_doc() or None)
        self._enter_edge_edit()

    def _load_edit_state(self):
        """The tool's frame and world points from the edited node: on
        entering edit and after an undo or redo rewrote them."""
        if getattr(self, "_node_id", None) is not None:
            t = node_transform(self._sdf, self._node_id)
            # The node's real geometry is t.world_point(p): the frame after its card and its
            # wire, scaled. `to_local` / `to_global` divide / multiply by the same scale.
            # edit_node refused a skewed frame, but an undo can bring one back: ValueError,
            # which ends the tool with a warning instead of raising out of the undo reload.
            try:
                self.working_plane, self._edit_scale = t.affine.placement_and_scale()
            except ValueError:
                fld_logger.warn(
                    f"{type(self).__name__}: node {self._node_id} of {self._sdf.Label} has a "
                    "skewed frame (an uneven scale under a turned wired Transform); edit its "
                    "scale on the node card")
                self.terminate()
                return
            self.points = [t.world_point(pt) for pt in self._stored_points()]

    #: The edited node's per-axis `scale`, along the frame's own axes ((1, 1, 1) when creating,
    #: or when the node has none).
    _edit_scale = (1.0, 1.0, 1.0)

    def to_local(self, p):
        """`p` in the node's stored coordinates: the frame's inverse, then each component
        divided by the node's scale on that axis, so a scaled primitive writes the points
        that rebuild it."""
        q = super().to_local(p)
        s = self._edit_scale
        if q is None or s == (1.0, 1.0, 1.0):
            return q
        return FreeCAD.Vector(q.x / s[0], q.y / s[1], q.z / s[2])

    def to_global(self, p):
        """The inverse of `to_local`: scaled per axis, then through the frame."""
        s = self._edit_scale
        if p is not None and s != (1.0, 1.0, 1.0):
            p = FreeCAD.Vector(p.x * s[0], p.y * s[1], p.z * s[2])
        return super().to_global(p)

    def _snapshot_original(self):
        """What Cancel's `restore_original` puts back: taken on entering edit, and again when
        an undo goes past the session's start."""
        if getattr(self, "_node_id", None) is not None:
            placement, scale = node_transform(self._sdf, self._node_id).affine.placement_and_scale()
            self._original_props = {
                "Points": self._stored_points(),
                "Placement": placement,
                "Scale": scale,
                "SdfField": None,
                "OriginMode": self._stored_origin_mode(),
                "ExtrudeParams": None,
                "EdgeBlends": self._stored_edge_blends(),
            }

    def _stored_edge_blends(self):
        """The edited node's `edge_blends` entries, [] when it has none."""
        node = node_primitive(self._sdf, self._node_id)
        return list(node["params"].get("edge_blends") or []) if node else []

    def _arrange_loaded_points(self):
        """Put the points `_load_edit_state` loaded into the creator's own layout, where it
        keeps one that differs from `obj.Points` (the box adds its centre). The undo reload
        runs it right after the load; a creator's `edit_object` does its own."""

    def cancel(self):
        self._drop_stage_typing()
        self._hide_marquee_rect()
        self._marquee_press_pos = None
        self._marquee_active = False
        self._dispose_gizmo()
        self._leave_edge_edit()
        self._undo_session_steps()
        self._clear_drag_snapshot()
        if getattr(self, "_snap_indicator", None):
            self._snap_indicator.undraw()
            self._snap_indicator = None
        if getattr(self, "_snap_guide", None):
            self._snap_guide.undraw()
            self._snap_guide = None
        super().cancel()

    #: Handle colours. Yellow marks the origin (the point the gizmo sits on when
    #: nothing is selected); white marks the selected point and outranks it.
    HANDLE_COLOR          = (1.0, 0.5, 0.0)
    HANDLE_COLOR_ORIGIN   = (1.0, 1.0, 0.0)
    HANDLE_COLOR_SELECTED = (1.0, 1.0, 1.0)

    def get_context_menu(self, event_dict=None):
        items = list(super().get_context_menu(event_dict) or [])
        if not getattr(self, "points", None):
            return items    # nothing placed yet, so there is no origin to move
        prefix = [MenuItem("Set Origin", children=self.get_origin_menu())]
        blend = self._edge_menu_item()
        if blend is not None:
            prefix.append(blend)
        return prefix + [SEPARATOR] + items

    # ------------------------------------------------------------------
    # Edit mode: hover, handle selection, drag
    # ------------------------------------------------------------------

    def handle_move(self, event_dict):
        """Editing: the driver (the drag tick, control points through `_tool_hover`, the
        gizmo's hover). Creating: the stage preview, or FldBase's workplane hover."""
        if self._is_editing:
            super().handle_move(event_dict)
            return

        if self.state in _CREATION_PREVIEW_STAGES:
            pos = self._snap_stage_point(self.state, self._project_for_stage(self.state, event_dict),
                                         event_dict)
            if pos:
                self._on_stage_preview(self.state, pos)
                if self._stage_typed is not None:
                    self._refresh_typed_from_mouse()    # Typed sizes hold, the rest follow
                self.update_preview()
                self._show_stage_readout()
            return

        # PLACE_ANCHOR or IDLE: FldBase's workplane hover (snap grid shown by FldBase).
        # Not super(): with no controller while creating, the driver swallows the move.
        FldSdfToolBase.handle_move(self, event_dict)

    def _edit_on_mouse_press(self, event_dict):
        """LMB in edit mode: delegates to SelectionGizmoMixin / GizmoDriverMixin."""
        if event_dict.get("Button") != QtCore.Qt.LeftButton:
            return False
        return super().on_button1_down(event_dict)

    # ------------------------------------------------------------------
    # Creation state machine - driven by CREATION_STEPS
    # ------------------------------------------------------------------

    def _primitive_name(self):
        return type(self).__name__.replace("Creator", "")

    def on_button1_down(self, event_dict):
        """Unified creation click handler: accept current stage and advance."""
        if self._is_editing:
            return self._edit_on_mouse_press(event_dict)

        if not self.CREATION_STEPS or self.state not in self.CREATION_STEPS:
            return True

        if self._stage_typed is not None:
            return self._accept_typed_stage()    # a click accepts the typed sizes, not the mouse

        skip = [self._preview_obj] if self._preview_obj else None

        # Preview stages project onto the anchor-locked plane/axis, matching handle_move;
        # PLACE_ANCHOR resolves the initial working-plane click.
        if self.state in _CREATION_PREVIEW_STAGES:
            pos = self._project_for_stage(self.state, event_dict)
        else:
            pos = self._resolve_wp_click(event_dict, skip_objects=skip)
        # The click lands where the Ctrl-snapped preview showed it.
        pos = self._snap_stage_point(self.state, pos, event_dict)

        if pos is None:
            return True

        self._on_stage_accept(self.state, pos)
        self._advance_creation_step()
        self._show_stage_readout()
        return True

    # ------------------------------------------------------------------
    # Typed sizes while dragging out a stage
    # ------------------------------------------------------------------

    def _stage_entry(self, state):
        """The readout and typed sizes for creation stage `state`, or None for neither."""
        return None

    def _stage_point_for(self, state, values):
        """The point `_on_stage_preview`/`_on_stage_accept` take for signed sizes `values`."""
        raise NotImplementedError

    def _plane_axes(self):
        """(u, v, n): the working plane's axes in world space."""
        rot = (self.working_plane or FreeCAD.Placement()).Rotation
        return (rot.multVec(FreeCAD.Vector(1, 0, 0)), rot.multVec(FreeCAD.Vector(0, 1, 0)),
                rot.multVec(FreeCAD.Vector(0, 0, 1)))

    def _normal_offset(self, pos):
        """Signed distance of `pos` from the DRAG_Z base along the plane normal."""
        base = getattr(self, "_height_drag_base", None) or self._anchor_pt
        return (pos - base).dot(self._plane_axes()[2])

    def _normal_stage_point(self, v):
        """The DRAG_Z point `v` along the plane normal from its base (`_project_for_stage`)."""
        base = getattr(self, "_height_drag_base", None) or self._anchor_pt
        return base + self._plane_axes()[2] * v

    def _in_plane(self, centre, p):
        """`p - centre` with its normal component removed."""
        d = p - centre
        n = self._plane_axes()[2]
        return d - n * d.dot(n)

    def _radial_stage_point(self, centre, toward, v):
        """The point `v` from `centre`, in the plane, in the direction of `toward`
        (the plane's u when `toward` is on the centre)."""
        d = self._in_plane(centre, toward)
        if d.Length < 1e-9:
            d = self._plane_axes()[0]
        return centre + d.normalize() * v

    def takes_typed_entry(self):
        """True while a creation stage with an entry is being dragged out: the input filter
        then claims digits from FreeCAD's view shortcuts."""
        return (not self._is_editing and self.state in _CREATION_PREVIEW_STAGES
                and self.state in self.CREATION_STEPS
                and self._stage_entry(self.state) is not None)

    def on_key_press(self, event_dict):
        """Typed sizes while dragging out a stage come first; else FldBase."""
        if self._stage_key(event_dict.get("TypedKey")):
            return True
        return super().on_key_press(event_dict)

    def _stage_key(self, name):
        """One key for the stage's typed sizes. True = consumed. With nothing typed, a
        digit, `.` or `-` starts typing, and so does Tab, which then moves to the next size
        (Tab must never reach the tool's toggle-edit, which ends the tool). Enter,
        Esc and Backspace stay the tool's."""
        if name is None or not self.takes_typed_entry():
            return False
        if self._stage_typed is None:
            if name not in typed.TYPED_CHARS and name != "tab":
                return False
            e = self._stage_entry(self.state)
            self._stage_typed = {"buffers": [""] * len(e.values), "index": 0,
                                 "mouse": list(e.values), "signs": list(e.signs),
                                 "held": [None] * len(e.values), "signed": e.signed}
        t = self._stage_typed
        if name == "esc":
            return self._cancel_typed_size()
        if name == "enter":
            return self._accept_typed_stage()
        if name == "tab":
            t["index"] = (t["index"] + 1) % len(t["buffers"])
        else:
            i = t["index"]
            if not t["buffers"][i]:
                t["held"][i] = t["signs"][i]    # A typed size keeps the side it started on
            t["buffers"][i] = typed.edit_buffer(t["buffers"][i], name)
        self._preview_typed_stage()
        return True

    def _typed_stage_values(self):
        """The signed sizes: a typed size on the side it was typed on, an untyped
        one the mouse's size on the mouse's side. On a signed stage (a height) a typed number
        is the value itself, `5` up the normal and `-5` against it, whichever side the mouse
        is on; until the buffer is a number (`""`, `-`, `.`) the mouse drives."""
        t = self._stage_typed
        out = []
        for b, f, s, h in zip(t["buffers"], t["mouse"], t["signs"], t["held"]):
            if t["signed"]:
                out.append(float(b) if b not in ("", "-", ".", "-.") else s * f)
            else:
                out.append((h if b else s) * typed.buffer_value(b, f))
        return out

    def _refresh_typed_from_mouse(self):
        """While some sizes are typed: take the mouse's sizes and sides from the preview it
        just drove, then preview again with the typed sizes held."""
        e = self._stage_entry(self.state)
        if e is None:
            return
        t = self._stage_typed
        t["mouse"], t["signs"] = list(e.values), list(e.signs)
        self._on_stage_preview(self.state, self._stage_point_for(self.state, self._typed_stage_values()))

    def _cancel_typed_size(self):
        """Esc or RMB while sizes are typed: the active size drops its typed value
        and follows the mouse; on a size with nothing typed, every size does. When none is
        typed any more, typing ends. True: the key or click is consumed."""
        t = self._stage_typed
        i = t["index"]
        if t["buffers"][i]:
            t["buffers"][i] = ""
        else:
            t["buffers"] = [""] * len(t["buffers"])
        pos = self._stage_point_for(self.state, self._typed_stage_values())
        if not any(t["buffers"]):
            self._stage_typed = None
        self._on_stage_preview(self.state, pos)
        self.update_preview()
        self._show_stage_readout()
        return True

    def on_context_menu(self, event_dict):
        """RMB while a size is typed in a creation stage cancels it, like Esc, and opens no
        menu (the workbench's RMB = Esc while a value is pending). Otherwise
        as before: the gizmo's handling, then the tool's menu."""
        if self._stage_typed is not None and self.takes_typed_entry():
            return self._cancel_typed_size()
        return super().on_context_menu(event_dict)

    def _preview_typed_stage(self):
        pos = self._stage_point_for(self.state, self._typed_stage_values())
        self._on_stage_preview(self.state, pos)
        self.update_preview()
        self._show_stage_readout()

    def _accept_typed_stage(self):
        """Enter, or an LMB press, while sizes are typed: accept the stage with them."""
        pos = self._stage_point_for(self.state, self._typed_stage_values())
        self._stage_typed = None
        self._on_stage_accept(self.state, pos)
        self._advance_creation_step()
        self._show_stage_readout()
        return True

    def _show_stage_readout(self):
        """The box under the dragged point: the live sizes, or the typed ones with brackets
        on the active size. Hidden when the stage has no entry (or creation is over)."""
        e = self._stage_entry(self.state) if self.takes_typed_entry() else None
        if e is None:
            if self._stage_readout is not None:
                self._stage_readout.hide()
            return
        t = self._stage_typed
        if t is None:
            text = f"{e.label}  {', '.join(typed.fmt(v) for v in e.values)} {e.unit}"
        else:
            shown = [typed.TYPED_HTML.format(b) if b else typed.LIVE_HTML.format(typed.fmt(f))
                     for b, f in zip(t["buffers"], t["mouse"])]
            shown[t["index"]] = f"[{shown[t['index']]}]"
            text = typed.ROW_HTML.format(f"{e.label}  {', '.join(shown)} {e.unit}")
        if self._stage_readout is None:
            from freecad.fields.core.input.fld_readout import FldReadout
            self._stage_readout = FldReadout()
        self._stage_readout.show(self.view, text)

    def _drop_stage_typing(self):
        """Forget typed sizes and delete the box (cancel, reset, terminate)."""
        self._stage_typed = None
        if self._stage_readout is not None:
            self._stage_readout.dispose()

    def _advance_creation_step(self):
        """Move to the next creation stage. After the last, the click commits like Accept:
        the tool ends, or with Auto Repeat the next creation starts (`finish`)."""
        steps = self.CREATION_STEPS
        if self.state not in steps:
            return
        idx = steps.index(self.state)
        if idx + 1 < len(steps):
            next_state = steps[idx + 1]
            self.state = next_state
            self._log_stage_hint()
        else:
            self.state = ToolState.FINALIZED
            self.finish()

    def _log_stage_hint(self, name=None):
        """Log what the current creation stage waits for, and show it in the status bar."""
        hint = f"{name or self._primitive_name()}: {_STAGE_HINTS.get(self.state, 'Click to begin')}"
        fld_logger.info(hint)
        self.set_status_prompt(hint)

    def _project_for_stage(self, state, event_dict):
        """Return the world-space point appropriate for the given creation stage."""
        wp = self.working_plane
        if state == ToolState.DRAG_Z:
            base = getattr(self, "_height_drag_base", None) or self._anchor_pt
            if base is None:
                return None
            normal = wp.Rotation.multVec(FreeCAD.Vector(0, 0, 1)) if wp else FreeCAD.Vector(0, 0, 1)
            return FldInputManager.get_instance().get_axis_point(self.view, base, normal, event_dict)
        else:
            # DRAG_XY / CUSTOM_N: project onto workplane XY locked to anchor Z
            normal = wp.Rotation.multVec(FreeCAD.Vector(0, 0, 1)) if wp else FreeCAD.Vector(0, 0, 1)
            origin = self._anchor_pt or (wp.Base if wp else FreeCAD.Vector())
            return self.projector.get_mouse_world_pos(
                event_dict, normal, origin, place_on_geometry=False
            )

    def _snap_stage_point(self, state, pos, event_dict):
        """Ctrl-snap a creation-stage point without leaving that stage's constraint.

        PLACE_ANCHOR and DRAG_XY quantize the in-plane offset (from the plane origin,
        or from the anchor once there is one) in the working plane's own axes, then
        drop any off-plane part, so a vertex candidate is projected into the plane.
        DRAG_Z quantizes the height along the plane normal from the drag base. The
        CUSTOM stages turn the point into a parameter (a radius, a bevel), which a
        grid point would not quantize, so they pass through.
        """
        if state not in (ToolState.PLACE_ANCHOR, ToolState.DRAG_XY, ToolState.DRAG_Z):
            self._hide_snap_visuals()    # a stage that doesn't snap shows no guide left from the last
            return pos
        if pos is None:
            return pos
        from freecad.fields.core.input import fld_snap
        if not fld_snap.snap_active():
            self._hide_snap_visuals()
            return pos
        wp = self.working_plane or FreeCAD.Placement()
        u = wp.Rotation.multVec(FreeCAD.Vector(1, 0, 0))
        v = wp.Rotation.multVec(FreeCAD.Vector(0, 1, 0))
        n = wp.Rotation.multVec(FreeCAD.Vector(0, 0, 1))
        exclude = [self._preview_obj] if getattr(self, "_preview_obj", None) else []
        if state == ToolState.DRAG_Z:
            base = getattr(self, "_height_drag_base", None) or self._anchor_pt
            if base is None:
                return pos
            snapped = self._apply_snap(pos, event_dict, origin=base, axis_unit_vec=n, exclude=exclude)
            self._show_creation_guide(state, base, n, u)
            return base + n * (snapped - base).dot(n)
        origin = self._anchor_pt if (state == ToolState.DRAG_XY and self._anchor_pt) else wp.Base
        snapped = self._apply_snap(pos, event_dict, origin=origin, frame_axes=(u, v), exclude=exclude)
        self._show_creation_guide(state, origin, n, u)
        return snapped - n * (snapped - origin).dot(n)

    def _show_creation_guide(self, state, origin, n, u):
        """The snap guide for a creation stage's constrained drag: an axis along the
        plane normal for the height stage, the plane's grid (`u` fixes its basis) otherwise."""
        guide = getattr(self, "_snap_guide", None)
        if not guide or not self.view:
            return
        if state == ToolState.DRAG_Z:
            guide.show_axis(origin, n, self.view)
        else:
            guide.show_plane(origin, n, self.view, u_hint=u)

    def _on_stage_accept(self, state, pos):
        """Subclass: record pos for the given creation stage."""
        pass

    def _on_stage_preview(self, state, pos):
        """Subclass: update internal state from pos so _get_preview_field() returns the right shape."""
        pass


    def _sync_edit_points(self):
        """Sync fld_point positions back to tool-specific variables. Override in subclasses."""
        pass

    def _get_edit_preview_field(self):
        """Return the SDF field for the current edit state. Defaults to _get_preview_field."""
        return self._get_preview_field()

    # Axis constraint helpers inherited from FldBase

    def finish(self):
        """In edit mode, finish commits edits then terminates unless autorepeat. Otherwise, standard creation finish."""
        if getattr(self, "_terminated", False):
            return
        if getattr(self, "_is_editing", False):
            self._dispose_gizmo(commit=True)
            if getattr(self, "_node_id", None) is not None:
                if self._sdf is not None and self._sdf.Document:
                    self._persist_node_edit()
            self._leave_edge_edit()

            self._is_editing = False
            self._edit_scale = (1.0, 1.0, 1.0)
            self._undo_base = None
            self._clear_drag_snapshot()
            self._edit_pivot = None
            self._edit_last_angle = 0.0
            self._preview_obj = None
            self._sdf = None
            self._node_id = None
            if self.autorepeat:
                self.reset_state()
            else:
                self.terminate()
            return

        if self.is_in_progress():
            name = type(self).__name__.replace("Creator", "")
            if self.is_unplaced():
                self._place_default()    # OK with no click: the typed Position and sizes
            if self.autorepeat:
                self._finalize_object(name, terminate=False)
                self.reset_state()
                fld_logger.info(f"{name} accepted. Tool remains active.")
            else:
                self._finalize_object(name, terminate=True)
        else:
            self.terminate()



    def _init_working_plane(self):
        """Pre-load a workplane if one isn't already detected from selection."""
        self._detect_selected_workplane()
        if not self.working_plane:
            visible_wps = self.get_visible_workplanes()
            if visible_wps:
                wp = visible_wps[0]
                if hasattr(wp, "getGlobalPlacement"):
                    self.working_plane = wp.getGlobalPlacement()
                elif hasattr(wp, "Placement"):
                    self.working_plane = wp.Placement
                else:
                    self.working_plane = wp
                self._working_plane_is_fallback = True

    def _compute_default_size(self):
        """Return a world-space length (~15% of viewport height) used to size the initial spawned primitive."""
        try:
            cam = self.view.getCameraNode()
            if isinstance(cam, coin.SoOrthographicCamera):
                h = cam.height.getValue()
            else:
                h = 2.0 * cam.focalDistance.getValue() * math.tan(cam.heightAngle.getValue() / 2.0)
            size = h * 0.15
        except Exception as e:
            fld_logger.debug(f"PrimitiveCreatorBase._compute_default_size: {e}")
            size = 200.0
        return max(5.0, min(size, 500.0))

    @staticmethod
    def _box_corners_local(center, half_size):
        """Return list of 8 FreeCAD.Vector corners in local space (see primitive_sizes)."""
        return box_corners_local(center, half_size)

    def _add_transform_handles(self):
        pass  # Gizmo rings/arrows are the transform handles; legacy center/rot dots removed

    def _get_preview_field(self):
        """Subclasses return the current field based on click state + current_point."""
        return None

    def _get_final_field(self):
        """Subclasses return the final field when placement is committed."""
        return None

    def _get_final_points(self):
        """Default implementation: returns self.points mapped to local space.
        
        This ensures that 'obj.Points' always stores coordinates in the field's
        local coordinate system (relative to obj.Placement / self.working_plane).
        """
        if not self.points:
            return None
            
        # Re-map stored world points to local space using the locked working plane
        return [self.to_local(p) for p in self.points]

    # ------------------------------------------------------------------
    # Task panel contract — origin (Transform) + named dimensions (Parameters)
    # ------------------------------------------------------------------

    #: World-space creation-state vectors moved by translate(); subclasses extend.
    TRANSLATABLE_ATTRS = ("_anchor_pt", "_profile_end", "current_point",
                          "_height_drag_base")

    #: False for creators whose geometry is anchored to a linked object (a curve or
    #: surface): moving them from the panel would detach the result from its source.
    SUPPORTS_ORIGIN_EDIT = True

    def panel_actions(self):
        """Extra buttons for the task panel, as (label, tooltip, handler) tuples; none by
        default. The panel reads this on every refresh."""
        return []

    # ------------------------------------------------------------------
    # The origin contract: Set Origin and the working plane
    # ------------------------------------------------------------------

    #: Which modes this primitive offers in the right-click "Set Origin" menu.
    #:
    #: Subclasses never override this: every primitive supports "Center" and
    #: "Current Point". What differs across primitives is what the modes mean:
    #: "Center" is always the solid's geometric centre; "Current Point" is the
    #: currently selected/active control point (or reference point fallback).
    ORIGIN_MODES = ("Center", "Current Point")
    DEFAULT_ORIGIN_MODE = "Center"

    def get_parameters(self):
        """Named dimensions in mm for the panel's Parameters group.

        Empty dict = nothing to show yet (e.g. before the first creation click).
        """
        return {}

    # --- expressions on the panel's size boxes (edit sessions only) ----------------------

    def _expression_target(self):
        """The edited node's adapter, or None while creating (no node yet)."""
        if not self._in_node_session():
            return None
        from freecad.fields.core.graph.modifier_access import ModifierNodeAdapter
        return ModifierNodeAdapter(self._sdf, self._node_id)

    def _driven_size_params(self):
        """`get_parameters()` with each driven size replaced by its resolved value
        (`ModifierNodeAdapter.resolved`), or None when no size changes."""
        ad = self._expression_target()
        if ad is None:
            return None
        params = self.get_parameters()
        new = dict(params)
        for key in params:
            if ad.expression(key):
                try:
                    new[key] = ad.resolved(key)
                except KeyError as e:
                    fld_logger.debug(f"_driven_size_params: {key!r} names nothing in the node: {e}")
        return new if new != params else None

    def load_driven_sizes(self):
        """Put the resolved driven sizes into the session's points (the panel calls this
        once, when its boxes are built)."""
        new = self._driven_size_params()
        if new is not None:
            self._apply_parameters(new)

    def _reload_edit_state(self, doc):
        """After the undo reload (PrimitiveGizmoMixin) the points are the stored ones: put the
        driven sizes back to their resolved values and show them in the boxes."""
        super()._reload_edit_state(doc)
        if getattr(self, "_terminated", False):
            return
        new = self._driven_size_params()
        if new is not None:
            self.set_parameters(new)
        self.refresh_expressions()

    def _after_expression_set(self, key):
        new = self._driven_size_params()
        if new is not None:
            self.set_parameters(new)

    def _apply_parameters(self, params):
        """Subclass hook: write params back into the geometry AND, during creation,
        into the state the stage preview rebuilds from. Return True when applied.

        Never call update_preview/update_ui from here — set_parameters does that.
        """
        return False


    def _update_ghost_visuals(self):
        """Standard implementation for primitive tools to show points/edges."""
        pass



    def get_snapping_menu(self):
        # The three entries above the separator are a mutually-exclusive pick of
        # *what surface a free (non-axis-locked) point drag projects onto* --
        # nothing, the workplane/SDF, or any geometry. They do NOT disable
        # snapping; grid/vertex/angle snap (below the separator, the shared
        # block from FldBase used by every tool) still applies regardless of
        # this pick, and grid snap defaults ON. Labelled "Projection Surface"
        # rather than "Snap ..." specifically so it can't read as a master
        # snap-off switch -- that confusion is exactly what shipped before.
        projection = MenuItem("Projection", children=[
            MenuItem("None", action=lambda: self._set_edit_snap('off'),
                     checked=self._edit_snap_mode == 'off'),
            MenuItem("Workplane + SDF", action=lambda: self._set_edit_snap('workplane_sdf'),
                     checked=self._edit_snap_mode == 'workplane_sdf'),
            MenuItem("All Geometry", action=lambda: self._set_edit_snap('all'),
                     checked=self._edit_snap_mode == 'all'),
        ])
        # 1 + 7 entries: the menu stays at the pie's eight slots.
        return [projection] + self.get_snap_pref_menu()

    def _set_edit_snap(self, mode):
        self._edit_snap_mode = mode

    def _undraw_creation_handles(self):
        """Undraw the creation-phase point handles and line set.

        Unguarded on purpose: an `undraw()` that raises propagates. `_do_terminate`
        keeps its own copy that swallows each failure.
        """
        for fld_pt in self.fld_points:
            fld_pt.undraw()
        self.fld_points.clear()
        if self.fld_line_set:
            self.fld_line_set.undraw()
            self.fld_line_set = None

    def reset_state(self):
        """Override to clear internal primitive state (points, visuals)."""
        super().reset_state()
        self._drop_stage_typing()
        self._drop_creation_preview()
        # Return to first creation step (or IDLE if no steps defined)
        self.state = self.CREATION_STEPS[0] if self.CREATION_STEPS else ToolState.IDLE
        if self.CREATION_STEPS:
            self._log_stage_hint()
        self._anchor_pt = None
        self._current_point_idx = None
        self._origin_mode = self.DEFAULT_ORIGIN_MODE
        self._edit_scale = (1.0, 1.0, 1.0)
        # Auto Repeat keeps this instance alive across commits, so hand the
        # user's drawing plane back before the next primitive starts.
        if self._drawing_plane is not None:
            self.working_plane = self._drawing_plane
            self._drawing_plane = None
        self._locked_params.clear()
        self._pending_origin = None
        self.points = []
        self._undraw_creation_handles()
        self._edit_snap_mode = 'off'
        self._drag_return_state = ToolState.IDLE
        self._dispose_gizmo()
        self._leave_edge_edit()
        self._init_snap_visuals()    # the next creation (Auto Repeat) starts with its feedback
        self.update_ui()
        self.view.redraw()


    def _do_terminate(self):
        self._reset_expressions()
        try:
            self._drop_stage_typing()
            self._drop_creation_preview()
            self._hide_marquee_rect()
            for fld_pt in self.fld_points:
                try:
                    fld_pt.undraw()
                except Exception as e:
                    fld_logger.debug(f"PrimitiveCreatorBase._do_terminate: Failed to undraw point: {e}")
            self.fld_points.clear()
            if self.fld_line_set:
                try:
                    self.fld_line_set.undraw()
                except Exception as e:
                    fld_logger.debug(f"PrimitiveCreatorBase._do_terminate: Failed to undraw line set: {e}")
                self.fld_line_set = None
            try:
                self._dispose_gizmo()
            except Exception as e:
                fld_logger.debug(f"PrimitiveCreatorBase._do_terminate: Failed to dispose gizmo: {e}")
            try:
                self._leave_edge_edit()
            except Exception as e:
                fld_logger.debug(f"PrimitiveCreatorBase._do_terminate: Failed to remove the edge overlay: {e}")
            if getattr(self, "_snap_indicator", None):
                try:
                    self._snap_indicator.undraw()
                except Exception as e:
                    fld_logger.debug(f"PrimitiveCreatorBase._do_terminate: Failed to undraw snap indicator: {e}")
                self._snap_indicator = None
            if getattr(self, "_snap_guide", None):
                try:
                    self._snap_guide.undraw()
                except Exception as e:
                    fld_logger.debug(f"PrimitiveCreatorBase._do_terminate: Failed to undraw snap guide: {e}")
                self._snap_guide = None
            if self.view and self.view.getSceneGraph() and self.points_root:
                self.view.getSceneGraph().removeChild(self.points_root)
        except Exception as e:
            fld_logger.debug(f"PrimitiveCreatorBase._do_terminate: {e}")
        super()._do_terminate()


