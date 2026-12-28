# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Pure cage rebuild: a new topology and the old field in, the replacement field and its property arrays out."""
import numpy as np

from freecad.fields.core.sdf.sdf.cage import SdfCageField, rebuild_handles_and_types, remap_handle_displacements
from freecad.fields.core.sdf.sdf.cage_deform import SdfCageDeformField


def _old_edges_of(field, new_topo, v_map_fn, splits, merged):
    """For each edge of `new_topo`, the indices of the old edges it comes from, by vertex
    pair; empty for a brand-new edge.

    A half of a split edge (`splits`: {new vertex: (old a, old b)}) comes from that edge,
    an edge of a merged vertex (`merged`: {new vertex: old vertices}) from the edges of
    any of them, and a rejoined edge from the two halves through the dropped vertex.
    """
    old = {frozenset(e): i for i, e in enumerate(field._edges)}
    kept = set()
    for v in range(len(new_topo.vertices)):
        if v not in splits:
            kept.update(merged.get(v, (v_map_fn(v),)))
    dropped = set(range(len(field.vertices))) - kept

    sources = []
    for vi, vj in new_topo.edges:
        ends_i = merged.get(vi, (v_map_fn(vi),))
        ends_j = merged.get(vj, (v_map_fn(vj),))
        found = [old[k] for k in (frozenset((a, b)) for a in ends_i for b in ends_j)
                 if k in old]
        for split, other in ((vi, ends_j), (vj, ends_i)):
            if split in splits and set(other) & set(splits[split]):
                found = [old[frozenset(splits[split])]]
        if not found:
            a, b = ends_i[0], ends_j[0]
            for m in dropped:
                halves = frozenset((a, m)), frozenset((m, b))
                if a != b and all(h in old for h in halves):
                    found = [old[h] for h in halves]
                    break
        sources.append(found)
    return sources


def _carried_straight(field, sources, verts, handles, check, unknown):
    """The new straight flags: an edge is straight when every old edge it comes from was.
    `check` also asks the given handles to be at the thirds; `unknown(at_thirds)` is the
    flag of a brand-new edge."""
    old = getattr(field, "_edge_straight", None) or []
    flags = []
    for (ei, (va, vb)), found in zip(enumerate(sources[0]), sources[1]):
        chord = verts[vb] - verts[va]
        at_thirds = (np.allclose(handles[2 * ei], verts[va] + chord / 3.0)
                     and np.allclose(handles[2 * ei + 1], verts[va] + chord * 2.0 / 3.0))
        if found:
            flag = all(i < len(old) and old[i] for i in found) and (at_thirds or not check)
        else:
            flag = unknown(at_thirds)
        flags.append(bool(flag))
    return flags


def build_replacement_field(field, new_topo, vertex_map=None, new_source=None,
                            vertex_overrides=None, handles=None, handle_types=None,
                            edge_sharpness=None, rest_handles=None, follow_new_edges=False,
                            splits=None, merged=None):
    """Return new_field for the topology `new_topo`.

    `follow_new_edges` (deform cages): a new edge's handles follow its two ends' drags
    instead of staying at rest, as an edit inside the surface needs (loop cut, inset,
    merge, dissolve). `splits` and `merged` say where new vertices come from (see
    `_old_edges_of`), so each edge keeps its straight flag and sharpness.
    `edge_sharpness`, when given, is already in `new_topo`'s edge order."""
    v_map_fn = vertex_map if callable(vertex_map) else (lambda v: vertex_map.get(v, v) if isinstance(vertex_map, dict) else v)

    new_faces = new_topo.face_vertex_lists()
    face_verts_flat, face_sizes, _ = new_topo.net_arrays()
    sources = _old_edges_of(field, new_topo, v_map_fn, splits or {}, merged or {})
    edges_and_sources = (new_topo.edges, sources)
    if edge_sharpness is None:
        old_sharp = getattr(field, "_edge_sharpness", None) or []
        edge_sharpness = [max((old_sharp[i] for i in found if i < len(old_sharp)), default=0.0)
                          for found in sources]

    if isinstance(field, SdfCageDeformField):
        rest_verts = np.array([v.pos for v in new_topo.vertices], dtype=np.float64)
        if handles is not None:
            curr_handles = np.array(handles, dtype=np.float64)
            rest_handles_arr = (
                np.array(rest_handles, dtype=np.float64)
                if rest_handles is not None
                else curr_handles.copy()
            )
            new_types = list(handle_types) if handle_types is not None else [1] * len(curr_handles)
            disp_h = curr_handles - rest_handles_arr
        else:
            class _RestProxy:
                pass
            rest_proxy = _RestProxy()
            rest_proxy.vertices = field.rest_vertices
            rest_proxy.handles = field.rest_handles
            rest_proxy._edges = field._edges
            rest_proxy._handle_types = field._handle_types
            rest_handles, new_types = rebuild_handles_and_types(rest_proxy, new_topo, v_map_fn)

            # Preserve handle displacements frame-consistently. new_topo lives in
            # the REST frame while field.handles live in the CURRENT (deformed)
            # frame; rebuilding absolute curr_handles by mixing the two (the
            # patch-cage path) leaks the vertex displacement into every handle and
            # blows the cage into spikes on the second extrude. Carry the
            # frame-independent handle displacement instead. (Handle types are
            # frame-independent, so take them from the rest rebuild above.)
            old_handle_disp = field.displacements[len(field.vertices):]
            disp_h = remap_handle_displacements(
                field._edges, old_handle_disp, new_topo.edges, v_map_fn)

        curr_verts = rest_verts.copy()
        for vi_new in range(len(new_topo.vertices)):
            if vertex_overrides and vi_new in vertex_overrides:
                curr_verts[vi_new] = vertex_overrides[vi_new]
                continue
            old_v = v_map_fn(vi_new)
            if old_v < len(field.vertices):
                curr_verts[vi_new] = field.vertices[old_v]

        disp_v = curr_verts - rest_verts
        if handles is None:
            if follow_new_edges:
                # At the thirds of the current chord when at the thirds of the rest one.
                old_edges = {frozenset(e) for e in field._edges}
                for ne, (vi, vj) in enumerate(new_topo.edges):
                    if frozenset((v_map_fn(vi), v_map_fn(vj))) not in old_edges:
                        disp_h[2 * ne] = disp_v[vi] + (disp_v[vj] - disp_v[vi]) / 3.0
                        disp_h[2 * ne + 1] = disp_v[vi] + (disp_v[vj] - disp_v[vi]) * 2.0 / 3.0
            curr_handles = rest_handles + disp_h
        displacements = np.vstack([disp_v, disp_h])

        new_field = SdfCageDeformField(
            source=(new_source if new_source is not None else field.source),
            vertices=curr_verts,
            handles=curr_handles,
            face_verts=new_faces,  # list-of-lists: SdfCageDeformField has no face_sizes param
            edges=new_topo.edges,
            handle_types=new_types,
            edge_straight=_carried_straight(
                field, edges_and_sources, rest_verts, rest_handles_arr if handles is not None
                else rest_handles, check=handles is not None, unknown=lambda _: False),
            edge_sharpness=edge_sharpness,
            rest_vertices=rest_verts,
            rest_handles=rest_handles,
            displacements=displacements,
            placement=field.placement,
        )
        new_field.sign_mode = getattr(field, "sign_mode", "closest")
    else:
        new_verts = np.array([v.pos for v in new_topo.vertices], dtype=np.float64)
        if handles is not None:
            new_handles = np.array(handles, dtype=np.float64)
            new_types = list(handle_types) if handle_types is not None else [1] * len(new_handles)
        else:
            new_handles, new_types = rebuild_handles_and_types(field, new_topo, v_map_fn)
        new_field = SdfCageField(
            vertices=new_verts,
            handles=new_handles,
            face_verts=face_verts_flat,
            face_sizes=face_sizes,
            edges=new_topo.edges,
            placement=field.placement,
            handle_types=new_types,
            edge_straight=_carried_straight(
                field, edges_and_sources, new_verts, new_handles,
                check=handles is not None, unknown=lambda at_thirds: at_thirds),
            edge_sharpness=edge_sharpness,
        )
        new_field.sign_mode = getattr(field, "sign_mode", "closest")

    return new_field
