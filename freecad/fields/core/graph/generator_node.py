# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Parametric ``generator_2d`` node evaluating any registered ``ShapeGenerator``."""

from __future__ import annotations

import copy
import math
import sys
from collections.abc import Sequence
from typing import Any

from .. import fld_logger
from ..sdf.sdf2d.deform_noise import NOISE_TYPES, DeformNoiseSpec, deform_polyline
from .shape_generators import (
    OUTPUT_MODES,
    get_generator,
    synthesize_multilayer_shape,
)
from .design_node import QT_TRANSLATE_NOOP
from .design_node import (
    DesignGraphContext,
    DesignGraphError,
    DesignNode,
    SocketDef,
    SocketType,
    register_design_node,
)
from .generator_library import get_subgraph_generator
from .layer_stack import cut_score_outputs, slice_output_names
from .subgraph_eval import evaluate_subgraph_generator


def _require_part_and_vector(ctx: DesignGraphContext) -> tuple[Any, Any]:
    """Return ``(Part, Vector_ctor)`` or raise ``DesignGraphError``."""
    part = getattr(ctx, "part_module", None) or sys.modules.get("Part")
    if part is None:
        try:
            import Part as part  # type: ignore[import-not-found]
        except ImportError as exc:
            fld_logger.error(f"[Generator2DNode] Part import failed: {exc}")
            raise DesignGraphError("Part module is not available") from exc

    fc = sys.modules.get("FreeCAD")
    if fc is None:
        try:
            import FreeCAD as fc  # type: ignore[import-not-found]
        except ImportError as exc:
            fld_logger.debug(f"[Generator2DNode] FreeCAD module unavailable: {exc}")
            fc = None

    vector_ctor = getattr(fc, "Vector", None) if fc is not None else None
    if vector_ctor is None:
        vector_ctor = getattr(part, "Vector", None)
    if vector_ctor is None:
        vector_ctor = lambda x, y, z=0.0: (float(x), float(y), float(z))  # noqa: E731
    return part, vector_ctor


def lazy_make_compound(ctx: DesignGraphContext) -> Any:
    """Return a ``make_compound(list)`` that fetches ``Part`` only when a compound is really needed."""

    def make(items: list[Any]) -> Any:
        part, _vector_ctor = _require_part_and_vector(ctx)
        return part.makeCompound(items)

    return make


def _transform_points(
    pts: list[tuple[float, float]],
    *,
    scale: float,
    angle_deg: float,
    pos_x: float,
    pos_y: float,
    flip_x: bool,
    flip_y: bool,
) -> list[tuple[float, float]]:
    rad = math.radians(angle_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    sx = -scale if flip_x else scale
    sy = -scale if flip_y else scale
    out: list[tuple[float, float]] = []
    for x, y in pts:
        lx = x * sx
        ly = y * sy
        rx = lx * cos_a - ly * sin_a + pos_x
        ry = lx * sin_a + ly * cos_a + pos_y
        out.append((rx, ry))
    return out


def _build_wire(
    part: Any,
    vector_ctor: Any,
    pts: list[tuple[float, float]],
) -> Any | None:
    if len(pts) < 2:
        return None
    vecs = [vector_ctor(float(x), float(y), 0.0) for x, y in pts]
    try:
        return part.makePolygon(vecs)
    except Exception as exc:
        fld_logger.debug(f"[Generator2DNode] makePolygon failed: {exc}")
        return None


_BORDER_JOIN_TO_OCC: dict[str, int] = {
    "round": 0,   # GeomAbs_Arc
    "miter": 2,   # GeomAbs_Intersection (squared corners)
}
_BORDER_JOIN_ALIASES: dict[str, int] = {
    **_BORDER_JOIN_TO_OCC,
    "sharp": 2,
    "intersection": 2,
}


def offset_wire_2d(wire: Any, distance: float, join: str = "miter") -> Any | None:
    """Create a 2D OCCT offset border from a closed wire using ``makeOffset2D``."""
    if not math.isfinite(distance) or abs(distance) < 1e-6:
        return None
    make_offset = getattr(wire, "makeOffset2D", None)
    if make_offset is None:
        return None
    join_code = _BORDER_JOIN_ALIASES.get(str(join or "miter").lower(), 2)
    try:
        return make_offset(float(distance), join_code, False, False, False)
    except Exception as exc:
        fld_logger.debug(f"[Generator2DNode] makeOffset2D(dist={distance}, join={join}) failed: {exc}")
        return None


GEOMETRY_ROLES: tuple[str, ...] = ("all", "cut", "score")

SECTION_SHAPE = "Shape"
SECTION_PLACEMENT = "Placement"
SECTION_BORDER_NOISE = "Border & Noise"
SECTION_ADVANCED = "Advanced"

DEFAULT_COLLAPSED_SECTIONS: tuple[str, ...] = (
    SECTION_PLACEMENT,
    SECTION_BORDER_NOISE,
    SECTION_ADVANCED,
)

_PLACEMENT_KEYS: frozenset[str] = frozenset({"pos_x", "pos_y", "angle_deg", "flip_x", "flip_y"})
_BORDER_NOISE_KEYS: frozenset[str] = frozenset({
    "noise_type",
    "noise_strength",
    "noise_scale",
    "noise_seed",
    "noise_octaves",
    "noise_roughness",
    "border_offset_mm",
    "border_join",
})
_ADVANCED_KEYS: frozenset[str] = frozenset({
    "output_mode",
    "layer_slice",
    "geometry_role",
    "auto_multilayer",
})


def placement_section_for_key(key: str) -> str | None:
    """Return the collapsible card section name for a generator param ``key``, or ``None``."""
    if key == "target_size":
        return SECTION_SHAPE
    if key in _PLACEMENT_KEYS:
        return SECTION_PLACEMENT
    if key in _BORDER_NOISE_KEYS:
        return SECTION_BORDER_NOISE
    if key in _ADVANCED_KEYS:
        return SECTION_ADVANCED
    return None

PLACEMENT_SPECS: dict[str, dict[str, Any]] = {
    "output_mode": {
        "kind": "combo",
        "label": "Output mode",
        "choices": list(OUTPUT_MODES),
        "tooltip": "silhouette makes closed outlines; single_line makes open centre lines.",
    },
    "noise_type": {
        "kind": "combo",
        "label": "Noise type",
        "choices": list(NOISE_TYPES),
        "tooltip": "Roughens the outline with this noise; none leaves it clean.",
    },
    "border_join": {
        "kind": "combo",
        "label": "Border join",
        "choices": list(_BORDER_JOIN_TO_OCC),
        "tooltip": "Corner style of the border offset: round or miter (squared).",
    },
    "geometry_role": {
        "kind": "combo",
        "label": "Geometry role",
        "choices": list(GEOMETRY_ROLES),
        "tooltip": "Keep all geometry, only the cut outlines, or only the score lines.",
    },
    "layer_slice": {
        "kind": "str",
        "label": "Layer slice",
        "tooltip": "all, a slice role (base, upper) or a slice index.",
    },
}


def select_layer_indices(roles: Sequence[str], layer_slice: Any) -> list[int]:
    """Return the indices of the slices ``layer_slice`` picks, by today's rules.

    ``None``, "" or "all" (any case) → every index; an int (not bool) or a digit string → that one index;
    another string → every slice whose role matches, case-insensitively.

    Raises:
        DesignGraphError: Out-of-range index, unknown role (message lists the available roles), or another type.
    """
    count = len(roles)
    if layer_slice is None or (isinstance(layer_slice, str) and layer_slice.strip().lower() in ("", "all")):
        return list(range(count))
    if isinstance(layer_slice, int) and not isinstance(layer_slice, bool):
        if layer_slice < 0 or layer_slice >= count:
            raise DesignGraphError(f"layer_slice index {layer_slice} out of range (0..{count - 1}).")
        return [layer_slice]
    if isinstance(layer_slice, str) and layer_slice.strip().lstrip("-").isdigit():
        idx = int(layer_slice.strip())
        if idx < 0 or idx >= count:
            raise DesignGraphError(f"layer_slice index {idx} out of range (0..{count - 1}).")
        return [idx]
    if isinstance(layer_slice, str):
        needle = layer_slice.strip().lower()
        matched = [i for i, role in enumerate(roles) if role.lower() == needle]
        if not matched:
            raise DesignGraphError(
                f"Unknown layer_slice role {layer_slice!r}; available: {tuple(roles)}."
            )
        return matched
    raise DesignGraphError(f"Invalid layer_slice {layer_slice!r}.")


def check_geometry_role(geometry_role: Any) -> str:
    """Return the role lower-cased and stripped; raise ``DesignGraphError`` unless it is in ``GEOMETRY_ROLES``."""
    role = str(geometry_role).strip().lower()
    if role not in GEOMETRY_ROLES:
        raise DesignGraphError(f"geometry_role must be one of {GEOMETRY_ROLES}, got {role!r}.")
    return role


def compile_generator_layers(
    params: dict[str, Any],
) -> list[tuple[str, list[tuple[list[tuple[float, float]], bool]]]]:
    """Evaluate ``generator_2d`` ``params`` into placed polylines grouped by slice role.

    Silhouettes come first (closed), then strokes (open). Applies target size, rotation,
    flips, position and deform noise. Pure Python: no ``Part``/FreeCAD needed. Raises
    :class:`DesignGraphError` for an unknown generator, bad ``target_size`` or bad
    ``output_mode``.
    """
    gen_id = str(params.get("generator_id", "") or "").strip()
    generator = get_generator(gen_id)
    if generator is None:
        raise DesignGraphError(f"Unknown shape generator '{gen_id}'.")

    target_size = float(params.get("target_size", 40.0))
    if not math.isfinite(target_size) or target_size <= 0.0:
        raise DesignGraphError(f"target_size must be positive, got {target_size!r}.")

    pos_x = float(params.get("pos_x", 0.0))
    pos_y = float(params.get("pos_y", 0.0))
    angle_deg = float(params.get("angle_deg", 0.0))
    flip_x = bool(params.get("flip_x", False))
    flip_y = bool(params.get("flip_y", False))
    output_mode = str(params.get("output_mode", "silhouette") or "silhouette")
    if output_mode not in OUTPUT_MODES:
        raise DesignGraphError(
            f"output_mode must be one of {OUTPUT_MODES}, got {output_mode!r}."
        )
    gen_params = params.get("generator_params") or {}

    noise_type = str(params.get("noise_type", "none") or "none")
    noise_strength = float(params.get("noise_strength", 0.0))
    noise_spec = (
        DeformNoiseSpec(
            noise_type=noise_type,
            strength_mm=noise_strength,
            scale_mm=float(params.get("noise_scale", 20.0)),
            seed=int(params.get("noise_seed", 0)),
            octaves=int(params.get("noise_octaves", 1)),
            roughness=float(params.get("noise_roughness", 0.5)),
        )
        if noise_type != "none" and noise_strength > 0.0
        else None
    )

    geometry_role = check_geometry_role(params.get("geometry_role", "all") or "all")
    auto_multilayer = bool(params.get("auto_multilayer", False))
    layer_slice = params.get("layer_slice", "all")

    generated = generator.generate(gen_params, output_mode=output_mode)
    if auto_multilayer:
        generated = synthesize_multilayer_shape(generated)

    layers = generated.effective_layers()
    selected_layers = tuple(
        layers[i] for i in select_layer_indices([layer.role for layer in layers], layer_slice)
    )

    out: list[tuple[str, list[tuple[list[tuple[float, float]], bool]]]] = []
    for layer in selected_layers:
        groups: list[tuple[tuple[Any, ...], bool]] = []
        if geometry_role in ("all", "cut"):
            groups.append((layer.cut, True))
        if geometry_role in ("all", "score"):
            groups.append((layer.score, False))
        placed: list[tuple[list[tuple[float, float]], bool]] = []
        for polys, closed in groups:
            for poly in polys:
                pts = _transform_points(
                    poly,
                    scale=target_size,
                    angle_deg=angle_deg,
                    pos_x=pos_x,
                    pos_y=pos_y,
                    flip_x=flip_x,
                    flip_y=flip_y,
                )
                if noise_spec is not None:
                    pts = deform_polyline(pts, noise_spec, closed=closed)
                placed.append((pts, closed))
        out.append((layer.role, placed))
    return out


def generator_slice_roles(params: dict[str, Any]) -> list[str]:
    """Return the slice roles a ``generator_2d``-style node outputs for ``params``, without building wires.

    Runs the generator (and ``synthesize_multilayer_shape`` when ``auto_multilayer``), then keeps the slices
    ``select_layer_indices`` picks for ``layer_slice``. Any failure returns ``[]`` with one debug log; the card
    then shows a single Cut/Score pair.
    """
    try:
        gen_id = str(params.get("generator_id", "") or "").strip()
        generator = get_generator(gen_id)
        if generator is None:
            return []
        output_mode = str(params.get("output_mode", "silhouette") or "silhouette")
        generated = generator.generate(params.get("generator_params") or {}, output_mode=output_mode)
        if bool(params.get("auto_multilayer", False)):
            generated = synthesize_multilayer_shape(generated)
        roles = [layer.role for layer in generated.effective_layers()]
        return [roles[i] for i in select_layer_indices(roles, params.get("layer_slice", "all"))]
    except Exception as exc:
        fld_logger.debug(f"[Generator2DNode] Could not work out slice roles; showing one pair: {exc}")
        return []


def per_slice_output_defs(params: dict[str, Any]) -> tuple[SocketDef, ...]:
    """Return ``(<cut>, <score>, ...)`` sockets, one pair per slice of ``params``, then ``Layers``."""
    sockets: list[SocketDef] = []
    for cut_name, score_name in slice_output_names(generator_slice_roles(params)):
        sockets.append(SocketDef(cut_name, SocketType.SHAPE))
        sockets.append(SocketDef(score_name, SocketType.SHAPE))
    sockets.append(SocketDef("Layers", SocketType.LAYERS))
    return tuple(sockets)


@register_design_node
class Generator2DNode(DesignNode):
    """Evaluate any Shape Library generator (parametric or static SVG) into 2D Z=0 geometry."""

    node_type = "generator_2d"
    title = QT_TRANSLATE_NOOP("Generator2DNode", "Shape Generator 2D")
    label = QT_TRANSLATE_NOOP("Generator2DNode", "Shape Generator 2D")
    category = QT_TRANSLATE_NOOP("Generator2DNode", "Generators")
    inputs = ()
    outputs = (
        SocketDef("Cut", SocketType.SHAPE),
        SocketDef("Score", SocketType.SHAPE),
        SocketDef("Layers", SocketType.LAYERS),
    )
    default_params: dict[str, Any] = {
        "generator_id": "gen:botanical/holly_leaf",
        "generator_params": {},
        "target_size": 40.0,
        "pos_x": 0.0,
        "pos_y": 0.0,
        "angle_deg": 0.0,
        "flip_x": False,
        "flip_y": False,
        "noise_type": "none",
        "noise_strength": 0.0,
        "noise_scale": 20.0,
        "noise_seed": 0,
        "noise_octaves": 1,
        "noise_roughness": 0.5,
        "border_offset_mm": 0.0,
        "border_join": "miter",
        "output_mode": "silhouette",
        "layer_slice": "all",
        "geometry_role": "all",
        "auto_multilayer": False,
    }
    default_collapsed_sections: tuple[str, ...] = DEFAULT_COLLAPSED_SECTIONS

    @classmethod
    def param_specs(cls) -> dict[str, dict[str, Any]]:
        """Return card hints and collapsible section assignments for generator parameters."""
        merged = copy.deepcopy(PLACEMENT_SPECS)
        for key in cls.default_params:
            section = placement_section_for_key(key)
            if section is not None:
                merged.setdefault(key, {})["section"] = section
        return merged

    @classmethod
    def input_socket_defs(cls, params: dict[str, Any] | None) -> tuple[SocketDef, ...]:
        """Return the subgraph's exposed inputs as sockets so parent graphs can wire them."""
        merged = {**cls.default_params, **(params or {})}
        gen_id = str(merged.get("generator_id", "") or "").strip()
        sub = get_subgraph_generator(gen_id)
        if sub is None:
            return cls.inputs
        kind_map = {
            "number": SocketType.NUMBER,
            "bool": SocketType.BOOL,
            "choice": SocketType.STRING,
        }
        return tuple(
            SocketDef(item.name, kind_map.get(item.kind, SocketType.NUMBER))
            for item in sub.inputs
        )

    @classmethod
    def output_socket_defs(cls, params: dict[str, Any] | None) -> tuple[SocketDef, ...]:
        """Return named ``SHAPE`` outputs from the subgraph file, else Cut/Score pairs per slice."""
        merged = {**cls.default_params, **(params or {})}
        gen_id = str(merged.get("generator_id", "") or "").strip()
        sub = get_subgraph_generator(gen_id)
        if sub is not None and sub.output_names:
            return tuple(SocketDef(name, SocketType.SHAPE) for name in sub.output_names)
        return per_slice_output_defs(merged)

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Compile ``params`` via its generator subgraph into 2D Z=0 geometry."""
        gen_id = str(params.get("generator_id", "") or "").strip()
        sub = get_subgraph_generator(gen_id)
        if sub is None:
            raise DesignGraphError(f"Generator '{gen_id}' has no subgraph.")
        values = {k: v for k, v in params.items() if k not in ("generator_id", "generator_params")}
        values.update(params.get("generator_params") or {})
        for k, v in inputs.items():
            if v is not None:
                values[k] = v
        evaluated = evaluate_subgraph_generator(sub, values, ctx)
        if sub.output_names:
            return evaluated
        stack = evaluated["Layers"]
        return {
            **cut_score_outputs(stack, lazy_make_compound(ctx), per_slice=True),
            "Layers": stack,
        }
