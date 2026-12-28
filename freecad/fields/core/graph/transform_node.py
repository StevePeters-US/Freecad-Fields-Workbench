# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""2D XY transform node (translate, Z-rotate, XY-scale)."""

from __future__ import annotations

import math
import sys
from typing import Any

from .. import fld_logger
from .design_node import QT_TRANSLATE_NOOP
from .design_node import (
    DesignGraphContext,
    DesignGraphError,
    DesignNode,
    SocketDef,
    SocketType,
    register_design_node,
)


def _require_freecad() -> Any:
    """Return the ``FreeCAD`` module or raise ``DesignGraphError``."""
    fc = sys.modules.get("FreeCAD")
    if fc is None:
        try:
            import FreeCAD as fc  # type: ignore[import-not-found]
        except ImportError as exc:
            fld_logger.error(f"[Transform2DNode] FreeCAD import failed: {exc}")
            raise DesignGraphError("FreeCAD is not available.") from exc
    return fc


@register_design_node
class Transform2DNode(DesignNode):
    """Apply 2D translation, Z-axis rotation, and XY scaling to a ``Part.Shape``."""

    node_type = "transform_2d"
    title = QT_TRANSLATE_NOOP("Transform2DNode", "Transform 2D")
    category = QT_TRANSLATE_NOOP("Transform2DNode", "Transform")
    inputs = (SocketDef("Shape", SocketType.SHAPE),)
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {
        "tx": 0.0,
        "ty": 0.0,
        "angle_deg": 0.0,
        "scale_x": 1.0,
        "scale_y": 1.0,
        "pivot_x": 0.0,
        "pivot_y": 0.0,
    }
    param_inputs = ("tx", "ty", "angle_deg", "scale_x", "scale_y", "pivot_x", "pivot_y")

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return the transformed ``Part.Shape`` (or ``None`` when unwired)."""
        shape = inputs.get("Shape")
        if shape is None:
            return {"Shape": None}

        try:
            tx = float(params.get("tx", 0.0))
            ty = float(params.get("ty", 0.0))
            angle_deg = float(params.get("angle_deg", 0.0))
            scale_x = float(params.get("scale_x", 1.0))
            scale_y = float(params.get("scale_y", 1.0))
            pivot_x = float(params.get("pivot_x", 0.0))
            pivot_y = float(params.get("pivot_y", 0.0))
        except (KeyError, TypeError, ValueError) as exc:
            fld_logger.debug(f"[Transform2DNode] Invalid parameters: {exc}")
            raise DesignGraphError(f"Invalid transform parameters: {exc}") from exc

        if scale_x == 0.0 or scale_y == 0.0:
            raise DesignGraphError("Transform scale_x and scale_y must be non-zero.")

        fc = _require_freecad()
        mat = fc.Matrix()
        if pivot_x != 0.0 or pivot_y != 0.0:
            mat.move(-pivot_x, -pivot_y, 0.0)
        if scale_x != 1.0 or scale_y != 1.0:
            # Z follows X for a uniform 2D scale so OCC sees a uniform scale and keeps exact
            # lines/arcs; shapes are on Z=0, so the Z factor has no geometric effect.
            scale_z = scale_x if scale_x == scale_y else 1.0
            mat.scale(scale_x, scale_y, scale_z)
        if angle_deg != 0.0:
            mat.rotateZ(math.radians(angle_deg))
        if pivot_x != 0.0 or pivot_y != 0.0:
            mat.move(pivot_x, pivot_y, 0.0)
        if tx != 0.0 or ty != 0.0:
            mat.move(tx, ty, 0.0)

        try:
            # copy=True bakes rigid moves/rotations into the geometry instead of a
            # TopLoc_Location, which Part::Feature would drop during recompute.
            transformed = shape.transformed(mat, copy=True, checkScale=True)
        except Exception as exc:
            fld_logger.error(f"[Transform2DNode] Transform failed: {exc}")
            raise DesignGraphError(f"Transform failed: {exc}") from exc

        return {"Shape": transformed}
