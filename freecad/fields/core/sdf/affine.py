# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.sdf.affine

One frozen value for the map x -> L x + t, L any invertible 3x3 matrix. Every
move-plus-scale computation in the SDF and graph layers goes through it.
"""
import numbers

import FreeCAD
import numpy as np

from freecad.fields.core.sdf.sdf_field import placement_matrix


def _scale_triple(scale):
    """(sx, sy, sz) floats from a number or a 3-sequence; ValueError unless all are > 0."""
    items = (scale, scale, scale) if isinstance(scale, numbers.Real) and not isinstance(
        scale, bool) else scale
    ok = isinstance(items, (tuple, list, np.ndarray)) and len(items) == 3
    vals = []
    if ok:
        for v in items:
            if isinstance(v, bool) or not isinstance(v, numbers.Real):
                ok = False
                break
            vals.append(float(v))
    if not ok or not all(v > 0.0 for v in vals):
        raise ValueError(f"scale must be > 0, got {scale!r}")
    return tuple(vals)


def _vec(p):
    """`p` as a new FreeCAD.Vector (multVec returns a new one; the caller's is never changed)."""
    if isinstance(p, FreeCAD.Vector):
        return p
    return FreeCAD.Vector(float(p[0]), float(p[1]), float(p[2]))


class Affine:
    """The map x -> L x + t as a (4, 4) float64 matrix, local -> outer. Immutable."""

    __slots__ = ("_m", "_inv", "_scales", "_fm", "_finv")

    def __init__(self, matrix, _scales=None):
        m = np.array(matrix, dtype=np.float64, copy=True).reshape(4, 4)
        m.flags.writeable = False
        object.__setattr__(self, "_m", m)
        # The exact per-axis scale when L = R * diag(scale) is known by construction
        # (from_placement): its singular values then are the scales, without SVD rounding.
        object.__setattr__(self, "_scales", _scales)
        inv = np.linalg.inv(m)
        inv.flags.writeable = False
        object.__setattr__(self, "_inv", inv)
        object.__setattr__(self, "_fm", FreeCAD.Matrix(*[float(v) for v in m.ravel()]))
        object.__setattr__(self, "_finv", FreeCAD.Matrix(*[float(v) for v in inv.ravel()]))

    def __setattr__(self, name, value):
        raise AttributeError("Affine is immutable")

    @classmethod
    def identity(cls):
        return cls(np.eye(4))

    @classmethod
    def from_placement(cls, pl, scale=(1.0, 1.0, 1.0)):
        """x -> pl(S x), S = diag(scale). A float scale means (s, s, s)."""
        sx, sy, sz = _scale_triple(scale)
        return cls(placement_matrix(pl, dtype=np.float64) @ np.diag([sx, sy, sz, 1.0]),
                   _scales=(sx, sy, sz))

    def matrix(self):
        return self._m.copy()

    def inverse_matrix(self):
        return self._inv.copy()

    def inverse(self):
        return Affine(self._inv)

    def compose(self, inner):
        """self o inner: a.compose(b).apply(x) == a.apply(b.apply(x))."""
        return Affine(self._m @ inner._m)

    def apply(self, p):
        return self._fm.multVec(_vec(p))

    def apply_inverse(self, p):
        return self._finv.multVec(_vec(p))

    def apply_grid(self, pts):
        pts = np.asarray(pts, dtype=np.float64)
        return pts @ self._m[:3, :3].T + self._m[:3, 3]

    def apply_inverse_grid(self, pts):
        pts = np.asarray(pts, dtype=np.float64)
        return pts @ self._inv[:3, :3].T + self._inv[:3, 3]

    def singular_values(self):
        """Singular values of L, descending."""
        if self._scales is not None:
            return np.array(sorted(self._scales, reverse=True), dtype=np.float64)
        return np.linalg.svd(self._m[:3, :3], compute_uv=False)

    def min_scale(self) -> float:
        return float(self.singular_values()[-1])

    def max_scale(self) -> float:
        return float(self.singular_values()[0])

    def is_rigid(self, tol=1e-9) -> bool:
        """L orthonormal with determinant +1."""
        L = self._m[:3, :3]
        return bool(np.allclose(L @ L.T, np.eye(3), atol=tol) and np.linalg.det(L) > 0.0)

    def is_identity(self, tol=1e-12) -> bool:
        return bool(np.allclose(self._m, np.eye(4), atol=tol))

    def uniform_scale(self, tol=1e-9):
        """s when L is s times a rotation, else None."""
        if self._scales is not None:
            return self._scales[0] if self._scales[0] == self._scales[1] == self._scales[2] \
                else None
        L = self._m[:3, :3]
        s = float(np.linalg.norm(L[:, 0]))   # exact for an axis-aligned L, one ulp otherwise
        if s <= 0.0 or np.linalg.det(L) <= 0.0:
            return None
        return s if np.allclose(L / s @ (L / s).T, np.eye(3), atol=tol) else None

    def placement(self):
        """The rigid part as a FreeCAD.Placement. ValueError unless is_rigid()."""
        if not self.is_rigid():
            raise ValueError("Affine is not rigid; it has no Placement")
        return FreeCAD.Placement(FreeCAD.Matrix(*[float(v) for v in self._m.ravel()]))

    def similarity(self):
        """(Placement, s) when uniform_scale() is not None, else ValueError."""
        s = self.uniform_scale()
        if s is None:
            raise ValueError("Affine is not a similarity (uneven scale or shear)")
        m = self._m.copy()
        m[:3, :3] /= s
        return FreeCAD.Placement(FreeCAD.Matrix(*[float(v) for v in m.ravel()])), s

    def placement_and_scale(self, tol=1e-9):
        """(Placement, (sx, sy, sz)) with self == from_placement(placement, scale) within `tol`.

        Holds when L = R * diag(s), R a rotation and every s > 0: the columns of L are
        mutually orthogonal and det L > 0. The scale is the exact `_scales` when known, else the
        column norms.

        Raises:
            ValueError: L has a shear or a reflection.
        """
        L = self._m[:3, :3]
        if self._scales is not None:
            s = np.array(self._scales, dtype=np.float64)
        else:
            s = np.linalg.norm(L, axis=0)
            gram = L.T @ L
            off = gram - np.diag(np.diag(gram))
            if (np.linalg.det(L) <= 0.0 or np.any(s <= 0.0)
                    or np.abs(off).max() > tol * float(s.max()) ** 2):
                raise ValueError("Affine has a shear or a reflection; it is not a placement "
                                 "and a per-axis scale")
        m = self._m.copy()
        m[:3, :3] = L / s
        pl = FreeCAD.Placement(FreeCAD.Matrix(*[float(v) for v in m.ravel()]))
        return pl, tuple(float(v) for v in s)

    def __eq__(self, other):
        return isinstance(other, Affine) and self._m.tobytes() == other._m.tobytes()

    def __hash__(self):
        return hash(self._m.tobytes())

    def __repr__(self):
        return f"Affine({self._m.tolist()})"

    def bounds_of(self, bmin, bmax):
        """Axis-aligned box of the 8 transformed corners. An inverted empty box is returned
        as is (moving its corners would make it span the whole 1e9 cube)."""
        if bmin.x > bmax.x or bmin.y > bmax.y or bmin.z > bmax.z:
            return (bmin, bmax)
        corners = np.array([[x, y, z] for x in (bmin.x, bmax.x) for y in (bmin.y, bmax.y)
                            for z in (bmin.z, bmax.z)], dtype=np.float64)
        out = self.apply_grid(corners)
        lo, hi = out.min(axis=0), out.max(axis=0)
        return (FreeCAD.Vector(*[float(v) for v in lo]), FreeCAD.Vector(*[float(v) for v in hi]))
