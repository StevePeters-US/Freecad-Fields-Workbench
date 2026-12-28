# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/sdf_slice_tool.py

Interactive tool for slicing an SDF object on a plane to produce
cross-section Fields curve objects (Catmull-Rom curve fitting, live preview,
and the task panel UI). See commands/cmd_sdf_slice.py for the thin
command-registration wrapper (CommandFldSdfSlice).
"""
import FreeCAD
import FreeCADGui
from PySide import QtCore, QtWidgets
from freecad.fields.core import fld_logger
from freecad.fields.core.input.fld_gui_utils import CollapsibleSection
from freecad.fields.ui_helpers import (
    QT_TRANSLATE_NOOP, rich_tooltip, make_checkbox, make_double_spinbox, make_int_spinbox,
    set_param_key, show_task_panel)
from pivy import coin
from freecad.fields.tools.fld_sdf_tool_base import FldSdfToolBase
from freecad.fields.tools.fld_base import DragTimerMixin, is_alive
from freecad.fields.core.input.gizmo.models import GizmoFrame, Kind, handle_set
from freecad.fields.core.input.gizmo.transform import delta_rotation
from freecad.fields.tools.gizmo_driver import GizmoDriverMixin
import math

from freecad.fields.core.sdf.sdf_slicer import _compute_bezier_handles as _compute_catmull_rom_handles
from collections import namedtuple

# Ceiling on one array. Slicing a 50 mm part at a 0.05 mm machining pitch is a
# thousand planes and that is a legitimate ask, so the limit is high; it exists
# because "spacing over length" turns a mistyped spacing into an unbounded number
# of document objects, and the panel says when it has capped rather than
# silently producing something other than what was asked for.
_MAX_ARRAY_SLICES = 2000
SliceOptions = namedtuple("SliceOptions", "tolerance angle_tol max_pts nesting "
                                          "debug_body body_thickness")


def resolve_array(length, by_count, count, spacing, limit=_MAX_ARRAY_SLICES):
    """(count, spacing, note) for one array of slice planes.

    Free of Qt on purpose. The panel that reads these numbers off spin boxes
    cannot be constructed without a GUI, and arithmetic that can only be
    exercised by hand in a running FreeCAD is arithmetic nobody checks.

    Both modes describe the same array from opposite ends. `by_count` fixes how
    many planes there are and divides the length between them, so the first sits
    on the slice plane and the last on the far end -- N planes make N-1 gaps, and
    using N there is the classic way to come up one gap short. Otherwise the
    spacing is fixed and the count is however many whole steps fit, plus the
    plane at zero.

    Args:
        length:   how far the array runs from the slice plane, in mm.
        by_count: True for count-over-length, False for spacing-over-length.
        count:    requested plane count, used only when `by_count`.
        spacing:  requested distance between planes, used only when not.
        limit:    ceiling on the returned count.

    Returns:
        (count, spacing, note) -- `note` is empty unless the count was capped.
    """
    length = max(float(length), 0.0)
    if by_count:
        count = max(2, int(count))
        spacing = (length / float(count - 1)) if length > 0.0 else 0.0
    else:
        spacing = max(float(spacing), 1e-6)
        count = max(2, int(math.floor(length / spacing + 1e-9)) + 1)

    note = ""
    if count > limit:
        note = (f"{count} slices exceeds the {limit}-slice limit, capping there. "
                f"Raise the spacing or shorten the length.")
        count = limit
    return count, spacing, note



def curve_params_from_slice(bspline):
    """The Fields curve object parameters for one contour returned by `trace_sdf`.

    do_slice does not store the returned BSpline -- it stores these parameters and
    the renderer redraws the Bezier chain from them, so this reconstruction *is* the
    curve the user sees. Kept as a free function so a test can measure it without a
    document or a task panel.

    `Closed` comes from the wrapper's `_is_closed`, never from the curve. The BSpline
    `_bezier_chain_to_bspline` builds is clamped, so OCC answers `isPeriodic()` False
    for every contour the slicer traces; reading it reopened every closed loop.

    Handles come from the wrapper's `_handle_in` / `_handle_out` for the same class of
    reason. Their lengths are a least-squares fit to the dense polyline
    (`sdf_slicer._solve_bezier_handles`), and recomputing them here from points and
    types alone would put chord/3 back -- the local rule the fit exists to replace --
    so the curve the user edits would not be the curve the slicer converged on. The
    chord/3 reconstruction stays as the fallback for a curve that carries no handles.
    """
    if hasattr(bspline, "_interpolation_points"):
        fit_pts = [FreeCAD.Vector(p) for p in bspline._interpolation_points]
    else:
        fit_pts = [FreeCAD.Vector(p) for p in bspline.getPoles()]
    is_closed = bool(getattr(bspline, "_is_closed", False))
    handle_types = list(getattr(bspline, "_handle_types", []) or [])

    solved_in = list(getattr(bspline, "_handle_in", []) or [])
    solved_out = list(getattr(bspline, "_handle_out", []) or [])
    if len(solved_in) == len(fit_pts) and len(solved_out) == len(fit_pts):
        h_in = [FreeCAD.Vector(p) for p in solved_in]
        h_out = [FreeCAD.Vector(p) for p in solved_out]
    else:
        h_in, h_out = _compute_catmull_rom_handles(fit_pts, is_closed, handle_types)

    # Expand per-point handle types to the flat 2*n HandleTypes list, and mark
    # Vector-handle points as Split (PointType=1) so the curve editor knows those
    # handles are intentionally non-collinear.
    ht_flat = []
    pt_types = []
    for j in range(len(fit_pts)):
        ht = handle_types[j] if j < len(handle_types) else 0
        ht_flat.extend([ht, ht])       # same type for in/out handle
        pt_types.append(1 if ht == 1 else 0)  # Split=1 at corners

    return {
        "Points": fit_pts,
        "HandleIn": h_in,
        "HandleOut": h_out,
        "Closed": is_closed,
        "HandleTypes": ht_flat,
        "PointTypes": pt_types,
    }


def build_slice_group_members(
    field, origin, normal, count=1, spacing=0.0,
    tolerance=0.1, max_control_points=200, angle_tolerance_deg=5.0
):
    """(c_idx, list[dict]) for one array of slice planes on `field`.

    Free of Qt and document dependencies so it can be verified in headless tests.

    Args:
        field: SdfField object to slice.
        origin: Base plane origin (FreeCAD.Vector).
        normal: Slice plane normal vector (FreeCAD.Vector).
        count: Number of slice planes.
        spacing: Distance between slice planes along normal, in mm.
        tolerance: Contour tolerance in mm.
        max_control_points: Maximum control points per fitted curve.
        angle_tolerance_deg: Corner detection angle threshold in degrees.

    Returns:
        list of (c_idx, [curve_dict, ...]) tuples, where each curve_dict
        contains the curve parameters and metadata (_achieved_deviation,
        _tolerance_met, etc.).
    """
    from freecad.fields.core.sdf.sdf_slicer import trace_sdf

    members = []
    for c_idx in range(count):
        current_origin = origin + normal * (c_idx * spacing)
        curves = trace_sdf(
            field, current_origin, normal,
            tolerance=tolerance,
            max_control_points=max_control_points,
            angle_tolerance_deg=angle_tolerance_deg
        )
        plane_curves = []
        for i, bspline in enumerate(curves):
            params = curve_params_from_slice(bspline)
            params["_achieved_deviation"] = getattr(bspline, "_achieved_deviation", None)
            params["_tolerance_met"] = getattr(bspline, "_tolerance_met", None)
            plane_curves.append(params)
        members.append((c_idx, plane_curves))
    return members


# The Panel's slicing: trace `source` at origin + normal*i*pitch, i in range(count).
PanelSlicePlan = namedtuple("PanelSlicePlan", "sdf node_id source origin normal count pitch")


def panel_slice_plan(sdf, node_id):
    """The Panel's planes when the branch of `node_id` in SDF part `sdf` ends in an
    enabled Panel, else None.

    Panel is the real-time preview of a slicing and Slice the way it is taken further,
    so the planes are the built SdfPanelField's own lattice -- offset + i*pitch along
    its axis, `count` of them -- never laid out a second time. The field traced is the
    Panel's Source: thickness and the end-board trim are preview-only.

    The field is the branch's last node built as the document builds it (branch_field). None
    when that is not an SdfPanelField: a branch that is not a Panel, a modifier above the
    Panel (it bends the planes, so there is no flat lattice to hand over), a bypassed
    Panel (the branch's field is then its Source), or a branch that does not build.
    Those slice freely. The Panel is built in its param frame and its planes and source are
    carried to world by it: a moved box or part keeps its Panel.
    """
    import json
    from freecad.fields.core.graph.branch_graph import branch_stack
    from freecad.fields.core.graph.modifier_access import ModifierNodeAdapter
    from freecad.fields.core.graph.primitive_access import param_transform
    from freecad.fields.core.sdf.sdf.panel import SdfPanelField
    from freecad.fields.core.sdf.sdf.transform import SdfTransformField

    try:
        graph = json.loads(getattr(sdf, "FieldGraphJson", "") or "{}")
        top = branch_stack(graph, node_id)[-1]
    except (ValueError, TypeError):
        return None
    node = next((n for n in graph.get("nodes", []) if isinstance(n, dict) and n.get("id") == top), None)
    if node is None or node.get("type") != "panel":
        return None
    adapter = ModifierNodeAdapter(sdf, top)
    field = adapter.Proxy.get_sdf_field(adapter)        # the param frame (carries={})
    if not isinstance(field, SdfPanelField):
        return None
    frame = param_transform(sdf, top)
    axis = [0.0, 0.0, 0.0]
    axis[field.axis_index] = 1.0
    local_n = FreeCAD.Vector(*axis)
    source = field.source
    if frame is not None and not frame.is_identity():
        source = SdfTransformField(source, frame.affine)
        if frame.affine.uniform_scale() is not None:
            normal = frame.rigid_placement().Rotation.multVec(local_n)
        else:       # a plane's normal maps by the inverse transpose
            n = frame.matrix(inverse=True)[:3, :3].T @ [local_n.x, local_n.y, local_n.z]
            normal = FreeCAD.Vector(*(float(v) for v in n / float((n @ n) ** 0.5)))
        origin = frame.world_point(local_n * field.offset)
    else:
        normal = local_n
        origin = local_n * field.offset
    pitch = frame.world_length(field.pitch) if frame is not None else field.pitch
    return PanelSlicePlan(sdf, node_id, source, origin, normal, field.count, pitch)


def run_slice(doc, src_obj, field, origin, normal, count, spacing, opts,
              panel_plan=None, sdf_cell=None, layout_frame=None):
    """Trace `count` planes `spacing` apart from `origin` along `normal` and add
    the curves (and any debug bodies) to `doc` under one group named after
    `src_obj`. Group membership and display tolerance are applied on the next
    event-loop turn. Returns the number of curves created.

    `layout_frame`: the sliced shape's frame (`branch_section_frame`); the nested pieces are laid
    out in it.
    """
    from freecad.fields.core.objects.fld_object import apply_display_tolerance
    from freecad.fields.core.graph.curve_access import create_curve_object

    tolerance = opts.tolerance
    total_created = 0
    debug_body = opts.debug_body
    body_thickness = opts.body_thickness
    curve_summaries = []
    pending_group_members = []

    angle_tol = opts.angle_tol
    max_pts = opts.max_pts

    slice_members = build_slice_group_members(
        field, origin, normal,
        count=count, spacing=spacing, tolerance=tolerance,
        max_control_points=max_pts, angle_tolerance_deg=angle_tol
    )

    if opts.nesting:
        from freecad.fields.core.sdf.nesting_layout import flatten_slice_members_for_nesting
        flatten_slice_members_for_nesting(
            slice_members, origin, normal, spacing=spacing,
            placement=layout_frame
        )

    has_curves = any(curves for _, curves in slice_members)
    if has_curves or debug_body:
        # One "Slice SDF" step: the group, every curve and body, and (on the next event-loop
        # turn, `_deferred_finalize`) the group membership. Nothing in between may open
        # another transaction: that commits this one early.
        doc.openTransaction("Slice SDF")
        try:
            group_name = f"{src_obj.Label}_Slice"
            group = doc.addObject("App::DocumentObjectGroup", group_name)
            group.Label = group_name

            for c_idx, plane_curves in slice_members:
                current_origin = origin + normal * (c_idx * spacing)

                # A Panel plane that traces nothing is reported
                if not plane_curves and panel_plan is not None:
                    a = current_origin.dot(normal)
                    fld_logger.warn(f"SDFSlice: Panel plane {c_idx} at {a:.3f} mm traced no contour")

                # A plane the tracer found nothing on is exactly the plane worth
                # building a debug body for, so this is not gated on `plane_curves`.
                if not plane_curves and not debug_body:
                    continue

                if debug_body:
                    try:
                        from freecad.fields.core.sdf.sdf_slice_body import (
                            create_slice_body)
                        body = create_slice_body(
                            doc, f"{src_obj.Label}_RawSlice_{c_idx}", field,
                            current_origin, normal,
                            tolerance=tolerance, thickness=body_thickness)
                        if body is not None:
                            pending_group_members.append((group, body))
                    except Exception as exc:
                        fld_logger.exception(f"SDFSlice: debug body failed: {exc}")

                for i, params in enumerate(plane_curves):
                    name = f"{src_obj.Label}_Slice_{c_idx}_{i}"
                    # Inline points on purpose: one point object per slice point would
                    # flood the tree.
                    curve_obj = create_curve_object(
                        name, points=params["Points"], h_in=params["HandleIn"],
                        h_out=params["HandleOut"], p_types=params["PointTypes"],
                        h_types=params["HandleTypes"], closed=params["Closed"])
                    pending_group_members.append((group, curve_obj))
                    total_created += 1

                    n_vector = sum(1 for ht in params["PointTypes"] if ht == 1)
                    achieved_dev = params.get("_achieved_deviation")
                    tol_met = params.get("_tolerance_met")
                    curve_summaries.append((name, len(params["Points"]), n_vector, achieved_dev, tol_met))
        except Exception:
            doc.abortTransaction()
            raise

        def _deferred_finalize(d=doc, members=pending_group_members, tol=tolerance):
            if not is_alive(d):
                fld_logger.debug("SDFSlice: the document has gone; nothing to finalize")
                return
            try:
                for grp, curve_obj in members:
                    grp.addObject(curve_obj)
                d.recompute()
                # After the recompute, not before: the bounding box the display
                # tolerance is relative to does not exist until the Shape does.
                for _grp, curve_obj in members:
                    apply_display_tolerance(curve_obj, tol)
            except Exception:
                fld_logger.exception("SDFSlice: finalizing the slice failed; the step is undone")
                d.abortTransaction()
                return
            d.commitTransaction()
        QtCore.QTimer.singleShot(0, _deferred_finalize)
    else:
        fld_logger.warn("SDFSlice: No contours found.")

    tol_str = f"{tolerance:.3f}mm"
    cell_str = f"{sdf_cell:.3f}mm" if sdf_cell is not None else "unknown"
    fld_logger.info(f"SDFSlice: {total_created} curve(s) | tolerance {tol_str} | SDF cell {cell_str}")
    for cname, n_pts, n_vec, ach_dev, tol_met in curve_summaries:
        if ach_dev is not None:
            if tol_met is False:
                fld_logger.warn(f"  {cname}: {n_pts} pts, {ach_dev:.3f} mm — tolerance {tol_str} NOT met (raise Max Points)")
            else:
                fld_logger.info(f"  {cname}: {n_pts} pts, {ach_dev:.3f} mm — tolerance {tol_str} met  corners={n_vec}  smooth={n_pts - n_vec}")
        else:
            fld_logger.info(f"  {cname}: {n_pts} pts  corners={n_vec}  smooth={n_pts - n_vec}")
    if sdf_cell is not None and sdf_cell > tolerance:
        fld_logger.warn(f"SDFSlice: SDF cell ({cell_str}) > tolerance ({tol_str}) — gradient resolution may limit curve accuracy")

    return total_created


class SdfSlicePreview:
    """Manages Coin3D visual preview for the slicing planes."""

    def __init__(self):
        self.view = FreeCADGui.activeView()
        self.root = None
        if not self.view:
            return

        self.root = coin.SoSeparator()
        self.root.setName("SDFSlice_Preview")

        # Shared geometry nodes
        self.coords = coin.SoCoordinate3()
        self.lines = coin.SoLineSet()
        self.face_coords = coin.SoCoordinate3()
        self.face_set = coin.SoFaceSet()

        self._setup_grid_geom(200, 200, 20.0)

        self.view.getSceneGraph().addChild(self.root)

    def _setup_grid_geom(self, length, width, spacing):
        points = []
        half_l = length / 2.0
        half_w = width / 2.0

        if spacing <= 0:
            spacing = 10.0

        num_line_l = int(length / spacing)
        num_line_w = int(width / spacing)

        for i in range(-num_line_w // 2, num_line_w // 2 + 1):
            y = i * spacing
            points.append((-half_l, y, 0))
            points.append((half_l, y, 0))

        for i in range(-num_line_l // 2, num_line_l // 2 + 1):
            x = i * spacing
            points.append((x, -half_w, 0))
            points.append((x, half_w, 0))

        self.coords.point.setValues(0, len(points), points)
        self.lines.numVertices.setValues(0, len(points) // 2, [2] * (len(points) // 2))

        f_points = [
            (-half_l, -half_w, 0),
            (half_l, -half_w, 0),
            (half_l, half_w, 0),
            (-half_l, half_w, 0)
        ]
        self.face_coords.point.setValues(0, 4, f_points)
        self.face_set.numVertices.setValue(4)
        fld_logger.debug("SDFSlice: Grid geometry initialized.")

    def update(self, origin, normal, count=1, spacing=10.0, max_planes=20):
        if not self.root:
            return

        self.root.removeAllChildren()

        # Calculate rotation from Z-up to normal
        z_axis = FreeCAD.Vector(0, 0, 1)
        if (normal + z_axis).Length < 1e-6:
            rot = FreeCAD.Rotation(FreeCAD.Vector(1, 0, 0), 180)
        else:
            rot = FreeCAD.Rotation(z_axis, normal)
        q = rot.Q

        display_count = min(count, max(1, int(max_planes)))

        for i in range(display_count):
            current_origin = origin + normal * (i * spacing)

            p_sep = coin.SoSeparator()
            trans = coin.SoTransform()
            trans.translation.setValue(current_origin.x, current_origin.y, current_origin.z)
            trans.rotation.setValue(q[0], q[1], q[2], q[3])
            p_sep.addChild(trans)

            mat = coin.SoMaterial()
            mat.diffuseColor.setValue(1.0, 0.0, 0.0)  # Red
            # Fade out subsequent slices
            alpha = 0.4 * (1.0 - (i / display_count) * 0.6) if display_count > 1 else 0.4
            mat.transparency.setValue(1.0 - alpha)
            p_sep.addChild(mat)

            # Add shared geometry
            p_sep.addChild(self.coords)
            p_sep.addChild(self.lines)
            p_sep.addChild(self.face_coords)
            p_sep.addChild(self.face_set)

            self.root.addChild(p_sep)

        if self.view:
            self.view.redraw()

    def cleanup(self):
        if self.view and self.root:
            self.view.getSceneGraph().removeChild(self.root)
            self.root = None
            self.view.redraw()
            fld_logger.debug("SDFSlice: Preview cleaned up.")


class SdfSliceTaskPanel:
    """Task panel for adjusting the slicing plane."""

    def __init__(self, tool):
        self.tool = tool
        self.obj = tool.obj
        self.field = tool.field
        self.resolution = tool.resolution

        self.form = QtWidgets.QWidget()
        self.setup_ui()
        if tool.panel_plan is not None:
            self._lock_to_panel()
        # Removed premature preview update to avoid None panel reference
        # self.update_preview()

    def _lock_to_panel(self):
        """The Panel owns the planes: show them, don't let them be edited here.
        Tolerance, Max Points, Angle Tol, Preview, nesting and debug stay live."""
        self.array_group.setChecked(True)
        for w in (self.offset_spin, self.btn_x, self.btn_y, self.btn_z, self.array_group):
            w.setEnabled(False)
        note = QtWidgets.QLabel(
            f"Slicing the planes of Panel {self.tool.panel_plan.node_id}. "
            f"Edit the Panel to change them.")
        note.setWordWrap(True)
        self.form.layout().insertWidget(0, note)

    def setup_ui(self):
        layout = QtWidgets.QVBoxLayout(self.form)
        form_layout = QtWidgets.QFormLayout()

        # Offset slider/spinbox combined with axis alignment buttons
        offset_layout = QtWidgets.QHBoxLayout()
        self.offset_spin = make_double_spinbox(0.0, -1000, 1000, suffix=" mm")
        offset_layout.addWidget(self.offset_spin)

        self.btn_x = QtWidgets.QPushButton("X")
        self.btn_y = QtWidgets.QPushButton("Y")
        self.btn_z = QtWidgets.QPushButton("Z")
        self.btn_x.setFixedWidth(28)
        self.btn_y.setFixedWidth(28)
        self.btn_z.setFixedWidth(28)
        self.btn_x.setToolTip(
            rich_tooltip(
                "SdfSliceTaskPanel",
                QT_TRANSLATE_NOOP("SdfSliceTaskPanel", "Points the slice plane's normal along X."),
            )
        )
        self.btn_y.setToolTip(
            rich_tooltip(
                "SdfSliceTaskPanel",
                QT_TRANSLATE_NOOP("SdfSliceTaskPanel", "Points the slice plane's normal along Y."),
            )
        )
        self.btn_z.setToolTip(
            rich_tooltip(
                "SdfSliceTaskPanel",
                QT_TRANSLATE_NOOP("SdfSliceTaskPanel", "Points the slice plane's normal along Z."),
            )
        )
        self.btn_x.clicked.connect(lambda: self.set_axis(FreeCAD.Vector(1, 0, 0)))
        self.btn_y.clicked.connect(lambda: self.set_axis(FreeCAD.Vector(0, 1, 0)))
        self.btn_z.clicked.connect(lambda: self.set_axis(FreeCAD.Vector(0, 0, 1)))
        offset_layout.addWidget(self.btn_x)
        offset_layout.addWidget(self.btn_y)
        offset_layout.addWidget(self.btn_z)
        form_layout.addRow("Offset:", offset_layout)

        # Base tolerance: absolute accuracy target, scaled internally by shape size.
        # Seeded from the global Model Tolerance (Fields Settings), overridable per run.
        from freecad.fields.core.fld_settings import get_model_tolerance
        self.tolerance_spin = make_double_spinbox(
            get_model_tolerance(), 0.001, 10.0, decimals=3, suffix=" mm")
        form_layout.addRow("Tolerance:", self.tolerance_spin)

        self.max_pts_spin = make_int_spinbox(200, 4, 1000)
        form_layout.addRow("Max Points:", self.max_pts_spin)

        self.angle_tol_spin = make_double_spinbox(5.0, 0.0, 45.0, decimals=1, suffix="°")
        form_layout.addRow("Angle Tol:", self.angle_tol_spin)

        from freecad.fields.core.fld_settings import get_slice_preview_planes
        self.preview_spin = make_int_spinbox(
            get_slice_preview_planes(), 1, _MAX_ARRAY_SLICES, suffix=" planes")
        self.preview_spin.setToolTip(
            rich_tooltip(
                "SdfSliceTaskPanel",
                QT_TRANSLATE_NOOP(
                    "SdfSliceTaskPanel",
                    "Most slice planes the preview draws. Slice Now traces every plane whatever this is set to.\n<b>Default:</b> 20 planes.",
                ),
            )
        )
        form_layout.addRow("Preview:", self.preview_spin)
        self.preview_spin.valueChanged.connect(self._preview_cap_changed)

        self.offset_spin.valueChanged.connect(self.update_preview)

        layout.addLayout(form_layout)

        # Array group (collapsible via checkbox)
        self.array_group = QtWidgets.QGroupBox("Array")
        self.array_group.setCheckable(True)
        self.array_group.setChecked(False)
        array_layout = QtWidgets.QFormLayout()

        # Two ways to say the same thing, and which one is natural depends
        # entirely on the job: laying out inspection sections is "give me eight
        # of them across this much", and generating machining layers is "every
        # 0.05 mm, all the way through". Whichever is chosen, the other value is
        # derived and shown rather than hidden, so the two never disagree.
        self.array_mode = QtWidgets.QComboBox()
        self.array_mode.addItems(["Count over length", "Spacing over length"])
        array_layout.addRow("Space by:", self.array_mode)

        self.count_spin = make_int_spinbox(5, 2, _MAX_ARRAY_SLICES)
        array_layout.addRow("Count:", self.count_spin)

        self.spacing_spin = make_double_spinbox(1.0, 0.001, 500, decimals=3, suffix=" mm")
        array_layout.addRow("Spacing:", self.spacing_spin)

        self.length_spin = make_double_spinbox(50.0, 0.001, 10000.0, decimals=3, suffix=" mm")
        self.length_spin.setToolTip(
            rich_tooltip(
                "SdfSliceTaskPanel",
                QT_TRANSLATE_NOOP(
                    "SdfSliceTaskPanel",
                    "Distance the array runs from the slice plane, along the normal, in mm.\n<b>Default:</b> 50.0 mm.",
                ),
            )
        )
        array_layout.addRow("Length:", self.length_spin)

        self.span_shape_chk = make_checkbox(
            "Whole shape",
            checked=True,
            tooltip=rich_tooltip(
                "SdfSliceTaskPanel",
                QT_TRANSLATE_NOOP(
                    "SdfSliceTaskPanel",
                    "Sets the length to reach the far side of the bounding box, covering the rest of the shape.",
                ),
            ),
        )
        array_layout.addRow("", self.span_shape_chk)

        self.array_summary = QtWidgets.QLabel("")
        self.array_summary.setWordWrap(True)
        array_layout.addRow("", self.array_summary)

        self.array_group.setLayout(array_layout)
        layout.addWidget(self.array_group)

        self.nesting_chk = make_checkbox(
            "Flatten for Nesting",
            checked=False,
            tooltip=rich_tooltip(
                "SdfSliceTaskPanel",
                QT_TRANSLATE_NOOP(
                    "SdfSliceTaskPanel",
                    "Lays every traced contour flat in the XY plane and arranges them side by side for the Nesting workbench.",
                ),
            ),
        )
        layout.addWidget(self.nesting_chk)

        self.array_group.toggled.connect(self.update_preview)
        self.array_mode.currentIndexChanged.connect(self.update_preview)
        self.count_spin.valueChanged.connect(self.update_preview)
        self.spacing_spin.valueChanged.connect(self.update_preview)
        self.length_spin.valueChanged.connect(self.update_preview)
        self.span_shape_chk.toggled.connect(self.update_preview)
        self._sync_array_fields()

        # Debug section, collapsed by default; its first row switches the debug tools on
        self.debug_section = CollapsibleSection("Debug", expanded=False, key="section.debug")
        debug_layout = self.debug_section.content_layout
        self.debug_group = make_checkbox(
            "Enable debug tools",
            checked=False,
            tooltip=rich_tooltip(
                "SdfSliceTaskPanel",
                QT_TRANSLATE_NOOP(
                    "SdfSliceTaskPanel",
                    "Turns on the debug options below for the next Slice Now.\n<b>Default:</b> off.",
                ),
            ),
        )
        debug_layout.addRow(self.debug_group)

        # A B-Rep body straight off the field's zero set, with no curve fitting
        # in the path -- so a wrong slice can be blamed on the extraction or on
        # the fit, instead of on both at once.
        self.debug_body_chk = make_checkbox(
            "Debug Slice Body",
            checked=False,
            tooltip=rich_tooltip(
                "SdfSliceTaskPanel",
                QT_TRANSLATE_NOOP(
                    "SdfSliceTaskPanel",
                    "Adds a Part solid built directly from the SDF on this plane without curve fitting, for comparison against the fitted curves.",
                ),
            ),
        )
        debug_layout.addRow(self.debug_body_chk)

        self.body_thick_spin = make_double_spinbox(0.1, 0.0, 10.0, decimals=3, suffix=" mm")
        self.body_thick_spin.setToolTip(
            rich_tooltip(
                "SdfSliceTaskPanel",
                QT_TRANSLATE_NOOP(
                    "SdfSliceTaskPanel",
                    "Slab thickness for the debug body, in mm.\n0 gives flat faces; above 0 sweeps the layer silhouette.\n<b>Default:</b> 0.1 mm.",
                ),
            )
        )
        debug_layout.addRow("Body Thickness:", self.body_thick_spin)

        layout.addWidget(self.debug_section)

        self.debug_body_chk.toggled.connect(self._sync_debug_fields)
        self.debug_group.toggled.connect(self._sync_debug_fields)
        self._sync_debug_fields()

        # Slice button
        self.btn_slice = QtWidgets.QPushButton("Slice Now")
        self.btn_slice.clicked.connect(self.do_slice)
        layout.addWidget(self.btn_slice)

        layout.addStretch()

        for key, widget in (
                ("offset", self.offset_spin), ("axis.x", self.btn_x), ("axis.y", self.btn_y),
                ("axis.z", self.btn_z), ("tolerance", self.tolerance_spin),
                ("max_points", self.max_pts_spin), ("angle_tol", self.angle_tol_spin),
                ("preview_planes", self.preview_spin), ("array.mode", self.array_mode),
                ("array.count", self.count_spin), ("array.spacing", self.spacing_spin),
                ("array.length", self.length_spin), ("array.whole_shape", self.span_shape_chk),
                ("flatten_for_nesting", self.nesting_chk),
                ("debug.enable", self.debug_group),
                ("debug.slice_body", self.debug_body_chk),
                ("debug.body_thickness", self.body_thick_spin), ("slice_now", self.btn_slice)):
            set_param_key(widget, key)
        fld_logger.debug("SDFSlice: UI setup complete.")

    def _sync_debug_fields(self, *_):
        """Debug options need the debug switch; the thickness also needs the debug body."""
        on = self.debug_group.isChecked()
        self.debug_body_chk.setEnabled(on)
        self.body_thick_spin.setEnabled(on and self.debug_body_chk.isChecked())

    def _sync_array_fields(self):
        """Grey out whichever of count/spacing/length this mode derives."""
        by_count = (self.array_mode.currentIndex() == 0)
        self.count_spin.setEnabled(by_count)
        self.spacing_spin.setEnabled(not by_count)
        self.length_spin.setEnabled(not self.span_shape_chk.isChecked())

    def _preview_cap_changed(self, value):
        """Remember the cap for the next Slice, then redraw with it."""
        from freecad.fields.core.fld_settings import set_slice_preview_planes
        set_slice_preview_planes(value)
        self.update_preview()

    def _span_to_far_side(self, origin):
        """Distance from `origin` to the far face of the shape's bounding box.

        Along the slice normal, so an array of this length starting at the plane
        reaches everything in front of it and stops. Falls back to the whole
        bounding-box diagonal when the plane is already past the shape or the
        field cannot say how big it is -- a length that is too long only costs
        empty planes, and those are skipped.
        """
        try:
            bb_min, bb_max = self.field.bounding_box()
        except Exception as e:
            fld_logger.debug(f"SDFSlice: no bounding box for array span: {e}")
            return None
        n = self.tool.base_normal
        corners = [FreeCAD.Vector(x, y, z)
                   for x in (bb_min.x, bb_max.x)
                   for y in (bb_min.y, bb_max.y)
                   for z in (bb_min.z, bb_max.z)]
        base = origin.dot(n)
        reach = max(c.dot(n) for c in corners) - base
        if reach > 1e-6:
            return reach
        return (bb_max - bb_min).Length or None

    def array_layout(self, origin):
        """(count, spacing, note) for the current settings.

        The single place either half of this panel is allowed to work it out.
        `update_preview` and `do_slice` used to read the widgets separately, which
        is one copy of the arithmetic too many the moment there is arithmetic.
        """
        if not self.array_group.isChecked():
            return 1, 0.0, ""

        length = self.length_spin.value()
        note_len = ""
        if self.span_shape_chk.isChecked():
            reach = self._span_to_far_side(origin)
            if reach:
                length = reach
                note_len = " (whole shape)"

        count, spacing, note = resolve_array(
            length, self.array_mode.currentIndex() == 0,
            self.count_spin.value(), self.spacing_spin.value())

        summary = (f"{count} slices, {spacing:.3f} mm apart, over "
                   f"{spacing * (count - 1):.3f} mm{note_len}.")
        self.array_summary.setText(summary + (("  " + note) if note else ""))
        return count, spacing, note

    def slice_frame(self):
        """(field, origin, normal, count, spacing, note) for the next slice, or None.

        The single place the preview and Slice Now get their planes. On a Panel they
        are the Panel's (re-read each call); otherwise the plane controls'. None when
        the tool opened on a Panel that no longer gives planes.
        """
        if self.tool.panel_plan is not None:
            plan = self.tool.current_panel_plan()
            if plan is None:
                return None
            self.array_summary.setText(
                f"{plan.count} slices, {plan.pitch:.3f} mm apart, from Panel {plan.node_id}.")
            return plan.source, plan.origin, plan.normal, plan.count, plan.pitch, ""
        origin = self.tool.base_origin + self.tool.base_normal * self.offset_spin.value()
        count, spacing, note = self.array_layout(origin)
        return self.field, origin, self.tool.base_normal, count, spacing, note

    def set_axis(self, normal):
        self.tool.base_normal = normal
        self.tool._reset_local_axes()
        self.offset_spin.blockSignals(True)
        self.offset_spin.setValue(0.0)
        self.offset_spin.blockSignals(False)
        self.update_preview()

    def update_preview(self):
        try:
            self._sync_array_fields()
            self.tool.update_preview()
        except Exception as e:
            fld_logger.debug(f"SDFSlice: Preview update failed: {e}")

    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Close

    def reject(self):
        self.tool.cancel()
        return True

    def accept(self):
        self.tool._dialog_open = False
        self.tool.finish()
        return True

    def slice_options(self):
        """The task panel's slice settings as a SliceOptions."""
        debug = self.debug_group.isChecked()
        return SliceOptions(
            tolerance=self.tolerance_spin.value(),
            angle_tol=self.angle_tol_spin.value(),
            max_pts=self.max_pts_spin.value(),
            nesting=self.nesting_chk.isChecked(),
            debug_body=debug and self.debug_body_chk.isChecked(),
            body_thickness=self.body_thick_spin.value(),
        )

    def do_slice(self):
        try:
            fld_logger.debug("SDFSlice: Starting slice operation.")
            frame = self.slice_frame()
            if frame is None:
                return
            field, origin, normal, count, spacing, array_note = frame
            if array_note:
                fld_logger.warn(f"SDFSlice: {array_note}")
            run_slice(FreeCAD.activeDocument(), self.obj, field, origin, normal,
                      count, spacing, self.slice_options(),
                      panel_plan=self.tool.panel_plan,
                      sdf_cell=self.tool.resolution,
                      layout_frame=self.tool.layout_frame)
        except Exception as e:
            fld_logger.exception(f"SDFSlice: Error: {e}")


class SliceGizmoTarget:
    """The universal gizmo's `GizmoTarget` for the slicer: the slice plane. Arrows and
    plane squares move it, the part along the normal going to the Offset spin box; rings
    turn it about the gizmo's centre. Every apply is a total from the snapshot. It changes
    no document object, so its transaction records nothing (FldGizmoHost closes it)."""

    HANDLES = handle_set(move="xyz", planes=("xy", "xz", "yz"), rotate="xyz", free_move=True)   # no scale

    def __init__(self, tool):
        self.tool = tool

    def gizmo_frame(self):
        t = self.tool
        o = t.base_origin + t.base_normal * t.panel.offset_spin.value()
        axes = {"x": FreeCAD.Vector(t.local_x), "y": FreeCAD.Vector(t.local_y),
                "z": FreeCAD.Vector(t.base_normal)}
        return GizmoFrame(FreeCAD.Vector(o), axes, FreeCAD.Vector(o))

    def gizmo_handles(self):
        return self.HANDLES

    def gizmo_snapshot(self):
        t = self.tool
        return {"origin": FreeCAD.Vector(t.base_origin), "normal": FreeCAD.Vector(t.base_normal),
                "x": FreeCAD.Vector(t.local_x), "y": FreeCAD.Vector(t.local_y),
                "offset": t.panel.offset_spin.value()}

    def gizmo_apply(self, snap, delta):
        t = self.tool
        n0, off0 = snap["normal"], snap["offset"]
        if delta.handle.kind is Kind.ROTATE:
            rot = delta_rotation(delta)
            pivot = snap["origin"] + n0 * off0
            t.base_normal, t.local_x, t.local_y = (
                self._unit(rot.multVec(snap[k])) for k in ("normal", "x", "y"))
            t.base_origin = pivot - t.base_normal * off0
            self._set_offset(off0)
        else:
            tr = delta.translation
            dz = tr.dot(n0)
            t.base_origin = snap["origin"] + (tr - n0 * dz)
            self._set_offset(off0 + dz)
        t.update_preview()

    def gizmo_restore(self, snap):
        t = self.tool
        t.base_origin = FreeCAD.Vector(snap["origin"])
        t.base_normal = FreeCAD.Vector(snap["normal"])
        t.local_x, t.local_y = FreeCAD.Vector(snap["x"]), FreeCAD.Vector(snap["y"])
        self._set_offset(snap["offset"])
        t.update_preview()

    def gizmo_commit(self):
        self.tool.update_preview()

    def gizmo_snap_points(self):
        return []

    @staticmethod
    def _unit(v):
        v.normalize()
        return v

    def _set_offset(self, value):
        spin = self.tool.panel.offset_spin
        spin.blockSignals(True)
        spin.setValue(value)
        spin.blockSignals(False)


class SdfSliceTool(GizmoDriverMixin, FldSdfToolBase, DragTimerMixin):
    """Interactive tool for slicing an SDF field with a transform gizmo."""

    def get_command_id(self):
        return "Fields_SDFSlice"

    def __init__(self):
        super().__init__()
        self.obj = None
        self.field = None
        self.panel_plan = None
        self.layout_frame = None
        self.base_origin = None
        self.base_normal = None
        self.resolution = 0.1

        self.points_root = coin.SoSeparator()
        if self.view and self.view.getSceneGraph():
            self.view.getSceneGraph().addChild(self.points_root)

    def _get_sdf_obj(self):
        return self.obj

    def _reset_local_axes(self):
        """local_x/local_y: global X/Y turned by the rotation taking +Z to base_normal, so
        (local_x, local_y, base_normal) is orthonormal and right-handed."""
        z_axis = FreeCAD.Vector(0, 0, 1)
        if (self.base_normal + z_axis).Length < 1e-6:
            rot = FreeCAD.Rotation(FreeCAD.Vector(1, 0, 0), 180)
        else:
            rot = FreeCAD.Rotation(z_axis, self.base_normal)
        self.local_x = rot.multVec(FreeCAD.Vector(1, 0, 0))
        self.local_y = rot.multVec(FreeCAD.Vector(0, 1, 0))

    def _make_gizmo_target(self):
        return SliceGizmoTarget(self) if self.base_normal is not None and self.panel_plan is None else None

    def current_panel_plan(self):
        """The Panel's plan, re-read so an edit to the Panel since opening is followed.
        None when the tool did not open on a Panel, or when the Panel no longer gives
        one (deleted, bypassed, buried under another modifier) -- warned, since the
        locked controls would otherwise slice something the panel does not show."""
        if self.panel_plan is None:
            return None
        plan = panel_slice_plan(self.panel_plan.sdf, self.panel_plan.node_id)
        if plan is None:
            fld_logger.warn("SDFSlice: the Panel no longer gives planes; close and reopen Slice")
        return plan

    def start_slicing(self, obj, field, origin, normal, panel_plan=None, layout_frame=None):
        self.obj = obj
        self.field = field
        self.panel_plan = panel_plan
        self.layout_frame = layout_frame
        self.base_origin = origin
        self.base_normal = normal
        self._is_editing = True

        self._reset_local_axes()

        from freecad.fields.core.fld_settings import get_ray_march_cell_size
        self.resolution = get_ray_march_cell_size()

        self.preview = SdfSlicePreview()

        self.panel = SdfSliceTaskPanel(self)
        gui_doc = FreeCADGui.getDocument(self.doc.Name)
        if not show_task_panel(self.panel, gui_doc):
            self.panel = None
            self.terminate()
            return
        self._dialog_open = True

        self._init_gizmo()
        self.update_preview()

    def update_preview(self):
        if getattr(self, "_terminated", False):
            return
        # Guard against missing panel (e.g., during early UI init)
        if not hasattr(self, "panel") or self.panel is None:
            return
        try:
            frame = self.panel.slice_frame()
            if frame is None:
                return
            _f, origin, normal, count, spacing, _n = frame

            self.preview.update(origin, normal, count, spacing, max_planes=self.panel.preview_spin.value())

            self._update_gizmo()
        except Exception as e:
            fld_logger.debug(f"SDFSlice: Preview/Gizmo update failed: {e}")

    def finish(self):
        self._dispose_gizmo(commit=True)
        self._is_editing = False
        self.terminate()

    def _do_terminate(self):
        try:
            self._dispose_gizmo()
            if self.points_root and self.view and self.view.getSceneGraph():
                self.view.getSceneGraph().removeChild(self.points_root)
            if hasattr(self, "preview") and self.preview:
                try:
                    self.preview.cleanup()
                except Exception as e:
                    fld_logger.debug(f"_do_terminate: preview.cleanup failed: {e}")
                self.preview = None
        except Exception as e:
            fld_logger.debug(f"SdfSliceTool._do_terminate exception: {e}")
        super()._do_terminate()

