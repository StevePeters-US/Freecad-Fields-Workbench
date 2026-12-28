# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""SdfPartRefField: a live cutter's instance of another part, with the part's name.

To every CPU consumer (evaluate, hit test, mesh, export) and to GLSL it is exactly the
`SdfSurfaceIdRemapField` it replaces. The name and the move are for the renderer:
`render/live_csg.lift` finds it on the B side of a Boolean and draws that Boolean at march time
over the named part's own volume, moved by `move`, instead of baking the cutter into the target.
"""
from freecad.fields.core.sdf.sdf.surface_id_remap import SdfSurfaceIdRemapField


class SdfPartRefField(SdfSurfaceIdRemapField):
    """`source` (the placed instance field) with its ids renamed by `mapping`, naming `part`
    (the instanced object's `.Name`). `move` is the instance's world placement: it takes the
    part's own-frame volume to where this instance stands (None: the identity)."""

    def __init__(self, source, mapping, part: str, move=None):
        super().__init__(source, mapping)
        self.part = str(part)
        self.move = move

    def changed_region(self, prev):
        if type(prev) is not SdfPartRefField or prev.part != self.part:
            return None
        return super().changed_region(prev)

    def _eroded_impl(self, distance: float):
        core = self.source.eroded(distance)
        return None if core is None else SdfPartRefField(core, self.mapping, self.part, self.move)
