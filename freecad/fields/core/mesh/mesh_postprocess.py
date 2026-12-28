# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/mesh/mesh_postprocess.py

Post-processing passes `FldMesher.mesh()` runs on the raw (flat_verts,
flat_idx) triangle arrays a mesher produced: `decimate_flat_tris` merges
coplanar adjacent triangles, `deduplicate_verts` collapses vertices shared
by adjacent triangles (the meshers themselves emit unique vertices per
triangle, with no sharing).
"""
import numpy as np


def _vertex_ids(tri_verts, valid_mask):
    """Integer id of every corner of the valid triangles, and the first position seen per id.

    Corners are rounded to 1e-5 so unshared copies of one vertex get the same id. Returns
    (vid, id_pos): `vid` is (n_tris, 3), -1 for an invalid triangle; `id_pos[id]` is the
    unrounded position of the first corner (in triangle, then corner order) with that id.
    """
    vid = np.full(valid_mask.shape + (3,), -1, dtype=np.int64)
    valid_verts = tri_verts[valid_mask].reshape(-1, 3)
    if len(valid_verts) == 0:
        return vid, valid_verts
    keys = (valid_verts / 1e-5).round().astype(np.int64)
    _, first, inverse = np.unique(keys, axis=0, return_index=True, return_inverse=True)
    vid[valid_mask] = inverse.reshape(-1, 3)
    return vid, valid_verts[first]


def _face_adjacency(vid, valid_mask):
    """Per-triangle neighbour lists: two triangles are neighbours when exactly two of the
    valid triangles' edges share the same pair of vertex ids. Neighbours are listed in the
    order the shared edges are first met going through the triangles in order."""
    n_tris = len(valid_mask)
    adj = [[] for _ in range(n_tris)]
    tris = np.nonzero(valid_mask)[0]
    if len(tris) == 0:
        return adj
    a = vid[tris]
    b = np.roll(a, -1, axis=1)
    lo, hi = np.minimum(a, b).ravel(), np.maximum(a, b).ravel()
    face = np.repeat(tris, 3)
    key = lo * (int(hi.max()) + 1) + hi
    # Stable sort: within one edge the faces stay in traversal order.
    order = np.argsort(key, kind="stable")
    skey = key[order]
    starts = np.nonzero(np.r_[True, skey[1:] != skey[:-1]])[0]
    counts = np.diff(np.r_[starts, len(skey)])
    pairs = starts[counts == 2]
    first_seen = order[pairs]                       # traversal position of each edge's first face
    for p in pairs[np.argsort(first_seen, kind="stable")]:
        f1, f2 = int(face[order[p]]), int(face[order[p + 1]])
        adj[f1].append(f2)
        adj[f2].append(f1)
    return adj


def _coplanar_groups(normals, valid_mask, adj, cos_tol):
    """Connected groups of triangles whose normals stay within `cos_tol` of the group's
    first triangle. `adj` is the per-triangle neighbour list; invalid triangles are skipped."""
    visited = np.zeros(len(adj), dtype=bool)
    groups = []
    for i in range(len(adj)):
        if visited[i] or not valid_mask[i]:
            continue

        group = []
        stack = [i]
        visited[i] = True
        n0 = normals[i]

        while stack:
            curr = stack.pop()
            group.append(curr)

            for neighbor in adj[curr]:
                if not visited[neighbor]:
                    # Planarity check
                    if np.dot(n0, normals[neighbor]) > cos_tol:
                        visited[neighbor] = True
                        stack.append(neighbor)
        groups.append(group)
    return groups


def _group_boundary_loops(group, vid):
    """The boundary of one coplanar group as loops of vertex ids (`_vertex_ids`), in each
    triangle's own winding. A boundary edge is one that appears once within the group."""
    def directed_edges(f_idx):
        k = vid[f_idx].tolist()
        return [(k[0], k[1]), (k[1], k[2]), (k[2], k[0])]

    edge_counts = {}
    for f_idx in group:
        for e in directed_edges(f_idx):
            canonical = tuple(sorted(e))
            edge_counts[canonical] = edge_counts.get(canonical, 0) + 1

    boundary_edges = [e for f_idx in group for e in directed_edges(f_idx)
                      if edge_counts[tuple(sorted(e))] == 1]

    edge_map = {e[0]: e[1] for e in boundary_edges}
    loops = []
    while edge_map:
        start_v = next(iter(edge_map))
        loop = [start_v]
        curr_v = edge_map.pop(start_v)
        while curr_v != start_v and curr_v in edge_map:
            loop.append(curr_v)
            next_v = edge_map.pop(curr_v)
            curr_v = next_v
        loops.append(loop)
    return loops


def _ear_clip(pts):
    """Ear-clipping triangulation of a flat (possibly concave) polygon given as a list of
    3-D points. Returns (i, j, k) index triples into `pts`, in its original order, each wound
    the same way round as `pts`."""
    n = len(pts)
    if n < 3:
        return []
    # Best-fit normal via Newell's method (robust for near-planar loops)
    normal = np.zeros(3)
    for i in range(n):
        p0, p1 = pts[i], pts[(i + 1) % n]
        normal += np.cross(p0, p1)
    norm_len = np.linalg.norm(normal)
    if norm_len < 1e-12:
        return []
    normal /= norm_len
    # Project to 2D on the dominant plane
    axis = np.argmax(np.abs(normal))
    u_axis, v_axis = ((1, 2), (2, 0), (0, 1))[axis]  # u x v = +axis
    pts2d = [(p[u_axis], p[v_axis]) for p in pts]
    order = list(range(n))
    flipped = normal[axis] < 0
    if flipped:
        pts2d = pts2d[::-1]
        order = order[::-1]

    tris = []

    def _emit(i, j, k):
        # Clipped counter-clockwise in the projection; a flipped loop goes back the other way
        a, b, c = order[i], order[j], order[k]
        tris.append((a, c, b) if flipped else (a, b, c))

    def cross2(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    def point_in_tri(p, a, b, c):
        d1 = cross2(a, b, p)
        d2 = cross2(b, c, p)
        d3 = cross2(c, a, p)
        has_neg = (d1 < 0) or (d2 < 0) or (d3 < 0)
        has_pos = (d1 > 0) or (d2 > 0) or (d3 > 0)
        return not (has_neg and has_pos)

    indices = list(range(n))
    guard = 0
    while len(indices) > 3 and guard < 10 * n:
        guard += 1
        ear_found = False
        for k in range(len(indices)):
            i_prev = indices[k - 1]
            i_curr = indices[k]
            i_next = indices[(k + 1) % len(indices)]
            a, b, c = pts2d[i_prev], pts2d[i_curr], pts2d[i_next]
            if cross2(a, b, c) <= 1e-12:
                continue  # reflex or degenerate, not an ear
            if any(
                point_in_tri(pts2d[idx], a, b, c)
                for idx in indices
                if idx not in (i_prev, i_curr, i_next)
            ):
                continue
            _emit(i_prev, i_curr, i_next)
            del indices[k]
            ear_found = True
            break
        if not ear_found:
            break  # degenerate polygon, stop clipping what's left
    if len(indices) == 3:
        _emit(indices[0], indices[1], indices[2])
    return tris


def decimate_flat_tris(verts, indices, angle_tol=5.0):
    """
    Merges coplanar adjacent triangles to reduce triangle count.

    verts: (N*3, 3) float32 - flat vertex array
    indices: (N*4,) int32 - flat index array with -1 sentinels
    angle_tol: float - maximum angle in degrees between triangle normals to be considered coplanar

    Returns: (new_verts, new_indices) in the same format.
    """
    if len(indices) == 0:
        return verts, indices

    n_tris = len(indices) // 4
    tri_verts = verts.reshape(n_tris, 3, 3).astype(np.float64)

    # 1. Face normals
    raw_normals = np.cross(tri_verts[:, 1] - tri_verts[:, 0], tri_verts[:, 2] - tri_verts[:, 0])
    norms = np.linalg.norm(raw_normals, axis=1)
    valid_mask = norms > 1e-12
    normals = np.zeros_like(raw_normals)
    normals[valid_mask] = raw_normals[valid_mask] / norms[valid_mask][:, None]

    # 2. Face adjacency. Vertices are not shared, so edges are keyed by rounded position
    # (vertex ids); hash_to_pos keeps the first position seen per id, for boundary
    # reconstruction.
    vid, hash_to_pos = _vertex_ids(tri_verts, valid_mask)
    adj = _face_adjacency(vid, valid_mask)

    # 3. Group coplanar adjacent triangles, then 4. re-triangulate each group's boundary
    final_verts = []
    final_idx = []
    curr_v_count = 0
    for group in _coplanar_groups(normals, valid_mask, adj, np.cos(np.radians(angle_tol))):
        loops = [lp for lp in _group_boundary_loops(group, vid) if len(lp) >= 3]
        if len(group) == 1 or len(loops) != 1:
            # One triangle, or a face with a hole (two or more loops): ear-clipping each
            # loop alone would cap the hole, so keep the original triangles.
            for f in group:
                final_verts.append(tri_verts[f])
                final_idx.extend([curr_v_count, curr_v_count+1, curr_v_count+2, -1])
                curr_v_count += 3
            continue

        for loop in loops:
            # Drop collinear vertices
            simple = []
            for i in range(len(loop)):
                p0 = hash_to_pos[loop[i-1]]
                p1 = hash_to_pos[loop[i]]
                p2 = hash_to_pos[loop[(i+1) % len(loop)]]

                v1 = p1 - p0
                v2 = p2 - p1
                v1_n = np.linalg.norm(v1)
                v2_n = np.linalg.norm(v2)

                if v1_n > 1e-8 and v2_n > 1e-8:
                    cos_a = np.dot(v1, v2) / (v1_n * v2_n)
                    if cos_a > 1.0 - 1e-6:  # Collinear
                        continue
                simple.append(loop[i])
            if len(simple) < 3:
                continue
            pts = [hash_to_pos[k] for k in simple]
            for a, b, c in _ear_clip(pts):
                final_verts.append([pts[a], pts[b], pts[c]])
                final_idx.extend([curr_v_count, curr_v_count+1, curr_v_count+2, -1])
                curr_v_count += 3

    if not final_verts:
        return np.zeros((0, 3), dtype=np.float32), np.zeros(0, dtype=np.int32)

    return np.array(final_verts).reshape(-1, 3).astype(np.float32), np.array(final_idx, dtype=np.int32)


def deduplicate_verts(flat_verts, flat_idx, tol=1e-5):
    """
    Deduplicates vertices and updates the index buffer.

    flat_verts: (N, 3) float32
    flat_idx: (M,) int32 with -1 sentinels
    tol: float - rounding tolerance for vertex matching

    Returns: (unique_verts, new_idx)
    """
    if len(flat_verts) == 0:
        return flat_verts, flat_idx

    # 1. Round vertices to tolerance
    rounded = np.round(flat_verts / tol) * tol

    # 2. Find unique vertices
    # np.unique returns unique rows and indices to reconstruct the original array
    unique_verts, inverse = np.unique(rounded, axis=0, return_inverse=True)

    # 3. Remap index buffer
    # flat_idx contains indices into flat_verts. We need to remap them using 'inverse'.
    # -1 sentinels must remain unchanged.

    # Create a mapping for all indices in flat_verts
    # inverse[i] is the index in unique_verts corresponding to flat_verts[i]

    # Work on a copy of flat_idx
    new_idx = flat_idx.copy()

    # Mask for non-sentinel indices
    mask = new_idx != -1

    # Replace mesh indices with their unique vertex counterparts
    # Since flat_verts were emitted 3-per-triangle, flat_idx [0, 1, 2, -1, 3, 4, 5, -1]
    # maps exactly to inverse indices [inverse[0], inverse[1], inverse[2], -1, ...]

    # If the meshers emitted Shared Index buffers this would be different,
    # but currently they emit unique vertices per triangle.
    # The valid indices in flat_idx are always 0..len(flat_verts)-1 in order.
    # Wait, SN and DC might actually use indices differently?
    # No, look at mesh_build in MC/SN/DC:
    # MC: tri_idx = np.stack([base, base+1, base+2], axis=1) -> flat_idx
    # SN: flat_verts = cell_verts[all_tris.ravel()] ... tri_idx = np.stack([base, base+1, base+2], axis=1)
    # DC: (in the portion not seen, but likely similar)

    # So new_idx[mask] are currently 0, 1, 2, 3, 4, 5...
    # We replace them with inverse[new_idx[mask]]
    new_idx[mask] = inverse[new_idx[mask]]

    return unique_verts.astype(np.float32), new_idx.astype(np.int32)
