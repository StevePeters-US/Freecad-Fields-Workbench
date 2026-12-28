# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/creators/extrusion_creator.py

Interactive SDF curve-extrusion primitive creator tools:
_BaseExtrudeCreator and CurveExtrude3DCreator (Pipe).
"""
import FreeCAD
import FreeCADGui
from freecad.fields.core import fld_logger
from freecad.fields.core.objects.fld_point import FldPoint
from freecad.fields.core.objects.fld_line import FldLineSet
from freecad.fields.core.sdf.sdf_extrusion import SdfExtrusionField
from freecad.fields.core.sdf.sdf_field import placement_matrix
from freecad.fields.tools.fld_base import ToolState
from freecad.fields.tools.primitive_creator_base import (
    PrimitiveCreatorBase, StageEntry, MIN_PRIMITIVE_DIM_TYPED_MM
)
from freecad.fields.tools.extrude_gizmo import ExtrudeGizmo
from freecad.fields.tools.primitive_gizmo import PrimitiveGizmoTarget
import math


def extrude_rings_from_segments_3d(segs_3d, offset):
    """Base and top gizmo rings for a 3D curve swept by `offset`.

    Returns (base_ring, base_handles, top_ring, top_handles) as FreeCAD.Vectors, with
    the handles in the [near i, near i+1] per-edge order `bezier_ring_samples` expects.
    Everything stays in world space and keeps its z, which is the whole point: the
    projected 2D segments the prism walls are built from have had their z dropped, so
    drawing those flattens a 3D curve onto its own best-fit plane.
    """
    base_ring = [FreeCAD.Vector(*seg[0]) for seg in segs_3d]
    base_handles = [FreeCAD.Vector(*p) for seg in segs_3d for p in (seg[1], seg[2])]
    return (base_ring, base_handles,
            [p + offset for p in base_ring], [p + offset for p in base_handles])


from freecad.fields.core.graph.extrude_access import (
    node_extrude, node_extrude_mode, node_extrude_params, node_extrude_curve,
    graph_with_extrude, write_node_extrude, add_extrude_to_part,
)


class ExtrudeGizmoTarget(PrimitiveGizmoTarget):
    """An extrude stands where its curve does, and its node keeps no placement or scale: the only
    handle offered is one its parameters can take. None here, so no gizmo is drawn."""

    _OFFERED = frozenset()

    def live(self):
        return bool(self._OFFERED) and super().live()

    def offered(self):
        return self._OFFERED


class _BaseExtrudeCreator(PrimitiveCreatorBase):
    """Shared base for extrusion creators: one-shot finish, node hooks."""

    GIZMO_TARGET = ExtrudeGizmoTarget
    CREATION_STEPS = [ToolState.DRAG_Z]
    SUPPORTS_ORIGIN_EDIT = False
    EXTRUDE_MODE = None

    def finish(self):
        if getattr(self, "_terminated", False):
            return
        if getattr(self, "_is_editing", False):
            super().finish()
            self.terminate()
        elif self.is_in_progress():
            self._finalize_object(self._primitive_name(), terminate=True)
        else:
            self.terminate()

    def _get_final_points(self):
        return ()

    def _edits_node(self, sdf, nid) -> bool:
        return node_extrude_mode(sdf, nid) == self.EXTRUDE_MODE

    def _add_node(self, doc, points, placement):
        mode, source, p = self._extrude_params()
        return add_extrude_to_part(doc, mode, source, p)

    def _node_preview_graph(self):
        return graph_with_extrude(self._sdf, self._node_id, **self._extrude_params()[2])[1]

    def _write_node_edit(self) -> bool:
        return write_node_extrude(self._sdf, self._node_id, **self._extrude_params()[2])

    def _write_node_snapshot(self, props):
        if node_extrude(self._sdf, self._node_id) is not None:
            write_node_extrude(self._sdf, self._node_id, **props["ExtrudeParams"])

    def _edited_node_exists(self) -> bool:
        return node_extrude(self._sdf, self._node_id) is not None

    def _load_edit_state(self):
        curve = node_extrude_curve(self._sdf, self._node_id)
        if curve is None:
            fld_logger.warn(f"{type(self).__name__}.edit_node: curve is gone for {self._node_id}; terminating.")
            self._curve_obj = None
            self.points = []
            return
        self._curve_obj = curve
        self.points = []
        self._load_extrude_state(node_extrude_params(self._sdf, self._node_id))

    def _snapshot_original(self):
        self._original_props = {
            "Points": [],
            "Placement": None,
            "SdfField": None,
            "OriginMode": None,
            "ExtrudeParams": node_extrude_params(self._sdf, self._node_id),
        }

    def _load_extrude_state(self, params):
        pass

    def edit_node(self, sdf, node_id):
        if node_extrude_curve(sdf, node_id) is None:
            fld_logger.warn(f"{node_id}: its curve is not an object. If it is a Bezier Curve in the graph, "
                            "right-click that card and choose Edit in 3D View first.")
            self.terminate()
            return
        super().edit_node(sdf, node_id)


class CurveExtrude3DCreator(_BaseExtrudeCreator):
    """
    Creates a round tube/pipe swept along a selected 3D curve path.
    Works with open and closed curves of any 3D shape.
    The user drags to set the tube radius.
    """

    CREATION_STEPS = [ToolState.DRAG_Z]

    # Geometry is anchored to the linked source object — the panel must not move it.
    EXTRUDE_MODE = "pipe"

    def _load_extrude_state(self, params):
        self._radius = float(params.get("radius", 3.0))
        if self._curve_obj is not None:
            from freecad.fields.core.graph.curve_access import curve_spline
            spline = curve_spline(self._curve_obj)
            self._segs_3d = list(spline.segments)
            from freecad.fields.core.sdf.curve_sampler import spline_control_points
            world_pts = spline_control_points(spline)
            if world_pts:
                cx = sum(pt.x for pt in world_pts) / len(world_pts)
                cy = sum(pt.y for pt in world_pts) / len(world_pts)
                cz = sum(pt.z for pt in world_pts) / len(world_pts)
                centroid = FreeCAD.Vector(cx, cy, cz)
            else:
                centroid = FreeCAD.Vector(0, 0, 0)
            self.working_plane = FreeCAD.Placement(centroid, FreeCAD.Rotation())
            self._working_plane_is_fallback = False
            self._anchor_pt = centroid
            self._cached_pipe = None

    def _after_edit_loaded(self):
        self._update_pipe_handles()

    def _arrange_loaded_points(self):
        self._update_pipe_handles()

    def get_command_id(self):
        return "Fields_CurvePipe"

    def get_sdf_type(self):
        return "curve_pipe"

    def __init__(self):
        super().__init__()
        self._curve_obj   = None
        self._radius      = 3.0
        self._segs_3d     = None   # list of (p0,p1,p2,p3), each pi = (x,y,z) world
        self._cached_pipe = None   # SdfPipeField — kept stable to avoid recompile

        # Visuals
        self._path_wire     = None  # FldLineSet: sampled curve path
        self._ctrl_fld_pts   = []    # FldPoint spheres at control points
        self._radius_circle = None  # FldLineSet: cross-section circle at path start

        import FreeCADGui
        from freecad.fields.core.graph.curve_access import is_curve_source
        for obj in FreeCADGui.Selection.getSelection():
            if is_curve_source(obj):
                self._curve_obj = obj
                break

        if self._curve_obj is not None:
            from freecad.fields.core.graph.curve_access import curve_spline
            spline = curve_spline(self._curve_obj)
            self._segs_3d = list(spline.segments)

            # Working plane: horizontal at the centroid of all control points
            from freecad.fields.core.sdf.curve_sampler import spline_control_points
            world_pts = spline_control_points(spline)
            if world_pts:
                cx = sum(p.x for p in world_pts) / len(world_pts)
                cy = sum(p.y for p in world_pts) / len(world_pts)
                cz = sum(p.z for p in world_pts) / len(world_pts)
                centroid = FreeCAD.Vector(cx, cy, cz)
            else:
                centroid = FreeCAD.Vector(0, 0, 0)
            self.working_plane              = FreeCAD.Placement(centroid, FreeCAD.Rotation())
            self._working_plane_is_fallback = False
            self._anchor_pt                 = centroid
            self._update_pipe_handles()

    def _detect_selected_workplane(self):
        pass

    def _clamp_radius(self, r):
        return max(0.1, r)

    def _on_stage_accept(self, state, pos):
        if state == ToolState.DRAG_Z and pos and self._anchor_pt:
            self._radius = self._clamp_radius((pos - self._anchor_pt).Length)
            if self._cached_pipe is not None:
                self._cached_pipe.radius = self._radius
            self._update_pipe_handles()

    def _on_stage_preview(self, state, pos):
        if state == ToolState.DRAG_Z and pos and self._anchor_pt:
            self._radius = self._clamp_radius((pos - self._anchor_pt).Length)
            if self._cached_pipe is not None:
                self._cached_pipe.radius = self._radius
            self._update_pipe_handles()

    def _stage_entry(self, state):
        if state == ToolState.DRAG_Z and self._anchor_pt is not None:
            return StageEntry("Radius", "mm", [self._radius], [1])
        return None

    def _stage_point_for(self, state, values):
        if state == ToolState.DRAG_Z:
            return self._normal_stage_point(values[0])
        raise NotImplementedError

    @staticmethod
    def _sample_seg_3d_world(p0, p1, p2, p3, n=12):
        """Sample n evenly-spaced points on a 3D cubic Bezier (excludes t=1)."""
        pts = []
        for i in range(n):
            t = i / n
            s = 1.0 - t
            x = s**3*p0[0] + 3*s**2*t*p1[0] + 3*s*t**2*p2[0] + t**3*p3[0]
            y = s**3*p0[1] + 3*s**2*t*p1[1] + 3*s*t**2*p2[1] + t**3*p3[1]
            z = s**3*p0[2] + 3*s**2*t*p1[2] + 3*s*t**2*p2[2] + t**3*p3[2]
            pts.append(FreeCAD.Vector(x, y, z))
        return pts

    @staticmethod
    def _circle_pts(center, tangent, radius, n=24):
        """Sample a circle of `radius` at `center` in the plane perpendicular to `tangent`."""
        n_vec = FreeCAD.Vector(tangent).normalize() if tangent.Length > 1e-6 else FreeCAD.Vector(0, 0, 1)
        if abs(n_vec.z) < 0.9:
            u = FreeCAD.Vector(0, 0, 1).cross(n_vec)
        else:
            u = FreeCAD.Vector(1, 0, 0).cross(n_vec)
        if u.Length < 1e-6:
            u = FreeCAD.Vector(1, 0, 0)
        u.normalize()
        v = n_vec.cross(u)
        pts = []
        for i in range(n + 1):
            a = 2.0 * math.pi * i / n
            pts.append(center + u * (radius * math.cos(a)) + v * (radius * math.sin(a)))
        return pts

    def _update_pipe_handles(self):
        if not self._segs_3d:
            return
        r = self._compute_handle_radius()

        # Control points (one per segment start)
        ctrl_world = [FreeCAD.Vector(*seg[0]) for seg in self._segs_3d]
        from freecad.fields.core.graph.curve_access import source_loops
        is_closed = source_loops(self._curve_obj)[1]
        if not is_closed:
            ctrl_world.append(FreeCAD.Vector(*self._segs_3d[-1][3]))

        while len(self._ctrl_fld_pts) < len(ctrl_world):
            ctrl_pt = FldPoint(ctrl_world[len(self._ctrl_fld_pts)])
            ctrl_pt.draw_point(self.points_root, r, color=(0.3, 0.8, 1.0))
            self._ctrl_fld_pts.append(ctrl_pt)
        for i, pt in enumerate(ctrl_world):
            self._ctrl_fld_pts[i].position = pt
            self._ctrl_fld_pts[i].update_draw(radius=r)

        # Path wire
        wire_pts = []
        for seg in self._segs_3d:
            wire_pts.extend(self._sample_seg_3d_world(*seg))
        if is_closed and wire_pts:
            wire_pts.append(wire_pts[0])

        if self._path_wire is None:
            self._path_wire = FldLineSet(self.points_root, color=(0.3, 0.8, 1.0), width=2.0)
        self._path_wire.update_lines(wire_pts)

        # Radius circle at the start of the first segment, perpendicular to its tangent
        p0 = FreeCAD.Vector(*self._segs_3d[0][0])
        p1 = FreeCAD.Vector(*self._segs_3d[0][1])
        tangent = p1 - p0
        circle = self._circle_pts(p0, tangent, self._radius)
        if self._radius_circle is None:
            self._radius_circle = FldLineSet(self.points_root, color=(0.3, 0.8, 1.0), width=1.5)
        self._radius_circle.update_lines(circle)

    def _pipe_field(self):
        if not self._segs_3d:
            return None
        from freecad.fields.core.sdf.sdf_pipe import SdfPipeField
        if self._cached_pipe is None:
            self._cached_pipe = SdfPipeField(self._segs_3d, self._radius)
        else:
            self._cached_pipe.radius = self._radius
        return self._cached_pipe

    def _get_preview_field(self):      return self._pipe_field()
    def _get_edit_preview_field(self): return self._pipe_field()
    def _get_final_field(self):        return self._pipe_field()

    def _get_final_points(self):
        return ()

    def get_parameters(self):
        return {"Radius": self._radius}

    def _apply_parameters(self, params):
        self._radius = self._clamp_radius(float(params.get("Radius", 3.0)))
        if self._cached_pipe is not None:
            self._cached_pipe.radius = self._radius
        self._update_pipe_handles()
        return True

    def _primitive_name(self):
        return "CurvePipe"

    def _extrude_params(self):
        return ("pipe", self._curve_obj, {"radius": self._radius})

