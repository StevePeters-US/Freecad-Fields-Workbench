# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/render/renderer_observers.py

The three observers that drive FldSceneVoxelRenderer from outside: the Qt event
filter that switches quality state during navigation, the selection observer
that keeps `_selected_labels` and `_selected_nodes` current, and the App document observer that
releases a field when its object goes away.

All three hold a back-reference to the renderer and reach into its attributes;
they are its collaborators, not a public API, and are split out only because
they are self-contained.
"""
import FreeCADGui

from freecad.fields.core import fld_logger
from freecad.fields.core.render.render_state import _RS_QUALITY, _RS_INTERACTIVE
from freecad.fields.core.selection_entries import selection_entries, sub_names

from PySide.QtCore import QObject, QEvent, QTimer


class _FldNavFilter(QObject):
    """App-level event filter that drives the renderer state machine.

    MouseButtonPress  → _RS_INTERACTIVE (downscaled, fewer march steps)
    MouseButtonRelease → _RS_QUALITY    (native res, full march steps) + view.redraw()
    Wheel             → _RS_INTERACTIVE + 200ms debounce timer → _RS_QUALITY

    It also owns the catch-up redraw that follows a frame the 30 fps quality
    throttle skipped: render_frame books it, a full frame cancels it.
    """

    def __init__(self, renderer):
        super().__init__()
        self._r = renderer
        self._wheel_timer = QTimer(self)
        self._wheel_timer.setSingleShot(True)
        self._wheel_timer.timeout.connect(self._on_wheel_end)
        self._catch_up_timer = QTimer(self)
        self._catch_up_timer.setSingleShot(True)
        self._catch_up_timer.timeout.connect(self._redraw)

    def _redraw(self):
        try:
            view = FreeCADGui.ActiveDocument.ActiveView
            if view:
                view.redraw()
        except Exception as e:
            fld_logger.render_debug(f"_FldNavFilter._redraw failed: {e}")

    def request_catch_up(self, delay_s):
        """Redraw once, `delay_s` from now, unless a catch-up is already armed.

        A throttled frame composites the previous G-buffer; this redraw is what
        makes the frame after it run Passes 1-3. An armed timer is left alone,
        so a stream of throttled frames can't keep pushing it back. The +2 ms
        lands it past the window even if Qt's coarse timer fires a little early.
        """
        if not self._catch_up_timer.isActive():
            self._catch_up_timer.start(int(delay_s * 1000.0) + 2)

    def cancel_catch_up(self):
        """A full frame just drew (or tried to draw) the latest state."""
        self._catch_up_timer.stop()

    def stop_timers(self):
        """Called by detach: no timer may fire for a renderer that left the scene."""
        self._wheel_timer.stop()
        self._catch_up_timer.stop()

    def _on_wheel_end(self):
        self._r._render_state = _RS_QUALITY
        self._redraw()

    def eventFilter(self, obj, event):
        t = event.type()
        if t == QEvent.MouseButtonPress:
            self._wheel_timer.stop()
            self._r._render_state = _RS_INTERACTIVE
        elif t == QEvent.MouseButtonRelease:
            self._wheel_timer.stop()
            self._r._render_state = _RS_QUALITY
            self._redraw()
        elif t == QEvent.Wheel:
            self._r._render_state = _RS_INTERACTIVE
            self._wheel_timer.start(200)   # restart; 200ms after last scroll → quality
        return False   # never consume events


def _node_sids(doc_name, obj_name, sub_name):
    """The surface ids node `sub_name` covers (sdf_parts.node_surface_ids) when
    `doc_name`.`obj_name` is an SDF part and `sub_name` names one of its nodes; else an
    empty frozenset."""
    if not sub_name:
        return frozenset()
    try:
        import FreeCAD
        doc = FreeCAD.getDocument(doc_name)
        obj = doc.getObject(obj_name) if doc is not None else None
    except Exception as e:   # FreeCAD raises NameError for an unknown document
        fld_logger.render_debug(f"_node_sids: {doc_name}.{obj_name}: {e}")
        return frozenset()
    from freecad.fields.core.graph.modifier_access import is_graph_object
    from freecad.fields.core.graph.sdf_parts import node_surface_ids
    if obj is None or not is_graph_object(obj):
        return frozenset()
    return node_surface_ids(obj, sub_name)


def note_selected(renderer, doc_name, obj_name, sub_name):
    """Record one selection entry: an SDF part's node by the surface ids it covers (an instance
    node, every id of its part), anything else by its object label."""
    sids = _node_sids(doc_name, obj_name, sub_name)
    if not sids:
        renderer._selected_labels.add(f"{doc_name}.{obj_name}")
    else:
        renderer._selected_nodes[(doc_name, obj_name, sub_name)] = sids


def seed_selection(renderer):
    """Rebuild the renderer's selection state from FreeCAD's selection in the active
    document, which is what the scene draws."""
    renderer._selected_labels.clear()
    renderer._selected_nodes.clear()
    for sel in selection_entries():
        for sub in sub_names(sel) or [""]:
            note_selected(renderer, sel.DocumentName, sel.ObjectName, sub)
    _show_cage_lines(renderer)


def _show_cage_lines(renderer):
    from freecad.fields.core.render.delegates.cage_surface_renderer_delegate import cage_selection_changed
    cage_selection_changed(renderer._selected_nodes)


class _FldSelectionObserver:
    def __init__(self, renderer):
        self._renderer = renderer

    def addSelection(self, doc_name, obj_name, sub_name, pnt):
        note_selected(self._renderer, doc_name, obj_name, sub_name)
        self._renderer._field_meta_dirty = True
        self._redraw()

    def removeSelection(self, doc_name, obj_name, sub_name):
        r = self._renderer
        key = (doc_name, obj_name, sub_name)
        if sub_name and key in r._selected_nodes:
            del r._selected_nodes[key]
        else:
            r._selected_labels.discard(f"{doc_name}.{obj_name}")
            if not sub_name:
                # The whole object left the selection: its nodes went with it.
                for k in [k for k in r._selected_nodes if k[:2] == (doc_name, obj_name)]:
                    del r._selected_nodes[k]
        r._field_meta_dirty = True
        self._redraw()

    def clearSelection(self, doc_name):
        self._renderer._selected_labels.clear()
        self._renderer._selected_nodes.clear()
        self._renderer._field_meta_dirty = True
        self._redraw()

    def _redraw(self):
        _show_cage_lines(self._renderer)
        try:
            if FreeCADGui.activeView():
                FreeCADGui.activeView().redraw()
        except Exception as e:
            fld_logger.debug(
                f"_FldSelectionObserver._redraw: activeView().redraw() failed "
                f"({e}); the selection highlight will refresh on the next frame."
            )


def register_missing_fields(renderer, doc):
    """Register every Fields SDF object of `doc` that the renderer does not hold.

    Undo and an aborted transaction bring a deleted object back by re-creating it, and
    nothing re-registers its field: its view provider attaches before its properties
    are restored, so the render strategy's setup found no field, and the restored
    object is not touched, so no recompute publishes it either. Returns the labels
    registered. An SDF part is sent through its proxy's publish_branches, which uses
    the renderer singleton.
    """
    added = []
    for obj in list(doc.Objects):
        if getattr(obj, "ShapeType", None) != "sdf":
            continue
        vobj = getattr(obj, "ViewObject", None)
        strategy = getattr(getattr(vobj, "Proxy", None), "_strategy", None)
        label = getattr(strategy, "label", None)
        from freecad.fields.core.graph.modifier_access import is_graph_object
        if not is_graph_object(obj):
            continue
        from freecad.fields.core.render.render_label import labels_of
        if not label or labels_of(list(renderer._registry.fields), label):
            continue
        proxy = obj.Proxy
        proxy.get_sdf_field(obj)
        proxy._published_branches = {}   # a restored proxy: send every branch
        if proxy.publish_branches(obj):
            if not getattr(vobj, "Visibility", True):
                renderer.set_field_visible(label, False)
            added.append(label)
    return added


def _is_fields_graph_object(obj):
    """An SDF part (`ShapeType == "sdf"`) or a curve/point graph object."""
    if getattr(obj, "ShapeType", None) == "sdf":
        return True
    from freecad.fields.core.objects.fld_geometry_graph_object import FldGeometryGraphProxy
    return isinstance(getattr(obj, "Proxy", None), FldGeometryGraphProxy)


def undo_recompute_targets(objects):
    """What an undo or redo must recompute: the Touched Fields objects (SDF parts, curves,
    points), plus every Fields object in the `InListRecursive` of each. `doc.recompute([x])`
    does not carry on to what links x: it leaves the next object Touched and unexecuted
    (measured live, 26.3), so a curve's Extrude, Fill or Pipe is named explicitly.
    A dependent's `execute` marks its cache stale itself. Empty when nothing Fields-owned
    is touched. Each object once, in the order found."""
    targets = []
    seen = set()

    def add(o):
        if o.Name not in seen:
            seen.add(o.Name)
            targets.append(o)

    for o in objects:
        if _is_fields_graph_object(o) and "Touched" in o.State:
            add(o)
            for dep in o.InListRecursive:
                if _is_fields_graph_object(dep):
                    add(dep)
    return targets


class _FldDocumentObserver:
    """Releases a scene field when its document object goes away.

    Every deletion path ends in App's document, but only one of them used to reach
    the renderer. `FldViewProvider.onDelete` does not fire for `doc.removeObject`,
    which is what the tree's Delete action calls on a modifier, and nothing fires
    at all when a document is closed.

    Measured 2026-08-26: after deleting a modifier from the tree,
    `doc.getObject("Sphere_Noise")` was `None` while `_registry` still listed
    `MS9.Sphere_Noise` and `_last_analytical_data` still carried it with a live
    bbox -- a ghost that was still being baked, not a stale dictionary key. The
    same purge found `NB001.Box` and `NB001.Noise` still registered after
    `FreeCAD.closeDocument("NB001")`.

    Observing App is the one place all three paths pass through, so it is the only
    place this is done -- the onDelete copy was removed rather than kept beside it.
    A close releases by document prefix over the registry, not over `doc.Objects`,
    so a label whose object had already gone is released too, and inside one update
    batch so the releases finish before the scene is rebuilt without them.
    """

    def __init__(self, renderer):
        self._renderer = renderer

    def slotDeletedObject(self, obj):
        doc = getattr(obj, "Document", None)
        name = getattr(obj, "Name", None)
        if doc is None or not name:
            return
        try:
            self._renderer.unregister_field(f"{doc.Name}.{name}")
        except Exception as e:
            fld_logger.render_debug(f"_FldDocumentObserver.slotDeletedObject failed: {e}")
        self._release_subgraphs(doc, obj)
        self._break_references(doc, obj)
        from freecad.fields.core.graph.material_access import is_material
        if is_material(obj):
            self._defer_appearance_refresh(doc)     # its shapes draw in the default from now on

    def _break_references(self, doc, obj):
        """Graph nodes that name the deleted object lose the name (deleted_refs),
        inside the delete's own transaction, so one undo restores the object and the
        references together. Not while FreeCAD undoes, redoes or aborts (`doc.Transacting`):
        that step restores the graphs itself."""
        if getattr(doc, "Transacting", False):
            return
        try:
            from freecad.fields.core.graph.deleted_refs import break_references
            break_references(doc, obj)
        except Exception as e:
            fld_logger.error(f"Breaking references to {getattr(obj, 'Name', obj)} failed: {e}")

    def _release_subgraphs(self, doc, obj):
        """A deleted part's subgraphs go back to the tree (part_combine.release_instances),
        inside the delete's own transaction. Not while FreeCAD undoes, redoes or aborts
        (`doc.Transacting`): that step restores the folder and Visibility itself."""
        if getattr(doc, "Transacting", False):
            return
        try:
            from freecad.fields.core.graph.modifier_access import is_graph_object
            if not is_graph_object(obj):
                return
            from freecad.fields.core.graph.part_combine import release_instances
            release_instances(doc, obj)
        except Exception as e:
            fld_logger.error(f"Putting back the subgraphs of {getattr(obj, 'Name', obj)} failed: {e}")

    def slotDeletedDocument(self, doc):
        # By prefix, not by doc.Objects: a label whose object already left by a
        # route that missed slotDeletedObject has no object here to match, and
        # with its document gone nothing else would ever release it.
        #
        # Batched, because the document is already half torn down here: the first
        # `unregister_field` rebuilds the scene, the rebuild asks the appearance
        # about every label still registered, and for the dying document's own
        # labels that raises NameError ("Unknown document"). Unbatched, this
        # released one label and abandoned the rest (measured live 2026-10-04).
        r = self._renderer
        try:
            prefix = f"{doc.Name}."
            r.begin_update_batch()
            try:
                for label in [l for l in r._registry.fields if l.startswith(prefix)]:
                    r.unregister_field(label)
            finally:
                r.end_update_batch()
        except Exception as e:
            fld_logger.render_debug(f"_FldDocumentObserver.slotDeletedDocument failed: {e}")


    def slotUndoDocument(self, doc):
        self._defer_appearance_refresh(doc)
        self._defer_recompute_touched(doc)

    def slotRedoDocument(self, doc):
        self._defer_appearance_refresh(doc)
        self._defer_recompute_touched(doc)

    def _defer_recompute_touched(self, doc):
        """Undo and redo restore properties and touch the objects they changed, but compose
        nothing: a boolean holding an undone primitive keeps its cached field, and so do the
        modifiers stacked on it, and an Extrude, Fill or Pipe keeps the shape of a
        curve whose point was undone. Recompute the touched Fields objects (SDF
        parts, curves, points) plus every Fields object built on them (`undo_recompute_targets`),
        never a bare `doc.recompute()`, so an undo in a document with no Fields objects
        recomputes nothing. Deferred: FreeCAD is still applying the step."""
        import FreeCAD
        name = doc.Name

        def recompute():
            try:
                live = FreeCAD.listDocuments().get(name)
                if live is None:
                    return                       # closed since
                touched = undo_recompute_targets(live.Objects)
                if touched:
                    live.recompute(touched)
                register_missing_fields(self._renderer, live)
            except Exception as e:
                fld_logger.render_debug(f"_FldDocumentObserver undo recompute failed: {e}")

        QTimer.singleShot(0, recompute)

    def _defer_appearance_refresh(self, doc):
        """Undo and redo roll node materials and Material objects back. Re-resolve the
        appearance once FreeCAD has finished applying the step: doing it from inside the
        slot would race it."""
        import FreeCAD
        name = doc.Name

        def refresh():
            try:
                live = FreeCAD.listDocuments().get(name)
                if live is None:
                    return                       # closed since
                self._renderer.refresh_appearance()
            except Exception as e:
                fld_logger.render_debug(f"_FldDocumentObserver appearance refresh failed: {e}")

        QTimer.singleShot(0, refresh)


class _FldViewActivationObserver:
    """Makes the activated 3D view the one that draws Fields geometry.

    Hooked to the main window's `QMdiArea.subWindowActivated`, which fires for a new
    view (Std_ViewCreate), a click between two views of one document, and a switch
    of document, with `ActiveDocument.ActiveView` already the activated view
    (measured live 2026-10-05). One compiled scene serves every view, so it is the
    active document's, and the render guard lets only the active view draw it.
    Switching documents costs one scene-shader build and one volume bake: each
    field's GLSL is cached per label, so nothing is marked dirty here. Switching
    between views of one document rebuilds nothing.
    """

    def __init__(self, renderer):
        self._renderer = renderer
        self._area = None

    def connect(self):
        from PySide import QtWidgets
        area = FreeCADGui.getMainWindow().findChild(QtWidgets.QMdiArea)
        if area is None:
            return False
        area.subWindowActivated.connect(self.slotViewActivated)
        self._area = area
        return True

    def disconnect(self):
        area, self._area = self._area, None
        if area is not None:
            area.subWindowActivated.disconnect(self.slotViewActivated)

    def slotViewActivated(self, sub_window=None):
        r = self._renderer
        try:
            gui_doc = FreeCADGui.ActiveDocument
            view = gui_doc.ActiveView if gui_doc else None
            graph = view.getSceneGraph() if view else None
            name = gui_doc.Document.Name if gui_doc else None
        except Exception as e:
            fld_logger.render_debug(f"_FldViewActivationObserver: no active 3D view ({e})")
            return
        if graph is None or name is None:
            return
        r._active_graph = graph
        new_document = name != r._scene_doc
        if new_document:
            r._scene_doc = name
            r._mark_dirty_region(None)
        try:
            r._attach()
            if new_document:
                r._rebuild()
            view.redraw()
        except Exception as e:
            fld_logger.render_debug(f"_FldViewActivationObserver.slotViewActivated failed: {e}")
