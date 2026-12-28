# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import FreeCAD
import math as _math

_RING_SEGMENTS = 48   # polyline vertices per ring
# Two rings whose normalized pick scores differ by less than this are treated as a
# tie and resolved by depth instead. Fraction of the ring pick tolerance.
_RING_TIE_MARGIN = 0.25
_PLANE_TIE_MARGIN = 0.25


def _perp_pair(ax_vec):
    """Return two unit vectors perpendicular to ax_vec and to each other."""
    up = FreeCAD.Vector(0, 0, 1)
    if abs(ax_vec.dot(up)) > 0.98:
        up = FreeCAD.Vector(1, 0, 0)
    ref  = ax_vec.cross(up)
    ref.normalize()
    tang = ref.cross(ax_vec)
    tang.normalize()
    return ref, tang


class FldTransformGizmo:
    """3-axis translation gizmo: cylinder shaft + cone tip per axis, planar handles, and rotation rings.

    Axes default to global X/Y/Z. Pass an axes dict to use local space.
    """

    AXIS_COLORS = {
        'x': (1.0, 0.15, 0.15),
        'y': (0.15, 0.85, 0.15),
        'z': (0.25, 0.45, 1.0),
    }

    PLANE_NORMALS = {
        'xy': 'z',
        'xz': 'y',
        'yz': 'x',
    }

    PLANE_AXES = {
        'xy': ('x', 'y'),
        'xz': ('x', 'z'),
        'yz': ('y', 'z'),
    }

    PLANE_COLORS = {
        'xy': AXIS_COLORS['z'],  # Blue (normal to Z)
        'xz': AXIS_COLORS['y'],  # Green (normal to Y)
        'yz': AXIS_COLORS['x'],  # Red (normal to X)
    }

    def __init__(self):
        self._center = FreeCAD.Vector()
        self._rot_center = FreeCAD.Vector()
        self._axes = {
            'x': FreeCAD.Vector(1, 0, 0),
            'y': FreeCAD.Vector(0, 1, 0),
            'z': FreeCAD.Vector(0, 0, 1),
        }
        self._length = 50.0
        self._parent = None
        self._root = None
        self._shaft_xforms = {}
        self._cone_xforms = {}
        self._ring_seps   = {}   # axis → SoSeparator
        self._ring_coords = {}   # axis → SoCoordinate3
        self._axis_mats   = {}   # axis → SoMaterial
        self._ring_mats   = {}   # axis → SoMaterial
        self._plane_seps   = {}  # plane → SoSeparator
        self._plane_coords = {}  # plane → SoCoordinate3 (face)
        self._plane_line_coords = {}  # plane → SoCoordinate3 (border)
        self._plane_mats   = {}  # plane → SoMaterial (face)
        self._plane_line_mats = {}  # plane → SoMaterial (border)
        self._scale_seps  = {}   # 'scale_x'.. → SoSeparator (cube + its line)
        self._scale_xforms = {}  # name → SoTransform (cube position and frame rotation)
        self._scale_mats  = {}   # name → SoMaterial (cube)
        self._scale_line_coords = {}  # axis cube name → SoCoordinate3 (line from 1.00L)
        self._drawn_rings = None  # axes `draw` drew rings for; None until a draw, meaning all three
        self._highlight   = None
        self._box_name    = None

    # ------------------------------------------------------------------
    # Coin3D helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _axis_sb_rot(axis_vec):
        """Return SbRotation that aligns Coin3D +Y axis with axis_vec (for SoCylinder/SoCone)."""
        from pivy import coin
        y = FreeCAD.Vector(0, 1, 0)
        target = FreeCAD.Vector(axis_vec).normalize()
        dot = y.dot(target)
        if abs(dot - 1.0) < 1e-6:
            return coin.SbRotation(coin.SbVec3f(0, 1, 0), 0.0)
        if abs(dot + 1.0) < 1e-6:
            return coin.SbRotation(coin.SbVec3f(1, 0, 0), 3.14159265358979)
        rot_fc = FreeCAD.Rotation(y, target)
        q = rot_fc.Q
        return coin.SbRotation(q[0], q[1], q[2], q[3])

    def _shaft_offset(self):
        return self._length * 0.18

    def _shaft_h(self):
        return self._length * 0.62

    def _cone_h(self):
        return self._length * 0.20

    def _ring_radius(self):
        return self._length * 1.15

    def _plane_offset(self):
        return self._length * 0.20

    def _plane_size(self):
        return self._length * 0.22

    def _scale_cube_side(self, name):
        """Side of a scale cube: 0.08L for an axis cube, 0.12L for the uniform/free-move one."""
        return self._length * (0.12 if name in ('scale_xyz', 'xyz') else 0.08)

    def _scale_cube_center(self, name, center):
        """Axis cubes sit at 1.35L along their axis from `center`; the uniform/free-move cube sits on
        the pivot, like the rings, since that is what it scales about."""
        if name in ('scale_xyz', 'xyz'):
            return FreeCAD.Vector(self._rot_center)
        return center + self._axes[name[-1]] * (self._length * 1.35)

    def _frame_sb_rot(self):
        """SbRotation taking Coin's axes onto the frame's X/Y/Z, for an axis-aligned cube."""
        from pivy import coin
        rot = FreeCAD.Rotation(self._axes['x'], self._axes['y'], self._axes['z'], "ZXY")
        q = rot.Q
        return coin.SbRotation(q[0], q[1], q[2], q[3])

    def _draw_scale(self, name, center):
        from pivy import coin
        uniform = name in ('scale_xyz', 'xyz')
        color = (0.85, 0.85, 0.85) if uniform else self.AXIS_COLORS[name[-1]]
        side = self._scale_cube_side(name)
        pos = self._scale_cube_center(name, center)

        mat = coin.SoMaterial()
        mat.diffuseColor.setValue(*color)
        xf = coin.SoTransform()
        xf.translation.setValue(pos.x, pos.y, pos.z)
        xf.rotation.setValue(self._frame_sb_rot())
        cube = coin.SoCube()
        cube.width = side
        cube.height = side
        cube.depth = side

        sep = coin.SoSeparator()
        sep.addChild(mat)
        cube_sep = coin.SoSeparator()
        cube_sep.addChild(xf)
        cube_sep.addChild(cube)
        sep.addChild(cube_sep)

        if not uniform:
            start = center + self._axes[name[-1]] * self._length
            coords = coin.SoCoordinate3()
            coords.point.setValues(0, 2, [(start.x, start.y, start.z), (pos.x, pos.y, pos.z)])
            ds = coin.SoDrawStyle()
            ds.lineWidth.setValue(1.5)
            ls = coin.SoLineSet()
            ls.numVertices.setValue(2)
            sep.addChild(ds)
            sep.addChild(coords)
            sep.addChild(ls)
            self._scale_line_coords[name] = coords

        self._root.addChild(sep)
        self._scale_seps[name] = sep
        self._scale_xforms[name] = xf
        self._scale_mats[name] = mat

    def _draw_ring(self, axis, center):
        from pivy import coin
        ax_vec       = self._axes[axis]
        ref, tang    = _perp_pair(ax_vec)
        R            = self._ring_radius()
        color        = self.AXIS_COLORS[axis]
        N            = _RING_SEGMENTS

        ring_pts = []
        for i in range(N + 1):
            theta = 2.0 * _math.pi * i / N
            pt = center + ref * (_math.cos(theta) * R) + tang * (_math.sin(theta) * R)
            ring_pts.append((pt.x, pt.y, pt.z))

        coords = coin.SoCoordinate3()
        coords.point.setValues(0, len(ring_pts), ring_pts)

        ls = coin.SoLineSet()
        ls.numVertices.setValue(len(ring_pts))

        ds = coin.SoDrawStyle()
        ds.lineWidth.setValue(2.5)

        mat = coin.SoMaterial()
        mat.diffuseColor.setValue(*color)

        ring_sep = coin.SoSeparator()
        ring_sep.addChild(mat)
        ring_sep.addChild(ds)
        ring_sep.addChild(coords)
        ring_sep.addChild(ls)

        self._root.addChild(ring_sep)
        self._ring_seps[axis]   = ring_sep
        self._ring_coords[axis] = coords
        self._ring_mats[axis]   = mat

    def _draw_plane(self, plane, center):
        from pivy import coin
        color = self.PLANE_COLORS[plane]
        ax1_name, ax2_name = self.PLANE_AXES[plane]
        u_vec = self._axes[ax1_name]
        v_vec = self._axes[ax2_name]
        offset = self._plane_offset()
        size = self._plane_size()

        c0 = center + u_vec * offset + v_vec * offset
        c1 = center + u_vec * (offset + size) + v_vec * offset
        c2 = center + u_vec * (offset + size) + v_vec * (offset + size)
        c3 = center + u_vec * offset + v_vec * (offset + size)

        quad_pts = [
            (c0.x, c0.y, c0.z),
            (c1.x, c1.y, c1.z),
            (c2.x, c2.y, c2.z),
            (c3.x, c3.y, c3.z),
        ]
        line_pts = [
            (c0.x, c0.y, c0.z),
            (c1.x, c1.y, c1.z),
            (c2.x, c2.y, c2.z),
            (c3.x, c3.y, c3.z),
            (c0.x, c0.y, c0.z),
        ]

        plane_sep = coin.SoSeparator()

        # Face: semi-transparent quad
        face_sep = coin.SoSeparator()
        mat_face = coin.SoMaterial()
        mat_face.diffuseColor.setValue(*color)
        mat_face.transparency.setValue(0.5)

        hints = coin.SoShapeHints()
        hints.vertexOrdering.setValue(coin.SoShapeHints.UNKNOWN_ORDERING)
        hints.shapeType.setValue(coin.SoShapeHints.UNKNOWN_SHAPE_TYPE)

        coords_face = coin.SoCoordinate3()
        coords_face.point.setValues(0, len(quad_pts), quad_pts)
        fs = coin.SoFaceSet()
        fs.numVertices.setValue(4)

        face_sep.addChild(hints)
        face_sep.addChild(mat_face)
        face_sep.addChild(coords_face)
        face_sep.addChild(fs)
        plane_sep.addChild(face_sep)

        # Border outline: opaque line
        line_sep = coin.SoSeparator()
        mat_line = coin.SoMaterial()
        mat_line.diffuseColor.setValue(*color)
        ds = coin.SoDrawStyle()
        ds.lineWidth.setValue(1.5)
        coords_line = coin.SoCoordinate3()
        coords_line.point.setValues(0, len(line_pts), line_pts)
        ls = coin.SoLineSet()
        ls.numVertices.setValue(5)

        line_sep.addChild(mat_line)
        line_sep.addChild(ds)
        line_sep.addChild(coords_line)
        line_sep.addChild(ls)
        plane_sep.addChild(line_sep)

        self._root.addChild(plane_sep)
        self._plane_seps[plane] = plane_sep
        self._plane_coords[plane] = coords_face
        self._plane_line_coords[plane] = coords_line
        self._plane_mats[plane] = mat_face
        self._plane_line_mats[plane] = mat_line

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def draw(self, parent_sep, center, axes=None, length=None, rot_center=None, handles=()):
        """Draw the gizmo under `parent_sep`.

        Draws exactly the handles named in `handles` (`'x'`, `'plane_xy'`, `'rot_z'`,
        `'scale_x'`, `'scale_xyz'`...): the target's `gizmo_handles()`. An empty set draws
        nothing pickable.
        """
        from pivy import coin
        if self._root:
            self.undraw()
        self._parent = parent_sep
        self._root = coin.SoSeparator()
        light = coin.SoLightModel()
        light.model.setValue(coin.SoLightModel.BASE_COLOR)     # Every part unlit, in exactly its colour
        self._root.addChild(light)
        parent_sep.addChild(self._root)

        if axes is not None:
            self._axes = axes
        if length is not None:
            self._length = length
        self._center = FreeCAD.Vector(center)
        self._rot_center = FreeCAD.Vector(rot_center) if rot_center is not None else FreeCAD.Vector(center)

        names = set(handles)
        arrow_axes = tuple(a for a in ('x', 'y', 'z') if a in names)
        plane_names = tuple(p for p in ('xy', 'xz', 'yz') if f'plane_{p}' in names)
        ring_axes = tuple(a for a in ('x', 'y', 'z') if f'rot_{a}' in names)
        self._box_name = 'xyz' if 'xyz' in names else 'scale_xyz'
        box_names = (self._box_name,) if ('xyz' in names or 'scale_xyz' in names) else ()
        cube_names = tuple(n for n in ('scale_x', 'scale_y', 'scale_z') if n in names) + box_names

        if arrow_axes:
            shaft_r = self._length * 0.022
            cone_r  = self._length * 0.055
            shaft_offset = self._shaft_offset()
            shaft_h = self._shaft_h()
            cone_h  = self._cone_h()

            for axis in arrow_axes:
                color  = self.AXIS_COLORS[axis]
                ax_vec = self._axes[axis]
                sb_rot = self._axis_sb_rot(ax_vec)

                ax_sep = coin.SoSeparator()
                mat = coin.SoMaterial()
                mat.diffuseColor.setValue(*color)
                ax_sep.addChild(mat)
                self._axis_mats[axis] = mat

                # Shaft
                shaft_ctr = self._center + ax_vec * (shaft_offset + shaft_h * 0.5)
                xf_shaft = coin.SoTransform()
                xf_shaft.translation.setValue(shaft_ctr.x, shaft_ctr.y, shaft_ctr.z)
                xf_shaft.rotation.setValue(sb_rot)
                cyl = coin.SoCylinder()
                cyl.radius = shaft_r
                cyl.height = shaft_h
                shaft_sep = coin.SoSeparator()
                shaft_sep.addChild(xf_shaft)
                shaft_sep.addChild(cyl)
                ax_sep.addChild(shaft_sep)

                # Cone tip
                cone_ctr = self._center + ax_vec * (shaft_offset + shaft_h + cone_h * 0.5)
                xf_cone = coin.SoTransform()
                xf_cone.translation.setValue(cone_ctr.x, cone_ctr.y, cone_ctr.z)
                xf_cone.rotation.setValue(sb_rot)
                cone = coin.SoCone()
                cone.bottomRadius = cone_r
                cone.height = cone_h
                cone_sep = coin.SoSeparator()
                cone_sep.addChild(xf_cone)
                cone_sep.addChild(cone)
                ax_sep.addChild(cone_sep)

                self._root.addChild(ax_sep)
                self._shaft_xforms[axis] = xf_shaft
                self._cone_xforms[axis]  = xf_cone

        for plane in plane_names:
            self._draw_plane(plane, self._center)

        self._drawn_rings = ring_axes
        for axis in ring_axes:
            self._draw_ring(axis, self._rot_center)

        for name in cube_names:
            self._draw_scale(name, self._center)

    def update(self, center, axes=None, length=None, rot_center=None):
        if not self._root:
            return
        if axes is not None:
            self._axes = axes
        if length is not None:
            self._length = length
        self._center = FreeCAD.Vector(center)
        if rot_center is not None:
            self._rot_center = FreeCAD.Vector(rot_center)
        elif not hasattr(self, '_rot_center') or self._rot_center is None:
            self._rot_center = FreeCAD.Vector(center)

        shaft_offset = self._shaft_offset()
        shaft_h = self._shaft_h()
        cone_h  = self._cone_h()

        for axis in ('x', 'y', 'z'):
            ax_vec  = self._axes[axis]
            sb_rot  = self._axis_sb_rot(ax_vec)
            xf_s    = self._shaft_xforms.get(axis)
            xf_c    = self._cone_xforms.get(axis)
            if xf_s is None or xf_c is None:
                continue
            shaft_ctr = center + ax_vec * (shaft_offset + shaft_h * 0.5)
            xf_s.translation.setValue(shaft_ctr.x, shaft_ctr.y, shaft_ctr.z)
            xf_s.rotation.setValue(sb_rot)
            cone_ctr = center + ax_vec * (shaft_offset + shaft_h + cone_h * 0.5)
            xf_c.translation.setValue(cone_ctr.x, cone_ctr.y, cone_ctr.z)
            xf_c.rotation.setValue(sb_rot)

        offset = self._plane_offset()
        size   = self._plane_size()
        for plane in ('xy', 'xz', 'yz'):
            coords_f = self._plane_coords.get(plane)
            coords_l = self._plane_line_coords.get(plane)
            if coords_f is None or coords_l is None:
                continue
            ax1_name, ax2_name = self.PLANE_AXES[plane]
            u_vec = self._axes[ax1_name]
            v_vec = self._axes[ax2_name]
            c0 = center + u_vec * offset + v_vec * offset
            c1 = center + u_vec * (offset + size) + v_vec * offset
            c2 = center + u_vec * (offset + size) + v_vec * (offset + size)
            c3 = center + u_vec * offset + v_vec * (offset + size)
            quad_pts = [
                (c0.x, c0.y, c0.z),
                (c1.x, c1.y, c1.z),
                (c2.x, c2.y, c2.z),
                (c3.x, c3.y, c3.z),
            ]
            line_pts = [
                (c0.x, c0.y, c0.z),
                (c1.x, c1.y, c1.z),
                (c2.x, c2.y, c2.z),
                (c3.x, c3.y, c3.z),
                (c0.x, c0.y, c0.z),
            ]
            coords_f.point.setValues(0, len(quad_pts), quad_pts)
            coords_l.point.setValues(0, len(line_pts), line_pts)

        if self._scale_xforms:
            sb_rot = self._frame_sb_rot()
            for name, xf in self._scale_xforms.items():
                pos = self._scale_cube_center(name, center)
                xf.translation.setValue(pos.x, pos.y, pos.z)
                xf.rotation.setValue(sb_rot)
                coords = self._scale_line_coords.get(name)
                if coords is not None:
                    start = center + self._axes[name[-1]] * self._length
                    coords.point.setValues(0, 2, [(start.x, start.y, start.z), (pos.x, pos.y, pos.z)])

        for axis in ('x', 'y', 'z'):
            coords = self._ring_coords.get(axis)
            if coords is None:
                continue
            ax_vec = self._axes[axis]
            ref, tang = _perp_pair(ax_vec)
            R = self._ring_radius()
            N = _RING_SEGMENTS
            ring_pts = []
            for i in range(N + 1):
                theta = 2.0 * _math.pi * i / N
                pt = self._rot_center + ref * (_math.cos(theta) * R) + tang * (_math.sin(theta) * R)
                ring_pts.append((pt.x, pt.y, pt.z))
            coords.point.setValues(0, len(ring_pts), ring_pts)

    def undraw(self):
        if self._parent and self._root:
            try:
                self._parent.removeChild(self._root)
            except Exception as e:
                from freecad.fields.core import fld_logger
                fld_logger.debug(f"FldTransformGizmo.undraw: removeChild failed: {e}")
        self._root = None
        self._shaft_xforms.clear()
        self._cone_xforms.clear()
        self._ring_seps.clear()
        self._ring_coords.clear()
        self._axis_mats.clear()
        self._ring_mats.clear()
        self._plane_seps.clear()
        self._plane_coords.clear()
        self._plane_line_coords.clear()
        self._plane_mats.clear()
        self._plane_line_mats.clear()
        self._scale_seps.clear()
        self._scale_xforms.clear()
        self._scale_mats.clear()
        self._scale_line_coords.clear()
        self._drawn_rings = None
        self._highlight = None
        self._box_name = None
        self._parent = None

    HIGHLIGHT_COLOR = (1.0, 0.85, 0.1)   # amber

    def set_highlight(self, handle):
        """Tint one handle ('x'/'y'/'z'/'plane_xy'/…/'rot_x'/…/'scale_x'/…/'scale_xyz'/'xyz') and restore the others.

        Pass None to clear. Cheap enough to call on every mouse-move: it writes at
        most twelve SoMaterial fields and Coin3D no-ops an unchanged value.
        Returns True if the highlight changed, False if unchanged.
        """
        if self._highlight == handle:
            return False
        self._highlight = handle
        for axis in ('x', 'y', 'z'):
            base = self.AXIS_COLORS[axis]
            shaft_c = self.HIGHLIGHT_COLOR if handle == axis else base
            ring_c  = self.HIGHLIGHT_COLOR if handle == f'rot_{axis}' else base
            m = self._axis_mats.get(axis)
            if m is not None:
                m.diffuseColor.setValue(*shaft_c)
            m = self._ring_mats.get(axis)
            if m is not None:
                m.diffuseColor.setValue(*ring_c)
        for name, m in self._scale_mats.items():
            is_box = name in ('scale_xyz', 'xyz')
            is_hl = (handle == name) or (is_box and handle in ('scale_xyz', 'xyz'))
            c = self.HIGHLIGHT_COLOR if is_hl else (
                (0.85, 0.85, 0.85) if is_box else self.AXIS_COLORS[name[-1]])
            m.diffuseColor.setValue(*c)
        for plane in ('xy', 'xz', 'yz'):
            base = self.PLANE_COLORS[plane]
            is_hl = (handle == f'plane_{plane}')
            c = self.HIGHLIGHT_COLOR if is_hl else base
            m_face = self._plane_mats.get(plane)
            if m_face is not None:
                m_face.diffuseColor.setValue(*c)
                m_face.transparency.setValue(0.25 if is_hl else 0.5)
            m_line = self._plane_line_mats.get(plane)
            if m_line is not None:
                m_line.diffuseColor.setValue(*c)
        return True

    def hit_test(self, ray_p, ray_d, tolerance):
        """Returns handle name or None — selects shaft, plane, or rotation ring with best normalized proximity.

        Shafts, planes, and rings are measured in true 3D distance, then normalized by their
        respective tolerances so they compete on equal footing regardless of geometry scale.
        Rings get 1.5x the shaft tolerance because they are thinner targets visually.

        Handles that are near-equally close are resolved by depth: the one in
        front is the one under the cursor.
        """
        c = self._candidates(ray_p, ray_d, tolerance)
        if not c:
            return None
        c.sort(key=lambda c: (c[0], c[1]))
        # Choosing among hits: of the winner's own kind (arrows, scale
        # cubes, planes, rings), those within the margin of the best score compete on depth.
        kind = self._kind(c[0][2])
        close = [x for x in c if self._kind(x[2]) == kind and x[0] <= c[0][0] + _PLANE_TIE_MARGIN]
        close.sort(key=lambda x: (x[1], x[0]))
        return close[0][2]

    def _kind(self, name):
        """The handle kind a name belongs to, for the tie rule."""
        if name in ('x', 'y', 'z'):
            return 'axis'
        if name.startswith('plane_'):
            return 'plane'
        if name.startswith('rot_'):
            return 'ring'
        return 'scale'

    def hits(self, ray_p, ray_d, tolerance):
        """Every handle under the ray, nearest the eye first: [(name, depth)], each name
        once. The names are hit_test's (the long-press pick)."""
        seen, out = set(), []
        for _score, depth, name in sorted(self._candidates(ray_p, ray_d, tolerance, every=True),
                                          key=lambda c: c[1]):
            if name not in seen:
                seen.add(name)
                out.append((name, depth))
        return out

    def _candidates(self, ray_p, ray_d, tolerance, every=False):
        """The (normalized_score, depth_along_ray, handle_name) of each handle under the
        ray. Plane and ring groups contribute their best hit, or with `every` all of them."""
        # Here, not at module level: measure imports _perp_pair from this module.
        from freecad.fields.core.input.gizmo import measure
        if abs(ray_d.Length - 1.0) > 1e-6 and ray_d.Length > 1e-9:
            ray_d = FreeCAD.Vector(ray_d).normalize()   # a copy: normalize() works in place
        # An axis seen end-on is a point, not a pick; its arrow and cube lie on the ray.
        end_on = {a for a in 'xyz'
                  if ray_d.cross(self._axes[a]).Length < measure.ROTATE_EDGE_ON}

        ring_r = self._ring_radius()
        ring_tolerance = tolerance * 1.5

        # (normalized_score, depth_along_ray, handle_name) — lower score wins, depth breaks ties
        candidates = []

        shaft_offset = self._shaft_offset()
        for axis in ('x', 'y', 'z'):
            if axis in self._shaft_xforms and axis not in end_on:
                seg_start = self._center + self._axes[axis] * shaft_offset
                seg_end   = self._center + self._axes[axis] * self._length
                dist, proj = _ray_segment_hit(ray_p, ray_d, seg_start, seg_end)
                if dist < tolerance:
                    candidates.append((dist / tolerance, proj, axis))

        for name in self._scale_xforms:
            if name[-1] in end_on and name not in ('scale_xyz', 'xyz'):
                continue
            pos = self._scale_cube_center(name, self._center)
            to_c = pos - ray_p
            dist = (to_c - ray_d * to_c.dot(ray_d)).Length
            score = dist / max(tolerance, self._scale_cube_side(name) * 0.5)
            if score < 1.0:
                ret_name = self._box_name if (name in ('scale_xyz', 'xyz') and self._box_name) else name
                candidates.append((score, to_c.dot(ray_d), ret_name))

        plane_hits = []
        if self._plane_seps:
            offset = self._plane_offset()
            size   = self._plane_size()
            for plane in ('xy', 'xz', 'yz'):
                if plane not in self._plane_seps:
                    continue
                ax1_name, ax2_name = self.PLANE_AXES[plane]
                u_vec = self._axes[ax1_name]
                v_vec = self._axes[ax2_name]
                dist, depth = _ray_quad_dist(
                    ray_p, ray_d, self._center, u_vec, v_vec,
                    offset, offset + size, offset, offset + size
                )
                if dist < tolerance:
                    plane_hits.append((depth, dist / tolerance, f'plane_{plane}'))
            if plane_hits and every:
                candidates.extend((c[1], c[0], c[2]) for c in plane_hits)
            elif plane_hits:
                best_score = min(c[1] for c in plane_hits)
                close = [c for c in plane_hits if c[1] <= best_score + _PLANE_TIE_MARGIN]
                close.sort(key=lambda c: (c[0], c[1]))
                candidates.append((close[0][1], close[0][0], close[0][2]))

        # (depth_along_ray, normalized_score, axis_name) — nearest to the eye wins
        ring_hits = []
        rot_ctr = getattr(self, "_rot_center", self._center)
        # A drawn gizmo tests only the rings it drew. A gizmo never drawn (geometry set
        # by hand, as the pick tests do) tests all three.
        ring_axes = self._drawn_rings if self._drawn_rings is not None else ('x', 'y', 'z')
        for axis in ring_axes:
            if measure.edge_on(ray_d, self._axes[axis], measure.ROTATE_EDGE_ON):
                continue        # Edge-on, the angle holds there; never a pick
            dist, depth = _ray_ring_dist(ray_p, ray_d, rot_ctr, self._axes[axis], ring_r)
            if dist < ring_tolerance:
                ring_hits.append((depth, dist / ring_tolerance, f'rot_{axis}'))
        if ring_hits and every:
            candidates.extend((c[1], c[0], c[2]) for c in ring_hits)
        elif ring_hits:
            best_score = min(c[1] for c in ring_hits)
            close = [c for c in ring_hits if c[1] <= best_score + _RING_TIE_MARGIN]
            close.sort(key=lambda c: (c[0], c[1]))
            candidates.append((close[0][1], close[0][0], close[0][2]))

        return candidates


# ------------------------------------------------------------------
# Module-level geometry helper
# ------------------------------------------------------------------

def _ray_segment_dist(ray_p, ray_d, seg_a, seg_b):
    """Minimum distance between an infinite ray and a finite line segment."""
    return _ray_segment_hit(ray_p, ray_d, seg_a, seg_b)[0]


def _ray_segment_hit(ray_p, ray_d, seg_a, seg_b):
    """(distance, depth) of the ray's closest approach to a segment. The depth is along
    the ray at the segment's closest point (negative allowed: orthographic rays start at
    the focal plane). (inf, inf) when the approach lies before seg_a."""
    seg_v   = seg_b - seg_a
    seg_len = seg_v.Length
    if seg_len < 1e-8:
        v    = seg_a - ray_p
        proj = v.dot(ray_d)
        return (ray_p + ray_d * proj - seg_a).Length, proj

    seg_n = seg_v * (1.0 / seg_len)
    w0    = ray_p - seg_a
    b     = ray_d.dot(seg_n)
    d     = ray_d.dot(w0)
    e     = seg_n.dot(w0)
    denom = 1.0 - b * b

    s = 0.0 if abs(denom) < 1e-8 else (e - b * d) / denom
    if s < 0.0:
        # Ray's closest approach along the axis line is before seg_a (in the inner deadzone around center)
        return float('inf'), float('inf')
    s = min(seg_len, s)

    seg_pt = seg_a + seg_n * s
    t      = (seg_pt - ray_p).dot(ray_d)
    ray_pt = ray_p + ray_d * t
    return (ray_pt - seg_pt).Length, t


def _ray_ring_dist(ray_p, ray_d, center, ax_vec, ring_r):
    """Minimum 3D distance from an infinite ray to a circle, and its depth along the ray.

    Samples _RING_SEGMENTS points on the circle and returns the smallest
    perpendicular distance from any sample point to the ray.  This is correct
    at all viewing angles (including edge-on rings where the old plane-
    intersection approach returned inf or a misleading planar residual).

    The coarse sample spacing (2*pi*R/48, i.e. ~0.13*R) is itself of the same order
    as the pick tolerance, so the best sample is refined by a ternary search over
    its neighbouring interval — otherwise a click landing between two samples reads
    as several millimetres of error and can miss the ring entirely.

    Returns (distance, depth); (inf, inf) when the whole circle is behind the ray.
    """
    ref, tang = _perp_pair(ax_vec)

    def _at(theta):
        pt = center + ref * (_math.cos(theta) * ring_r) + tang * (_math.sin(theta) * ring_r)
        v = pt - ray_p
        proj = v.dot(ray_d)
        # No `proj <= 0` rejection: in an orthographic view get_ray() returns the
        # focal-plane origin, not the eye, so points in front of the user can have
        # negative projection. See fld_base._hit_test_perp for the same caveat.
        return (v - ray_d * proj).Length, proj

    step = 2.0 * _math.pi / _RING_SEGMENTS
    best_theta = None
    best_dist = float('inf')
    best_depth = float('inf')
    for i in range(_RING_SEGMENTS):
        theta = step * i
        dist, depth = _at(theta)
        if dist < best_dist:
            best_dist, best_depth, best_theta = dist, depth, theta

    # Nowhere near the ring: the coarse pass already bounds it well outside any
    # sane pick tolerance, so skip the refinement on every non-hovering move.
    if best_theta is None or best_dist > 0.2 * ring_r:
        return best_dist, best_depth

    lo, hi = best_theta - step, best_theta + step
    for _ in range(12):
        m1 = lo + (hi - lo) / 3.0
        m2 = hi - (hi - lo) / 3.0
        if _at(m1)[0] < _at(m2)[0]:
            hi = m2
        else:
            lo = m1
    dist, depth = _at(0.5 * (lo + hi))
    if dist < best_dist:
        best_dist, best_depth = dist, depth
    return best_dist, best_depth


def _ray_quad_dist(ray_p, ray_d, center, u_vec, v_vec, u_min, u_max, v_min, v_max):
    """Minimum 3D distance and depth from infinite ray to a planar rectangle.

    Returns (distance, depth).
    """
    n_vec = u_vec.cross(v_vec)
    n_len = n_vec.Length
    if n_len < 1e-6:
        return float('inf'), float('inf')
    n_vec = n_vec * (1.0 / n_len)

    denom = ray_d.dot(n_vec)
    if abs(denom) > 1e-4:
        # Intersect ray with infinite plane
        t = (center - ray_p).dot(n_vec) / denom
        p_int = ray_p + ray_d * t
        w = p_int - center
        u_val = w.dot(u_vec)
        v_val = w.dot(v_vec)

        # Clamped closest point on rectangle
        q_u = min(max(u_val, u_min), u_max)
        q_v = min(max(v_val, v_min), v_max)
        closest_pt = center + u_vec * q_u + v_vec * q_v

        v = closest_pt - ray_p
        proj = v.dot(ray_d)
        dist = (v - ray_d * proj).Length
        return dist, proj
    else:
        # Edge-on ray: ray is nearly parallel to plane.
        # Test distance to the 4 bounding line segments.
        c0 = center + u_vec * u_min + v_vec * v_min
        c1 = center + u_vec * u_max + v_vec * v_min
        c2 = center + u_vec * u_max + v_vec * v_max
        c3 = center + u_vec * u_min + v_vec * v_max
        segs = [(c0, c1), (c1, c2), (c2, c3), (c3, c0)]
        best_dist = float('inf')
        best_depth = float('inf')
        for s0, s1 in segs:
            dist = _ray_segment_dist(ray_p, ray_d, s0, s1)
            if dist < best_dist:
                seg_v = s1 - s0
                seg_len = seg_v.Length
                if seg_len > 1e-8:
                    seg_n = seg_v * (1.0 / seg_len)
                    b = ray_d.dot(seg_n)
                    d = ray_d.dot(ray_p - s0)
                    e = seg_n.dot(ray_p - s0)
                    denom_s = 1.0 - b * b
                    s = 0.0 if abs(denom_s) < 1e-8 else (e - b * d) / denom_s
                    s = min(seg_len, max(0.0, s))
                    pt_on_seg = s0 + seg_n * s
                    proj = (pt_on_seg - ray_p).dot(ray_d)
                else:
                    proj = (s0 - ray_p).dot(ray_d)
                best_dist = dist
                best_depth = proj
        return best_dist, best_depth

