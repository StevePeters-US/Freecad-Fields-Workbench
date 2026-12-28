# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Parametric SVG import node building 2D Z=0 wires from embedded SVG XML."""

from __future__ import annotations

import math
import sys
from typing import Any

from .. import fld_logger
from ..sdf.sdf2d.deform_noise import DeformNoiseSpec, deform_polyline
from ..sdf.sdf2d.svg_parser import parse_svg_string
from .design_node import QT_TRANSLATE_NOOP
from .design_node import (
    DesignGraphContext,
    DesignGraphError,
    DesignNode,
    SocketDef,
    SocketType,
    register_design_node,
)


def _require_freecad_part() -> tuple[Any, Any]:
    """Return ``(FreeCAD, Part)`` modules or raise ``DesignGraphError``."""
    fc = sys.modules.get("FreeCAD")
    part = sys.modules.get("Part")
    if fc is None:
        try:
            import FreeCAD as fc  # type: ignore[import-not-found]
        except ImportError as exc:
            fld_logger.error(f"[SvgImportNode] FreeCAD import failed: {exc}")
            raise DesignGraphError("FreeCAD is not available.") from exc
    if part is None:
        try:
            import Part as part  # type: ignore[import-not-found]
        except ImportError as exc:
            fld_logger.error(f"[SvgImportNode] Part import failed: {exc}")
            raise DesignGraphError("FreeCAD Part module is not available.") from exc
    return fc, part


@register_design_node
class SvgImportNode(DesignNode):
    """Build a 2D Z=0 ``Part.Shape`` from embedded SVG XML."""

    node_type = "svg_import"
    title = QT_TRANSLATE_NOOP("SvgImportNode", "SVG Import")
    category = QT_TRANSLATE_NOOP("SvgImportNode", "Import")
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {
        "svg_content": "",
        "source_path": "",
        "layer_filter": "",
        "scale": 1.0,
        "offset_x": 0.0,
        "offset_y": 0.0,
        "dpi": 96.0,
        "curve_segments": 16,
        "noise_type": "none",
        "noise_strength": 0.0,
        "noise_scale": 25.0,
        "noise_seed": 0,
        "noise_octaves": 1,
        "noise_roughness": 0.5,
    }
    param_inputs = (
        "svg_content",
        "source_path",
        "layer_filter",
        "scale",
        "offset_x",
        "offset_y",
        "dpi",
        "curve_segments",
    )

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return ``{"Shape": Part.Wire | Part.Compound}`` at ``Z=0``."""
        svg_content = params.get("svg_content", "")
        if not isinstance(svg_content, str) or not svg_content.strip():
            raise DesignGraphError("SVG content must be a non-empty string.")

        try:
            scale = float(params.get("scale", 1.0))
            offset_x = float(params.get("offset_x", 0.0))
            offset_y = float(params.get("offset_y", 0.0))
            dpi = float(params.get("dpi", 96.0))
            curve_segments = int(params.get("curve_segments", 16))
            noise_type = str(params.get("noise_type", "none") or "none")
            noise_strength = float(params.get("noise_strength", 0.0))
            noise_scale = float(params.get("noise_scale", 25.0))
            noise_seed = int(params.get("noise_seed", 0))
            noise_octaves = int(params.get("noise_octaves", 1))
            noise_roughness = float(params.get("noise_roughness", 0.5))
        except (TypeError, ValueError) as exc:
            fld_logger.debug(f"[SvgImportNode] Invalid parameters: {exc}")
            raise DesignGraphError(f"Invalid SVG import parameters: {exc}") from exc

        if scale <= 0.0:
            raise DesignGraphError("SVG import scale must be positive.")
        if dpi <= 0.0:
            raise DesignGraphError("SVG import DPI must be positive.")
        if curve_segments < 1:
            raise DesignGraphError("SVG import curve_segments must be >= 1.")

        try:
            svg_doc = parse_svg_string(
                svg_content, dpi=dpi, curve_segments=curve_segments
            )
        except ValueError as exc:
            fld_logger.debug(f"[SvgImportNode] Failed to parse SVG: {exc}")
            raise DesignGraphError(f"Failed to parse SVG: {exc}") from exc

        layer_filter = str(params.get("layer_filter", "") or "")
        layers = (
            [layer for layer in svg_doc.layers if layer.name == layer_filter]
            if layer_filter
            else list(svg_doc.layers)
        )

        noise_spec = DeformNoiseSpec(
            noise_type=noise_type,
            strength_mm=noise_strength,
            scale_mm=noise_scale,
            seed=noise_seed,
            octaves=noise_octaves,
            roughness=noise_roughness,
        )
        fc, part = _require_freecad_part()
        eps = 1e-6
        wires: list[Any] = []
        for layer in layers:
            for poly in layer.polylines:
                if len(poly.points) < 2:
                    continue
                deduped: list[tuple[float, float]] = []
                for x, y in poly.points:
                    vx = x * scale + offset_x
                    vy = y * scale + offset_y
                    if not deduped or math.hypot(vx - deduped[-1][0], vy - deduped[-1][1]) > eps:
                        deduped.append((vx, vy))
                if len(deduped) < 2:
                    fld_logger.debug("[SvgImportNode] Skipping degenerate polyline with <2 distinct vertices")
                    continue
                if poly.closed and math.hypot(deduped[-1][0] - deduped[0][0], deduped[-1][1] - deduped[0][1]) > eps:
                    deduped.append(deduped[0])
                if noise_spec.noise_type != "none" and noise_spec.strength_mm > 0.0:
                    deduped = deform_polyline(deduped, noise_spec, closed=poly.closed)
                vectors = [fc.Vector(vx, vy, 0.0) for vx, vy in deduped]
                try:
                    wires.append(part.makePolygon(vectors))
                except Exception as exc:
                    fld_logger.debug(f"[SvgImportNode] Skipping degenerate SVG polyline: {exc}")

        if not wires:
            raise DesignGraphError("SVG produced no geometry.")

        shape = wires[0] if len(wires) == 1 else part.makeCompound(wires)
        return {"Shape": shape}
