# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Pure-Python 2D radial and linear array parameter validation and transform math.

Every function returns plain ``(dx, dy, angle_deg)`` placements. This module
intentionally avoids importing FreeCAD, Part, or PySide so it can be
unit-tested headlessly.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

MAX_ARRAY_COPIES = 10_000
"""Most copies one array node may build; more would stall a recompute."""


@dataclass(frozen=True)
class ArrayInstanceTransform:
    """Placement of one array copy: XY translation and Z-axis rotation in degrees."""

    dx: float
    dy: float
    angle_deg: float


@dataclass(frozen=True)
class RadialArraySpec:
    """Validated parameters for a circular (radial) array."""

    count: int = 8
    radius: float = 50.0
    start_angle_deg: float = 0.0
    sweep_angle_deg: float = 360.0
    center_x: float = 0.0
    center_y: float = 0.0
    rotate_items: bool = True
    include_endpoint: bool = False


@dataclass(frozen=True)
class LinearArraySpec:
    """Validated parameters for a 1D or 2D grid (linear) array."""

    count_x: int = 3
    count_y: int = 1
    spacing_x: float = 20.0
    spacing_y: float = 20.0
    angle_deg: float = 0.0
    row_stagger: float = 0.0


def _coerce_count(value: Any, name: str) -> int:
    """Return ``value`` as an ``int`` count >= 1, rejecting booleans and fractions."""
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer count, got {value!r}")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if not isinstance(value, int):
        raise ValueError(f"{name} must be an integer count, got {value!r}")
    if value < 1:
        raise ValueError(f"{name} must be >= 1, got {value!r}")
    return value


def _require_finite(value: Any, name: str) -> float:
    """Return ``value`` as a finite float or raise ``ValueError``."""
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return number


@dataclass(frozen=True)
class RingScatterSpec:
    """Validated parameters for a ring scatter that skips a focal gap."""

    count: int = 8
    radius: float = 120.0
    start_angle_deg: float = 0.0
    focal_angle_deg: float = 90.0
    clearance_deg: float = 0.0
    orient_to_ring: bool = True


def angular_distance_deg(a_deg: float, b_deg: float) -> float:
    """Smallest angular separation in degrees in ``[0, 180]``."""
    diff = abs((float(a_deg) - float(b_deg)) % 360.0)
    return 360.0 - diff if diff > 180.0 else diff


def radial_positions_avoiding_focal(
    count: int,
    radius: float,
    *,
    focal_angle_deg: float = 90.0,
    clearance_deg: float = 0.0,
    start_angle_deg: float = 0.0,
) -> list[tuple[float, float, float]]:
    """Return ``(x, y, angle_deg)`` placements around a circle of ``radius``.

    Any placement within ``clearance_deg`` of ``focal_angle_deg`` is omitted so
    scattered accents/ornaments do not collide with the main focal bow.
    """
    n = max(0, int(count))
    r = max(0.0, float(radius))
    if n == 0:
        return []
    step = 360.0 / float(n)
    out: list[tuple[float, float, float]] = []
    for idx in range(n):
        angle = (float(start_angle_deg) + idx * step) % 360.0
        if clearance_deg > 0.0 and angular_distance_deg(angle, focal_angle_deg) < float(clearance_deg):
            continue
        rad = math.radians(angle)
        out.append((r * math.cos(rad), r * math.sin(rad), angle))
    return out


def validate_ring_scatter_params(
    *,
    count: Any,
    radius: Any,
    start_angle_deg: Any,
    focal_angle_deg: Any,
    clearance_deg: Any,
    orient_to_ring: Any,
) -> RingScatterSpec:
    """Validate ring scatter parameters and return a ``RingScatterSpec``."""
    cnt = _coerce_count(count, "Ring scatter count")
    if cnt > MAX_ARRAY_COPIES:
        raise ValueError(f"Ring scatter count must be <= {MAX_ARRAY_COPIES}, got {cnt}")
    rad = _require_finite(radius, "Ring scatter radius")
    if rad < 0.0:
        raise ValueError(f"Ring scatter radius must be >= 0, got {radius!r}")
    clear = _require_finite(clearance_deg, "Ring scatter clearance")
    if not 0.0 <= clear <= 180.0:
        raise ValueError(f"Ring scatter clearance must be within 0..180, got {clearance_deg!r}")
    return RingScatterSpec(
        count=cnt,
        radius=rad,
        start_angle_deg=_require_finite(start_angle_deg, "Ring scatter start angle"),
        focal_angle_deg=_require_finite(focal_angle_deg, "Ring scatter focal angle"),
        clearance_deg=clear,
        orient_to_ring=bool(orient_to_ring),
    )


def compute_ring_scatter_transforms(spec: RingScatterSpec) -> list[ArrayInstanceTransform]:
    """Return the placements of a ring scatter, omitting those inside the focal gap."""
    places = radial_positions_avoiding_focal(
        spec.count,
        spec.radius,
        focal_angle_deg=spec.focal_angle_deg,
        clearance_deg=spec.clearance_deg,
        start_angle_deg=spec.start_angle_deg,
    )
    return [
        ArrayInstanceTransform(dx=x, dy=y, angle_deg=angle if spec.orient_to_ring else 0.0)
        for x, y, angle in places
    ]


def validate_radial_array_params(
    *,
    count: int = 8,
    radius: float = 50.0,
    start_angle_deg: float = 0.0,
    sweep_angle_deg: float = 360.0,
    center_x: float = 0.0,
    center_y: float = 0.0,
    rotate_items: bool = True,
    include_endpoint: bool = False,
) -> RadialArraySpec:
    """Validate radial array parameters and return a ``RadialArraySpec``."""
    cnt = _coerce_count(count, "Radial array count")
    if cnt > MAX_ARRAY_COPIES:
        raise ValueError(f"Radial array count must be <= {MAX_ARRAY_COPIES}, got {cnt}")
    rad = _require_finite(radius, "Radial array radius")
    if rad < 0.0:
        raise ValueError(f"Radial array radius must be >= 0, got {radius!r}")
    return RadialArraySpec(
        count=cnt,
        radius=rad,
        start_angle_deg=_require_finite(start_angle_deg, "Radial start angle"),
        sweep_angle_deg=_require_finite(sweep_angle_deg, "Radial sweep angle"),
        center_x=_require_finite(center_x, "Radial center X"),
        center_y=_require_finite(center_y, "Radial center Y"),
        rotate_items=bool(rotate_items),
        include_endpoint=bool(include_endpoint),
    )


def validate_linear_array_params(
    *,
    count_x: int = 3,
    count_y: int = 1,
    spacing_x: float = 20.0,
    spacing_y: float = 20.0,
    angle_deg: float = 0.0,
    row_stagger: float = 0.0,
) -> LinearArraySpec:
    """Validate linear array parameters and return a ``LinearArraySpec``."""
    cnt_x = _coerce_count(count_x, "Linear array count X")
    cnt_y = _coerce_count(count_y, "Linear array count Y")
    if cnt_x * cnt_y > MAX_ARRAY_COPIES:
        raise ValueError(
            f"Linear array has {cnt_x * cnt_y} copies ({cnt_x} x {cnt_y}); "
            f"the limit is {MAX_ARRAY_COPIES}"
        )
    return LinearArraySpec(
        count_x=cnt_x,
        count_y=cnt_y,
        spacing_x=_require_finite(spacing_x, "Linear spacing X"),
        spacing_y=_require_finite(spacing_y, "Linear spacing Y"),
        angle_deg=_require_finite(angle_deg, "Linear grid angle"),
        row_stagger=_require_finite(row_stagger, "Linear row stagger"),
    )


def compute_radial_transforms(spec: RadialArraySpec) -> list[ArrayInstanceTransform]:
    """Return the placements of a radial array described by ``spec``."""
    if spec.count == 1:
        step = 0.0
    elif spec.include_endpoint and abs(spec.sweep_angle_deg) < 360.0:
        step = spec.sweep_angle_deg / (spec.count - 1)
    else:
        step = spec.sweep_angle_deg / spec.count

    result: list[ArrayInstanceTransform] = []
    for i in range(spec.count):
        theta_deg = spec.start_angle_deg + i * step
        rad = math.radians(theta_deg)
        result.append(
            ArrayInstanceTransform(
                dx=spec.center_x + spec.radius * math.cos(rad),
                dy=spec.center_y + spec.radius * math.sin(rad),
                angle_deg=theta_deg if spec.rotate_items else 0.0,
            )
        )
    return result


def compute_linear_transforms(spec: LinearArraySpec) -> list[ArrayInstanceTransform]:
    """Return the placements of a linear grid described by ``spec``, row-major.

    The local grid basis is rotated by ``spec.angle_deg``; every returned
    instance has ``angle_deg == 0.0``.
    """
    rad = math.radians(spec.angle_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)

    result: list[ArrayInstanceTransform] = []
    for iy in range(spec.count_y):
        for ix in range(spec.count_x):
            u = ix * spec.spacing_x + (spec.row_stagger if iy % 2 == 1 else 0.0)
            v = iy * spec.spacing_y
            result.append(
                ArrayInstanceTransform(
                    dx=u * cos_a - v * sin_a,
                    dy=u * sin_a + v * cos_a,
                    angle_deg=0.0,
                )
            )
    return result
