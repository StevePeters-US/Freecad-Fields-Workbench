# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Cage edits from a list of steps with element selectors: what `api.edit_cage` runs.

Works on a cage field in memory (`cage_access` reads it from the node and writes it back).
Each topology step is the cage tool's own: `cage_edit` changes the topology,
`cage_rebuild.build_replacement_field` makes the new field, within the tool's face budget.
"""
import numpy as np

from freecad.fields.core.sdf.sdf import cage_edit
from freecad.fields.core.sdf.sdf.cage_deform import SdfCageDeformField
from freecad.fields.core.sdf.sdf.cage_limits import check_face_budget, predict_subdivide_faces

#: Default angle of the {"normal": ...} selector, degrees.
DEFAULT_WITHIN = 45.0


def describe(field) -> dict:
    """The control mesh of cage field `field` as plain lists (see `api.describe_cage`)."""
    verts = field.vertices
    faces = [[int(v) for v in f] for f in field._face_verts]
    return {
        "vertices": [[float(c) for c in p] for p in verts],
        "faces": faces,
        "face_centres": [[float(c) for c in verts[f].mean(axis=0)] for f in faces],
        "face_normals": [[float(c) for c in cage_edit.face_normal(verts[f])] for f in faces],
        "edges": [(int(a), int(b)) for a, b in field._edges],
        "sharpness": [float(s) for s in field._edge_sharpness],
        "straight": [bool(s) for s in field._edge_straight],
    }


def _is_int(value) -> bool:
    return isinstance(value, (int, np.integer)) and not isinstance(value, bool)


class _Editor:
    """One run of steps. `field` is replaced by topology steps; `last` is what the previous
    step made or moved: {"faces": [...], "vertices": [...], "edges": [vertex pairs]}."""

    def __init__(self, field):
        self.field = field
        self.last = {"faces": [], "vertices": [], "edges": []}

    # ── Selectors ────────────────────────────────────────────────────────────

    def _indices(self, items, count, what):
        out = []
        for i in items:
            if not _is_int(i) or not 0 <= i < count:
                raise ValueError(f"no {what} {i!r}: the cage has {count}")
            if int(i) not in out:
                out.append(int(i))
        return out

    def _last(self, kind):
        if not self.last[kind]:
            raise ValueError(f'"last" is empty: the step before made or moved no {kind}')
        return self.last[kind]

    def _matching(self, selector, points, normals):
        """Indices of `points` that pass the dict `selector` ("box", "normal" + "within")."""
        unknown = sorted(set(selector) - {"box", "normal", "within"})
        if unknown or not set(selector) & {"box", "normal"}:
            raise ValueError(f'a selector dict takes "box" or "normal" (with "within"), not {sorted(selector)}')
        keep = np.ones(len(points), dtype=bool)
        if "box" in selector:
            lo, hi = np.asarray(selector["box"], dtype=np.float64)
            keep &= np.all((points >= np.minimum(lo, hi) - 1e-6) & (points <= np.maximum(lo, hi) + 1e-6), axis=1)
        if "normal" in selector and normals is not None:
            direction = np.asarray(selector["normal"], dtype=np.float64)
            direction = direction / np.linalg.norm(direction)
            limit = np.cos(np.radians(float(selector.get("within", DEFAULT_WITHIN))))
            keep &= normals @ direction >= limit - 1e-9
        return [int(i) for i in np.flatnonzero(keep)]

    def faces(self, selector):
        faces = self.field._face_verts
        if _is_int(selector):
            selector = [selector]
        if isinstance(selector, str):
            found = list(range(len(faces))) if selector == "all" else (
                self._last("faces") if selector == "last" else None)
            if found is None:
                raise ValueError(f"unknown face selector {selector!r}")
        elif isinstance(selector, dict):
            verts = self.field.vertices
            found = self._matching(
                selector, np.array([verts[list(f)].mean(axis=0) for f in faces]),
                np.array([cage_edit.face_normal(verts[list(f)]) for f in faces]))
        else:
            found = self._indices(selector, len(faces), "face")
        if not found:
            raise ValueError(f"no face matches {selector!r}")
        return list(found)

    def vertices(self, selector):
        verts = self.field.vertices
        if _is_int(selector):
            selector = [selector]
        if isinstance(selector, str):
            found = list(range(len(verts))) if selector == "all" else (
                self._last("vertices") if selector == "last" else None)
            if found is None:
                raise ValueError(f"unknown vertex selector {selector!r}")
        elif isinstance(selector, dict) and "normal" in selector:
            found = sorted({v for fi in self.faces(selector) for v in self.field._face_verts[fi]})
        elif isinstance(selector, dict):
            found = self._matching(selector, verts, None)
        else:
            found = self._indices(selector, len(verts), "vertex")
        if not found:
            raise ValueError(f"no vertex matches {selector!r}")
        return list(found)

    def _edge_of(self, item):
        """(edge index, a, b): `item` an edge index or a vertex pair; a is where t = 0."""
        edges = self.field._edges
        if _is_int(item):
            ei = self._indices([item], len(edges), "edge")[0]
            return (ei,) + tuple(int(v) for v in edges[ei])
        if len(item) == 2 and all(_is_int(v) for v in item):
            a, b = int(item[0]), int(item[1])
            for ei, pair in enumerate(edges):
                if frozenset(pair) == frozenset((a, b)):
                    return ei, a, b
        raise ValueError(f"no edge {item!r}: give an edge index or a (vertex, vertex) pair")

    def edges(self, selector):
        """Edge indices. A tuple of two ints is one vertex pair; a list is a list of edges."""
        field = self.field
        if _is_int(selector) or (isinstance(selector, tuple) and len(selector) == 2
                                 and all(_is_int(v) for v in selector)):
            selector = [selector]
        if isinstance(selector, str):
            if selector == "all":
                return list(range(len(field._edges)))
            if selector != "last":
                raise ValueError(f"unknown edge selector {selector!r}")
            selector = self._last("edges")
        if isinstance(selector, dict) and "normal" in selector:
            pairs = {frozenset((f[i], f[(i + 1) % len(f)]))
                     for f in (field._face_verts[fi] for fi in self.faces(selector)) for i in range(len(f))}
            found = [ei for ei, e in enumerate(field._edges) if frozenset(e) in pairs]
        elif isinstance(selector, dict):
            found = self._matching(
                selector, np.array([field.vertices[list(e)].mean(axis=0) for e in field._edges]), None)
        else:
            found = [self._edge_of(item)[0] for item in selector]
        if not found:
            raise ValueError(f"no edge matches {selector!r}")
        return found

    # ── Topology steps ───────────────────────────────────────────────────────

    def _rebuild(self, topo, **kwargs):
        from freecad.fields.tools.cage_rebuild import build_replacement_field
        self.field = build_replacement_field(self.field, topo, **kwargs)

    def _ring_edges(self, ring):
        return [(ring[i], ring[(i + 1) % len(ring)]) for i in range(len(ring))]

    def _set_last_faces(self, fis):
        rings = [list(self.field._face_verts[fi]) for fi in fis]
        self.last = {"faces": list(fis),
                     "vertices": list(dict.fromkeys(int(v) for r in rings for v in r)),
                     "edges": [e for r in rings for e in self._ring_edges(r)]}

    def step_extrude(self, faces, distance):
        if isinstance(self.field, SdfCageDeformField):
            raise ValueError("a deform cage has no extrude step: extrude a cage made by create_cage_mesh")
        fis = self.faces(faces)
        for fi in fis:    # each face on its own; extrude_face keeps the other faces' indices
            check_face_budget(len(self.field._face_verts) + len(self.field._face_verts[fi]), "Extrude Face")
            topo = cage_edit.topology_copy(self.field)
            topo.extrude_face(fi, float(distance))
            self._rebuild(topo)
        self._set_last_faces(fis)

    def step_inset(self, faces, amount):
        fis = self.faces(faces)
        for fi in fis:
            check_face_budget(len(self.field._face_verts) + len(self.field._face_verts[fi]), "Inset Face")
            topo = cage_edit.topology_copy(self.field)
            _inner, kwargs = cage_edit.inset(self.field, topo, fi, float(amount))
            self._rebuild(topo, **kwargs)
        self._set_last_faces(fis)

    def step_loop_cut(self, edge, t=0.5):
        if not 0.0 < t < 1.0:
            raise ValueError("Insert Edge Loop refused: t must be between 0 and 1")
        if isinstance(edge, (str, dict)):
            edge = self.edges(edge)[0]
        ei, a, _b = self._edge_of(edge)
        ti = cage_edit.topology_edge(self.field, ei)[0]
        topo = cage_edit.topology_copy(self.field)
        check_face_budget(len(topo.faces) + len(topo.edge_ring(ti)[1]), "Insert Edge Loop")
        # t runs from `a`; the topology's edge may run the other way.
        t = float(t) if topo.edges[ti][0] == a else 1.0 - float(t)
        splits = topo.insert_edge_loop(ti, t)
        kwargs = cage_edit.loop_cut_kwargs(self.field, splits, t)
        self._rebuild(topo, **kwargs)
        new = [n for _a, _b, n in splits]
        made = set(new)
        self.last = {"faces": [i for i, f in enumerate(self.field._face_verts) if len(made & set(f)) >= 2],
                     "vertices": new,
                     "edges": [(int(p), int(q)) for p, q in self.field._edges if p in made and q in made]}

    def step_dissolve_loop(self, edge):
        if isinstance(edge, (str, dict)):
            edge = self.edges(edge)[0]
        topo = cage_edit.topology_copy(self.field)
        old_of_new = topo.dissolve_edge_loop(cage_edit.topology_edge(self.field, self._edge_of(edge)[0])[0])
        self._rebuild(topo, vertex_map=old_of_new.__getitem__, follow_new_edges=True)
        self.last = {"faces": [], "vertices": [], "edges": []}

    def step_merge(self, vertices):
        group = sorted(self.vertices(vertices))
        topo = cage_edit.topology_copy(self.field)
        old_of_new = topo.merge_vertices(group)
        self._rebuild(topo, **cage_edit.merge_kwargs(self.field, old_of_new, group, None))
        kept = [old_of_new.index(group[0])] if group[0] in old_of_new else []
        self.last = {"faces": [], "vertices": kept, "edges": []}

    def step_subdivide(self, levels=1):
        for _ in range(int(levels)):
            check_face_budget(predict_subdivide_faces(self.field.topology), "Subdivide")
            topo, kwargs = cage_edit.subdivide(self.field)
            self._rebuild(topo, **kwargs)
        self._set_last_faces(range(len(self.field._face_verts)))

    # ── Point steps ──────────────────────────────────────────────────────────

    def _map_vertices(self, chosen, mapping):
        """`mapping` (rows -> rows) on vertices `chosen`, their handles riding as in the tool."""
        field = self.field
        snap = {"vertices": field.vertices.copy(), "handles": field.handles.copy(),
                "types": list(field._handle_types), "straight": list(field._edge_straight),
                "selection": tuple(chosen)}
        verts, handles, align = cage_edit.transform_control_points(field, snap, mapping)
        cage_edit.set_control_points(field, verts, handles, align=align)
        moved = set(chosen)
        inside = [i for i, f in enumerate(field._face_verts) if set(f) <= moved]
        self.last = {"faces": inside, "vertices": list(chosen),
                     "edges": [(int(a), int(b)) for a, b in field._edges if a in moved and b in moved]}

    def _pivot(self, chosen, pivot):
        return self.field.vertices[chosen].mean(axis=0) if pivot is None else np.asarray(pivot, dtype=np.float64)

    def step_move(self, vertices, delta):
        delta = np.asarray(delta, dtype=np.float64).reshape(3)
        self._map_vertices(self.vertices(vertices), lambda p: p + delta)

    def step_scale(self, vertices, factor, pivot=None):
        chosen = self.vertices(vertices)
        centre = self._pivot(chosen, pivot)
        factor = np.broadcast_to(np.asarray(factor, dtype=np.float64), (3,))
        self._map_vertices(chosen, lambda p: centre + (p - centre) * factor)

    def step_rotate(self, vertices, axis, degrees, pivot=None):
        chosen = self.vertices(vertices)
        centre = self._pivot(chosen, pivot)
        k = np.asarray(axis, dtype=np.float64).reshape(3)
        k = k / np.linalg.norm(k)
        cross = np.array([[0.0, -k[2], k[1]], [k[2], 0.0, -k[0]], [-k[1], k[0], 0.0]])
        angle = np.radians(float(degrees))
        turn = np.eye(3) + np.sin(angle) * cross + (1.0 - np.cos(angle)) * cross @ cross    # Rodrigues
        self._map_vertices(chosen, lambda p: centre + (p - centre) @ turn.T)

    # ── Edge flags ───────────────────────────────────────────────────────────

    def step_sharp(self, edges, value=1.0):
        if not 0.0 <= value <= 1.0:
            raise ValueError("sharpness is from 0 to 1")
        for ei in self.edges(edges):
            self.field._edge_sharpness[ei] = float(value)

    def step_straight(self, edges, straight=True):
        field = self.field
        for ei in self.edges(edges):
            field._edge_straight[ei] = bool(straight)
            if straight:
                a, b = field._edges[ei]
                chord = field.vertices[b] - field.vertices[a]
                field.handles[2 * ei] = field.vertices[a] + chord / 3.0
                field.handles[2 * ei + 1] = field.vertices[a] + chord * 2.0 / 3.0
        cage_edit.set_control_points(field, field.vertices.copy(), field.handles.copy())

    def step_smooth(self, edges="all"):
        field = self.field
        if isinstance(field, SdfCageDeformField):
            raise ValueError("a deform cage has no smooth step")
        chosen = self.edges(edges)
        creases = [e for e, s in zip(field._edges, field._edge_sharpness) if s > 0.0]
        handles, types = cage_edit.smooth_handles(field.vertices, field._face_verts, field._edges, creases)
        for ei in chosen:
            field._edge_straight[ei] = False
            for hi in (2 * ei, 2 * ei + 1):
                field.handles[hi] = handles[hi]
                field._handle_types[hi] = types[hi]
        cage_edit.set_control_points(field, field.vertices.copy(), field.handles.copy())


def apply_steps(field, steps):
    """The cage field after `steps` (tuples `(name, *arguments)`) on `field`, which may be
    changed in place.

    Raises:
        ValueError: an unknown step, bad arguments, a selector that matches nothing, or a
            topology or budget refusal (`CageTopologyError`, `CageBudgetError`), each naming
            the step.
    """
    editor = _Editor(field)
    for number, step in enumerate(steps, 1):
        name = step[0] if isinstance(step, (tuple, list)) and step else None
        method = getattr(editor, f"step_{name}", None) if isinstance(name, str) else None
        if method is None:
            known = sorted(m[len("step_"):] for m in dir(_Editor) if m.startswith("step_"))
            raise ValueError(f"step {number}: unknown step {step!r}; steps are {', '.join(known)}")
        try:
            method(*step[1:])
        except ValueError as e:
            raise type(e)(f"step {number} ({name}): {e}") from e
        except TypeError as e:
            raise ValueError(f"step {number} ({name}): wrong arguments: {e}") from e
    return editor.field
