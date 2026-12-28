# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/sdf/sdf/dab_layer.py

Sculpt strokes as formulas: a shape with the dabs of analytic brushes added to it and carved out of
it, in the order they were made. There are no voxels: every dab is its brush's own formula.

Dabs can be lofted: the brush is swept along the curve through them, so a stroke is one smooth body and
not a row of marks. Each dab then is a span of that curve, from halfway to the dab before it to
halfway to the one after: a quadratic Bezier curve, which meets its neighbours without a corner. Where
two spans meet only the brush's cross section counts; its whole shape is at the ends of the stroke.

A point asks only the dabs near it. `DabIndex` divides the space round the dabs into cells, each
with the list of dabs that matter there and how far away all the others are at least.
"""
import base64
import collections

import FreeCAD
import numpy as np

from freecad.fields.core.sdf.sdf import brush_shapes
from freecad.fields.core.sdf.sdf_field import SdfField

#: One dab is a row of float32: which of brush_shapes.BUILTIN_SHAPES it is, its centre, the width
#: of its box, how much it is eroded, the blend of its path with the ones before it in its run, its
#: flags, the blend of its run with the shape, and its rotation (a quaternion x, y, z, w).
#: Lengths are mm. A path is a dab and those lofted to it; a run is a row of paths that follow each
#: other with the same mode and blend.
SHAPE, CENTRE, WIDTH, ERODE, BLEND, FLAGS, JOIN, TURN = 0, slice(1, 4), 4, 5, 6, 7, 8, slice(9, 13)
COLUMNS = 13
#: Flags: the dab cuts away; the dab is lofted to the one before it.
CARVES, LOFTED = 1, 2
#: Shapes swept by the place along the curve where they reach furthest, not by the nearest one: they
#: are not turned along the stroke.
_SEARCHED = tuple(brush_shapes.BUILTIN_SHAPES.index(n) for n in ("Cube", "Cylinder"))
_SEARCH_STEPS = 9
_CUBE = brush_shapes.BUILTIN_SHAPES.index("Cube")
#: Cosine between a Cube's X and its stroke from which on it counts as turned along it.
ALONG = 0.7

#: Cells of an index at most, and per dab; the space round the dabs, a part of their box's diagonal.
MAX_CELLS, CELLS_PER_DAB, SPACE = 65536, 64, 0.12
#: Dabs a cell far from all of them keeps, the nearest ones.
FAR_DABS = 8
_FAR = 1.0e9
#: A layer's values are right up to this many times the dabs' own radius from the surface, and farther
#: away no larger than the distance is. Smooth blurs what is near, right values only.
TRUE_WITHIN = 0.8
#: Bits of a dab's number in the shader's lists, and how many paths the bits above tell apart: only
#: paths that follow each other in one cell have to differ.
DAB_BITS, PATHS = 20, 4096
#: vec4s of a dab in the shader's buffer.
STRIDE = 9


def dab_row(shape, centre, width, erode, blend, carve, join, rotation=None, lofted=False):
    """A dab as a row of the layer (COLUMNS values)."""
    turn = (0.0, 0.0, 0.0, 1.0) if rotation is None else rotation.Q
    return np.array([brush_shapes.BUILTIN_SHAPES.index(shape), centre[0], centre[1], centre[2], width,
                     erode, blend, (CARVES if carve else 0) + (LOFTED if lofted else 0), join, *turn],
                    dtype=np.float32)


def carves(rows):
    """Which dabs cut away."""
    return (rows[:, FLAGS].astype(int) & CARVES) > 0


def no_dabs():
    return np.zeros((0, COLUMNS), dtype=np.float32)


def encode(rows):
    """`rows` as text, for a node's params."""
    return base64.b64encode(np.asarray(rows, dtype="<f4").tobytes()).decode("ascii")


def decode_rows(text, columns):
    """The rows of `encode`, `columns` numbers each.

    Raises:
        ValueError: the text is no such list.
    """
    if not isinstance(text, str):
        raise ValueError(f"dabs must be text, got {type(text).__name__}")
    data = base64.b64decode(text, validate=True)
    if len(data) % (4 * columns):
        raise ValueError("the dabs are cut short")
    rows = np.frombuffer(data, dtype="<f4").reshape(-1, columns).astype(np.float32)
    if not np.isfinite(rows).all():
        raise ValueError("a dab holds a value that is no number")
    return rows


def decode(text):
    """The dabs in `text`.

    Raises:
        ValueError: the text is no list of dabs.
    """
    rows = decode_rows(text, COLUMNS)
    if len(rows) and not (np.isin(rows[:, SHAPE], np.arange(len(brush_shapes.BUILTIN_SHAPES))).all()
                          and np.isin(rows[:, FLAGS], np.arange(4)).all()
                          and (rows[:, WIDTH] > 0.0).all() and (rows[:, [BLEND, JOIN]] >= 0.0).all()):
        raise ValueError("a dab has an unknown brush or a size that can't be")
    return rows


def _new_runs(rows):
    """True for each dab but the first that starts a run."""
    return (carves(rows)[1:] != carves(rows)[:-1]) | (rows[1:, JOIN] != rows[:-1, JOIN])


def run_numbers(rows):
    """Which run each dab belongs to, counted from 0."""
    if not len(rows):
        return np.zeros(0, dtype=np.int32)
    return np.concatenate(([0], np.cumsum(_new_runs(rows)))).astype(np.int32)


class Spans:
    """The dabs of `rows` as spans of the curves they are lofted along. Of each, at its start, its
    control point and its end: `at` (N, 3, 3) the brush's middle, `width` and `erode` (N, 3), `turn`
    (N, 3, 4). `ball` and `radius`: a ball that holds the dab; `spread`: how far the curve goes from the
    ball's middle, `around` the brush from the curve. `back`, `on`: lofted to the dab before, to the one
    after; `moves`: to either. `path`, `run`: their numbers."""

    def __init__(self, rows):
        rows = np.asarray(rows, dtype=np.float64)
        n = len(rows)
        linked = np.zeros(n + 1, dtype=bool)        # dab i to dab i - 1
        if n > 1:
            linked[1:n] = ((rows[1:, FLAGS].astype(int) & LOFTED) > 0) & ~_new_runs(rows) & (
                rows[1:, SHAPE] == rows[:-1, SHAPE])
        turn = rows[:, TURN].copy()
        for i in np.nonzero(linked[1:n] & ((turn[1:] * turn[:-1]).sum(axis=1) < 0.0))[0]:
            turn[i + 1:] *= -1.0                    # the same turn, said so that halfway is the short way
        back, on = linked[:n], linked[1:]
        first = np.nonzero(on & ~back)[0]           # turned before there was a direction to turn to
        turn[first] = turn[first + 1]
        before, after = np.maximum(np.arange(n) - 1, 0), np.minimum(np.arange(n) + 1, n - 1)

        def along(v):
            v = v.reshape(n, -1)
            a = np.where(back[:, None], 0.5 * (v[before] + v), v)
            c = np.where(on[:, None], 0.5 * (v[after] + v), v)
            return np.stack([a, np.where((back & on)[:, None], v, 0.5 * (a + c)), c], axis=1)
        self.at, self.turn = along(rows[:, CENTRE]), along(turn)
        self.width, self.erode = along(rows[:, WIDTH])[:, :, 0], along(rows[:, ERODE])[:, :, 0]
        self.moves, self.back, self.on = back | on, back, on
        self.ball = 0.5 * (self.at[:, 0] + self.at[:, 2])
        self.spread = np.linalg.norm(self.at - self.ball[:, None], axis=2).max(axis=1)
        unit = np.array([brush_shapes.circumradius(s) for s in brush_shapes.BUILTIN_SHAPES])
        around = np.maximum(unit[rows[:, SHAPE].astype(int)][:, None] * self.width - self.erode, 0.0)
        self.around = around.max(axis=1)
        self.radius = self.spread + self.around
        # A Cube that turns along with its stroke is drawn as its cross section, like the longer brushes: its corners,
        # turning, would leave dents in the sides. One that isn't is searched for the nearest place.
        x, y, z, w = np.moveaxis(turn / np.maximum(np.linalg.norm(turn, axis=1), 1e-9)[:, None], 1, 0)
        ahead = np.stack([1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y + z * w), 2.0 * (x * z - y * w)], axis=1)
        way = self.at[:, 2] - self.at[:, 0]
        turns = np.abs(self.turn - self.turn[:, :1]).max(axis=(1, 2)) >= 1e-6
        self.section = (rows[:, SHAPE] == _CUBE) & self.moves & turns & (
            (ahead * way).sum(axis=1) >= ALONG * np.linalg.norm(way, axis=1))
        self.path, self.run = np.cumsum(~back) - 1, run_numbers(rows)

    def boxes(self, of=slice(None)):
        """(lo, hi), each (N, 3): the box round each of the dabs `of`."""
        r = self.radius[of][:, None]
        return self.ball[of] - r, self.ball[of] + r


#: The last lists of dabs that were read, {text: (rows, index)}: undo, a pick and the stroke that has
#: just ended ask for the same ones again.
_KEPT = 8
_recent = collections.OrderedDict()


def remember(text, rows, index):
    """Keep what `text` (`encode`) stands for, for `rows_and_index`."""
    _recent[text] = (rows, index)
    _recent.move_to_end(text)
    while len(_recent) > _KEPT:
        _recent.popitem(last=False)


def rows_and_index(text):
    """(rows, DabIndex or None when there is no dab) of a node's `dabs` param.

    Raises:
        ValueError: as `decode`.
    """
    if text not in _recent:
        rows = decode(text)
        remember(text, rows, DabIndex(rows) if len(rows) else None)
    _recent.move_to_end(text)
    return _recent[text]


class DabIndex:
    """The cells of `rows`, a layer's dabs: a box from `lo`, `dims` cells of size `cell`. Cell c
    holds `ids[start[c]:start[c] + count[c]]`, in the order the dabs were made; every other dab that
    adds is at least `clear[c, 0]` away from all of the cell, every one that carves `clear[c, 1]`."""

    def __init__(self, rows, spans=None):
        spans = spans or Spans(rows)
        rows = np.asarray(rows, dtype=np.float64)
        centres, radii, carve = spans.ball[:len(rows)], spans.radius[:len(rows)], carves(rows)
        blend = float(rows[:, BLEND].max())
        # A blend reaches where both sides are nearer than its width: dabs that near have to be in.
        self.blend, self.join = blend, float(rows[:, JOIN].max())
        reach = self.reach = max(blend + self.join + 0.5, TRUE_WITHIN * float(np.median(spans.around[:len(rows)])))
        self.made_of = self.dabs = len(rows)
        lo, hi = (centres - radii[:, None]).min(axis=0), (centres + radii[:, None]).max(axis=0)
        self.pad = reach + SPACE * float(np.linalg.norm(hi - lo))
        self.lo, extent = lo - self.pad, hi - lo + 2.0 * self.pad
        cells = min(max(CELLS_PER_DAB * len(rows), 4096), MAX_CELLS)
        side = max(float(extent.prod() / cells) ** (1.0 / 3.0), 0.5 * float(np.median(radii)))
        while True:
            self.dims = np.maximum(np.ceil(extent / side - 1e-9).astype(int), 1)
            if self.dims.prod() <= MAX_CELLS:
                break
            side *= 1.05
        self.cell = extent / self.dims
        self.adds, self.carves = bool((~carve).any()), bool(carve.any())
        half = 0.5 * float(np.linalg.norm(self.cell))
        limit = self.limit = reach + half

        # Every (cell, dab) near enough to each other to matter, whatever else is there.
        far = radii + half + limit
        a = np.clip(np.floor((centres - far[:, None] - self.lo) / self.cell), 0, self.dims - 1).astype(int)
        b = np.clip(np.floor((centres + far[:, None] - self.lo) / self.cell), 0, self.dims - 1).astype(int)
        n = b - a + 1
        many = n.prod(axis=1)
        dab = np.repeat(np.arange(len(rows)), many)
        k = np.arange(len(dab)) - np.repeat(np.cumsum(many) - many, many)
        ny, nz = n[dab, 1], n[dab, 2]
        at = a[dab] + np.stack([k // (ny * nz), k // nz % ny, k % nz], axis=1)
        middle = self.lo + (at + 0.5) * self.cell
        dist = np.sqrt(((middle - centres[dab]) ** 2).sum(axis=1))
        near = dist - radii[dab] - half
        cell = (at[:, 0] * self.dims[1] + at[:, 1]) * self.dims[2] + at[:, 2]
        keep = near <= limit
        cell, dab, near, dist = cell[keep], dab[keep], near[keep], dist[keep]

        # Of those, the ones that can be the nearest somewhere in the cell or be blended there.
        total = int(self.dims.prod())
        self.clear = np.full((total, 2), limit)
        side_of = carve[dab].astype(int)
        nearest = np.full((total, 2), _FAR)
        np.minimum.at(nearest, (cell, side_of), dist + spans.spread[dab] + half)
        keep = near <= np.maximum(reach, nearest[cell, side_of] + blend)
        np.minimum.at(self.clear, (cell[~keep], side_of[~keep]), near[~keep])
        cell, dab = cell[keep], dab[keep]
        cells_dabs = [(cell, dab)]
        for which, present in ((0, self.adds), (1, self.carves)):
            if not present:
                self.clear[:, which] = _FAR
                continue
            held = np.zeros(total, dtype=bool)
            held[cell[carve[dab] == bool(which)]] = True
            cells_dabs.append(self._far_cells(np.nonzero(~held)[0], which,
                                              np.nonzero(carve == bool(which))[0], centres, radii, half))
        cell, dab = (np.concatenate(c) for c in zip(*cells_dabs))
        order = np.argsort(cell.astype(np.int64) * len(rows) + dab)
        self.ids = dab[order].astype(np.int32)
        self.count = np.bincount(cell, minlength=total).astype(np.int32)
        self.start = (np.cumsum(self.count) - self.count).astype(np.int32)

    def grown(self, rows, spans=None):
        """The index of `rows`, whose first dabs are the ones this one was made of: a stroke adds a
        few at a time. The new dabs go into these cells; the cells are made anew when a dab
        leaves their box or there are twice as many as they were made for. `spans`: those of `rows`, or
        of a list that begins with them (the dab after a lofted one says where it ends)."""
        new = np.asarray(rows[self.dabs:], dtype=np.float64)
        if not len(new):
            return self
        spans = spans or Spans(rows)
        centres, radii = spans.ball[self.dabs:len(rows)], spans.radius[self.dabs:len(rows)]
        inner = radii[:, None] + self.reach
        if (len(rows) > 2 * self.made_of + 32 or new[:, BLEND].max() > self.blend + 1e-6
                or new[:, JOIN].max() > self.join + 1e-6 or (centres - inner < self.lo).any()
                or (centres + inner > self.lo + self.dims * self.cell).any()):
            return DabIndex(rows, spans)
        out = object.__new__(DabIndex)
        out.__dict__.update(self.__dict__)
        half = 0.5 * float(np.linalg.norm(self.cell))
        axes = [self.lo[i] + (np.arange(self.dims[i]) + 0.5) * self.cell[i] for i in range(3)]
        out.clear = self.clear.copy()
        cells, dabs, carve = [], [], carves(new)
        for i, (c, r) in enumerate(zip(centres, radii)):
            x, y, z = ((axes[k] - c[k]) ** 2 for k in range(3))
            far = np.sqrt(x[:, None, None] + y[None, :, None] + z[None, None, :]).ravel() - r - half
            near = np.nonzero(far <= self.limit)[0]
            which = int(carve[i])
            far[near] = _FAR
            np.minimum(out.clear[:, which], far, out=out.clear[:, which])
            cells.append(near)
            dabs.append(np.full(len(near), self.dabs + i))
        cells, dabs = np.concatenate(cells), np.concatenate(dabs)
        order = np.argsort(cells, kind="stable")
        cells, dabs = cells[order], dabs[order]
        out.ids = np.insert(self.ids, self.start[cells] + self.count[cells], dabs).astype(np.int32)
        out.count = (self.count + np.bincount(cells, minlength=len(self.count))).astype(np.int32)
        out.start = (np.cumsum(out.count) - out.count).astype(np.int32)
        out.adds, out.carves = self.adds or bool((~carve).any()), self.carves or bool(carve.any())
        out.dabs = len(rows)
        return out

    def _far_cells(self, cells, which, dabs, centres, radii, half):
        """(cells, dabs) of the nearest dabs to each of `cells`, which no dab is near; sets how far
        away the rest are."""
        from scipy.spatial import cKDTree
        if not len(cells):
            return cells, cells
        at = np.stack(np.unravel_index(cells, self.dims), axis=1)
        k = min(FAR_DABS, len(dabs))
        dist, found = cKDTree(centres[dabs]).query(self.lo + (at + 0.5) * self.cell, k=k)
        dist, found = dist.reshape(len(cells), k), found.reshape(len(cells), k)
        self.clear[cells, which] = (np.maximum(dist[:, -1] - radii[dabs].max() - half, 0.0)
                                    if len(dabs) > k else _FAR)
        return np.repeat(cells, k), dabs[found].ravel()


def _smin(a, b, k):
    """The smaller of `a` and `b`, blended over `k`; `k` may be 0."""
    h = np.maximum(k - np.abs(a - b), 0.0)
    return np.minimum(a, b) - h * h / (4.0 * np.maximum(k, 1e-12))


def _on_curve(of, t):
    """The quadratic Bezier curves with the (n, 3, k) points `of`, at `t` (n,)."""
    u = 1.0 - t
    return ((u * u)[:, None] * of[:, 0] + (2.0 * u * t)[:, None] * of[:, 1] + (t * t)[:, None] * of[:, 2])


def _nearest_on(points, at):
    """Where on the curves `at` (n, 3, 3) the `points` (n, 3) are nearest, 0 to 1. The shader's
    `fld_dab_nearest` is the same."""
    ends, bend = 2.0 * (at[:, 1] - at[:, 0]), at[:, 0] - 2.0 * at[:, 1] + at[:, 2]
    best, t = np.full(len(points), np.inf), np.zeros(len(points))
    for k in range(5):
        far = ((_on_curve(at, np.full(len(points), 0.25 * k)) - points) ** 2).sum(axis=1)
        t = np.where(far < best, 0.25 * k, t)
        best = np.minimum(best, far)
    for _ in range(4):
        off, along = _on_curve(at, t) - points, ends + 2.0 * t[:, None] * bend
        speed = (along * along).sum(axis=1)
        slope = np.maximum(speed + 2.0 * (off * bend).sum(axis=1), 0.25 * speed)
        t = np.clip(t - (off * along).sum(axis=1) / np.maximum(slope, 1e-12), 0.0, 1.0)
    return t


class DabPool:
    """All the dab layers of one shader in one buffer: a shader can have only a few buffers."""

    def __init__(self):
        self.layers, self.size, self._packed = [], 0, None

    def add(self, layer):
        """Where `layer` begins in the buffer."""
        begin, self._packed = self.size, None
        self.layers.append(layer)
        self.size += len(layer.packed())
        return begin

    def ssbo_packer(self, _name):
        if self._packed is None:
            self._packed = np.ascontiguousarray(np.vstack([layer.packed() for layer in self.layers]))
        return self._packed


class SdfDabLayerField(SdfField):
    """`source` with the dabs `rows` on it. The dabs of a path are one body; the paths of a run (they
    follow each other in one mode) are joined to each other, and the run then to the shape as it is by
    then."""

    def __init__(self, source, rows, index=None):
        super().__init__()
        self.source = source
        self.rows = np.asarray(rows, dtype=np.float32).reshape(-1, COLUMNS)
        self.spans = Spans(self.rows)
        self.index = index or DabIndex(self.rows, self.spans)
        self._carves = carves(self.rows)
        self._shapes = sorted({int(s) for s in self.rows[:, SHAPE]})
        self._packed = None

    # -- on the CPU --------------------------------------------------------------------

    def _posed(self, points, dabs, t, shapes):
        """The distance of points[i] to dab dabs[i] with its brush at t[i] along its curve."""
        sp = self.spans
        q, over = points - _on_curve(sp.at[dabs], t), np.zeros(len(points))
        # Past an end that goes on in the next dab: only the cross section there, and how far past.
        for end, goes_on, a, b in ((0.0, sp.back, 0, 1), (1.0, sp.on, 1, 2)):
            of = np.nonzero((t == end) & goes_on[dabs] & (shapes != 0)
                            & (~np.isin(shapes, _SEARCHED) | sp.section[dabs]))[0]
            if len(of):
                along = sp.at[dabs[of], b] - sp.at[dabs[of], a]
                along /= np.maximum(np.linalg.norm(along, axis=1), 1e-9)[:, None]
                past = (q[of] * along).sum(axis=1)
                q[of] -= past[:, None] * along
                over[of] = np.abs(past)
        turn = _on_curve(sp.turn[dabs], t)
        turn /= np.maximum(np.linalg.norm(turn, axis=1), 1e-9)[:, None]
        axis, w = -turn[:, :3], turn[:, 3:]                 # turned back into the brush's frame
        q = q + 2.0 * np.cross(axis, np.cross(axis, q) + w * q)
        width = _on_curve(sp.width[dabs][:, :, None], t)[:, 0]
        q /= width[:, None]
        out = np.empty(len(dabs))
        for s in self._shapes:
            of = shapes == s
            if of.any():
                out[of] = brush_shapes.distance(brush_shapes.BUILTIN_SHAPES[s], q[of])
        out = out * width + _on_curve(sp.erode[dabs][:, :, None], t)[:, 0]
        return np.where(out > 0.0, np.hypot(out, over), np.minimum(out + 8.0 * over, over))

    def _dab_values(self, points, dabs):
        """The distance of points[i] to dab dabs[i]."""
        shapes = self.rows[dabs, SHAPE].astype(int)
        t = _nearest_on(points, self.spans.at[dabs])
        out = self._posed(points, dabs, np.where(self.spans.moves[dabs], t, 0.0), shapes)
        of = np.nonzero(np.isin(shapes, _SEARCHED) & self.spans.moves[dabs] & ~self.spans.section[dabs])[0]
        if not len(of):
            return out
        # Golden section: the distance to a convex shape on its way has one lowest point.
        p, d, s = points[of], dabs[of], shapes[of]
        lo, hi, g = np.zeros(len(of)), np.ones(len(of)), 0.618034
        x, y = hi - g * (hi - lo), lo + g * (hi - lo)
        fx, fy = self._posed(p, d, x, s), self._posed(p, d, y, s)
        least = np.minimum(np.minimum(fx, fy), np.minimum(self._posed(p, d, lo, s), self._posed(p, d, hi, s)))
        for _ in range(_SEARCH_STEPS):
            left = fx < fy
            lo, hi = np.where(left, lo, x), np.where(left, y, hi)
            at = np.where(left, hi - g * (hi - lo), lo + g * (hi - lo))
            f = self._posed(p, d, at, s)
            least = np.minimum(least, f)
            x, y = np.where(left, at, y), np.where(left, x, at)
            fx, fy = np.where(left, f, fy), np.where(left, fx, f)
        out[of] = least
        return out

    def evaluate_grid(self, points):
        pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
        s = np.array(self.source.evaluate_grid(points), dtype=np.float64)
        ix = self.index
        size = ix.dims * ix.cell
        out = np.sqrt((np.maximum(np.maximum(ix.lo - pts, pts - ix.lo - size), 0.0) ** 2).sum(axis=1))
        beside = out > 0.0
        if ix.adds:
            s[beside] = np.minimum(s[beside], out[beside] + ix.pad)
        if ix.carves:
            s[beside] = np.maximum(s[beside], -out[beside] - ix.pad)
        live = np.nonzero(~beside)[0]
        if not len(live):
            return s.astype(np.float32)
        p, v = pts[live], s[live]
        at = np.clip(((p - ix.lo) / ix.cell).astype(int), 0, ix.dims - 1)
        cell = (at[:, 0] * ix.dims[1] + at[:, 1]) * ix.dims[2] + at[:, 2]
        start, count = ix.start[cell], ix.count[cell]
        g, last = np.full(len(p), _FAR), np.full(len(p), -1)    # the run at hand, and its last dab
        one = np.full(len(p), _FAR)                             # the path at hand
        blend, join, sp = self.rows[:, BLEND].astype(float), self.rows[:, JOIN].astype(float), self.spans

        def end_path(of):
            """Put the paths of the points `of` to their runs."""
            g[of], one[of] = _smin(g[of], one[of], blend[last[of]]), _FAR

        def end_run(of):
            """Put the runs of the points `of` on the shape."""
            carve, k = self._carves[last[of]], join[last[of]]
            v[of] = np.where(carve, -_smin(-v[of], g[of], k), _smin(v[of], g[of], k))
            g[of] = _FAR

        for j in range(int(count.max())):
            of = np.nonzero(count > j)[0]
            dab = ix.ids[start[of] + j]
            was = last[of]
            end_path(of[(was >= 0) & (sp.path[was] != sp.path[dab])])
            end_run(of[(was >= 0) & (sp.run[was] != sp.run[dab])])
            near = np.linalg.norm(p[of] - sp.ball[dab], axis=1) - sp.radius[dab]
            # The others can't change anything: farther than their path or run, or than the shape is,
            # or, where they cut, less deep than the shape's own surface.
            most = np.where(self._carves[dab], -v[of], v[of]) + join[dab] + ix.blend
            ask = near < np.minimum(np.minimum(one[of], g[of] + ix.blend), most)
            one[of[ask]] = np.minimum(one[of[ask]], self._dab_values(p[of[ask]], dab[ask]))
            last[of] = dab
        held = np.nonzero(last >= 0)[0]
        end_path(held)
        end_run(held)
        s[live] = np.maximum(np.minimum(v, ix.clear[cell, 0]), -ix.clear[cell, 1])
        return s.astype(np.float32)

    def evaluate(self, point):
        return float(self.evaluate_grid(np.array([[point.x, point.y, point.z]]))[0])

    def gradient(self, point, h=1e-3):
        g = self.gradient_grid(np.array([[point.x, point.y, point.z]], dtype=np.float64), max(h, 1e-3))[0]
        return FreeCAD.Vector(*(float(c) for c in g))

    # -- bounds ------------------------------------------------------------------------

    def bounding_box(self):
        lo, hi = self.source.bounding_box()
        boxes = self.add_boxes(1)
        if not boxes:
            return lo, hi
        a, b = boxes[0]
        return (FreeCAD.Vector(*(min(float(lo[i]), a[i]) for i in range(3))),
                FreeCAD.Vector(*(max(float(hi[i]), b[i]) for i in range(3))))

    def add_boxes(self, most=64):
        """At most `most` boxes that hold all the dabs that add, blends included."""
        adds = np.nonzero(~self._carves)[0]
        if not len(adds):
            return []
        more = 0.25 * float(self.rows[adds, JOIN].max()) + float(self.rows[adds, BLEND].max())
        a, b = self.spans.boxes(adds)
        parts = np.array_split(np.arange(len(adds)), min(most, len(adds)))
        return [(tuple(float(c) - more for c in a[p].min(axis=0)), tuple(float(c) + more for c in b[p].max(axis=0)))
                for p in parts]

    def lipschitz(self):
        return max(self.source.lipschitz(), 1.0 if self._shapes[-1] < len(brush_shapes.PRIMITIVES) else 1.5)

    def scan_bound(self, h):
        return max(self.source.scan_bound(h), super().scan_bound(h))

    def changed_region(self, prev):
        """Where this layer differs from `prev`, the same shape with other dabs: the box round the
        dabs only one of them has. None when it can't be told. `prev` may be the shape without dabs."""
        from freecad.fields.core.sdf.sdf_composer import is_no_region, no_region
        if prev is self.source:
            a, b = self.spans.boxes()
            more = float(self.rows[:, JOIN].max()) + float(self.rows[:, BLEND].max())
            return (FreeCAD.Vector(*(float(c) - more for c in a.min(axis=0))),
                    FreeCAD.Vector(*(float(c) + more for c in b.max(axis=0))))
        if type(prev) is not type(self):
            return None
        boxes = []
        if prev.source is not self.source:
            sub = getattr(self.source, "changed_region", None)
            region = sub(prev.source) if sub is not None else None
            if region is None:
                return None
            if not is_no_region(region):
                boxes.append(tuple(np.array([float(c[i]) for i in range(3)]) for c in region))
        n = min(len(self.rows), len(prev.rows))
        differ = np.nonzero((self.rows[:n] != prev.rows[:n]).any(axis=1))[0]
        same = int(differ[0]) if len(differ) else n
        if same < max(len(self.rows), len(prev.rows)):
            if any(len(of.rows) > same and of.spans.back[same] for of in (self, prev)):
                same -= 1                   # it moves the end of the dab it is lofted to
        for of in (self, prev) if same < max(len(self.rows), len(prev.rows)) else ():
            rows = of.rows[same:]
            if len(rows):
                a, b = of.spans.boxes(slice(same, None))
                more = float(rows[:, JOIN].max()) + float(rows[:, BLEND].max())
                boxes.append((a.min(axis=0) - more, b.max(axis=0) + more))
        if not boxes:
            return no_region()
        return (FreeCAD.Vector(*(float(c) for c in np.min([b[0] for b in boxes], axis=0))),
                FreeCAD.Vector(*(float(c) for c in np.max([b[1] for b in boxes], axis=0))))

    def max_erosion(self):
        return self.source.max_erosion()

    def _eroded_impl(self, distance):
        """What adds shrinks and what carves grows. As in a voxel grid the value is shifted: exact
        for the Sphere brush, and corners of the others stay sharp."""
        core = self.source.eroded(distance)
        if core is None:
            return None
        rows = self.rows.copy()
        rows[:, ERODE] += np.where(self._carves, -float(distance), float(distance))
        return SdfDabLayerField(core, rows)

    # -- on the GPU --------------------------------------------------------------------

    def packed(self):
        """This layer's part of the buffer, uvec4s: four of numbers, the cells, the lists of the cells
        (a dab's number and, in the upper bits, its path's), the dabs. Numbers that are no counts are
        float bits."""
        if self._packed is None:
            def bits(*columns):
                return np.column_stack(columns).astype(np.float32).view(np.uint32)
            ix, sp, r = self.index, self.spans, self.rows
            cells = np.column_stack([ix.start, ix.count, bits(ix.clear)]).astype(np.uint32)
            ids = np.zeros((-(-len(ix.ids) // 4), 4), dtype=np.uint32)
            ids.ravel()[:len(ix.ids)] = ix.ids + ((sp.path[ix.ids].astype(np.uint32) % PATHS) << DAB_BITS)
            still = np.abs(sp.turn - sp.turn[:, :1]).max(axis=(1, 2)) < 1e-6       # it does not turn on its way
            whole = np.column_stack([r[:, SHAPE], self._carves + 2 * sp.back + 4 * sp.on + 8 * still + 16 * sp.section, sp.run,
                                     np.zeros(len(r))]).astype(np.uint32)
            dabs = np.stack([bits(sp.ball, sp.radius), *(bits(sp.at[:, k], sp.width[:, k]) for k in range(3)),
                             *(bits(sp.turn[:, k]) for k in range(3)),
                             bits(sp.erode, r[:, BLEND]), whole], axis=1).reshape(-1, 4)
            dabs[STRIDE - 1::STRIDE, 3] = bits(r[:, JOIN])[:, 0]
            first = 4 + len(cells)
            head = np.vstack([bits([[*ix.lo, ix.pad], [*ix.cell, ix.blend]]),
                              np.array([[*ix.dims, 0], [first, first + len(ids), ix.adds, ix.carves]],
                                       dtype=np.uint32)])
            self._packed = np.ascontiguousarray(np.vstack([head, cells, ids, dabs]))
        return self._packed

    def _glsl_function(self, ctx):
        """(the function that puts this layer on a sample, where its data begins)."""
        pool = getattr(ctx, "dab_pool", None)
        if pool is None:
            pool = ctx.dab_pool = DabPool()
            ctx.dab_buffer = ctx.ssbo("dabs", pool, struct_type="uvec4")
        buf, begin = ctx.dab_buffer, ctx.uniform("int", pool.add(self))
        fn = f"{ctx.prefix}dab_layer_" + "_".join(str(s) for s in self._shapes)
        names = [brush_shapes.add_glsl(ctx, brush_shapes.BUILTIN_SHAPES[s]) for s in self._shapes]
        pick = " else ".join(f"if (s == {s}u) d = {n}(q);" for s, n in zip(self._shapes, names))
        searched = " || ".join(f"s == {s}u" for s in self._shapes if s in _SEARCHED) or "false"
        ctx.add_custom_helper("fld_dab_curve", """
float fld_dab_min(float a, float b, float k) {
    float h = max(k - abs(a - b), 0.0);
    return min(a, b) - h * h / (4.0 * max(k, 1e-12));
}
vec4 fld_dab_curve(vec4 a, vec4 b, vec4 c, float t) {
    float u = 1.0 - t;
    return u * u * a + 2.0 * u * t * b + t * t * c;
}
float fld_dab_nearest(vec3 p, vec4 a, vec4 b, vec4 c) {
    vec3 ends = 2.0 * (b.xyz - a.xyz), bend = a.xyz - 2.0 * b.xyz + c.xyz;
    float best = 1.0e30, t = 0.0;
    for (int k = 0; k < 5; ++k) {
        vec3 off = fld_dab_curve(a, b, c, 0.25 * float(k)).xyz - p;
        float far = dot(off, off);
        if (far < best) { best = far; t = 0.25 * float(k); }
    }
    for (int k = 0; k < 4; ++k) {
        vec3 off = fld_dab_curve(a, b, c, t).xyz - p, along = ends + 2.0 * t * bend;
        float speed = dot(along, along);
        float slope = max(speed + 2.0 * dot(off, bend), 0.25 * speed);
        t = clamp(t - dot(off, along) / max(slope, 1e-12), 0.0, 1.0);
    }
    return t;
}
""")
        ctx.add_custom_helper(fn, f"""
// Dab `o` with its brush at t along its curve.
float {fn}_posed(int o, uvec4 its, vec3 p, vec4 a, vec4 b, vec4 c, float t) {{
    vec4 at = fld_dab_curve(a, b, c, t);
    vec3 q = p - at.xyz;
    uint s = its.x;
    float over = 0.0;
    if (s != 0u && (!({searched}) || (its.y & 16u) != 0u) && ((t == 0.0 && (its.y & 2u) != 0u) || (t == 1.0 && (its.y & 4u) != 0u))) {{
        // Past an end that goes on in the next dab: only the cross section there, and how far past.
        vec3 along = t == 0.0 ? b.xyz - a.xyz : c.xyz - b.xyz;
        along /= max(length(along), 1e-9);
        over = dot(q, along);
        q -= over * along;
        over = abs(over);
    }}
    if (s != 0u) {{                                     // a Sphere is the same however it is turned
        vec4 r = uintBitsToFloat({buf}[o + 4]);
        if ((its.y & 8u) == 0u)
            r = normalize(fld_dab_curve(r, uintBitsToFloat({buf}[o + 5]), uintBitsToFloat({buf}[o + 6]), t));
        q += 2.0 * cross(-r.xyz, cross(-r.xyz, q) + r.w * q);
    }}
    q /= at.w;
    float d = 1.0e9;
    {pick}
    vec3 e = uintBitsToFloat({buf}[o + 7]).xyz;
    float u = 1.0 - t;
    d = d * at.w + u * u * e.x + 2.0 * u * t * e.y + t * t * e.z;
    return d > 0.0 ? length(vec2(d, over)) : min(d + 8.0 * over, over);
}}
float {fn}_dab(int o, vec3 p) {{
    vec4 a = uintBitsToFloat({buf}[o + 1]), b = uintBitsToFloat({buf}[o + 2]), c = uintBitsToFloat({buf}[o + 3]);
    uvec4 its = {buf}[o + {STRIDE - 1}];
    uint s = its.x;
    if ((its.y & 6u) == 0u) return {fn}_posed(o, its, p, a, b, c, 0.0);
    if (!({searched}) || (its.y & 16u) != 0u) return {fn}_posed(o, its, p, a, b, c, fld_dab_nearest(p, a, b, c));
    float lo = 0.0, hi = 1.0, x = 0.381966, y = 0.618034, fx = 0.0, fy = 0.0, least = 1.0e9;
    // One call for all the places: the ends, the first two inside, and the search between them.
    bool left = false;
    for (int k = 0; k < {_SEARCH_STEPS + 4}; ++k) {{
        float t = k == 0 ? 0.0 : k == 1 ? 1.0 : k == 2 ? x : k == 3 ? y : 0.0;
        if (k > 3) {{
            left = fx < fy;
            if (left) {{ hi = y; y = x; fy = fx; x = hi - 0.618034 * (hi - lo); t = x; }}
            else {{ lo = x; x = y; fx = fy; y = lo + 0.618034 * (hi - lo); t = y; }}
        }}
        float f = {fn}_posed(o, its, p, a, b, c, t);
        least = min(least, f);
        if (k == 2 || (k > 3 && left)) fx = f;
        if (k == 3 || (k > 3 && !left)) fy = f;
    }}
    return least;
}}
void {fn}_join(inout FldSample r, float g, int last, uint id) {{
    uvec4 its = {buf}[last + {STRIDE - 1}];
    float k = uintBitsToFloat(its.w);
    if ((its.y & 1u) != 0u) {{ r.d = -fld_dab_min(-r.d, g, k); return; }}
    if (g < r.d) r.id = id;
    r.d = fld_dab_min(r.d, g, k);
}}
FldSample {fn}(vec3 p, FldSample r, uint id, int o) {{
    vec4 lo = uintBitsToFloat({buf}[o]), cell = uintBitsToFloat({buf}[o + 1]);
    uvec4 first = {buf}[o + 3];
    ivec3 n = ivec3({buf}[o + 2].xyz);
    vec3 far = max(max(lo.xyz - p, p - lo.xyz - cell.xyz * vec3(n)), 0.0);
    float beside = length(far);
    if (beside > 0.0) {{
        if (first.z != 0u) r.d = min(r.d, beside + lo.w);
        if (first.w != 0u) r.d = max(r.d, -beside - lo.w);
        return r;
    }}
    ivec3 at = clamp(ivec3((p - lo.xyz) / cell.xyz), ivec3(0), n - 1);
    uvec4 here = {buf}[o + 4 + (at.x * n.y + at.y) * n.z + at.z];
    float g = 1.0e9, one = 1.0e9;                       // the run and the path at hand
    int last = -1;
    uint path = 0u;
    for (uint j = here.x; j < here.x + here.y; ++j) {{
        uint its = {buf}[uint(o) + first.x + (j >> 2)][j & 3u];
        int dab = o + int(first.y + {STRIDE}u * (its & {(1 << DAB_BITS) - 1}u));
        if (last >= 0 && (its >> {DAB_BITS}) != path) {{
            g = fld_dab_min(g, one, uintBitsToFloat({buf}[last + 7].w));
            one = 1.0e9;
            if ({buf}[last + {STRIDE - 1}].z != {buf}[dab + {STRIDE - 1}].z) {{
                {fn}_join(r, g, last, id);
                g = 1.0e9;
            }}
        }}
        path = its >> {DAB_BITS};
        last = dab;
        vec4 ball = uintBitsToFloat({buf}[dab]);
        vec3 q = p - ball.xyz;
        // Too far to change anything: farther than its path or run, or than the shape is, or, where it
        // cuts, less deep than the shape's own surface.
        float most = (({buf}[dab + {STRIDE - 1}].y & 1u) != 0u ? -r.d : r.d) + uintBitsToFloat({buf}[dab + {STRIDE - 1}].w);
        most = min(min(one, g + cell.w), most + cell.w) + ball.w;
        if (most <= 0.0 || dot(q, q) > most * most) continue;
        one = min(one, {fn}_dab(dab, p));
    }}
    if (last >= 0) {{
        g = fld_dab_min(g, one, uintBitsToFloat({buf}[last + 7].w));
        {fn}_join(r, g, last, id);
    }}
    r.d = max(min(r.d, uintBitsToFloat(here.z)), -uintBitsToFloat(here.w));
    return r;
}}
""")
        return fn, begin

    def to_glsl(self, ctx, point_var="p"):
        inner = self.source.to_glsl(ctx, point_var)
        fn, begin = self._glsl_function(ctx)
        return f"{fn}({point_var}, FldSample({inner}, 65535u), 65535u, {begin}).d"

    def to_glsl_sample(self, ctx, point_var="p"):
        """What is added has the shape's own surface id, its first when it has several."""
        from freecad.fields.core.objects.fld_surface_id import first_surface_id
        before = len(ctx.ids_asked)
        inner = self.source.to_glsl_sample(ctx, point_var)
        # As its samples have it: a layer below that was once the topmost carries the part's id.
        ids = ctx.ids_asked[before:]
        sid = ctx.surface_id(ids[0] if ids else first_surface_id(self.source))
        fn, begin = self._glsl_function(ctx)
        return f"{fn}({point_var}, {inner}, {sid}, {begin})"
