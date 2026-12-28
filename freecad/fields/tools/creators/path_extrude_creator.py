# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import FreeCAD
import FreeCADGui
from freecad.fields.core import fld_logger
from freecad.fields.tools.primitive_creator_base import PrimitiveCreatorBase, StageEntry
from freecad.fields.ui_helpers import show_task_panel
from freecad.fields.tools.fld_base import ToolState
from freecad.fields.core.sdf.sdf_curve_sweep import SdfCurveSweepField
from PySide import QtCore
from freecad.fields.core.graph.curve_access import curve_spline, is_curve_source, source_loops
from freecad.fields.core.sdf.sdf2d.box import Sdf2dBox
from freecad.fields.core.sdf.sdf2d.circle import Sdf2dCircle

from freecad.fields.tools.creators.extrusion_creator import _BaseExtrudeCreator
from freecad.fields.core.graph.extrude_access import (
    add_extrude_to_part, node_extrude_profile_curve,
)
import json

MIN_PROFILE_DIM_MM = 0.5


class _ProfilePickObserver:
    """FreeCAD selection observer armed by PathExtrudeCreator.arm_profile_pick: the next
    selection is handed to `tool.take_profile` once FreeCAD's selection has settled."""

    def __init__(self, tool):
        self._tool = tool

    def addSelection(self, doc, obj, sub, pnt):
        from PySide import QtCore
        QtCore.QTimer.singleShot(0, lambda: self._take(doc, obj))

    def _take(self, doc_name, obj_name):
        tool = self._tool
        if not tool.is_picking_profile():
            return
        from freecad.fields.core.input.fld_tool_manager import selected_sdf_node
        try:
            doc_obj = FreeCAD.getDocument(doc_name).getObject(obj_name)
        except Exception as e:
            fld_logger.debug(f"_ProfilePickObserver: cannot resolve {doc_name}.{obj_name}: {e}")
            doc_obj = None
        tool.take_profile(doc_obj, selected_sdf_node())

# Property name -> (FreeCAD property type, default, enumeration or None).
# One table drives three things: the tool's own state, what the panel edits,
# and the properties stamped on the committed object. The stamping matters --
# the object is what a reload rebuilds the field from, so a parameter missing
# there comes back as a default and the solid silently changes shape.
_PARAM_SPECS = {
    "ProfileType": ("App::PropertyEnumeration", "Rectangle",
                    ["Circle", "Rectangle", "Section", "Curve"]),
    "Width":       ("App::PropertyFloat", 10.0, None),
    "Height":      ("App::PropertyFloat", 6.0, None),
    "Radius":      ("App::PropertyFloat", 5.0, None),
    "StartScale":  ("App::PropertyFloat", 1.0, None),
    "EndScale":    ("App::PropertyFloat", 1.0, None),
    "Twist":       ("App::PropertyFloat", 0.0, None),
    "CapType":     ("App::PropertyEnumeration", "Flat", list(SdfCurveSweepField.CAP_TYPES)),
}
_PARAM_DEFAULTS = {k: v[1] for k, v in _PARAM_SPECS.items()}


class PathExtrudeCreator(_BaseExtrudeCreator):
    """Interactive tool for creating and editing Extrude solids swept along a path.

    Drag sets the profile size; everything else comes from the task panel.
    """

    CREATION_STEPS = [ToolState.DRAG_Z]

    # Geometry is anchored to the linked path curve — the panel must not move it.
    SUPPORTS_ORIGIN_EDIT = False
    EXTRUDE_MODE = "sweep"

    # Panel parameter -> the Extrude node param an expression drives (EXTRUDE_KEYS). The panel
    # binds its boxes by these keys; `_driven_size_params` reads them back.
    EXPRESSION_KEYS = {"Width": "width", "Height": "profile_height", "Radius": "radius",
                       "StartScale": "start_scale", "EndScale": "end_scale", "Twist": "twist"}

    def get_command_id(self):
        return "Fields_Extrude"

    def get_sdf_type(self):
        return "path_extrude"

    def _extrude_params(self):
        """('sweep', path curve, params); Section needs a source shape, else Circle. Curve
        stays Curve while editing (its curve may be gone; the node is not rewritten as a circle)
        and is a Circle in creation without a profile curve."""
        profile = self._params.get("ProfileType", "Rectangle")
        section_node = ""
        if profile == "Section":
            if self._section is not None:
                section_node = self._section[1]
            else:
                profile = "Circle"      # what the preview falls back to and draws
        elif (profile == "Curve" and self._profile_curve is None
              and not getattr(self, "_is_editing", False)):
            profile = "Circle"
        p = {
            "profile": profile,
            "width": float(self._params.get("Width", 10.0)),
            "profile_height": float(self._params.get("Height", 6.0)),
            "radius": float(self._params.get("Radius", 5.0)),
            "start_scale": float(self._params.get("StartScale", 1.0)),
            "end_scale": float(self._params.get("EndScale", 1.0)),
            "twist": float(self._params.get("Twist", 0.0)),
            "cap_type": str(self._params.get("CapType", "Flat")),
        }
        p["section_node"] = section_node
        return ("sweep", self._curve_obj, p)

    def _add_node(self, doc, points, placement):
        """The sweep node, in a part of its own, or in the Section's when one is set (it reads that
        part's shape); a "Curve" profile also
        wires its curve to the node's Profile input."""
        mode, source, p = self._extrude_params()
        part = self._section[0] if self._section is not None else None
        profile_curve = self._profile_curve if p["profile"] == "Curve" else None
        return add_extrude_to_part(doc, mode, source, p, part=part, profile_curve=profile_curve)

    def __init__(self, path=None, profile_curve=None, section=None):
        """`path`: the path curve; `profile_curve`: a closed curve swept as the "Curve"
        profile; `section`: (SDF part, node id) swept as the "Section" profile. Nothing is read
        from the selection (`classify_extrude_selection` decides that, in the command)."""
        super().__init__()
        self._curve_obj = path
        self._profile_curve = profile_curve   # closed curve of the "Curve" profile
        self._section = section               # (SDF part, node id) the Section profile cuts
        self._params = dict(_PARAM_DEFAULTS)
        if profile_curve is not None:
            self._params["ProfileType"] = "Curve"
        elif section is not None:
            self._params["ProfileType"] = "Section"
        self._segs_3d = None
        self._cached_sweep = None

        if self._curve_obj is not None:
            self._segs_3d = list(curve_spline(self._curve_obj).segments)
            self.working_plane = self._curve_obj.Placement
            self._working_plane_is_fallback = False
            # Drag distance is measured from the start of the path, not the
            # curve's Placement.Base — a curve whose points were edited after
            # creation no longer has its origin on the path.
            if self._segs_3d:
                self._anchor_pt = FreeCAD.Vector(*self._segs_3d[0][0])
            else:
                self._anchor_pt = self._curve_obj.Placement.Base

    # ── profile pick ─────────────────────────────────────────────

    def profile_pick_offered(self) -> bool:
        """True while creating: the panel shows "Pick profile" (editing keeps its profile)."""
        return not getattr(self, "_is_editing", False) and not getattr(self, "_terminated", False)

    def is_picking_profile(self) -> bool:
        return getattr(self, "_pick_observer", None) is not None

    def arm_profile_pick(self):
        """Take the next selection as the profile. A second call disarms."""
        if self.is_picking_profile():
            self.disarm_profile_pick()
            return
        self._pick_observer = _ProfilePickObserver(self)
        FreeCADGui.Selection.addObserver(self._pick_observer)
        self._notify_pick_state()
        fld_logger.info("Extrude: pick a closed curve or a shape for the profile (Esc to stop).")

    def disarm_profile_pick(self):
        obs = getattr(self, "_pick_observer", None)
        self._pick_observer = None
        if obs is not None:
            FreeCADGui.Selection.removeObserver(obs)
        self._notify_pick_state()

    def _notify_pick_state(self):
        """Tell the panel (`self.panel`, set in `_post_init`) the pick state changed."""
        panel = getattr(self, "panel", None)
        if panel is not None and hasattr(panel, "on_pick_state_changed"):
            panel.on_pick_state_changed()

    def take_profile(self, obj, section):
        """Use `obj` (a selected object) or `section` ((part, node id) or None) as the profile.
        Returns True when taken (and disarms); False with a warning when refused."""
        if section is not None:
            self._section = section
            self._profile_curve = None
            self._params["ProfileType"] = "Section"
        elif obj is not None and is_curve_source(obj):
            if obj is self._curve_obj:
                fld_logger.warn("Extrude: the path can't be its own profile.")
                return False
            count, closed = source_loops(obj)
            if count > 1:
                from freecad.fields.commands.cmd_curve_sdf import show_refusal
                show_refusal("Extrude: the profile needs a shape with one loop.")
                return False
            if not closed:
                fld_logger.warn("Extrude: the profile curve must be closed.")
                return False
            self._profile_curve = obj
            self._section = None
            self._params["ProfileType"] = "Curve"
        else:
            fld_logger.warn("Extrude: pick a closed curve or a shape.")
            return False
        self._cached_sweep = None
        self.disarm_profile_pick()
        self.set_parameters(self.get_parameters(), changed="ProfileType")
        return True

    def on_button1_down(self, event_dict):
        if self.is_picking_profile():
            return False        # FreeCAD's own selection takes the click
        return super().on_button1_down(event_dict)

    def on_key_press(self, event_dict):
        """Esc while armed stops the pick and keeps the tool (it reaches the creator here,
        before the tool menu's Cancel leaf)."""
        if (self.is_picking_profile() and event_dict.get("Key") == QtCore.Qt.Key_Escape
                and not event_dict.get("Modifiers")):
            self.disarm_profile_pick()
            return True
        return super().on_key_press(event_dict)

    def cancel(self):
        self.disarm_profile_pick()
        super().cancel()

    def finish(self):
        self.disarm_profile_pick()
        super().finish()

    def terminate(self):
        self.disarm_profile_pick()
        super().terminate()

    def _detect_selected_workplane(self):
        pass

    def _post_init(self):
        """Show this tool's own panel instead of the generic PrimitiveTaskPanel.

        Skips PrimitiveCreatorBase._post_init deliberately: it shows a
        PrimitiveTaskPanel, and two dialogs would be stacked in the task view.
        """
        super(PrimitiveCreatorBase, self)._post_init()
        if getattr(self, "_terminated", False):
            return
        from freecad.fields.tools.path_extrude_panel import PathExtrudeTaskPanel
        self.panel = PathExtrudeTaskPanel(self)
        gui_doc = FreeCADGui.getDocument(self.doc.Name)
        if not show_task_panel(self.panel, gui_doc):
            self.panel = None
            self.terminate()
            return
        self._dialog_open = True

    # ── parameters ──────────────────────────────────────────────────────────

    def get_parameters(self):
        return dict(self._params)

    def _apply_parameters(self, params):
        for key in _PARAM_DEFAULTS:
            if key in params:
                self._params[key] = params[key]
        for key in ("Width", "Height", "Radius"):
            self._params[key] = max(MIN_PROFILE_DIM_MM, float(self._params[key]))
        self._cached_sweep = None
        # No document write here: the edit's single write is _write_node_edit, at
        # Finish, in its "Edit <name>" step. The viewport shows the creator's
        # preview field meanwhile.
        return True

    def _driven_size_params(self):
        """`get_parameters()` with each driven panel value replaced by its resolved value. The
        base looks names up as the panel spells them ("Radius"), but the node keys are lowercase
        ("radius"), so this override maps through EXPRESSION_KEYS. None when no value changes."""
        ad = self._expression_target()
        if ad is None:
            return None
        params = self.get_parameters()
        new = dict(params)
        for name, key in self.EXPRESSION_KEYS.items():
            if ad.expression(key):
                try:
                    new[name] = ad.resolved(key)
                except KeyError as e:
                    fld_logger.debug(f"PathExtrudeCreator: {key!r} names nothing in the node: {e}")
        return new if new != params else None

    def _drag_dimension(self, pos):
        """Profile size implied by a drag from the path start to `pos`."""
        if not pos or not self._anchor_pt:
            return None
        return max(MIN_PROFILE_DIM_MM, (pos - self._anchor_pt).Length)

    def _on_stage_preview(self, state, pos):
        self._set_size_from_drag(state, pos)

    def _on_stage_accept(self, state, pos):
        self._set_size_from_drag(state, pos)

    def _stage_entry(self, state):
        if state == ToolState.DRAG_Z and self._anchor_pt is not None:
            if self._params["ProfileType"] == "Circle":
                return StageEntry("Radius", "mm", [self._params["Radius"]], [1])
            return StageEntry("Width", "mm", [self._params["Width"]], [1])
        return None

    def _stage_point_for(self, state, values):
        if state == ToolState.DRAG_Z:
            if self._params["ProfileType"] == "Circle":
                return self._normal_stage_point(values[0])
            return self._normal_stage_point(values[0] / 2.0)
        raise NotImplementedError

    def _set_size_from_drag(self, state, pos):
        """DRAG_Z sizes the profile: the radius directly, or the width with the
        height following the aspect ratio the panel currently shows."""
        if state != ToolState.DRAG_Z:
            return
        d = self._drag_dimension(pos)
        if d is None:
            return
        if self._params["ProfileType"] == "Circle":
            self._params["Radius"] = d
        else:
            aspect = self._params["Height"] / max(self._params["Width"], 1e-6)
            self._params["Width"] = 2.0 * d
            self._params["Height"] = max(MIN_PROFILE_DIM_MM, 2.0 * d * aspect)
        self._cached_sweep = None

    # ── field ───────────────────────────────────────────────────────────────

    def _build_profile(self):
        ptype = self._params["ProfileType"]
        if ptype == "Circle":
            return Sdf2dCircle(self._params["Radius"])
        if ptype == "Rectangle":
            return Sdf2dBox(size=(self._params["Width"], self._params["Height"]))
        if ptype == "Curve":
            if self._profile_curve is not None:
                from freecad.fields.core.sdf.curve_sampler import closed_spline_profile_2d
                try:
                    return closed_spline_profile_2d(curve_spline(self._profile_curve))
                except ValueError as e:
                    fld_logger.warn(f"Extrude: cannot use '{self._profile_curve.Label}' "
                                    f"as a profile: {e}")
            return Sdf2dCircle(self._params["Radius"])
        from freecad.fields.core.graph.field_nodes import section_profile_of_branch
        profile = None
        if self._section is not None:
            try:
                profile = section_profile_of_branch(*self._section)
            except Exception as e:
                fld_logger.warn(f"Extrude: cannot section the selected shape: {e}")
        if profile is None:
            # "Source Solid" with nothing selectable to section. Say so once and
            # fall back to the circle the Radius slider already describes, so the
            # preview keeps up instead of silently vanishing.
            fld_logger.warn("Extrude: no source solid selected to take a "
                            "profile from; using the Radius circle instead.")
            return Sdf2dCircle(self._params["Radius"])
        return profile

    def _sweep_field(self):
        if not self._segs_3d:
            return None
        if self._cached_sweep is None:
            try:
                self._cached_sweep = SdfCurveSweepField(
                    profile=self._build_profile(),
                    segments_3d=self._segs_3d,
                    start_scale=self._params["StartScale"],
                    end_scale=self._params["EndScale"],
                    twist_degrees=self._params["Twist"],
                    cap_type=self._params["CapType"],
                    is_closed=source_loops(self._curve_obj)[1],
                )
            except TypeError as e:
                # e.g. ProfileType "Source" pointed at something that is not a field
                fld_logger.error(f"Extrude: cannot sweep this profile: {e}")
                return None
        return self._cached_sweep

    def _get_preview_field(self):      return self._sweep_field()
    def _get_edit_preview_field(self): return self._sweep_field()
    def _get_final_field(self):        return self._sweep_field()

    def _primitive_name(self):
        base = self._curve_obj.Label if self._curve_obj else "Path"
        return f"{base}_Extrude"

    def _load_extrude_state(self, params):
        self._params["ProfileType"] = params.get("profile", "Rectangle")
        self._params["Width"] = float(params.get("width", 10.0))
        self._params["Height"] = float(params.get("profile_height", 6.0))
        self._params["Radius"] = float(params.get("radius", 5.0))
        self._params["StartScale"] = float(params.get("start_scale", 1.0))
        self._params["EndScale"] = float(params.get("end_scale", 1.0))
        self._params["Twist"] = float(params.get("twist", 0.0))
        self._params["CapType"] = str(params.get("cap_type", "Flat"))
        sec = params.get("section_node")
        sdf = getattr(self, "_sdf", None)       # the edited node's own part (set by edit_node)
        self._section = None
        if sec and sdf is not None:
            try:
                graph = json.loads(sdf.FieldGraphJson or "{}")
            except ValueError:
                graph = {}
            if any(isinstance(n, dict) and n.get("id") == sec for n in graph.get("nodes", [])):
                self._section = (sdf, sec)
        if self._params["ProfileType"] == "Curve":
            node_id = getattr(self, "_node_id", None)
            self._profile_curve = (node_extrude_profile_curve(sdf, node_id)
                                   if sdf is not None and node_id is not None else None)
            if self._profile_curve is None:
                fld_logger.warn("Extrude: the profile curve is gone")
        else:
            self._profile_curve = None

        if self._curve_obj is not None:
            self._segs_3d = list(curve_spline(self._curve_obj).segments)
            self.working_plane = self._curve_obj.Placement
            self._working_plane_is_fallback = False
            if self._segs_3d:
                self._anchor_pt = FreeCAD.Vector(*self._segs_3d[0][0])
            else:
                self._anchor_pt = self._curve_obj.Placement.Base
        self._cached_sweep = None

    def _after_edit_loaded(self):
        if getattr(self, "panel", None) is not None and hasattr(self.panel, "load_from_tool"):
            self.panel.load_from_tool()

    def _arrange_loaded_points(self):
        if getattr(self, "panel", None) is not None and hasattr(self.panel, "load_from_tool"):
            self.panel.load_from_tool()
