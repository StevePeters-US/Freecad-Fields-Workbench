# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import FreeCAD
from freecad.fields.core.sdf.sdf_field import SdfField, _GLSL_APPLY_INV_MAT
import math
import numpy as np
from collections import defaultdict, deque

# Re-exported so every existing `from freecad.fields.core.sdf.sdf.cage import X` keeps working.
# Do not prune this list without grepping first --
# several entries are private names imported by tools and tests.
from freecad.fields.core.sdf.sdf.cage_topology import (  # noqa: F401
    MAX_CAGE_FACES, HandleType, Vertex, Face, HalfEdge, CageTopology,
    _BOX_EDGES, _BOX_FACES, _BOX_EDGE_LOOKUP,
    _OCT_EDGES, _OCT_FACES, _OCT_EDGE_LOOKUP,
)
from freecad.fields.core.sdf.sdf.cage_patch_math import (  # noqa: F401
    _bez3, _bez3d, _coons_eval, _coons_grad, _hermite,
    _bez3_b, _bez3d_b, _coons_grad_b,
    _bicubic_coons_grad, _bicubic_coons_grad_b,
    _gregory_grad, _gregory_grad_b,
    _bez_tri3, _bez_tri3_b, _bez_tri3_homo_grads, _bez_tri3_homo_grads_b,
    _eval_patch, _eval_patch_grad, _eval_patch_grad_b,
    _closest_on_face, _closest_on_tri_face,
    _closest_on_bilinear_batch, _closest_on_face_batch, _closest_on_tri_face_batch,
)

#: Cells along each patch side in the tessellation that signs a "winding" cage.
WINDING_SUBDIVISIONS = 6

#: Point-triangle pairs solved at once by the winding number (bounds its memory).
_WINDING_PAIRS = 400_000


def _solid_angle_winding(tris, q):
    """Winding number of the triangles (T, 3, 3) at the points `q` (N, 3)."""
    out = np.empty(len(q), dtype=np.float64)
    block = max(1, _WINDING_PAIRS // len(tris))
    for start in range(0, len(q), block):
        p = q[start:start + block, None, :]
        a, b, c = (tris[None, :, k, :] - p for k in range(3))
        al, bl, cl = (np.sqrt(np.einsum("ijk,ijk->ij", x, x)) for x in (a, b, c))
        det = np.einsum("ijk,ijk->ij", np.cross(a, b), c)
        denom = (al * bl * cl + np.einsum("ijk,ijk->ij", a, b) * cl
                 + np.einsum("ijk,ijk->ij", b, c) * al + np.einsum("ijk,ijk->ij", c, a) * bl)
        out[start:start + block] = np.arctan2(det, denom).sum(axis=1) / (2.0 * np.pi)
    return out


#: A float32 cage bake costs nx*ny*nz*4 bytes and there is one per converted solid,
#: so the budget -- not the cell size -- is what bounds the grid. Measured on a
#: mid-size part: see the Observed block in C2S-016.
BAKE_MEMORY_BUDGET_MB = 16

#: Never bake finer than this, whatever the tolerance says. A 10 mm part at
#: 0.1 mm cells costs 12.9 MB and 12.5 s to render detail no viewport shows
#: (C2S-016). Consequence: get_model_tolerance() can only ever *coarsen* the
#: bake, never refine it.
MIN_BAKE_CELL_MM = 0.5
#: Points along each side of a face that tell which faces a query can skip.
SURFACE_SAMPLES = 12
#: The bake solves every how-many-th point along an axis first (`_volume_on`).
BAKE_STRIDE = 4
#: Points a bake solves together.
BAKE_BLOCK = 12000
#: Memory for the volumes of cages baked before (`_kept_volume`).
KEPT_VOLUMES_MB = 256
_kept_volumes = {}


class SdfCageField(SdfField):
    """Closed patch-surface SDF.

    Supports both quad faces (cubic Bezier Coons patches) and triangular faces
    (degree-3 Bezier triangles).

    Args:
        vertices:    (N, 3) float64 array of vertex positions.
        handles:     (2*E, 3) float64 array; handles[2*i] and handles[2*i+1] are
                     the two inner Bezier control points for edge i in canonical
                     direction (vi→vj per the edges list).
        face_verts:  flat list of vertex indices per face.
        face_sizes:  list of vertex counts per face (3 = tri, 4 = quad).
        edges:       list of (vi, vj) pairs defining canonical edge directions.
                     Defaults to _BOX_EDGES if None.
        placement:   FreeCAD.Placement or None.
    """

    def __init__(self, vertices, handles, face_verts, face_sizes,
                 edges=None, placement=None, handle_types=None, edge_straight=None,
                 edge_sharpness=None):
        super().__init__()
        v_arr = np.array(vertices, dtype=np.float64)
        h_arr = np.array(handles,  dtype=np.float64)
        self.vertices = v_arr.reshape((-1, 3))
        self.handles  = h_arr.reshape((-1, 3))
        self.placement = placement
        self.sign_mode = "closest"

        self.topology = CageTopology(face_verts, face_sizes, self.vertices)
        self._edges = list(edges) if edges is not None else self.topology.edges
        self._edge_lookup = {frozenset(e): i for i, e in enumerate(self._edges)}

        # Handle coupling data model
        n_handles = len(self.handles)
        if handle_types is None:
            self._handle_types = [HandleType.LINKED] * n_handles
        else:
            self._handle_types = [int(ht) for ht in handle_types]
            if len(self._handle_types) < n_handles:
                self._handle_types += [HandleType.LINKED] * (n_handles - len(self._handle_types))

        # Edge straight data model
        n_edges = len(self._edges)
        if edge_straight is None:
            self._edge_straight = []
            for ei, (vi, vj) in enumerate(self._edges):
                if vi < len(self.vertices) and vj < len(self.vertices):
                    va = self.vertices[vi]
                    vb = self.vertices[vj]
                    h0 = self.handles[2 * ei]
                    h1 = self.handles[2 * ei + 1]
                    target_h0 = va + (vb - va) / 3.0
                    target_h1 = va + 2.0 * (vb - va) / 3.0
                    is_s0 = np.allclose(h0, target_h0, atol=1e-5)
                    is_s1 = np.allclose(h1, target_h1, atol=1e-5)
                    self._edge_straight.append(is_s0 and is_s1)
                else:
                    self._edge_straight.append(False)
        else:
            self._edge_straight = [bool(es) for es in edge_straight]
            if len(self._edge_straight) < n_edges:
                self._edge_straight += [False] * (n_edges - len(self._edge_straight))

        # Edge sharpness data model
        if edge_sharpness is None:
            self._edge_sharpness = [0.0] * n_edges
        else:
            self._edge_sharpness = [float(s) for s in edge_sharpness]
            if len(self._edge_sharpness) < n_edges:
                self._edge_sharpness += [0.0] * (n_edges - len(self._edge_sharpness))

        # Enforce exact chord positions for straight edges
        for ei, is_straight in enumerate(self._edge_straight):
            if is_straight:
                va, vb = self._edges[ei]
                self.handles[2 * ei] = self.vertices[va] + (self.vertices[vb] - self.vertices[va]) / 3.0
                self.handles[2 * ei + 1] = self.vertices[va] + 2.0 * (self.vertices[vb] - self.vertices[va]) / 3.0

        self._vert_handles = {vi: [] for vi in range(len(self.vertices))}
        self._handle_offsets = np.zeros_like(self.handles)

        for ei, (vi, vj) in enumerate(self._edges):
            # Near handle belongs to vi
            h0_idx = 2 * ei
            if vi < len(self.vertices):
                self._vert_handles[vi].append(h0_idx)
                self._handle_offsets[h0_idx] = self.handles[h0_idx] - self.vertices[vi]
            # Far handle belongs to vj
            h1_idx = 2 * ei + 1
            if vj < len(self.vertices):
                self._vert_handles[vj].append(h1_idx)
                self._handle_offsets[h1_idx] = self.handles[h1_idx] - self.vertices[vj]

        idx = 0
        self._face_verts = []
        for sz in face_sizes:
            self._face_verts.append(face_verts[idx:idx+sz])
            idx += sz

        self.inv_matrix = self._compute_inv_matrix(placement)
        self.recompute_face_aabbs()
        self.geometry_version = 0
        self.bake_resolution = None

    # ── Factory methods ───────────────────────────────────────────────────────

    @classmethod
    def from_patches(cls, patch_specs, weld_tol=1e-3, sign_mode="winding", placement=None):
        """Weld independent patches into a single cage field.

        A cage face is a cubic Coons / Bézier-triangle patch (4 corners + 2 cubic handles per edge + one interior term).
        Cage faces should be authored from curve loops, not converted from arbitrary high-order NURBS FldSurface grids —
        a general 8x8 NURBS surface is not a single cubic patch and will only be approximated.

        Args:
            patch_specs: List of dicts, each with:
                         - "corners": (K, 3) list or array of corner points (K is 3 or 4)
                         - "handles": optional (2*K, 3) list or array of cubic handles for the K edges.
                                      For edge i (from corner i to corner (i+1)%K), handles are at
                                      index 2*i (near corner i) and 2*i+1 (near corner (i+1)%K).
            weld_tol:    Vertex welding tolerance (mm).
            sign_mode:   "winding" or "closest".
            placement:   Optional FreeCAD.Placement.
        """
        import numpy as np

        # 1. Weld corner vertices
        vertices = []
        def get_or_create_vertex(pt):
            pt_np = np.asarray(pt, dtype=np.float64)
            for idx, v in enumerate(vertices):
                if np.allclose(v, pt_np, atol=weld_tol):
                    return idx
            vertices.append(pt_np)
            return len(vertices) - 1

        face_verts = []
        face_sizes = []

        global_edges = []
        global_edge_lookup = {}  # frozenset((vi, vj)) -> global_edge_index
        global_handles = {}      # global_edge_index -> (h0, h1)
        global_edge_straight = {} # global_edge_index -> bool

        for spec in patch_specs:
            corners = np.asarray(spec["corners"], dtype=np.float64)
            K = len(corners)
            if K not in (3, 4):
                raise ValueError("Only triangular (3) or quad (4) patches are supported.")

            # Weld corners
            mapped_indices = [get_or_create_vertex(c) for c in corners]
            face_verts.extend(mapped_indices)
            face_sizes.append(K)

            spec_handles = spec.get("handles")
            if spec_handles is not None:
                spec_handles = np.asarray(spec_handles, dtype=np.float64)
                if len(spec_handles) != 2 * K:
                    raise ValueError(f"Expected {2*K} handles for patch with {K} corners.")

            for i in range(K):
                vi = mapped_indices[i]
                vj = mapped_indices[(i + 1) % K]
                edge_key = frozenset((vi, vj))

                if edge_key not in global_edge_lookup:
                    ei = len(global_edges)
                    global_edges.append((vi, vj))
                    global_edge_lookup[edge_key] = ei

                    if spec_handles is not None:
                        h_near_vi = spec_handles[2 * i]
                        h_near_vj = spec_handles[2 * i + 1]
                        global_handles[ei] = (h_near_vi, h_near_vj)
                        global_edge_straight[ei] = False
                    else:
                        p_vi = vertices[vi]
                        p_vj = vertices[vj]
                        h_near_vi = p_vi + (p_vj - p_vi) / 3.0
                        h_near_vj = p_vi + 2.0 * (p_vj - p_vi) / 3.0
                        global_handles[ei] = (h_near_vi, h_near_vj)
                        global_edge_straight[ei] = True
                else:
                    # Edge already exists, if this spec provides handles we can use them
                    ei = global_edge_lookup[edge_key]
                    if spec_handles is not None:
                        va, vb = global_edges[ei]
                        h_near_vi = spec_handles[2 * i]
                        h_near_vj = spec_handles[2 * i + 1]
                        if va == vi:
                            global_handles[ei] = (h_near_vi, h_near_vj)
                        else:
                            global_handles[ei] = (h_near_vj, h_near_vi)
                        global_edge_straight[ei] = False

        vertices_arr = np.array(vertices, dtype=np.float64)
        n_edges = len(global_edges)

        handles_list = []
        edge_straight_list = []
        for ei in range(n_edges):
            h0, h1 = global_handles[ei]
            handles_list.append(h0)
            handles_list.append(h1)
            edge_straight_list.append(global_edge_straight[ei])

        handles_arr = np.array(handles_list, dtype=np.float64)

        field = cls(
            vertices=vertices_arr,
            handles=handles_arr,
            face_verts=face_verts,
            face_sizes=face_sizes,
            edges=global_edges,
            placement=placement,
            edge_straight=edge_straight_list
        )
        field.sign_mode = sign_mode
        return field

    @classmethod
    def from_aabb(cls, min_pt, max_pt, placement=None):
        x0, y0, z0 = (min_pt.x, min_pt.y, min_pt.z) if hasattr(min_pt, "x") else min_pt
        x1, y1, z1 = (max_pt.x, max_pt.y, max_pt.z) if hasattr(max_pt, "x") else max_pt
        verts = np.array([
            [x0,y0,z0],[x1,y0,z0],[x1,y1,z0],[x0,y1,z0],
            [x0,y0,z1],[x1,y0,z1],[x1,y1,z1],[x0,y1,z1],
        ], dtype=np.float64)
        handles = np.zeros((24, 3), dtype=np.float64)
        for i, (vi, vj) in enumerate(_BOX_EDGES):
            handles[2*i]   = verts[vi] + (verts[vj]-verts[vi]) / 3.0
            handles[2*i+1] = verts[vi] + (verts[vj]-verts[vi]) * 2.0/3.0
        fv = [v for face in _BOX_FACES for v in face]
        fs = [len(f) for f in _BOX_FACES]
        return cls(verts, handles, fv, fs, edges=_BOX_EDGES, placement=placement)

    @classmethod
    def from_box(cls, box_field):
        c = box_field.center; h = box_field.half_size
        return cls.from_aabb(
            [c.x-h.x, c.y-h.y, c.z-h.z],
            [c.x+h.x, c.y+h.y, c.z+h.z],
            placement=box_field.placement,
        )

    @classmethod
    def from_sphere(cls, sphere_field):
        """8 curved triangular patches (octahedron topology) approximating the sphere.

        Each edge is a 90° great-circle arc; handles use the cubic Bezier arc
        constant k = (4/3)·tan(π/8).  Interior B111 of each triangular patch is
        the average of its six surrounding edge handles, which pulls the patch
        surface toward the sphere.
        """
        c = sphere_field.center
        r = sphere_field.radius
        cx, cy, cz = c.x, c.y, c.z

        # Octahedron vertices on sphere surface
        verts = np.array([
            [cx + r, cy,     cz    ],  # v0: +x
            [cx - r, cy,     cz    ],  # v1: -x
            [cx,     cy + r, cz    ],  # v2: +y
            [cx,     cy - r, cz    ],  # v3: -y
            [cx,     cy,     cz + r],  # v4: +z
            [cx,     cy,     cz - r],  # v5: -z
        ], dtype=np.float64)

        center  = np.array([cx, cy, cz], dtype=np.float64)
        normals = (verts - center) / r   # unit normals per vertex

        # Each edge subtends 90°; cubic Bezier arc constant
        k = (4.0 / 3.0) * math.tan(math.pi / 8.0)

        handles = np.zeros((24, 3), dtype=np.float64)
        for ei, (vi, vj) in enumerate(_OCT_EDGES):
            n0, n3 = normals[vi], normals[vj]
            t0 = n3 - np.dot(n3, n0) * n0;  t0 /= np.linalg.norm(t0)
            t3 = n0 - np.dot(n0, n3) * n3;  t3 /= np.linalg.norm(t3)
            handles[2*ei]     = verts[vi] + r * k * t0
            handles[2*ei + 1] = verts[vj] + r * k * t3

        fv = [v for face in _OCT_FACES for v in face]
        fs = [len(f) for f in _OCT_FACES]

        handle_types = [HandleType.ALIGNED] * 24

        return cls(verts, handles, fv, fs, edges=_OCT_EDGES,
                   placement=sphere_field.placement, handle_types=handle_types)

    @classmethod
    def from_cylinder(cls, cyl_field):
        """6-patch cage approximating the cylinder (4 curved sides + 2 flat caps)."""
        bc = cyl_field.base_center
        ax_fc = cyl_field.axis
        r = cyl_field.radius
        h = cyl_field.height

        ax = np.array([ax_fc.x, ax_fc.y, ax_fc.z], dtype=np.float64)
        ref = np.array([1.0, 0.0, 0.0]) if abs(ax[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
        u = np.cross(ax, ref); u /= np.linalg.norm(u)
        v = np.cross(ax, u)

        ang = [math.radians(a) for a in (225.0, 315.0, 45.0, 135.0)]
        bc_arr = np.array([bc.x, bc.y, bc.z], dtype=np.float64)
        h_vec  = h * ax

        verts = np.zeros((8, 3), dtype=np.float64)
        for i, rad in enumerate(ang):
            off = r * (math.cos(rad)*u + math.sin(rad)*v)
            verts[i]     = bc_arr + off
            verts[i + 4] = bc_arr + off + h_vec

        k_ring = (4.0 / 3.0) * math.tan(math.pi / 8.0)

        handles = np.zeros((24, 3), dtype=np.float64)
        for ei, (vi, vj) in enumerate(_BOX_EDGES):
            if ei < 8:
                bi = vi if vi < 4 else vi - 4
                bj = vj if vj < 4 else vj - 4
                ri, rj = ang[bi], ang[bj]
                t_i = -math.sin(ri)*u + math.cos(ri)*v
                t_j =  math.sin(rj)*u - math.cos(rj)*v
                handles[2*ei]     = verts[vi] + r * k_ring * t_i
                handles[2*ei + 1] = verts[vj] + r * k_ring * t_j
            else:
                handles[2*ei]     = verts[vi] + (verts[vj]-verts[vi]) / 3.0
                handles[2*ei + 1] = verts[vi] + (verts[vj]-verts[vi]) * 2.0/3.0

        fv = [v for face in _BOX_FACES for v in face]
        fs = [len(f) for f in _BOX_FACES]

        handle_types = [HandleType.LINKED] * 24
        # Set top/bottom ring handles (indices 0..15) to ALIGNED
        for idx in range(16):
            handle_types[idx] = HandleType.ALIGNED

        return cls(verts, handles, fv, fs, edges=_BOX_EDGES,
                   placement=cyl_field.placement, handle_types=handle_types)

    @classmethod
    def from_torus(cls, torus_field):
        """16 curved quad patches wrapping the torus (4 major × 4 tube segments).

        Genus-1 net: the major ring is sampled at 4 angles (u) and the tube at 4
        angles (v), a 4×4 grid of quad patches wrapping in BOTH directions. Every
        edge is a 90° circular arc, so handles use the cubic-Bezier arc constant
        k = (4/3)·tan(π/8) (as from_sphere / from_cylinder), scaled by the radius
        of the circle the edge lives on: ρ_j = R + r·cos v_j for major edges, r
        for tube edges. Ring in XY, Z up — matches SdfTorusField.evaluate.
        """
        c = torus_field.center
        R = torus_field.major_radius
        r = torus_field.tube_radius
        cx, cy, cz = c.x, c.y, c.z

        NU = NV = 4
        us = [i * (2.0 * math.pi / NU) for i in range(NU)]  # major angles
        vs = [j * (2.0 * math.pi / NV) for j in range(NV)]  # tube angles

        def vid(i, j):
            return (i % NU) * NV + (j % NV)

        # Vertices on the surface -------------------------------------------
        verts = np.zeros((NU * NV, 3), dtype=np.float64)
        for i in range(NU):
            cu, su = math.cos(us[i]), math.sin(us[i])
            for j in range(NV):
                rho = R + r * math.cos(vs[j])
                verts[vid(i, j)] = [cx + rho * cu, cy + rho * su,
                                    cz + r * math.sin(vs[j])]

        # Faces: quads, CCW from outside ------------------------------------
        # s: v0→v1 = +u (major), t: v0→v3 = +v (tube); (v1-v0)×(v3-v0) outward.
        faces = []
        for i in range(NU):
            for j in range(NV):
                faces.append([vid(i, j), vid(i + 1, j),
                              vid(i + 1, j + 1), vid(i, j + 1)])

        # Edges: all major (along u) first, then all tube (along v) ----------
        edges = []
        for i in range(NU):
            for j in range(NV):
                edges.append((vid(i, j), vid(i + 1, j)))
        for i in range(NU):
            for j in range(NV):
                edges.append((vid(i, j), vid(i, j + 1)))

        k = (4.0 / 3.0) * math.tan(math.pi / 8.0)

        def tan_u(i):  # unit ∂/∂u tangent at major angle i
            return np.array([-math.sin(us[i % NU]), math.cos(us[i % NU]), 0.0])

        def tan_v(i, j):  # unit ∂/∂v tangent at (u_i, v_j)
            cu, su = math.cos(us[i % NU]), math.sin(us[i % NU])
            sv, cv = math.sin(vs[j % NV]), math.cos(vs[j % NV])
            return np.array([-sv * cu, -sv * su, cv])

        handles = np.zeros((2 * len(edges), 3), dtype=np.float64)
        ei = 0
        for i in range(NU):          # major edges (radius ρ_j)
            for j in range(NV):
                rho = R + r * math.cos(vs[j])
                vi, vj = vid(i, j), vid(i + 1, j)
                handles[2 * ei]     = verts[vi] + rho * k * tan_u(i)
                handles[2 * ei + 1] = verts[vj] - rho * k * tan_u(i + 1)
                ei += 1
        for i in range(NU):          # tube edges (radius r)
            for j in range(NV):
                vi, vj = vid(i, j), vid(i, j + 1)
                handles[2 * ei]     = verts[vi] + r * k * tan_v(i, j)
                handles[2 * ei + 1] = verts[vj] - r * k * tan_v(i, j + 1)
                ei += 1

        fv = [v for face in faces for v in face]
        fs = [len(f) for f in faces]
        handle_types = [HandleType.ALIGNED] * (2 * len(edges))

        return cls(verts, handles, fv, fs, edges=edges,
                   placement=torus_field.placement, handle_types=handle_types)

    # ── Geometry helpers ──────────────────────────────────────────────────────

    def bounding_box(self):
        all_pts = np.vstack([self.vertices, self.handles])
        if self.placement is not None:
            pl = self.placement
            world_pts = [pl.multVec(FreeCAD.Vector(float(p[0]),float(p[1]),float(p[2]))) for p in all_pts]
        else:
            world_pts = [FreeCAD.Vector(float(p[0]),float(p[1]),float(p[2])) for p in all_pts]
        
        xs = [p.x for p in world_pts]
        ys = [p.y for p in world_pts]
        zs = [p.z for p in world_pts]
        dx = max(xs) - min(xs)
        dy = max(ys) - min(ys)
        dz = max(zs) - min(zs)
        diagonal = math.sqrt(dx*dx + dy*dy + dz*dz)
        pad = self.compute_bounding_box_margin(diagonal)
        
        return (
            FreeCAD.Vector(min(xs)-pad, min(ys)-pad, min(zs)-pad),
            FreeCAD.Vector(max(xs)+pad, max(ys)+pad, max(zs)+pad),
        )

    def _cage_triangles(self):
        """Flat triangle soup for the winding-number sign test, made edge-coherent and
        globally outward-facing.

        The solid-angle sum in :meth:`_compute_winding_number` is a winding number only on
        a closed, consistently oriented mesh; on an incoherent one the per-triangle
        contributions cancel and every interior point reads ~0, i.e. "outside". Patch specs
        arrive one source face at a time, each wound however its own decomposer happened to
        emit it, so coherence is imposed here -- once, on the mesh that actually needs it --
        rather than asked of every surface-type decomposer separately.

        Orientation is propagated across shared edges by index, so it is exact rather than
        tolerance-dependent. The final global flip keys off total signed volume, which fixes
        the dominant shell; a mesh whose components enclose voids is not resolved by that
        alone, since telling a void from a separate solid needs a containment test.
        """
        cached = getattr(self, "_winding_tris", None)
        if cached is not None:
            return cached

        tris = []
        for f in self._face_verts:
            if len(f) == 3:
                tris.append([f[0], f[1], f[2]])
            elif len(f) == 4:
                tris.append([f[0], f[1], f[2]])
                tris.append([f[0], f[2], f[3]])

        if not tris:
            self._winding_tris = np.zeros((0, 3, 3), dtype=np.float64)
            return self._winding_tris

        edge_tris = defaultdict(list)
        for ti, t in enumerate(tris):
            for k in range(3):
                edge_tris[frozenset((t[k], t[(k + 1) % 3]))].append(ti)

        seen = [False] * len(tris)
        for start in range(len(tris)):
            if seen[start]:
                continue
            seen[start] = True
            queue = deque([start])
            while queue:
                ti = queue.popleft()
                t = tris[ti]
                for k in range(3):
                    a, b = t[k], t[(k + 1) % 3]
                    shared = edge_tris[frozenset((a, b))]
                    if len(shared) != 2:
                        # Non-manifold or boundary edge: orientation cannot be propagated
                        # across it. Hole triangulation bridges the outer loop to each inner
                        # loop, so a well-formed capped face legitimately carries edges with
                        # four incident triangles; walking through one flips a coherent
                        # neighbourhood into an incoherent one.
                        continue
                    for tj in shared:
                        if tj == ti or seen[tj]:
                            continue
                        u = tris[tj]
                        # Coherent neighbours walk their shared edge in opposite directions.
                        if not any(u[m] == b and u[(m + 1) % 3] == a for m in range(3)):
                            tris[tj] = [u[0], u[2], u[1]]
                        seen[tj] = True
                        queue.append(tj)

        T = self.vertices[np.asarray(tris, dtype=np.int64)]
        vol = float(np.einsum("ij,ij->i", np.cross(T[:, 0], T[:, 1]), T[:, 2]).sum())
        flip = -1.0 if vol < 0.0 else 1.0
        if vol < 0.0:
            T = T[:, ::-1, :]
        self._winding_tris = np.ascontiguousarray(T, dtype=np.float64)  # (T, 3, 3)

        # Which way each face ended up, for its lens (_winding_lenses).
        signs, ti = [], 0
        for f in self._face_verts:
            if len(f) not in (3, 4):
                signs.append(flip)
                continue
            first = [f[0], f[1], f[2]]
            signs.append(flip if tris[ti] == first else -flip)
            ti += len(f) - 2
        self._winding_face_signs = signs
        return self._winding_tris

    def _winding_lenses(self, patch_type):
        """(lenses, tolerance) for the winding number of the curved surface.

        A lens is (bmin, bmax, sign, triangles): the closed shell between a face's patch and
        the flat triangles `_cage_triangles` uses for it. Its winding number is 0 outside its
        box, so only the points in the box pay for it. `tolerance` bounds how far the
        tessellation is from the patches.
        """
        cached = getattr(self, "_winding_lens_cache", None)
        if cached is not None and cached[0] == patch_type:
            return cached[1], cached[2]

        self._cage_triangles()
        S = WINDING_SUBDIVISIONS
        lenses, sag = [], 0.0

        def side(a, b):
            """Fill between edge a-b's curve and its chord, fanned from the lower vertex so
            that the two faces on the edge cancel."""
            P0, P1, P2, P3 = self._edge_bezier_for_pair(min(a, b), max(a, b))
            curve = _bez3_b(P0, P1, P2, P3, np.arange(S + 1) / S)
            fan = [(curve[0], curve[k + 1], curve[k]) for k in range(1, S)]
            return fan if a < b else [(x, z, y) for x, y, z in fan]

        for fi, f in enumerate(self._face_verts):
            ctrl = self._face_cached_ctrl_pts[fi]
            if ctrl is None:
                continue
            fine = []
            if len(f) == 4:
                steps = np.linspace(0.0, 1.0, 2 * S + 1)
                s, t = (x.ravel() for x in np.meshgrid(steps, steps, indexing="ij"))
                grid = _eval_patch_grad_b(*ctrl, s, t, patch_type)[0].reshape((2 * S + 1, 2 * S + 1, 3))
                g = grid[::2, ::2]
                sag = max(sag,
                          np.linalg.norm(grid[1::2, 1::2] - (g[:-1, :-1] + g[1:, 1:]) / 2, axis=-1).max(),
                          np.linalg.norm(grid[1::2, ::2] - (g[:-1] + g[1:]) / 2, axis=-1).max(),
                          np.linalg.norm(grid[::2, 1::2] - (g[:, :-1] + g[:, 1:]) / 2, axis=-1).max())
                for a in range(S):
                    for b in range(S):
                        fine.append((g[a, b], g[a + 1, b], g[a + 1, b + 1]))
                        fine.append((g[a, b], g[a + 1, b + 1], g[a, b + 1]))
                v = self.vertices[list(f)]
                flat = [(v[0], v[1], v[2]), (v[0], v[2], v[3])]
            else:
                g = {(i, j): _bez_tri3(*ctrl, i / S, j / S, (S - i - j) / S)
                     for i in range(S + 1) for j in range(S + 1 - i)}
                for i in range(S):
                    for j in range(S - i):
                        cells = [((i, j), (i + 1, j), (i, j + 1))]
                        if j < S - 1 - i:
                            cells.append(((i + 1, j), (i + 1, j + 1), (i, j + 1)))
                        for cell in cells:
                            tri = tuple(g[k] for k in cell)
                            fine.append(tri)
                            u, w = (sum(k[n] for k in cell) / (3.0 * S) for n in (0, 1))
                            middle = _bez_tri3(*ctrl, u, w, 1.0 - u - w)
                            sag = max(sag, np.linalg.norm(middle - sum(tri) / 3.0))
                flat = [tuple(self.vertices[list(f)])]
            shell = fine + [(x, z, y) for x, y, z in flat]
            for i in range(len(f)):
                shell += side(f[i], f[(i + 1) % len(f)])
            tris = np.array(shell, dtype=np.float64)
            size = np.ptp(tris.reshape((-1, 3)), axis=0)
            flat_face = np.abs(np.linalg.det(tris - tris[0, 0])).sum() <= 1e-9 * max(1.0, size.max() ** 3)
            if not flat_face:
                lenses.append((tris.reshape((-1, 3)).min(axis=0), tris.reshape((-1, 3)).max(axis=0),
                               self._winding_face_signs[fi], tris))

        tolerance = 1.5 * float(sag) + 1e-3
        self._winding_lens_cache = (patch_type, lenses, tolerance)
        return lenses, tolerance

    def _compute_winding_number(self, q, patch_type=0):
        """Winding number of the patch surface at the points `q` (N, 3)."""
        flat = self._cage_triangles()
        if len(flat) == 0:
            return np.zeros(len(q), dtype=np.float64)
        w = _solid_angle_winding(flat, q)
        for bmin, bmax, sign, tris in self._winding_lenses(patch_type)[0]:
            inside = np.all((q >= bmin) & (q <= bmax), axis=1)
            if inside.any():
                w[inside] += sign * _solid_angle_winding(tris, q[inside])
        return w

    def recompute_face_aabbs(self):
        self._winding_tris = None
        self._winding_lens_cache = None
        self._surface_tree = None
        self._baked_volume = None
        self.geometry_version = getattr(self, "geometry_version", 0) + 1
        self._face_aabbs = []
        self._face_cached_ctrl_pts = []
        for fi in range(len(self._face_verts)):
            sz = len(self._face_verts[fi])
            if sz == 4:
                C0, C1, D0, D1 = self._face_curve_handles(fi)
                pts = np.vstack([C0, C1, D0, D1])
                self._face_cached_ctrl_pts.append((C0, C1, D0, D1))
            elif sz == 3:
                ctrl = self._face_tri_ctrl_pts(fi)
                pts = np.vstack(ctrl)
                self._face_cached_ctrl_pts.append(ctrl)
            else:
                self._face_cached_ctrl_pts.append(None)
                pts = self.vertices[self._face_verts[fi]]
            bmin = np.min(pts, axis=0)
            bmax = np.max(pts, axis=0)
            self._face_aabbs.append((bmin, bmax))

        # Cache whole-cage AABB
        if len(self.vertices) > 0:
            all_pts = np.vstack([self.vertices, self.handles])
            self._cage_aabb = (np.min(all_pts, axis=0), np.max(all_pts, axis=0))
        else:
            self._cage_aabb = None


    def _edge_bezier_for_pair(self, vi, vj):
        """Return (P0, P1, P2, P3) cubic Bezier from vertices[vi] to vertices[vj]."""
        key = frozenset((vi, vj))
        ei = self._edge_lookup[key]
        ea, _eb = self._edges[ei]
        h0 = self.handles[2*ei];  h1 = self.handles[2*ei+1]
        P0 = self.vertices[vi];   P3 = self.vertices[vj]
        if ea == vi:
            return P0, h0, h1, P3   # forward
        else:
            return P0, h1, h0, P3   # reversed

    def _face_curve_handles(self, fi):
        """Coons curve handles for a quad face [v0,v1,v2,v3].

        Returns (C0, C1, D0, D1) each as (P0,P1,P2,P3).
          C0: v0→v1  (s-direction, t=0)
          C1: v3→v2  (s-direction, t=1)
          D0: v0→v3  (t-direction, s=0)
          D1: v1→v2  (t-direction, s=1)
        """
        v = self._face_verts[fi]
        v0, v1, v2, v3 = v[0], v[1], v[2], v[3]
        C0 = self._edge_bezier_for_pair(v0, v1)
        C1 = self._edge_bezier_for_pair(v3, v2)
        D0 = self._edge_bezier_for_pair(v0, v3)
        D1 = self._edge_bezier_for_pair(v1, v2)
        return C0, C1, D0, D1

    def _face_tri_ctrl_pts(self, fi):
        """Degree-3 Bezier triangle control points for a triangular face [v0,v1,v2].

        Returns: (B300, B030, B003, B210, B120, B021, B012, B201, B102, B111)
        B111 is auto-computed as a center-calibrated affine combination of the six edge handles and three corners.
        """
        v = self._face_verts[fi]
        v0, v1, v2 = v[0], v[1], v[2]

        B300 = self.vertices[v0]
        B030 = self.vertices[v1]
        B003 = self.vertices[v2]

        # Edge v0→v1: handles at 1/3 (B210) and 2/3 (B120)
        _, B210, B120, _ = self._edge_bezier_for_pair(v0, v1)
        # Edge v1→v2: handles at 1/3 (B021) and 2/3 (B012)
        _, B021, B012, _ = self._edge_bezier_for_pair(v1, v2)
        # Edge v2→v0: first handle from v2 = B102, second = B201
        _, B102, B201, _ = self._edge_bezier_for_pair(v2, v0)

        # Interior: affine combination of edge handles and corners. The
        # coefficients satisfy 6*alpha - 3*beta = 1 (affine invariance) and are
        # calibrated so a from_sphere() octant patch stays within 0.4% of the
        # true sphere radius (the previous 0.375 / 5/12 pair sagged patch
        # centers by 5.1%).
        _B111_ALPHA = 0.494121
        _B111_BETA = 0.654910
        B111 = _B111_ALPHA * (B210 + B120 + B021 + B012 + B201 + B102) - _B111_BETA * (B300 + B030 + B003)

        return B300, B030, B003, B210, B120, B021, B012, B201, B102, B111

    # ── SDF evaluation ────────────────────────────────────────────────────────

    def evaluate(self, point, patch_type=None, simplify=None):
        if isinstance(point, np.ndarray):
            q = point
        else:
            lp = self._to_local_point(point)
            q = np.array([lp.x, lp.y, lp.z], dtype=np.float64)
        
        if q.ndim == 1:
            q_batch = q[None, :]
        else:
            q_batch = q
            
        res = self._evaluate_local_grid(q_batch, patch_type=patch_type, simplify=simplify)
        return float(res[0])

    def _surface_samples(self, patch_type):
        """(a k-d tree of SURFACE_SAMPLES x SURFACE_SAMPLES points on every face, the faces' lower
        corners, their upper ones). A patch can bulge out of its control points' box, so the
        corners take in its points as well, and a little more for what lies between them."""
        cached = getattr(self, "_surface_tree", None)
        if cached is not None and cached[0] == patch_type:
            return cached[1:]
        from scipy.spatial import cKDTree
        side = np.linspace(0.0, 1.0, SURFACE_SAMPLES)
        s, t = (x.ravel() for x in np.meshgrid(side, side, indexing="ij"))
        lo, hi = (np.array([box[k] for box in self._face_aabbs], dtype=np.float64) for k in (0, 1))
        found = [self.vertices[sorted({v for f in self._face_verts for v in f})]]
        for i, (f, ctrl) in enumerate(zip(self._face_verts, self._face_cached_ctrl_pts)):
            if ctrl is None or len(f) not in (3, 4):
                continue
            if len(f) == 4:
                pts = _eval_patch_grad_b(*ctrl, s, t, patch_type)[0]
            else:
                inside = s + t <= 1.0 + 1e-9
                pts = np.array([_bez_tri3(*ctrl, a, b, 1.0 - a - b) for a, b in zip(s[inside], t[inside])])
            found.append(pts)
            slack = 0.02 * np.ptp(pts, axis=0).max()
            lo[i] = np.minimum(lo[i], pts.min(axis=0) - slack)
            hi[i] = np.maximum(hi[i], pts.max(axis=0) + slack)
        self._surface_tree = (patch_type, cKDTree(np.concatenate(found)), lo, hi)
        return self._surface_tree[1:]

    def _evaluate_local_grid(self, q, patch_type=None, simplify=None):
        if patch_type is None:
            from freecad.fields.core.fld_settings import get_cage_patch_type
            patch_type = get_cage_patch_type()
        if simplify is None:
            simplify = getattr(self, "simplify", False)

        N = len(q)
        if N == 0:
            return np.zeros(0, dtype=np.float32)

        best_d = np.full(N, 1e30, dtype=np.float64)
        best_signed = np.full(N, 1e30, dtype=np.float64)

        # Far-field AABB shortcut
        FAR_MARGIN = 5.0
        far = np.zeros(N, dtype=bool)
        if getattr(self, "_cage_aabb", None) is not None:
            bmin, bmax = self._cage_aabb
            diff_min = bmin[None, :] - q
            diff_max = q - bmax[None, :]
            d_outer = np.sqrt(np.sum(np.maximum(0.0, np.maximum(diff_min, diff_max))**2, axis=-1))
            far = d_outer > FAR_MARGIN
            if far.any():
                best_d[far] = d_outer[far]
                best_signed[far] = d_outer[far]
                if far.all():
                    return best_signed.astype(np.float32)

        if not self._face_aabbs:
            return np.zeros(N, dtype=np.float32)

        tree, bmins, bmaxs = self._surface_samples(patch_type)
        diff_min = bmins[None, :, :] - q[:, None, :]
        diff_max = q[:, None, :] - bmaxs[None, :, :]
        d_box = np.sqrt(np.sum(np.maximum(0.0, np.maximum(diff_min, diff_max))**2, axis=-1))

        face_order = np.argsort(d_box.min(axis=0))
        # No face is asked whose box is further than some point of the surface.
        reach = tree.query(q)[0] * (1.0 + 1e-6) + 1e-6

        _missing_edges = 0
        for fi in face_order:
            mask = d_box[:, fi] < np.minimum(best_d, reach)
            if not mask.any():
                continue

            active_q = q[mask]
            sz = len(self._face_verts[fi])
            if sz == 4:
                is_face_straight = False
                if getattr(self, "_edge_straight", None) is not None:
                    v0, v1, v2, v3 = self._face_verts[fi]
                    try:
                        e0 = self._edge_lookup[frozenset((v0, v1))]
                        e1 = self._edge_lookup[frozenset((v3, v2))]
                        e2 = self._edge_lookup[frozenset((v0, v3))]
                        e3 = self._edge_lookup[frozenset((v1, v2))]
                        if self.is_edge_straight(e0) and self.is_edge_straight(e1) and self.is_edge_straight(e2) and self.is_edge_straight(e3):
                            is_face_straight = True
                    except KeyError:
                        _missing_edges += 1
                
                if is_face_straight:
                    v0, v1, v2, v3 = self._face_verts[fi]
                    hit, norm, dist = _closest_on_bilinear_batch(
                        self.vertices[v0], self.vertices[v1], self.vertices[v2], self.vertices[v3],
                        active_q, simplify=simplify
                    )
                else:
                    C0, C1, D0, D1 = self._face_cached_ctrl_pts[fi]
                    hit, norm, dist = _closest_on_face_batch(C0, C1, D0, D1, active_q, patch_type=patch_type, simplify=simplify)
            elif sz == 3:
                ctrl = self._face_cached_ctrl_pts[fi]
                hit, norm, dist = _closest_on_tri_face_batch(ctrl, active_q, simplify=simplify)
            else:
                continue

            better = dist < best_d[mask]
            if better.any():
                better_q = active_q[better]
                better_hit = hit[better]
                better_norm = norm[better]

                sign = np.where(((better_q - better_hit) * better_norm).sum(-1) >= 0.0, 1.0, -1.0)
                better_signed = dist[better] * sign

                idx = np.flatnonzero(mask)[better]
                best_d[idx] = dist[better]
                best_signed[idx] = better_signed

        if getattr(self, "sign_mode", "closest") == "winding":
            # The winding number signs every point but those on the surface, where the
            # tessellation's error would show: they keep the closest patch's normal sign.
            # Far points (beyond FAR_MARGIN) are outside already.
            near = self._winding_lenses(patch_type)[1]
            solved = np.flatnonzero((best_d > near) & ~far)
            if len(solved):
                w = self._compute_winding_number(q[solved], patch_type)
                # About one half only beside an open sheet: there the closest patch's side counts.
                sure = np.abs(w - 0.5) >= 0.1
                solved, w = solved[sure], w[sure]
                best_signed[solved] = np.where(w >= 0.5, -best_d[solved], best_d[solved])

        if _missing_edges:
            from freecad.fields.core import fld_logger
            fld_logger.debug(
                f"SdfCageField._evaluate_local_grid: {_missing_edges} face(s) had no "
                f"edge-lookup entry; treated as curved."
            )

        return best_signed.astype(np.float32)

    def evaluate_grid(self, points):
        local_pts = self._to_local_grid(points).astype(np.float64)
        return self._evaluate_local_grid(local_pts)

    def subset_copy(self, exclude_faces):
        """Returns a new SdfCageField with the specified faces dropped."""
        new_face_verts = []
        new_face_sizes = []
        for fi, f in enumerate(self._face_verts):
            if fi in exclude_faces:
                continue
            new_face_verts.extend(f)
            new_face_sizes.append(len(f))
        
        field_copy = SdfCageField(
            vertices=self.vertices.copy(),
            handles=self.handles.copy(),
            face_verts=new_face_verts,
            face_sizes=new_face_sizes,
            edges=list(self._edges),
            placement=self.placement,
            handle_types=list(self._handle_types),
            edge_straight=list(self._edge_straight) if hasattr(self, "_edge_straight") else None
        )
        field_copy.simplify = getattr(self, "simplify", False)
        return field_copy

    def handle_owner(self, hi: int) -> int:
        """Vertex index that handle hi hangs off."""
        return self._edges[hi // 2][hi % 2]

    def clone_bumped(self):
        """Copy of this field with geometry_version incremented."""
        from freecad.fields.core.sdf.sdf.cage_net import CageNet
        net = CageNet.from_field(self)
        clone = SdfCageField(
            self.vertices.copy(), self.handles.copy(), net.face_verts_flat, net.face_sizes,
            edges=list(self._edges), placement=self.placement,
            handle_types=list(self._handle_types),
            edge_straight=list(self._edge_straight) if hasattr(self, "_edge_straight") else None,
            edge_sharpness=list(self._edge_sharpness))
        clone.sign_mode = getattr(self, "sign_mode", "closest")
        clone.simplify = False
        clone.geometry_version = getattr(self, "geometry_version", 0) + 1
        return clone

    def is_edge_straight(self, ei):
        """Returns True if the edge is straight. Checks cached status and validates
        against current handle coordinates to support direct handle mutation."""
        if not hasattr(self, "_edge_straight") or self._edge_straight is None:
            return False
        if not self._edge_straight[ei]:
            return False
        # Double check if handles have been mutated out of sync
        va, vb = self._edges[ei]
        h0 = self.handles[2 * ei]
        h1 = self.handles[2 * ei + 1]
        target_h0 = self.vertices[va] + (self.vertices[vb] - self.vertices[va]) / 3.0
        target_h1 = self.vertices[va] + 2.0 * (self.vertices[vb] - self.vertices[va]) / 3.0
        if np.allclose(h0, target_h0, atol=1e-5) and np.allclose(h1, target_h1, atol=1e-5):
            return True
        self._edge_straight[ei] = False
        return False





    def move_vertex(self, vi, delta):
        """Move vertex vi by delta, propagating to adjacent non-FREE handles."""
        delta_arr = np.array([delta.x, delta.y, delta.z], dtype=np.float64)
        self.vertices[vi] += delta_arr
        for hi in self._vert_handles.get(vi, []):
            ei = hi // 2
            if getattr(self, "_edge_straight", None) and self._edge_straight[ei]:
                continue
            if self._handle_types[hi] != HandleType.FREE:
                self.handles[hi] += delta_arr
            else:
                self._handle_offsets[hi] = self.handles[hi] - self.vertices[vi]

        # Recompute derived handles for straight edges
        if getattr(self, "_edge_straight", None):
            for ei, is_straight in enumerate(self._edge_straight):
                if is_straight:
                    va, vb = self._edges[ei]
                    self.handles[2 * ei] = self.vertices[va] + (self.vertices[vb] - self.vertices[va]) / 3.0
                    self.handles[2 * ei + 1] = self.vertices[va] + 2.0 * (self.vertices[vb] - self.vertices[va]) / 3.0
                    owner_vi = self._edges[ei][0] if (2 * ei % 2 == 0) else self._edges[ei][1]
                    self._handle_offsets[2 * ei] = self.handles[2 * ei] - self.vertices[owner_vi]
                    owner_vj = self._edges[ei][0] if ((2 * ei + 1) % 2 == 0) else self._edges[ei][1]
                    self._handle_offsets[2 * ei + 1] = self.handles[2 * ei + 1] - self.vertices[owner_vj]

        self.topology.rebuild_from_geometry(self.vertices)
        self.recompute_face_aabbs()

    def project_aligned_handles(self, vi):
        """Project all ALIGNED handles at vertex vi onto the tangent plane."""
        aligned_hi = [hi for hi in self._vert_handles.get(vi, []) if self._handle_types[hi] == HandleType.ALIGNED]
        if len(aligned_hi) < 2:
            return

        v_pos = self.vertices[vi]
        T_vectors = []
        for hi in aligned_hi:
            T_vectors.append(self.handles[hi] - v_pos)

        T_mat = np.array(T_vectors)
        try:
            _, _, Vh = np.linalg.svd(T_mat)
            normal = Vh[2]
            norm_len = np.linalg.norm(normal)
            if norm_len > 1e-8:
                normal = normal / norm_len
            else:
                return
        except Exception:
            return

        for hi in aligned_hi:
            T = self.handles[hi] - v_pos
            T_proj = T - np.dot(T, normal) * normal
            self.handles[hi] = v_pos + T_proj
            self._handle_offsets[hi] = T_proj

        # Recompute derived handles for straight edges
        if getattr(self, "_edge_straight", None):
            for ei, is_straight in enumerate(self._edge_straight):
                if is_straight:
                    va, vb = self._edges[ei]
                    self.handles[2 * ei] = self.vertices[va] + (self.vertices[vb] - self.vertices[va]) / 3.0
                    self.handles[2 * ei + 1] = self.vertices[va] + 2.0 * (self.vertices[vb] - self.vertices[va]) / 3.0
                    owner_vi = self._edges[ei][0] if (2 * ei % 2 == 0) else self._edges[ei][1]
                    self._handle_offsets[2 * ei] = self.handles[2 * ei] - self.vertices[owner_vi]
                    owner_vj = self._edges[ei][0] if ((2 * ei + 1) % 2 == 0) else self._edges[ei][1]
                    self._handle_offsets[2 * ei + 1] = self.handles[2 * ei + 1] - self.vertices[owner_vj]

        self.recompute_face_aabbs()

    def _evaluate_many(self, points):
        """`evaluate_grid` for a bake's many points: in blocks that fit the processor's cache, on
        several cores (numpy lets go of the interpreter while it calculates)."""
        if len(points) <= BAKE_BLOCK:
            return self.evaluate_grid(points)
        import os
        from concurrent.futures import ThreadPoolExecutor
        blocks = [points[i:i + BAKE_BLOCK] for i in range(0, len(points), BAKE_BLOCK)]
        first = self.evaluate_grid(blocks[0])       # alone: it fills the caches the others read
        with ThreadPoolExecutor(max(1, min(8, (os.cpu_count() or 2) - 1))) as pool:
            return np.concatenate([first, *pool.map(self.evaluate_grid, blocks[1:])])

    def _volume_on(self, zs, ys, xs):
        """(nz, ny, nx) float32 distances on the grid of these axes: exact near the surface,
        elsewhere interpolated from every BAKE_STRIDE-th point.

        A distance changes by at most 1 mm per mm, so between points `s` apart the interpolated
        value is off by less than sqrt(3) / 2 * s: a point whose value is further from 0 than
        that is on the side it says. The band kept exact is that plus two cells.
        """
        def all_points(z, y, x):
            gz, gy, gx = np.meshgrid(z, y, x, indexing="ij")
            return np.column_stack([gx.ravel(), gy.ravel(), gz.ravel()])

        axes = (zs, ys, xs)
        shape = tuple(len(a) for a in axes)
        if min(shape) <= 4 * BAKE_STRIDE:
            return np.ascontiguousarray(self._evaluate_many(all_points(*axes)).astype(np.float32).reshape(shape))
        picks = [np.unique(np.append(np.arange(0, n, BAKE_STRIDE), n - 1)) for n in shape]
        vol = self._evaluate_many(all_points(*(a[p] for a, p in zip(axes, picks)))).reshape([len(p) for p in picks])
        for k, (n, pick) in enumerate(zip(shape, picks)):       # linear along one axis at a time
            at = np.arange(n)
            hi = np.clip(np.searchsorted(pick, at), 1, len(pick) - 1)
            f = (at - pick[hi - 1]) / (pick[hi] - pick[hi - 1])
            f = f.reshape([-1 if i == k else 1 for i in range(3)])
            vol = np.take(vol, hi - 1, axis=k) * (1.0 - f) + np.take(vol, hi, axis=k) * f
        step = max(float(a[1] - a[0]) for a in axes)
        near = np.nonzero(np.abs(vol) < (0.87 * BAKE_STRIDE + 2.0) * step)
        vol = np.ascontiguousarray(vol, dtype=np.float32)
        if len(near[0]):
            vol[near] = self._evaluate_many(np.column_stack([xs[near[2]], ys[near[1]], zs[near[0]]]))
        return vol

    def _shape_digest(self, *more):
        """A digest of everything `evaluate_grid` goes by, and of the arrays `more`."""
        import hashlib
        from freecad.fields.core.fld_settings import get_cage_patch_type
        pl = self.placement
        what = hashlib.sha1(repr((
            self._face_verts, self._edges, self._edge_straight, self._edge_sharpness,
            self.sign_mode, bool(getattr(self, "simplify", False)), get_cage_patch_type(),
            None if pl is None else (pl.Base.x, pl.Base.y, pl.Base.z, *pl.Rotation.Q))).encode())
        for a in (self.vertices, self.handles, *more):
            what.update(repr(a.shape).encode() + np.ascontiguousarray(a).tobytes())
        return what.hexdigest()

    def _kept_volume(self, zs, ys, xs):
        """`_volume_on`, or what it gave for a cage of the same shape: a rebuild of the part (a
        cut, an undo, a stroke beside the cage) makes a new field of the same numbers, and a bake
        takes seconds. Read-only: it is shared."""
        key = self._shape_digest(zs, ys, xs)
        vol = _kept_volumes.pop(key, None)
        if vol is None:
            vol = self._volume_on(zs, ys, xs)
            vol.flags.writeable = False
        _kept_volumes[key] = vol            # the last used is the last to go
        while sum(v.nbytes for v in _kept_volumes.values()) > KEPT_VOLUMES_MB * 1024 * 1024:
            _kept_volumes.pop(next(iter(_kept_volumes)))
        return vol

    def bake_volume(self, resolution=None, pad_frac=0.05):
        """Bake the cage SDF onto a uniform 3D grid.

        Returns dict:
          bytes        : bytes          -- float32 distance volume, laid out (nz, ny, nx), X fastest
          nx, ny, nz   : int            -- grid point counts
          bbox_min/max : FreeCAD.Vector -- world-space bounds of the grid
          data         : np.ndarray     -- 3D numpy array of shape (nz, ny, nx)
          xs, ys, zs   : np.ndarray     -- 1D axis coordinate arrays
        """
        effective_res = resolution if resolution is not None else getattr(self, "bake_resolution", None)
        if effective_res is None:
            from freecad.fields.core.fld_settings import (
                get_voxel_grid_resolution, get_model_tolerance)
            cache_key = (None, int(get_voxel_grid_resolution()),
                         float(get_model_tolerance()), float(pad_frac))
        else:
            cache_key = (int(effective_res), None, None, float(pad_frac))
        cached = getattr(self, "_baked_volume", None)
        if cached is not None and cached.get("cache_key") == cache_key:
            return cached

        if len(self.vertices) == 0:
            return None

        bmin, bmax = self.bounding_box()
        diag = float((bmax - bmin).Length)
        pad = max(pad_frac * diag, 1.0)
        cmin = FreeCAD.Vector(bmin.x - pad, bmin.y - pad, bmin.z - pad)
        cmax = FreeCAD.Vector(bmax.x + pad, bmax.y + pad, bmax.z + pad)

        dx = max(cmax.x - cmin.x, 1e-3)
        dy = max(cmax.y - cmin.y, 1e-3)
        dz = max(cmax.z - cmin.z, 1e-3)
        longest = max(dx, dy, dz)

        from freecad.fields.core.sdf.sdf.cage_limits import (
            MAX_BAKE_RESOLUTION, check_bake_budget)

        if effective_res is None:
            from freecad.fields.core.fld_settings import (
                get_voxel_grid_resolution, get_model_tolerance)
            # C2S-021: the same ceiling the BakeResolution property gate enforces.
            # A hardcoded 384 here let VoxelGridResolution reach a grid the property
            # would refuse -- a 400x6x6 rod baked 384 wide at that setting, measured.
            cap = max(32, min(int(get_voxel_grid_resolution()), MAX_BAKE_RESOLUTION))
            target_cell = max(MIN_BAKE_CELL_MM, float(get_model_tolerance()))
            resolution = max(32, min(cap, int(round(longest / target_cell))))

            budget_voxels = BAKE_MEMORY_BUDGET_MB * 1024 * 1024 // 4
            step = longest / max(1, resolution - 1)
            nx = max(8, int(round(dx / step)) + 1)
            ny = max(8, int(round(dy / step)) + 1)
            nz = max(8, int(round(dz / step)) + 1)
            total_voxels = nx * ny * nz

            if total_voxels > budget_voxels and resolution > 32:
                scale = (budget_voxels / total_voxels) ** (1.0 / 3.0)
                resolution = max(32, int(resolution * scale))
                step = longest / max(1, resolution - 1)
                nx = max(8, int(round(dx / step)) + 1)
                ny = max(8, int(round(dy / step)) + 1)
                nz = max(8, int(round(dz / step)) + 1)
                while (nx * ny * nz) > budget_voxels and resolution > 32:
                    resolution -= 1
                    step = longest / max(1, resolution - 1)
                    nx = max(8, int(round(dx / step)) + 1)
                    ny = max(8, int(round(dy / step)) + 1)
                    nz = max(8, int(round(dz / step)) + 1)
        else:
            resolution = effective_res

        step = longest / max(1, resolution - 1)
        nx = max(8, int(round(dx / step)) + 1)
        ny = max(8, int(round(dy / step)) + 1)
        nz = max(8, int(round(dz / step)) + 1)

        # Both paths, on the grid actually about to be built, before a single
        # array is allocated. The automatic path was previously unchecked (C2S-021).
        check_bake_budget(resolution=resolution, total_voxels=nx * ny * nz,
                          operation="Cage bake")

        xs = np.linspace(cmin.x, cmax.x, nx)
        ys = np.linspace(cmin.y, cmax.y, ny)
        zs = np.linspace(cmin.z, cmax.z, nz)

        vol = self._kept_volume(zs, ys, xs)

        baked = {
            "nx": nx,
            "ny": ny,
            "nz": nz,
            "bbox_min": cmin,
            "bbox_max": cmax,
            "bytes": vol.tobytes(),
            "data": vol,
            "xs": xs,
            "ys": ys,
            "zs": zs,
            "requested_resolution": effective_res,
            "cache_key": cache_key,
        }
        self._baked_volume = baked
        return baked

    def texture3d_key(self):
        """Cheap identity: no allocation, no copy. Bumps with geometry_version."""
        if len(self.vertices) == 0:
            return None
        return f"cage_{self.field_uid}_{getattr(self, 'geometry_version', 0)}_{self._bake_setting()}"

    def texture3d_content_key(self):
        """The same for two cages of the same shape and bake setting."""
        return f"cage_{self._shape_digest()}_{self._bake_setting()}" if len(self.vertices) else None

    def _bake_setting(self):
        res = getattr(self, "bake_resolution", None)
        if res is None:
            from freecad.fields.core.fld_settings import (
                get_voxel_grid_resolution, get_model_tolerance)
            res = f"auto{int(get_voxel_grid_resolution())}_{float(get_model_tolerance()):g}"
        return res

    def texture3d_data(self):
        """3D texture payload for the volume bake: R32F distance grid."""
        baked = self.bake_volume(resolution=getattr(self, "bake_resolution", None))
        if not baked:
            return None
        return {
            "nx": baked["nx"],
            "ny": baked["ny"],
            "nz": baked["nz"],
            "fmt": "r32f",
            "bytes": baked["bytes"],
            "uniforms": {
                "cmin": ("vec3", (baked["bbox_min"].x, baked["bbox_min"].y, baked["bbox_min"].z)),
                "cmax": ("vec3", (baked["bbox_max"].x, baked["bbox_max"].y, baked["bbox_max"].z)),
                "cres": ("vec3", (float(baked["nx"]), float(baked["ny"]), float(baked["nz"]))),
            },
        }

    def to_glsl(self, ctx, point_var="p"):
        if len(self.vertices) == 0:
            return "1e30"

        # Pass placeholder uniform values; the renderer updates uniforms per frame
        # from texture3d_data(). Avoid forcing an early volume bake at compile time.
        tex_name = ctx.sampler3d("cage", provider=self)
        u_cmin = ctx.uniform("vec3", [0.0, 0.0, 0.0], name="cmin")
        u_cmax = ctx.uniform("vec3", [1.0, 1.0, 1.0], name="cmax")
        u_cres = ctx.uniform("vec3", [8.0, 8.0, 8.0], name="cres")
        ctx.sampler3d_uniform(tex_name, "cmin", u_cmin)
        ctx.sampler3d_uniform(tex_name, "cmax", u_cmax)
        ctx.sampler3d_uniform(tex_name, "cres", u_cres)

        func_name = ctx.get_unique_name("cage_lookup")
        helper_body = f"""
float {func_name}(vec3 p) {{
    // Outside the baked box: from its nearest point c the cage lies at a right angle or more to
    // the way here, so its distance is at least the hypotenuse of the two. The way to c alone is
    // nearly nothing beside the box, and a coarse voxel there took the box's side for a surface.
    vec3 c = clamp(p, {u_cmin}, {u_cmax});
    vec3 uvw = (c - {u_cmin}) / max({u_cmax} - {u_cmin}, vec3(1e-6));
    // Trilinear: map node [0, 1] to texel center [(0.5)/res, (res-0.5)/res]
    vec3 uvw_tex = (uvw * ({u_cres} - vec3(1.0)) + vec3(0.5)) / {u_cres};
    vec3 clamped_uvw = clamp(uvw_tex, vec3(0.5) / {u_cres}, ({u_cres} - vec3(0.5)) / {u_cres});
    float d = texture({tex_name}, clamped_uvw).r, away = length(p - c);
    return (away > 0.0) ? length(vec2(away, max(d, 0.0))) : d;
}}
"""
        ctx.add_custom_helper(func_name, helper_body)
        return f"{func_name}({point_var})"





def rebuild_handles_and_types(old_field, new_topo, vertex_map=None):
    """Rebuilds handles and handle_types arrays after a topology change.
    Matches new edges to old edges to preserve existing handle positions.
    """
    if vertex_map is None:
        vertex_map = lambda v: v
        
    new_edges = new_topo.edges
    n_edges = len(new_edges)
    new_handles = np.zeros((2*n_edges, 3), dtype=np.float64)
    new_types = [1] * (2*n_edges)  # Default LINKED = 1
    
    # Build a map from frozenset of old endpoints to old edge index
    old_edges_map = {}
    for old_ei, (vi, vj) in enumerate(old_field._edges):
        old_edges_map[frozenset((vi, vj))] = (old_ei, vi, vj)
        
    for new_ei, (vi, vj) in enumerate(new_edges):
        key = frozenset((vertex_map(vi), vertex_map(vj)))
        if key in old_edges_map:
            old_ei, old_vi, old_vj = old_edges_map[key]
            h0 = old_field.handles[2*old_ei]
            h1 = old_field.handles[2*old_ei+1]
            ht0 = old_field._handle_types[2*old_ei]
            ht1 = old_field._handle_types[2*old_ei+1]
            
            # Check orientation
            if vertex_map(vi) == old_vi:
                # Same direction
                h0_shifted = h0 + (new_topo.vertices[vi].pos - old_field.vertices[old_vi])
                h1_shifted = h1 + (new_topo.vertices[vj].pos - old_field.vertices[old_vj])
                new_handles[2*new_ei] = h0_shifted
                new_handles[2*new_ei+1] = h1_shifted
                new_types[2*new_ei] = ht0
                new_types[2*new_ei+1] = ht1
            else:
                # Reversed direction
                h0_shifted = h0 + (new_topo.vertices[vi].pos - old_field.vertices[old_vj])
                h1_shifted = h1 + (new_topo.vertices[vj].pos - old_field.vertices[old_vi])
                new_handles[2*new_ei] = h1_shifted
                new_handles[2*new_ei+1] = h0_shifted
                new_types[2*new_ei] = ht1
                new_types[2*new_ei+1] = ht0
        else:
            # New edge: initialize handles at 1/3 and 2/3
            pos_i = new_topo.vertices[vi].pos
            pos_j = new_topo.vertices[vj].pos
            new_handles[2*new_ei] = pos_i + (pos_j - pos_i) / 3.0
            new_handles[2*new_ei+1] = pos_i + (pos_j - pos_i) * 2.0 / 3.0
            new_types[2*new_ei] = 1      # LINKED
            new_types[2*new_ei+1] = 1    # LINKED

    return new_handles, new_types


def remap_handle_displacements(old_edges, old_handle_disp, new_edges, vertex_map=None):
    """Carry per-edge handle DISPLACEMENTS across a topology change.

    For a deform cage the topology (and thus new_edges' vertex positions) lives
    in the REST frame while the field's handles live in the CURRENT, deformed
    frame. rebuild_handles_and_types reconstructs absolute handle positions by
    shifting the old handle by (new_rest_pos - old_current_pos), which is correct
    only for the single-frame patch cage. For the deform cage that mixes frames
    and leaks the vertex displacement into the handle displacement
    (disp_h -> old_disp_h - old_disp_v), detonating the cage into spikes on the
    second edit (the first is harmless because an identity cage has disp_v == 0).

    Preserve the frame-independent handle displacement instead: matched edges
    keep their old displacement (orientation-aware), brand-new edges get zero
    (their handle sits at the rest 1/3, 2/3 position). Caller reconstructs
    curr_handles = rest_handles + this.
    """
    if vertex_map is None:
        vertex_map = lambda v: v
    old_map = {}
    for oe, (a, b) in enumerate(old_edges):
        old_map[frozenset((a, b))] = (oe, a, b)
    disp = np.zeros((2 * len(new_edges), 3), dtype=np.float64)
    for ne, (vi, vj) in enumerate(new_edges):
        a, b = vertex_map(vi), vertex_map(vj)
        hit = old_map.get(frozenset((a, b)))
        if hit is None:
            continue  # new edge -> zero handle displacement
        oe, oa, ob = hit
        if a == oa:
            disp[2 * ne]     = old_handle_disp[2 * oe]
            disp[2 * ne + 1] = old_handle_disp[2 * oe + 1]
        else:  # edge stored in reversed orientation -> swap the two handles
            disp[2 * ne]     = old_handle_disp[2 * oe + 1]
            disp[2 * ne + 1] = old_handle_disp[2 * oe]
    return disp
