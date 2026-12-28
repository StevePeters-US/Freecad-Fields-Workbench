# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Value nodes: a constant ``NUMBER`` that can be wired into many inputs."""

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


@register_design_node
class NumberNode(DesignNode):
    """Send one number to every input wired from this node."""

    node_type = "number"
    title = QT_TRANSLATE_NOOP("NumberNode", "Number")
    display_name = QT_TRANSLATE_NOOP("NumberNode", "Number")
    category = QT_TRANSLATE_NOOP("NumberNode", "Values")
    inputs = ()
    outputs = (SocketDef("Value", SocketType.NUMBER),)
    default_params = {"value": 0.0}

    @classmethod
    def param_specs(cls) -> dict[str, dict[str, Any]]:
        """Return the card hint for the value field."""
        return {
            "value": {
                "kind": "float",
                "label": "Value",
                "min": -1e6,
                "max": 1e6,
                "step": 1.0,
                "tooltip": "Number sent to every input wired from this node.",
            }
        }

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return the number as ``Value``."""
        raw = params.get("value", self.default_params["value"])
        try:
            number = float(raw)
        except (TypeError, ValueError) as exc:
            fld_logger.debug(f"[NumberNode] Value {raw!r} is not a number: {exc}")
            raise DesignGraphError(f"Number value must be a number, got {raw!r}.") from exc
        if not math.isfinite(number):
            raise DesignGraphError(f"Number value must be finite, got {raw!r}.")
        return {"Value": number}
