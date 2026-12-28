# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""General-purpose 2D compositional nodes.

Domain-agnostic building blocks for symmetry, conditional features, size normalization,
parametric cubic Bezier curves, and wire joining:
- ``mirror_2d``: mirror a 2D shape across X=0 or Y=0, optionally keeping original / unioning.
- ``switch_2d``: pass a 2D shape through when enabled, or emit an empty compound when disabled.
- ``scale_to_size_2d``: uniformly scale a 2D shape so its max bounding-box extent equals ``target_size``.
- ``cubic_bezier_2d``: emit an open 2D wire sampled along a cubic Bezier curve.
- ``join_wires_2d``: join connected open wires/edges in order and optionally close the loop.
"""

from __future__ import annotations

import math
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
from .combine_node import Combine2DNode
from .generator_node import _require_part_and_vector
from .wire_points import wire_to_points


def _require_freecad_matrix() -> Any:
    """Return ``FreeCAD.Matrix`` constructor or ``None`` if unavailable."""
    fc = sys.modules.get("FreeCAD")
    if fc is None:
        try:
            import FreeCAD as fc  # type: ignore[import-not-found]
        except ImportError as exc:
            fld_logger.debug(f"[CompositionalNodes] FreeCAD import failed: {exc}")
            return None
    return getattr(fc, "Matrix", None)


def _extract_shape_points(shape: Any) -> list[tuple[float, float]]:
    """Extract ordered 2D ``(x, y)`` points from a wire or shape."""
    wires = list(getattr(shape, "Wires", None) or [])
    target = wires[0] if wires else shape
    try:
        pts, _closed = wire_to_points(target)
        if pts:
            return pts
    except Exception as exc:
        fld_logger.debug(f"[CompositionalNodes] wire_to_points fallback for {type(target).__name__}: {exc}")
    verts = getattr(target, "OrderedVertexes", None) or getattr(target, "Vertexes", None) or []
    out: list[tuple[float, float]] = []
    for v in verts:
        p = getattr(v, "Point", v)
        out.append((float(getattr(p, "x", getattr(v, "X", p[0]))), float(getattr(p, "y", getattr(v, "Y", p[1])))))
    return out


@register_design_node
class Mirror2DNode(DesignNode):
    """Mirror a 2D ``Part.Shape`` across X=0 or Y=0, optionally keeping original or unioning."""

    node_type = "mirror_2d"
    title = QT_TRANSLATE_NOOP("Mirror2DNode", "Mirror 2D")
    category = QT_TRANSLATE_NOOP("Mirror2DNode", "Transform")
    inputs = (SocketDef("Shape", SocketType.SHAPE),)
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {
        "axis": "x",
        "keep_original": True,
        "union": False,
    }
    param_inputs = ("axis", "keep_original", "union")

    @classmethod
    def param_specs(cls) -> dict[str, dict[str, Any]]:
        return {
            "axis": {
                "kind": "combo",
                "label": "Axis",
                "choices": ["x", "y"],
                "tooltip": "Mirror across X=0 ('x', left-right) or Y=0 ('y', top-bottom).",
            },
            "keep_original": {
                "kind": "bool",
                "label": "Keep Original",
                "tooltip": "Keep the original shape alongside its mirrored copy.",
            },
            "union": {
                "kind": "bool",
                "label": "Fuse",
                "tooltip": "Fuse the original and mirrored shapes when Keep Original is enabled.",
            },
        }

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        shape = inputs.get("Shape")
        if shape is None:
            return {"Shape": None}

        axis = str(params.get("axis", "x") or "x").strip().lower()
        if axis not in ("x", "y"):
            raise DesignGraphError(f"Mirror axis must be 'x' or 'y', got {axis!r}.")
        keep_original = bool(params.get("keep_original", True))
        do_union = bool(params.get("union", False))

        part, vec = _require_part_and_vector(ctx)
        origin = vec(0.0, 0.0, 0.0)
        normal = vec(1.0, 0.0, 0.0) if axis == "x" else vec(0.0, 1.0, 0.0)

        try:
            if hasattr(shape, "mirror"):
                mirrored = shape.mirror(origin, normal)
            else:
                mat_ctor = _require_freecad_matrix()
                if mat_ctor is None:
                    raise DesignGraphError("Mirror requires shape.mirror or FreeCAD.Matrix.")
                mat = mat_ctor()
                if axis == "x":
                    mat.scale(-1.0, 1.0, 1.0)
                else:
                    mat.scale(1.0, -1.0, 1.0)
                mirrored = shape.transformed(mat, copy=True)
        except DesignGraphError:
            raise
        except Exception as exc:
            fld_logger.error(f"[Mirror2DNode] Mirror failed: {exc}")
            raise DesignGraphError(f"Mirror failed: {exc}") from exc

        if not keep_original:
            return {"Shape": mirrored}
        if do_union:
            return Combine2DNode().build({"A": shape, "B": mirrored}, {"operation": "union"}, ctx)
        return {"Shape": part.makeCompound([shape, mirrored])}


@register_design_node
class Switch2DNode(DesignNode):
    """Pass ``Shape`` through when ``enabled`` is truthy, or emit an empty compound when falsy."""

    node_type = "switch_2d"
    title = QT_TRANSLATE_NOOP("Switch2DNode", "Switch 2D")
    category = QT_TRANSLATE_NOOP("Switch2DNode", "Combine")
    inputs = (SocketDef("Shape", SocketType.SHAPE),)
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {"enabled": True}
    param_inputs = ("enabled",)

    @classmethod
    def param_specs(cls) -> dict[str, dict[str, Any]]:
        return {
            "enabled": {
                "kind": "bool",
                "label": "Enabled",
                "tooltip": "Pass the incoming shape through when enabled, or emit an empty compound.",
            },
        }

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        if bool(params.get("enabled", True)):
            return {"Shape": inputs.get("Shape")}
        try:
            part, _vec = _require_part_and_vector(ctx)
            return {"Shape": part.makeCompound([])}
        except DesignGraphError:
            fld_logger.debug("[Switch2DNode] Part unavailable for empty compound; returning None.")
            return {"Shape": None}


@register_design_node
class ScaleToSize2DNode(DesignNode):
    """Uniformly scale a 2D shape so its max bounding-box extent equals ``target_size`` mm."""

    node_type = "scale_to_size_2d"
    title = QT_TRANSLATE_NOOP("ScaleToSize2DNode", "Scale to Size")
    category = QT_TRANSLATE_NOOP("ScaleToSize2DNode", "Transform")
    inputs = (SocketDef("Shape", SocketType.SHAPE),)
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {
        "target_size": 40.0,
        "center": True,
    }
    param_inputs = ("target_size", "center")

    @classmethod
    def param_specs(cls) -> dict[str, dict[str, Any]]:
        return {
            "target_size": {
                "kind": "float",
                "label": "Target Size",
                "min": 0.001,
                "max": 1e6,
                "step": 1.0,
                "tooltip": "Target maximum bounding-box extent in mm.",
            },
            "center": {
                "kind": "bool",
                "label": "Center at Origin",
                "tooltip": "Center the shape's bounding box at (0, 0) before scaling.",
            },
        }

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        shape = inputs.get("Shape")
        if shape is None:
            return {"Shape": None}

        try:
            target_size = float(params.get("target_size", 40.0))
        except (TypeError, ValueError) as exc:
            fld_logger.debug(f"[ScaleToSize2DNode] Invalid target_size: {exc}")
            raise DesignGraphError(f"Invalid target_size: {exc}") from exc
        if not math.isfinite(target_size) or target_size <= 0.0:
            raise DesignGraphError(f"target_size must be positive, got {target_size!r}.")

        center = bool(params.get("center", True))
        bb = getattr(shape, "BoundBox", None)
        if bb is None:
            raise DesignGraphError("ScaleToSize2DNode input shape has no BoundBox.")
        dx = float(bb.XMax) - float(bb.XMin)
        dy = float(bb.YMax) - float(bb.YMin)
        extent = max(dx, dy)
        if extent <= 1e-9:
            return {"Shape": shape}

        scale = target_size / extent
        mat_ctor = _require_freecad_matrix()
        if mat_ctor is None:
            raise DesignGraphError("FreeCAD.Matrix is not available for ScaleToSize2DNode.")

        mat = mat_ctor()
        if center:
            cx = 0.5 * (float(bb.XMin) + float(bb.XMax))
            cy = 0.5 * (float(bb.YMin) + float(bb.YMax))
            mat.move(-cx, -cy, 0.0)
        mat.scale(scale, scale, scale)

        try:
            transformed = shape.transformed(mat, copy=True, checkScale=True)
        except TypeError:
            fld_logger.debug("[ScaleToSize2DNode] transformed() rejected checkScale; retrying without it.")
            transformed = shape.transformed(mat, copy=True)
        except Exception as exc:
            fld_logger.error(f"[ScaleToSize2DNode] Scaling failed: {exc}")
            raise DesignGraphError(f"Scale to size failed: {exc}") from exc

        return {"Shape": transformed}


@register_design_node
class CubicBezier2DNode(DesignNode):
    """Build an open 2D wire sampled along a cubic Bezier curve at ``Z=0``."""

    node_type = "cubic_bezier_2d"
    title = QT_TRANSLATE_NOOP("CubicBezier2DNode", "Cubic Bezier 2D")
    category = QT_TRANSLATE_NOOP("CubicBezier2DNode", "Points & Curves")
    inputs = ()
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {
        "x0": 0.0,
        "y0": 0.0,
        "cx1": 10.0,
        "cy1": 20.0,
        "cx2": 30.0,
        "cy2": 20.0,
        "x1": 40.0,
        "y1": 0.0,
        "samples": 16,
    }
    param_inputs = ("x0", "y0", "cx1", "cy1", "cx2", "cy2", "x1", "y1", "samples")

    @classmethod
    def param_specs(cls) -> dict[str, dict[str, Any]]:
        return {
            "x0": {"kind": "float", "label": "Start X", "min": -1e6, "max": 1e6, "step": 1.0},
            "y0": {"kind": "float", "label": "Start Y", "min": -1e6, "max": 1e6, "step": 1.0},
            "cx1": {"kind": "float", "label": "Control 1 X", "min": -1e6, "max": 1e6, "step": 1.0},
            "cy1": {"kind": "float", "label": "Control 1 Y", "min": -1e6, "max": 1e6, "step": 1.0},
            "cx2": {"kind": "float", "label": "Control 2 X", "min": -1e6, "max": 1e6, "step": 1.0},
            "cy2": {"kind": "float", "label": "Control 2 Y", "min": -1e6, "max": 1e6, "step": 1.0},
            "x1": {"kind": "float", "label": "End X", "min": -1e6, "max": 1e6, "step": 1.0},
            "y1": {"kind": "float", "label": "End Y", "min": -1e6, "max": 1e6, "step": 1.0},
            "samples": {"kind": "int", "label": "Samples", "min": 2, "max": 256, "step": 1},
        }

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        try:
            x0 = float(params["x0"])
            y0 = float(params["y0"])
            cx1 = float(params["cx1"])
            cy1 = float(params["cy1"])
            cx2 = float(params["cx2"])
            cy2 = float(params["cy2"])
            x1 = float(params["x1"])
            y1 = float(params["y1"])
            n = max(2, int(params.get("samples", 16)))
        except (KeyError, TypeError, ValueError) as exc:
            fld_logger.debug(f"[CubicBezier2DNode] Invalid parameters: {exc}")
            raise DesignGraphError(f"Invalid cubic Bezier parameters: {exc}") from exc

        part, vec = _require_part_and_vector(ctx)
        pts = []
        for i in range(n + 1):
            t = i / n
            u = 1.0 - t
            x = u * u * u * x0 + 3.0 * u * u * t * cx1 + 3.0 * u * t * t * cx2 + t * t * t * x1
            y = u * u * u * y0 + 3.0 * u * u * t * cy1 + 3.0 * u * t * t * cy2 + t * t * t * y1
            pts.append(vec(x, y, 0.0))

        wire = part.makePolygon(pts)
        return {"Shape": wire}


@register_design_node
class JoinWires2DNode(DesignNode):
    """Join connected open 2D wires/edges in order and optionally close the loop."""

    node_type = "join_wires_2d"
    title = QT_TRANSLATE_NOOP("JoinWires2DNode", "Join Wires 2D")
    category = QT_TRANSLATE_NOOP("JoinWires2DNode", "Points & Curves")
    inputs = (
        SocketDef("A", SocketType.SHAPE),
        SocketDef("B", SocketType.SHAPE),
        SocketDef("C", SocketType.SHAPE),
        SocketDef("D", SocketType.SHAPE),
        SocketDef("E", SocketType.SHAPE),
        SocketDef("F", SocketType.SHAPE),
    )
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {"closed": False}
    param_inputs = ("closed",)

    @classmethod
    def param_specs(cls) -> dict[str, dict[str, Any]]:
        return {
            "closed": {
                "kind": "bool",
                "label": "Closed",
                "tooltip": "Close the joined wire back to its starting point.",
            },
        }

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        closed = bool(params.get("closed", False))
        joined: list[tuple[float, float]] = []
        for slot in ("A", "B", "C", "D", "E", "F"):
            shape = inputs.get(slot)
            if shape is None:
                continue
            pts = _extract_shape_points(shape)
            if not pts:
                continue
            for pt in pts:
                if not joined or math.hypot(pt[0] - joined[-1][0], pt[1] - joined[-1][1]) > 1e-6:
                    joined.append(pt)

        if len(joined) < 2:
            return {"Shape": None}

        if closed and math.hypot(joined[0][0] - joined[-1][0], joined[0][1] - joined[-1][1]) > 1e-6:
            joined.append(joined[0])

        part, vec = _require_part_and_vector(ctx)
        wire = part.makePolygon([vec(x, y, 0.0) for x, y in joined])
        return {"Shape": wire}
