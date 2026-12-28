# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""2D primitive creation tools operating on arbitrary 3D workplanes."""

from __future__ import annotations

import math
from typing import Any

from freecad.fields.core.workplane_layer_stack import WorkplaneFrame
from freecad.fields.tools.fld_2d_tool_base import FILLED_ROW, Fld2DToolBase, Row, center_rows


class Fld2DRectangleTool(Fld2DToolBase):
    """Interactive 2D rectangle tool on the active 3D workplane."""

    node_type = "rectangle"
    OBJECT_NAME = "Rectangle2D"
    PANEL_ROWS = (
        *center_rows("rectangle"),
        Row("width", "Width", "length", 100.0, 0.1, 100000.0, "Size along the workplane's X axis, in mm."),
        Row("height", "Height", "length", 60.0, 0.1, 100000.0, "Size along the workplane's Y axis, in mm."),
        FILLED_ROW,
    )

    def build_params(
        self,
        anchor_2d: tuple[float, float],
        current_2d: tuple[float, float],
    ) -> dict[str, Any]:
        x0, y0 = anchor_2d
        x1, y1 = current_2d
        return {
            "center_x": (x0 + x1) * 0.5,
            "center_y": (y0 + y1) * 0.5,
            "width": max(0.1, abs(x1 - x0)),
            "height": max(0.1, abs(y1 - y0)),
        }


class Fld2DCircleTool(Fld2DToolBase):
    """Interactive 2D circle tool on the active 3D workplane."""

    node_type = "circle"
    OBJECT_NAME = "Circle2D"
    PANEL_ROWS = (
        *center_rows("circle"),
        Row("radius", "Radius", "length", 25.0, 0.1, 100000.0, "Distance from the center to the outline, in mm."),
        FILLED_ROW,
    )

    def build_params(
        self,
        anchor_2d: tuple[float, float],
        current_2d: tuple[float, float],
    ) -> dict[str, Any]:
        x0, y0 = anchor_2d
        x1, y1 = current_2d
        return {
            "center_x": x0,
            "center_y": y0,
            "radius": max(0.1, math.hypot(x1 - x0, y1 - y0)),
        }


class Fld2DPolygonTool(Fld2DToolBase):
    """Interactive 2D regular polygon tool on the active 3D workplane."""

    node_type = "polygon"
    OBJECT_NAME = "Polygon2D"
    PANEL_ROWS = (
        *center_rows("polygon"),
        Row("radius", "Radius", "length", 30.0, 0.1, 100000.0,
            "Distance from the center to each corner, in mm."),
        Row("sides", "Sides", "int", 6, 3, 256, "Number of straight sides.\n<b>Default:</b> 6."),
        Row("angle_deg", "Angle", "float", 0.0, -360.0, 360.0,
            "Rotates the polygon about its center, in degrees."),
        FILLED_ROW,
    )

    def __init__(self, frame: WorkplaneFrame | None = None, sides: int = 6):
        super().__init__(frame=frame, sides=max(3, int(sides)))

    def build_params(
        self,
        anchor_2d: tuple[float, float],
        current_2d: tuple[float, float],
    ) -> dict[str, Any]:
        x0, y0 = anchor_2d
        x1, y1 = current_2d
        return {
            "center_x": x0,
            "center_y": y0,
            "radius": max(0.1, math.hypot(x1 - x0, y1 - y0)),
            "sides": self.values["sides"],
        }


class Fld2DEllipseTool(Fld2DToolBase):
    """Interactive 2D ellipse tool on the active 3D workplane."""

    node_type = "ellipse"
    OBJECT_NAME = "Ellipse2D"
    PANEL_ROWS = (
        *center_rows("ellipse"),
        Row("rx", "Radius X", "length", 50.0, 0.1, 100000.0, "Half the width, in mm."),
        Row("ry", "Radius Y", "length", 30.0, 0.1, 100000.0, "Half the height, in mm."),
        FILLED_ROW,
    )

    def build_params(
        self,
        anchor_2d: tuple[float, float],
        current_2d: tuple[float, float],
    ) -> dict[str, Any]:
        x0, y0 = anchor_2d
        x1, y1 = current_2d
        return {
            "center_x": (x0 + x1) * 0.5,
            "center_y": (y0 + y1) * 0.5,
            "rx": max(0.1, abs(x1 - x0) * 0.5),
            "ry": max(0.1, abs(y1 - y0) * 0.5),
        }


class Fld2DRoundedRectangleTool(Fld2DToolBase):
    """Interactive 2D rounded rectangle tool on the active 3D workplane."""

    node_type = "rounded_rectangle_2d"
    OBJECT_NAME = "RoundedRectangle2D"
    PANEL_ROWS = (
        *center_rows("rectangle"),
        Row("width", "Width", "length", 100.0, 0.1, 100000.0, "Size along the workplane's X axis, in mm."),
        Row("height", "Height", "length", 60.0, 0.1, 100000.0, "Size along the workplane's Y axis, in mm."),
        Row("corner_radius", "Corner radius", "length", 8.0, 0.0, 100000.0,
            "Radius of each rounded corner, in mm.\n0 leaves the corners sharp.\n<b>Default:</b> 8 mm."),
        Row("faceted", "Faceted", "bool", False, tip="Checked builds each corner from straight segments."),
        Row("arc_steps", "Arc steps", "int", 6, 1, 64,
            "Segments per corner when Faceted is checked."),
        FILLED_ROW,
    )

    def __init__(self, frame: WorkplaneFrame | None = None, corner_radius: float = 8.0):
        super().__init__(frame=frame, corner_radius=max(0.0, float(corner_radius)))

    def build_params(
        self,
        anchor_2d: tuple[float, float],
        current_2d: tuple[float, float],
    ) -> dict[str, Any]:
        x0, y0 = anchor_2d
        x1, y1 = current_2d
        return {
            "center_x": (x0 + x1) * 0.5,
            "center_y": (y0 + y1) * 0.5,
            "width": max(0.1, abs(x1 - x0)),
            "height": max(0.1, abs(y1 - y0)),
            "corner_radius": self.values["corner_radius"],
        }
