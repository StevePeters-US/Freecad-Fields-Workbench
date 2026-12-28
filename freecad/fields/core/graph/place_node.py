# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""``place_2d``: flip, rotate and move every wire of a Layer Stack, as a generator places its outline."""

from __future__ import annotations

import math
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
from .generator_node import _require_part_and_vector, lazy_make_compound
from .layer_stack import LayerSlice, LayerStack, cut_score_outputs
from .transform_node import _require_freecad


def _place_matrix(transform: dict[str, Any]) -> Any:
    """Return the rotate-about-Z-then-move matrix for ``transform`` (``FreeCAD.Matrix``)."""
    fc = _require_freecad()
    mat = fc.Matrix()
    if transform["angle_deg"] != 0.0:
        mat.rotateZ(math.radians(transform["angle_deg"]))
    if transform["pos_x"] != 0.0 or transform["pos_y"] != 0.0:
        mat.move(transform["pos_x"], transform["pos_y"], 0.0)
    return mat


def _place_items(
    items: tuple[Any, ...],
    vector_ctor: Any,
    transform: dict[str, Any],
    mat: Any,
) -> list[Any]:
    """Return the wires of ``items`` transformed as shapes; a wire that fails raises ``DesignGraphError``."""
    out: list[Any] = []
    origin = vector_ctor(0.0, 0.0, 0.0)
    for item in items:
        wires = getattr(item, "Wires", None)
        if not wires:
            fld_logger.debug("[Place2DNode] An item has no wires; kept as it was.")
            out.append(item)
            continue
        for wire in wires:
            try:
                placed = wire
                if transform["flip_x"]:
                    placed = placed.mirror(origin, vector_ctor(1.0, 0.0, 0.0))
                if transform["flip_y"]:
                    placed = placed.mirror(origin, vector_ctor(0.0, 1.0, 0.0))
                # copy=True bakes the move into the geometry (Placement stays identity).
                placed = placed.transformed(mat, copy=True)
            except Exception as exc:
                fld_logger.error(f"[Place2DNode] Could not transform a wire: {exc}")
                raise DesignGraphError(f"Place could not transform a wire: {exc}") from exc
            out.append(placed)
    return out


@register_design_node
class Place2DNode(DesignNode):
    """Flip, rotate (degrees) and move (mm) every wire of the incoming layers."""

    node_type = "place_2d"
    title = QT_TRANSLATE_NOOP("Place2DNode", "Place")
    category = QT_TRANSLATE_NOOP("Place2DNode", "Transform")
    inputs = (SocketDef("Layers", SocketType.LAYERS),)
    outputs = (
        SocketDef("Cut", SocketType.SHAPE),
        SocketDef("Score", SocketType.SHAPE),
        SocketDef("Layers", SocketType.LAYERS),
    )
    default_params: dict[str, Any] = {
        "pos_x": 0.0,
        "pos_y": 0.0,
        "angle_deg": 0.0,
        "flip_x": False,
        "flip_y": False,
    }
    param_inputs = ("pos_x", "pos_y", "angle_deg", "flip_x", "flip_y")

    @classmethod
    def param_specs(cls) -> dict[str, dict[str, Any]]:
        """Return card hints matching the generator panel's placement rows."""
        return {
            "pos_x": {"kind": "float", "label": "Position X", "min": -1e6, "max": 1e6, "step": 1.0,
                      "tooltip": "Move along X in mm."},
            "pos_y": {"kind": "float", "label": "Position Y", "min": -1e6, "max": 1e6, "step": 1.0,
                      "tooltip": "Move along Y in mm."},
            "angle_deg": {"kind": "float", "label": "Angle", "min": -1e6, "max": 1e6, "step": 5.0,
                          "tooltip": "Rotation in degrees."},
            "flip_x": {"kind": "bool", "label": "Flip X", "tooltip": "Mirror left to right."},
            "flip_y": {"kind": "bool", "label": "Flip Y", "tooltip": "Mirror top to bottom."},
        }

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Flip, rotate and move every wire of ``inputs["Layers"]``; slice roles are kept."""
        if "Layers" not in inputs:
            raise DesignGraphError("Place has nothing wired.")
        stack = inputs["Layers"]
        if stack is None:
            empty = LayerStack(slices=(), flat=None)
            return {"Cut": None, "Score": None, "Layers": empty}
        if not isinstance(stack, LayerStack):
            raise DesignGraphError("Place has nothing wired.")
        transform = {
            "angle_deg": float(params.get("angle_deg", 0.0)),
            "pos_x": float(params.get("pos_x", 0.0)),
            "pos_y": float(params.get("pos_y", 0.0)),
            "flip_x": bool(params.get("flip_x", False)),
            "flip_y": bool(params.get("flip_y", False)),
        }
        if (
            transform["angle_deg"] == 0.0
            and transform["pos_x"] == 0.0
            and transform["pos_y"] == 0.0
            and not transform["flip_x"]
            and not transform["flip_y"]
        ):
            return {**cut_score_outputs(stack, lazy_make_compound(ctx), per_slice=False), "Layers": stack}
        part, vector_ctor = _require_part_and_vector(ctx)
        mat = _place_matrix(transform)
        slices: list[LayerSlice] = []
        all_wires: list[Any] = []
        for item in stack.slices:
            cut = tuple(_place_items(item.cut, vector_ctor, transform, mat))
            score = tuple(_place_items(item.score, vector_ctor, transform, mat))
            slices.append(LayerSlice(role=item.role, cut=cut, score=score))
            all_wires.extend(cut)
            all_wires.extend(score)
        if not all_wires:
            return {**cut_score_outputs(stack, part.makeCompound, per_slice=False), "Layers": stack}
        flat = all_wires[0] if len(all_wires) == 1 else part.makeCompound(all_wires)
        placed = LayerStack(slices=tuple(slices), flat=flat)
        return {**cut_score_outputs(placed, part.makeCompound, per_slice=False), "Layers": placed}
