# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.sdf.value.per_copy_value

Values that are the same everywhere in one copy of an Array and may differ between copies: the Copy
Index and Random per Copy nodes.

A subclass says what it is for copy `i` in `at(i)`; the base reads the current index
(`sdf/copy_index.py`). Constant inside a copy, so `slope()` is 0.
"""
import hashlib
import random
from abc import abstractmethod

import FreeCAD
import numpy as np

from freecad.fields.core.sdf import copy_index
from freecad.fields.core.sdf.value.value_field import ValueField

#: Copies in the lookup table of a random value; copy i reads entry i modulo this.
TABLE = 256
MAX_VARIANTS = 64


class PerCopyValue(ValueField):
    """A ValueField that depends on the copy index only."""

    @property
    def components(self):
        return 1

    @abstractmethod
    def at(self, index):
        """The value of copy `index`: a float, or a 3-tuple when components == 3."""

    def evaluate(self, p):
        return self.at(copy_index.current())

    def evaluate_grid(self, points):
        v = np.asarray(self.evaluate(None), dtype=np.float32)
        return np.tile(v, (len(points), 1)) if self.components == 3 else np.full(len(points), v)

    def slope(self):
        return 0.0

    def peak(self):
        vals = [self.at(i) for i in copy_index.bounded_copies()]
        return max(abs(c) for v in vals for c in (v if self.components == 3 else (v,)))

    def frame(self):
        return (FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(1, 0, 0), FreeCAD.Vector(0, 1, 0),
                FreeCAD.Vector(0, 0, 1))


class CopyIndexValue(PerCopyValue):
    """The copy's number, counting from 0."""

    def at(self, index):
        return float(index)

    def to_glsl(self, ctx, point_var):
        return f"float({copy_index.glsl_index(ctx)})"


def variant_table(variants, seed):
    """The variant number of copy 0..TABLE-1. With three variants or more, neighbours differ."""
    rng = random.Random(int(seed))
    out = []
    for _ in range(TABLE):
        if variants >= 3 and out:
            out.append((out[-1] + 1 + int(rng.random() * (variants - 1))) % variants)
        else:
            out.append(int(rng.random() * variants))
    return tuple(out)


class RandomPerCopyValue(PerCopyValue):
    """One of `variants` random values in [lo, hi], picked at random per copy.

    Args:
        variants: how many different values there are (1 to MAX_VARIANTS).
        seed: another seed gives another assignment and other values.
        lo, hi: the range of each value (each component of a vector).
        output: "value" (a float), "vector" (three floats), or "variant" (the variant's own
            number, 0 to variants - 1; the range is not used). All three outputs of one node
            agree on which copies share a variant.
    """

    def __init__(self, variants=4, seed=0, lo=0.0, hi=1.0, output="value"):
        if not 1 <= int(variants) <= MAX_VARIANTS:
            raise ValueError(f"variants must be 1 to {MAX_VARIANTS}, got {variants}")
        if output not in ("value", "vector", "variant"):
            raise ValueError(f"unknown output {output!r}")
        self.output = output
        self._table = variant_table(int(variants), seed)
        if output == "variant":
            self._values = tuple(float(v) for v in range(int(variants)))
            return
        lo, hi = float(lo), float(hi)
        self._values = []
        for v in range(int(variants)):
            rng = random.Random(int(seed) * 1000003 + v + 1)
            xyz = tuple(lo + (hi - lo) * rng.random() for _ in range(3))
            self._values.append(xyz if output == "vector" else xyz[0])
        self._values = tuple(self._values)

    @property
    def components(self):
        return 3 if self.output == "vector" else 1

    def at(self, index):
        return self._values[self._table[int(index) % TABLE]]

    def to_glsl(self, ctx, point_var):
        typ = "vec3" if self.components == 3 else "float"
        lit = ((lambda v: "vec3(" + ", ".join(repr(c) for c in v) + ")")
               if self.components == 3 else repr)
        # The table is packed five numbers to a uint, and nodes that agree on it share one: an
        # int per copy and node ran a shader out of constant space at eight nodes.
        words = [sum(v << (6 * k) for k, v in enumerate(self._table[i:i + 5]))
                 for i in range(0, TABLE, 5)]
        words += [0] * (-len(words) % 4)
        rows = [f"uvec4({', '.join(f'{w}u' for w in words[i:i + 4])})" for i in range(0, len(words), 4)]
        table = "fld_variant_" + hashlib.sha1(repr(self._table).encode()).hexdigest()[:12]
        ctx.add_custom_helper(table, (
            f"const uvec4 {table}_t[{len(rows)}] = uvec4[{len(rows)}]({', '.join(rows)});\n"
            f"int {table}(int i) {{\n"
            f"    i = i % {TABLE};\n"
            f"    return int(({table}_t[i / 20][(i / 5) % 4] >> uint(6 * (i % 5))) & 63u);\n"
            f"}}\n"))
        name = ctx.get_unique_name("per_copy")
        n = len(self._values)
        ctx.add_custom_helper(name, (
            f"const {typ} {name}_v[{n}] = {typ}[{n}]({', '.join(lit(v) for v in self._values)});\n"
            f"{typ} {name}(int i) {{ return {name}_v[{table}(i)]; }}\n"))
        return f"{name}({copy_index.glsl_index(ctx)})"
