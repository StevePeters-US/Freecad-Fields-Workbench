# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Single builder for compiled scene shaders and scene metadata.

Extracted from FldSceneVoxelRenderer. Replaces seven parallel list
attributes with a single CompiledScene object.
"""
from dataclasses import dataclass, field
from typing import List, Tuple, Any, Dict
import FreeCAD

from freecad.fields.core.render.field_appearance import SurfaceLook


@dataclass
class CompiledField:
    label: str
    field_obj: Any
    bbox_min: Any
    bbox_max: Any
    is_subtractive: bool
    vis_alpha: float
    selection_color: Tuple[float, float, float]
    # {surface id: ((position, (r, g, b)), ...)}, FieldAppearance.surface_ramps.
    surface_ramps: Dict[int, tuple] = field(default_factory=dict)
    # {surface id: SurfaceLook}, FieldAppearance.surface_looks; an id not listed here takes
    # `default_look`.
    surface_looks: Dict[int, SurfaceLook] = field(default_factory=dict)
    default_look: SurfaceLook = SurfaceLook()
    # A ghost cutter or a glass node: drawn from the overlay volume.
    is_overlay: bool = False


@dataclass
class CompiledScene:
    fields: List[CompiledField] = field(default_factory=list)
    uniform_dict: Dict[str, Any] = field(default_factory=dict)


class SceneShaderBuilder:
    @staticmethod
    def build(analytical_data, visible_compiled) -> CompiledScene:
        """Construct a CompiledScene from analytical_data and visible_compiled."""
        if not analytical_data:
            return CompiledScene()

        compiled_fields = []
        for (label, f_obj), d in zip(visible_compiled, analytical_data):
            cf = CompiledField(
                label=label,
                field_obj=f_obj,
                bbox_min=d["bbox_min"],
                bbox_max=d["bbox_max"],
                is_subtractive=d["is_subtractive"],
                vis_alpha=d["vis_alpha"],
                selection_color=d["selection_color"],
                surface_ramps=d.get("surface_ramps", {}),
                surface_looks=d.get("surface_looks", {}),
                default_look=d["default_look"],
                is_overlay=d.get("is_overlay", False),
            )
            compiled_fields.append(cf)

        return CompiledScene(
            fields=compiled_fields,
            uniform_dict={"n_fields": len(analytical_data)}
        )

