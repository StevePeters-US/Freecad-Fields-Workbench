# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Half-edge cage topology: vertices, faces, edge loops, subdivision.

Split out of cage.py unchanged. Nothing here knows what an SDF is —
this layer is pure connectivity plus the canonical box and octahedron nets.
"""
import math
import numpy as np

# Re-exported so `from ...cage_topology import MAX_CAGE_FACES` keeps working.
# The definition lives in cage_limits.py -- one budget, one home.
from freecad.fields.core.sdf.sdf.cage_limits import (  # noqa: F401
    MAX_CAGE_FACES, CageBudgetError, CageTopologyError,
    MAX_BAKE_RESOLUTION, MAX_BAKE_MEMORY_MB, check_bake_budget,
)

class HandleType(int):
    FREE    = 0  # absolute position, no constraints
    LINKED  = 1  # moves with its vertex; offset from vertex is preserved
    ALIGNED = 2  # direction locked to edge tangent at vertex; only magnitude editable

# ── Box cage topology ─────────────────────────────────────────────────────────
# Canonical vertex ordering:
#   0=(-x,-y,-z)  1=(+x,-y,-z)  2=(+x,+y,-z)  3=(-x,+y,-z)
#   4=(-x,-y,+z)  5=(+x,-y,+z)  6=(+x,+y,+z)  7=(-x,+y,+z)

_BOX_EDGES = [
    (0,1),(1,2),(2,3),(3,0),   # bottom ring   (edges 0–3)
    (4,5),(5,6),(6,7),(7,4),   # top ring      (edges 4–7)
    (0,4),(1,5),(2,6),(3,7),   # verticals     (edges 8–11)
]

# Each face: [v0,v1,v2,v3] CCW from outside.
# Coons: s goes v0→v1, t goes v0→v3.
_BOX_FACES = [
    [0, 3, 2, 1],  # bottom  (z−)
    [4, 5, 6, 7],  # top     (z+)
    [0, 1, 5, 4],  # front   (y−)
    [2, 3, 7, 6],  # back    (y+)
    [0, 4, 7, 3],  # left    (x−)
    [1, 2, 6, 5],  # right   (x+)
]

_BOX_EDGE_LOOKUP = {frozenset(e): i for i, e in enumerate(_BOX_EDGES)}

# ── Octahedron cage topology ─────────────────────────────────────────────────
# Vertices: 0=(+x,0,0) 1=(-x,0,0) 2=(0,+y,0) 3=(0,-y,0) 4=(0,0,+z) 5=(0,0,-z)

_OCT_EDGES = [
    (0, 2),   # 0: +x → +y   (equatorial)
    (2, 1),   # 1: +y → -x
    (1, 3),   # 2: -x → -y
    (3, 0),   # 3: -y → +x
    (0, 4),   # 4: +x → +z   (upper)
    (2, 4),   # 5: +y → +z
    (1, 4),   # 6: -x → +z
    (3, 4),   # 7: -y → +z
    (0, 5),   # 8: +x → -z   (lower)
    (2, 5),   # 9: +y → -z
    (1, 5),   # 10: -x → -z
    (3, 5),   # 11: -y → -z
]

# Each face [v0,v1,v2] CCW so (v1-v0)×(v2-v0) points outward.
_OCT_FACES = [
    [4, 0, 2],  # F0: +z,+x,+y  normal (+,+,+)
    [4, 2, 1],  # F1: +z,+y,-x  normal (-,+,+)
    [4, 1, 3],  # F2: +z,-x,-y  normal (-,-,+)
    [4, 3, 0],  # F3: +z,-y,+x  normal (+,-,+)
    [5, 2, 0],  # F4: -z,+y,+x  normal (+,+,-)
    [5, 1, 2],  # F5: -z,-x,+y  normal (-,+,-)
    [5, 3, 1],  # F6: -z,-y,-x  normal (-,-,-)
    [5, 0, 3],  # F7: -z,+x,-y  normal (+,-,-)
]

_OCT_EDGE_LOOKUP = {frozenset(e): i for i, e in enumerate(_OCT_EDGES)}


class Vertex:
    def __init__(self, idx, pos):
        self.idx = idx
        self.pos = pos
        self.half_edge = None

class Face:
    def __init__(self, idx):
        self.idx = idx
        self.half_edge = None

class HalfEdge:
    def __init__(self):
        self.vertex = None  # Target vertex
        self.face = None
        self.next = None
        self.prev = None
        self.twin = None
        self.edge_idx = None

class CageTopology:
    def __init__(self, face_verts_flat, face_sizes, vertices_np):
        self.vertices = [Vertex(i, coords.copy()) for i, coords in enumerate(vertices_np)]
        
        faces_list = []
        offset = 0
        for sz in face_sizes:
            faces_list.append(face_verts_flat[offset:offset+sz])
            offset += sz
            
        self.faces = [Face(i) for i in range(len(faces_list))]
        self.half_edges = []
        
        edge_map = {}
        
        for fi, f_verts in enumerate(faces_list):
            face = self.faces[fi]
            face_he = []
            n = len(f_verts)
            for i in range(n):
                u = f_verts[i]
                v = f_verts[(i + 1) % n]
                
                he = HalfEdge()
                he.vertex = self.vertices[v]
                he.face = face
                
                self.vertices[u].half_edge = he
                face_he.append(he)
                edge_map[(u, v)] = he
                self.half_edges.append(he)
                
            face.half_edge = face_he[0]
            
            for i in range(n):
                face_he[i].next = face_he[(i + 1) % n]
                face_he[i].prev = face_he[(i - 1) % n]
                
        undirected_edges = []
        edge_to_idx = {}
        for he in self.half_edges:
            v = he.vertex.idx
            u = he.prev.vertex.idx
            
            twin = edge_map.get((v, u))
            if twin:
                he.twin = twin
                twin.twin = he
                
            edge_key = frozenset([u, v])
            if edge_key not in edge_to_idx:
                edge_idx = len(undirected_edges)
                undirected_edges.append((u, v))
                edge_to_idx[edge_key] = edge_idx
            he.edge_idx = edge_to_idx[edge_key]
            
        self.edges = undirected_edges

    def face_vertex_lists(self):
        """Return per-face vertex index lists [[v0, v1, ...], ...]."""
        faces_list = []
        for f in self.faces:
            he_start = f.half_edge
            he = he_start
            f_verts = []
            while True:
                f_verts.append(he.prev.vertex.idx)
                he = he.next
                if he == he_start:
                    break
            faces_list.append(f_verts)
        return faces_list

    def net_arrays(self):
        """Extract (face_verts_flat, face_sizes, vertices_np) to duplicate or construct a new CageTopology."""
        faces_list = self.face_vertex_lists()
        face_verts_flat = [v for f in faces_list for v in f]
        face_sizes = [len(f) for f in faces_list]
        vertices_np = np.array([v.pos for v in self.vertices], dtype=np.float64)
        return face_verts_flat, face_sizes, vertices_np

    def rebuild_from_geometry(self, vertices_np):
        for i, coords in enumerate(vertices_np):
            if i < len(self.vertices):
                self.vertices[i].pos = coords.copy()

    def extrude_face(self, face_idx, distance):
        """Extrude the face at face_idx by distance along its normal."""
        # 1. Get current face lists
        faces_list = self.face_vertex_lists()
            
        # 2. Get face to extrude
        target_face_verts = faces_list[face_idx]
        n = len(target_face_verts)
        
        # Compute normal
        v0 = self.vertices[target_face_verts[0]].pos
        v1 = self.vertices[target_face_verts[1]].pos
        v2 = self.vertices[target_face_verts[2]].pos
        normal = np.cross(v1 - v0, v2 - v0)
        norm_len = np.linalg.norm(normal)
        if norm_len > 1e-8:
            normal /= norm_len
        else:
            normal = np.array([0.0, 0.0, 1.0])
            
        # 3. Create new vertices
        new_vert_indices = []
        for vi in target_face_verts:
            new_pos = self.vertices[vi].pos + normal * distance
            new_idx = len(self.vertices)
            new_vert_indices.append(new_idx)
            self.vertices.append(Vertex(new_idx, new_pos))
            
        # 4. Create new faces
        # The target face is replaced by the top face (new vertices)
        faces_list[face_idx] = new_vert_indices
        
        # Create side faces
        for i in range(n):
            v0 = target_face_verts[i]
            v1 = target_face_verts[(i + 1) % n]
            v1_new = new_vert_indices[(i + 1) % n]
            v0_new = new_vert_indices[i]
            
            # CCW side face: v0 -> v1 -> v1_new -> v0_new
            faces_list.append([v0, v1, v1_new, v0_new])
            
        # 5. Rebuild connectivity
        face_verts_flat = [v for face in faces_list for v in face]
        face_sizes = [len(face) for face in faces_list]
        vertices_np = np.array([v.pos for v in self.vertices], dtype=np.float64)
        
        self.__init__(face_verts_flat, face_sizes, vertices_np)

    def edge_index(self, va, vb):
        """Index of the edge joining vertices va and vb, or None."""
        key = frozenset((va, vb))
        for ei, e in enumerate(self.edges):
            if frozenset(e) == key:
                return ei
        return None

    def edge_ring(self, edge_idx):
        """The edges a loop cut through edge_idx splits, walking across quads.

        Returns (ring, quads, blocked): `ring` maps frozenset(edge) to (a, b), every
        edge oriented like self.edges[edge_idx] (a is the t = 0 end); `quads` are the
        crossed face indices; `blocked` is True when the walk ran into a non-quad face.
        """
        if not 0 <= edge_idx < len(self.edges):
            raise CageTopologyError(
                f"Edge loop refused: edge {edge_idx} has no half-edge")
        faces = self.face_vertex_lists()
        faces_of = {}
        for fi, f in enumerate(faces):
            for i in range(len(f)):
                faces_of.setdefault(frozenset((f[i], f[(i + 1) % len(f)])), []).append(fi)

        start = self.edges[edge_idx]
        ring = {frozenset(start): start}
        queue = [start]
        quads = []
        blocked = False
        while queue:
            a, b = queue.pop(0)
            for fi in faces_of[frozenset((a, b))]:
                if fi in quads:
                    continue
                f = faces[fi]
                if len(f) != 4:
                    blocked = True
                    continue
                quads.append(fi)
                i = next(k for k in range(4) if {f[k], f[(k + 1) % 4]} == {a, b})
                c, d = f[(i + 2) % 4], f[(i + 3) % 4]
                opposite = (d, c) if f[i] == a else (c, d)
                if frozenset(opposite) not in ring:
                    ring[frozenset(opposite)] = opposite
                    queue.append(opposite)
        return ring, quads, blocked

    def edge_loop(self, edge_idx):
        """Return the edge indices of the edge ring through edge_idx."""
        ring = self.edge_ring(edge_idx)[0]
        return [self.edge_index(a, b) for a, b in ring.values()]

    def insert_edge_loop(self, edge_idx, t):
        """Insert an edge loop across edge_idx at parameter t [0..1], from
        edges[edge_idx][0] to [1].

        Returns [(a, b, new_vertex)] for every split edge, a the t = 0 end.
        """
        faces_list = self.face_vertex_lists()
        try:
            ring, quads, blocked = self.edge_ring(edge_idx)
        except CageTopologyError as e:
            raise CageTopologyError(f"Insert edge loop refused: edge {edge_idx} has no half-edge") from e
        if blocked:
            raise CageTopologyError(
                "Insert edge loop refused: the loop runs into a face that is not a quad. "
                "Pick an edge between two quads")
        for fi in quads:
            f = faces_list[fi]
            if sum(frozenset((f[i], f[(i + 1) % 4])) in ring for i in range(4)) != 2:
                raise CageTopologyError(
                    "Insert edge loop refused: the loop crosses itself. Pick another edge")

        split = {}  # frozenset(edge) -> new vertex index
        splits = []
        for key, (a, b) in ring.items():
            pos = (1.0 - t) * self.vertices[a].pos + t * self.vertices[b].pos
            new_idx = len(self.vertices)
            self.vertices.append(Vertex(new_idx, pos))
            split[key] = new_idx
            splits.append((a, b, new_idx))

        new_faces = []
        for fi in quads:
            f = faces_list[fi]
            i = next(k for k in range(2) if frozenset((f[k], f[k + 1])) in split)
            v0, v1, v2, v3 = (f[(i + k) % 4] for k in range(4))
            va = split[frozenset((v0, v1))]
            vb = split[frozenset((v3, v2))]
            new_faces.append([v0, va, vb, v3])
            new_faces.append([va, v1, v2, vb])

        final_faces = [f for fi, f in enumerate(faces_list) if fi not in quads]
        final_faces.extend(new_faces)
        self._reset_faces(final_faces, [v.pos for v in self.vertices])
        return splits

    def inset_face(self, face_idx, amount):
        """Put a smaller copy of face face_idx inside it, joined by one quad per side.

        Each new vertex is the old one moved toward the face's centre by `amount`
        (0..1). Returns the new vertex indices, in the old face's order.
        """
        if not 0.0 < amount < 1.0:
            raise CageTopologyError("Inset Face refused: the amount must be between 0 and 1")
        faces_list = self.face_vertex_lists()
        ring = faces_list[face_idx]
        n = len(ring)
        centre = np.mean([self.vertices[v].pos for v in ring], axis=0)
        first = len(self.vertices)
        inner = list(range(first, first + n))
        positions = [v.pos for v in self.vertices]
        positions += [self.vertices[v].pos + (centre - self.vertices[v].pos) * amount for v in ring]
        faces_list[face_idx] = inner
        for i in range(n):
            j = (i + 1) % n
            faces_list.append([ring[i], ring[j], inner[j], inner[i]])
        self._reset_faces(faces_list, positions)
        return inner

    def merge_vertices(self, indices, into=None):
        """Merge the vertices `indices` into one. It sits at their centre, or, with
        `into` (one of them), at that vertex.

        Faces left with under 3 corners go, and vertices left in no face go too.
        Refused, changing nothing, when under 4 faces would remain, a face would
        touch itself, or an edge would have more than two faces.
        Returns old_of_new: the old index of every vertex that stays.
        """
        group = sorted(set(indices))
        if len(group) < 2:
            raise CageTopologyError("Merge refused: it needs two or more vertices")
        keep = group[0] if into is None else into
        faces = []
        for f in self.face_vertex_lists():
            out = []
            for v in f:
                v = keep if v in group else v
                if not out or out[-1] != v:
                    out.append(v)
            if len(out) > 1 and out[0] == out[-1]:
                out.pop()
            if len(out) < 3:
                continue
            if len(set(out)) != len(out):
                raise CageTopologyError(
                    "Merge refused: a face would touch itself. Merge neighboring vertices")
            faces.append(out)
        if len(faces) < 4:
            raise CageTopologyError(
                "Merge refused: fewer than 4 faces would remain. Select fewer vertices")
        self._check_manifold(faces, "Merge")

        positions = [v.pos for v in self.vertices]
        if into is None:
            positions[keep] = np.mean([self.vertices[v].pos for v in group], axis=0)
        return self._drop_unused(faces, positions)

    def weld_vertices(self, v_from, v_to):
        """Merge v_from into v_to, which stays where it is."""
        return self.merge_vertices([v_from, v_to], into=v_to)

    def dissolve_edge_loop(self, edge_idx):
        """Remove the loop of edges through edge_idx, end to end: the undo of a loop cut.

        At each 4-valent vertex the loop goes on to the opposite edge; the two faces
        across every loop edge become one, and the loop's vertices are dropped.
        Refused, changing nothing, unless the loop is closed or ends on open
        boundaries, every joined face is a quad and a closed cage keeps 6 faces.
        Returns old_of_new: the old index of every vertex that stays.
        """
        if not 0 <= edge_idx < len(self.edges):
            raise CageTopologyError(f"Dissolve Edge Loop refused: there is no edge {edge_idx}")
        faces = self.face_vertex_lists()
        directed = {}  # (u, v) -> face index
        for fi, f in enumerate(faces):
            for i in range(len(f)):
                directed[(f[i], f[(i + 1) % len(f)])] = fi
        neighbours = {}
        boundary = set()
        for u, v in directed:
            neighbours.setdefault(u, set()).add(v)
            neighbours.setdefault(v, set()).add(u)
            if (v, u) not in directed:
                boundary.update((u, v))

        def after(u, v):
            """The vertex straight ahead of u -> v at v, or None at a boundary."""
            if v in boundary:
                return None
            not_a_loop = CageTopologyError(
                "Dissolve Edge Loop refused: this edge is not on a closed loop. "
                "Point at an edge of an inserted loop")
            if len(neighbours[v]) != 4:
                raise not_a_loop
            # u -> v -> w in one face; the face across v -> w goes on to the straight edge.
            def next_in(face, a):
                return face[(face.index(a) + 1) % len(face)]
            w = next_in(faces[directed[(u, v)]], v)
            return next_in(faces[directed[(w, v)]], v)

        start = self.edges[edge_idx]
        loop = [start]
        closed = False
        u, v = start
        if (u, v) not in directed or (v, u) not in directed:
            raise CageTopologyError(
                "Dissolve Edge Loop refused: a boundary edge can't be dissolved")
        while True:
            w = after(u, v)
            if w is None:
                break
            u, v = v, w
            if frozenset((u, v)) == frozenset(start):
                closed = True
                break
            if len(loop) > len(self.edges):
                raise CageTopologyError("Dissolve Edge Loop refused: the loop crosses itself")
            loop.append((u, v))
        if not closed:
            u, v = start[1], start[0]
            while True:
                w = after(u, v)
                if w is None:
                    break
                u, v = v, w
                loop.append((u, v))

        gone = {x for e in loop for x in e}
        used = set()
        joined = []
        for a, b in loop:
            if (a, b) not in directed or (b, a) not in directed:
                raise CageTopologyError(
                    "Dissolve Edge Loop refused: a boundary edge can't be dissolved")
            pair = (directed[(a, b)], directed[(b, a)])
            if used.intersection(pair) or any(len(faces[fi]) != 4 for fi in pair):
                raise CageTopologyError(
                    "Dissolve Edge Loop refused: the joined faces would not be quads")
            used.update(pair)
            one, two = faces[pair[0]], faces[pair[1]]
            i, j = one.index(a), two.index(b)
            face = [two[(j + 2) % 4], two[(j + 3) % 4], one[(i + 2) % 4], one[(i + 3) % 4]]
            if len(set(face)) != 4 or gone.intersection(face):
                raise CageTopologyError(
                    "Dissolve Edge Loop refused: the joined faces would not be quads")
            joined.append(face)
        rest = [f for fi, f in enumerate(faces) if fi not in used]
        if any(gone.intersection(f) for f in rest):
            raise CageTopologyError(
                "Dissolve Edge Loop refused: the loop's vertices are used by other faces")
        final = rest + joined
        if not boundary and len(final) < 6:
            raise CageTopologyError(
                "Dissolve Edge Loop refused: fewer than 6 faces would remain")
        self._check_manifold(final, "Dissolve Edge Loop")
        return self._drop_unused(final, [v.pos for v in self.vertices])

    @staticmethod
    def _check_manifold(faces, operation):
        """Refuse `faces` when an edge has over two faces, or two run it the same way."""
        seen = set()
        for f in faces:
            for i in range(len(f)):
                edge = (f[i], f[(i + 1) % len(f)])
                if edge in seen:
                    raise CageTopologyError(
                        f"{operation} refused: an edge would have more than two faces")
                seen.add(edge)

    def _drop_unused(self, faces, positions):
        """Rebuild from `faces` without the vertices none of them uses; returns old_of_new."""
        old_of_new = sorted({v for f in faces for v in f})
        new_of_old = {old: new for new, old in enumerate(old_of_new)}
        self._reset_faces([[new_of_old[v] for v in f] for f in faces],
                          [positions[v] for v in old_of_new])
        return old_of_new

    def _reset_faces(self, faces, positions):
        """Rebuild the half-edge mesh from face vertex lists and vertex positions."""
        self.__init__([v for f in faces for v in f], [len(f) for f in faces],
                      np.array(positions, dtype=np.float64))

    def subdivide_smooth(self, edge_sharpness=None):
        """Catmull-Clark subdivision on the control cage.
        Returns: (vertices, handles, edges, face_verts, handle_types, new_sharpness)
        """
        # 1. Face points
        face_pts = []
        for fi, f in enumerate(self.faces):
            he_start = f.half_edge
            he = he_start
            pts = []
            while True:
                pts.append(he.prev.vertex.pos)
                he = he.next
                if he == he_start:
                    break
            face_pts.append(np.mean(pts, axis=0))

        # 2. Edge points
        edge_pts = []
        for ei, (vi, vj) in enumerate(self.edges):
            he_found = None
            for he in self.half_edges:
                if he.edge_idx == ei:
                    he_found = he
                    break
            pos_i = self.vertices[vi].pos
            pos_j = self.vertices[vj].pos
            mid_pt = (pos_i + pos_j) / 2.0
            if he_found and he_found.twin is not None:
                f1 = he_found.face.idx
                f2 = he_found.twin.face.idx
                smooth_pt = (pos_i + pos_j + face_pts[f1] + face_pts[f2]) / 4.0
            else:
                smooth_pt = mid_pt
            s = edge_sharpness[ei] if (edge_sharpness is not None and ei < len(edge_sharpness)) else 0.0
            s_blend = max(0.0, min(float(s), 1.0))
            edge_pts.append(smooth_pt * (1.0 - s_blend) + mid_pt * s_blend)

        # 3. Vertex updates
        updated_verts = []
        for vi in range(len(self.vertices)):
            he_incoming = [he for he in self.half_edges if he.vertex.idx == vi]
            
            boundary_edges = []
            for he in he_incoming:
                if he.twin is None:
                    boundary_edges.append(he)
                if he.next.twin is None:
                    boundary_edges.append(he.next)
            
            if len(boundary_edges) >= 2:
                # Boundary vertex rule: (6*P + M0 + M1)/8
                b_neighbors = []
                for he in he_incoming:
                    if he.twin is None:
                        b_neighbors.append(he.prev.vertex.pos)
                    if he.next.twin is None:
                        b_neighbors.append(he.next.vertex.pos)
                if len(b_neighbors) >= 2:
                    M0 = 0.5 * (self.vertices[vi].pos + b_neighbors[0])
                    M1 = 0.5 * (self.vertices[vi].pos + b_neighbors[1])
                    v_new = (6.0 * self.vertices[vi].pos + M0 + M1) / 8.0
                else:
                    v_new = self.vertices[vi].pos
            else:
                # Interior vertex rule: (F + 2*R + (n-3)*P) / n
                adj_faces = [he.face.idx for he in he_incoming if he.face is not None]
                if len(adj_faces) > 0:
                    F = np.mean([face_pts[fi] for fi in adj_faces], axis=0)
                    edge_mids = []
                    for he in he_incoming:
                        v_other = he.prev.vertex.pos
                        edge_mids.append(0.5 * (self.vertices[vi].pos + v_other))
                    R = np.mean(edge_mids, axis=0)
                    n = len(he_incoming)
                    v_smooth = (F + 2.0 * R + (n - 3.0) * self.vertices[vi].pos) / n
                else:
                    v_smooth = self.vertices[vi].pos

                # Sharp edge crease rule at vertex
                sharp_neighbors = []
                for he in he_incoming:
                    ei = he.edge_idx
                    s_edge = edge_sharpness[ei] if (edge_sharpness is not None and ei < len(edge_sharpness)) else 0.0
                    if s_edge > 0.0:
                        sharp_neighbors.append((he.prev.vertex.pos, float(s_edge)))

                if len(sharp_neighbors) >= 2:
                    if len(sharp_neighbors) == 2:
                        M0 = 0.5 * (self.vertices[vi].pos + sharp_neighbors[0][0])
                        M1 = 0.5 * (self.vertices[vi].pos + sharp_neighbors[1][0])
                        v_crease = (6.0 * self.vertices[vi].pos + M0 + M1) / 8.0
                    else:
                        v_crease = self.vertices[vi].pos
                    avg_s = max(0.0, min(1.0, float(np.mean([sn[1] for sn in sharp_neighbors]))))
                    v_new = v_smooth * (1.0 - avg_s) + v_crease * avg_s
                else:
                    v_new = v_smooth
            updated_verts.append(v_new)

        # 4. New topology: each face of size n becomes n quads
        new_faces = []
        V = len(self.vertices)
        F = len(self.faces)
        for he in self.half_edges:
            fi = he.face.idx
            v_curr = he.prev.vertex.idx
            new_faces.append([
                v_curr,
                V + F + he.edge_idx,
                V + fi,
                V + F + he.prev.edge_idx
            ])

        new_face_verts_flat = [v for f in new_faces for v in f]
        new_face_sizes = [4] * len(new_faces)
        new_vertices_np = np.vstack(updated_verts + face_pts + edge_pts)

        # Build sub_topo to get new edges
        sub_topo = CageTopology(new_face_verts_flat, new_face_sizes, new_vertices_np)

        # 5. Edge sharpness and default handles for refined topology
        new_sharpness = []
        is_crease_edge = []
        for ei, (va, vb) in enumerate(sub_topo.edges):
            orig_e = None
            if va < V and vb >= V + F:
                orig_e = vb - (V + F)
            elif vb < V and va >= V + F:
                orig_e = va - (V + F)

            if orig_e is not None and edge_sharpness is not None and orig_e < len(edge_sharpness):
                orig_s = float(edge_sharpness[orig_e])
            else:
                orig_s = 0.0

            s_ref = max(0.0, orig_s - 1.0)
            new_sharpness.append(s_ref)
            is_crease_edge.append(orig_s > 0.0)

        handles = np.zeros((2 * len(sub_topo.edges), 3), dtype=np.float64)
        handle_types = [1] * (2 * len(sub_topo.edges))  # LINKED = 1
        for ei, (va, vb) in enumerate(sub_topo.edges):
            pos_a = sub_topo.vertices[va].pos
            pos_b = sub_topo.vertices[vb].pos
            handles[2*ei] = pos_a + (pos_b - pos_a) / 3.0
            handles[2*ei+1] = pos_a + (pos_b - pos_a) * 2.0 / 3.0
            if is_crease_edge[ei]:
                handle_types[2*ei] = HandleType.FREE
                handle_types[2*ei+1] = HandleType.FREE

        # Project handles onto vertex tangent planes for valence >= 3 (skip crease vertices/edges)
        _svd_failed = 0
        _svd_attempted = 0
        for vi in range(len(sub_topo.vertices)):
            he_incoming = [he for he in sub_topo.half_edges if he.vertex.idx == vi]
            if len(he_incoming) >= 3:
                # If vertex is on a crease (>= 2 sharp edges meeting), keep handles unprojected
                sharp_count = sum(1 for he in he_incoming if is_crease_edge[he.edge_idx])
                if sharp_count >= 2:
                    continue

                aligned_hi = []
                aligned_vectors = []
                for ei, (va, vb) in enumerate(sub_topo.edges):
                    if is_crease_edge[ei]:
                        continue
                    if va == vi:
                        aligned_hi.append(2*ei)
                        aligned_vectors.append(handles[2*ei] - new_vertices_np[vi])
                    elif vb == vi:
                        aligned_hi.append(2*ei+1)
                        aligned_vectors.append(handles[2*ei+1] - new_vertices_np[vi])
                if len(aligned_hi) >= 3:
                    _svd_attempted += 1
                    try:
                        T_mat = np.array(aligned_vectors)
                        _, _, Vh = np.linalg.svd(T_mat)
                        normal = Vh[2]
                        nlen = np.linalg.norm(normal)
                        if nlen > 1e-8:
                            normal = normal / nlen
                            for hi in aligned_hi:
                                T = handles[hi] - new_vertices_np[vi]
                                T_proj = T - np.dot(T, normal) * normal
                                handles[hi] = new_vertices_np[vi] + T_proj
                                handle_types[hi] = 2  # ALIGNED
                    except Exception as e:
                        _svd_failed += 1
                        _svd_last_err = e

        if _svd_failed:
            from freecad.fields.core import fld_logger
            fld_logger.warn(
                f"subdivide_smooth: SVD handle alignment failed for {_svd_failed} "
                f"of {_svd_attempted} vertices (last: {_svd_last_err}); those "
                f"handles keep their unprojected directions and the surface will "
                f"not be tangent-continuous there."
            )

        return new_vertices_np, handles, sub_topo.edges, new_face_verts_flat, handle_types, new_sharpness
