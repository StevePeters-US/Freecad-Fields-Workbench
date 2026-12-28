# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Layer Stack operation nodes: pick one slice out of a stack."""

from __future__ import annotations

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
from .layer_stack import LayerStack, select_slice


def _require_part() -> Any:
    """Return the ``Part`` module or raise ``DesignGraphError``."""
    module = sys.modules.get("Part")
    if module is None:
        try:
            import Part as module  # type: ignore[import-not-found]
        except ImportError as exc:
            fld_logger.error(f"[LayerSliceNode] Part import failed: {exc}")
            raise DesignGraphError("FreeCAD Part module is not available.") from exc
    return module


@register_design_node
class LayerSliceNode(DesignNode):
    """Pick one slice of a Layer Stack by role or index."""

    node_type = "layer_slice"
    title = QT_TRANSLATE_NOOP("LayerSliceNode", "Layer Slice")
    display_name = QT_TRANSLATE_NOOP("LayerSliceNode", "Layer Slice")
    category = QT_TRANSLATE_NOOP("LayerSliceNode", "Modify")
    inputs = (SocketDef("Layers", SocketType.LAYERS),)
    outputs = (SocketDef("Shape", SocketType.SHAPE), SocketDef("Layers", SocketType.LAYERS))
    default_params = {"mode": "role", "role": "upper", "index": 0}

    @classmethod
    def param_specs(cls) -> dict[str, dict[str, Any]]:
        """Return card hints: a mode combo, a role text box and an index spin box."""
        return {
            "mode": {
                "kind": "combo",
                "label": "Pick by",
                "choices": ["role", "index"],
                "tooltip": "Choose the slice by its role name or by its position in the stack.",
            },
            "role": {
                "kind": "str",
                "label": "Role",
                "tooltip": "Slice role, such as base or upper",
            },
            "index": {
                "kind": "int",
                "label": "Index",
                "min": 0,
                "max": 7,
                "step": 1,
                "tooltip": "Slice position, 0 is the bottom slice.",
            },
        }

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return the picked slice as a one-slice stack and as a flat Shape."""
        stack = inputs.get("Layers")
        if not isinstance(stack, LayerStack):
            raise DesignGraphError("Layer Slice requires a Layers input.")
        defaults = self.default_params
        try:
            picked = select_slice(
                stack,
                mode=str(params.get("mode", defaults["mode"])),
                role=str(params.get("role", defaults["role"])),
                index=params.get("index", defaults["index"]),
            )
        except ValueError as exc:
            fld_logger.debug(f"[LayerSliceNode] Slice not found: {exc}")
            raise DesignGraphError(str(exc)) from exc
        wires = list(picked.cut) + list(picked.score)
        if not wires:
            raise DesignGraphError(f"Layer Slice: slice {picked.role!r} has no geometry.")
        flat = _require_part().makeCompound(wires)
        return {
            "Shape": flat,
            "Layers": LayerStack(slices=(picked,), flat=flat),
        }
