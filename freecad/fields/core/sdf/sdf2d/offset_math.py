# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Pure-Python 2D offset parameter validation, distance series, and OCC join mapping.

This module intentionally avoids importing FreeCAD, Part, or PySide so it can
be unit-tested headlessly.
"""

from __future__ import annotations

from dataclasses import dataclass
import math

VALID_DIRECTIONS: tuple[str, ...] = ("outward", "inward", "both")
VALID_CORNER_STYLES: tuple[str, ...] = ("sharp", "round", "chamfer")
VALID_OPEN_MODES: tuple[str, ...] = ("parallel", "capsule")

_CORNER_STYLE_TO_JOIN: dict[str, int] = {
    "round": 0,    # OCC GeomAbs_Arc
    "chamfer": 1,  # OCC GeomAbs_Tangent (bevel)
    "sharp": 2,    # OCC GeomAbs_Intersection (miter)
}


@dataclass(frozen=True)
class OffsetSpec:
    """Validated parameters for a 2D vector offset operation."""

    distance: float
    direction: str
    corner_style: str
    count: int
    keep_original: bool
    open_mode: str


def validate_offset_params(
    *,
    distance: float,
    direction: str = "outward",
    corner_style: str = "sharp",
    count: int = 1,
    keep_original: bool = False,
    open_mode: str = "parallel",
) -> OffsetSpec:
    """Validate and normalize 2D offset parameters into an ``OffsetSpec``."""
    dist = float(distance)
    if not math.isfinite(dist) or dist <= 0.0:
        raise ValueError(f"Offset distance must be a finite positive number, got {distance!r}")

    cnt = int(count)
    if cnt < 1:
        raise ValueError(f"Offset count must be >= 1, got {count!r}")

    if direction not in VALID_DIRECTIONS:
        raise ValueError(
            f"Invalid offset direction {direction!r}; expected one of {VALID_DIRECTIONS}"
        )

    if corner_style not in VALID_CORNER_STYLES:
        raise ValueError(
            f"Invalid corner style {corner_style!r}; expected one of {VALID_CORNER_STYLES}"
        )

    if open_mode not in VALID_OPEN_MODES:
        raise ValueError(
            f"Invalid open-vector mode {open_mode!r}; expected one of {VALID_OPEN_MODES}"
        )

    return OffsetSpec(
        distance=dist,
        direction=direction,
        corner_style=corner_style,
        count=cnt,
        keep_original=bool(keep_original),
        open_mode=open_mode,
    )


def compute_offset_distances(
    distance: float,
    direction: str,
    count: int = 1,
) -> list[float]:
    """Compute signed concentric offset distances for ``outward``, ``inward``, or ``both``."""
    spec = validate_offset_params(distance=distance, direction=direction, count=count)
    if spec.direction == "outward":
        return [spec.distance * i for i in range(1, spec.count + 1)]
    if spec.direction == "inward":
        return [-spec.distance * i for i in range(1, spec.count + 1)]
    # "both": interleaved outward (+), inward (-) per concentric step
    result: list[float] = []
    for i in range(1, spec.count + 1):
        step = spec.distance * i
        result.append(step)
        result.append(-step)
    return result


def corner_style_to_occ_join(corner_style: str) -> int:
    """Map a corner style name to the OCC ``makeOffset2D`` ``join`` integer code."""
    if corner_style not in _CORNER_STYLE_TO_JOIN:
        raise ValueError(
            f"Invalid corner style {corner_style!r}; expected one of {VALID_CORNER_STYLES}"
        )
    return _CORNER_STYLE_TO_JOIN[corner_style]
