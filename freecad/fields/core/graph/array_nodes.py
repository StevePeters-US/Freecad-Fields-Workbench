# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Radial and linear 2D array nodes."""

from __future__ import annotations

import math
import sys
from typing import Any

from .. import fld_logger
from ..sdf.sdf2d import array_math
from .design_node import QT_TRANSLATE_NOOP
from .design_node import (
    DesignGraphContext,
    DesignGraphError,
    DesignNode,
    SocketDef,
    SocketType,
    register_design_node,
)
from .layer_stack import LayerSlice, LayerStack


def _require_module(name: str) -> Any:
    """Return the FreeCAD module ``name`` (``FreeCAD`` or ``Part``) or raise ``DesignGraphError``."""
    module = sys.modules.get(name)
    if module is None:
        try:
            module = __import__(name)
        except ImportError as exc:
            fld_logger.error(f"[ArrayNode] {name} import failed: {exc}")
            raise DesignGraphError(f"FreeCAD {name} module is not available.") from exc
    return module


def _require_input_shape(inputs: dict[str, Any], node_label: str) -> Any:
    """Return the non-null ``Shape`` input or raise ``DesignGraphError``."""
    shape = inputs.get("Shape")
    if shape is None:
        raise DesignGraphError(f"{node_label} requires a non-None input Shape.")
    if hasattr(shape, "isNull") and shape.isNull():
        raise DesignGraphError(f"{node_label} requires a non-null input Shape.")
    return shape


def _place_copies(
    shape: Any,
    transforms: list[array_math.ArrayInstanceTransform],
    node_label: str,
    *,
    center_source: bool = False,
) -> Any:
    """Return a ``Part`` compound of ``shape`` copies, each rotated about Z then moved to ``(dx, dy)``.

    With ``center_source`` the shape's XY bounding-box centre is first moved to the origin,
    so each copy is centred on its transform point.
    """
    part = _require_module("Part")

    center = (0.0, 0.0)
    if center_source:
        center = _xy_center(shape)
    return part.makeCompound(_transformed_copies(shape, transforms, node_label, center=center))


def _xy_center(shape: Any) -> tuple[float, float]:
    """Return the XY bounding-box centre of ``shape``."""
    bb = shape.BoundBox
    return ((bb.XMin + bb.XMax) / 2.0, (bb.YMin + bb.YMax) / 2.0)


def _transformed_copies(
    shape: Any,
    transforms: list[array_math.ArrayInstanceTransform],
    node_label: str,
    *,
    center: tuple[float, float] = (0.0, 0.0),
) -> list[Any]:
    """Return one copy of ``shape`` per transform: moved by ``-center``, rotated about Z, then moved."""
    fc = _require_module("FreeCAD")
    cx, cy = center
    copies: list[Any] = []
    for t in transforms:
        mat = fc.Matrix()
        if cx != 0.0 or cy != 0.0:
            mat.move(-cx, -cy, 0.0)
        if t.angle_deg != 0.0:
            mat.rotateZ(math.radians(t.angle_deg))
        if t.dx != 0.0 or t.dy != 0.0:
            mat.move(t.dx, t.dy, 0.0)
        try:
            copies.append(shape.transformed(mat))
        except Exception as exc:
            fld_logger.error(f"[{node_label}] Copy placement failed: {exc}")
            raise DesignGraphError(f"{node_label} copy placement failed: {exc}") from exc
    return copies


@register_design_node
class RadialArray2DNode(DesignNode):
    """Place copies of a ``Part.Shape`` evenly around a circle."""

    node_type = "radial_array_2d"
    title = QT_TRANSLATE_NOOP("RadialArray2DNode", "Radial Array 2D")
    display_name = QT_TRANSLATE_NOOP("RadialArray2DNode", "Radial Array 2D")
    category = QT_TRANSLATE_NOOP("RadialArray2DNode", "Array")
    inputs = (SocketDef("Shape", SocketType.SHAPE),)
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {
        "count": 8,
        "radius": 50.0,
        "start_angle_deg": 0.0,
        "sweep_angle_deg": 360.0,
        "center_x": 0.0,
        "center_y": 0.0,
        "rotate_items": True,
        "include_endpoint": False,
    }
    param_inputs = (
        "count",
        "radius",
        "start_angle_deg",
        "sweep_angle_deg",
        "center_x",
        "center_y",
        "rotate_items",
        "include_endpoint",
    )

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return a compound of radially placed copies of the input shape."""
        shape = _require_input_shape(inputs, "RadialArray2D")
        defaults = self.default_params
        try:
            spec = array_math.validate_radial_array_params(
                count=params.get("count", defaults["count"]),
                radius=params.get("radius", defaults["radius"]),
                start_angle_deg=params.get("start_angle_deg", defaults["start_angle_deg"]),
                sweep_angle_deg=params.get("sweep_angle_deg", defaults["sweep_angle_deg"]),
                center_x=params.get("center_x", defaults["center_x"]),
                center_y=params.get("center_y", defaults["center_y"]),
                rotate_items=params.get("rotate_items", defaults["rotate_items"]),
                include_endpoint=params.get("include_endpoint", defaults["include_endpoint"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            fld_logger.debug(f"[RadialArray2DNode] Invalid parameters: {exc}")
            raise DesignGraphError(f"Invalid radial array parameters: {exc}") from exc

        transforms = array_math.compute_radial_transforms(spec)
        return {"Shape": _place_copies(shape, transforms, "RadialArray2D", center_source=True)}


@register_design_node
class RingScatter2DNode(DesignNode):
    """Scatter identical copies of a Layer Stack around a ring, leaving a gap at a focal angle."""

    node_type = "ring_scatter_2d"
    title = QT_TRANSLATE_NOOP("RingScatter2DNode", "Ring Scatter")
    display_name = QT_TRANSLATE_NOOP("RingScatter2DNode", "Ring Scatter")
    category = QT_TRANSLATE_NOOP("RingScatter2DNode", "Arrange")
    inputs = (SocketDef("Layers", SocketType.LAYERS),)
    outputs = (SocketDef("Shape", SocketType.SHAPE), SocketDef("Layers", SocketType.LAYERS))
    default_params = {
        "count": 8,
        "radius": 120.0,
        "start_angle_deg": 0.0,
        "focal_angle_deg": 90.0,
        "clearance_deg": 0.0,
        "orient_to_ring": True,
    }

    @classmethod
    def param_specs(cls) -> dict[str, dict[str, Any]]:
        """Return card hints for the six ring settings."""
        return {
            "count": {
                "kind": "int", "label": "Count", "min": 1, "max": 360, "step": 1,
                "tooltip": "Number of evenly spaced positions around the ring, before the gap removes some.",
            },
            "radius": {
                "kind": "float", "label": "Radius", "min": 0.0, "max": 5000.0, "step": 1.0,
                "tooltip": "Ring radius in mm, from the origin to each copy's centre.",
            },
            "start_angle_deg": {
                "kind": "float", "label": "Start angle", "min": -360.0, "max": 360.0, "step": 5.0,
                "tooltip": "Angle of the first position, in degrees from the +X axis.",
            },
            "focal_angle_deg": {
                "kind": "float", "label": "Focal angle", "min": -360.0, "max": 360.0, "step": 5.0,
                "tooltip": "Centre of the gap kept free of copies, such as where a bow sits.",
            },
            "clearance_deg": {
                "kind": "float", "label": "Clearance", "min": 0.0, "max": 180.0, "step": 5.0,
                "tooltip": "Half-width of the gap in degrees; 0 keeps every position.",
            },
            "orient_to_ring": {
                "kind": "bool", "label": "Orient to ring",
                "tooltip": "Turn each copy to face outward along the ring.",
            },
        }

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return the stack's slices copied to every ring position, as Shape and Layers."""
        stack = inputs.get("Layers")
        if not isinstance(stack, LayerStack) or stack.flat is None:
            raise DesignGraphError("RingScatter2D requires a non-None input.")
        defaults = self.default_params
        try:
            spec = array_math.validate_ring_scatter_params(
                **{k: params.get(k, defaults[k]) for k in defaults}
            )
        except (KeyError, TypeError, ValueError) as exc:
            fld_logger.debug(f"[RingScatter2DNode] Invalid parameters: {exc}")
            raise DesignGraphError(f"Invalid ring scatter parameters: {exc}") from exc
        transforms = array_math.compute_ring_scatter_transforms(spec)
        if not transforms:
            raise DesignGraphError("Ring Scatter placed no copies: Clearance hides every position.")

        part = _require_module("Part")
        center = _xy_center(stack.flat)

        def place(items: tuple[Any, ...]) -> tuple[Any, ...]:
            return tuple(
                copy
                for item in items
                for copy in _transformed_copies(item, transforms, "RingScatter2D", center=center)
            )

        slices = tuple(
            LayerSlice(role=s.role, cut=place(s.cut), score=place(s.score)) for s in stack.slices
        )
        flat = part.makeCompound(
            _transformed_copies(stack.flat, transforms, "RingScatter2D", center=center)
        )
        return {"Shape": flat, "Layers": LayerStack(slices=slices, flat=flat)}


@register_design_node
class LinearArray2DNode(DesignNode):
    """Place copies of a ``Part.Shape`` on a 1D row or 2D grid."""

    node_type = "linear_array_2d"
    title = QT_TRANSLATE_NOOP("LinearArray2DNode", "Linear Array 2D")
    display_name = QT_TRANSLATE_NOOP("LinearArray2DNode", "Linear Array 2D")
    category = QT_TRANSLATE_NOOP("LinearArray2DNode", "Array")
    inputs = (SocketDef("Shape", SocketType.SHAPE),)
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {
        "count_x": 3,
        "count_y": 1,
        "spacing_x": 20.0,
        "spacing_y": 20.0,
        "angle_deg": 0.0,
        "row_stagger": 0.0,
    }

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return a compound of grid-placed copies of the input shape."""
        shape = _require_input_shape(inputs, "LinearArray2D")
        defaults = self.default_params
        try:
            spec = array_math.validate_linear_array_params(
                count_x=params.get("count_x", defaults["count_x"]),
                count_y=params.get("count_y", defaults["count_y"]),
                spacing_x=params.get("spacing_x", defaults["spacing_x"]),
                spacing_y=params.get("spacing_y", defaults["spacing_y"]),
                angle_deg=params.get("angle_deg", defaults["angle_deg"]),
                row_stagger=params.get("row_stagger", defaults["row_stagger"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            fld_logger.debug(f"[LinearArray2DNode] Invalid parameters: {exc}")
            raise DesignGraphError(f"Invalid linear array parameters: {exc}") from exc

        transforms = array_math.compute_linear_transforms(spec)
        return {"Shape": _place_copies(shape, transforms, "LinearArray2D")}
