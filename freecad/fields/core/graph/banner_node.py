# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Parametric 2D Banner & Plaque node at Z=0."""

from __future__ import annotations

import math
from typing import Any

from .. import fld_logger
from ..sdf.sdf2d.banner_math import build_banner_paths, validate_banner_params
from .design_node import QT_TRANSLATE_NOOP
from .design_node import (
    DesignGraphContext,
    DesignGraphError,
    DesignNode,
    SocketDef,
    SocketType,
    register_design_node,
)
from .primitive_nodes import _require_freecad_part

_HANDLE_EPS: float = 1e-6


def _is_curved_span(n0: dict[str, Any], n1: dict[str, Any]) -> bool:
    dx0 = abs(float(n0["out_x"]) - float(n0["x"]))
    dy0 = abs(float(n0["out_y"]) - float(n0["y"]))
    dx1 = abs(float(n1["in_x"]) - float(n1["x"]))
    dy1 = abs(float(n1["in_y"]) - float(n1["y"]))
    return (dx0 + dy0 + dx1 + dy1) > _HANDLE_EPS


def _build_wire_from_banner_path(fc: Any, part: Any, path_dict: dict[str, Any]) -> Any:
    nodes = path_dict["nodes"]
    closed = bool(path_dict.get("closed", True))
    count = len(nodes)
    span_count = count if closed else count - 1
    edges: list[Any] = []

    for i in range(span_count):
        n0 = nodes[i]
        n1 = nodes[(i + 1) % count]
        x0, y0 = float(n0["x"]), float(n0["y"])
        x1, y1 = float(n1["x"]), float(n1["y"])
        if math.hypot(x1 - x0, y1 - y0) <= 1e-9:
            continue
        v0 = fc.Vector(x0, y0, 0.0)
        v1 = fc.Vector(x1, y1, 0.0)
        if _is_curved_span(n0, n1):
            c0 = fc.Vector(float(n0["out_x"]), float(n0["out_y"]), 0.0)
            c1 = fc.Vector(float(n1["in_x"]), float(n1["in_y"]), 0.0)
            bz = part.BezierCurve()
            bz.setPoles([v0, c0, c1, v1])
            edges.append(bz.toShape())
        else:
            edges.append(part.makeLine(v0, v1))

    if not edges:
        raise DesignGraphError("Banner path produced no edges.")
    return part.Wire(edges)


@register_design_node
class Banner2DNode(DesignNode):
    """Build 2D Z=0 parametric signmaking banners, plaques, shields, and frames."""

    node_type = "banner_2d"
    title = QT_TRANSLATE_NOOP("Banner2DNode", "Banner / Plaque")
    category = QT_TRANSLATE_NOOP("Banner2DNode", "Signmaking")
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {
        "preset": "ribbon",
        "width": 160.0,
        "height": 50.0,
        "arch_height": 15.0,
        "tail_width": 25.0,
        "corner_radius": 12.0,
        "border_inset": 0.0,
        "center_x": 0.0,
        "center_y": 0.0,
        "filled": False,
        "mirror_x": False,
        "angle_deg": 0.0,
    }

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return ``{"Shape": Part.Wire | Part.Face | Part.Compound}`` on ``Z=0``."""
        try:
            spec = validate_banner_params(params)
        except (KeyError, TypeError, ValueError) as exc:
            fld_logger.debug(f"[Banner2DNode] Invalid parameters: {exc}")
            raise DesignGraphError(f"Invalid banner_2d parameters: {exc}") from exc

        fc, part = _require_freecad_part()
        path_dicts = build_banner_paths(spec)

        shapes: list[Any] = []
        for pdict in path_dicts:
            wire = _build_wire_from_banner_path(fc, part, pdict)
            if spec.filled and pdict.get("closed", True):
                try:
                    shapes.append(part.Face(wire))
                except Exception as exc:
                    fld_logger.warn(
                        f"[Banner2DNode] Closed banner path did not become a face, "
                        f"keeping wire (preset '{spec.preset}'): {exc}"
                    )
                    shapes.append(wire)
            else:
                shapes.append(wire)

        if len(shapes) == 1:
            return {"Shape": shapes[0]}
        return {"Shape": part.makeCompound(shapes)}
