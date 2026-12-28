# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.sdf.value.value_field

The contract carried on VALUE and VECTOR wires of a field graph.

A ValueField is a spatial *value*, not a shape: a scalar (VALUE) or a vec3 (VECTOR) per
point. Consumers (Displace, Clamp) turn it into geometry. Like an SdfField it runs
three ways that agree to float32 rounding: scalar `evaluate`, NumPy `evaluate_grid` and
GLSL `to_glsl`.
"""
from abc import ABC, abstractmethod


class ValueField(ABC):
    """A scalar or vec3 value per world point.

    `components` is 1 for a VALUE wire and 3 for a VECTOR wire. A VECTOR's components are
    in the frame axes `(u, w, d)` returned by `frame()`; a consumer converts it to world
    with that frame.
    """

    @property
    @abstractmethod
    def components(self):
        """1 (VALUE) or 3 (VECTOR)."""

    @abstractmethod
    def evaluate(self, p):
        """Value at the FreeCAD.Vector `p`: a float, or a 3-tuple when components == 3."""

    @abstractmethod
    def evaluate_grid(self, points):
        """Values at `points` ((N, 3) float32): `(N,)` or `(N, 3)` float32. No Python loop
        over points."""

    @abstractmethod
    def to_glsl(self, ctx, point_var):
        """A GLSL expression of type `float` (components == 1) or `vec3` (== 3), evaluated
        at the world-space point named by `point_var`."""

    @abstractmethod
    def peak(self):
        """Upper bound of `abs(value)` (per component for a VECTOR). Too low and a
        consumer's bounding box culls live regions."""

    @abstractmethod
    def slope(self):
        """Lipschitz bound: max `abs(d value / d p)`. Too low and the marcher oversteps."""

    @abstractmethod
    def frame(self):
        """`(center, u, w, d)`: the frame origin and its three axes (FreeCAD.Vector)."""
