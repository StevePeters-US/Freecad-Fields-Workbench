# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Pure-Python 2D radial symmetry & snowflake geometry math (zero FreeCAD imports)."""

from __future__ import annotations

from dataclasses import dataclass
import math
import random
from typing import Any

RADIAL_PRESETS: tuple[str, ...] = ("snowflake", "rosette", "sunburst")
OUTPUT_MODES: tuple[str, ...] = ("silhouette", "single_line")
TIP_STYLES: tuple[str, ...] = ("pointed", "diamond", "rounded", "flat")

MIN_FOLDS: int = 3
MAX_FOLDS: int = 24
MAX_BRANCH_LEVELS: int = 4

_MIN_BRANCH_ANGLE_DEG: float = 15.0
_MAX_BRANCH_ANGLE_DEG: float = 85.0
_MIN_BRANCH_LENGTH_RATIO: float = 0.1
_MAX_BRANCH_LENGTH_RATIO: float = 0.85
_SEGMENT_EPS: float = 1e-9

Point2D = tuple[float, float]
Segment2D = tuple[Point2D, Point2D]


@dataclass(frozen=True)
class RadialShapeSpec:
    """Validated parameters for a procedural 2D radial shape."""

    preset: str = "snowflake"
    folds: int = 6
    radius: float = 50.0
    arm_width: float = 3.0
    hub_radius: float = 8.0
    branch_levels: int = 2
    branch_angle_deg: float = 55.0
    branch_length_ratio: float = 0.42
    tip_style: str = "pointed"
    inner_cutout: bool = True
    output_mode: str = "silhouette"
    seed: int = 0
    center_x: float = 0.0
    center_y: float = 0.0
    rotation_deg: float = 0.0


def _coerce_finite_float(value: Any, name: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a finite number, got {value!r}") from exc
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return result


def _coerce_int(value: Any, name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer, got bool {value!r}")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer, got {value!r}") from exc


def validate_radial_shape_params(params: dict[str, Any]) -> RadialShapeSpec:
    """Coerce and validate radial shape parameters into a ``RadialShapeSpec``."""
    defaults = RadialShapeSpec()
    raw = dict(params or {})

    preset = str(raw.get("preset", defaults.preset)).strip().lower()
    if preset not in RADIAL_PRESETS:
        raise ValueError(f"Unknown preset {preset!r}; expected one of {RADIAL_PRESETS}")

    output_mode = str(raw.get("output_mode", defaults.output_mode)).strip().lower()
    if output_mode not in OUTPUT_MODES:
        raise ValueError(
            f"Unknown output_mode {output_mode!r}; expected one of {OUTPUT_MODES}"
        )

    tip_style = str(raw.get("tip_style", defaults.tip_style)).strip().lower()
    if tip_style not in TIP_STYLES:
        raise ValueError(f"Unknown tip_style {tip_style!r}; expected one of {TIP_STYLES}")

    folds = _coerce_int(raw.get("folds", defaults.folds), "folds")
    if folds < MIN_FOLDS or folds > MAX_FOLDS:
        raise ValueError(
            f"folds must be in [{MIN_FOLDS}, {MAX_FOLDS}], got {folds}"
        )

    radius = _coerce_finite_float(raw.get("radius", defaults.radius), "radius")
    if radius <= 0.0:
        raise ValueError(f"radius must be > 0, got {radius}")

    arm_width = _coerce_finite_float(raw.get("arm_width", defaults.arm_width), "arm_width")
    if arm_width <= 0.0:
        raise ValueError(f"arm_width must be > 0, got {arm_width}")

    hub_radius = _coerce_finite_float(raw.get("hub_radius", defaults.hub_radius), "hub_radius")
    if hub_radius < 0.0:
        raise ValueError(f"hub_radius must be >= 0, got {hub_radius}")
    if hub_radius >= radius:
        raise ValueError(
            f"hub_radius ({hub_radius}) must be less than radius ({radius})"
        )

    branch_levels = _coerce_int(
        raw.get("branch_levels", defaults.branch_levels), "branch_levels"
    )
    if branch_levels < 0 or branch_levels > MAX_BRANCH_LEVELS:
        raise ValueError(
            f"branch_levels must be in [0, {MAX_BRANCH_LEVELS}], got {branch_levels}"
        )

    branch_angle_deg = _coerce_finite_float(
        raw.get("branch_angle_deg", defaults.branch_angle_deg), "branch_angle_deg"
    )
    if (
        branch_angle_deg < _MIN_BRANCH_ANGLE_DEG
        or branch_angle_deg > _MAX_BRANCH_ANGLE_DEG
    ):
        raise ValueError(
            f"branch_angle_deg must be in [{_MIN_BRANCH_ANGLE_DEG}, {_MAX_BRANCH_ANGLE_DEG}], "
            f"got {branch_angle_deg}"
        )

    branch_length_ratio = _coerce_finite_float(
        raw.get("branch_length_ratio", defaults.branch_length_ratio),
        "branch_length_ratio",
    )
    if (
        branch_length_ratio < _MIN_BRANCH_LENGTH_RATIO
        or branch_length_ratio > _MAX_BRANCH_LENGTH_RATIO
    ):
        raise ValueError(
            f"branch_length_ratio must be in "
            f"[{_MIN_BRANCH_LENGTH_RATIO}, {_MAX_BRANCH_LENGTH_RATIO}], "
            f"got {branch_length_ratio}"
        )

    inner_cutout = bool(raw.get("inner_cutout", defaults.inner_cutout))
    seed = _coerce_int(raw.get("seed", defaults.seed), "seed")
    center_x = _coerce_finite_float(raw.get("center_x", defaults.center_x), "center_x")
    center_y = _coerce_finite_float(raw.get("center_y", defaults.center_y), "center_y")
    rotation_deg = _coerce_finite_float(
        raw.get("rotation_deg", defaults.rotation_deg), "rotation_deg"
    )

    return RadialShapeSpec(
        preset=preset,
        folds=folds,
        radius=radius,
        arm_width=arm_width,
        hub_radius=hub_radius,
        branch_levels=branch_levels,
        branch_angle_deg=branch_angle_deg,
        branch_length_ratio=branch_length_ratio,
        tip_style=tip_style,
        inner_cutout=inner_cutout,
        output_mode=output_mode,
        seed=seed,
        center_x=center_x,
        center_y=center_y,
        rotation_deg=rotation_deg,
    )


def preset_defaults(preset: str, seed: int = 0) -> dict[str, Any]:
    """Return curated default parameters for ``preset``, optionally varied by ``seed``."""
    key = str(preset).strip().lower()
    if key not in RADIAL_PRESETS:
        raise ValueError(f"Unknown preset {preset!r}; expected one of {RADIAL_PRESETS}")

    if key == "snowflake":
        base: dict[str, Any] = {
            "preset": "snowflake",
            "folds": 6,
            "radius": 50.0,
            "arm_width": 3.0,
            "hub_radius": 8.0,
            "branch_levels": 2,
            "branch_angle_deg": 55.0,
            "branch_length_ratio": 0.42,
            "tip_style": "pointed",
            "inner_cutout": True,
            "output_mode": "silhouette",
            "seed": int(seed),
        }
    elif key == "rosette":
        base = {
            "preset": "rosette",
            "folds": 8,
            "radius": 50.0,
            "arm_width": 3.5,
            "hub_radius": 12.0,
            "branch_levels": 1,
            "branch_angle_deg": 45.0,
            "branch_length_ratio": 0.48,
            "tip_style": "rounded",
            "inner_cutout": True,
            "output_mode": "silhouette",
            "seed": int(seed),
        }
    else:  # sunburst
        base = {
            "preset": "sunburst",
            "folds": 12,
            "radius": 50.0,
            "arm_width": 3.0,
            "hub_radius": 10.0,
            "branch_levels": 0,
            "branch_angle_deg": 45.0,
            "branch_length_ratio": 0.35,
            "tip_style": "pointed",
            "inner_cutout": True,
            "output_mode": "silhouette",
            "seed": int(seed),
        }

    seed_int = int(seed)
    if seed_int != 0:
        rng = random.Random(seed_int)
        if key == "snowflake":
            base["folds"] = rng.choice((6, 8, 10, 12))
            base["branch_levels"] = rng.randint(1, 3)
        elif key == "rosette":
            base["folds"] = rng.choice((6, 8, 10, 12, 16))
            base["branch_levels"] = rng.randint(1, 3)
        else:
            base["folds"] = rng.choice((8, 10, 12, 16, 18))
            base["branch_levels"] = rng.randint(0, 1)
        base["branch_angle_deg"] = round(rng.uniform(30.0, 72.0), 1)
        base["branch_length_ratio"] = round(rng.uniform(0.25, 0.65), 2)
        base["hub_radius"] = round(rng.uniform(6.0, 14.0), 1)
        base["tip_style"] = rng.choice(TIP_STYLES)

    return base


def _rotate_and_translate(
    pt: Point2D,
    cos_a: float,
    sin_a: float,
    cx: float,
    cy: float,
) -> Point2D:
    x, y = pt
    return (
        cx + x * cos_a - y * sin_a,
        cy + x * sin_a + y * cos_a,
    )


def _canonical_arm_segments(spec: RadialShapeSpec) -> list[Segment2D]:
    """Build one canonical arm along +X for ``spec.preset``."""
    r = spec.radius
    segs: list[Segment2D] = [((0.0, 0.0), (r, 0.0))]

    if spec.preset == "snowflake":
        if spec.branch_levels > 0:
            angle_rad = math.radians(spec.branch_angle_deg)
            cos_b = math.cos(angle_rad)
            sin_b = math.sin(angle_rad)
            for lvl in range(spec.branch_levels):
                level_frac = (
                    0.5
                    if spec.branch_levels == 1
                    else lvl / float(spec.branch_levels - 1)
                )
                t = 0.38 + (0.80 - 0.38) * level_frac
                bx = r * t
                blen = r * spec.branch_length_ratio * (1.0 - 0.3 * level_frac)
                dx = blen * cos_b
                dy = blen * sin_b
                segs.append(((bx, 0.0), (bx + dx, dy)))
                segs.append(((bx, 0.0), (bx + dx, -dy)))
    elif spec.preset == "rosette":
        half_step = math.pi / float(spec.folds)
        cos_h = math.cos(half_step)
        sin_h = math.sin(half_step)
        rings = max(1, spec.branch_levels)
        for lvl in range(rings):
            ring_frac = (lvl + 1) / float(rings + 1)
            anchor_r = r * (0.35 + 0.55 * ring_frac)
            petal_r = r * min(0.98, 0.35 + 0.55 * ring_frac + 0.25 * spec.branch_length_ratio)
            mid_x = petal_r * cos_h
            mid_y = petal_r * sin_h
            segs.append(((anchor_r, 0.0), (mid_x, mid_y)))
            segs.append(((anchor_r, 0.0), (mid_x, -mid_y)))
    else:  # sunburst
        half_step = math.pi / float(spec.folds)
        sec_r = r * max(0.35, 1.0 - spec.branch_length_ratio)
        segs.append(((0.0, 0.0), (sec_r * math.cos(half_step), sec_r * math.sin(half_step))))

    return segs


def generate_radial_segments(spec: RadialShapeSpec) -> list[Segment2D]:
    """Generate all 2D line segments for ``spec`` replicated across ``spec.folds``."""
    canonical = _canonical_arm_segments(spec)
    step_deg = 360.0 / float(spec.folds)
    result: list[Segment2D] = []
    for k in range(spec.folds):
        angle_rad = math.radians(spec.rotation_deg + k * step_deg)
        cos_a = math.cos(angle_rad)
        sin_a = math.sin(angle_rad)
        for p0, p1 in canonical:
            result.append(
                (
                    _rotate_and_translate(p0, cos_a, sin_a, spec.center_x, spec.center_y),
                    _rotate_and_translate(p1, cos_a, sin_a, spec.center_x, spec.center_y),
                )
            )
    return result


def segment_to_capsule_polygon(
    p0: Point2D,
    p1: Point2D,
    half_width: float,
    tip_style: str = "pointed",
) -> list[Point2D]:
    """Thicken segment ``(p0, p1)`` by ``half_width`` into a closed-ready 2D polygon."""
    hw = _coerce_finite_float(half_width, "half_width")
    if hw <= 0.0:
        raise ValueError(f"half_width must be > 0, got {hw}")

    style = str(tip_style).strip().lower()
    if style not in TIP_STYLES:
        raise ValueError(f"Unknown tip_style {tip_style!r}; expected one of {TIP_STYLES}")

    dx = float(p1[0]) - float(p0[0])
    dy = float(p1[1]) - float(p0[1])
    length = math.hypot(dx, dy)
    if length < _SEGMENT_EPS:
        raise ValueError("Segment length is too small to thicken")

    ux = dx / length
    uy = dy / length
    nx = -uy
    ny = ux

    x0, y0 = float(p0[0]), float(p0[1])
    x1, y1 = float(p1[0]), float(p1[1])

    if style == "flat":
        return [
            (x0 + nx * hw, y0 + ny * hw),
            (x1 + nx * hw, y1 + ny * hw),
            (x1 - nx * hw, y1 - ny * hw),
            (x0 - nx * hw, y0 - ny * hw),
        ]

    if style == "pointed":
        tip_ext = hw * 1.4
        return [
            (x0 + nx * hw, y0 + ny * hw),
            (x1 + nx * hw, y1 + ny * hw),
            (x1 + ux * tip_ext, y1 + uy * tip_ext),
            (x1 - nx * hw, y1 - ny * hw),
            (x0 - nx * hw, y0 - ny * hw),
        ]

    if style == "diamond":
        tip_ext = hw * 1.6
        return [
            (x0 - ux * hw * 0.5, y0 - uy * hw * 0.5),
            (x0 + nx * hw, y0 + ny * hw),
            (x1 + nx * hw, y1 + ny * hw),
            (x1 + ux * tip_ext, y1 + uy * tip_ext),
            (x1 - nx * hw, y1 - ny * hw),
            (x0 - nx * hw, y0 - ny * hw),
        ]

    # rounded: 5-point semicircle arcs at both ends
    pts: list[Point2D] = []
    # End cap around p1 from +n to -n via +u
    for i in range(5):
        theta = (math.pi * 0.5) - i * (math.pi / 4.0)
        c = math.cos(theta)
        s = math.sin(theta)
        pts.append((x1 + (ux * c + nx * s) * hw, y1 + (uy * c + ny * s) * hw))
    # Start cap around p0 from -n to +n via -u
    for i in range(5):
        theta = -(math.pi * 0.5) - i * (math.pi / 4.0)
        c = math.cos(theta)
        s = math.sin(theta)
        pts.append((x0 + (ux * c + nx * s) * hw, y0 + (uy * c + ny * s) * hw))
    return pts


def _regular_polygon(
    cx: float,
    cy: float,
    radius: float,
    sides: int,
    rotation_deg: float = 0.0,
) -> list[Point2D]:
    step = 2.0 * math.pi / float(sides)
    base_rad = math.radians(rotation_deg)
    return [
        (
            cx + radius * math.cos(base_rad + i * step),
            cy + radius * math.sin(base_rad + i * step),
        )
        for i in range(sides)
    ]


def generate_radial_polygons(
    spec: RadialShapeSpec,
) -> dict[str, list[list[Point2D]]]:
    """Generate thickened solid polygons and optional inner cutout polygons for ``spec``."""
    hub_r = max(spec.hub_radius, spec.arm_width)
    hub_sides = max(6, spec.folds * 2)
    solids: list[list[Point2D]] = [
        _regular_polygon(
            spec.center_x,
            spec.center_y,
            hub_r,
            hub_sides,
            rotation_deg=spec.rotation_deg,
        )
    ]

    half_width = spec.arm_width * 0.5
    for p0, p1 in generate_radial_segments(spec):
        solids.append(
            segment_to_capsule_polygon(p0, p1, half_width, tip_style=spec.tip_style)
        )

    cutouts: list[list[Point2D]] = []
    if spec.inner_cutout and spec.hub_radius > spec.arm_width * 1.35:
        cutout_r = spec.hub_radius - spec.arm_width
        cutouts.append(
            _regular_polygon(
                spec.center_x,
                spec.center_y,
                cutout_r,
                spec.folds,
                rotation_deg=spec.rotation_deg,
            )
        )

    return {"solids": solids, "cutouts": cutouts}
