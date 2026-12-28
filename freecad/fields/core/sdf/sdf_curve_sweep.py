# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import FreeCAD
import numpy as np
import math
from freecad.fields.core.sdf.sdf_field import LIPSCHITZ_SAFETY, SdfField
from freecad.fields.core.sdf.sdf2d.circle import Sdf2dCircle
from freecad.fields.core.sdf.curve_sampler import compute_curve_rmf_frames

# How many Newton steps refine each of the 7 seeds. CPU and GPU must agree:
# a lower count on one side moves the projected closest point, which shows up
# as the mesh and the ray-marched surface disagreeing on tightly curved paths.
_NEWTON_ITERS = 4
_SEEDS = 7
# Most numbers in one array of the closest-point search: more points than fit are done in turns.
_SEARCH_CELLS = 32768
# A joint is a corner when the cosine of its turn is under the first (0.02 rad). Under the second the
# path turns back on itself and there is no mitre.
_CORNER_COS, _REVERSAL_COS = math.cos(0.02), -0.9999
# A corner no farther from a point than the path is, by this many mm, is its nearest point of the path.
_CORNER_TOL = 2e-4
# A handle shorter than this gives a segment's end no direction. Above float32 noise at any size.
_ARM_MIN = 1e-4
# How far past a corner the bounding box follows a mitre, in distances of the section from the path.
_MITRE_BOX = 4.0


def _end_tangents(seg):
    """[unit tangent at the start, at the end] of a Bezier segment, each from the first pole that
    differs from that end: a straight segment without handles has a zero derivative there. None for
    a segment that is a point."""
    p0, p1, p2, p3 = (np.array(p, dtype=np.float64) for p in seg)
    out = []
    for arms in ((p1 - p0, p2 - p0, p3 - p0), (p3 - p2, p3 - p1, p3 - p0)):
        arm = next((a for a in arms if np.linalg.norm(a) > _ARM_MIN), None)
        if arm is None:
            return None
        out.append(arm / np.linalg.norm(arm))
    return out


def _reseat_frame(n_vec, tan):
    """(tan, n, b) rows: the interpolated RMF normal `n_vec` re-seated on the
    unnormalised path tangent `tan`, both (M, 3). Mirrors sd_curve_sweep_eval's
    GLSL step for step, fallbacks included: a zero tangent is +Z, and a normal
    that falls onto the tangent becomes +Z, then +X, projected off it."""
    t_len = np.linalg.norm(tan, axis=1, keepdims=True)
    tan = np.where(t_len > 1e-9, tan / np.where(t_len > 1e-9, t_len, 1.0),
                   np.array([0.0, 0.0, 1.0]))

    def _off_tangent(v):
        v = v - np.sum(v * tan, axis=1, keepdims=True) * tan
        return v, np.linalg.norm(v, axis=1, keepdims=True)

    n, n_len = _off_tangent(n_vec)
    for axis in ((0.0, 0.0, 1.0), (1.0, 0.0, 0.0)):
        bad = n_len <= 1e-9
        if not bad.any():
            break
        f, f_len = _off_tangent(np.broadcast_to(np.array(axis), n.shape))
        n = np.where(bad, f, n)
        n_len = np.where(bad, f_len, n_len)
    n = n / np.where(n_len > 1e-9, n_len, 1.0)
    return tan, n, np.cross(tan, n)


class SdfCurveSweepField(SdfField):
    """SDF for an analytic cross-section swept along a 3D cubic Bezier path.

    Parameters:
        profile: Sdf2dField (e.g. Sdf2dBox, Sdf2dCircle). To sweep the section
            of an existing 3D solid, wrap it in Sdf2dSectionOfField first.
        segments_3d: list of (p0, p1, p2, p3) cubic Bezier tuples in world space.
        start_scale: float scale multiplier at s=0.
        end_scale: float scale multiplier at s=L.
        twist_degrees: total twist in degrees along path length.
        cap_type: 'Flat' (plane at each path end) or 'Round' (spherical ends,
            matching SdfPipeField's convention where the cap bulges one profile
            radius past the end point). Anything else is read as 'Flat'.
        is_closed: bool indicating closed loop. A closed sweep needs no caps.
    """

    CAP_TYPES = ("Flat", "Round")
    # Outside the solid it never reads more than a distance to it can, nor less than the distance to
    # the box round it (see `scan_bound`): the taper's large `lipschitz` is about jumps.
    reads_distance = True
    # Paths of up to this many segments go to the shader as uniforms.
    UNIFORM_SEGMENTS = 8

    def __init__(self, profile, segments_3d: list, start_scale: float = 1.0,
                 end_scale: float = 1.0, twist_degrees: float = 0.0,
                 cap_type: str = "Flat", is_closed: bool = False):
        super().__init__()
        if not hasattr(profile, 'evaluate_2d_grid'):
            raise TypeError(
                f"SdfCurveSweepField needs a 2D profile (Sdf2dField), got "
                f"{type(profile).__name__}. Wrap a 3D solid in Sdf2dSectionOfField "
                f"rather than passing it here: sampling a world-space 3D field at "
                f"(u, v, 0) slices through the world origin, not through the solid."
            )
        self.profile = profile
        self.segments = [
            tuple(tuple(float(c) for c in pt) for pt in seg)
            for seg in segments_3d
        ]
        self.start_scale = float(start_scale)
        self.end_scale = float(end_scale)
        self.twist_degrees = float(twist_degrees)
        # An uncapped solid is not a solid: with t clamped to [0,1] the profile
        # extends along the end tangents forever, so the field never turns
        # positive past the ends and bounding_box() would be a lie. Every open
        # sweep is capped; the only choice is the shape of the cap.
        self.cap_type = cap_type if cap_type in self.CAP_TYPES else "Flat"
        self.is_closed = bool(is_closed)
        self.frames = compute_curve_rmf_frames(self.segments, is_closed=self.is_closed)

        self.seg_lengths = []
        for p0, p1, p2, p3 in self.segments:
            p0a, p1a, p2a, p3a = np.array(p0), np.array(p1), np.array(p2), np.array(p3)
            chord = np.linalg.norm(p3a - p0a)
            poly = np.linalg.norm(p1a - p0a) + np.linalg.norm(p2a - p1a) + np.linalg.norm(p3a - p2a)
            self.seg_lengths.append(float(0.5 * (chord + poly)))
        self.total_length = max(1e-6, sum(self.seg_lengths))

        self.corners = self._find_corners()
        self.has_corners = bool(self.corners)

        # Rounding radius of a 'Round' cap, at unit scale. Half the profile's
        # smaller extent, so a circular profile of radius R gets a true
        # hemisphere and the sweep reduces exactly to SdfPipeField.
        self.cap_radius = self._profile_inradius()

    def _find_corners(self) -> list:
        """The joints where the path turns at a point, each as (point, arriving side, leaving side),
        a side being (unit tangent, frame normal, distance along the path). Around the outside of one
        the section of each side runs on to the plane that halves the turn, a mitre, farther from the
        path than it is wide: nothing that goes by the distance to the path (`piece_boxes`,
        `scan_bound`) holds there."""
        along = np.concatenate([[0.0], np.cumsum(self.seg_lengths)])
        ends = [(i, t) for i, t in enumerate(map(_end_tangents, self.segments)) if t]

        def side(i, tangent, end):
            normal = np.array(self.frames[i]['n%d' % end], dtype=np.float64)
            return (tangent, _reseat_frame(normal[None], tangent[None])[1][0], float(along[i + end]))

        out = []
        for (a, ta), (b, tb) in zip(ends, ends[1:] + (ends[:1] if self.is_closed else [])):
            if float(np.dot(ta[1], tb[0])) < _CORNER_COS:
                out.append((np.array(self.segments[a][3]), side(a, ta[1], 1), side(b, tb[0], 0)))
        return out

    def _mitre(self, points, reach, u, v, along, axial):
        """Give each row of `points` whose nearest point of the path is a corner the section of the
        side it is on of the plane that halves the turn; `u`, `v`, `along` and `axial` are changed
        in place. `reach` is the distance to the path. The two sides read the same on that plane,
        and each reads as its segment does where the corner stops being nearest, so there is no
        step whichever segment the search picked. For a section mirrored in the corner's plane
        (circle, untwisted rectangle) this is the larger of the two sides' values. No end cap
        counts there (`axial` 0): a mitre is not past an end. Mirrors sd_curve_sweep_mitre."""
        nearest = np.full(len(points), np.inf)
        for corner, (ta, na, sa), (tb, nb, sb) in self.corners:
            if np.dot(ta, tb) <= _REVERSAL_COS:
                continue
            q = points - corner
            dist = np.linalg.norm(q, axis=1)
            here = (dist < nearest) & (dist <= reach + _CORNER_TOL)
            if not here.any():
                continue
            nearest[here] = dist[here]
            first = q @ (ta + tb) <= 0.0
            for rows, t, n, s in ((here & first, ta, na, sa), (here & ~first, tb, nb, sb)):
                u[rows] = q[rows] @ n
                v[rows] = q[rows] @ np.cross(t, n)
                along[rows] = s
                axial[rows] = 0.0

    def _mitre_points(self, box) -> list:
        """The corners of the profile's 2D `box` on the plane that halves each turn of the path: how
        far the mitres reach. A turn sharper than about 150 degrees is followed `_MITRE_BOX` section
        distances and no farther."""
        x0, y0, x1, y1 = box
        out = []
        for corner, *sides in self.corners:
            (ta, *_), (tb, *_) = sides
            if np.dot(ta, tb) <= _REVERSAL_COS:
                continue
            half = (ta + tb) / np.linalg.norm(ta + tb)
            for t, n, s in sides:
                frac = s / self.total_length
                scale = max(1e-4, self.start_scale + (self.end_scale - self.start_scale) * frac)
                th = math.radians(self.twist_degrees * frac)
                for pu in (x0, x1):
                    for pv in (y0, y1):
                        # The twist of evaluate_grid, undone.
                        u = scale * (math.cos(th) * pu + math.sin(th) * pv)
                        v = scale * (math.cos(th) * pv - math.sin(th) * pu)
                        q = u * n + v * np.cross(t, n)
                        most = _MITRE_BOX * np.linalg.norm(q)
                        run = np.clip(np.dot(q, half) / np.dot(t, half), -most, most)
                        out.append(tuple(corner + q - run * t))
        return out

    def _profile_inradius(self) -> float:
        """Half the smaller extent of the profile's 2D bounding box."""
        bbox = self.profile.bbox_2d() if hasattr(self.profile, 'bbox_2d') else None
        if not bbox:
            return 0.0
        x0, y0, x1, y1 = bbox
        return float(max(0.0, 0.5 * min(abs(x1 - x0), abs(y1 - y0))))

    def evaluate(self, point: FreeCAD.Vector) -> float:
        pts = np.array([[point.x, point.y, point.z]], dtype=np.float64)
        res = self.evaluate_grid(pts)
        return float(res[0])

    def evaluate_grid(self, points: np.ndarray) -> np.ndarray:
        N = points.shape[0]
        if N == 0 or not self.segments:
            return np.full(N, np.inf, dtype=np.float32)

        pts = np.asarray(points, dtype=np.float64)
        min_d2, best_u, best_v, best_s = self._closest_on_path(pts)
        # How far past an end the point lies. In the interior of the path the
        # closest-point condition makes p - B perpendicular to the tangent, so
        # u and v account for the whole offset and this is zero.
        axial_excess = np.sqrt(np.maximum(0.0, min_d2 - best_u**2 - best_v**2))
        self._mitre(pts, np.sqrt(min_d2), best_u, best_v, best_s, axial_excess)

        s_norm = np.clip(best_s / self.total_length, 0.0, 1.0)
        scale = self.start_scale + (self.end_scale - self.start_scale) * s_norm
        scale = np.maximum(1e-4, scale)

        if abs(self.twist_degrees) > 1e-4:
            theta = np.radians(self.twist_degrees * s_norm)
            cos_t, sin_t = np.cos(theta), np.sin(theta)
            u_rot = cos_t * best_u - sin_t * best_v
            v_rot = sin_t * best_u + cos_t * best_v
        else:
            u_rot, v_rot = best_u, best_v

        u_scaled = u_rot / scale
        v_scaled = v_rot / scale

        uv = np.column_stack([u_scaled, v_scaled]).astype(np.float32)
        d_profile = self.profile.evaluate_2d_grid(uv) * scale.astype(np.float32)

        if self.is_closed:
            return d_profile.astype(np.float32)
        return self._apply_caps(points, d_profile, best_s, axial_excess).astype(np.float32)

    def _closest_on_path(self, points):
        """(squared distance, u, v, distance along the path) of the path's closest point to each
        row of `points`. Every seed of every segment is refined at once: a picking ray asks for a
        few points at a time, and one numpy call per seed and step cost it 14 s on the dragon."""
        p0, p1, p2, p3 = np.array(self.segments, dtype=np.float64).transpose(1, 0, 2)
        # The segments as p0 + t c1 + t^2 c2 + t^3 c3, each (S, 3).
        c1, c2, c3 = 3.0 * (p1 - p0), 3.0 * (p2 - 2.0 * p1 + p0), p3 - 3.0 * p2 + 3.0 * p1 - p0
        n0 = np.array([f['n0'] for f in self.frames])
        n1 = np.array([f['n1'] for f in self.frames])
        lengths = np.array(self.seg_lengths)
        starts = np.concatenate([[0.0], np.cumsum(lengths)[:-1]])
        axes = [[c[:, k, None, None] for c in (p0, c1, c2, c3)] for k in range(3)]
        seeds = (np.arange(_SEEDS) / (_SEEDS - 1.0))[None, :, None]

        count = len(self.segments)
        step = max(1, _SEARCH_CELLS // (count * _SEEDS))
        out = np.empty((4, len(points)), dtype=np.float64)
        for at in range(0, len(points), step):
            pts = points[at:at + step]
            n = len(pts)
            polys = [(a0 - pts[:, k], a1, a2, a3) for k, (a0, a1, a2, a3) in enumerate(axes)]
            t = np.broadcast_to(seeds, (count, _SEEDS, n))
            for _ in range(_NEWTON_ITERS):
                f = df = 0.0
                for a0, a1, a2, a3 in polys:
                    d = a0 + t * (a1 + t * (a2 + t * a3))
                    b1 = a1 + t * (2.0 * a2 + t * (3.0 * a3))
                    f = f + d * b1
                    df = df + b1 * b1 + d * (2.0 * a2 + t * (6.0 * a3))
                mask = np.abs(df) > 1e-12
                t = np.where(mask, np.clip(t - f / np.where(mask, df, 1.0), 0.0, 1.0), t)
            d2 = sum((a0 + t * (a1 + t * (a2 + t * a3))) ** 2 for a0, a1, a2, a3 in polys)

            # The first of equals, in the order of the path.
            best = np.argmin(d2.reshape(-1, n), axis=0)
            t = t.reshape(-1, n)[best, np.arange(n)]
            seg, tc = best // _SEEDS, t[:, None]
            # Re-seat the frame on the tangent at THIS parameter. The RMF is only solved at the
            # segment ends, and a tangent can swing far between them, so the plain interpolation
            # mix(n0, n1, t) is not perpendicular to the path mid-segment -- measured up to 35
            # degrees out, which shears the cross-section and makes the swept solid bulge and
            # pinch along its length.
            tangent = c1[seg] + tc * (2.0 * c2[seg] + tc * (3.0 * c3[seg]))
            _, n_vec, b_vec = _reseat_frame((1.0 - tc) * n0[seg] + tc * n1[seg], tangent)
            diff = pts - (p0[seg] + tc * (c1[seg] + tc * (c2[seg] + tc * c3[seg])))
            out[:, at:at + n] = (np.sum(diff * diff, axis=1), np.sum(diff * n_vec, axis=1),
                                 np.sum(diff * b_vec, axis=1), starts[seg] + t * lengths[seg])
        return out

    def _apply_caps(self, points, d_profile, best_s, axial_excess):
        """Bound an open sweep at both path ends.

        The cap term is measured ALONG THE PATH, not against a pair of global
        half-spaces. Half-spaces only work while the tube stays out of the
        region behind each end plane; on a path that curls back -- a hook, a
        spiral, a helix closing on itself -- the end plane saturates and slices
        through an earlier part of the tube, cutting geometry nowhere near the
        end. On a straight path the two formulations are identical, because
        there dot(p_start - p, t_start) is exactly -s and dot(p - p_end, t_end)
        is exactly s - L.

        `axial_excess` is how far past a path end the point lies: zero wherever
        the closest-point projection landed in the interior of the path, where
        p - B is perpendicular to the tangent by construction.

        Flat is then the exact intersection of the swept profile with the two
        ends. Round is the same expression on a profile inflated by the cap
        radius and deflated again, which turns each end into a sphere of that
        radius on the end point -- so a circular profile reproduces
        SdfPipeField exactly, ends included.
        """
        inside_run = np.minimum(best_s, self.total_length - best_s)
        d_caps = axial_excess - inside_run

        if self.cap_type == "Round" and self.cap_radius > 0.0:
            r_start = self.cap_radius * max(abs(self.start_scale), 1e-4)
            r_end = self.cap_radius * max(abs(self.end_scale), 1e-4)
            # r applies over the whole field, not just past the end: switching
            # it off at d_caps == 0 would put the flat cap's own surface back at
            # the end point and the field would step from -cap_radius to 0
            # across it. Away from the ends the +r and -r cancel and this is
            # the plain profile distance, which is why picking r by the nearer
            # end is unambiguous where it matters.
            r = np.where(best_s * 2.0 <= self.total_length, r_start, r_end)
        else:
            r = 0.0

        dp = d_profile + r
        return (np.hypot(np.maximum(dp, 0.0), np.maximum(d_caps, 0.0))
                + np.minimum(np.maximum(dp, d_caps), 0.0) - r)

    def bounding_box(self):
        if not self.segments:
            return (FreeCAD.Vector(-10, -10, -10), FreeCAD.Vector(10, 10, 10))
        all_pts = [pt for seg in self.segments for pt in seg]
        xs = [p[0] for p in all_pts]
        ys = [p[1] for p in all_pts]
        zs = [p[2] for p in all_pts]

        max_scale = max(abs(self.start_scale), abs(self.end_scale))
        r = 10.0 * max_scale
        box = (-10.0, -10.0, 10.0, 10.0)
        if hasattr(self.profile, 'bbox_2d'):
            box = self.profile.bbox_2d()
            x0, y0, x1, y1 = box
            # The farthest profile point is a bbox corner: hypot, not the larger coordinate.
            r = np.hypot(max(abs(x0), abs(x1)), max(abs(y0), abs(y1))) * max_scale
        elif hasattr(self.profile, 'radius'):
            r = abs(self.profile.radius) * max_scale
            box = (-self.profile.radius, -self.profile.radius, self.profile.radius, self.profile.radius)

        # A Bezier stays inside its control polygon's hull, so padding the
        # control points by the profile's own reach covers the swept solid.
        # A Round cap bulges cap_radius past the end point, and cap_radius is
        # half the profile's smaller extent -- never more than r.
        # A mitre reaches farther than that: its own points are added.
        lo = [min(xs) - r, min(ys) - r, min(zs) - r]
        hi = [max(xs) + r, max(ys) + r, max(zs) + r]
        for tip in self._mitre_points(box):
            lo = [min(a, float(b)) for a, b in zip(lo, tip)]
            hi = [max(a, float(b)) for a, b in zip(hi, tip)]
        return (FreeCAD.Vector(*lo), FreeCAD.Vector(*hi))

    def piece_boxes(self, most):
        """The sweep in at most about `most` pieces along its path, each as a box ((x, y, z), (x, y, z)).
        Outside, the value is at least the distance to the nearest of them: it is the distance to
        some point of the path less at most the section's radius there. None when the section has
        no known size, or the path has corners."""
        box = self.profile.bbox_2d() if hasattr(self.profile, "bbox_2d") else None
        if not box or not self.segments or self.has_corners:
            return None
        radius = float(np.hypot(max(abs(box[0]), abs(box[2])), max(abs(box[1]), abs(box[3])))) \
            if not isinstance(self.profile, Sdf2dCircle) else float(self.profile.radius)
        per = max(1, min(12, int(most) // len(self.segments)))
        out, along = [], 0.0
        for seg, length in zip(self.segments, self.seg_lengths):
            n = max(1, min(per, int(math.ceil(length / max(radius, 1e-6)))))
            rest = np.array(seg, dtype=np.float64)
            for i in range(n):
                # Cut the piece off the front (de Casteljau): its curve lies in its poles' box.
                t = 1.0 / (n - i)
                a, b, c = (rest[k] + (rest[k + 1] - rest[k]) * t for k in range(3))
                d, e = a + (b - a) * t, b + (c - b) * t
                f = d + (e - d) * t
                poles, rest = np.array([rest[0], a, d, f]), np.array([f, e, c, rest[3]])
                s = [(along + length * (i + j) / n) / self.total_length for j in (0, 1)]
                r = radius * max(abs(self.start_scale + (self.end_scale - self.start_scale) * u)
                                 for u in s) + 1e-4 * radius + 0.02
                out.append((tuple((poles.min(axis=0) - r).tolist()), tuple((poles.max(axis=0) + r).tolist())))
            along += length
        return out

    def near(self, lo, hi, limit):
        held = getattr(self, "_near_pieces", None)
        if held is None:
            held = self._near_pieces = np.array(self.piece_boxes(64) or [], dtype=np.float64)
        if not len(held):
            return self
        gaps = np.maximum(np.maximum(held[:, 0] - hi, lo - held[:, 1]), 0.0)
        return self if np.einsum("ij,ij->i", gaps, gaps).min() <= limit * limit else None

    def lipschitz(self) -> float:
        min_scale = max(1e-3, min(abs(self.start_scale), abs(self.end_scale)))
        return float(1.0 / min_scale)

    def scan_bound(self, h: float) -> float:
        """The value is the profile's distance times the scale at the nearest point of the path. A
        section that holds a disc of radius `a` and lies in one of radius `b` makes it lie between
        (distance to the path) - b * scale and (distance to the path) - a * scale. The distance
        to the path changes by no more than `h`, so all a taper can add is the difference of the
        two, wherever the nearest point jumps to. `lipschitz` has 1 / the smallest scale: a tail
        that ends at 12% had every brick of the dragon's box baked."""
        bound = super().scan_bound(h)
        box = self.profile.bbox_2d() if hasattr(self.profile, "bbox_2d") else None
        if not box or self.has_corners:
            return bound
        x0, y0, x1, y1 = box
        outer = math.hypot(max(abs(x0), abs(x1)), max(abs(y0), abs(y1)))
        inner = 0.0
        if isinstance(self.profile, Sdf2dCircle) and x0 == -x1 and y0 == -y1:
            outer = float(self.profile.radius)
            # A flat cap's own distance is to the path's end, not to a disc round it.
            inner = outer if self.is_closed or self.cap_type == "Round" else 0.0
        scales = [max(abs(s), 1e-4) for s in (self.start_scale, self.end_scale)]
        return min(bound, LIPSCHITZ_SAFETY * h + outer * max(scales) - inner * min(scales))

    @staticmethod
    def _vec3_literal(v) -> str:
        return f"vec3({float(v[0]):.6g},{float(v[1]):.6g},{float(v[2]):.6g})"

    def to_glsl(self, ctx, point_var: str = "p") -> str:
        func_name = ctx.get_unique_name("sdf_curve_sweep")
        helper_code = """
vec4 sd_curve_sweep_eval(vec3 p, vec3 p0, vec3 p1, vec3 p2, vec3 p3, vec3 n0, vec3 n1) {
    float md = 1e18;
    float best_t = 0.5;
    for (int i = 0; i <= 6; i++) {
        float t = float(i) / 6.0;
        for (int j = 0; j < %d; j++) {
            float s = 1.0 - t;
            vec3 B = s*s*s*p0 + 3.0*s*s*t*p1 + 3.0*s*t*t*p2 + t*t*t*p3;
            vec3 dB = 3.0*(s*s*(p1-p0) + 2.0*s*t*(p2-p1) + t*t*(p3-p2));
            float dBdB = dot(dB, dB);
            if (dBdB > 1e-10) t = clamp(t - dot(B-p, dB)/dBdB, 0.0, 1.0);
        }
        float s = 1.0 - t;
        vec3 B = s*s*s*p0 + 3.0*s*s*t*p1 + 3.0*s*t*t*p2 + t*t*t*p3;
        float d2 = dot(B-p, B-p);
        if (d2 < md) { md = d2; best_t = t; }
    }
    float s = 1.0 - best_t;
    float t2 = best_t * best_t;
    float s2 = s * s;
    vec3 B = s2*s*p0 + 3.0*s2*best_t*p1 + 3.0*s*t2*p2 + t2*best_t*p3;
    // Re-seat the frame on the tangent here: the RMF is solved only at the
    // segment ends, so mix(n0, n1, t) is not perpendicular to the path in
    // between. Must match evaluate_grid exactly (_reseat_frame).
    vec3 T = 3.0*(s2*(p1-p0) + 2.0*s*best_t*(p2-p1) + t2*(p3-p2));
    float tl = length(T);
    T = tl > 1e-9 ? T / tl : vec3(0.0, 0.0, 1.0);
    vec3 n = sd_curve_sweep_normal(mix(n0, n1, best_t), T);
    vec3 b = cross(T, n);
    vec3 diff = p - B;
    return vec4(dot(diff, n), dot(diff, b), best_t, sqrt(md));
}
""" % _NEWTON_ITERS
        frame_code = """
// `n` off the unit tangent `T` and unit; +Z, then +X, off it when `n` lies along it (_reseat_frame).
vec3 sd_curve_sweep_normal(vec3 n, vec3 T) {
    n = n - dot(n, T) * T;
    float nl = length(n);
    if (nl <= 1e-9) {
        n = vec3(0.0, 0.0, 1.0) - dot(vec3(0.0, 0.0, 1.0), T) * T;
        nl = length(n);
        if (nl <= 1e-9) { n = vec3(1.0, 0.0, 0.0) - dot(vec3(1.0, 0.0, 0.0), T) * T; nl = length(n); }
    }
    return n / nl;
}
"""
        mitre_code = """
// The unit of the first of the arms from an end of a segment that has a length; zero for a segment
// that is a point (_end_tangents).
vec3 sd_curve_sweep_arm(vec3 a, vec3 b, vec3 c) {
    vec3 d = length(a) > %(arm)r ? a : (length(b) > %(arm)r ? b : c);
    float l = length(d);
    return l > %(arm)r ? d / l : vec3(0.0);
}
// The mitre at the corner `c`, between the tangent `ta` arriving and `tb` leaving. `found` is
// (distance to the corner, u, v, distance along) for the nearest corner so far (_mitre).
void sd_curve_sweep_mitre(vec3 p, vec3 c, vec3 ta, vec3 na, float sa, vec3 tb, vec3 nb, float sb,
                          inout vec4 found) {
    vec3 q = p - c;
    float dc = length(q);
    float turn = dot(ta, tb);
    if (dc >= found.x || turn >= %(corner).9f || turn <= %(back).9f) return;
    bool first = dot(q, ta + tb) <= 0.0;
    vec3 T = first ? ta : tb;
    vec3 n = sd_curve_sweep_normal(first ? na : nb, T);
    found = vec4(dc, dot(q, n), dot(q, cross(T, n)), first ? sa : sb);
}
""" % {"arm": _ARM_MIN, "corner": _CORNER_COS, "back": _REVERSAL_COS}
        ctx.add_custom_helper("sd_curve_sweep_normal", frame_code)
        ctx.add_custom_helper("sd_curve_sweep_eval", helper_code)
        ctx.add_custom_helper("sd_curve_sweep_mitre", mitre_code)

        prof_glsl = self.profile.to_glsl_2d(ctx, "uv_in")

        u_s_scale = ctx.uniform("float", self.start_scale)
        u_e_scale = ctx.uniform("float", self.end_scale)
        u_twist = ctx.uniform("float", math.radians(self.twist_degrees))
        u_len = ctx.uniform("float", self.total_length)

        # Six vec3 per segment: the four control points and the two end normals. The binormal is
        # cross(T, n) at the evaluated parameter, so storing b0/b1 would only duplicate what the
        # helper recomputes.
        n_seg = len(self.segments)
        stride = 6
        seg_data = []
        for i, (p0, p1, p2, p3) in enumerate(self.segments):
            frame = self.frames[i] if i < len(self.frames) else None
            seg_data.append((p0, p1, p2, p3, frame['n0'] if frame else (0, 1, 0),
                             frame['n1'] if frame else (0, 1, 0)))

        if n_seg == 0:
            ctx.add_custom_helper(func_name, f"float {func_name}(vec3 p) {{ return 1e18; }}")
            return f"{func_name}({point_var})"

        if n_seg <= self.UNIFORM_SEGMENTS:
            # The path's numbers are uniforms: dragging a point compiles nothing, and paths with as
            # many segments share a shader. Per segment a mat4, whose columns are the points, with
            # the length and the first normal in the fourth row, and a vec3, the second normal.
            mats, ends = [], []
            for (p0, p1, p2, p3, n0, n1), length in zip(seg_data, self.seg_lengths):
                row = (length, *n0)
                mats.append(ctx.uniform("mat4", [[float(p[k]) for p in (p0, p1, p2, p3)] for k in range(3)]
                                        + [[float(v) for v in row]]))
                ends.append(ctx.uniform("vec3", tuple(float(v) for v in n1)))

            def pick(names):
                return "".join(f"i == {i} ? {n} : " for i, n in enumerate(names[:-1])) + names[-1]
            decls = []
            body = [f"        mat4 m = {pick(mats)};", f"        vec3 n1 = {pick(ends)};",
                    "        float len = m[0].w;",
                    "        vec3 q0 = m[0].xyz, q1 = m[1].xyz, q2 = m[2].xyz, q3 = m[3].xyz;",
                    "        vec3 n0 = vec3(m[1].w, m[2].w, m[3].w);"]
        else:
            # Literals in const arrays at file scope: one initialised in the body is
            # re-materialised per invocation on some drivers. Editing such a path compiles.
            flat = [self._vec3_literal(v) for seg in seg_data for v in seg]
            decls = [
                f"const vec3 {func_name}_SEG[{stride * n_seg}] = vec3[{stride * n_seg}]({', '.join(flat)});",
                f"const float {func_name}_LEN[{n_seg}] = float[{n_seg}]("
                + ", ".join(f"{L:.6g}" for L in self.seg_lengths) + ");"]
            body = [f"        int o = i * {stride};", f"        float len = {func_name}_LEN[i];"]
            body += [f"        vec3 {name} = {func_name}_SEG[o+{k}];"
                     for k, name in enumerate(("q0", "q1", "q2", "q3", "n0", "n1"))]
        lines = decls + [f"float {func_name}(vec3 p) {{"]
        lines.append("    float min_d = 1e18;")
        lines.append("    vec2 best_uv = vec2(0.0);")
        lines.append("    float best_s = 0.0;")
        lines.append("    float accum = 0.0;")
        # The joints are found here, from the numbers of the segments on both sides, so that a
        # point dragged into or out of a corner compiles nothing.
        lines.append("    vec4 found = vec4(1e18, 0.0, 0.0, 0.0);")
        lines.append("    bool has_end = false;")
        lines.append("    vec3 end_c, end_t, end_n, head_t, head_n;")
        lines.append("    float end_s, head_s;")
        lines.append(f"    for (int i = 0; i < {n_seg}; i++) {{")
        lines += body
        lines.append("        vec4 res = sd_curve_sweep_eval(p, q0, q1, q2, q3, n0, n1);")
        lines.append("        if (res.w < min_d) { min_d = res.w; best_uv = res.xy;"
                     " best_s = accum + res.z * len; }")
        lines.append("        vec3 t0 = sd_curve_sweep_arm(q1 - q0, q2 - q0, q3 - q0);")
        lines.append("        if (dot(t0, t0) > 0.5) {")
        lines.append("            if (has_end) sd_curve_sweep_mitre(p, end_c, end_t, end_n, end_s,"
                     " t0, n0, accum, found);")
        lines.append("            else { head_t = t0; head_n = n0; head_s = accum; }")
        lines.append("            end_c = q3; end_t = sd_curve_sweep_arm(q3 - q2, q3 - q1, q3 - q0);")
        lines.append("            end_n = n1; end_s = accum + len; has_end = true;")
        lines.append("        }")
        lines.append("        accum += len;")
        lines.append("    }")
        if self.is_closed:
            lines.append("    if (has_end) sd_curve_sweep_mitre(p, end_c, end_t, end_n, end_s,"
                         " head_t, head_n, head_s, found);")
        else:
            # Same arc-length cap as evaluate_grid -- see _apply_caps.
            lines.append("    float axial = sqrt(max(0.0, min_d*min_d - dot(best_uv, best_uv)));")
        lines.append(f"    if (found.x <= min_d + {_CORNER_TOL!r}) {{")
        lines.append("        best_uv = found.yz; best_s = found.w;")
        if not self.is_closed:
            lines.append("        axial = 0.0;")
        lines.append("    }")

        lines.append(f"    float s_norm = clamp(best_s / {u_len}, 0.0, 1.0);")
        lines.append(f"    float sc = max(mix({u_s_scale}, {u_e_scale}, s_norm), 1e-4);")
        lines.append(f"    float th = {u_twist} * s_norm;")
        lines.append("    vec2 uv_in = vec2(cos(th)*best_uv.x - sin(th)*best_uv.y,"
                     " sin(th)*best_uv.x + cos(th)*best_uv.y) / sc;")
        lines.append(f"    float d_prof = ({prof_glsl}) * sc;")

        if self.is_closed:
            lines.append("    return d_prof;")
        else:
            lines.append(f"    float d_caps = axial - min(best_s, {u_len} - best_s);")
            if self.cap_type == "Round" and self.cap_radius > 0.0:
                lines.append(f"    float r = {ctx.uniform('float', self.cap_radius)} * "
                             f"max(abs(s_norm <= 0.5 ? {u_s_scale} : {u_e_scale}), 1e-4);")
            else:
                lines.append("    float r = 0.0;")
            lines.append("    float dp = d_prof + r;")
            lines.append("    return length(max(vec2(dp, d_caps), 0.0))"
                         " + min(max(dp, d_caps), 0.0) - r;")
        lines.append("}")

        ctx.add_custom_helper(func_name, "\n".join(lines))
        return f"{func_name}({point_var})"
