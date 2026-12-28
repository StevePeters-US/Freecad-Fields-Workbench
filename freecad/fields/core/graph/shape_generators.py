# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Pure-Python parametric and static SVG shape generator registry (zero FreeCAD/Qt imports).

Every item in the Shape Library — whether a static ``.svg`` file or a JSON subgraph
generator in ``Resources/generators/`` — implements the unified :class:`ShapeGenerator`
interface so the Library browser, ``Generator2DNode``, and Vine Along Path can
instantiate any shape uniformly.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import math
from pathlib import Path
import random
from typing import Any

from ..sdf.sdf2d.shape_library import (
    BUILTIN_LIBRARY_DIR,
    LibraryShape,
    compute_shape_origin,
    default_user_library_dir,
    scan_library,
)
from ..sdf.sdf2d.svg_parser import parse_svg_string

Point2D = tuple[float, float]
Polyline2D = list[Point2D]

PARAM_TYPES: tuple[str, ...] = ("float", "int", "choice", "bool")
OUTPUT_MODES: tuple[str, ...] = ("silhouette", "single_line")


@dataclass(frozen=True)
class ParamDef:
    """Typed parameter specification for a :class:`ShapeGenerator`."""

    name: str
    label: str
    param_type: str
    default: Any
    min_val: float | int | None = None
    max_val: float | int | None = None
    step: float | int | None = None
    choices: tuple[str, ...] = ()
    tooltip: str = ""
    handle: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        if self.param_type not in PARAM_TYPES:
            raise ValueError(
                f"Invalid param_type {self.param_type!r}; expected one of {PARAM_TYPES}."
            )


@dataclass(frozen=True)
class GeneratedLayer:
    """One logical Cut/Score layer slice inside a :class:`GeneratedShape`."""

    role: str = "base"
    cut: tuple[Polyline2D, ...] = ()
    score: tuple[Polyline2D, ...] = ()

    def __post_init__(self) -> None:
        cleaned = str(self.role).strip()
        if not cleaned:
            raise ValueError("GeneratedLayer.role must be non-empty.")
        object.__setattr__(self, "role", cleaned)


@dataclass(frozen=True)
class GeneratedShape:
    """Normalized 2D vector output produced by a :class:`ShapeGenerator`.

    Coordinates are normalized so the shape's primary extent is ~1.0 unit and
    its placement pivot sits at ``(0.0, 0.0)`` (stem base for botanical shapes,
    bounding-box center for symmetric ornaments).
    """

    silhouettes: tuple[Polyline2D, ...]
    strokes: tuple[Polyline2D, ...] = ()
    pivot: Point2D = (0.0, 0.0)
    bounds: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    layers: tuple[GeneratedLayer, ...] = ()

    def effective_layers(self) -> tuple[GeneratedLayer, ...]:
        """Return explicit ``layers`` if populated, else a single ``base`` layer."""
        if self.layers:
            return self.layers
        return (GeneratedLayer(role="base", cut=self.silhouettes, score=self.strokes),)


def _compute_bounds(
    silhouettes: Sequence[Polyline2D],
    strokes: Sequence[Polyline2D],
) -> tuple[float, float, float, float]:
    xs: list[float] = []
    ys: list[float] = []
    for poly in (*silhouettes, *strokes):
        for x, y in poly:
            xs.append(float(x))
            ys.append(float(y))
    if not xs:
        return (0.0, 0.0, 0.0, 0.0)
    return (min(xs), min(ys), max(xs), max(ys))


def _ensure_closed(poly: Polyline2D) -> Polyline2D:
    if len(poly) < 2:
        return list(poly)
    out = [(float(x), float(y)) for x, y in poly]
    dx = out[0][0] - out[-1][0]
    dy = out[0][1] - out[-1][1]
    if dx * dx + dy * dy > 1e-12:
        out.append(out[0])
    return out


def _fit_unit_extent(
    silhouettes: Sequence[Polyline2D],
    strokes: Sequence[Polyline2D] = (),
    *,
    limit: float = 1.0,
) -> tuple[tuple[Polyline2D, ...], tuple[Polyline2D, ...]]:
    """Uniformly scale about the pivot ``(0, 0)`` so the max extent is at most ``limit``.

    Shapes already within ``limit`` are returned unchanged, so the stem base / pivot
    stays at the origin and default shapes keep their size.
    """
    x0, y0, x1, y1 = _compute_bounds(silhouettes, strokes)
    extent = max(x1 - x0, y1 - y0)
    if extent <= limit or extent <= 0.0:
        return tuple(silhouettes), tuple(strokes)
    k = limit / extent

    def _scale(poly: Polyline2D) -> Polyline2D:
        return [(float(x) * k, float(y) * k) for x, y in poly]

    return tuple(_scale(p) for p in silhouettes), tuple(_scale(p) for p in strokes)


def _polygon_area(poly: Polyline2D) -> float:
    if len(poly) < 3:
        return 0.0
    total = 0.0
    for i in range(len(poly) - 1):
        x0, y0 = poly[i]
        x1, y1 = poly[i + 1]
        total += x0 * y1 - x1 * y0
    return 0.5 * total


def _poly_bbox(poly: Polyline2D) -> tuple[float, float, float, float]:
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return (min(xs), min(ys), max(xs), max(ys))


def _bbox_contains(
    outer: tuple[float, float, float, float],
    inner: tuple[float, float, float, float],
    tol: float = 1e-6,
) -> bool:
    return (
        outer[0] - tol <= inner[0]
        and outer[1] - tol <= inner[1]
        and outer[2] + tol >= inner[2]
        and outer[3] + tol >= inner[3]
    )


def synthesize_multilayer_shape(
    shape: GeneratedShape,
    *,
    layer_count: int = 2,
) -> GeneratedShape:
    """Derive an ``N``-layer Cut/Score stack from any single-layer :class:`GeneratedShape`.

    Shapes that already define 2+ explicit ``layers`` are returned unchanged.
    """
    if not isinstance(layer_count, int) or isinstance(layer_count, bool) or layer_count < 1:
        raise ValueError(f"layer_count must be >= 1, got {layer_count!r}.")
    if len(shape.layers) >= 2:
        return shape
    if layer_count == 1:
        return GeneratedShape(
            silhouettes=shape.silhouettes,
            strokes=shape.strokes,
            pivot=shape.pivot,
            bounds=shape.bounds,
            layers=shape.effective_layers(),
        )

    ranked = sorted(
        (
            (abs(_polygon_area(poly)), _poly_bbox(poly), idx)
            for idx, poly in enumerate(shape.silhouettes)
            if len(poly) >= 2
        ),
        key=lambda item: item[0],
        reverse=True,
    )
    outer_indices: set[int] = set()
    outer_boxes: list[tuple[float, tuple[float, float, float, float]]] = []
    for area, bbox, idx in ranked:
        if any(
            o_area > area + 1e-9 and _bbox_contains(o_bbox, bbox)
            for o_area, o_bbox in outer_boxes
        ):
            continue
        outer_indices.add(idx)
        outer_boxes.append((area, bbox))

    outer_polys = tuple(
        poly for idx, poly in enumerate(shape.silhouettes) if idx in outer_indices
    )
    interior_polys = tuple(
        poly for idx, poly in enumerate(shape.silhouettes) if idx not in outer_indices
    )

    base_layer = GeneratedLayer(role="base", cut=outer_polys, score=())
    if interior_polys or shape.strokes:
        upper_cut = outer_polys + interior_polys
        if layer_count > 2 and shape.strokes:
            layers: list[GeneratedLayer] = [
                base_layer,
                GeneratedLayer(role="detail", cut=upper_cut, score=()),
                GeneratedLayer(role="top", cut=(), score=shape.strokes),
            ]
        else:
            layers = [
                base_layer,
                GeneratedLayer(role="upper", cut=upper_cut, score=shape.strokes),
            ]
    else:
        layers = [
            base_layer,
            GeneratedLayer(role="upper", cut=shape.silhouettes, score=()),
        ]

    while len(layers) < layer_count:
        layers.append(GeneratedLayer(role=f"layer_{len(layers) + 1}"))

    return GeneratedShape(
        silhouettes=shape.silhouettes,
        strokes=shape.strokes,
        pivot=shape.pivot,
        bounds=shape.bounds,
        layers=tuple(layers),
    )


_FALSE_STRINGS: frozenset[str] = frozenset({"false", "0", "no", "off", ""})
_TRUE_STRINGS: frozenset[str] = frozenset({"true", "1", "yes", "on"})


def coerce_bool(val: Any, default: bool) -> bool:
    """Read a bool param. Strings are parsed by meaning; other values use ``bool()``.

    Unrecognised strings (e.g. ``"maybe"``) and ``None`` return ``default`` rather than
    being treated as truthy/falsy, since ``bool("false")`` is True.
    """
    if val is None:
        return default
    if isinstance(val, str):
        text = val.strip().lower()
        if text in _FALSE_STRINGS:
            return False
        if text in _TRUE_STRINGS:
            return True
        return default
    return bool(val)


class ShapeGenerator:
    """Base class for all Shape Library generators (parametric and static SVG)."""

    generator_id: str = ""
    name: str = ""
    category: str = "General"
    source: str = "generator"
    tags: tuple[str, ...] = ()
    is_parametric: bool = True

    def params_schema(self) -> tuple[ParamDef, ...]:
        """Return the ordered parameter definitions for this generator."""
        return ()

    def presets(self) -> dict[str, dict[str, Any]]:
        """Return named parameter presets ``{label: params_dict}`` for this generator."""
        return {}

    def default_params(self) -> dict[str, Any]:
        """Return a fresh dict of default parameter values."""
        return {p.name: p.default for p in self.params_schema()}

    def validate_params(self, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Coerce and clamp ``params`` against :meth:`params_schema`."""
        raw = dict(params or {})
        out: dict[str, Any] = {}
        for pdef in self.params_schema():
            val = raw.get(pdef.name, pdef.default)
            if pdef.param_type == "float":
                try:
                    fval = float(val)
                except (TypeError, ValueError):
                    fval = float(pdef.default)
                if not math.isfinite(fval):
                    fval = float(pdef.default)
                if pdef.min_val is not None:
                    fval = max(float(pdef.min_val), fval)
                if pdef.max_val is not None:
                    fval = min(float(pdef.max_val), fval)
                out[pdef.name] = fval
            elif pdef.param_type == "int":
                try:
                    fval = float(val)
                except (TypeError, ValueError):
                    fval = float("nan")
                if not math.isfinite(fval):
                    ival = int(pdef.default)
                else:
                    ival = int(round(fval))
                if pdef.min_val is not None:
                    ival = max(int(pdef.min_val), ival)
                if pdef.max_val is not None:
                    ival = min(int(pdef.max_val), ival)
                out[pdef.name] = ival
            elif pdef.param_type == "bool":
                out[pdef.name] = coerce_bool(val, bool(pdef.default))
            elif pdef.param_type == "choice":
                sval = str(val)
                if pdef.choices and sval not in pdef.choices:
                    sval = str(pdef.default)
                out[pdef.name] = sval
        return out

    @staticmethod
    def _check_output_mode(output_mode: str) -> None:
        """Raise ``ValueError`` for an ``output_mode`` not in :data:`OUTPUT_MODES`."""
        if output_mode not in OUTPUT_MODES:
            raise ValueError(
                f"Unknown output_mode {output_mode!r}; expected one of {OUTPUT_MODES}."
            )

    def generate(
        self,
        params: Mapping[str, Any] | None = None,
        *,
        output_mode: str = "silhouette",
    ) -> GeneratedShape:
        """Generate normalized 2D vector geometry."""
        raise NotImplementedError


class StaticSvgGenerator(ShapeGenerator):
    """Wraps a static ``LibraryShape`` SVG file as a :class:`ShapeGenerator`."""

    is_parametric: bool = False

    def __init__(self, shape: LibraryShape) -> None:
        self.shape = shape
        self.generator_id = shape.shape_id
        self.name = shape.name
        self.category = shape.category
        self.source = shape.source
        self.tags = shape.tags

    def generate(
        self,
        params: Mapping[str, Any] | None = None,
        *,
        output_mode: str = "silhouette",
    ) -> GeneratedShape:
        self._check_output_mode(output_mode)
        svg_xml = Path(self.shape.path).read_text(encoding="utf-8")
        svg_doc = parse_svg_string(svg_xml)

        raw_closed: list[Polyline2D] = []
        raw_open: list[Polyline2D] = []
        xs: list[float] = []
        ys: list[float] = []

        for layer in svg_doc.layers:
            for poly in layer.polylines:
                pts = [(float(x), float(y)) for x, y in poly.points]
                if len(pts) < 2:
                    continue
                for x, y in pts:
                    xs.append(x)
                    ys.append(y)
                if poly.closed or (
                    len(pts) >= 3
                    and (pts[0][0] - pts[-1][0]) ** 2 + (pts[0][1] - pts[-1][1]) ** 2 < 1e-6
                ):
                    raw_closed.append(_ensure_closed(pts))
                else:
                    raw_open.append(pts)

        if not xs:
            return GeneratedShape(silhouettes=(), strokes=(), pivot=(0.0, 0.0))

        ox, oy = compute_shape_origin(xs, ys, category=self.category, name=self.name)
        extent = max(max(xs) - min(xs), max(ys) - min(ys))
        inv = (1.0 / extent) if extent > 1e-9 else 1.0

        def _norm(poly: Polyline2D) -> Polyline2D:
            return [((x - ox) * inv, (y - oy) * inv) for x, y in poly]

        silhouettes = tuple(_norm(p) for p in raw_closed)
        strokes = tuple(_norm(p) for p in raw_open)
        return GeneratedShape(
            silhouettes=silhouettes,
            strokes=strokes,
            pivot=(0.0, 0.0),
            bounds=_compute_bounds(silhouettes, strokes),
        )


def jitter_generator_params(
    generator: ShapeGenerator,
    base_params: Mapping[str, Any] | None,
    jitter_amount: float,
    rng: random.Random,
) -> dict[str, Any]:
    """Deterministically perturb numeric generator parameters within their valid bounds.

    ``jitter_amount`` is clamped to ``[0.0, 1.0]``; ``0.0`` returns the validated
    ``base_params`` unchanged. Each numeric parameter is perturbed by up to
    ``±jitter_amount * 0.25 * (max_val - min_val)``.
    """
    validated = generator.validate_params(base_params)
    amt = max(0.0, min(1.0, float(jitter_amount)))
    if amt <= 0.0:
        return validated

    jittered = dict(validated)
    for pdef in generator.params_schema():
        if pdef.param_type == "float" and pdef.min_val is not None and pdef.max_val is not None:
            span = float(pdef.max_val) - float(pdef.min_val)
            delta = rng.uniform(-1.0, 1.0) * amt * 0.25 * span
            val = float(validated[pdef.name]) + delta
            jittered[pdef.name] = max(float(pdef.min_val), min(float(pdef.max_val), val))
        elif pdef.param_type == "int" and pdef.min_val is not None and pdef.max_val is not None:
            span = int(pdef.max_val) - int(pdef.min_val)
            max_step = max(1, int(round(amt * 0.25 * span))) if span > 0 else 0
            if max_step > 0 and rng.random() >= amt * 0.5:
                delta_i = rng.randint(-max_step, max_step)
                val_i = int(validated[pdef.name]) + delta_i
                jittered[pdef.name] = max(int(pdef.min_val), min(int(pdef.max_val), val_i))
    return jittered


# ---------------------------------------------------------------------------
# Registry & Unified Discovery
# ---------------------------------------------------------------------------

GENERATOR_REGISTRY: dict[str, ShapeGenerator] = {}
OUTLINE_MATHS: dict[str, ShapeGenerator] = {}


def register_generator(generator: ShapeGenerator) -> ShapeGenerator:
    """Register a parametric :class:`ShapeGenerator` instance by ``generator_id``."""
    if not generator.generator_id:
        raise ValueError("ShapeGenerator.generator_id cannot be empty.")
    GENERATOR_REGISTRY[generator.generator_id] = generator
    return generator


def outline_maths(generator_id: str) -> ShapeGenerator | None:
    """Return the outline maths for a file-backed generator, or ``None``."""
    return OUTLINE_MATHS.get(generator_id)


from .subgraph_shape_generator import (  # noqa: E402
    GENERATOR_GRAPH_DIR,
    load_subgraph_shape_generator,
)


def _discover_subgraph_generators() -> None:
    """Register every public generator subgraph JSON in ``Resources/generators/``."""
    if not GENERATOR_GRAPH_DIR.is_dir():
        return
    for path in sorted(GENERATOR_GRAPH_DIR.glob("*.json")):
        adapter = load_subgraph_shape_generator(path)
        if adapter is not None:
            register_generator(adapter)


_discover_subgraph_generators()


def list_parametric_generators() -> list[ShapeGenerator]:
    """Return all registered parametric generators sorted by category and name."""
    return sorted(
        GENERATOR_REGISTRY.values(),
        key=lambda g: (g.category.lower(), g.name.lower()),
    )


def list_all_library_generators(
    builtin_dir: Path | None = BUILTIN_LIBRARY_DIR,
    user_dir: Path | None = None,
) -> list[ShapeGenerator]:
    """Return all parametric generators plus ``StaticSvgGenerator`` wrappers for all library SVGs."""
    if user_dir is None:
        user_dir = default_user_library_dir()
    generators: list[ShapeGenerator] = list(list_parametric_generators())
    for shape in scan_library(builtin_dir=builtin_dir, user_dir=user_dir):
        generators.append(StaticSvgGenerator(shape))
    generators.sort(
        key=lambda g: (
            g.category.lower(),
            0 if g.is_parametric else 1,
            g.name.lower(),
        )
    )
    return generators


def get_generator(
    generator_id: str,
    *,
    builtin_dir: Path | None = BUILTIN_LIBRARY_DIR,
    user_dir: Path | None = None,
) -> ShapeGenerator | None:
    """Resolve a parametric generator or static SVG generator by ``generator_id``."""
    if not generator_id:
        return None
    if generator_id in GENERATOR_REGISTRY:
        return GENERATOR_REGISTRY[generator_id]
    if user_dir is None:
        user_dir = default_user_library_dir()
    for shape in scan_library(builtin_dir=builtin_dir, user_dir=user_dir):
        if shape.shape_id == generator_id:
            return StaticSvgGenerator(shape)
    return None
