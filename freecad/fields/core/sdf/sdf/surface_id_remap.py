# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""SdfSurfaceIdRemapField: a field whose surface ids are renamed. An instance of a part
uses it so each instance picks, colours and outlines as itself."""
import hashlib

from freecad.fields.core.sdf.sdf_field import SdfField


class SdfSurfaceIdRemapField(SdfField):
    """`source` with each surface id in `mapping` ({old: new}) reported and drawn as its new id.
    Distances, bounds and gradients are the source's; an id not in `mapping` passes through."""

    def __init__(self, source: SdfField, mapping):
        super().__init__()
        self.source = source
        self.mapping = {int(k): int(v) for k, v in dict(mapping).items()}

    def evaluate(self, point):
        return self.source.evaluate(point)

    def evaluate_grid(self, points):
        return self.source.evaluate_grid(points)

    def gradient(self, point, h: float = 1e-4):
        return self.source.gradient(point, h)

    def near(self, lo, hi, limit):
        source = self.source.near(lo, hi, limit)
        return self if source is self.source else source     # an id is no distance

    def bounding_box(self):
        return self.source.bounding_box()

    def lipschitz(self) -> float:
        return self.source.lipschitz()

    def scan_bound(self, h: float) -> float:
        return self.source.scan_bound(h)

    def changed_region(self, prev):
        """The source's changed_region (ids do not move geometry), when `prev` is the same
        wrapper kind with the same mapping; `no_region()` if the source is unchanged; else None."""
        from freecad.fields.core.sdf.sdf_composer import no_region
        if type(prev) is not type(self) or prev.mapping != self.mapping:
            return None
        if prev.source is self.source:
            return no_region()
        sub = getattr(self.source, "changed_region", None)
        return None if sub is None else sub(prev.source)

    def max_erosion(self) -> float:
        return self.source.max_erosion()

    def _eroded_impl(self, distance: float):
        core = self.source.eroded(distance)
        return None if core is None else SdfSurfaceIdRemapField(core, self.mapping)

    def to_glsl(self, ctx, point_var="p"):
        return self.source.to_glsl(ctx, point_var)

    def collect_surface_ids(self) -> set:
        return {self.mapping.get(s, s) for s in self.source.collect_surface_ids()}

    def to_glsl_sample(self, ctx, point_var="p"):
        before = len(ctx.ids_asked)
        inner = self.source.to_glsl_sample(ctx, point_var)
        given = [self.mapping.get(i, i) for i in ctx.ids_asked[before:]]
        if not self.mapping:
            return inner
        items = [(ctx.surface_id(old), ctx.surface_id(new)) for old, new in sorted(self.mapping.items())]
        name = "fld_remap_id_" + hashlib.sha1(repr(items).encode()).hexdigest()[:12]
        lines = [f"    {'if' if i == 0 else 'else if'} (s.id == {old}) s.id = {new};"
                 for i, (old, new) in enumerate(items)]
        ctx.ids_asked[before:] = given      # the ids its samples have, for what is put on it
        ctx.add_custom_helper(name, "\nFldSample " + name + "(FldSample s) {\n"
                              + "\n".join(lines) + "\n    return s;\n}\n")
        return f"{name}({inner})"
