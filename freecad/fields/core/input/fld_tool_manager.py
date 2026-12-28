# SPDX-License-Identifier: CC-BY-NC-SA-4.0
from freecad.fields.core import fld_logger
from freecad.fields.core.session import recorder as _session_recorder
from freecad.fields.core.input.fld_menu_tree import MenuItem
from freecad.fields.core.selection_entries import selection_entries, sub_names


class FldSelectionManager:
    """Handles SDF object selection on left-click when no tool is active."""
    _instance = None

    @classmethod
    def get_instance(cls):
        if cls._instance is None:
            cls._instance = FldSelectionManager()
        return cls._instance

    def __init__(self):
        self._last_selection_time = 0.0

    _BOX_SELECT_THRESHOLD = 5.0

    def apply_box_selection(self, start_pos, end_pos, add=False, pre_selected=None):
        """Reconcile Fields objects after FreeCAD 26.3's box select.

        FreeCAD's crossing test never hits Fields bodies on a left-to-right drag and
        always selects them on a right-to-left drag (regardless of rectangle position).
        After FreeCAD writes its selection on release, this method reads the GPU
        g-buffer over the dragged rectangle:
        - Right-to-left (`end_x < start_x`, crossing): any hit Fields object is selected.
        - Left-to-right (`end_x >= start_x`, window): only Fields objects completely
          inside the rectangle are selected (excluded if their surface id appears on
          the 1-pixel border just outside the rectangle).
        Any un-hit Fields object that FreeCAD falsely added is removed (preserving
        pre-selected objects on Ctrl-drag).
        """
        import math
        if start_pos is None or end_pos is None:
            return False
        dx = end_pos[0] - start_pos[0]
        dy = end_pos[1] - start_pos[1]
        if math.hypot(dx, dy) < self._BOX_SELECT_THRESHOLD:
            return False

        try:
            import FreeCAD, FreeCADGui
            doc = getattr(FreeCAD, "ActiveDocument", None)
            if doc is None:
                return False

            from freecad.fields.core.render.fld_scene_voxel_renderer import FldSceneVoxelRenderer
            from freecad.fields.core.sdf.gpu_field_eval import has_active_context
            renderer = FldSceneVoxelRenderer.get_instance()
            if (renderer is None or not has_active_context()
                    or not getattr(getattr(renderer, "_gbuf_fbo", None), "id", 0)):
                return False

            from freecad.fields.core.input.input_manager import FldInputManager
            ratio = FldInputManager.get_instance().device_pixel_ratio()
            x0 = int(round(start_pos[0] * ratio))
            y0 = int(round(start_pos[1] * ratio))
            x1 = int(round(end_pos[0] * ratio))
            y1 = int(round(end_pos[1] * ratio))
            sids = set(renderer.pick_surfaces_in_rect(x0, y0, x1, y1) or ())

            # Left-to-right (window select): exclude any surface id that touches the
            # 1-pixel border just outside the dragged rectangle, so only fully
            # covered SDF objects are selected.
            if dx >= 0 and sids:
                rx0, rx1 = min(x0, x1), max(x0, x1)
                ry0, ry1 = min(y0, y1), max(y0, y1)
                border_sids = set()
                for sx0, sy0, sx1, sy1 in (
                    (rx0 - 1, ry0 - 1, rx1 + 1, ry0 - 1),
                    (rx0 - 1, ry1 + 1, rx1 + 1, ry1 + 1),
                    (rx0 - 1, ry0, rx0 - 1, ry1),
                    (rx1 + 1, ry0, rx1 + 1, ry1),
                ):
                    border_sids.update(renderer.pick_surfaces_in_rect(sx0, sy0, sx1, sy1) or ())
                sids -= border_sids

            from freecad.fields.core.objects.fld_surface_id import find_object_by_surface_id
            from freecad.fields.core.graph.modifier_access import is_graph_object
            hit_objects = {}
            for sid in sids:
                if sid is None or sid == 65535:
                    continue
                obj = find_object_by_surface_id(doc, sid)
                if obj is not None:
                    hit_objects[(obj.Document.Name, obj.Name)] = obj

            pre = set(pre_selected) if (add and pre_selected is not None) else set()
            changed = False
            for obj in list(FreeCADGui.Selection.getSelection()):
                key = (obj.Document.Name, obj.Name)
                if is_graph_object(obj) and key not in hit_objects and key not in pre:
                    self._remove(obj, None)
                    changed = True

            current = {(o.Document.Name, o.Name) for o in FreeCADGui.Selection.getSelection()}
            for key, obj in hit_objects.items():
                if key not in current:
                    self._add(obj, None)
                    changed = True
            return changed
        except Exception as e:
            fld_logger.debug(f"SDF box selection failed: {e}")
            return False

    def try_sdf_selection(self, qt_pos, keep_if_selected=False):
        """Attempt to select an SDF object at the given Qt screen position.

        Args:
            qt_pos: tuple (x, y) in Qt coordinates (Y=0 at top)
            keep_if_selected: a right-click's pick -- a part already in the selection is left
                as it is (the selection survives), and Shift/Ctrl do not toggle it.

        Returns:
            True if an SDF object was selected, False otherwise.
        """
        import time
        now = time.monotonic()
        if now - self._last_selection_time < 0.1:  # 100ms debounce
            return False
        self._last_selection_time = now

        try:
            import FreeCAD, FreeCADGui
            view = FreeCADGui.ActiveDocument.ActiveView if FreeCADGui.ActiveDocument else None
            if not view:
                return False

            doc = getattr(FreeCAD, "ActiveDocument", None)
            sdf_obj = None
            node_id = None

            # ONE picker, chosen by whether the g-buffer exists -- not two stacked.
            # The surface-id readback IS the pick when the voxel renderer is drawing:
            # a `None` from it means the click missed, and re-running the CPU sphere
            # trace to disagree with the pixel the user actually clicked would both
            # cost a full march per click and reintroduce the older, coarser answer
            # this task replaced. The CPU projector remains the picker only where
            # there is no g-buffer to read (no renderer, no live GL context).
            from freecad.fields.core.render.fld_scene_voxel_renderer import FldSceneVoxelRenderer
            from freecad.fields.core.sdf.gpu_field_eval import has_active_context
            renderer = FldSceneVoxelRenderer.get_instance()
            use_gpu_pick = (doc is not None and renderer is not None
                            and has_active_context()
                            and getattr(getattr(renderer, "_gbuf_fbo", None), "id", 0))

            if use_gpu_pick:
                # qt_pos is LOGICAL Qt pixels; the g-buffer pick_surface_at reads
                # is allocated at the NATIVE device resolution, and compares
                # against renderer._vp_size, which is native. On any display with
                # fractional scaling those spaces differ -- measured 909x446
                # logical against a 1268x622 g-buffer (ratio 1.396) -- so passing
                # the logical coordinate straight through reads the wrong texel
                # and the pick misses or selects the wrong body. This is the same
                # conversion FldInputManager.get_gl_pos already does for the CPU
                # picker; the y-flip stays inside pick_surface_at, which owns it.
                from freecad.fields.core.input.input_manager import FldInputManager
                ratio = FldInputManager.get_instance().device_pixel_ratio()
                sid = renderer.pick_surface_at(int(round(qt_pos[0] * ratio)),
                                               int(round(qt_pos[1] * ratio)))
                if sid is not None and sid != 65535:
                    from freecad.fields.core.objects.fld_surface_id import find_object_by_surface_id
                    sdf_obj = find_object_by_surface_id(doc, sid)
                    from freecad.fields.core.graph.modifier_access import is_graph_object
                    from freecad.fields.core.graph.sdf_parts import node_for_surface_id
                    if sdf_obj is not None and is_graph_object(sdf_obj):
                        node_id = node_for_surface_id(sdf_obj, sid)
            else:
                from freecad.fields.core.input.view_projector import ViewProjector
                proj = ViewProjector(view)
                sdf_result = proj.get_sdf_hit({"Position": qt_pos})
                if sdf_result:
                    _, _, sdf_obj = sdf_result

            # A cut face carries the target's surface id, so the cutter is decided here on the
            # CPU (AUP-023F, option B): a click on a hole wall selects the cutter whole.
            self.last_cut = None
            if sdf_obj is not None:
                cut = self._cut_under_click(sdf_obj, view, qt_pos)
                if cut is not None:
                    self.last_cut = (cut[0], sdf_obj, cut[1])    # (cutter, clicked part, Boolean id)
                    sdf_obj, node_id = cut[0], None

            if sdf_obj and keep_if_selected:
                if not self._is_selected(sdf_obj, node_id):
                    FreeCADGui.Selection.clearSelection()
                    self._add(sdf_obj, node_id)
                return True
            if sdf_obj:
                from freecad.fields.core.input.input_manager import FldInputManager
                input_mgr = FldInputManager.get_instance()
                is_multi = input_mgr.is_shift_down() or input_mgr.is_ctrl_down()

                if is_multi:
                    if self._is_selected(sdf_obj, node_id):
                        self._remove(sdf_obj, node_id)
                    else:
                        self._add(sdf_obj, node_id)
                else:
                    FreeCADGui.Selection.clearSelection()
                    self._add(sdf_obj, node_id)
                return True
        except Exception as e:
            fld_logger.debug(f"SDF selection failed: {e}")
        return False

    last_cut = None     # (cutter, clicked part, Boolean id) of the last click that hit a hole wall

    @staticmethod
    def _cut_under_click(part, view, qt_pos):
        """(cutter, Boolean id) when the click at `qt_pos` on SDF part `part` lands on the wall
        of one of its live cuts; else None. A part with no live cut costs nothing more: the
        ray march of `part` alone runs only when it has one."""
        from freecad.fields.core.graph.modifier_access import is_graph_object
        from freecad.fields.core.graph import part_combine
        if not is_graph_object(part) or not part_combine.cutters_of(part):
            return None
        import FreeCAD
        from freecad.fields.core.input.input_manager import FldInputManager
        rp, rd = FldInputManager.get_instance().get_ray(view, {"Position": qt_pos})
        if rp is None or rd is None:
            return None
        hit = part.Proxy.get_sdf_field(part).ray_march(rp, FreeCAD.Vector(rd).normalize())
        if not hit:
            return None
        return part_combine.cutter_at(part, hit[0], part_combine.pick_tolerance(part))

    @staticmethod
    def _add(obj, node_id):
        """Select `obj`, or its node `node_id` as the sub-element."""
        import FreeCADGui
        if node_id:
            FreeCADGui.Selection.addSelection(obj.Document.Name, obj.Name, node_id)
        else:
            FreeCADGui.Selection.addSelection(obj)

    @staticmethod
    def _remove(obj, node_id):
        """Deselect `obj`'s node `node_id`, or `obj` itself when there is no node."""
        import FreeCADGui
        if node_id:
            FreeCADGui.Selection.removeSelection(obj.Document.Name, obj.Name, node_id)
        else:
            FreeCADGui.Selection.removeSelection(obj)

    @staticmethod
    def _is_selected(obj, node_id):
        """True when `obj` (with no node), or its node `node_id`, is selected."""
        import FreeCADGui
        if not node_id:
            return any(s.Name == obj.Name and s.Document.Name == obj.Document.Name
                       for s in FreeCADGui.Selection.getSelection())
        return any(s.ObjectName == obj.Name and s.DocumentName == obj.Document.Name
                   and node_id in sub_names(s)
                   for s in selection_entries())

    _LONG_PRESS_MAX = 8      # a pick pie is one level (PIE_SLOTS)

    def long_press_items(self, qt_pos):
        """The no-tool long-press pick: what is under `qt_pos`, nearest the eye
        first, at most _LONG_PRESS_MAX, as leaves that select it alone. An SDF part with two
        or more pick fields (a combined part's instances) gives one entry per hit
        field, selecting the node a click on it would (sdf_parts.branch_pick_node);
        other SDF objects by ray march and the rest by FreeCAD's pick give one entry each,
        selecting the object. Labels that repeat get " (<node id>)"."""
        import FreeCAD, FreeCADGui
        view = FreeCADGui.ActiveDocument.ActiveView if FreeCADGui.ActiveDocument else None
        doc = FreeCAD.ActiveDocument
        if view is None or doc is None:
            return []
        from freecad.fields.core.input.input_manager import FldInputManager
        from freecad.fields.core.input.view_projector import ViewProjector
        from freecad.fields.core.graph.sdf_parts import branch_pick_node, node_pick_label
        ed = {"Position": qt_pos}
        im = FldInputManager.get_instance()
        rp, rd = im.get_ray(view, ed)
        if rp is None or rd is None:
            return []
        rd = FreeCAD.Vector(rd).normalize()
        found = {}                       # (obj.Name, node id or None) -> (depth, obj, node)
        sdf_names = set()
        for pt, _n, obj, bid, field in ViewProjector(view).get_branch_hits(ed):
            sdf_names.add(obj.Name)
            node = None if bid is None else branch_pick_node(obj, bid, field)
            found.setdefault((obj.Name, node), ((pt - rp).dot(rd), obj, node))
            from freecad.fields.core.graph import part_combine
            cut = (part_combine.cutter_at(obj, pt, part_combine.pick_tolerance(obj))
                   if part_combine.cutters_of(obj) else None)
            if cut is not None:                      # the hole wall under the mouse: its cutter too
                found.setdefault((cut[0].Name, None), ((pt - rp).dot(rd), cut[0], None))
        x, y = im.get_gl_pos_phys(view, ed)
        for info in (view.getObjectsInfo((x, y)) or []) if x is not None else []:
            obj = doc.getObject(info.get("Object", "")) if info else None
            if obj is None or obj.Name in sdf_names or (obj.Name, None) in found:
                continue
            p = FreeCAD.Vector(info.get("x", 0.0), info.get("y", 0.0), info.get("z", 0.0))
            found[(obj.Name, None)] = ((p - rp).dot(rd), obj, None)
        ranked = sorted(found.values(), key=lambda d: d[0])[:self._LONG_PRESS_MAX]
        labels = [o.Label if n is None else node_pick_label(o, n) for _d, o, n in ranked]
        repeated = {l for l in labels if labels.count(l) > 1}
        labels = [f"{l} ({n})" if (l in repeated and n is not None) else l
                  for l, (_d, _o, n) in zip(labels, ranked)]
        return [MenuItem(l, action=lambda o=o, n=n: self._select_only(o, n))
                for l, (_d, o, n) in zip(labels, ranked)]

    def _select_only(self, obj, node_id=None):
        """Clear the selection, then select `obj`, or its node `node_id` (as a click does)."""
        import FreeCADGui
        FreeCADGui.Selection.clearSelection()
        self._add(obj, node_id)


class FldSelectionObserver:
    """Blocks FreeCAD object selection while a Fields tool is active and handles redraws."""

    def addSelection(self, docName, objName, subName, pnt):
        if FldToolManager.get_instance().has_active_tool():
            try:
                import FreeCAD, FreeCADGui
                doc = FreeCAD.getDocument(docName)
                if doc:
                    obj = doc.getObject(objName)
                    if obj:
                        FreeCADGui.Selection.removeSelection(obj)
            except Exception as e:
                fld_logger.warn(f"FldSelectionObserver.addSelection: selection removal failed: {e}")
        else:
            self._request_redraw()

    def removeSelection(self, docName, objName, subName):
        if not FldToolManager.get_instance().has_active_tool():
            self._request_redraw()

    def clearSelection(self, docName):
        if not FldToolManager.get_instance().has_active_tool():
            self._request_redraw()

    def _request_redraw(self):
        try:
            import FreeCADGui
            view = FreeCADGui.ActiveDocument.ActiveView
            if view:
                view.redraw()
        except Exception as e:
            fld_logger.debug(f"FldSelectionObserver._request_redraw: redraw failed: {e}")


class _ToolDocumentObserver:
    """Document observer: ends the tool working in a document that is about to close."""

    def __init__(self, manager):
        self._manager = manager

    def slotDeletedDocument(self, doc):
        self._manager.end_tool_of_document(doc)


class FldToolManager:
    """Singleton tracking the currently active Fields tool.

    Lives in core/ so input_manager.py and other core modules can import it
    without creating a circular dependency on tools/.
    """
    _instance = None

    @classmethod
    def get_instance(cls):
        if cls._instance is None:
            cls._instance = FldToolManager()
        return cls._instance

    def __init__(self):
        self._active_tool = None
        self._document_observer = None

    def install_document_observer(self) -> None:
        """Watch for documents closing (workbench Activated); once."""
        import FreeCAD
        add = getattr(FreeCAD, "addDocumentObserver", None)
        if add is None or self._document_observer is not None:
            return
        self._document_observer = _ToolDocumentObserver(self)
        add(self._document_observer)

    def remove_document_observer(self) -> None:
        """Stop watching (workbench Deactivated)."""
        import FreeCAD
        observer, self._document_observer = self._document_observer, None
        remove = getattr(FreeCAD, "removeDocumentObserver", None)
        if observer is not None and remove is not None:
            remove(observer)

    def end_tool_of_document(self, doc) -> None:
        """End the active tool if it works in `doc`, which is about to close. A tool of
        another document is left alone."""
        tool = self._active_tool
        own = getattr(tool, "doc", None)
        if own is None:
            return
        try:
            if own.Name != doc.Name:
                return
            tool.document_closing()
        except Exception:
            fld_logger.exception(f"{type(tool).__name__}: ending with its document failed")
            self.set_active_tool(None)

    def set_active_tool(self, tool):
        old_tool = self._active_tool
        fld_logger.debug(
            f"FldToolManager.set_active_tool: {type(old_tool).__name__ if old_tool else None} -> {type(tool).__name__ if tool else None}",
            category="input",
        )
        self._active_tool = tool
        if _session_recorder.ACTIVE and tool is not old_tool:
            try:
                if old_tool is not None:
                    _session_recorder.record("tool_end", tool=type(old_tool).__name__)
                if tool is not None:
                    _session_recorder.record("tool_start", tool=type(tool).__name__)
            except Exception as e:
                fld_logger.error(f"[Session] tool change not recorded: {e}")

    def get_active_tool(self):
        return self._active_tool

    def has_active_tool(self):
        return self._active_tool is not None

    # Attributes a tool may hold its working object in, in the order a command
    # should prefer them: the modifier tools use _target_obj, FldBase creators
    # _active_obj, the work plane tool _editing_obj.
    _TARGET_ATTRS = ("_target_obj", "_active_obj", "_editing_obj")

    def get_active_tool_object(self):
        """The document object the active tool is working on, or None."""
        tool = self._active_tool
        if tool is None:
            return None
        for attr in self._TARGET_ATTRS:
            obj = getattr(tool, attr, None)
            if obj is not None:
                return obj
        return None


def resolve_command_target():
    """The object a selection-driven command should act on.

    The current selection when there is one, otherwise whatever the active tool is
    editing. The fallback is not a convenience: FreeCADGui.Selection is *always*
    empty while a Fields tool runs, because FldSelectionObserver.addSelection removes
    every selection -- programmatic ones included -- for as long as
    has_active_tool() is true. A command invoked from inside an edit session
    therefore sees nothing selected and tells the user to select something, with
    the object in question sitting right there under the tool.
    """
    import FreeCADGui
    sel = FreeCADGui.Selection.getSelection()
    if sel:
        return sel[0]
    return FldToolManager.get_instance().get_active_tool_object()


def selected_parts():
    """The SDF parts selected whole (no sub-element, i.e. picked in the tree), in selection
    order, each once. Two of them are what Fuse/Cut/Common combine into a new part."""
    from freecad.fields.core.graph.modifier_access import is_graph_object
    out = []
    for entry in selection_entries():
        obj = getattr(entry, "Object", None)
        subs = sub_names(entry)
        if obj is not None and not subs and is_graph_object(obj) and obj not in out:
            out.append(obj)
    return out


def selected_nodes_by_part():
    """[(SDF part, [node ids])] of every SDF part in the selection that has a node selected, the
    parts and the ids in the order they were added to the selection. The entry lists a selected
    object's sub-elements in the order they were added (measured on 26.3, Round 4)."""
    from freecad.fields.core.graph.modifier_access import is_graph_object
    out = []
    for entry in selection_entries():
        obj = getattr(entry, "Object", None)
        subs = sub_names(entry)
        if obj is not None and subs and is_graph_object(obj):
            out.append((obj, subs))
    return out


def selected_sdf_nodes():
    """The first of `selected_nodes_by_part`, (SDF part, [node ids]); None when no SDF part has a
    node selected."""
    hits = selected_nodes_by_part()
    return hits[0] if hits else None


def selected_node_parts():
    """The SDF parts that have a node selected (a shape picked in the 3D view), in selection
    order, each once. Two of them are what Fuse/Cut/Common combine into a new part, as two
    parts picked whole are."""
    out = []
    for part, _ids in selected_nodes_by_part():
        if part not in out:
            out.append(part)
    return out


def selected_sdf_node():
    """(SDF part, node id) of the node last added to the selection, the most recent
    click; None when no SDF part has a node selected (selected_sdf_nodes)."""
    hit = selected_sdf_nodes()
    return (hit[0], hit[1][-1]) if hit else None


def selected_material_nodes():
    """Return a list of ``(sdf, node_id)`` pairs for the current selection.

    Each selected sub-element on a graph object resolves to ``(obj, sub)``.
    A whole graph object selected (no sub-elements) resolves to all its
    appearance nodes (`sdf_parts.APPEARANCE_TYPES`), ``(obj, node_id)``.
    """
    from freecad.fields.core.graph.modifier_access import is_graph_object, _graph_of
    from freecad.fields.core.graph.sdf_parts import APPEARANCE_TYPES
    out = []
    seen = set()
    for entry in selection_entries():
        obj = getattr(entry, "Object", None)
        if obj is None or not is_graph_object(obj):
            continue
        subs = sub_names(entry)
        if subs:
            node_ids = subs
        else:
            graph = _graph_of(obj)
            node_ids = [n["id"] for n in graph.get("nodes", [])
                        if "id" in n and n.get("type") in APPEARANCE_TYPES] if graph else []
        for nid in node_ids:
            key = (obj.Name, nid)
            if key not in seen:
                seen.add(key)
                out.append((obj, nid))
    return out


def resolve_drawn_shape():
    """(SDF part, node id or "") whose drawn shape a reading command (Slice, CNC) takes: the
    selected shape, or "" for the one part selected whole. A hidden live cutter, which a click on
    a hole's wall selects, stands for the part it cuts. None with nothing usable selected.

    Raises:
        ValueError: the hidden cutter cuts several parts; the text is for the user.
    """
    from freecad.fields.core.graph.part_combine import cut_by_hidden
    hit = resolve_command_node()
    if hit is None:
        whole = selected_parts()
        if len(whole) != 1:
            return None
        hit = (whole[0], "")
    cut = cut_by_hidden(hit[0])
    if len(cut) > 1:
        raise ValueError("This cutter cuts several objects. Select the one you want in the tree.")
    return (cut[0], "") if cut else hit


def resolve_command_node():
    """(SDF part, node id) a node-driven command acts on: the node last added to the
    selection (selected_sdf_node), else the node the active tool edits -- its `_sdf` and
    `_node_id`, which the primitive creators set -- when that `_sdf` is a document
    SDF; else None. The fallback exists for the reason resolve_command_target's does: the
    selection is always empty while a Fields tool runs.
    """
    hit = selected_sdf_node()
    if hit is not None:
        return hit
    from freecad.fields.core.graph.modifier_access import is_graph_object
    tool = FldToolManager.get_instance().get_active_tool()
    sdf, node_id = getattr(tool, "_sdf", None), getattr(tool, "_node_id", None)
    if sdf is not None and node_id and is_graph_object(sdf):
        return sdf, node_id
    return None
