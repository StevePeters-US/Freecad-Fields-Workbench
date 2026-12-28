# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.render.field_publish

Hand an object's field to the scene renderer.
"""
import contextlib

import FreeCAD


@contextlib.contextmanager
def one_scene_update():
    """Every field published inside reaches the scene in one rebuild, at the end. Nests. A
    cutter that cuts eight parts publishes nine objects per mouse move; without this the whole
    scene was put together nine times."""
    if not getattr(FreeCAD, "GuiUp", False):
        yield
        return
    from freecad.fields.core.render.fld_scene_voxel_renderer import FldSceneVoxelRenderer
    renderer = FldSceneVoxelRenderer.get_instance()
    renderer.begin_update_batch()
    try:
        yield
    finally:
        renderer.end_update_batch()


def render_label(fp):
    """`fp`'s render label from its view provider's strategy; None without one (headless)."""
    vp = getattr(fp, "ViewObject", None)
    vp_proxy = getattr(vp, "Proxy", None) if vp else None
    strategy = getattr(vp_proxy, "_strategy", None) if vp_proxy else None
    return getattr(strategy, "label", None) if strategy else None


def publish_branches(fp, changed, removed):
    """Register each field of `changed` ({node id: field}) under its branch label and
    release each node id in `removed`, in one update batch: the scene rebuilds once.

    Returns True if `fp` has a render label (the renderer was reached), else False and
    nothing is sent. The caller decides what changed; nothing here compares fields.
    """
    label = render_label(fp)
    if not label:
        return False
    from freecad.fields.core.render.fld_scene_voxel_renderer import FldSceneVoxelRenderer
    from freecad.fields.core.render.render_label import branch_label
    renderer = FldSceneVoxelRenderer.get_instance()
    renderer.begin_update_batch()
    try:
        for nid in removed:
            renderer.unregister_field(branch_label(label, nid))
        for nid, field in changed.items():
            renderer.update_field(branch_label(label, nid), field)
    finally:
        renderer.end_update_batch()
    return True
