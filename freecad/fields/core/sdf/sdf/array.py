# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.sdf.sdf.array

`SdfArrayField`: copies of a source field on a grid or by a repeated step.

Copy `i` is the source moved by `copy_matrix(i)` and evaluated with copy index `i`
(`sdf/copy_index.py`), so per-copy values upstream may differ between copies. The fold
strategies are shortcuts for the same shape; `strategy()` uses one only where it is exact.
`draw_copies()` splits the array for the renderer: one field per distinct copy, drawn at each
place it stands.
"""
import math
import FreeCAD
import numpy as np
from freecad.fields.core.sdf import copy_index
from freecad.fields.core.sdf.sdf_field import SdfField
from freecad.fields.core.sdf.sdf_constants import SURFACE_ID_UNSET
from freecad.fields.core import fld_logger
from freecad.fields.core.sdf.sdf.formula_eval import EVAL_NS, safe_compile
from freecad.fields.core.input.fld_gizmo import _perp_pair

AXES = {"X": 0, "Y": 1, "Z": 2}
_MIN_COPY_SCALE = 1e-9
MAX_INSTANCES = 256

#: An array of more copies than this is baked as one volume: every drawn copy is one more
#: field to march, and past this a fold is cheaper.
MAX_DRAWN_COPIES = 64


def _nonzero(s):
    return 1e-6 if abs(s) < 1e-6 else s


class SdfArrayField(SdfField):
    """Array modifier supporting grid and step-transform repetition over a source SDF field.

    Strategies:
    - fold_grid: axis-aligned 3D lattice fold (O(1) evaluations).
    - fold_step_linear: pure translation along an arbitrary direction vector (O(1)).
    - fold_radial: rotation about an axis through step_center within 1 turn (O(1)).
    - instances: per-copy transform evaluation via SSBO and bounded loop (O(n)).
    """

    def __init__(
        self,
        source: SdfField,
        mode: str = "grid",
        counts=(2, 1, 1),
        spacing=(20.0, 20.0, 20.0),
        step_count: int = 6,
        step_offset=(0.0, 0.0, 0.0),
        step_axis: str = "Z",
        step_angle: float = 60.0,
        step_center=(0.0, 0.0, 0.0),
        step_scale: float = 1.0,
        angle_formula: str = "",
        radius_formula: str = "",
        rise_formula: str = "",
        scale_formula: str = "",
        skipped=(),
        overlap_mode: str = "auto",
    ):
        super().__init__()
        self.source = source
        self.mode = "step" if str(mode).lower() == "step" else "grid"
        self.counts = tuple(max(1, int(counts[k])) for k in range(3))
        self.spacing = tuple(float(spacing[k]) for k in range(3))
        self.step_count = max(1, int(step_count))
        self.step_offset = tuple(float(step_offset[k]) for k in range(3))
        self.step_axis = step_axis.upper() if isinstance(step_axis, str) else "Z"
        self.step_angle = float(step_angle)
        self.step_center = tuple(float(step_center[k]) for k in range(3))
        self.step_scale = float(step_scale)

        self.angle_formula = str(angle_formula or "")
        self.radius_formula = str(radius_formula or "")
        self.rise_formula = str(rise_formula or "")
        self.scale_formula = str(scale_formula or "")

        self.skipped = set(skipped) if skipped else set()

        self.overlap_mode = str(overlap_mode).lower() if overlap_mode else "auto"

        self._warned_cap = False
        self._warned_formula = False
        # Filled on first use; a field's parameters do not change after it is built.
        self._source_box = None          # (box or None, error or None)
        self._per_copy = None
        self._transforms = None
        self._drawn = None
        self._alike_table = None
        self._snug = None

    # ── The source ────────────────────────────────────────────────────

    def _box(self):
        """((min, max), None) of the source over every copy, or (None, the error)."""
        if self._source_box is None:
            try:
                with copy_index.over(self.copy_count()):
                    self._source_box = (self.source.bounding_box(), None)
            except Exception as e:
                self._source_box = (None, e)
        return self._source_box

    def _need_box(self):
        box, err = self._box()
        if err is not None:
            raise err
        return box

    def copy_count(self) -> int:
        """Copies, the skipped ones included."""
        if self.mode == "grid":
            return self.counts[0] * self.counts[1] * self.counts[2]
        return self.step_count

    def reads_copy_index(self) -> bool:
        """True when the source has a value that may differ between copies."""
        if self._per_copy is None:
            self._per_copy = bool(copy_index.per_copy_values(self.source))
        return self._per_copy

    # ── Strategy switch ───────────────────────────────────────────────

    def strategy(self) -> str:
        """Return one of 'fold_grid', 'fold_step_linear', 'fold_radial', 'instances'."""
        # Rule 1: mode == "grid"
        if self.mode == "grid":
            return "fold_grid"

        # Rule 2: any formula non-empty, skipped non-empty, or abs(step_scale - 1.0) > 1e-9
        if (
            self.angle_formula.strip()
            or self.radius_formula.strip()
            or self.rise_formula.strip()
            or self.scale_formula.strip()
            or len(self.skipped) > 0
            or abs(self.step_scale - 1.0) > 1e-9
        ):
            return "instances"

        # Rule 3: abs(step_angle) < 1e-9 -> pure translation
        if abs(self.step_angle) < 1e-9:
            return "fold_step_linear"

        # Rule 4: step_offset length < 1e-9, one turn at most, and the source inside its sector
        off_len_sq = sum(o * o for o in self.step_offset)
        if (off_len_sq < 1e-18 and abs(self.step_angle) * self.step_count <= 360.0 + 1e-6
                and self._radial_fold_fits()):
            return "fold_radial"

        # Rule 5: otherwise fall back to instances
        return "instances"

    def _radial_fold_fits(self) -> bool:
        """True when the radial fold draws every copy whole. It turns forward from angle 0 and
        looks at the two copies nearest a point, so the step must be positive and the source
        must lie within one step of angle 0 on both sides (a source modelled at +Y, or one
        wider than two steps, goes to the instance loop)."""
        if self.step_angle < 0.0:
            return False
        if self.step_count == 1:
            return True
        box, _err = self._box()
        if box is None:
            return True         # nothing known about the source: keep the fold
        lo, hi = box
        c = self.step_center
        worst = 0.0
        for x in (lo.x, hi.x):
            for y in (lo.y, hi.y):
                for z in (lo.z, hi.z):
                    a = self._angle(x - c[0], y - c[1], z - c[2], math.atan2)
                    worst = max(worst, abs(a))
        return worst < math.radians(self.step_angle)

    def _angle(self, x, y, z, atan2):
        """The angle about `step_axis` of a point relative to `step_center`."""
        if self.step_axis == "X":
            return atan2(z, y)
        if self.step_axis == "Y":
            return atan2(x, z)
        return atan2(y, x)

    def _fold_shift(self):
        """Where the linear folds take their cell centres from: the source's box centre, so a
        source modelled away from the origin still sits in the middle of its cell."""
        box, _err = self._box()
        if box is None:
            return (0.0, 0.0, 0.0)
        c = (box[0] + box[1]) * 0.5
        return (c.x, c.y, c.z)

    # ── Overlap handling ──────────────────────────────────────────────

    def use_multi_cell(self) -> bool:
        if self.overlap_mode == "always":
            return True
        if self.overlap_mode == "never":
            return False
        return self.needs_multi_cell() or (self.reads_copy_index() and self.copy_count() > 1)

    def needs_multi_cell(self) -> bool:
        """Returns True if spacing along any arrayed axis/direction is smaller than source extent."""
        strat = self.strategy()
        if strat not in ("fold_grid", "fold_step_linear"):
            return False
        box, err = self._box()
        if err is not None:
            fld_logger.warn(
                f"SdfArrayField.needs_multi_cell: {type(self.source).__name__}."
                f"bounding_box() failed ({err}); assuming multi-cell IS needed."
            )
            return True
        return self._extent_over_step(box) > 1.0

    def _extent_over_step(self, box) -> float:
        """The source's largest extent along an arrayed direction, in steps of that direction."""
        ext = (box[1].x - box[0].x, box[1].y - box[0].y, box[1].z - box[0].z)
        if self.mode == "grid":
            return max([ext[k] / max(abs(self.spacing[k]), 1e-9)
                        for k in range(3) if self.counts[k] > 1], default=0.0)
        o = self.step_offset
        o_len = math.sqrt(sum(v * v for v in o))
        if self.step_count < 2 or o_len <= 1e-9:
            return 0.0
        return sum(ext[k] * abs(o[k]) for k in range(3)) / (o_len * o_len)

    # ── Bounds and Lipschitz ──────────────────────────────────────────

    def lipschitz(self) -> float:
        with copy_index.over(self.copy_count()):
            return self.source.lipschitz()

    def scan_bound(self, h: float) -> float:
        with copy_index.over(self.copy_count()):
            return self.source.scan_bound(h)

    def bounding_box(self):
        bb_min, bb_max = self._need_box()
        strat = self.strategy()
        if strat in ("fold_grid", "fold_step_linear"):
            if strat == "fold_grid":
                reach = [(self.counts[k] - 1) * self.spacing[k] for k in range(3)]
            else:
                reach = [(self.step_count - 1) * o for o in self.step_offset]
            return (bb_min + FreeCAD.Vector(*(min(0.0, r) for r in reach)),
                    bb_max + FreeCAD.Vector(*(max(0.0, r) for r in reach)))

        corners = [
            FreeCAD.Vector(x, y, z)
            for x in (bb_min.x, bb_max.x)
            for y in (bb_min.y, bb_max.y)
            for z in (bb_min.z, bb_max.z)
        ]
        if strat == "fold_radial":
            c = self.step_center
            along = AXES[self.step_axis]
            r_max = max(math.sqrt(sum((p[k] - c[k]) ** 2 for k in range(3) if k != along))
                        for p in ((v.x, v.y, v.z) for v in corners))
            lo = [c[k] - r_max for k in range(3)]
            hi = [c[k] + r_max for k in range(3)]
            lo[along] = (bb_min.x, bb_min.y, bb_min.z)[along]
            hi[along] = (bb_max.x, bb_max.y, bb_max.z)[along]
            return FreeCAD.Vector(*lo), FreeCAD.Vector(*hi)

        # "instances": transform the eight source-box corners by each T_i and take the union
        mats, _inv_mats, _spheres, miscs = self._get_instance_transforms()
        pts = [M.multVec(corn) for M, misc in zip(mats, miscs) if misc[1] >= 0.5
               for corn in corners]
        if not pts:
            return FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 0)
        return (FreeCAD.Vector(min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)),
                FreeCAD.Vector(max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))

    # ── Instance Transforms & SSBO Packing ────────────────────────────

    def _warn_formula(self, text):
        if not self._warned_formula:
            fld_logger.warn(f"SdfArrayField: {text}, using default")
            self._warned_formula = True

    def _compile_formula(self, name):
        text = getattr(self, name)
        if not text.strip():
            return None
        try:
            return safe_compile(text)
        except (ValueError, SyntaxError) as e:
            self._warn_formula(f"{name} compilation failed ({e})")
            return None

    def _formula_value(self, name, code, scope, default):
        if code is None:
            return default
        try:
            return float(eval(code, scope))
        except Exception as e:
            self._warn_formula(f"{name} eval failed ({e})")
            return default

    def _get_instance_transforms(self):
        """(mats, inv_mats, spheres, miscs) for each instance of a step-mode array."""
        if self._transforms is None:
            self._transforms = self._make_instance_transforms()
        return self._transforms

    def _make_instance_transforms(self):
        n = self.step_count
        if n > MAX_INSTANCES:
            if not self._warned_cap:
                fld_logger.warn(
                    f"SdfArrayField: step_count={n} exceeds 256-instance cap on instance path; clamping to 256."
                )
                self._warned_cap = True
            n = MAX_INSTANCES

        a_hat = {"X": FreeCAD.Vector(1, 0, 0), "Y": FreeCAD.Vector(0, 1, 0)}.get(
            self.step_axis, FreeCAD.Vector(0, 0, 1))
        c = FreeCAD.Vector(*self.step_center)

        box, _err = self._box()
        if box is not None:
            bb_min, bb_max = box
            p_src = (bb_min + bb_max) * 0.5
            r_src = (bb_max - bb_min).Length * 0.5
        else:
            p_src = FreeCAD.Vector(0, 0, 0)
            r_src = 1.0

        v = (p_src - c) - ((p_src - c).dot(a_hat)) * a_hat
        if v.Length > 1e-6:
            u_hat = v.normalize()
        else:
            ref, _ = _perp_pair(a_hat)
            u_hat = ref.normalize()

        off = FreeCAD.Vector(*self.step_offset)
        rise_comp = off.dot(a_hat)
        planar_part = off - rise_comp * a_hat
        planar_len = planar_part.Length

        mats = []
        inv_mats = []
        spheres = []
        miscs = []

        codes = {name: self._compile_formula(name) for name in
                 ("angle_formula", "radius_formula", "rise_formula", "scale_formula")}

        for i in range(n):
            t_param = float(i) / max(n - 1, 1)
            scope = dict(EVAL_NS)
            scope.update({"i": i, "n": n, "t": t_param})

            def value(name, default):
                return self._formula_value(name, codes[name], scope, default)

            ang_i = value("angle_formula", i * self.step_angle)
            rad_i = value("radius_formula", i * planar_len)         # planar offset along u_hat
            rise_i = value("rise_formula", i * rise_comp)           # offset along a_hat
            scale_i = value("scale_formula", float(self.step_scale ** i))

            rot = FreeCAD.Rotation(a_hat, ang_i)
            rot_mat = rot.toMatrix()

            disp = u_hat * rad_i + a_hat * rise_i - c * scale_i
            trans = c + rot_mat.multVec(disp)

            M = FreeCAD.Matrix(
                rot_mat.A11 * scale_i, rot_mat.A12 * scale_i, rot_mat.A13 * scale_i, trans.x,
                rot_mat.A21 * scale_i, rot_mat.A22 * scale_i, rot_mat.A23 * scale_i, trans.y,
                rot_mat.A31 * scale_i, rot_mat.A32 * scale_i, rot_mat.A33 * scale_i, trans.z,
                0.0, 0.0, 0.0, 1.0,
            )
            degenerate = abs(scale_i) < _MIN_COPY_SCALE
            # A zero-scale copy has no volume and no inverse: disabled like a skipped copy,
            # which every consumer of misc[1] already leaves out.
            invM = FreeCAD.Matrix() if degenerate else M.inverse()

            # Bounding sphere
            c_i = M.multVec(p_src)
            R_i = abs(scale_i) * r_src
            sphere_i = (c_i.x, c_i.y, c_i.z, R_i)

            enabled = 0.0 if (degenerate or i in self.skipped) else 1.0
            misc_i = (scale_i, enabled, 0.0, 0.0)

            mats.append(M)
            inv_mats.append(invM)
            spheres.append(sphere_i)
            miscs.append(misc_i)

        return mats, inv_mats, spheres, miscs

    def pack_instances(self) -> np.ndarray:
        mats, inv_mats, spheres, miscs = self._get_instance_transforms()
        n = len(mats)
        buf = np.zeros((n, 20), dtype=np.float32)
        for i in range(n):
            m = inv_mats[i]
            buf[i, 0:12] = (m.A11, m.A12, m.A13, m.A14,       # inv0
                            m.A21, m.A22, m.A23, m.A24,       # inv1
                            m.A31, m.A32, m.A33, m.A34)       # inv2
            buf[i, 12:16] = spheres[i]
            buf[i, 16:20] = miscs[i]
        return buf

    def ssbo_packer(self, name: str) -> np.ndarray:
        return self.pack_instances()

    # ── Drawn copies ──────────────────────────────────────────────────

    def draw_copies(self):
        """[(field, [FreeCAD.Placement, ...])]: the distinct copies and where each stands, or
        None when the array has to be baked whole (one copy, too many, a scaled copy, or
        copies wider than the folds the CPU field uses can hold). Copies whose per-copy values
        agree are one entry. The fields are the same objects on every call."""
        if self._drawn is None:
            self._drawn = self._split_copies() or ()
        return list(self._drawn) or None

    def _split_copies(self):
        n = self.copy_count()
        if not 2 <= n <= MAX_DRAWN_COPIES or self._box()[0] is None:
            return None
        if self.mode == "grid" or self.strategy() == "fold_step_linear":
            if self._extent_over_step(self._box()[0]) > 2.0 or (
                    self.overlap_mode == "never" and self.needs_multi_cell()):
                return None
        if self.mode == "grid":
            cx, cy, _cz = self.counts
            places = [(i, FreeCAD.Placement(
                FreeCAD.Vector(self.spacing[0] * (i % cx), self.spacing[1] * (i // cx % cy),
                               self.spacing[2] * (i // (cx * cy))), FreeCAD.Rotation()))
                for i in range(n)]
        elif self.strategy() == "fold_step_linear":
            # Not the instance transforms: those step outward from the axis, this fold along
            # the offset itself.
            places = [(i, FreeCAD.Placement(FreeCAD.Vector(*(i * o for o in self.step_offset)),
                                            FreeCAD.Rotation())) for i in range(n)]
        else:
            mats, _inv, _spheres, miscs = self._get_instance_transforms()
            if any(m[1] >= 0.5 and abs(m[0] - 1.0) > 1e-9 for m in miscs):
                return None
            places = [(i, FreeCAD.Placement(M)) for i, (M, m) in enumerate(zip(mats, miscs))
                      if m[1] >= 0.5]
        values = copy_index.per_copy_values(self.source)
        groups = {}
        for i, place in places:
            key = tuple(v.at(i) for v in values)
            if key not in groups:
                groups[key] = (copy_index.SdfCopyField(self.source, i), [])
            else:
                groups[key][0].copies.append(i)
            groups[key][1].append(place)
        return tuple(groups.values())

    # ------------------------------------------------------------------
    # Folds: the candidate copies of a point as [(copy index, point in the source's frame)]
    # ------------------------------------------------------------------

    def _cells(self, f, n):
        """Candidate cells (0..n-1) of a point `f` steps along an arrayed direction."""
        if n == 1:
            return [np.zeros_like(f)]
        if not self.use_multi_cell():
            return [np.clip(np.round(f), 0, n - 1)]
        i0 = np.clip(np.floor(f), 0, n - 1)
        return [i0, np.clip(i0 + 1, 0, n - 1)]

    def _fold_candidates(self, pts):
        """[((N,) int index, (N, 3) float32 points)] for (N, 3) `pts`; every strategy but the
        instance loop."""
        strat = self.strategy()
        if strat == "fold_radial":
            return self._radial_candidates(pts)
        shift = np.array(self._fold_shift(), dtype=np.float32)
        rel = pts - shift
        if strat == "fold_grid":
            cx, cy, _cz = self.counts
            step = np.array([_nonzero(s) for s in self.spacing])
            axes = [self._cells(rel[:, k] / step[k], self.counts[k]) for k in range(3)]
            out = []
            for ix in axes[0]:
                for iy in axes[1]:
                    for iz in axes[2]:
                        cell = np.stack([ix, iy, iz], axis=-1)
                        index = ix + cx * (iy + cy * iz)
                        out.append((index.astype(np.int64), (pts - cell * step).astype(pts.dtype)))
            return out
        o = np.array(self.step_offset)
        cells = self._cells(rel @ o / max(float(o @ o), 1e-12), self.step_count)
        return [(i.astype(np.int64), (pts - np.outer(i, o)).astype(pts.dtype)) for i in cells]

    def _radial_candidates(self, pts):
        n = self.step_count
        sector = math.radians(self.step_angle)
        c = np.array(self.step_center)
        x, y, z = (pts[:, k] - c[k] for k in range(3))
        a = self._angle(x, y, z, np.arctan2)
        if self._full_turn():
            i0 = np.mod(np.floor(np.mod(a, 2.0 * np.pi) / sector), n)
            i1 = np.mod(i0 + 1, n)
        else:
            # Measured from the middle of the arc, so the cut is in the middle of the gap.
            mid = 0.5 * (n - 1) * sector
            a = np.mod(a - mid + np.pi, 2.0 * np.pi) - np.pi + mid
            i0 = np.clip(np.floor(a / sector), 0, n - 1)
            i1 = np.clip(i0 + 1, 0, n - 1)
        out = []
        for i in (i0, i1):
            cos_a, sin_a = np.cos(-i * sector), np.sin(-i * sector)
            if self.step_axis == "X":
                q = (x, cos_a * y - sin_a * z, sin_a * y + cos_a * z)
            elif self.step_axis == "Y":
                q = (sin_a * z + cos_a * x, y, cos_a * z - sin_a * x)
            else:  # "Z"
                q = (cos_a * x - sin_a * y, sin_a * x + cos_a * y, z)
            out.append((i.astype(np.int64),
                        np.stack([q[k] + c[k] for k in range(3)], axis=-1).astype(pts.dtype)))
        return out

    def _full_turn(self) -> bool:
        return abs(abs(self.step_angle) * self.step_count - 360.0) < 1e-6

    # ── Evaluation ────────────────────────────────────────────────────

    def evaluate(self, point: FreeCAD.Vector) -> float:
        if self.strategy() != "instances":
            pts = np.array([[point.x, point.y, point.z]], dtype=np.float64)
            best = 1e30
            for index, q in self._fold_candidates(pts):
                with copy_index.at(index[0]):
                    best = min(best, self.source.evaluate(FreeCAD.Vector(*(float(c) for c in q[0]))))
            return best
        _mats, inv_mats, _spheres, miscs = self._get_instance_transforms()
        best = 1e30
        for i, (invM, misc) in enumerate(zip(inv_mats, miscs)):
            if misc[1] < 0.5:
                continue
            with copy_index.at(i):
                best = min(best, misc[0] * self.source.evaluate(invM.multVec(point)))
        return best

    def _source_grids(self, batches):
        """The source at each `(copy index or (N,) indices, (N, 3) points)` of `batches`, as a list
        of (N,) arrays. Copies whose per-copy values agree are evaluated together: a source is
        far cheaper on one large batch than on one small batch per copy."""
        sizes = np.cumsum([0] + [len(p) for _i, p in batches])
        pts = np.concatenate([p for _i, p in batches])
        if not self.reads_copy_index():
            vals = np.asarray(self.source.evaluate_grid(pts), dtype=np.float32)
        else:
            alike = self._alike()
            index = np.concatenate([alike[np.broadcast_to(i, len(p))] for i, p in batches])
            vals = np.empty(len(pts), dtype=np.float32)
            for i in np.unique(index):
                sel = index == i
                with copy_index.at(i):
                    vals[sel] = self.source.evaluate_grid(pts[sel])
        return [vals[a:b] for a, b in zip(sizes, sizes[1:])]

    def _alike(self):
        """(copy_count,) int array: for each copy, the first copy with the same per-copy values."""
        if self._alike_table is None:
            values = copy_index.per_copy_values(self.source)
            first = {}
            self._alike_table = np.array([first.setdefault(tuple(v.at(i) for v in values), i)
                                          for i in range(self.copy_count())])
        return self._alike_table

    def evaluate_grid(self, points: np.ndarray) -> np.ndarray:
        pts = np.asarray(points, dtype=np.float32)
        if len(pts) == 0:
            return np.zeros(0, dtype=np.float32)
        if self.strategy() != "instances":
            return np.minimum.reduce(self._source_grids(self._fold_candidates(pts)))
        return self._nearest_instances(pts)

    def _nearest_instances(self, pts):
        """The least of every copy at `pts`. A copy is only evaluated where the distance to its box
        is below what a nearer copy already gave, so the cost follows the copies that matter,
        not their count."""
        _mats, inv_mats, _spheres, miscs = self._get_instance_transforms()
        on = [i for i, m in enumerate(miscs) if m[1] >= 0.5]
        out = np.full(len(pts), 1e30, dtype=np.float32)
        if not on:
            return out
        inv = np.array([[[m.A11, m.A12, m.A13, m.A14], [m.A21, m.A22, m.A23, m.A24],
                         [m.A31, m.A32, m.A33, m.A34]] for m in (inv_mats[i] for i in on)])
        scale = np.array([miscs[i][0] for i in on], dtype=np.float32)
        copies = np.array(on)
        box = self._snug_box(refine=len(pts) >= 256)
        for a in range(0, len(pts), 50000):
            P = pts[a:a + 50000]
            q = np.einsum("cij,nj->cni", inv[:, :, :3], P) + inv[:, None, :, 3]     # (copies, n, 3)
            if box is None:
                bound = np.full(q.shape[:2], -np.inf)
            else:
                gap = np.maximum(np.maximum(box[0] - q, q - box[1]), 0.0)
                bound = np.sqrt((gap * gap).sum(-1)) * np.abs(scale)[:, None]
            n = np.arange(len(P))
            first = bound.argmin(axis=0)
            best = scale[first] * self._source_grids(
                [(copies[first], q[first, n].astype(np.float32))])[0]
            todo = bound < best
            todo[first, n] = False
            c, k = np.nonzero(todo)
            if len(c):
                vals = scale[c] * self._source_grids([(copies[c], q[c, k].astype(np.float32))])[0]
                np.minimum.at(best, k, vals)
            out[a:a + 50000] = best
        return out

    def _snug_box(self, refine):
        """(lo, hi) of the source over every copy as arrays, or None when unknown. `refine`
        shrinks it to the cells of a coarse grid the source can reach: a shape cut out of large
        ones reports a box many times its size. Kept, so it is paid for once."""
        if self._snug is None and refine:
            box, _err = self._box()
            if box is not None:
                lo, hi = (np.array([v.x, v.y, v.z]) for v in box)
                n, cell = 16, (hi - lo) / 16
                at = np.stack(np.meshgrid(*(lo[k] + cell[k] * (np.arange(n) + 0.5) for k in range(3)),
                                          indexing="ij"), axis=-1).reshape(-1, 3).astype(np.float32)
                reach = 0.5 * float(np.linalg.norm(cell)) * max(1.0, self.lipschitz())
                hit = np.zeros(len(at), dtype=bool)
                for i in np.unique(self._alike()) if self.reads_copy_index() else (0,):
                    with copy_index.at(i):
                        hit |= np.asarray(self.source.evaluate_grid(at)) <= reach
                if hit.any():
                    lo, hi = at[hit].min(axis=0) - cell / 2, at[hit].max(axis=0) + cell / 2
                self._snug = (lo, hi)
        if self._snug is not None:
            return self._snug
        box, _err = self._box()
        return None if box is None else tuple(np.array([v.x, v.y, v.z]) for v in box)

    # ── GLSL Generation ───────────────────────────────────────────────

    def to_glsl(self, ctx, point_var="p"):
        return self._emit(ctx, point_var, False)

    def to_glsl_sample(self, ctx, point_var="p"):
        if getattr(self, "surface_id", SURFACE_ID_UNSET) < SURFACE_ID_UNSET and getattr(self.source, "surface_id", SURFACE_ID_UNSET) == SURFACE_ID_UNSET:
            setattr(self.source, "surface_id", self.surface_id)
        return self._emit(ctx, point_var, True)

    def _source_fn(self, ctx, sample):
        """call(point expr, copy index expr) -> GLSL evaluating the source there. The source is
        emitted once, in a function."""
        expr = (self.source.to_glsl_sample if sample else self.source.to_glsl)(ctx, "q")
        fn = ctx.get_unique_name("arr_srcs" if sample else "arr_src")
        if self._needs_index(sample):
            copy_index.glsl_wrapper(ctx, fn, expr, sample)
            return lambda p, i: f"{fn}({p}, {i})"
        ctx.add_custom_helper(fn, f"float {fn}(vec3 q) {{ return {expr}; }}\n")
        return lambda p, i: f"{fn}({p})"

    def _needs_index(self, sample):
        """Whether the GLSL must know which copy it evaluates: the source reads it, or this is
        the baked sample, which keeps the nearest copy's number for a material."""
        return sample or self.reads_copy_index()

    def _emit(self, ctx, point_var, sample):
        strat = self.strategy()
        least = "fld_min" if sample else "min"
        if strat == "instances":
            return self._emit_instances(ctx, point_var, sample)
        if strat == "fold_radial":
            call = self._source_fn(ctx, sample)
            n_u = ctx.uniform("float", float(self.step_count))
            span_u = ctx.uniform("float", math.radians(abs(self.step_angle) * self.step_count))
            wrap_u = ctx.uniform("float", 1.0 if self._full_turn() else 0.0)
            c_u = ctx.uniform("vec3", self.step_center)
            ax = self.step_axis.lower() if self.step_axis in ("X", "Y") else "z"
            ctx.add_custom_helper("arr_radial_idx", _GLSL_ARRAY_RADIAL_IDX)
            ctx.add_custom_helper(f"arr_radial_{ax}", _GLSL_ARRAY_RADIAL[ax])
            ctx.add_custom_helper(f"arr_radial_copy_{ax}", _GLSL_ARRAY_RADIAL_COPY[ax])
            calls = []
            for k in ("0.0", "1.0"):
                args = f"({point_var}, {n_u}, {span_u}, {k}, {wrap_u}, {c_u})"
                calls.append(call(f"arr_radial_{ax}{args}", f"arr_radial_copy_{ax}{args}"))
            return f"{least}({calls[0]}, {calls[1]})"

        # The linear folds measure from the source's own centre (`_fold_shift`).
        multi = self.use_multi_cell()
        shift_u = ctx.uniform("vec3", self._fold_shift())
        rel = f"(({point_var}) - {shift_u})"
        if strat == "fold_grid":
            sp_u = ctx.uniform("vec3", self.spacing)
            cn_u = ctx.uniform("vec3", tuple(float(c) for c in self.counts))
            args = f"{rel}, {sp_u}, {cn_u}"
            offsets = [f"vec3({ix}.0, {iy}.0, {iz}.0)"
                       for ix in range(2 if self.counts[0] > 1 else 1)
                       for iy in range(2 if self.counts[1] > 1 else 1)
                       for iz in range(2 if self.counts[2] > 1 else 1)]
            name, src, src_idx = "arr_linear", _GLSL_ARRAY_LINEAR, _GLSL_ARRAY_LINEAR_IDX
            copy_src = _GLSL_ARRAY_LINEAR_COPY
        else:
            o_u = ctx.uniform("vec3", self.step_offset)
            n_u = ctx.uniform("float", float(self.step_count))
            args = f"{rel}, {o_u}, {n_u}"
            offsets = ["0.0", "1.0"]
            name, src, src_idx = "arr_linear_dir", _GLSL_ARRAY_LINEAR_DIR, _GLSL_ARRAY_LINEAR_DIR_IDX
            copy_src = _GLSL_ARRAY_LINEAR_DIR_COPY
        if not multi:
            # One cell: the source goes in place, at the folded point. A source that reads the
            # copy index gets here only with overlap mode "never", and then through a wrapper.
            ctx.add_custom_helper(name, src)
            folded = f"({name}({args}) + {shift_u})"
            if not self._needs_index(sample):
                return (self.source.to_glsl_sample if sample else self.source.to_glsl)(ctx, folded)
            ctx.add_custom_helper(f"{name}_near", _GLSL_ARRAY_NEAR[name])
            return self._source_fn(ctx, sample)(folded, f"{name}_near({args})")
        call = self._source_fn(ctx, sample)
        ctx.add_custom_helper(f"{name}_idx", src_idx)
        if self._needs_index(sample):
            ctx.add_custom_helper(f"{name}_copy", copy_src)
        result = None
        for k in offsets:
            one = call(f"({name}_idx({args}, {k}) + {shift_u})", f"{name}_copy({args}, {k})")
            result = one if result is None else f"{least}({result}, {one})"
        return result

    def _emit_instances(self, ctx, point_var, sample):
        call = self._source_fn(ctx, sample)
        buf = ctx.ssbo("arr_inst", self, struct_type="ArrayInstance")
        loop_fn = ctx.get_unique_name("arr_insts" if sample else "arr_inst")
        if sample:
            ret, d = "FldSample", "best.d"
            start = "    FldSample best;\n    best.d  = 1e30;\n    best.id = 65535u;\n"
            take = (f"        FldSample c = {call('q', 'i')};\n"
                    f"        c.d *= ins.misc.x;\n"
                    f"        best = fld_min(best, c);\n")
        else:
            ret, d = "float", "best"
            start = "    float best = 1e30;\n"
            take = f"        best = min(best, ins.misc.x * {call('q', 'i')});\n"
        ctx.add_custom_helper(loop_fn, f"""
{ret} {loop_fn}(vec3 p, int n) {{
{start}    for (int i = 0; i < n; ++i) {{
        ArrayInstance ins = {buf}[i];
        if (ins.misc.y < 0.5) continue;
        if (length(p - ins.sphere.xyz) - ins.sphere.w >= {d}) continue;
        vec3 q = vec3(dot(ins.inv0.xyz, p) + ins.inv0.w,
                      dot(ins.inv1.xyz, p) + ins.inv1.w,
                      dot(ins.inv2.xyz, p) + ins.inv2.w);
{take}    }}
    return best;
}}
""")
        n_u = ctx.uniform("int", int(min(self.step_count, MAX_INSTANCES)))
        return f"{loop_fn}({point_var}, {n_u})"


_GLSL_ARRAY_LINEAR = """
vec3 arr_linear(vec3 p, vec3 s, vec3 n) {
    vec3 sa = vec3(abs(s.x) < 1e-6 ? 1e-6 : s.x,
                   abs(s.y) < 1e-6 ? 1e-6 : s.y,
                   abs(s.z) < 1e-6 ? 1e-6 : s.z);
    vec3 id = clamp(round(p / sa), vec3(0.0), max(n - 1.0, vec3(0.0)));
    return p - sa * id;
}
"""

_GLSL_ARRAY_LINEAR_IDX = """
vec3 arr_linear_idx(vec3 p, vec3 s, vec3 n, vec3 offset_idx) {
    vec3 sa = vec3(abs(s.x) < 1e-6 ? 1e-6 : s.x,
                   abs(s.y) < 1e-6 ? 1e-6 : s.y,
                   abs(s.z) < 1e-6 ? 1e-6 : s.z);
    vec3 i0 = clamp(floor(p / sa), vec3(0.0), max(n - 1.0, vec3(0.0)));
    vec3 id = clamp(i0 + offset_idx, vec3(0.0), max(n - 1.0, vec3(0.0)));
    return p - sa * id;
}
"""

# The copy number of the cell the matching fold above picks (X fastest, then Y, then Z).
_GLSL_ARRAY_LINEAR_COPY = """
int arr_linear_copy(vec3 p, vec3 s, vec3 n, vec3 offset_idx) {
    vec3 sa = vec3(abs(s.x) < 1e-6 ? 1e-6 : s.x,
                   abs(s.y) < 1e-6 ? 1e-6 : s.y,
                   abs(s.z) < 1e-6 ? 1e-6 : s.z);
    vec3 i0 = clamp(floor(p / sa), vec3(0.0), max(n - 1.0, vec3(0.0)));
    vec3 id = clamp(i0 + offset_idx, vec3(0.0), max(n - 1.0, vec3(0.0)));
    return int(id.x + n.x * (id.y + n.y * id.z) + 0.5);
}
"""

_GLSL_ARRAY_LINEAR_DIR = """
vec3 arr_linear_dir(vec3 p, vec3 o, float n) {
    float oo = max(dot(o, o), 1e-12);
    float i = clamp(round(dot(p, o) / oo), 0.0, max(n - 1.0, 0.0));
    return p - o * i;
}
"""

_GLSL_ARRAY_LINEAR_DIR_IDX = """
vec3 arr_linear_dir_idx(vec3 p, vec3 o, float n, float offset_step) {
    float oo = max(dot(o, o), 1e-12);
    float i0 = clamp(floor(dot(p, o) / oo), 0.0, max(n - 1.0, 0.0));
    float id = clamp(i0 + offset_step, 0.0, max(n - 1.0, 0.0));
    return p - o * id;
}
"""

_GLSL_ARRAY_LINEAR_DIR_COPY = """
int arr_linear_dir_copy(vec3 p, vec3 o, float n, float offset_step) {
    float oo = max(dot(o, o), 1e-12);
    float i0 = clamp(floor(dot(p, o) / oo), 0.0, max(n - 1.0, 0.0));
    return int(clamp(i0 + offset_step, 0.0, max(n - 1.0, 0.0)) + 0.5);
}
"""

# The copy number of the one cell `arr_linear` / `arr_linear_dir` picks.
_GLSL_ARRAY_NEAR = {
    "arr_linear": """
int arr_linear_near(vec3 p, vec3 s, vec3 n) {
    vec3 sa = vec3(abs(s.x) < 1e-6 ? 1e-6 : s.x,
                   abs(s.y) < 1e-6 ? 1e-6 : s.y,
                   abs(s.z) < 1e-6 ? 1e-6 : s.z);
    vec3 id = clamp(round(p / sa), vec3(0.0), max(n - 1.0, vec3(0.0)));
    return int(id.x + n.x * (id.y + n.y * id.z) + 0.5);
}
""",
    "arr_linear_dir": """
int arr_linear_dir_near(vec3 p, vec3 o, float n) {
    float oo = max(dot(o, o), 1e-12);
    return int(clamp(round(dot(p, o) / oo), 0.0, max(n - 1.0, 0.0)) + 0.5);
}
"""}

# Copy index of the point at angle `a`: the cell it is in, plus `offset_step`. A partial arc
# measures from its middle, so the cut is in the middle of the gap and each end copy is whole.
_GLSL_ARRAY_RADIAL_IDX = """
float arr_radial_idx(float a, float n, float sector, float offset_step, float wrap) {
    const float TAU = 6.283185307179586;
    if (wrap > 0.5) {
        float i0 = mod(floor(mod(a, TAU) / sector), n);
        return mod(i0 + offset_step, n);
    }
    float mid = 0.5 * (n - 1.0) * sector;
    a = mod(a - mid + 0.5 * TAU, TAU) - 0.5 * TAU + mid;
    float last = max(n - 1.0, 0.0);
    return clamp(clamp(floor(a / sector), 0.0, last) + offset_step, 0.0, last);
}
"""


def _radial_glsl(ax, angle, turned):
    return f"""
vec3 arr_radial_{ax}(vec3 p, float n, float span_rad, float offset_step, float wrap, vec3 c_in) {{
    float sector = span_rad / max(n, 1.0);
    vec3 p_rel = p - c_in;
    float ang = -arr_radial_idx({angle}, n, sector, offset_step, wrap) * sector;
    float c = cos(ang), s = sin(ang);
    return {turned} + c_in;
}}
"""


def _radial_copy_glsl(ax, angle):
    return f"""
int arr_radial_copy_{ax}(vec3 p, float n, float span_rad, float offset_step, float wrap, vec3 c_in) {{
    vec3 p_rel = p - c_in;
    return int(arr_radial_idx({angle}, n, span_rad / max(n, 1.0), offset_step, wrap) + 0.5);
}}
"""


_RADIAL = {
    "x": ("atan(p_rel.z, p_rel.y)",
          "vec3(p_rel.x, c * p_rel.y - s * p_rel.z, s * p_rel.y + c * p_rel.z)"),
    "y": ("atan(p_rel.x, p_rel.z)",
          "vec3(s * p_rel.z + c * p_rel.x, p_rel.y, c * p_rel.z - s * p_rel.x)"),
    "z": ("atan(p_rel.y, p_rel.x)",
          "vec3(c * p_rel.x - s * p_rel.y, s * p_rel.x + c * p_rel.y, p_rel.z)"),
}
_GLSL_ARRAY_RADIAL = {ax: _radial_glsl(ax, a, t) for ax, (a, t) in _RADIAL.items()}
_GLSL_ARRAY_RADIAL_COPY = {ax: _radial_copy_glsl(ax, a) for ax, (a, _t) in _RADIAL.items()}
