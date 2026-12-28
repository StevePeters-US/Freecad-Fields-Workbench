# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.sdf.sdf_loft

A solid through two or more closed sections.

Each section lies in its own best-fit plane: centre c_i, normal n_i pointing along the loft,
axes x_i and y_i, and its 2D signed distance f_i. With s_i = dot(p - c_i, n_i), a point is in
the first span i whose far plane it has not passed (s_{i+1} <= 0), at t = s_i/(s_i - s_{i+1}).
The centre, the axes and the distance are blended at t, so only that span's sections are
measured: two of them, or up to four when `smooth` (Catmull-Rom). The first and last planes
cap the solid, corner-exact as sdf_prism's exact_corner.
"""
import numpy as np
import FreeCAD

from .sdf_field import SdfField
from .sdf2d.bezier_curve import Sdf2dBezierCurve

#: A section's axis shorter than this, projected into the next plane, is turned there instead.
_MIN_PROJECTED_AXIS = 0.1
#: Grid points a side, for sampling the gradient.
_LIPSCHITZ_GRID = 24
#: Values of t a span's bounding box is sampled at.
_BBOX_STEPS = 17
#: A smooth loft's outline may leave its sections' 2D box by this much of the box's diagonal
#: (Catmull-Rom's negative weights sum to less than 0.15).
_SMOOTH_PAD = 0.2


class LoftSection:
    """One section: `centre`, `normal`, `x`, `y` (numpy, world) and the 2D field `profile` in
    that frame."""

    def __init__(self, label, loops, samples, centre, normal):
        self.label = label
        self.loops = loops
        self.samples = samples      # world points on the outline(s)
        self.centre = centre
        self.normal = normal
        self.x = self.y = self.profile = None


def _vec(v):
    return np.array([v.x, v.y, v.z], dtype=np.float64)


def _unit(v):
    return v / np.linalg.norm(v)


def _area_centroid(points, origin, x, y):
    """The area centroid of the closed polygon `points` in the plane (`origin`, `x`, `y`).
    Unlike the mean of the samples, it does not depend on where the curve starts or how it is
    cut into segments, so two sections' centres can be blended."""
    u, v = (points - origin) @ x, (points - origin) @ y
    u1, v1 = np.roll(u, -1), np.roll(v, -1)
    cross = u * v1 - u1 * v
    twice_area = cross.sum()
    if abs(twice_area) < 1e-12:
        return origin
    return (origin + x * float(((u + u1) * cross).sum() / (3.0 * twice_area))
            + y * float(((v + v1) * cross).sum() / (3.0 * twice_area)))


def loft_sections(splines_per_section) -> list:
    """The LoftSections of `splines_per_section` (per section, its Splines in world space, a
    loop inside another a hole), in loft order. x of a section is the previous section's x
    projected into its plane, so the loft does not twist.

    Raises:
        ValueError: fewer than two sections, an open curve, a section with no plane, or
            planes that cross inside the sections (or a loft that doubles back).
    """
    from .curve_sampler import (as_loops, largest_loop_points, spline_world_pts,
                                even_odd_segments, compute_best_fit_placement,
                                spline_segments_in_placement)
    if len(splines_per_section) < 2:
        raise ValueError("a loft needs two or more closed curves or 2D shapes")

    sections = []
    for splines in splines_per_section:
        loops = as_loops(splines)
        label = loops[0].label or "a section"
        if not all(s.closed for s in loops):
            raise ValueError(f"'{label}' is not closed; close it with the curve tool")
        outer = largest_loop_points(loops)
        plane = compute_best_fit_placement(outer, fallback_placement=None)
        if plane is None:
            raise ValueError(f"'{label}' does not span a plane")
        samples = np.array([_vec(p) for s in loops for p in spline_world_pts(s, n_samples=64)])
        x, y, normal = (_vec(plane.Rotation.multVec(FreeCAD.Vector(*a)))
                        for a in ((1, 0, 0), (0, 1, 0), (0, 0, 1)))
        centre = _area_centroid(np.array([_vec(p) for p in outer]), _vec(plane.Base), x, y)
        section = LoftSection(label, loops, samples, centre, _unit(normal))
        section.x = x
        sections.append(section)

    last = len(sections) - 1
    for i, sec in enumerate(sections):
        ahead = sections[min(i + 1, last)].centre - sections[max(i - 1, 0)].centre
        if float(ahead @ sec.normal) < 0.0:
            sec.normal = -sec.normal

    for i, sec in enumerate(sections):
        for j, other in enumerate(sections):
            if i == j:
                continue
            s = (other.samples - sec.centre) @ sec.normal
            if (s.min() <= 1e-6) if j > i else (s.max() >= -1e-6):
                raise ValueError(
                    f"the planes of '{sec.label}' and '{other.label}' cross inside the sections, "
                    "or the loft doubles back; move or turn them so each is ahead of the one before")

    for i, sec in enumerate(sections):
        if i:
            before = sections[i - 1]
            x = before.x - sec.normal * float(before.x @ sec.normal)
            if np.linalg.norm(x) < _MIN_PROJECTED_AXIS:
                turn = FreeCAD.Rotation(FreeCAD.Vector(*before.normal), FreeCAD.Vector(*sec.normal))
                x = _vec(turn.multVec(FreeCAD.Vector(*before.x)))
                x = x - sec.normal * float(x @ sec.normal)
        else:
            x = sec.x - sec.normal * float(sec.x @ sec.normal)
        sec.x = _unit(x)
        sec.y = np.cross(sec.normal, sec.x)
        frame = FreeCAD.Placement(FreeCAD.Matrix(
            sec.x[0], sec.y[0], sec.normal[0], sec.centre[0],
            sec.x[1], sec.y[1], sec.normal[1], sec.centre[1],
            sec.x[2], sec.y[2], sec.normal[2], sec.centre[2],
            0.0, 0.0, 0.0, 1.0))
        segs = even_odd_segments([spline_segments_in_placement(s, frame) for s in sec.loops])
        if not segs:
            raise ValueError(f"'{sec.label}' has no usable segments")
        sec.profile = Sdf2dBezierCurve(segs)
    return sections


def loft_field(splines_per_section, smooth=False) -> "SdfLoftField":
    """The SdfLoftField through `splines_per_section`; raises as loft_sections."""
    return SdfLoftField(loft_sections(splines_per_section), smooth)


class SdfLoftField(SdfField):
    """A solid through LoftSections; `smooth` blends centres and distances by Catmull-Rom (an
    end section's missing neighbour is extrapolated, so two sections stay straight)."""

    def __init__(self, sections, smooth=False):
        super().__init__()
        self.sections = list(sections)
        self.smooth = bool(smooth)
        self._box = self._compute_box()
        self._lipschitz = self._sample_lipschitz()

    def _weights(self, i, t):
        """[(section index, weight)] of span `i` at `t` (a number or an array)."""
        if not self.smooth:
            return [(i, 1.0 - t), (i + 1, t)]
        t2 = t * t
        t3 = t2 * t
        w0 = 0.5 * (-t3 + 2.0 * t2 - t)
        w1 = 0.5 * (3.0 * t3 - 5.0 * t2 + 2.0)
        w2 = 0.5 * (-3.0 * t3 + 4.0 * t2 + t)
        w3 = 0.5 * (t3 - t2)
        out = []
        if i == 0:
            w1, w2 = w1 + 2.0 * w0, w2 - w0
        else:
            out.append((i - 1, w0))
        if i + 2 > len(self.sections) - 1:
            w2, w1 = w2 + 2.0 * w3, w1 - w3
        else:
            out.append((i + 2, w3))
        return out + [(i, w1), (i + 1, w2)]

    def _planes(self, P):
        """(m, n) signed distances of points P to every section plane."""
        return np.stack([(P - s.centre) @ s.normal for s in self.sections], axis=1)

    def _values(self, P):
        S = self._planes(P)
        n = len(self.sections)
        passed = S[:, 1:] <= 0.0
        span = np.where(passed.any(axis=1), passed.argmax(axis=1), n - 2)
        f = np.empty(len(P))
        for i in range(n - 1):
            m = np.nonzero(span == i)[0]
            if not len(m):
                continue
            a, b = S[m, i], S[m, i + 1]
            t = np.clip(a / np.maximum(a - b, 1e-6), 0.0, 1.0)[:, None]
            first, second = self.sections[i], self.sections[i + 1]
            weights = self._weights(i, t)
            q = P[m] - sum(w * self.sections[k].centre for k, w in weights)
            x = first.x + (second.x - first.x) * t
            y = first.y + (second.y - first.y) * t
            x /= np.linalg.norm(x, axis=1)[:, None]
            y /= np.linalg.norm(y, axis=1)[:, None]
            uv = np.column_stack([(q * x).sum(axis=1), (q * y).sum(axis=1)])
            f[m] = sum(w[:, 0] * self.sections[k].profile.evaluate_2d_grid(uv) for k, w in weights)
        cap = np.maximum(-S[:, 0], S[:, -1])
        return (np.minimum(np.maximum(f, cap), 0.0)
                + np.hypot(np.maximum(f, 0.0), np.maximum(cap, 0.0)))

    def evaluate(self, point: FreeCAD.Vector) -> float:
        return float(self._values(np.array([[point.x, point.y, point.z]], dtype=np.float64))[0])

    def evaluate_grid(self, points: np.ndarray) -> np.ndarray:
        P = np.asarray(points, dtype=np.float64).reshape((-1, 3))
        return self._values(P).astype(np.float32)

    def to_glsl(self, ctx, point_var="p"):
        n = len(self.sections)
        name = ctx.get_unique_name("sdf_loft")
        c, nrm, x, y = ([ctx.uniform("vec3", getattr(s, key).tolist()) for s in self.sections]
                        for key in ("centre", "normal", "x", "y"))
        # One 2D helper a section; a span calls only its own sections' helpers.
        dist = [s.profile.to_glsl_2d(ctx, "uv") for s in self.sections]

        lines = [f"float {name}(vec3 p) {{"]
        lines += [f"    float s{i} = dot(p - {c[i]}, {nrm[i]});" for i in range(n)]
        lines.append("    float f = 0.0;")
        for i in range(n - 1):
            if n > 2:
                head = (f"if (s{i + 1} <= 0.0) {{" if i == 0 else
                        f"}} else if (s{i + 1} <= 0.0) {{" if i < n - 2 else "} else {")
                lines.append("    " + head)
            j = i + 1
            body = [f"float t = clamp(s{i} / max(s{i} - s{j}, 1e-6), 0.0, 1.0);"]
            if self.smooth:
                body += [
                    "float t2 = t * t;",
                    "float t3 = t2 * t;",
                    "float w0 = 0.5 * (-t3 + 2.0 * t2 - t);",
                    "float w1 = 0.5 * (3.0 * t3 - 5.0 * t2 + 2.0);",
                    "float w2 = 0.5 * (-3.0 * t3 + 4.0 * t2 + t);",
                    "float w3 = 0.5 * (t3 - t2);",
                ]
                if i == 0:
                    body += ["w1 = w1 + 2.0 * w0;", "w2 = w2 - w0;"]
                if i + 2 > n - 1:
                    body += ["w2 = w2 + 2.0 * w3;", "w1 = w1 - w3;"]
                terms = [(j, "w2"), (i, "w1")]
                if i > 0:
                    terms.append((i - 1, "w0"))
                if i + 2 <= n - 1:
                    terms.append((i + 2, "w3"))
                body.append("vec3 q = p - (" + " + ".join(f"{w} * {c[k]}" for k, w in terms) + ");")
                value = " + ".join(f"{w} * {dist[k]}" for k, w in terms)
            else:
                body.append(f"vec3 q = p - mix({c[i]}, {c[j]}, t);")
                value = f"mix({dist[i]}, {dist[j]}, t)"
            body.append(f"vec2 uv = vec2(dot(q, normalize(mix({x[i]}, {x[j]}, t))), "
                        f"dot(q, normalize(mix({y[i]}, {y[j]}, t))));")
            body.append(f"f = {value};")
            lines += [("        " if n > 2 else "    ") + line for line in body]
        if n > 2:
            lines.append("    }")
        lines += [
            f"    float cap = max(-s0, s{n - 1});",
            "    return min(max(f, cap), 0.0) + length(max(vec2(f, cap), 0.0));",
            "}",
        ]
        ctx.add_custom_helper(name, "\n".join(lines))
        return f"{name}({point_var})"

    def _compute_box(self):
        """(lo, hi) numpy: every span's slice at _BBOX_STEPS values of t, its corners those of
        the 2D box of the sections that shape it."""
        found = []
        for i in range(len(self.sections) - 1):
            first, second = self.sections[i], self.sections[i + 1]
            boxes = np.array([self.sections[k].profile.bbox_2d()
                              for k, _w in self._weights(i, 0.5)])
            lo, hi = boxes[:, :2].min(axis=0), boxes[:, 2:].max(axis=0)
            if self.smooth:
                pad = _SMOOTH_PAD * np.linalg.norm(hi - lo)
                lo, hi = lo - pad, hi + pad
            for t in np.linspace(0.0, 1.0, _BBOX_STEPS):
                centre = sum(w * self.sections[k].centre for k, w in self._weights(i, t))
                x = _unit(first.x + (second.x - first.x) * t)
                y = _unit(first.y + (second.y - first.y) * t)
                plane_n = first.normal + (second.normal - first.normal) * t
                offset = ((1.0 - t) * (first.normal @ first.centre)
                          + t * (second.normal @ second.centre))
                A = np.array([x, y, plane_n])
                for u in (lo[0], hi[0]):
                    for v in (lo[1], hi[1]):
                        if abs(np.linalg.det(A)) > 1e-6:
                            found.append(np.linalg.solve(A, [u + centre @ x, v + centre @ y, offset]))
                        else:
                            found.append(centre + u * x + v * y)
        found = np.array(found)
        lo, hi = found.min(axis=0), found.max(axis=0)
        pad = 0.01 * np.linalg.norm(hi - lo)
        return lo - pad, hi + pad

    def bounding_box(self):
        lo, hi = self._box
        return FreeCAD.Vector(*lo.tolist()), FreeCAD.Vector(*hi.tolist())

    def _sample_lipschitz(self):
        """1.1 times the steepest forward difference on a grid around the solid, at least 1.
        Points near where two section planes meet, away from the solid, are left out: the
        value jumps there and is positive."""
        lo, hi = self._box
        pad = 0.1 * np.linalg.norm(hi - lo)
        axes = [np.linspace(lo[k] - pad, hi[k] + pad, _LIPSCHITZ_GRID) for k in range(3)]
        P = np.stack(np.meshgrid(*axes, indexing="ij"), axis=-1).reshape((-1, 3))
        gap = min(float(np.abs((b.samples - a.centre) @ a.normal).min())
                  for i in range(len(self.sections) - 1)
                  for a, b in (self.sections[i:i + 2], self.sections[i:i + 2][::-1]))
        S = self._planes(P)
        P = P[(S[:, :-1] - S[:, 1:] >= 0.5 * gap).all(axis=1)]
        if not len(P):
            return 1.0
        h = 1e-3 * np.linalg.norm(hi - lo)
        base = self._values(P)
        square = sum((self._values(P + h * np.eye(3)[k]) - base) ** 2 for k in range(3))
        return max(1.0, 1.1 * float(np.sqrt(square.max())) / h)

    def lipschitz(self) -> float:
        return self._lipschitz
