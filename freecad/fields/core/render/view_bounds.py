# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Per-object bounds for FreeCAD's Fit All.

Fit All bounds only the document view providers' subtrees. The voxel renderer's
switch is a top-level child of the scene graph, so the scene bbox proxy that
`scene_rebuild.rebuild` keeps is invisible to it, and an SDF object's RootNode
holds nothing with extent (measured live 2026-10-22, FreeCAD 26.3).

So every rebuild hangs an invisible, unpickable 8-point set under each drawn
field's RootNode, at that field's render AABB. RootNode's first child applies
the object's Placement; `SoResetTransform` drops it, so the points stay in world
space, which is the frame `bbox_min`/`bbox_max` are in.
"""
import FreeCAD

from freecad.fields.core import fld_logger

try:
    from pivy import coin
except ImportError:
    coin = None


def _root_node_of(label):
    """RootNode of the view provider behind "<Doc>.<Obj>" or a branch label
    "<Doc>.<Obj>#<node id>", or None (a sculpt ghost, a deleted object, no GUI)."""
    doc_name, _, obj_name = label.partition(".")
    obj_name = obj_name.partition("#")[0]
    try:
        obj = FreeCAD.getDocument(doc_name).getObject(obj_name)
        vobj = getattr(obj, "ViewObject", None)
        return vobj.RootNode if vobj is not None else None
    except Exception as e:
        fld_logger.render_debug(f"view_bounds: no RootNode for '{label}': {e}")
        return None


def _new_bounds_node():
    """(separator, coordinates): world space, draws nothing, picks nothing."""
    sep = coin.SoSeparator()
    reset = coin.SoResetTransform()
    reset.whatToReset = coin.SoResetTransform.TRANSFORM
    style = coin.SoDrawStyle()
    style.style = coin.SoDrawStyle.INVISIBLE
    pick = coin.SoPickStyle()
    pick.style = coin.SoPickStyle.UNPICKABLE
    coords = coin.SoCoordinate3()
    for node in (reset, style, pick, coords, coin.SoPointSet()):
        sep.addChild(node)
    return sep, coords


def _detach(entry):
    root, sep, _ = entry
    try:
        root.removeChild(sep)
    except Exception as e:
        fld_logger.render_debug(f"view_bounds: removing a bounds node failed: {e}")


def publish(r, analytical_data):
    """Give every drawn field's view provider its bounds; take them from the rest.

    `analytical_data` is what `rebuild` just compiled (the scene document's
    visible fields), so a hidden or deleted field loses its bounds here.
    """
    if coin is None:
        return
    live = {}
    for d in analytical_data or ():
        label = d.get("label")
        root = _root_node_of(label) if label else None
        if root is None:
            continue
        entry = r._view_bounds.pop(label, None)
        # Pivy wrappers compare nodes with ==, never `is`.
        if entry is not None and not entry[0] == root:
            _detach(entry)
            entry = None
        if entry is None:
            sep, coords = _new_bounds_node()
            root.addChild(sep)
            entry = (root, sep, coords)
        mn, mx = d["bbox_min"], d["bbox_max"]
        entry[2].point.setValues(0, 8, [(x, y, z) for x in (mn.x, mx.x)
                                        for y in (mn.y, mx.y)
                                        for z in (mn.z, mx.z)])
        live[label] = entry
    for entry in r._view_bounds.values():
        _detach(entry)
    r._view_bounds = live


def clear(r):
    """No field is drawn: every bounds node comes off."""
    publish(r, ())
