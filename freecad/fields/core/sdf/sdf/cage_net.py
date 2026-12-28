# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""CageNet value object: single source of truth for cage control net geometry and topology."""
from dataclasses import dataclass
from typing import List, Tuple, Optional
import numpy as np


@dataclass
class CageNet:
    vertices: np.ndarray        # (Nv, 3) float64
    handles: np.ndarray         # (Nh, 3) float64
    face_verts: List[List[int]] # per-face vertex index lists
    edges: List[Tuple[int, int]]# (Ne, 2) vertex index pairs
    handle_types: List[int]     # (Nh,) int HandleType
    edge_straight: List[bool]   # (Ne,) bool
    edge_sharpness: Optional[List[float]] = None # (Ne,) float
    rest_vertices: Optional[np.ndarray] = None # (Nv, 3) float64
    rest_handles: Optional[np.ndarray] = None  # (Nh, 3) float64
    displacements: Optional[np.ndarray] = None # (Nv+Nh, 3) float64
    source: Optional[object] = None
    placement: Optional[object] = None

    @property
    def face_verts_flat(self) -> List[int]:
        return [v for f in self.face_verts for v in f]

    def __getitem__(self, key: str):
        if hasattr(self, key):
            return getattr(self, key)
        raise KeyError(key)

    def __contains__(self, key) -> bool:
        # Required, not optional. Defining __getitem__ without this makes
        # `"vertices" in net` fall back to the old iteration protocol, which
        # calls __getitem__(0) and raises TypeError instead of returning a
        # bool -- from a line that looks nothing like the cause.
        return isinstance(key, str) and hasattr(self, key)

    def get(self, key: str, default=None):
        return getattr(self, key, default)

    @property
    def face_sizes(self) -> List[int]:
        return [len(f) for f in self.face_verts]

    @property
    def control_points(self) -> np.ndarray:
        """Vertices then handles -- the order obj.Points is stored in."""
        if self.handles is not None and len(self.handles) > 0:
            return np.vstack([self.vertices, self.handles])
        return self.vertices.copy()

    @classmethod
    def from_field(cls, field) -> "CageNet":
        """Extract a CageNet from an SdfCageField or SdfCageDeformField."""
        is_deform = hasattr(field, "rest_vertices")
        sharp = list(getattr(field, "_edge_sharpness", []))
        if len(sharp) != len(field._edges):
            sharp = [0.0] * len(field._edges)
        return cls(
            vertices=field.vertices.copy(),
            handles=field.handles.copy(),
            face_verts=[list(f) for f in field._face_verts],
            edges=list(field._edges),
            handle_types=list(getattr(field, "_handle_types", [])),
            edge_straight=list(getattr(field, "_edge_straight", [])),
            edge_sharpness=sharp,
            rest_vertices=field.rest_vertices.copy() if is_deform else field.vertices.copy(),
            rest_handles=field.rest_handles.copy() if is_deform else field.handles.copy(),
            displacements=getattr(field, "displacements", None),
            source=getattr(field, "source", field),
            placement=getattr(field, "placement", None),
        )

    def to_field(self, source=None, placement=None, mvc_rest_verts=None, mvc_tris=None):
        """Construct an SdfCageDeformField or SdfCageField from this net."""
        if source is not None:
            from freecad.fields.core.sdf.sdf.cage_deform import SdfCageDeformField
            return SdfCageDeformField(
                source=source,
                vertices=self.vertices,
                handles=self.handles,
                face_verts=self.face_verts,
                edges=self.edges,
                handle_types=self.handle_types,
                edge_straight=self.edge_straight,
                edge_sharpness=self.edge_sharpness,
                rest_vertices=self.rest_vertices,
                rest_handles=self.rest_handles,
                displacements=self.displacements,
                placement=placement,
                mvc_rest_verts=mvc_rest_verts,
                mvc_tris=mvc_tris,
            )
        else:
            from freecad.fields.core.sdf.sdf.cage import SdfCageField
            return SdfCageField(
                vertices=self.vertices,
                handles=self.handles,
                face_verts=self.face_verts_flat,
                face_sizes=self.face_sizes,
                edges=self.edges,
                placement=placement,
                handle_types=self.handle_types,
                edge_sharpness=self.edge_sharpness,
            )
