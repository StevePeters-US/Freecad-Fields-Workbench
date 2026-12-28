# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.objects.fld_sdf_graph_object

The SDF object: one document object whose field is built by a node graph held in
FieldGraphJson. Do not move this class once a release has shipped: a saved
document names it by module path.
"""
import json

import FreeCAD

from freecad.fields.core import fld_logger
from freecad.fields.core.sdf.sdf_constants import SURFACE_ID_UNSET

# A graph with only an output: builds no field until something is wired to it.
EMPTY_GRAPH = {"nodes": [{"id": "out", "type": "field_output", "params": {}}], "wires": []}
VOXEL_SIZE_DOC = ("Voxel size of this shape where it is drawn from voxels (a voxel field, a cage, a clear "
                  "material, a very complex shape). 0 = automatic: shortest side / Voxel Grid Resolution.")


def sync_graph_inputs(fp, graph):
    """Set fp.GraphInputs to the objects `graph` reads by name, in first-seen order; assign only on a change.
    A part_instance links its part unless that part contains fp (a cycle FreeCAD would refuse)."""
    from freecad.fields.core.graph.part_combine import contains_part
    if not hasattr(fp, "GraphInputs"):
        return
    doc = getattr(fp, "Document", None)
    if not doc:
        return
    names = []
    for n in graph.get("nodes", []):
        ntype = n.get("type")
        p = n.get("params", {})
        if ntype == "object_input":
            name = p.get("object_name") or p.get("target")
            if name and name not in names:
                names.append(name)
        elif ntype == "cage":
            name = p.get("source_mesh")
            if name and name not in names:
                names.append(name)
        elif ntype == "shape_source":
            name = p.get("source")
            if name and name not in names:
                names.append(name)
        elif ntype == "object_points":
            for name in p.get("objects", []) or []:
                if name and name not in names:
                    names.append(name)
        elif ntype == "part_instance":
            name = p.get("part")
            target = doc.getObject(name) if name else None
            if (target is not None and target is not fp and name not in names
                    and not contains_part(target, fp.Name)):
                names.append(name)
        from freecad.fields.core.graph.param_expressions import expression_objects, expressions_of
        for text in expressions_of(p).values():
            for name in expression_objects(text, doc):
                if name != fp.Name and name not in names:
                    names.append(name)
    new_links = [doc.getObject(n) for n in names if doc.getObject(n) is not None]
    curr_links = getattr(fp, "GraphInputs", []) or []
    if curr_links != new_links:
        fp.GraphInputs = new_links


def refresh_instancers(fp, _seen=None):
    """Rebuild and publish every SDF part that reads `fp` through GraphInputs (a Part Instance,
    a live cutter), then theirs. A tool's drag previews `fp` without a recompute, and a node
    edit recomputes only `fp`, so without this a part cut by `fp` keeps the old cut."""
    seen = set() if _seen is None else _seen
    for dep in getattr(fp, "InList", []) or []:
        proxy = getattr(dep, "Proxy", None)
        if (dep.Name in seen or not isinstance(proxy, FldSdfGraphProxy)
                or fp not in (getattr(dep, "GraphInputs", []) or [])):
            continue
        seen.add(dep.Name)
        try:
            proxy.refresh_for_instanced_change(dep)
        except Exception as e:
            fld_logger.debug(f"refresh_instancers({getattr(dep, 'Label', '?')}): {e}")
        refresh_instancers(dep, seen)


class FldSdfGraphProxy:
    """Proxy for an SDF object. FieldGraphJson is the state; the field is rebuilt from it.

    A graph that fails to build leaves the last good field in place and puts the
    reason in GraphError. A failing graph is compiled once per change, not once per
    read: get_sdf_field is called by the renderer on every update.
    """

    def __init__(self, obj, graph=None):
        self.SdfField = None
        self._stale = True
        self._last_error = ""
        obj.Proxy = self
        if not hasattr(obj, "ShapeType"):
            obj.addProperty("App::PropertyString", "ShapeType", "Fields", "Type of primitive")
        obj.ShapeType = "sdf"
        if not hasattr(obj, "SdfType"):
            obj.addProperty("App::PropertyString", "SdfType", "Sdf", "SDF primitive type")
        obj.SdfType = "graph"
        if not hasattr(obj, "SurfaceIdBase"):
            obj.addProperty("App::PropertyInteger", "SurfaceIdBase", "Fields",
                            "Monotonic surface ID base")
            from freecad.fields.core.objects.fld_surface_id import allocate_surface_ids
            doc = getattr(obj, "Document", None)
            obj.SurfaceIdBase = allocate_surface_ids(doc, 1) if doc else SURFACE_ID_UNSET
        if not hasattr(obj, "GraphError"):
            obj.addProperty("App::PropertyString", "GraphError", "Sdf",
                            "Why the graph's last build failed; empty when it built")
            if hasattr(obj, "setEditorMode"):
                obj.setEditorMode("GraphError", 1)   # read-only
        obj.GraphError = ""
        if not hasattr(obj, "GraphInputs"):
            obj.addProperty("App::PropertyLinkList", "GraphInputs", "Sdf",
                            "SDF objects referenced by Object Input nodes")
            if hasattr(obj, "setEditorMode"):
                obj.setEditorMode("GraphInputs", 1)   # read-only
        if not hasattr(obj, "BakeResolution"):
            obj.addProperty("App::PropertyInteger", "BakeResolution", "Sdf",
                            "Voxel grid resolution for this object's render bake. 0 = automatic.")
            obj.BakeResolution = 0
        if not hasattr(obj, "VoxelSize"):
            obj.addProperty("App::PropertyLength", "VoxelSize", "Sdf", VOXEL_SIZE_DOC)
            obj.VoxelSize = 0
        if not hasattr(obj, "FieldGraphJson"):
            obj.addProperty("App::PropertyString", "FieldGraphJson", "Sdf",
                            "Node graph that builds this object's field")
        obj.FieldGraphJson = json.dumps(graph if graph is not None else EMPTY_GRAPH)

    def __getstate__(self):
        """Nothing on the proxy is persisted; FieldGraphJson is the state.

        The default would hand FreeCAD a live SdfField to JSON-dump on save.
        """
        return {}

    def __setstate__(self, state):
        pass

    def onDocumentRestored(self, obj):
        if not hasattr(obj, "VoxelSize"):
            obj.addProperty("App::PropertyLength", "VoxelSize", "Sdf", VOXEL_SIZE_DOC)
            obj.VoxelSize = 0
        self._stale = True

    def onChanged(self, fp, prop):
        if prop in ("FieldGraphJson", "Placement", "GraphInputs", "BakeResolution",
                    "VoxelSize"):
            self._stale = True
            if prop == "Placement":
                self._pl_changed = True
            else:
                self._other_changed = True

    _pl_changed = False
    _other_changed = False
    _placement_only = False

    @staticmethod
    def _voxel_size(fp):
        """The part's VoxelSize in mm (0 = automatic)."""
        v = getattr(fp, "VoxelSize", 0.0) or 0.0
        return float(getattr(v, "Value", v))

    def _rebuild(self, fp):
        """Compile the graph into SdfField. On failure keep the last good field."""
        # Only the Placement moved (and no curve or sheet the graph reads changed): a branch
        # holding a live cutter keeps its cutter-free sub-branches (`_unchanged_subbranches`),
        # so the baked part-frame field survives the move.
        inputs = self._foreign_inputs(fp)[1]
        self._inputs_same = getattr(self, "_inputs_sig", None) == inputs
        self._placement_only = (self._pl_changed and not self._other_changed
                                and self._inputs_same)
        self._pl_changed = self._other_changed = False
        self._stale = False
        self._inputs_sig = inputs
        label = getattr(fp, "Label", "?")
        try:
            graph = json.loads(getattr(fp, "FieldGraphJson", "") or "{}")
        except ValueError as e:
            self._last_error = f"FieldGraphJson is not valid JSON: {e}"
            fld_logger.warn(f"{label}: {self._last_error}")
            return
        if not isinstance(graph, dict):
            self._last_error = "FieldGraphJson is not a JSON object."
            fld_logger.warn(f"{label}: {self._last_error}")
            return
        self._rebuild_branches(fp, graph)

    def _apply_bake_resolution(self, fp, field, res):
        """Set `field.bake_resolution = res` when the bake budget allows; warn otherwise."""
        try:
            from freecad.fields.core.sdf.sdf.cage_limits import check_bake_budget, CageBudgetError
            check_bake_budget(resolution=res, total_voxels=res ** 3, operation="BakeResolution")
            field.bake_resolution = res
        except CageBudgetError as e:
            fld_logger.warn(f"{getattr(fp, 'Label', '?')}: {e}")

    def _rebuild_branches(self, fp, graph):
        """An SDF part's build: one field per root branch, each rebuilt only
        when its branch_key, the Placement or BakeResolution changed; SdfField is their
        union. A branch that fails keeps every branch and SdfField as they were and sets the
        error. A root that is not a plain Union is one branch, "root", always rebuilt
        (but for what a live cutter leaves unchanged: `_unchanged_subbranches`).
        """
        from freecad.fields.core.graph.sdf_parts import part_context, to_world
        from freecad.fields.core.graph.field_compiler import compile_field_graph, compile_branch
        from freecad.fields.core.graph.branch_graph import ROOT_ID, branch_key, root_branches
        pl_key = self._placement_key(fp)
        res = getattr(fp, "BakeResolution", 0) or 0
        vox = self._voxel_size(fp)
        ids = root_branches(graph)
        whole = ids is None
        if whole:
            ids = [ROOT_ID]
        new = {}
        # The Placement is not in a branch's key: the part-frame field is cached and only
        # its world wrapper is made again (`_placed`), so a Placement change recompiles
        # nothing and the renderer sees the same baked field under a new matrix.
        placement_only = self._placement_only
        self._placement_only = False
        # What each node built last time, for the nodes an edit does not touch.
        # The part's voxel sizes are set on the fields, so others need new ones.
        here = {n.get("id") for n in graph.get("nodes", [])}
        held = self.__dict__.get("_built", {}) if self.__dict__.get("_built_at") == (res, vox) else {}
        self._built_at = (res, vox)
        built = self._built = {k: v for k, v in held.items() if k in here}
        for nid in ids:
            key = None if whole else branch_key(graph, nid)
            full = None if key is None else (res, vox, key)

            def make_local(nid=nid, key=key):
                ctx = part_context(fp)
                top = nid
                if whole:       # a live cut can sit above the root: look from the output
                    top = next((n.get("id") for n in graph.get("nodes", [])
                                if n.get("type") == "field_output"), nid)
                kept, carries = ((None, None) if key is not None
                                 else self._unchanged_subbranches(fp, graph, top, placement_only))
                result = (compile_field_graph(graph, ctx, given=kept, unchanged=kept,
                                              carries=carries, built=built) if whole
                          else compile_branch(graph, nid, ctx, given=kept, unchanged=kept,
                                              carries=carries, built=built))
                if result.error:
                    raise ValueError(result.error)
                return result.field
            try:
                new[nid] = (full, self._placed(fp, "b", nid, full, pl_key, make_local))
            except ValueError as e:
                self._last_error = str(e)
                fld_logger.warn(f"{getattr(fp, 'Label', '?')}: graph did not build: {e}")
                return
        glass = self._glass_nodes(graph)
        render = self._build_render_branches(fp, graph, pl_key, res, glass, whole)
        if render is None:
            return
        self._last_error = ""
        self._branches = new
        self._render_branches = render
        self._pick_fields = None
        self._ghosts = self._build_ghosts(fp, graph, pl_key, res)
        self._glass = self._build_glass(fp, graph, pl_key, res, glass)
        self._union_branches()

    def _placed(self, fp, kind, nid, full, pl_key, make_local, plain=False):
        """The world field of the part-frame field `make_local()` builds, cached under
        (kind, nid) while `full` (the key without the Placement) is unchanged. A changed
        Placement makes a new world wrapper around the same local field (no compile); a None
        `full` always builds. `make_local` may raise ValueError, which propagates."""
        store = self.__dict__.setdefault("_locals", {})
        held = store.get((kind, nid))
        if full is not None and held is not None and held[0] == full:
            _full, local, held_pl, world = held
            if held_pl != pl_key:
                world = self._world_of(fp, local, plain)
                store[(kind, nid)] = (full, local, pl_key, world)
            return world
        local = make_local()
        world = self._world_of(fp, local, plain)
        store[(kind, nid)] = (full, local, pl_key, world)
        return world

    @staticmethod
    def _entry(old, nid, full, world):
        """`old[nid]` when it is already (full, world), else a new (full, world): an unchanged
        entry stays the same tuple."""
        held = old.get(nid)
        return held if held is not None and held[0] == full and held[1] is world else (full, world)

    def _world_of(self, fp, local, plain):
        if plain:
            from freecad.fields.core.graph.sdf_parts import to_world
            return to_world(fp, local)
        return self._finish_world(fp, local)

    def _finish_world(self, fp, local):
        """`to_world(fp, local)` with the part's bake resolution and VoxelSize set on the world
        field and on the part-frame one (the renderer bakes the latter)."""
        from freecad.fields.core.graph.sdf_parts import to_world
        world = to_world(fp, local)
        res = getattr(fp, "BakeResolution", 0) or 0
        vox = self._voxel_size(fp)
        for f in {id(x): x for x in (local, world) if x is not None}.values():
            if res > 0:
                self._apply_bake_resolution(fp, f, res)
            f.render_voxel = vox
        return world

    def _unchanged_subbranches(self, fp, graph, nid, placement_only=False):
        """({node id: field} or None, the graph's `branch_carries` or None when not worked out)
        for a branch holding a Part Instance (a live cutter): each largest
        sub-branch of `nid` with no Part Instance that feeds, through its Field output, a node
        with one. While refresh_instancers rebuilds this part only because an instanced part
        changed (`_reuse_subbranches`) and FieldGraphJson is unchanged, such a sub-branch
        cannot have changed, so the last build's field object is given back: the unchanged
        side of a live cut is not rebuilt between drag frames and stays the same object, so
        the Boolean's changed_region rebakes only around the cutter. Any other
        rebuild builds them afresh (a curve the branch reads may have moved). Fields are in
        the branch's frame, without the sub-branch's own carry (the compiler applies it)."""
        from freecad.fields.core.graph.branch_graph import _upstream
        from freecad.fields.core.graph.field_compiler import branch_carries, compile_branch
        from freecad.fields.core.graph.sdf_parts import part_context
        reuse = placement_only or (getattr(self, "_reuse_subbranches", False)
                                   and getattr(self, "_inputs_same", False))
        held = self.__dict__.setdefault("_sub_plans", {}).get(nid)
        if reuse and held is not None and held[0] == getattr(fp, "FieldGraphJson", ""):
            return held[1], held[2]     # the same plan as last time: a drag only moves the cutter
        types = {n.get("id"): n.get("type") for n in graph.get("nodes", [])}
        if "part_instance" not in types.values():
            return None, None
        ups = _upstream(graph, nid)
        live = {n for n in ups if any(types.get(u) == "part_instance" for u in _upstream(graph, n))}
        if not live:
            return None, None
        roots = {w.get("from_node") for w in graph.get("wires", [])
                 if w.get("to_node") in live and w.get("from_socket") == "Field"
                 and w.get("from_node") in ups and w.get("from_node") not in live}
        from freecad.fields.core.graph.branch_graph import branch_key
        text = getattr(fp, "FieldGraphJson", "")
        old =getattr(self, "_sub_cache", {})
        cache, given = {}, {}
        carries = branch_carries(graph, fp)
        for sub in sorted(roots):
            own = {k: v for k, v in carries.items() if k != sub}
            # Its own key: an edit elsewhere in the graph (a live cutter's instance moved,
            # AUP-013F) leaves a sub-branch whose nodes, wires and carries are the same as it
            # was, so its field object is kept and the target's volume is not rebaked.
            held = old.get(sub)
            sure = held is not None and reuse and held[0] == text
            key = None if sure else branch_key(graph, sub)
            sig = None if key is None else (key, repr(sorted(own.items(), key=lambda kv: kv[0])))
            if sure or (held is not None and sig is not None and held[2] == sig):
                cache[sub] = (text, held[1], held[2])
            else:
                result = compile_branch(graph, sub, part_context(fp), carries=own,
                                        built=self.__dict__.setdefault("_built", {}))
                if result.error or result.field is None:
                    continue
                cache[sub] = (text, result.field, sig)
            given[sub] = cache[sub][1]
        self._sub_cache = dict(old, **cache)
        self._sub_plans[nid] = (text, given or None, carries)
        return given or None, carries

    def refresh_for_instanced_change(self, fp):
        """Rebuild and publish `fp` because a part it instances changed, reusing every
        sub-branch that holds no Part Instance (_unchanged_subbranches)."""
        self._stale = True
        self._reuse_subbranches = True
        try:
            self.get_sdf_field(fp)
        finally:
            self._reuse_subbranches = False
        self.publish_branches(fp)

    @staticmethod
    def _glass_nodes(graph) -> frozenset:
        """Ids of the translucent nodes of `graph` (node_material.translucent_nodes)."""
        from freecad.fields.core.graph.node_material import translucent_nodes
        return translucent_nodes(graph)

    @staticmethod
    def _hidden_copy(graph, glass):
        """A deep copy of `graph` with every `glass` node's params set to `"visible": False`."""
        import copy
        hidden = copy.deepcopy(graph)
        for n in hidden.get("nodes", []):
            if n.get("id") in glass:
                if not isinstance(n.get("params"), dict):
                    n["params"] = {}
                n["params"]["visible"] = False
        return hidden

    def _compile_render_branch(self, fp, graph, glass, bid, res, given=None):
        """The world field of branch `bid` built with every `glass` node hidden, or None when
        that builds nothing. Raises ValueError with the compiler's message on a build error."""
        return self._finish_world(fp, self._render_local(fp, graph, glass, bid, given))

    def _render_local(self, fp, graph, glass, bid, given=None):
        """The part-frame field of branch `bid` built with every `glass` node hidden."""
        from freecad.fields.core.graph.sdf_parts import part_context
        from freecad.fields.core.graph.field_compiler import compile_field_graph, compile_branch
        from freecad.fields.core.graph.branch_graph import ROOT_ID
        hidden = self._hidden_copy(graph, glass)
        ctx = part_context(fp)
        result = (compile_field_graph(hidden, ctx, given=given) if bid == ROOT_ID
                  else compile_branch(hidden, bid, ctx, given=given))
        if result.error:
            raise ValueError(result.error)
        return result.field

    def _build_render_branches(self, fp, graph, pl_key, res, glass, whole):
        """{branch id: (key, world field | None)} for each branch holding a glass node: the
        branch built with those nodes hidden (what the body publishes). Cached like a branch,
        its key also holding which glass nodes the branch has. None when one fails to build
        (the error is set and nothing is replaced)."""
        from freecad.fields.core.graph.branch_graph import ROOT_ID, branch_key, branch_of
        old = getattr(self, "_render_branches", {})
        tops = {}
        for nid in sorted(glass):
            top = ROOT_ID if whole else branch_of(graph, nid)
            if top is not None:
                tops.setdefault(top, set()).add(nid)
        new = {}
        for bid, members in tops.items():
            key = None if whole else branch_key(graph, bid)
            full = None if key is None else (res, self._voxel_size(fp), key, frozenset(members))
            try:
                new[bid] = self._entry(old, bid, full, self._placed(
                    fp, "r", bid, full, pl_key,
                    lambda bid=bid: self._render_local(fp, graph, glass, bid)))
            except ValueError as e:
                self._last_error = str(e)
                fld_logger.warn(f"{getattr(fp, 'Label', '?')}: graph did not build: {e}")
                return None
        return new

    def _build_glass(self, fp, graph, pl_key, res, glass, given=None):
        """{node id: (key, world-space field)} for each node in `glass`: the node's own path
        field (field_compiler.path_field), in world space. Cached and logged like
        _build_ghosts: kept while (pl_key, res, branch_key of its branch) is unchanged; a None
        key rebuilds every time. A node that raises ValueError has no glass (debug line).

        given: a tool's live fields {node id: field} (preview_branch). Glass in a branch
        holding a `given` node is rebuilt with path_field(..., given=given), key None; every
        other glass already built is kept. None changes nothing."""
        from freecad.fields.core.graph.branch_graph import ROOT_ID, branch_key, branch_of
        from freecad.fields.core.graph.field_compiler import path_field
        from freecad.fields.core.graph.sdf_parts import part_context
        old = getattr(self, "_glass", {})
        new = {}
        given_branches = {branch_of(graph, nid) for nid in (given or {})}
        for nid in sorted(glass):
            top = branch_of(graph, nid)
            live = given if given and top in given_branches else None
            if given and live is None and nid in old:
                new[nid] = old[nid]
                continue
            bkey = None if top in (None, ROOT_ID) or live else branch_key(graph, top)
            full = None if bkey is None else (res, bkey)
            try:
                world = self._placed(
                    fp, "g", nid, full, pl_key,
                    lambda nid=nid, live=live: path_field(graph, nid, part_context(fp),
                                                          given=live, glass=True),
                    plain=True)
            except ValueError as e:
                fld_logger.debug(f"{getattr(fp, 'Label', '?')}: no glass for {nid}: {e}")
                continue
            if world is not None:
                new[nid] = self._entry(old, nid, full, world)
        return new

    def _union_branches(self):
        """SdfField = the union of the `_branches` fields that are not None (None when there
        are none; the one field itself when there is one)."""
        fields = [f for _key, f in getattr(self, "_branches", {}).values() if f is not None]
        if not fields:
            self.SdfField = None
        elif len(fields) == 1:
            self.SdfField = fields[0]
        else:
            from freecad.fields.core.sdf.sdf_boolean_compose import build_boolean_field
            self.SdfField = build_boolean_field("Fuse", fields, [], 0.0)

    GHOST_OPERATIONS = ("subtract", "intersect")

    _tool_ghost = None      # the Boolean whose ghost a tool shows while it runs

    def show_tool_ghost(self, fp, bid):
        """Draw the ghost of Boolean `bid` while a tool edits its cutter; None takes it away.
        Writes nothing to the document, so there is nothing to undo."""
        if bid == self._tool_ghost:
            return
        self._tool_ghost = bid
        self.get_sdf_field(fp)
        try:
            graph = json.loads(getattr(fp, "FieldGraphJson", "") or "{}")
        except ValueError:
            return                      # the build has said so
        # Only the ghosts: the body is what it was, and building it again can take seconds.
        self._ghosts = self._build_ghosts(fp, graph, self._placement_key(fp),
                                          getattr(fp, "BakeResolution", 0) or 0)
        self.publish_branches(fp)

    @staticmethod
    def _placement_key(fp):
        """((x, y, z), quaternion) of fp.Placement; None when it has none."""
        pl = getattr(fp, "Placement", None)
        return None if pl is None else ((pl.Base.x, pl.Base.y, pl.Base.z), tuple(pl.Rotation.Q))

    def _build_ghosts(self, fp, graph, pl_key, res, given=None):
        """{Boolean id: (key, world-space field)}: the ghost of each Boolean whose params set
        `"ghost": True` (or that a tool shows one of: show_tool_ghost), whose operation is in
        GHOST_OPERATIONS, and that is not hidden. The ghost is the union of
        field_compiler.path_field over the nodes wired
        into the Boolean's B input, put in world space (sdf_parts.to_world). A Boolean whose
        B side builds nothing, or raises, has no ghost; a raise is logged at debug (the body
        built). Cached like a branch: kept while (pl_key, res, branch_key of the branch
        holding the Boolean) is unchanged; a None key (a root that is not a plain Union, or
        a branch that reads the document) rebuilds every time.

        given: a tool's live fields {node id: field} (preview_branch). Every ghost in a branch
        holding a `given` node is rebuilt with path_field(..., given=given) and stored with key
        None; every other ghost already built is kept as it is. None changes nothing."""
        from freecad.fields.core.graph.branch_graph import ROOT_ID, branch_key, branch_of
        from freecad.fields.core.graph.field_compiler import path_field
        from freecad.fields.core.graph.sdf_parts import part_context
        old = getattr(self, "_ghosts", {})
        new = {}
        given_branches = {branch_of(graph, nid) for nid in (given or {})}
        for n in graph.get("nodes", []):
            bid, p = n.get("id"), n.get("params") or {}
            if (n.get("type") != "boolean"
                    or not (p.get("ghost") is True or bid == self._tool_ghost)
                    or p.get("operation") not in self.GHOST_OPERATIONS
                    or p.get("visible", True) is False):
                continue
            top = branch_of(graph, bid)
            live = given if given and top in given_branches else None
            if given and live is None and bid in old:
                new[bid] = old[bid]
                continue
            bkey = None if top in (None, ROOT_ID) or live else branch_key(graph, top)
            full = None if bkey is None else (res, bkey)
            srcs = [w.get("from_node") for w in graph.get("wires", [])
                    if w.get("to_node") == bid and w.get("to_socket") == "B"]

            def make_local(bid=bid, srcs=srcs, live=live):
                fields = []
                for src in srcs:
                    try:
                        f = path_field(graph, src, part_context(fp), given=live)
                    except ValueError as e:
                        fld_logger.debug(f"{getattr(fp, 'Label', '?')}: no ghost for {bid}: {e}")
                        continue
                    if f is not None:
                        fields.append(f)
                if not fields:
                    return None
                if len(fields) == 1:
                    return fields[0]
                from freecad.fields.core.sdf.sdf_boolean_compose import build_boolean_field
                return build_boolean_field("Fuse", fields, [], 0.0)
            world = self._placed(fp, "h", bid, full, pl_key, make_local, plain=True)
            if world is not None:
                new[bid] = self._entry(old, bid, full, world)
        return new

    def branch_fields(self) -> dict:
        """{branch id: world-space field} of the last build, in branch order, leaving out
        branches whose field is None; {} before the first build. A root that is not a plain
        Union is the one branch ROOT_ID. A copy: changing it changes nothing here."""
        return {nid: f for nid, (_key, f) in getattr(self, "_branches", {}).items()
                if f is not None}

    def pick_fields(self, fp) -> dict:
        """{node id: world-space field} for the long-press pick pie, rebuilding the
        part first if it is stale. For each built branch, in branch order: its pick leaves
        (branch_graph.pick_leaves), each as to_world(fp, path_field(graph, leaf,
        part_context(fp))); a branch whose leaves are just itself gives its own built field
        (branch_fields). A leaf that builds nothing (hidden) is left out. A leaf that raises
        ValueError gives its whole branch's built field under the branch id instead, with a
        debug line. A part that is one whole branch (ROOT_ID) or has none built gives
        branch_fields(). Kept until the next build (_rebuild_branches, preview_branch drop it);
        a copy: changing it changes nothing here."""
        self.get_sdf_field(fp)
        cached = getattr(self, "_pick_fields", None)
        if cached is not None:
            return dict(cached)
        from freecad.fields.core.graph.branch_graph import ROOT_ID, pick_leaves
        branches = self.branch_fields()
        if not branches or ROOT_ID in branches:
            self._pick_fields = branches
            return dict(branches)
        label = getattr(fp, "Label", "?")
        graph = json.loads(getattr(fp, "FieldGraphJson", "") or "{}")
        from freecad.fields.core.graph.field_compiler import path_field
        from freecad.fields.core.graph.sdf_parts import part_context, to_world
        out = {}
        for bid, bfield in branches.items():
            try:
                leaves = pick_leaves(graph, bid)
                if leaves == [bid]:
                    out[bid] = bfield
                    continue
                got = {}
                for leaf in leaves:
                    f = path_field(graph, leaf, part_context(fp))
                    if f is not None:
                        got[leaf] = to_world(fp, f)
            except ValueError as e:
                fld_logger.debug(f"{label}: pick pie uses branch {bid} whole: {e}")
                got = {bid: bfield}
            out.update(got)
        self._pick_fields = out
        return dict(out)

    def publish_branches(self, fp):
        """Send an SDF part's branches and its ghosts, each ghost under
        `ghost_node_id(boolean id)`, whose field changed since the last send, and release
        the ones gone or empty. Returns whether anything was sent.

        Called from execute and from SdfRendererStrategy.update; both may run for one
        change, and the second finds nothing changed and sends nothing.
        """
        sent = getattr(self, "_published_branches", {})
        render = getattr(self, "_render_branches", {})
        current = {}
        for nid, (_key, f) in getattr(self, "_branches", {}).items():
            if nid in render:
                f = render[nid][1]    # the branch with its glass nodes hidden
            if f is not None:
                current[nid] = f
        from freecad.fields.core.render.render_label import ghost_node_id, glass_node_id
        current.update({ghost_node_id(bid): f
                        for bid, (_key, f) in getattr(self, "_ghosts", {}).items()
                        if f is not None})
        current.update({glass_node_id(nid): f
                        for nid, (_key, f) in getattr(self, "_glass", {}).items()
                        if f is not None})
        changed = {nid: f for nid, f in current.items() if sent.get(nid) is not f}
        removed = [nid for nid in sent if nid not in current]
        if not changed and not removed:
            return False
        from freecad.fields.core.render.field_publish import publish_branches
        if publish_branches(fp, changed, removed):
            self._published_branches = current
            return True
        return False

    def preview_graph(self, fp, graph):
        """Draw `graph` in place of FieldGraphJson, for a tool's live drag: a
        SDF part's branches are rebuilt from it, only those whose branch_key changed, and
        published. Writes no document property, so a drag records no undo step. A `graph` that
        is not a dict does nothing.
        drop_preview goes back to FieldGraphJson. Returns whether anything was sent.
        """
        if not isinstance(graph, dict):
            return False
        from freecad.fields.core.render.field_publish import one_scene_update
        self._rebuild_branches(fp, graph)
        self._stale = False   # the preview is the current build until FieldGraphJson changes
        with one_scene_update():
            sent = self.publish_branches(fp)
            refresh_instancers(fp)
        return sent

    def drop_preview(self, fp):
        """Rebuild an SDF part from FieldGraphJson and publish what differs from the
        preview (Cancel after preview_graph). Returns whether anything was sent."""
        try:
            graph = json.loads(getattr(fp, "FieldGraphJson", "") or "{}")
        except (ValueError, TypeError) as e:
            fld_logger.debug(f"{getattr(fp, 'Label', '?')}: GraphInputs sync skipped: {e}")
            graph = None
        if isinstance(graph, dict):
            sync_graph_inputs(fp, graph)
        from freecad.fields.core.render.field_publish import one_scene_update
        self._stale = True
        self.get_sdf_field(fp)
        with one_scene_update():
            sent = self.publish_branches(fp)
            refresh_instancers(fp)
        return sent

    def preview_branch(self, fp, node_id, field):
        """Draw the branch that holds `node_id` with `field` as that node's Field output, writing
        no document property (a tool's live drag of a node whose field it holds: the deform
        cage). The branch is rebuilt (compile_branch with given={node_id: field}), stored with no
        branch key, so the next build rebuilds it from FieldGraphJson, and sent every time,
        even when the result is the object sent last time. Returns whether it was sent: False
        for a node in no branch (branch_of), a branch that fails to build or builds nothing,
        and always headless (no render label). The branch's ghosts are rebuilt with the same
        field and sent in the same call.
        """
        self.get_sdf_field(fp)          # _branches current before one of them is replaced
        try:
            graph = json.loads(getattr(fp, "FieldGraphJson", "") or "{}")
        except ValueError as e:
            fld_logger.warn(f"{getattr(fp, 'Label', '?')}: preview_branch: {e}")
            return False
        from freecad.fields.core.graph.sdf_parts import part_context, to_world
        from freecad.fields.core.graph.field_compiler import compile_field_graph, compile_branch
        from freecad.fields.core.graph.branch_graph import ROOT_ID, branch_of
        branch = branch_of(graph, node_id)
        if branch is None:
            return False
        ctx = part_context(fp)
        given = {node_id: field}
        result = (compile_field_graph(graph, ctx, given=given) if branch == ROOT_ID
                  else compile_branch(graph, branch, ctx, given=given))
        if result.error or result.field is None:
            fld_logger.warn(f"{getattr(fp, 'Label', '?')}: preview_branch {node_id}: "
                            f"{result.error or 'the branch builds nothing'}")
            return False
        world = to_world(fp, result.field)
        res = getattr(fp, "BakeResolution", 0) or 0
        if res > 0:
            self._apply_bake_resolution(fp, world, res)
        world.render_voxel = self._voxel_size(fp)
        branches =dict(getattr(self, "_branches", {}))
        branches[branch] = (None, world)
        self._branches = branches
        self._pick_fields = None
        self._union_branches()
        from freecad.fields.core.render.render_label import ghost_node_id, glass_node_id
        old_ghosts = getattr(self, "_ghosts", {})
        self._ghosts = self._build_ghosts(fp, graph, self._placement_key(fp), res, given=given)
        send = {branch: world}
        removed = []
        glass = self._glass_nodes(graph)
        if any(branch_of(graph, g) == branch for g in glass):
            # The dragged branch holds glass: the body is its render field, built with `given`.
            try:
                rfield = self._compile_render_branch(fp, graph, glass, branch, res, given=given)
            except ValueError as e:
                fld_logger.warn(f"{getattr(fp, 'Label', '?')}: preview_branch {node_id}: {e}")
                return False
            self._render_branches = dict(getattr(self, "_render_branches", {}),
                                         **{branch: (None, rfield)})
            del send[branch]
            if rfield is None:
                removed.append(branch)
            else:
                send[branch] = rfield
        old_glass = getattr(self, "_glass", {})
        self._glass = self._build_glass(fp, graph, self._placement_key(fp), res, glass,
                                        given=given)
        for nid, (_key, f) in self._glass.items():
            if f is not None and (nid not in old_glass or old_glass[nid][1] is not f):
                send[glass_node_id(nid)] = f
        for bid, (_key, f) in self._ghosts.items():
            if f is not None and (bid not in old_ghosts or old_ghosts[bid][1] is not f):
                send[ghost_node_id(bid)] = f
        from freecad.fields.core.render.field_publish import publish_branches
        if not publish_branches(fp, send, removed):
            return False
        published = dict(getattr(self, "_published_branches", {}), **send)
        for nid in removed:
            published.pop(nid, None)
        self._published_branches = published
        return True

    def get_sdf_field(self, fp):
        """The current field, rebuilt first if the graph or Placement changed.

        Writes no document property: the renderer calls this from updateData.
        """
        if getattr(self, "_stale", True):
            self._rebuild(fp)
        from freecad.fields.core.objects.fld_surface_id import stamp_surface_id
        return stamp_surface_id(fp, getattr(self, "SdfField", None))

    def get_local_sdf_field(self, fp):
        """The part's field in its own frame (no Placement): the union of its branches'
        part-frame fields, the same object while those are (a Placement change keeps it).
        What an instance places by its own placement (AUP-013F). None when there is none."""
        self.get_sdf_field(fp)
        store = self.__dict__.get("_locals", {})
        locals_ = [store[("b", nid)][1] for nid in getattr(self, "_branches", {})
                   if ("b", nid) in store and store[("b", nid)][1] is not None]
        key = tuple(id(f) for f in locals_)
        held = self.__dict__.get("_local_union")
        if held is not None and held[0] == key:
            return held[1]
        if not locals_:
            union = None
        elif len(locals_) == 1:
            union = locals_[0]
        else:
            from freecad.fields.core.sdf.sdf_boolean_compose import build_boolean_field
            union = build_boolean_field("Fuse", locals_, [], 0.0)
        if union is not None:
            from freecad.fields.core.objects.fld_surface_id import stamp_surface_id
            union = stamp_surface_id(fp, union)
        self._local_union = (key, union, locals_)
        return union

    def measure(self, fp, leaf_size=None, bbox_tol=None):
        """Measure the volume (mm^3) and tight world bounding box of this part."""
        from freecad.fields.core.sdf.sdf_measure import measure as _measure
        return _measure(fp, leaf_size=leaf_size, bbox_tol=bbox_tol)

    @staticmethod
    def _foreign_inputs(fp):
        """(SDF part count, signature) of GraphInputs: the signature is the property values of
        the other inputs (curves, spreadsheets), which refresh_instancers does not cover."""
        sdf, sig = 0, []
        for o in getattr(fp, "GraphInputs", None) or []:
            if isinstance(getattr(o, "Proxy", None), FldSdfGraphProxy):
                sdf += 1
                continue
            sig.append((o.Name, tuple(str(getattr(o, p, "")) for p in o.PropertiesList
                                      if p not in ("Shape", "Proxy", "ShapeMaterial"))))
        return sdf, tuple(sig)

    def _inputs_unchanged(self, fp):
        """True when `fp` has an SDF part among its GraphInputs, is not stale, and no other
        input changed since the last build. A change to an SDF part reaches `fp` through
        refresh_instancers, which already rebuilt it while that part executed, reusing its
        unchanged sub-branches; rebuilding again would replace them and make the next
        changed_region the whole part."""
        sdf, sig = self._foreign_inputs(fp)
        return (sdf > 0 and not getattr(self, "_stale", True)
                and getattr(self, "_inputs_sig", None) == sig)

    def execute(self, fp):
        """Rebuild, show the build error, and hand a new field to the renderer.

        FreeCAD calls this when the object or anything in GraphInputs recomputed, so the
        cached field is stale whatever onChanged saw, unless only SDF parts changed
        (_inputs_unchanged): refresh_instancers rebuilt `fp` for them.
        """
        from freecad.fields.core.render.field_publish import one_scene_update
        try:
            graph = json.loads(getattr(fp, "FieldGraphJson", "") or "{}")
        except (ValueError, TypeError) as e:
            fld_logger.debug(f"{getattr(fp, 'Label', '?')}: GraphInputs sync skipped: {e}")
            graph = None
        with one_scene_update():
            if isinstance(graph, dict):
                sync_graph_inputs(fp, graph)
            if not self._inputs_unchanged(fp):
                self._stale = True
            self.get_sdf_field(fp)
            err = getattr(self, "_last_error", "")
            if getattr(fp, "GraphError", "") != err:
                fp.GraphError = err
            self.publish_branches(fp)
            refresh_instancers(fp)
            import Part
            fp.Shape = Part.Shape()


def create_sdf_graph_object(name, graph=None, placement=None, doc=None):
    """Create an SDF object holding `graph` (default EMPTY_GRAPH).

    Marked dirty, not recomputed: the recompute belongs to the caller.
    """
    doc = doc or FreeCAD.activeDocument() or FreeCAD.newDocument()
    obj = doc.addObject("Part::FeaturePython", name)
    FldSdfGraphProxy(obj, graph)
    if isinstance(graph, dict):
        sync_graph_inputs(obj, graph)
    if placement is not None:
        obj.Placement = placement
    if FreeCAD.GuiUp:
        from freecad.fields.core.objects.fld_view_provider import FldViewProvider
        from freecad.fields.core.render.field_appearance import (
            DEFAULT_ADDITIVE_COLOR, apply_default_view_settings)
        FldViewProvider(obj.ViewObject)
        try:
            apply_default_view_settings(obj.ViewObject, DEFAULT_ADDITIVE_COLOR)
        except Exception as e:
            fld_logger.debug(f"create_sdf_graph_object: view settings failed for {name}: {e}")
    obj.touch()
    return obj

