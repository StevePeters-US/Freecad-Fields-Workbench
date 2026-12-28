# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import math
import numpy as np
from .sdf2d_field import Sdf2dField


# Shared GLSL helpers — registered once per shader compile via add_custom_helper (deduped by name).

# Tolerances, all in GLSL float32:
# - 1e-10, Newton denominator guard (`sd_cubic_bez_2d`, and the CPU's `_dist_sq`): skips the step when dot(dB,dB) + dot(B-p,dB2) vanishes at a collinear or
#   stationary point.
# - 1e-6, slack of the per-segment y-range gate `to_glsl_2d` emits. Only a shortcut: the winding
#   decides by itself.
# `sd_cubic_winding` has none on purpose. It used to solve the cubic and test the root against
# windows (degenerate cubic, horizontal tangent, end of the interval); each window was right for
# one size of profile and flipped whole scan lines on another, four times over.

#: A curve of more segments than this is read from a buffer in a loop. Unrolled, each segment
#: takes six uniforms and its own copy of two functions: a five-letter word (about 130) was
#: 30,000 instructions, which the driver refused to link. Short ones stay unrolled: alike parts
#: then share one program, and an unchanged one is recognised (`_same_volume` skips buffers).
MAX_UNROLLED_SEGMENTS = 32

_GLSL_CUBIC_BEZ_2D = """
float sd_cubic_bez_2d(vec2 p, vec2 a, vec2 b, vec2 c, vec2 d) {
    float md = 1e18;
    for (int i = 0; i <= 6; i++) {
        float t = float(i) / 6.0;
        for (int j = 0; j < 2; j++) {
            float s = 1.0 - t;
            vec2 B   = s*s*s*a + 3.0*s*s*t*b + 3.0*s*t*t*c + t*t*t*d;
            vec2 dB  = 3.0*(s*s*(b-a) + 2.0*s*t*(c-b) + t*t*(d-c));
            vec2 dB2 = 6.0*(s*(c - 2.0*b + a) + t*(d - 2.0*c + b));
            float denom = dot(dB, dB) + dot(B - p, dB2);
            if (abs(denom) > 1e-10) t = clamp(t - dot(B-p, dB) / denom, 0.0, 1.0);
        }
        float s = 1.0 - t;
        vec2 B = s*s*s*a + 3.0*s*s*t*b + 3.0*s*t*t*c + t*t*t*d;
        md = min(md, dot(B-p, B-p));
    }
    return sqrt(md);
}
"""

_GLSL_CUBIC_WINDING = """
// Signed crossings of the ray from p towards +x with one cubic. The segment is cut where it turns
// in y, and each piece is crossed exactly when lower y <= p.y < upper y. The ends compare with the
// control points themselves, which neighbouring segments share, so a corner is counted by one of
// them whatever the rounding. The root is only needed to tell left from right.
int sd_cubic_winding(vec2 p, vec2 a, vec2 b, vec2 c, vec2 d) {
    if (max(max(a.x, b.x), max(c.x, d.x)) <= p.x) return 0;
    bool all_right = min(min(a.x, b.x), min(c.x, d.x)) > p.x;
    // B_y(t) - a.y = ((ca*t + cb)*t + cc)*t
    float ca = (d.y - a.y) + 3.0*(b.y - c.y);
    float cb = 3.0*((a.y - b.y) + (c.y - b.y));
    float cc = 3.0*(b.y - a.y);
    float t1 = 0.0, t2 = 1.0;
    float disc = cb*cb - 3.0*ca*cc;
    if (disc > 0.0) {
        float q = -(cb + (cb < 0.0 ? -1.0 : 1.0) * sqrt(disc));
        float u = (ca != 0.0) ? q / (3.0*ca) : 0.0;
        float v = (q != 0.0) ? cc / q : 0.0;
        t1 = clamp(min(u, v), 0.0, 1.0);
        t2 = clamp(max(u, v), 0.0, 1.0);
    }
    int w = 0;
    float s0 = 0.0, y0 = a.y;
    for (int k = 0; k < 3; k++) {
        float s1 = (k == 0) ? t1 : (k == 1) ? t2 : 1.0;
        float y1 = (s1 >= 1.0) ? d.y : (s1 <= 0.0) ? a.y : a.y + ((ca*s1 + cb)*s1 + cc)*s1;
        bool up = y0 <= p.y && p.y < y1;
        bool down = y1 <= p.y && p.y < y0;
        if (up || down) {
            bool right = all_right;
            if (!right) {
                float lo = s0, hi = s1;
                float t = mix(s0, s1, clamp((p.y - y0) / (y1 - y0), 0.0, 1.0));
                for (int i = 0; i < 12; i++) {
                    float f = ((ca*t + cb)*t + cc)*t + (a.y - p.y);
                    if ((f < 0.0) == up) lo = t; else hi = t;
                    float slope = (3.0*ca*t + 2.0*cb)*t + cc;
                    float n = (slope != 0.0) ? t - f / slope : -1.0;
                    t = (n >= lo && n <= hi) ? n : 0.5*(lo + hi);
                }
                float s = 1.0 - t;
                right = s*s*s*a.x + 3.0*s*s*t*b.x + 3.0*s*t*t*c.x + t*t*t*d.x > p.x;
            }
            if (right) w += up ? 1 : -1;
        }
        s0 = s1;
        y0 = y1;
    }
    return w;
}
"""


def _bezier(t, a, b, c, d):
    """Cubic Bezier points for t of any shape; control points broadcast on the last axis."""
    s = 1.0 - t
    return ((s**3)[..., None] * a + (3.0 * s**2 * t)[..., None] * b
            + (3.0 * s * t**2)[..., None] * c + (t**3)[..., None] * d)


def _power(a, b, c, d):
    """Coefficients (t^3, t^2, t, 1) of one coordinate of a cubic."""
    return (d - a) + 3.0 * (b - c), 3.0 * ((a - b) + (c - b)), 3.0 * (b - a), a


def _monotone_pieces(a, b, c, d):
    """The cubic cut where it turns in y: [(x coefficients, y coefficients, t0, t1, y0, y1, x_lo,
    x_hi)]. The end heights are the control points' own, which neighbouring segments share;
    [x_lo, x_hi] is the whole segment's control box, so it holds the piece."""
    cx, cy = (_power(*(float(q[k]) for q in (a, b, c, d))) for k in (0, 1))
    ts = [0.0]
    disc = cy[1] * cy[1] - 3.0 * cy[0] * cy[2]
    if disc > 0.0:
        q = -(cy[1] + math.copysign(math.sqrt(disc), cy[1]))
        roots = [q / (3.0 * cy[0])] if cy[0] != 0.0 else []
        roots += [cy[2] / q] if q != 0.0 else []
        ts += sorted(r for r in roots if 0.0 < r < 1.0)
    ts.append(1.0)
    height = [float(a[1])] + [((cy[0] * t + cy[1]) * t + cy[2]) * t + cy[3] for t in ts[1:-1]] + [float(d[1])]
    xs = [float(q[0]) for q in (a, b, c, d)]
    return [(cx, cy, ts[i], ts[i + 1], height[i], height[i + 1], min(xs), max(xs))
            for i in range(len(ts) - 1)]


class Sdf2dBezierCurve(Sdf2dField):
    """
    Exact signed distance to a closed 2D cubic Bezier curve.
    segments: list of (p0, p1, p2, p3), each point (x, y), in order around the curve.
    """

    def __init__(self, segments: list):
        self.segments = [
            tuple(tuple(float(c) for c in pt) for pt in seg)
            for seg in segments
        ]
        self._cached = None         # _tables()

    def evaluate_2d(self, x: float, y: float) -> float:
        if not self.segments:
            return math.inf
        return float(self._signed(np.array([[x, y]], dtype=np.float64))[0])

    def evaluate_2d_grid(self, pts: np.ndarray) -> np.ndarray:
        """Signed distance for (n, 2) points, as float32."""
        n = len(pts)
        if n == 0 or not self.segments:
            return np.full(n, np.inf, dtype=np.float32)
        P = np.asarray(pts, dtype=np.float64).reshape((-1, 2))
        out = np.empty(n, dtype=np.float32)
        for lo in range(0, n, self._CHUNK):         # bounds the size of the temporaries
            out[lo:lo + self._CHUNK] = self._signed(P[lo:lo + self._CHUNK])
        return out

    N_SEEDS = 7          # Newton starts per segment, evenly spaced in t
    N_KEEP = 3           # of which a point tries the nearest ones
    N_NEWTON = 4
    _CHUNK = 20000

    def _signed(self, P):
        """Signed distance of (m, 2) float64 points."""
        return np.where(self._winding(P) != 0, -1.0, 1.0) * np.sqrt(self._dist_sq(P))

    def _tables(self):
        """What both halves need of the segments, built once: the control points, the seeds on
        the curve, the segments' boxes and the pieces between the turns in y."""
        if self._cached is None:
            S = np.asarray(self.segments, dtype=np.float64)             # (K, 4, 2)
            t = np.linspace(0.0, 1.0, self.N_SEEDS)
            seeds = _bezier(t[None, :], *(S[:, i][:, None, :] for i in range(4)))   # (K, N, 2)
            pieces = [pc for seg in S for pc in _monotone_pieces(*seg)]
            self._cached = (S, t, seeds, S.min(axis=1), S.max(axis=1), pieces)
        return self._cached

    def _dist_sq(self, P):
        """Squared distance. A segment is only searched where its control box is nearer than the
        nearest seed of any segment, and only from its own nearest seeds."""
        S, t_seed, seeds, lo, hi, _pieces = self._tables()
        k, m = len(S), len(P)
        d2 = ((P[:, None, None, :] - seeds[None]) ** 2).sum(-1)         # (m, K, N)
        best = d2.min(axis=(1, 2))
        gap = np.maximum(np.maximum(lo[None] - P[:, None], P[:, None] - hi[None]), 0.0)
        i_pt, i_seg = np.nonzero((gap ** 2).sum(-1) < best[:, None])
        if len(i_pt) == 0:
            return best
        near = np.argpartition(d2[i_pt, i_seg], self.N_KEEP - 1, axis=1)[:, :self.N_KEEP]
        t = t_seed[near]                                                 # (pairs, KEEP)
        q = P[i_pt][:, None, :]
        a, b, c, d = (S[i_seg, i][:, None, :] for i in range(4))
        found = np.full(len(i_pt), np.inf)
        for _ in range(self.N_NEWTON):
            s = 1.0 - t
            dB = 3.0 * ((s * s)[..., None] * (b - a) + (2.0 * s * t)[..., None] * (c - b)
                        + (t * t)[..., None] * (d - c))
            dBdB = (dB * dB).sum(-1)
            off = _bezier(t, a, b, c, d) - q
            step = np.where(dBdB > 1e-10, (off * dB).sum(-1) / np.where(dBdB > 1e-10, dBdB, 1.0), 0.0)
            t = np.clip(t - step, 0.0, 1.0)
            found = np.minimum(found, ((_bezier(t, a, b, c, d) - q) ** 2).sum(-1).min(axis=1))
        np.minimum.at(best, i_pt, found)
        return best

    def _winding(self, P):
        """Winding number, by the same rule as the shader's `sd_cubic_winding`: a piece that only
        rises or falls in y is crossed when lower y <= p.y < upper y. The crossing's x is solved
        for only where the piece's own box leaves it open."""
        px, py = P[:, 0], P[:, 1]
        w = np.zeros(len(P), dtype=np.int64)
        for cx, cy, t0, t1, y0, y1, x_lo, x_hi in self._tables()[5]:
            if y0 == y1:
                continue
            up = y1 > y0
            hit = np.nonzero((min(y0, y1) <= py) & (py < max(y0, y1)) & (px < x_hi))[0]
            if len(hit) == 0:
                continue
            right = px[hit] < x_lo
            open_ = np.nonzero(~right)[0]
            if len(open_):
                y = py[hit[open_]]
                lo, hi = np.full(len(y), t0), np.full(len(y), t1)
                t = t0 + (t1 - t0) * (y - y0) / (y1 - y0)
                for _ in range(12):
                    f = ((cy[0] * t + cy[1]) * t + cy[2]) * t + cy[3] - y
                    left = (f < 0.0) == up
                    lo, hi = np.where(left, t, lo), np.where(left, hi, t)
                    slope = (3.0 * cy[0] * t + 2.0 * cy[1]) * t + cy[2]
                    nt = np.where(slope != 0.0, t - f / np.where(slope != 0.0, slope, 1.0), -1.0)
                    t = np.where((nt >= lo) & (nt <= hi), nt, 0.5 * (lo + hi))
                right[open_] = ((cx[0] * t + cx[1]) * t + cx[2]) * t + cx[3] > px[hit[open_]]
            w[hit[right]] += 1 if up else -1
        return w

    def bbox_2d(self):
        xs, ys = [], []
        for seg in self.segments:
            for pt in seg:
                xs.append(pt[0])
                ys.append(pt[1])
        return min(xs), min(ys), max(xs), max(ys)

    def ssbo_packer(self, _name) -> np.ndarray:
        """The segments as RingSeg records (glsl_compiler), for a curve too long to unroll."""
        return np.ascontiguousarray(
            [[c for p in seg for c in (p[0], p[1])] for seg in self.segments], dtype=np.float32)

    def to_glsl_2d(self, ctx, pvar: str = "q") -> str:
        ctx.add_custom_helper("sd_cubic_bez_2d", _GLSL_CUBIC_BEZ_2D)
        ctx.add_custom_helper("sd_cubic_winding", _GLSL_CUBIC_WINDING)

        func_name = ctx.get_unique_name("sdf_bezier")
        if len(self.segments) > MAX_UNROLLED_SEGMENTS:
            segs = ctx.ssbo("curve_segs", self, struct_type="RingSeg")
            count = ctx.uniform("int", len(self.segments))
            ctx.add_custom_helper(func_name, f"""float {func_name}(vec2 p) {{
    float d = 1e18;
    int w = 0;
    for (int i = 0; i < {count}; ++i) {{
        vec2 a = {segs}[i].ab.xy, b = {segs}[i].ab.zw, c = {segs}[i].cd.xy, e = {segs}[i].cd.zw;
        vec2 lo = min(min(a, b), min(c, e)), hi = max(max(a, b), max(c, e));
        if (length(p - clamp(p, lo, hi)) < d) d = min(d, sd_cubic_bez_2d(p, a, b, c, e));
        if (p.y >= lo.y - 1e-6 && p.y <= hi.y + 1e-6) w += sd_cubic_winding(p, a, b, c, e);
    }}
    return (w == 0 ? 1.0 : -1.0) * d;
}}""")
            return f"{func_name}({pvar})"

        lines = [f"float {func_name}(vec2 p) {{"]
        lines.append("    float d = 1e18;")
        lines.append("    int w = 0;")
        lines.append("    float d_aabb;")

        for k, (p0, p1, p2, p3) in enumerate(self.segments):
            xs = [p0[0], p1[0], p2[0], p3[0]]
            ys = [p0[1], p1[1], p2[1], p3[1]]
            ua = ctx.uniform("vec2", [p0[0], p0[1]])
            ub = ctx.uniform("vec2", [p1[0], p1[1]])
            uc = ctx.uniform("vec2", [p2[0], p2[1]])
            ud = ctx.uniform("vec2", [p3[0], p3[1]])
            ulo = ctx.uniform("vec2", [min(xs), min(ys)])
            uhi = ctx.uniform("vec2", [max(xs), max(ys)])
            lines.append(f"    {{ vec2 a{k}={ua}, b{k}={ub}, c{k}={uc}, d{k}={ud};")
            lines.append(f"      vec2 cl{k} = clamp(p, {ulo}, {uhi});")
            lines.append(f"      d_aabb = length(p - cl{k});")
            lines.append(f"      if (d_aabb < d) d = min(d, sd_cubic_bez_2d(p, a{k}, b{k}, c{k}, d{k}));")
            lines.append(f"      if (p.y >= {ulo}.y - 1e-6 && p.y <= {uhi}.y + 1e-6)")
            lines.append(f"          w += sd_cubic_winding(p, a{k}, b{k}, c{k}, d{k}); }}")

        lines.append("    return (w == 0 ? 1.0 : -1.0) * d;")
        lines.append("}")

        ctx.add_custom_helper(func_name, "\n".join(lines))
        return f"{func_name}({pvar})"
