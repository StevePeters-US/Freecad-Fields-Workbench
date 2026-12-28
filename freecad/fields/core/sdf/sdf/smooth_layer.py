# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/sdf/sdf/smooth_layer.py

A shape with places on it smoothed: everything under the Smooth brush is relaxed, the strokes, what
they stand on and the join between them. Away from those places the shape is as it was, formula and
all.

`SmoothGrid` holds, in voxels, the smoothed distance and how much it counts. Both are soft, so a coarse
grid draws them without steps. It is made from the shape and the list of dabs, so nothing but the
dabs is stored: undo, copy and save are the graph's own, and an edit to the shape below is
smoothed again.
"""
import FreeCAD
import numpy as np
from scipy.ndimage import distance_transform_edt, gaussian_filter, map_coordinates

from freecad.fields.core.sdf.sdf.voxel_field import FINE_HELPER, _GLSL_FINE
from freecad.fields.core.sdf.sdf_field import SdfField

#: One dab is a row of float32: its centre and radius, mm, and its strength, 0 to 1.
COLUMNS = 5
#: Blur width of a dab at full strength, a part of its radius, and the part of the radius that is smoothed
#: in full. One pass of the default brush leaves 2.5 mm of its own 7.4 mm stroke, two leave 0.9.
BLUR, CORE = 0.55, 0.6
#: How much of what a blur takes off a rounded shape is put back. At 1 that pass takes 0.75 mm off the
#: 33 mm ball under the stroke; at 0.7, 2 mm.
KEEP = 1.0
#: Distances farther than this many radii from the surface are cut off.
FARTHEST = 1.5
#: Where a dab counts for this much the smoothed distance alone is the shape; it fades in below that.
FULL = 0.35
#: Voxels to a blur width, wished for, and the fewest and most a grid is used with.
FINENESS, COARSEST, FINEST = 2.5, 1.5, 6.0
#: Voxels of a grid at most: a larger one is made coarser.
MAX_VOXELS = 3.0e6
#: Voxels a grid is made larger by than it has to be, on each side, when a stroke makes it grow.
SLACK = 12


def dab_row(centre, radius, strength):
    return np.array([centre[0], centre[1], centre[2], radius, min(max(float(strength), 0.0), 1.0)], dtype=np.float32)


def voxel_for(radius):
    """The voxel of a new grid for dabs of `radius`, mm."""
    return BLUR * float(radius) / FINENESS


def fits(voxel, radius):
    """True when a grid of this `voxel` can take dabs of `radius`."""
    return COARSEST <= BLUR * float(radius) / float(voxel) <= FINEST


def _step(x, a, b):
    """GLSL's smoothstep(a, b, x)."""
    t = np.clip((x - a) / (b - a), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _reach(voxel, radius):
    """How far from its centre a dab reads the grid, mm: its ball and two blurs, one after the other."""
    return radius + 2.0 * (3.0 * BLUR * radius + voxel)


def _true_within(field):
    """How far from the surface the values of `field` are distances: a sculpt layer in it only
    promises them near, and less than the distance beyond."""
    from freecad.fields.core.sdf.sdf.dab_layer import SdfDabLayerField
    near = np.inf
    if isinstance(field, SdfDabLayerField):
        near = field.index.reach
    elif isinstance(field, SdfSmoothedField):
        near = 0.7 * field.grid.cap
    return min([near] + [_true_within(f) for f in vars(field).values() if isinstance(f, SdfField)])


class SmoothGrid:
    """The dabs `rows` applied to `source` one after the other, in voxels `voxel` wide whose corners
    are at whole multiples of it, so a grid grown by a stroke equals one made at once. `lo`: the
    first corner's numbers. `now`, `weight` (nx, ny, nz): the smoothed distance (the source's own
    where nothing is) and how much was done there, 0 to 1. `cap`: what `now` is right up to. Never
    changed once made."""

    def __init__(self, source, rows, voxel):
        self.voxel, self.rows = float(voxel), np.zeros((0, COLUMNS), dtype=np.float32)
        self.lo, self.now, self.weight = np.zeros(3, dtype=int), None, None
        self.true_within, self.cap = _true_within(source), np.inf
        self._apply(source, np.asarray(rows, dtype=np.float32).reshape(-1, COLUMNS), 0)

    @classmethod
    def blank(cls, radius):
        """A grid that smooths nothing: a shape with it has the shader of one that is smoothed."""
        out = object.__new__(cls)
        nothing = np.zeros((4, 4, 4), dtype=np.float32)
        out.__dict__.update(voxel=voxel_for(radius), rows=dab_row((0.0, 0.0, 0.0), radius, 0.0)[None],
                            lo=np.zeros(3, dtype=int), now=nothing, weight=nothing, true_within=radius, cap=radius)
        return out

    def added(self, source, rows):
        """This grid with `rows` applied too. A coarser one when it would get too large."""
        rows = np.asarray(rows, dtype=np.float32).reshape(-1, COLUMNS)
        out = object.__new__(SmoothGrid)
        out.__dict__.update(self.__dict__)
        if self.now is not None:
            out.now, out.weight = self.now.copy(), self.weight.copy()
        out._apply(source, rows, SLACK)
        return out

    def _apply(self, source, rows, slack):
        if not len(rows):
            return
        every = np.vstack([self.rows, rows])
        if not self._cover(source, rows, slack):
            fresh = SmoothGrid(source, every, 1.4 * self.voxel)
            self.__dict__.update(fresh.__dict__)
            return
        for row in rows:
            self._dab(row[:3].astype(float), float(row[3]), float(row[4]))
        self.rows = every

    def _cover(self, source, rows, slack):
        """Make the grid hold all that `rows` read. False when it would have too many voxels."""
        r = np.array([_reach(self.voxel, q) for q in rows[:, 3]])[:, None]
        lo = np.floor((rows[:, :3] - r).min(axis=0) / self.voxel).astype(int) - 1
        hi = np.ceil((rows[:, :3] + r).max(axis=0) / self.voxel).astype(int) + 2
        old = None
        if self.now is not None:
            old = (self.lo, self.lo + self.now.shape)
            if (lo >= old[0]).all() and (hi <= old[1]).all():
                return True
            lo = np.where(lo < old[0], lo - slack, old[0])
            hi = np.where(hi > old[1], hi + slack, old[1])
        if np.prod((hi - lo).astype(float)) > MAX_VOXELS:
            return False
        new = np.ones(tuple(hi - lo), dtype=bool)
        if old is not None:
            here = tuple(slice(a, b) for a, b in zip(old[0] - lo, old[1] - lo))
            new[here] = False
        now, weight = np.empty(new.shape, dtype=np.float32), np.zeros(new.shape, dtype=np.float32)
        now[new] = _values(source, (np.argwhere(new) + lo) * self.voxel)
        if old is not None:
            now[here], weight[here] = self.now, self.weight
        self.lo, self.now, self.weight = lo, now, weight
        return True

    def _dab(self, centre, radius, strength):
        reach, sigma = _reach(self.voxel, radius), BLUR * radius / self.voxel
        a = np.floor((centre - reach) / self.voxel).astype(int) - self.lo
        b = np.ceil((centre + reach) / self.voxel).astype(int) + 1 - self.lo
        block = tuple(slice(i, j) for i, j in zip(a, b))
        w, now = self.weight[block], self.now[block]
        cap = FARTHEST * radius
        self.cap = min(self.cap, cap)
        right = np.clip(self._distances(now), -cap, cap)
        soft = gaussian_filter(right, sigma, mode="nearest", truncate=3.0)
        soft += KEEP * (soft - gaussian_filter(soft, sigma, mode="nearest", truncate=3.0))
        x, y, z = ((np.arange(i, j) + o) * self.voxel - c for i, j, o, c in zip(a, b, self.lo, centre))
        far = np.sqrt(x[:, None, None] ** 2 + y[None, :, None] ** 2 + z[None, None, :] ** 2) / radius
        k = np.clip((1.0 - far) / (1.0 - CORE), 0.0, 1.0)
        much = strength * k * k * (3.0 - 2.0 * k)
        now += much * (soft - now)
        w += much - w * much

    def _distances(self, now):
        """`now` with what is too far off to be right (`_true_within`) measured from what is right."""
        near = np.abs(now) < 0.9 * self.true_within
        if near.all() or not near.any():
            return now
        far, at = distance_transform_edt(~near, return_indices=True)
        return np.where(near, now, np.sign(now) * (far * self.voxel + np.abs(now[tuple(at)])))

    def boxes(self, rows=None):
        """(lo, hi), each (n, 3): the box round each dab."""
        rows = self.rows if rows is None else rows
        return rows[:, :3] - rows[:, 3:4], rows[:, :3] + rows[:, 3:4]


def _values(source, points):
    """`source` at `points`, on the graphics card when that is quicker and there is one."""
    from freecad.fields.core.sdf.field_eval import eval_grid
    return np.asarray(eval_grid(source, points.astype(np.float32)), dtype=np.float32)


class SdfSmoothedField(SdfField):
    """`source` with the dabs of `grid` (a SmoothGrid of it) smoothed."""

    def __init__(self, source, grid):
        super().__init__()
        self.source, self.grid = source, grid

    def evaluate_grid(self, points):
        g, points = self.grid, np.asarray(points).reshape(-1, 3)
        at = points.astype(np.float64) / g.voxel - g.lo
        inside = np.nonzero(((at >= 0.0) & (at <= np.array(g.now.shape) - 1.0)).all(axis=1))[0]
        if not len(inside):
            return np.asarray(self.source.evaluate_grid(points), dtype=np.float32)
        coords = at[inside].T
        w = _step(map_coordinates(g.weight, coords, order=3, prefilter=False, mode="nearest"), 0.0, FULL)
        now = map_coordinates(self._clipped(), coords, order=3, prefilter=False, mode="nearest")
        # Smoothed in full, the grid alone is the shape: what is under it need not be asked.
        ask = np.ones(len(points), dtype=bool)
        ask[inside] = (w < 1.0) | (np.abs(now) > 0.7 * g.cap)
        v = np.zeros(len(points))
        if ask.any():
            v[ask] = self.source.evaluate_grid(points[ask])
        # Farther off than the grid is right, the shape's own distance, when that is on the same side.
        side = np.where(now < 0.0, -1.0, 1.0)
        far = side * np.maximum(np.abs(now), side * v[inside])
        now += _step(np.abs(now), 0.7 * g.cap, 0.95 * g.cap) * (far - now)
        v[inside] += w * (now - v[inside])
        return v.astype(np.float32)

    def evaluate(self, point):
        return float(self.evaluate_grid(np.array([[point.x, point.y, point.z]]))[0])

    def gradient(self, point, h=1e-3):
        g = self.gradient_grid(np.array([[point.x, point.y, point.z]], dtype=np.float64), max(h, 1e-3))[0]
        return FreeCAD.Vector(*(float(c) for c in g))

    def _clipped(self):
        """The smoothed distances up to where they are right."""
        return np.clip(self.grid.now, -self.grid.cap, self.grid.cap)

    # -- bounds ------------------------------------------------------------------------

    def bounding_box(self):
        lo, hi = self.source.bounding_box()
        more = 0.1 * float(self.grid.rows[:, 3].max())
        out = FreeCAD.Vector(more, more, more)
        return lo - out, hi + out

    def smoothed_boxes(self, most=64):
        """At most `most` boxes that hold all that is smoothed."""
        a, b = self.grid.boxes()
        return [(tuple(float(c) for c in a[p].min(axis=0)), tuple(float(c) for c in b[p].max(axis=0)))
                for p in np.array_split(np.arange(len(a)), min(most, len(a)))]

    def lipschitz(self):
        return self.source.lipschitz() + 0.5

    def scan_bound(self, h):
        return max(self.source.scan_bound(h), super().scan_bound(h))

    def changed_region(self, prev):
        """The box round the dabs only one of the two has; None when it can't be told. `prev` may be the
        shape as it was before it was smoothed."""
        from freecad.fields.core.sdf.sdf_composer import no_region
        if prev is self.source:
            return self._box_of(self.grid.rows)
        if type(prev) is not type(self) or prev.source is not self.source or prev.grid.voxel != self.grid.voxel:
            return None
        rows, old = self.grid.rows, prev.grid.rows
        n = min(len(rows), len(old))
        differ = np.nonzero((rows[:n] != old[:n]).any(axis=1))[0]
        same = int(differ[0]) if len(differ) else n
        left = np.vstack([rows[same:], old[same:]])
        return self._box_of(left) if len(left) else no_region()

    def _box_of(self, rows):
        a, b = self.grid.boxes(rows)
        more = 2.0 * self.grid.voxel
        return (FreeCAD.Vector(*(float(c) - more for c in a.min(axis=0))),
                FreeCAD.Vector(*(float(c) + more for c in b.max(axis=0))))

    def max_erosion(self):
        return self.source.max_erosion()

    def _eroded_impl(self, distance):
        core = self.source.eroded(distance)
        if core is None:
            return None
        grid = object.__new__(SmoothGrid)
        grid.__dict__.update(self.grid.__dict__)
        grid.now, grid.cap = self.grid.now + float(distance), self.grid.cap + float(distance)
        return SdfSmoothedField(core, grid)

    # -- on the GPU --------------------------------------------------------------------

    def texture3d_key(self):
        return f"smooth_{self.field_uid}"

    def texture3d_data(self):
        """One texture, the smoothed distances and above them (in z) the weights: a shader can have
        only a few textures."""
        both = np.concatenate([self._clipped(), self.grid.weight], axis=2)
        nx, ny, nz = both.shape
        return {"nx": nx, "ny": ny, "nz": nz, "fmt": "r16f",
                "bytes": np.ascontiguousarray(both.transpose(2, 1, 0), dtype=np.float16).tobytes(), "uniforms": {}}

    def _call(self, ctx, point_var, inner, sid):
        """The smoothed sample. `sid`: the surface id where the shape under it is not asked, None
        when only asking tells."""
        tex = ctx.sampler3d("smooth_grid", provider=self)
        lo = ctx.uniform("vec3", tuple(float(c) * self.grid.voxel for c in self.grid.lo))
        voxel = ctx.uniform("float", self.grid.voxel)
        size = ctx.uniform("vec3", tuple(float(n) for n in self.grid.now.shape))
        cap = ctx.uniform("float", self.grid.cap)
        ctx.add_custom_helper(FINE_HELPER, _GLSL_FINE)
        fn = ctx.get_unique_name("smoothed")
        ctx.add_custom_helper(fn, f"""
// The uniform cubic B-spline through one half of the texture, as `sdf_voxel_field` reads its own;
// `up` is the first layer of that half.
float {fn}_read(vec3 at, vec3 size, float up) {{
    vec3 idx = floor(at), f = at - idx, f2 = f * f, f3 = f2 * f, omf = 1.0 - f, last = size - 1.0;
    vec3 w0 = omf * omf * omf / 6.0, w1 = (3.0 * f3 - 6.0 * f2 + 4.0) / 6.0, w3 = f3 / 6.0;
    vec3 w2 = 1.0 - w0 - w1 - w3;
    float v = 0.0;
    if (fld_fine) {{
        vec3 w[4] = vec3[4](w0, w1, w2, w3);
        for (int i = 0; i < 64; ++i) {{
            ivec3 k = ivec3(i & 3, (i >> 2) & 3, i >> 4);
            ivec3 cell = clamp(ivec3(idx) - 1 + k, ivec3(0), ivec3(last));
            v += w[k.x].x * w[k.y].y * w[k.z].z * texelFetch({tex}, cell + ivec3(0, 0, int(up)), 0).r;
        }}
        return v;
    }}
    vec3 g0 = w0 + w1, g1 = w2 + w3, all = vec3(size.xy, 2.0 * size.z);
    vec3 a = clamp(idx - 1.0 + w1 / g0, vec3(0.0), last), b = clamp(idx + 1.0 + w3 / g1, vec3(0.0), last);
    for (int i = 0; i < 8; ++i) {{
        bvec3 k = bvec3((i & 1) != 0, (i & 2) != 0, (i & 4) != 0);
        vec3 w = mix(g0, g1, vec3(k));
        v += w.x * w.y * w.z * texture({tex}, (mix(a, b, vec3(k)) + vec3(0.5, 0.5, up + 0.5)) / all).r;
    }}
    return v;
}}
vec2 {fn}_here = vec2(0.0);         // of the sample at hand: the grid's distance, how much it counts
// Reads the grid at p. True when it alone is the shape there: what is under it, which may be slow, need
// not be asked.
bool {fn}_alone(vec3 p) {{
    vec3 at = (p - {lo}) / {voxel}, size = {size};
    {fn}_here = vec2(0.0);
    if (any(lessThan(at, vec3(0.0))) || any(greaterThan(at, size - 1.0))) return false;
    float w = smoothstep(0.0, {FULL}, {fn}_read(at, size, size.z));
    if (w > 0.0) {fn}_here = vec2({fn}_read(at, size, 0.0), w);
    return w >= 1.0 && abs({fn}_here.x) <= 0.7 * {cap};
}}
vec2 {fn}_look(vec3 p) {{ {fn}_alone(p); return {fn}_here; }}
FldSample {fn}_over(FldSample r, vec2 here) {{
    float w = here.y, now = here.x, side = now < 0.0 ? -1.0 : 1.0;
    if (w <= 0.0) return r;
    // Farther off than the grid is right, the shape's own distance, when that is on the same side.
    now = mix(now, side * max(abs(now), side * r.d), smoothstep(0.7 * {cap}, 0.95 * {cap}, abs(now)));
    r.d = mix(r.d, now, w);
    return r;
}}
""")
        if sid is None:
            return f"{fn}_over({inner}, {fn}_look({point_var}))"
        # Only the side that is taken is worked out.
        return f"({fn}_alone({point_var}) ? FldSample({fn}_here.x, {sid}) : {fn}_over({inner}, {fn}_here))"

    def to_glsl(self, ctx, point_var="p"):
        return self._call(ctx, point_var, f"FldSample({self.source.to_glsl(ctx, point_var)}, 65535u)", "65535u") + ".d"

    def to_glsl_sample(self, ctx, point_var="p"):
        # The ids its samples can have, by the shader itself: a layer that was once the topmost carries
        # an id that no sample gets.
        before = len(ctx.ids_asked)
        inner = self.source.to_glsl_sample(ctx, point_var)
        ids = set(ctx.ids_asked[before:])
        return self._call(ctx, point_var, inner, ctx.surface_id(ids.pop()) if len(ids) == 1 else None)
