# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/mesh/hermite_data.py

`HermiteData`: what Dual Contouring knows about the surface where it crosses the grid.
The mesher builds one per call and hands it to the caller's `on_hermite` callback; the
mesher keeps no reference. It is never cached or saved.
"""
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class HermiteData:
    """One row per grid edge that contributed to a QEF, as a structure of arrays.

    Attributes:
        edge_keys: (E, 4) int64, `(ix, iy, iz, axis)`: the edge starts at grid node
            (ix, iy, iz), counted from the octree origin in cells, and runs one cell along
            axis 0 = X, 1 = Y, 2 = Z. Unique per row.
        points: (E, 3) float64, the crossing point on that edge.
        normals: (E, 3) float64, the unit field gradient at that point.

    An edge whose gradient vanished at the crossing has no row (the QEF skips it too).
    """
    edge_keys: np.ndarray
    points: np.ndarray
    normals: np.ndarray

    def __len__(self) -> int:
        return len(self.edge_keys)

    @classmethod
    def from_parts(cls, parts) -> "HermiteData":
        """Concatenate `(edge_keys, points, normals)` chunks; no chunks gives empty arrays."""
        if not parts:
            return cls(np.zeros((0, 4), dtype=np.int64), np.zeros((0, 3), dtype=np.float64),
                       np.zeros((0, 3), dtype=np.float64))
        keys, points, normals = zip(*parts)
        return cls(np.concatenate(keys), np.concatenate(points), np.concatenate(normals))
