# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""``noise_2d``: organic deform noise on the wires of a Layer Stack."""

from __future__ import annotations

from typing import Any

from .. import fld_logger
from ..sdf.sdf2d.deform_noise import NOISE_TYPES, DeformNoiseSpec, deform_polyline
from .design_node import QT_TRANSLATE_NOOP
from .design_node import (
    DesignGraphContext,
    DesignGraphError,
    DesignNode,
    SocketDef,
    SocketType,
    register_design_node,
)
from .generator_node import _build_wire, _require_part_and_vector, lazy_make_compound
from .layer_stack import LayerSlice, LayerStack, cut_score_outputs
from .wire_points import wire_to_points


def _deform_wire(wire: Any, spec: DeformNoiseSpec, part: Any, vector_ctor: Any) -> Any:
    """Return ``wire`` deformed by ``spec``, or ``wire`` itself when it cannot be rebuilt."""
    try:
        pts, closed = wire_to_points(wire)
    except Exception as exc:
        fld_logger.debug(f"[Noise2DNode] Could not read a wire; kept as it was: {exc}")
        return wire
    if len(pts) < 2:
        return wire
    rebuilt = _build_wire(part, vector_ctor, deform_polyline(pts, spec, closed=closed))
    if rebuilt is None:
        fld_logger.debug("[Noise2DNode] A wire failed to rebuild; kept as it was.")
        return wire
    return rebuilt


@register_design_node
class Noise2DNode(DesignNode):
    """Roughen every wire of the incoming layers with organic noise, in millimetres."""

    node_type = "noise_2d"
    title = QT_TRANSLATE_NOOP("Noise2DNode", "Noise")
    category = QT_TRANSLATE_NOOP("Noise2DNode", "Deform")
    inputs = (SocketDef("Layers", SocketType.LAYERS),)
    outputs = (
        SocketDef("Cut", SocketType.SHAPE),
        SocketDef("Score", SocketType.SHAPE),
        SocketDef("Layers", SocketType.LAYERS),
    )
    default_params: dict[str, Any] = {
        "noise_type": "none",
        "noise_strength": 0.0,
        "noise_scale": 20.0,
        "noise_seed": 0,
        "noise_octaves": 1,
        "noise_roughness": 0.5,
    }
    param_inputs = (
        "noise_type",
        "noise_strength",
        "noise_scale",
        "noise_seed",
        "noise_octaves",
        "noise_roughness",
    )

    @classmethod
    def param_specs(cls) -> dict[str, dict[str, Any]]:
        """Return card hints; ranges match the generator panel's Deform Noise group."""
        return {
            "noise_type": {
                "kind": "combo",
                "label": "Noise type",
                "choices": list(NOISE_TYPES),
                "tooltip": "Roughens the outline with this noise; none leaves it clean.",
            },
            "noise_strength": {
                "kind": "float",
                "label": "Strength",
                "min": 0.0,
                "max": 50.0,
                "step": 0.5,
                "tooltip": "Maximum displacement distance in mm.",
            },
            "noise_scale": {
                "kind": "float",
                "label": "Scale",
                "min": 0.1,
                "max": 200.0,
                "step": 5.0,
                "tooltip": "Size of the noise features in mm (smaller is tighter).",
            },
            "noise_seed": {
                "kind": "int",
                "label": "Seed",
                "min": 0,
                "max": 2**31 - 1,
                "tooltip": "Different seeds give different wobbles.",
            },
            "noise_octaves": {
                "kind": "int",
                "label": "Octaves",
                "min": 1,
                "max": 4,
                "tooltip": "Layers of finer detail (1 is smooth, 2 to 4 is rougher).",
            },
            "noise_roughness": {
                "kind": "float",
                "label": "Roughness",
                "min": 0.1,
                "max": 0.9,
                "step": 0.1,
                "tooltip": "How much each finer layer adds.",
            },
        }

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Deform every wire of ``inputs["Layers"]``; pass it through when noise is off."""
        stack = inputs.get("Layers")
        if not isinstance(stack, LayerStack):
            raise DesignGraphError("Noise has nothing wired.")
        noise_type = str(params.get("noise_type", "none") or "none")
        strength = float(params.get("noise_strength", 0.0))
        if noise_type == "none" or strength <= 0.0:
            return {**cut_score_outputs(stack, lazy_make_compound(ctx), per_slice=False), "Layers": stack}

        spec = DeformNoiseSpec(
            noise_type=noise_type,
            strength_mm=strength,
            scale_mm=float(params.get("noise_scale", 20.0)),
            seed=int(params.get("noise_seed", 0)),
            octaves=int(params.get("noise_octaves", 1)),
            roughness=float(params.get("noise_roughness", 0.5)),
        )
        part, vector_ctor = _require_part_and_vector(ctx)

        def deform_items(items: tuple[Any, ...]) -> tuple[Any, ...]:
            out: list[Any] = []
            for item in items:
                wires = getattr(item, "Wires", None)
                if not wires:
                    out.append(item)
                    continue
                out.extend(_deform_wire(w, spec, part, vector_ctor) for w in wires)
            return tuple(out)

        slices: list[LayerSlice] = []
        all_wires: list[Any] = []
        for item in stack.slices:
            cut = deform_items(item.cut)
            score = deform_items(item.score)
            slices.append(LayerSlice(role=item.role, cut=cut, score=score))
            all_wires.extend(cut)
            all_wires.extend(score)
        if not all_wires:
            return {**cut_score_outputs(stack, part.makeCompound, per_slice=False), "Layers": stack}
        flat = all_wires[0] if len(all_wires) == 1 else part.makeCompound(all_wires)
        deformed = LayerStack(slices=tuple(slices), flat=flat)
        return {**cut_score_outputs(deformed, part.makeCompound, per_slice=False), "Layers": deformed}
