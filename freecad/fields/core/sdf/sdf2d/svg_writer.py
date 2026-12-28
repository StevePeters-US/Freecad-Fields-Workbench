# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Pure-Python SVG writer for Fields (zero FreeCAD imports).

Converts 2D polylines grouped into named layers from FreeCAD's Y-up millimeter
coordinate system into clean, standards-compliant SVG with Inkscape layer
metadata.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any, Sequence
from xml.sax.saxutils import escape


@dataclass(frozen=True)
class SvgExportPath:
    """A single 2D polyline path to be emitted as an SVG ``<path>``."""

    points: Sequence[tuple[float, float]]
    closed: bool = False


@dataclass(frozen=True)
class SvgExportLayer:
    """A named layer of 2D paths with a hex stroke color.

    With ``split_cut_score`` the layer group holds a "Cut" sub-group (``paths``, stroked
    ``stroke_color``), a "Score" sub-group (``score_paths``, stroked ``score_color``),
    and an "Engrave" sub-group (``engrave_paths``, stroked ``engrave_color``).
    """

    name: str
    paths: Sequence[SvgExportPath]
    stroke_color: str = "#000000"
    score_paths: Sequence[SvgExportPath] = ()
    score_color: str = "#0000FF"
    split_cut_score: bool = False
    engrave_paths: Sequence[SvgExportPath] = ()
    engrave_color: str = "#008000"


def _format_num(value: float, precision: int) -> str:
    """Format a float with up to ``precision`` decimal places, trimming zeros."""
    text = f"{value:.{precision}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in ("-0", ""):
        return "0"
    return text


def _escape_attr(value: str) -> str:
    """Escape a string for safe inclusion inside a double-quoted XML attribute."""
    return escape(value, {'"': "&quot;"})


def _sanitize_layer_id(name: str, used_ids: set[str]) -> str:
    """Generate a unique XML ``id`` from a layer name."""
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", name.strip()).strip("_")
    return _unique_id(f"layer-{cleaned}" if cleaned else "layer", used_ids)


def _unique_id(base: str, used_ids: set[str]) -> str:
    """Return ``base``, or ``base-2``, ``base-3``… the first not in ``used_ids``; records it."""
    candidate = base
    suffix = 2
    while candidate in used_ids:
        candidate = f"{base}-{suffix}"
        suffix += 1
    used_ids.add(candidate)
    return candidate


def _compute_bounds(
    layers: Sequence[SvgExportLayer],
) -> tuple[float, float, float, float]:
    """Return ``(min_x, min_y, max_x, max_y)`` across all drawable paths."""
    min_x = float("inf")
    min_y = float("inf")
    max_x = float("-inf")
    max_y = float("-inf")
    found = False

    for layer in layers:
        for path in (*layer.paths, *layer.score_paths, *layer.engrave_paths):
            if len(path.points) < 2:
                continue
            for x, y in path.points:
                fx = float(x)
                fy = float(y)
                if fx < min_x:
                    min_x = fx
                if fx > max_x:
                    max_x = fx
                if fy < min_y:
                    min_y = fy
                if fy > max_y:
                    max_y = fy
                found = True

    if not found:
        raise ValueError("No exportable geometry found.")

    return min_x, min_y, max_x, max_y


def _build_path_d(
    path: SvgExportPath,
    min_x: float,
    max_y: float,
    margin: float,
    precision: int,
) -> str:
    """Build the SVG ``d`` attribute string for a single ``SvgExportPath``."""
    parts: list[str] = []
    for idx, (x, y) in enumerate(path.points):
        sx = _format_num((float(x) - min_x) + margin, precision)
        sy = _format_num((max_y - float(y)) + margin, precision)
        cmd = "M" if idx == 0 else "L"
        parts.append(f"{cmd} {sx} {sy}")
    if path.closed:
        parts.append("Z")
    return " ".join(parts)


def build_svg_string(
    layers: Sequence[SvgExportLayer],
    *,
    margin: float = 0.0,
    stroke_width: float = 0.25,
    precision: int = 4,
    bounds: tuple[float, float, float, float] | None = None,
    fixed_bounds: tuple[float, float, float, float] | None = None,
    white_background: bool = False,
) -> str:
    """Serialize ``layers`` into a standards-compliant SVG document string.

    Coordinates are shifted to a tight bounding box with ``margin`` (mm) on all
    sides and Y-flipped from FreeCAD's Y-up convention to SVG's Y-down
    convention. Raises ``ValueError`` when no drawable geometry is present
    unless ``fixed_bounds`` is provided.
    ``bounds`` (``min_x, min_y, max_x, max_y``) overrides the tight box when
    geometry is present; ``fixed_bounds`` overrides ``_compute_bounds(layers)``
    directly so paired Cut and Score SVGs — including empty Score SVGs — share
    byte-identical ``width``, ``height``, and ``viewBox``.
    ``white_background`` adds a stroke-less white rectangle in its own first
    "Background" layer, for image viewers; laser software imports it as a shape.
    """
    if margin < 0.0:
        raise ValueError("margin must be non-negative.")
    if stroke_width <= 0.0:
        raise ValueError("stroke_width must be positive.")

    if fixed_bounds is not None:
        if len(fixed_bounds) != 4:
            raise ValueError("fixed_bounds must be a 4-tuple (min_x, min_y, max_x, max_y).")
        min_x, min_y, max_x, max_y = (float(v) for v in fixed_bounds)
        if max_x < min_x or max_y < min_y:
            raise ValueError("fixed_bounds must satisfy min_x <= max_x and min_y <= max_y.")
    else:
        tight = _compute_bounds(layers)
        min_x, min_y, max_x, max_y = bounds if bounds is not None else tight
    width = (max_x - min_x) + 2.0 * margin
    height = (max_y - min_y) + 2.0 * margin

    w_str = _format_num(width, precision)
    h_str = _format_num(height, precision)
    sw_str = _format_num(stroke_width, precision)

    lines: list[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<svg xmlns="http://www.w3.org/2000/svg"',
        '     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"',
        f'     width="{w_str}mm" height="{h_str}mm" viewBox="0 0 {w_str} {h_str}">',
    ]

    used_ids: set[str] = set()
    if white_background:
        used_ids.add("Background")
        lines.append('  <g id="Background" inkscape:groupmode="layer" inkscape:label="Background">')
        lines.append(
            f'    <rect x="0" y="0" width="{w_str}" height="{h_str}" fill="#ffffff" stroke="none" />'
        )
        lines.append("  </g>")
    for layer in layers:
        valid_paths = [p for p in layer.paths if len(p.points) >= 2]
        if layer.split_cut_score:
            valid_score = [p for p in layer.score_paths if len(p.points) >= 2]
            valid_engrave = [p for p in layer.engrave_paths if len(p.points) >= 2]
            if not valid_paths and not valid_score and not valid_engrave:
                continue
            layer_id = _sanitize_layer_id(layer.name, used_ids)
            lines.append(
                f'  <g id="{layer_id}" inkscape:groupmode="layer"'
                f' inkscape:label="{_escape_attr(layer.name)}" fill="none"'
                f' stroke-width="{sw_str}">'
            )
            for kind, kind_paths, color in (
                ("Cut", valid_paths, layer.stroke_color),
                ("Score", valid_score, layer.score_color),
                ("Engrave", valid_engrave, layer.engrave_color),
            ):
                if not kind_paths:
                    continue
                sub_id = _unique_id(f"{layer_id}-{kind}", used_ids)
                lines.append(
                    f'    <g id="{sub_id}" inkscape:label="{kind}"'
                    f' stroke="{_escape_attr(color or "#000000")}">'
                )
                for path in kind_paths:
                    d_str = _build_path_d(path, min_x, max_y, margin, precision)
                    lines.append(f'      <path d="{d_str}" />')
                lines.append("    </g>")
            lines.append("  </g>")
            continue
        if not valid_paths:
            continue
        layer_id = _sanitize_layer_id(layer.name, used_ids)
        label_attr = _escape_attr(layer.name)
        color_attr = _escape_attr(layer.stroke_color or "#000000")
        lines.append(
            f'  <g id="{layer_id}" inkscape:groupmode="layer"'
            f' inkscape:label="{label_attr}" fill="none"'
            f' stroke="{color_attr}" stroke-width="{sw_str}">'
        )
        for path in valid_paths:
            d_str = _build_path_d(path, min_x, max_y, margin, precision)
            lines.append(f'    <path d="{d_str}" />')
        lines.append("  </g>")

    lines.append("</svg>")
    return "\n".join(lines) + "\n"


def write_svg_file(
    file_path: str | Path,
    layers: Sequence[SvgExportLayer],
    *,
    fixed_bounds: tuple[float, float, float, float] | None = None,
    **kwargs: Any,
) -> Path:
    """Write ``layers`` to ``file_path`` as a UTF-8 SVG file and return its ``Path``."""
    svg_text = build_svg_string(layers, fixed_bounds=fixed_bounds, **kwargs)
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(svg_text, encoding="utf-8")
    return path
