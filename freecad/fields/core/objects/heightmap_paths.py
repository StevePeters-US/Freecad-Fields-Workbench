# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.objects.heightmap_paths

A save turns every absolute Heightmap image path into one relative to the document's folder, so an
image kept with the project is found after a backup or a move.
A Heightmap added to an unsaved document stores the absolute path it was given; the first
save converts it.
"""
import json
import os

import FreeCAD

from freecad.fields.core import fld_logger
from freecad.fields.core.objects.doc_save import is_copy_save


def rewrite_heightmap_paths(doc) -> int:
    """Make every absolute `image_path` in `doc`'s SDF parts (Heightmap) and Materials (Image
    Texture) relative to the document's folder (heightmap_store_path); returns how many objects
    it rewrote.

    One graph assignment per object, and only for a part with a path to change:
    relative paths are left alone, and an equal assignment is never made (FreeCAD records
    one as an undo step). It does not touch or recompute: the path resolves to the same
    file before and after. Nothing is rewritten while a transaction is open, because the
    assignment would join it as an undo step of its own; the next save converts the path.
    An unsaved document (no FileName) is left alone.
    """
    from freecad.fields.core.graph.material_access import is_material
    from freecad.fields.core.graph.modifier_access import is_graph_object
    from freecad.fields.core.sdf.sdf.heightmap import heightmap_store_path
    if not getattr(doc, "FileName", ""):
        return 0
    get_tx = getattr(FreeCAD, "getActiveTransaction", None)
    if (get_tx() if callable(get_tx) else None) is not None:
        return 0
    rewritten = 0
    for obj in list(getattr(doc, "Objects", None) or []):
        prop = ("FieldGraphJson" if is_graph_object(obj)
                else "MaterialGraphJson" if is_material(obj) else None)
        if prop is None:
            continue
        try:
            graph = json.loads(getattr(obj, prop, "") or "{}")
        except ValueError as e:
            fld_logger.debug(f"heightmap_paths: {obj.Name} has no readable graph, skipped: {e}")
            continue
        changed = False
        for node in graph.get("nodes", []) if isinstance(graph, dict) else []:
            params = node.get("params") if isinstance(node, dict) else None
            path = params.get("image_path") if isinstance(params, dict) else None
            if node.get("type") not in ("heightmap", "image_texture") or not path or not os.path.isabs(str(path)):
                continue
            stored = heightmap_store_path(path, doc)
            if stored != path:
                params["image_path"] = stored
                changed = True
        if changed:
            setattr(obj, prop, json.dumps(graph))
            rewritten += 1
    return rewritten


class _HeightmapPathObserver:
    """Rewrites absolute heightmap paths when a document is saved. `doc.FileName` already
    names the destination in the start-save slot (memory: freecad_save_observer_ordering)."""

    def slotStartSaveDocument(self, doc, filename):
        if is_copy_save(doc, filename):
            fld_logger.debug("heightmap_paths: copy save, image paths left as they are")
            return
        try:
            n = rewrite_heightmap_paths(doc)
        except Exception as e:
            fld_logger.error(f"heightmap_paths: could not make image paths relative on save: {e}")
            return
        if n:
            fld_logger.debug(f"heightmap_paths: made heightmap image paths relative in {n} part(s)")


_observer = None


def install_observer():
    """Idempotent; called when the Heightmap command module loads."""
    global _observer
    if _observer is None:
        _observer = _HeightmapPathObserver()
        add = getattr(FreeCAD, "addDocumentObserver", None)
        if add is not None:
            add(_observer)
