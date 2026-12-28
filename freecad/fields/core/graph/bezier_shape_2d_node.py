# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""User-facing 2D point and curve construction nodes.

These nodes build 2D Z=0 wires and LayerStacks from parametric point, Bezier,
and curve math. They are available to users in the Node Editor under
``Points & Curves`` and also power the shipped generator subgraphs in
``Resources/generators/``.
"""

from __future__ import annotations

import json
import random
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
from .generator_node import (
    _build_wire,
    _require_part_and_vector,
)
from .layer_stack import LayerSlice, LayerStack

Point2D = tuple[float, float]


def _quad_bezier(p0: Point2D, p1: Point2D, p2: Point2D, steps: int = 12) -> list[Point2D]:
    """Sample a quadratic Bezier curve from ``p0`` to ``p2`` (excluding ``p0``)."""
    pts: list[Point2D] = []
    n = max(2, int(steps))
    for i in range(1, n + 1):
        t = i / n
        mt = 1.0 - t
        x = mt * mt * p0[0] + 2.0 * mt * t * p1[0] + t * t * p2[0]
        y = mt * mt * p0[1] + 2.0 * mt * t * p1[1] + t * t * p2[1]
        pts.append((x, y))
    return pts


@register_design_node
class BezierShape2DNode(DesignNode):
    """Build a 2D closed or open polygon/Bezier wire from a JSON point list."""

    node_type = "bezier_shape_2d"
    title = QT_TRANSLATE_NOOP("BezierShape2DNode", "Bezier Shape")
    display_name = QT_TRANSLATE_NOOP("BezierShape2DNode", "Bezier Shape")
    category = QT_TRANSLATE_NOOP("BezierShape2DNode", "Points & Curves")
    inputs = ()
    outputs = (
        SocketDef("Shape", SocketType.SHAPE),
        SocketDef("Layers", SocketType.LAYERS),
    )
    default_params = {
        "points_json": "[[0, 0], [20, 0], [10, 30]]",
        "closed": True,
        "mirror_x": False,
        "smoothness": 0.0,
        "scale": 1.0,
        "randomness": 0.0,
        "seed": 1,
    }
    param_inputs = ("closed", "mirror_x", "smoothness", "scale", "randomness", "seed")

    @classmethod
    def param_specs(cls) -> dict[str, dict[str, Any]]:
        return {
            "points_json": {
                "kind": "text",
                "label": "Points (JSON)",
                "tooltip": "JSON list of [x, y] control points.",
            },
            "closed": {"kind": "bool", "label": "Closed", "tooltip": "Close the wire back to its first point."},
            "mirror_x": {"kind": "bool", "label": "Mirror X", "tooltip": "Mirror points across the Y axis."},
            "smoothness": {
                "kind": "float",
                "label": "Smoothness",
                "min": 0.0,
                "max": 1.5,
                "step": 0.05,
                "tooltip": "Quadratic Bezier corner rounding (0 = sharp polygon).",
            },
            "scale": {
                "kind": "float",
                "label": "Scale",
                "min": 0.001,
                "max": 1e6,
                "step": 1.0,
                "tooltip": "Uniform scale factor applied to all points.",
            },
            "randomness": {
                "kind": "float",
                "label": "Randomness",
                "min": 0.0,
                "max": 2.0,
                "step": 0.05,
                "tooltip": "Deterministic per-point jitter amplitude.",
            },
            "seed": {
                "kind": "int",
                "label": "Seed",
                "min": 0,
                "max": 9999,
                "step": 1,
                "tooltip": "Random seed for point jitter.",
            },
        }

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        raw_pts = params.get("points_json", self.default_params["points_json"])
        try:
            parsed = json.loads(raw_pts) if isinstance(raw_pts, str) else list(raw_pts)
            pts: list[Point2D] = [(float(p[0]), float(p[1])) for p in parsed]
        except Exception as exc:
            fld_logger.debug(f"[BezierShape2DNode] Invalid points_json: {exc}")
            raise DesignGraphError(f"Invalid points_json: {exc}") from exc
        if len(pts) < 2:
            raise DesignGraphError("BezierShape2DNode requires at least 2 points.")

        closed = bool(params.get("closed", True))
        mirror_x = bool(params.get("mirror_x", False))
        smoothness = max(0.0, float(params.get("smoothness", 0.0)))
        scale = float(params.get("scale", 1.0))
        rand_amt = max(0.0, float(params.get("randomness", 0.0)))
        seed = int(params.get("seed", 1))

        if mirror_x:
            mirrored = [(-x, y) for x, y in reversed(pts) if abs(x) > 1e-9]
            pts = pts + mirrored

        if rand_amt > 0.0:
            rng = random.Random(seed * 7919 + 17)
            pts = [
                (x + rng.uniform(-0.05, 0.05) * rand_amt, y + rng.uniform(-0.05, 0.05) * rand_amt)
                for x, y in pts
            ]

        if smoothness > 0.01 and len(pts) >= 3:
            blend = min(0.40, 0.05 + 0.42 * smoothness)
            steps = max(2, int(round(2 + smoothness * 5)))
            smoothed: list[Point2D] = []
            n = len(pts)
            for i in range(n):
                if not closed and (i == 0 or i == n - 1):
                    smoothed.append(pts[i])
                    continue
                prev_v = pts[(i - 1) % n]
                curr_v = pts[i]
                next_v = pts[(i + 1) % n]
                p_in = (curr_v[0] + (prev_v[0] - curr_v[0]) * blend, curr_v[1] + (prev_v[1] - curr_v[1]) * blend)
                p_out = (curr_v[0] + (next_v[0] - curr_v[0]) * blend, curr_v[1] + (next_v[1] - curr_v[1]) * blend)
                smoothed.append(p_in)
                smoothed.extend(_quad_bezier(p_in, curr_v, p_out, steps))
            pts = smoothed

        scaled = [(x * scale, y * scale) for x, y in pts]
        if closed and (abs(scaled[0][0] - scaled[-1][0]) > 1e-9 or abs(scaled[0][1] - scaled[-1][1]) > 1e-9):
            scaled.append(scaled[0])

        part, vector_ctor = _require_part_and_vector(ctx)
        wire = _build_wire(part, vector_ctor, scaled)
        if wire is None:
            raise DesignGraphError("BezierShape2DNode produced no wire.")
        stack = LayerStack(slices=(LayerSlice(role="main", cut=(wire,), score=()),), flat=wire)
        return {"Shape": wire, "Layers": stack}
