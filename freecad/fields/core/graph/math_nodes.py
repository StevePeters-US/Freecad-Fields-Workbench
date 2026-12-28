# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Scalar math nodes for parametric 2D graphs and generator subgraphs."""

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

MATH_OPERATIONS: tuple[str, ...] = (
    "add",
    "sub",
    "mul",
    "div",
    "min",
    "max",
    "clamp",
    "abs",
    "neg",
    "sin",
    "cos",
    "pow",
    "lerp",
)


@register_design_node
class MathNode(DesignNode):
    """Evaluate a scalar math operation on wireable numeric inputs."""

    node_type = "math_2d"
    title = QT_TRANSLATE_NOOP("MathNode", "Math")
    display_name = QT_TRANSLATE_NOOP("MathNode", "Math")
    category = QT_TRANSLATE_NOOP("MathNode", "Math")
    inputs = ()
    outputs = (SocketDef("Value", SocketType.NUMBER),)
    default_params = {
        "operation": "add",
        "a": 0.0,
        "b": 0.0,
        "t": 0.5,
    }
    param_inputs = ("operation", "a", "b", "t")

    @classmethod
    def param_specs(cls) -> dict[str, dict[str, Any]]:
        """Return editor hints for the math node."""
        return {
            "operation": {
                "kind": "combo",
                "label": "Operation",
                "choices": list(MATH_OPERATIONS),
                "tooltip": "Scalar math operation to apply to A, B (and T for lerp/clamp).",
            },
            "a": {
                "kind": "float",
                "label": "A",
                "min": -1e6,
                "max": 1e6,
                "step": 0.1,
                "tooltip": "First numeric operand (or angle in degrees for sin/cos).",
            },
            "b": {
                "kind": "float",
                "label": "B",
                "min": -1e6,
                "max": 1e6,
                "step": 0.1,
                "tooltip": "Second numeric operand.",
            },
            "t": {
                "kind": "float",
                "label": "T",
                "min": -1e6,
                "max": 1e6,
                "step": 0.05,
                "tooltip": "Interpolation factor (lerp) or upper bound (clamp).",
            },
        }

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Compute the scalar result and return ``{"Value": float}``."""
        op = str(params.get("operation", "add") or "add").strip().lower()
        if op not in MATH_OPERATIONS:
            raise DesignGraphError(f"Math operation must be one of {MATH_OPERATIONS}, got {op!r}.")
        try:
            a = float(params.get("a", 0.0))
            b = float(params.get("b", 0.0))
            t = float(params.get("t", 0.5))
        except (TypeError, ValueError) as exc:
            fld_logger.debug(f"[MathNode] Invalid numeric operand: {exc}")
            raise DesignGraphError(f"Math operands must be numbers: {exc}") from exc

        if op == "add":
            res = a + b
        elif op == "sub":
            res = a - b
        elif op == "mul":
            res = a * b
        elif op == "div":
            if abs(b) < 1e-12:
                raise DesignGraphError("Math division by zero.")
            res = a / b
        elif op == "min":
            res = min(a, b)
        elif op == "max":
            res = max(a, b)
        elif op == "clamp":
            lo, hi = (b, t) if b <= t else (t, b)
            res = max(lo, min(hi, a))
        elif op == "abs":
            res = abs(a)
        elif op == "neg":
            res = -a
        elif op == "sin":
            res = math.sin(math.radians(a))
        elif op == "cos":
            res = math.cos(math.radians(a))
        elif op == "pow":
            try:
                res = math.pow(a, b)
            except ValueError as exc:
                fld_logger.debug(f"[MathNode] pow({a}, {b}) domain error: {exc}")
                raise DesignGraphError(f"Math pow({a}, {b}) failed: {exc}") from exc
        else:  # lerp
            res = a + (b - a) * t

        if not math.isfinite(res):
            raise DesignGraphError(f"Math result is not finite for op={op!r} (a={a}, b={b}, t={t}).")
        return {"Value": float(res)}
