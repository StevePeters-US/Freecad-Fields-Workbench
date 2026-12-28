# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""``slice_filter_2d``: keep chosen slices and geometry roles of a Layer Stack."""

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
from .generator_node import (
    PLACEMENT_SPECS,
    check_geometry_role,
    lazy_make_compound,
    select_layer_indices,
)
from .layer_stack import LayerSlice, LayerStack, cut_score_outputs


@register_design_node
class SliceFilter2DNode(DesignNode):
    """Keep the slices ``layer_slice`` picks, and only the cut or score wires ``geometry_role`` picks."""

    node_type = "slice_filter_2d"
    title = QT_TRANSLATE_NOOP("SliceFilter2DNode", "Slice Filter")
    category = QT_TRANSLATE_NOOP("SliceFilter2DNode", "Modify")
    inputs = (SocketDef("Layers", SocketType.LAYERS),)
    outputs = (
        SocketDef("Cut", SocketType.SHAPE),
        SocketDef("Score", SocketType.SHAPE),
        SocketDef("Layers", SocketType.LAYERS),
    )
    default_params: dict[str, Any] = {"layer_slice": "all", "geometry_role": "all"}
    param_inputs = ("layer_slice", "geometry_role")

    @classmethod
    def param_specs(cls) -> dict[str, dict[str, Any]]:
        """Return card hints, shared with the generator node's placement rows."""
        return {key: dict(PLACEMENT_SPECS[key]) for key in ("layer_slice", "geometry_role")}

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Filter ``inputs["Layers"]`` by slice and geometry role."""
        stack = inputs.get("Layers")
        if not isinstance(stack, LayerStack):
            raise DesignGraphError("Slice Filter has nothing wired.")
        layer_slice = params.get("layer_slice", "all")
        role = check_geometry_role(params.get("geometry_role", "all") or "all")
        picked = select_layer_indices(list(stack.roles()), layer_slice)
        if role == "all" and picked == list(range(len(stack.slices))):
            return {**cut_score_outputs(stack, lazy_make_compound(ctx), per_slice=False), "Layers": stack}
        keep_cut = role in ("all", "cut")
        keep_score = role in ("all", "score")
        slices: list[LayerSlice] = []
        wires: list[Any] = []
        for index in picked:
            item = stack.slices[index]
            cut = item.cut if keep_cut else ()
            score = item.score if keep_score else ()
            slices.append(LayerSlice(role=item.role, cut=cut, score=score))
            wires.extend(cut)
            wires.extend(score)
        if not wires:
            raise DesignGraphError(
                f"Slice Filter left nothing (layer_slice={layer_slice!r}, geometry_role={role!r})."
            )
        make_compound = lazy_make_compound(ctx)
        flat = wires[0] if len(wires) == 1 else make_compound(wires)
        filtered = LayerStack(slices=tuple(slices), flat=flat)
        return {**cut_score_outputs(filtered, make_compound, per_slice=False), "Layers": filtered}
