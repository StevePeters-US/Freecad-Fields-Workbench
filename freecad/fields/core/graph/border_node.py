# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""``border_2d``: an offset border around every cut wire of a Layer Stack."""

from __future__ import annotations

from typing import Any

from .design_node import QT_TRANSLATE_NOOP
from .design_node import (
    DesignGraphContext,
    DesignGraphError,
    DesignNode,
    SocketDef,
    SocketType,
    register_design_node,
)
from .generator_node import _BORDER_JOIN_TO_OCC, _require_part_and_vector, lazy_make_compound, offset_wire_2d
from .layer_stack import LayerSlice, LayerStack, cut_score_outputs

_THRESHOLD_MM = 1e-6


@register_design_node
class Border2DNode(DesignNode):
    """Add a second outline, offset by ``border_offset_mm``, around every cut wire."""

    node_type = "border_2d"
    title = QT_TRANSLATE_NOOP("Border2DNode", "Border")
    category = QT_TRANSLATE_NOOP("Border2DNode", "Modify")
    inputs = (SocketDef("Layers", SocketType.LAYERS),)
    outputs = (
        SocketDef("Cut", SocketType.SHAPE),
        SocketDef("Score", SocketType.SHAPE),
        SocketDef("Layers", SocketType.LAYERS),
    )
    default_params: dict[str, Any] = {"border_offset_mm": 0.0, "border_join": "miter"}
    param_inputs = ("border_offset_mm", "border_join")

    @classmethod
    def param_specs(cls) -> dict[str, dict[str, Any]]:
        """Return card hints for the two settings."""
        return {
            "border_offset_mm": {
                "kind": "float",
                "label": "Border offset",
                "min": -1e6,
                "max": 1e6,
                "step": 0.5,
                "tooltip": "Distance in mm of a second outline around each cut outline; 0 adds none.",
            },
            "border_join": {
                "kind": "combo",
                "label": "Border join",
                "choices": list(_BORDER_JOIN_TO_OCC),
                "tooltip": "Corner style of the border offset: round or miter (squared).",
            },
        }

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Offset every cut wire of ``inputs["Layers"]``; score wires get no border."""
        stack = inputs.get("Layers")
        if not isinstance(stack, LayerStack):
            raise DesignGraphError("Border has nothing wired.")
        offset = float(params.get("border_offset_mm", 0.0) or 0.0)
        if abs(offset) < _THRESHOLD_MM:
            return {**cut_score_outputs(stack, lazy_make_compound(ctx), per_slice=False), "Layers": stack}
        raw_join = params.get("join_type")
        if raw_join is None:
            raw_join = params.get("border_join", "miter")
        join = str(raw_join or "miter")
        part, _vector_ctor = _require_part_and_vector(ctx)

        slices: list[LayerSlice] = []
        originals: list[Any] = []
        borders: list[Any] = []
        for item in stack.slices:
            cut: list[Any] = []  # each wire, then its border (the order the old generator node gave)
            for shape in item.cut:
                cut.append(shape)
                for wire in getattr(shape, "Wires", None) or ():
                    border = offset_wire_2d(wire, offset, join=join)
                    if border is not None:
                        cut.append(border)
                        borders.append(border)
            slices.append(LayerSlice(role=item.role, cut=tuple(cut), score=item.score))
            originals.extend(item.cut)
            originals.extend(item.score)
        shapes = originals + borders
        if not shapes:
            return {**cut_score_outputs(stack, part.makeCompound, per_slice=False), "Layers": stack}
        flat = shapes[0] if len(shapes) == 1 else part.makeCompound(shapes)
        bordered = LayerStack(slices=tuple(slices), flat=flat)
        return {**cut_score_outputs(bordered, part.makeCompound, per_slice=False), "Layers": bordered}
