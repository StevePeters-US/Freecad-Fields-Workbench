# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Cage edits on a field in memory, shared by the cage tool and the scripting API.

Nothing here writes a document. A topology edit changes a copy of the field's topology and
returns what `tools.cage_rebuild.build_replacement_field` needs; a geometry edit returns or
writes the control points of the field itself.
"""
import numpy as np

from freecad.fields.core.sdf.sdf.cage_deform import SdfCageDeformField
from freecad.fields.core.sdf.sdf.cage_topology import CageTopology, HandleType

#: Below this a direction has no usable length.
_TINY = 1e-9


def topology_edge(field, ei):
    """(topology edge index, True when it runs the other way) of the field's edge `ei`,
    the index the handles use."""
    if ei >= len(field._edges):
        return ei, False
    a, b = field._edges[ei]
    ti = field.topology.edge_index(a, b)
    return ti, field.topology.edges[ti][0] != a


def topology_copy(field):
    """A copy of `field`'s topology, to change without touching the field's."""
    return CageTopology(*field.topology.net_arrays())


def inset(field, topo, fi, amount):
    """Inset face `fi` of `topo` (a copy of `field`'s). Returns (inner vertices, rebuild kwargs)."""
    ring = topo.face_vertex_lists()[fi]
    inner = topo.inset_face(fi, amount)
    # The current cage gets the same inset as the rest one (the topology's).
    current = field.vertices[ring]
    centre = current.mean(axis=0)
    overrides = {new: p + (centre - p) * amount for new, p in zip(inner, current)}
    return inner, {"vertex_overrides": overrides, "follow_new_edges": True}


def loop_cut_kwargs(field, splits, t):
    """Rebuild kwargs after `insert_edge_loop(edge, t)` returned `splits`."""
    # A dragged cage's loop goes on the drawn (current) edges, not on the rest ones.
    current = field.vertices
    overrides = {n: (1.0 - t) * current[a] + t * current[b] for a, b, n in splits}
    return {"vertex_overrides": overrides, "follow_new_edges": True,
            "splits": {n: (a, b) for a, b, n in splits}}


def merge_kwargs(field, old_of_new, group, into):
    """Rebuild kwargs after `merge_vertices(group, into=into)` returned `old_of_new`."""
    overrides, merged = None, None
    keep = min(group) if into is None else into
    if keep in old_of_new:
        merged = {old_of_new.index(keep): group}
        if into is None:
            overrides = {old_of_new.index(keep): field.vertices[group].mean(axis=0)}
    return {"vertex_map": old_of_new.__getitem__, "merged": merged,
            "vertex_overrides": overrides, "follow_new_edges": True}


def subdivide(field):
    """One Catmull-Clark step. Returns (new topology, rebuild kwargs); the caller has
    checked the face budget."""
    # subdivide_smooth takes sharpness in the topology's edge order, not the field's.
    topo = field.topology
    edge_sharp = getattr(field, "_edge_sharpness", None)
    if edge_sharp:
        by_pair = {frozenset(e): s for e, s in zip(field._edges, edge_sharp)}
        edge_sharp = [by_pair.get(frozenset(e), 0.0) for e in topo.edges]
    first_edge_point = len(topo.vertices) + len(topo.faces)
    splits = {first_edge_point + ei: e for ei, e in enumerate(topo.edges)}
    new_verts, new_handles, _edges, new_faces_flat, new_types, new_sharp = topo.subdivide_smooth(
        edge_sharpness=edge_sharp)

    n_faces = len(new_faces_flat) // 4
    new_topo = CageTopology(new_faces_flat, [4] * n_faces, new_verts)

    # field.topology lives in the REST frame, so new_verts are rest positions. The
    # current cage gets the same Catmull-Clark (same faces, current vertices; both
    # subdivisions index their new vertices identically), so rest-vs-current differs
    # only by what the user dragged and the solid does not move.
    cur_topo = CageTopology(
        [v for f in field._face_verts for v in f],
        [len(f) for f in field._face_verts], field.vertices)
    cur_verts, cur_handles = cur_topo.subdivide_smooth(edge_sharpness=edge_sharp)[:2]
    return new_topo, {
        "vertex_overrides": {i: np.asarray(p, dtype=np.float64) for i, p in enumerate(cur_verts)},
        "handles": cur_handles,
        "rest_handles": new_handles,
        "handle_types": new_types,
        "edge_sharpness": new_sharp,
        "splits": splits,
    }


def transform_control_points(field, snap, f):
    """`f` (rows -> rows) applied to the selected control points of `snap`, a dict of
    "vertices", "handles", "types", "straight" and "selection" (vertex i, or n_vertices + h
    for handle h; empty means every point). Returns (vertices, handles, align).

    The moved set is the selection plus each selected vertex's non-FREE handles, which ride
    with it as `move_vertex` carries them. A handle moved without its vertex turns LINKED
    into FREE and un-straightens its edge, and an ALIGNED one re-projects its vertex's
    handles (`align`). A straight edge's handles stay at its thirds. `field`'s handle types
    and straight flags are changed here; its points are not (`set_control_points`).
    """
    n = len(snap["vertices"])
    sel = snap["selection"] or tuple(range(n + len(snap["handles"])))
    sel_v = sorted(i for i in sel if i < n)
    own = {i - n for i in sel if i >= n}
    attached = {hi for vi in sel_v for hi in field._vert_handles.get(vi, ())}
    riding = {hi for hi in attached if field._handle_types[hi] != HandleType.FREE}
    loose = sorted(own - attached)
    moved_h = sorted(own | riding)

    verts = snap["vertices"].copy()
    handles = snap["handles"].copy()
    if sel_v:
        verts[sel_v] = f(verts[sel_v])
    if moved_h:
        handles[moved_h] = f(handles[moved_h])
    straight = getattr(field, "_edge_straight", None)
    for hi in loose:
        if field._handle_types[hi] == HandleType.LINKED:
            field._handle_types[hi] = HandleType.FREE
        if straight and straight[hi // 2]:
            straight[hi // 2] = False
    if straight:
        for ei, is_straight in enumerate(straight):
            if is_straight:
                va, vb = field._edges[ei]
                handles[2 * ei] = verts[va] + (verts[vb] - verts[va]) / 3.0
                handles[2 * ei + 1] = verts[va] + 2.0 * (verts[vb] - verts[va]) / 3.0
    align = sorted({field.handle_owner(hi) for hi in loose
                    if field._handle_types[hi] == HandleType.ALIGNED})
    return verts, handles, align


def set_control_points(field, verts, handles, align=()):
    """Bulk-write cage geometry into `field` and refresh its derived state. `align`:
    vertices whose ALIGNED handles re-project after the write."""
    field.vertices[:] = verts
    field.handles[:] = handles
    for vi in align:
        field.project_aligned_handles(vi)
    for hi in range(len(field.handles)):
        field._handle_offsets[hi] = field.handles[hi] - field.vertices[field.handle_owner(hi)]
    # Mirror what each field's own move_vertex does: SdfCageField rebuilds
    # its topology from the moved vertices, while the deform field's
    # topology lives in the rest frame and must not be rebuilt from the
    # deformed ones.
    if not isinstance(field, SdfCageDeformField):
        topo = getattr(field, "topology", None)
        if topo is not None and hasattr(topo, "rebuild_from_geometry"):
            topo.rebuild_from_geometry(field.vertices)
    field.recompute_face_aabbs()
    field.geometry_version = getattr(field, "geometry_version", 0) + 1


def _unit(v):
    length = float(np.linalg.norm(v))
    return v / length if length > _TINY else None


def face_normal(points):
    """Unit Newell normal of a face's corner points (k, 3); +Z when it has none."""
    n = np.cross(points, np.roll(points, -1, axis=0)).sum(axis=0)
    u = _unit(n)
    return u if u is not None else np.array([0.0, 0.0, 1.0])


def _smoothing_groups(faces, at_vertex, v, creases):
    """{neighbour vertex: unit normal of the faces reached from its edge without crossing a
    crease} for the edges at `v`. A crease edge gets the two normals beside it."""
    around = at_vertex[v]                         # [(neighbour before, neighbour after, normal)]
    parent = list(range(len(around)))

    def find(i):
        while parent[i] != i:
            i = parent[i]
        return i

    by_neighbour = {}
    for i, (before, after, _n) in enumerate(around):
        by_neighbour.setdefault(before, []).append(i)
        by_neighbour.setdefault(after, []).append(i)
    for u, sides in by_neighbour.items():
        if frozenset((u, v)) not in creases:
            for i in sides[1:]:
                parent[find(i)] = find(sides[0])
    sums = {}
    for i, (_b, _a, n) in enumerate(around):
        sums[find(i)] = sums.get(find(i), 0.0) + n
    return {u: [_unit(sums[find(i)]) for i in sides] for u, sides in by_neighbour.items()}


def smooth_handles(vertices, faces, edges, creases=()):
    """(handles (2E, 3), handle types) that make neighbouring patches flow into each other.

    Each handle leaves its vertex in the tangent plane of the faces around it, towards the
    edge's other end, at the length that makes a circular arc where both ends agree. An edge
    in `creases` (vertex pairs) splits the faces into two sides: its handles follow the line
    where the two tangent planes meet, so a rim stays crisp and round. A vertex on three or
    more creases is a corner and keeps straight handles.
    """
    vertices = np.asarray(vertices, dtype=np.float64)
    creases = {frozenset(e) for e in creases}
    at_vertex = {}
    for face in faces:
        normal = face_normal(vertices[list(face)])
        k = len(face)
        for i, v in enumerate(face):
            at_vertex.setdefault(v, []).append((face[i - 1], face[(i + 1) % k], normal))
    crease_count = {}
    for pair in creases:
        for v in pair:
            crease_count[v] = crease_count.get(v, 0) + 1
    groups = {v: _smoothing_groups(faces, at_vertex, v, creases) for v in at_vertex}

    handles = np.zeros((2 * len(edges), 3), dtype=np.float64)
    types = [int(HandleType.ALIGNED)] * (2 * len(edges))
    for ei, (a, b) in enumerate(edges):
        for end, (v, u) in enumerate(((a, b), (b, a))):
            chord = vertices[u] - vertices[v]
            length = float(np.linalg.norm(chord))
            direction = None
            if length > _TINY and crease_count.get(v, 0) < 3:
                normals = [n for n in groups[v].get(u, ()) if n is not None]
                if frozenset((a, b)) in creases and len(normals) == 2:
                    direction = _unit(np.cross(normals[0], normals[1]))
                    if direction is not None and np.dot(direction, chord) < 0.0:
                        direction = -direction
                if direction is None and normals:
                    direction = _unit(chord - np.dot(chord, normals[0]) * normals[0])
            hi = 2 * ei + end
            if crease_count.get(v, 0):
                types[hi] = int(HandleType.LINKED)
            if direction is None:
                handles[hi] = vertices[v] + chord / 3.0
                continue
            cos_a = max(0.0, min(1.0, float(np.dot(direction, chord)) / length))
            half = np.cos(np.arccos(cos_a) / 2.0)    # cos^2(a / 2) is the circular-arc handle
            handles[hi] = vertices[v] + direction * length / (3.0 * half * half)
    return handles, types
