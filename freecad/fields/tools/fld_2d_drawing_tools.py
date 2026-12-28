# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""2D Star, Text, Banner, and Vine tools operating on arbitrary 3D workplanes."""

from __future__ import annotations

import math
from typing import Any

from freecad.fields.core.graph.vine_math import OUTPUT_MODES, VINE_PRESETS
from freecad.fields.core.sdf.sdf2d.banner_math import BANNER_PRESETS
from freecad.fields.core.workplane_layer_stack import WorkplaneFrame
from freecad.fields.tools.fld_2d_tool_base import FILLED_ROW, Fld2DToolBase, Row, center_rows

_ANGLE_TIP = "Rotates the shape about its center, in degrees."


class Fld2DStarTool(Fld2DToolBase):
    """Interactive 2D star tool on the active 3D workplane."""

    node_type = "star"
    OBJECT_NAME = "Star2D"
    PANEL_ROWS = (
        *center_rows("star"),
        Row("outer_radius", "Outer radius", "length", 35.0, 0.1, 100000.0,
            "Distance from the center to the star's tips, in mm."),
        Row("inner_radius", "Inner radius", "length", 15.0, 0.1, 100000.0,
            "Distance from the center to the notches between tips, in mm."),
        Row("points", "Points", "int", 5, 3, 256, "Number of tips.\n<b>Default:</b> 5."),
        Row("angle_deg", "Angle", "float", 90.0, -360.0, 360.0, _ANGLE_TIP),
        FILLED_ROW,
    )

    def __init__(
        self,
        frame: WorkplaneFrame | None = None,
        points: int = 5,
        inner_ratio: float = 0.5,
    ):
        super().__init__(frame=frame, points=max(3, int(points)))
        self.inner_ratio = max(0.05, min(0.95, float(inner_ratio)))

    def build_params(
        self,
        anchor_2d: tuple[float, float],
        current_2d: tuple[float, float],
    ) -> dict[str, Any]:
        x0, y0 = anchor_2d
        x1, y1 = current_2d
        r = max(0.1, math.hypot(x1 - x0, y1 - y0))
        return {
            "center_x": x0,
            "center_y": y0,
            "outer_radius": r,
            "inner_radius": r * self.inner_ratio,
            "points": self.values["points"],
        }


class Fld2DTextTool(Fld2DToolBase):
    """Interactive 2D text tool on the active 3D workplane."""

    node_type = "text_2d"
    OBJECT_NAME = "Text2D"
    PANEL_ROWS = (
        Row("text", "Text", "text", "Text", tip="The words to draw."),
        *center_rows("text"),
        Row("height", "Height", "length", 20.0, 1.0, 100000.0, "Height of the letters, in mm."),
        Row("angle_deg", "Angle", "float", 0.0, -360.0, 360.0, _ANGLE_TIP),
        Row("font_mode", "Letters", "choice", "ttf",
            tip="Outline letters can be extruded. Single-line letters are for engraving and plotting.",
            choices=(("ttf", "Outline"), ("hershey", "Single line"))),
        Row("filled", "Filled", "bool", False, tip="Checked makes solid letters; unchecked only their outlines."),
    )

    def __init__(self, frame: WorkplaneFrame | None = None, text: str = "Text"):
        super().__init__(frame=frame, text=str(text))

    def build_params(
        self,
        anchor_2d: tuple[float, float],
        current_2d: tuple[float, float],
    ) -> dict[str, Any]:
        x0, y0 = anchor_2d
        x1, y1 = current_2d
        span = abs(y1 - y0) or math.hypot(x1 - x0, y1 - y0)
        return {
            "center_x": x0,
            "center_y": y0,
            "height": max(1.0, span),
            "text": self.values["text"],
        }


class Fld2DBannerTool(Fld2DToolBase):
    """Interactive 2D banner tool on the active 3D workplane."""

    node_type = "banner_2d"
    OBJECT_NAME = "Banner2D"
    PANEL_ROWS = (
        Row("preset", "Preset", "choice", "ribbon", tip="The banner or plaque outline.", choices=BANNER_PRESETS),
        *center_rows("banner"),
        Row("width", "Width", "length", 160.0, 1.0, 100000.0, "Size along the workplane's X axis, in mm."),
        Row("height", "Height", "length", 50.0, 1.0, 100000.0, "Size along the workplane's Y axis, in mm."),
        Row("angle_deg", "Angle", "float", 0.0, -360.0, 360.0, _ANGLE_TIP),
        Row("filled", "Filled", "bool", False, tip="Checked makes a solid area; unchecked only its outline."),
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
            "width": max(1.0, abs(x1 - x0)),
            "height": max(1.0, abs(y1 - y0)),
        }


class Fld2DVineTool(Fld2DToolBase):
    """Interactive 2D vine/scrollwork tool: a vine grown along a guide curve."""

    node_type = "vine_2d"
    OBJECT_NAME = "Vine2D"
    PANEL_ROWS = (
        Row("guide", "Guide curve", "object", "",
            tip="The curve or edge the vine grows along. Select it in the tree first, or pick it here."),
        Row("preset", "Preset", "choice", "classic_ivy", tip="The leaf and tendril style.", choices=VINE_PRESETS),
        Row("output_mode", "Output mode", "choice", "silhouette",
            tip="Silhouette makes solid shapes; Single line a centerline; Laser weld cut and score paths.",
            choices=OUTPUT_MODES),
        Row("seed", "Seed", "int", 0, 0, 2147483647, "Changes the random layout. The same seed gives the same vine."),
    )

    def __init__(self, frame: WorkplaneFrame | None = None, preset: str = "classic_ivy"):
        super().__init__(frame=frame, preset=str(preset), guide=self._selected_guide())

    @staticmethod
    def _selected_guide() -> str:
        """The name of the selected object, or ""."""
        try:
            import FreeCADGui

            sel = FreeCADGui.Selection.getSelection()
            return sel[0].Name if sel else ""
        except Exception:
            return ""

    def build_params(
        self,
        anchor_2d: tuple[float, float],
        current_2d: tuple[float, float],
    ) -> dict[str, Any]:
        """The vine follows its guide, so the drag sets nothing: the rows hold it all."""
        return {}

    def _preview_outlines_2d(self) -> list:
        return []       # the drag shapes nothing, so it draws nothing

    def missing_input(self) -> str:
        if not self.values.get("guide"):
            return "Pick a guide curve for the vine first."
        return ""

    def _create_part(self, api: Any, params: dict[str, Any]) -> Any:
        guide = params.pop("guide")
        return api.create_2d_vine(
            guide, preset=params["preset"], output_mode=params["output_mode"],
            seed=params["seed"], name=self.OBJECT_NAME, placement=self.frame.placement(),
            doc=self.doc,
        )
