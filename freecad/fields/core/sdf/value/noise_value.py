# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.sdf.value.noise_value

`NoiseValueField`: a noise kernel as a spatial value (the Noise 2D / Noise 3D nodes' output).

A world point `p` maps to frame coordinates `q = ((p-c).u, (p-c).w, (p-c).d)` and the kernel
driver (`noise_kernels.base`) samples there; the result is multiplied by the amplitude (mm).
`NoiseParams.dims` decides 2D (z dropped, so the value is constant along `d`) or 3D. A VECTOR
(`components == 3`) is three decorrelated samples at seeds `+0`, `+1`, `+2`, in frame axes.
"""
import dataclasses
import math

import FreeCAD
import numpy as np

from freecad.fields.core.sdf.sdf.noise_kernels import base as _base
from freecad.fields.core.sdf.sdf.noise_kernels import glsl_sources
from freecad.fields.core.sdf.value.value_field import ValueField

_FRAME_HELPER = """vec3 fld_nz_frame(vec3 p, vec3 c, vec3 u, vec3 w, vec3 d) {
    vec3 r = p - c;
    return vec3(dot(r, u), dot(r, w), dot(r, d));
}"""


def make_basis(d, roll: float = 0.0):
    """Orthonormal (u, w) spanning the plane the pattern is drawn in.

    `roll` (degrees) spins that basis about `d` itself. Direction alone cannot
    express it — rotating d about d is the identity — so without a stored roll
    the in-plane orientation of the pattern is not editable at all.
    """
    ref = FreeCAD.Vector(0, 1, 0) if abs(d.x) > 0.9 else FreeCAD.Vector(1, 0, 0)
    u = ref - d * ref.dot(d)
    u = u / u.Length if u.Length > 1e-8 else FreeCAD.Vector(1, 0, 0)
    # u x d, NOT d x u. (u, w, d) is deliberately LEFT-handed: the default
    # direction is (0, 0, -1), and the frame exists so that a vec3 displacement
    # reads the way the top view draws it -- u on +X, w on +Y. `d.cross(u)`
    # is the right-handed choice and lands w on -Y, which leaves the pattern
    # mirrored in y from the top. It looks like a sign typo to anyone tidying this up. It is not.
    w = u.cross(d)
    w = w / w.Length if w.Length > 1e-8 else FreeCAD.Vector(0, 1, 0)
    if abs(roll) > 1e-9:
        rot = FreeCAD.Rotation(d, roll)
        u = rot.multVec(u)
        w = rot.multVec(w)
    return u, w


def roll_from_basis(d, u_vec):
    """Inverse of `make_basis`' roll: the spin of `u_vec` about `d`, in degrees.

    Lets a caller rotate the whole frame (direction + u axis) with one rotation
    and hand the leftover spin back as a roll value.
    """
    u0, _ = make_basis(d)
    return math.degrees(math.atan2(u_vec.dot(d.cross(u0)), u_vec.dot(u0)))


class NoiseValueField(ValueField):
    """A noise kernel sampled in a projection frame.

    Args:
        kernel: a `noise_kernels.NOISE_TYPES` class.
        params: the `NoiseParams` (its `dims` picks 2D or 3D, its `seed` the base seed).
        amplitude: output peak in mm.
        center, direction, roll: the frame; `direction` is `d`, `roll` in degrees.
        components: 1 (VALUE) or 3 (VECTOR, seeds +0/+1/+2).
        shift: None, or a 3-component `ValueField` (mm, along `u, w, d`) added to the point the
            kernel samples at, so each copy of an Array can show another part of the pattern.
            It must be constant inside a copy (`slope() == 0`): the bounds assume it.
    """

    def __init__(self, kernel, params, amplitude=1.0, center=None, direction=None,
                 roll=0.0, components=1, shift=None):
        if shift is not None and (shift.components != 3 or shift.slope() != 0.0):
            raise ValueError("Shift must be the same everywhere in a copy; "
                             "wire the Vector of Random per Copy")
        self.shift = shift
        if components not in (1, 3):
            raise ValueError(f"NoiseValueField: components must be 1 or 3, got {components}")
        d = FreeCAD.Vector(0, 0, -1) if direction is None else FreeCAD.Vector(direction)
        if d.Length < 1e-9:
            raise ValueError("NoiseValueField: direction must be non-zero")
        d = d / d.Length
        self.kernel = kernel
        self.amplitude = float(amplitude)
        self._center = FreeCAD.Vector(0, 0, 0) if center is None else FreeCAD.Vector(center)
        self.roll = float(roll)
        self._components = components
        self._u, self._w = make_basis(d, self.roll)
        self._d = d
        self._params = [dataclasses.replace(params, seed=params.seed + i) for i in range(components)]

    @property
    def components(self):
        return self._components

    def frame(self):
        return (self._center, self._u, self._w, self._d)

    def _q(self, p):
        r = FreeCAD.Vector(p.x - self._center.x, p.y - self._center.y, p.z - self._center.z)
        return r.dot(self._u), r.dot(self._w), r.dot(self._d)

    def evaluate(self, p):
        qx, qy, qz = self._q(p)
        if self.shift is not None:
            sx, sy, sz = self.shift.evaluate(p)
            qx, qy, qz = qx + sx, qy + sy, qz + sz
        vals = tuple(self.amplitude * _base.evaluate_py(self.kernel, qx, qy, qz, P) for P in self._params)
        return vals[0] if self._components == 1 else vals

    def evaluate_grid(self, points):
        pts = np.asarray(points, dtype=np.float64)
        r = pts - np.array([self._center.x, self._center.y, self._center.z])
        qx, qy, qz = (r @ np.array([a.x, a.y, a.z]) for a in (self._u, self._w, self._d))
        if self.shift is not None:
            s = np.asarray(self.shift.evaluate_grid(points), dtype=np.float64)
            qx, qy, qz = qx + s[:, 0], qy + s[:, 1], qz + s[:, 2]
        cols = [self.amplitude * _base.evaluate_np(self.kernel, qx, qy, qz, P) for P in self._params]
        if self._components == 1:
            return cols[0].astype(np.float32)
        return np.stack(cols, axis=1).astype(np.float32)

    def to_glsl(self, ctx, point_var):
        for name, src in glsl_sources(self.kernel):
            ctx.add_custom_helper(name, src)
        ctx.add_custom_helper("fld_nz_frame", _FRAME_HELPER)
        vec = lambda v: ctx.uniform("vec3", (v.x, v.y, v.z))
        amp = ctx.uniform("float", self.amplitude)
        q = f"fld_nz_frame({point_var}, {vec(self._center)}, {vec(self._u)}, {vec(self._w)}, {vec(self._d)})"
        if self.shift is not None:
            q = f"({q} + {self.shift.to_glsl(ctx, point_var)})"
        fn = _base.driver_name(self.kernel)
        # GLSL has no let: the frame point is repeated per component (a few dot products).
        terms = [f"{amp} * {fn}({q}, {_base.glsl_params(ctx, P)})" for P in self._params]
        if self._components == 1:
            return f"({terms[0]})"
        return "vec3(" + ", ".join(terms) + ")"

    def peak(self):
        return max(_base.peak_bound(self.kernel, P, self.amplitude) for P in self._params)

    def slope(self):
        return max(_base.slope_bound(self.kernel, P, self.amplitude) for P in self._params)
