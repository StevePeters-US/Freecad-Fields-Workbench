# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.sdf.copy_index

Which copy of an Array is being evaluated.

An Array evaluates its source once per candidate copy with that copy's index current, so a
`PerCopyValue` on a wire upstream of the Array can answer differently per copy. Outside an
Array the index is 0; of nested Arrays, the innermost one sets it.

On the CPU the index is thread-local state (`at`, `current`). In GLSL it is the global
`fld_copy_index`, set and restored by the wrapper function that evaluates the source
(`glsl_wrapper`), so calls in one expression cannot see each other's index.
"""
import threading
from contextlib import contextmanager

from freecad.fields.core.sdf.sdf_field import SdfField

GLSL_NAME = "fld_copy_index"
_GLSL_DECL = f"int {GLSL_NAME} = 0;"

#: Helper of the baked sample: `fld_copy` is the number of the copy nearest to the voxel, taken
#: while `fld_copy_on`. The baker stores it beside the normal (glsl_compiler, scene_bake), so a
#: material can tell the copies apart in an Array that is baked as one volume.
HIT_HELPER = "fld_copy_hit"
_GLSL_HIT = "bool fld_copy_on = false;\nint fld_copy = 0;\nfloat fld_copy_d = 1e30;"
#: The stored number is the copy's modulo this: it rides in seven bits.
STORED_COPIES = 127


class _State(threading.local):
    index = 0
    count = 0       # copies a bound must cover; 0 = just the copy `index`


_state = _State()


def current() -> int:
    """The index of the copy being evaluated on this thread; 0 outside an Array."""
    return _state.index


def bounded_copies():
    """The copy indices a bound (`peak`) asked for now must cover."""
    return range(_state.count) if _state.count else (_state.index,)


@contextmanager
def _held(index, count):
    held = _state.index, _state.count
    _state.index, _state.count = int(index), int(count)
    try:
        yield
    finally:
        _state.index, _state.count = held


def at(index):
    """`with at(i):` evaluate the body as copy `i`."""
    return _held(index, 0)


def over(count):
    """`with over(n):` bounds asked for in the body cover copies 0..n-1."""
    return _held(0, count)


def glsl_index(ctx) -> str:
    """The GLSL int expression of the current copy index (declares the global)."""
    ctx.add_custom_helper(GLSL_NAME, _GLSL_DECL)
    return GLSL_NAME


def glsl_wrapper(ctx, name, expr, sample):
    """Register `name(vec3 q, int ci)`: `expr` (an expression in `q`) evaluated as copy `ci`."""
    glsl_index(ctx)
    ret = "FldSample" if sample else "float"
    keep = ""
    if sample:
        ctx.add_custom_helper(HIT_HELPER, _GLSL_HIT)
        keep = ("    if (fld_copy_on && r.d < fld_copy_d) { fld_copy_d = r.d; fld_copy = ci; }\n")
    ctx.add_custom_helper(name, (
        f"{ret} {name}(vec3 q, int ci) {{\n"
        f"    int held = {GLSL_NAME};\n"
        f"    {GLSL_NAME} = ci;\n"
        f"    {ret} r = {expr};\n"
        f"    {GLSL_NAME} = held;\n"
        f"{keep}"
        f"    return r;\n"
        f"}}\n"))


def per_copy_values(field) -> list:
    """Every `PerCopyValue` that `field` (an SdfField or ValueField) reads at the index its
    caller sets. A nested Array sets its own, so nothing is collected below one."""
    from freecad.fields.core.sdf.sdf.array import SdfArrayField
    from freecad.fields.core.sdf.value.per_copy_value import PerCopyValue
    from freecad.fields.core.sdf.value.value_field import ValueField
    out, seen = [], set()

    def walk(v):
        if isinstance(v, (list, tuple)):
            for item in v:
                walk(item)
            return
        if not isinstance(v, (SdfField, ValueField)) or id(v) in seen:
            return
        seen.add(id(v))
        if isinstance(v, PerCopyValue):
            out.append(v)
        elif not isinstance(v, SdfArrayField):
            for child in getattr(v, "__dict__", {}).values():
                walk(child)
    walk(field)
    return out


class SdfCopyField(SdfField):
    """`source` evaluated as copy `index`, not moved: what one drawn copy of an Array bakes."""

    def __init__(self, source, index):
        super().__init__()
        self.source = source
        self.index = int(index)
        #: Every copy that looks like this one, `index` first, in the order they are drawn.
        self.copies = [self.index]

    def evaluate(self, point):
        with at(self.index):
            return self.source.evaluate(point)

    def evaluate_grid(self, points):
        with at(self.index):
            return self.source.evaluate_grid(points)

    def bounding_box(self):
        with at(self.index):
            return self.source.bounding_box()

    def lipschitz(self):
        with at(self.index):
            return self.source.lipschitz()

    def scan_bound(self, h):
        with at(self.index):
            return self.source.scan_bound(h)

    def changed_region(self, old_field):
        fn = getattr(self.source, "changed_region", None)
        if fn is None or not isinstance(old_field, SdfCopyField):
            return None
        if self.index != old_field.index and per_copy_values(self.source):
            return None
        return fn(old_field.source)

    def preferred_scene_resolution(self, extent):
        fn = getattr(self.source, "preferred_scene_resolution", None)
        return fn(extent) if fn is not None else None

    def _emit(self, ctx, point_var, sample):
        emit = self.source.to_glsl_sample if sample else self.source.to_glsl
        if not per_copy_values(self.source):
            return emit(ctx, point_var)
        src = emit(ctx, "q")
        name = ctx.get_unique_name("copy_src")
        glsl_wrapper(ctx, name, src, sample)
        return f"{name}({point_var}, {ctx.uniform('int', self.index)})"

    def to_glsl(self, ctx, point_var="p"):
        return self._emit(ctx, point_var, False)

    def to_glsl_sample(self, ctx, point_var="p"):
        return self._emit(ctx, point_var, True)
