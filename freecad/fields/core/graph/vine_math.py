# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Pure-Python 2D decorative vine generation math (zero FreeCAD/Qt imports).

Generates wavy/tapered stems along one or more 2D guide polylines and places
an ordered stack of N library-driven ``ShapeGenerator`` slots along the stem
with per-slot spacing/scale/angle randomness and deterministic per-position
seed tracking. All attached shapes come from the Shape Library.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import math
import random
from typing import Any

from .. import fld_logger
from ..sdf.sdf2d.deform_noise import DeformNoiseSpec, deform_polyline
from .shape_generators import coerce_bool, get_generator, jitter_generator_params

Point2D = tuple[float, float]
Polyline2D = list[Point2D]

OUTPUT_MODES: tuple[str, ...] = ("silhouette", "single_line", "laser_weld")
MIN_LASER_STEM_WIDTH_MM: float = 2.5


def laser_stem_width_warning(stem_width: float) -> str:
    """Return a non-empty warning when ``stem_width`` is below the 1/4\" plywood floor."""
    if float(stem_width) < MIN_LASER_STEM_WIDTH_MM:
        return (
            f"Stem width {float(stem_width):.2f} mm is below the recommended "
            f"{MIN_LASER_STEM_WIDTH_MM:.1f} mm laser-cut floor for 1/4\" plywood."
        )
    return ""
STEM_STYLES: tuple[str, ...] = ("single", "twisted", "braided", "double_parallel")
ATTACHMENT_ARRANGEMENTS: tuple[str, ...] = ("alternating", "paired", "center")
OVERLAP_MODES: tuple[str, ...] = ("tip_over_base", "reverse", "forward", "random", "weld")
VINE_PRESETS: tuple[str, ...] = (
    "classic_ivy",
    "laurel_wreath",
    "wild_tendril",
    "berry_branch",
    "holly_garland",
)

_PRESET_MAP: dict[str, dict[str, Any]] = {
    "classic_ivy": {
        "preset": "classic_ivy",
        "stem_style": "single",
        "stem_width": 2.4,
        "stem_taper": 0.55,
        "wave_amplitude": 2.8,
        "wave_frequency": 0.035,
        "noise_strength": 0.35,
        "attachments": [
            {
                "slot_id": "ivy_leaves",
                "enabled": True,
                "name": "Ivy Leaves",
                "generator_id": "gen:botanical/leaf",
                "generator_params": {"style": "ivy", "aspect_ratio": 1.15, "vein_style": "engraved"},
                "arrangement": "alternating",
                "spacing": 18.0,
                "spacing_jitter": 0.15,
                "size": 12.0,
                "scale_jitter": 0.20,
                "angle_deg": 42.0,
                "angle_jitter": 0.15,
                "param_jitter": 0.10,
                "noise_strength": 0.0,
                "noise_scale": 12.0,
                "base_seed": 11,
                "position_seeds": {},
            },
            {
                "slot_id": "ivy_tendrils",
                "enabled": True,
                "name": "Spiral Tendrils",
                "generator_id": "gen:botanical/spiral_tendril",
                "generator_params": {"turns": 1.5, "tightness": 0.72, "stroke_width": 0.08},
                "arrangement": "alternating",
                "spacing": 38.0,
                "spacing_jitter": 0.25,
                "size": 9.0,
                "scale_jitter": 0.25,
                "angle_deg": 55.0,
                "angle_jitter": 0.25,
                "param_jitter": 0.15,
                "noise_strength": 0.0,
                "noise_scale": 12.0,
                "base_seed": 23,
                "position_seeds": {},
            },
        ],
    },
    "laurel_wreath": {
        "preset": "laurel_wreath",
        "stem_style": "twisted",
        "stem_width": 2.0,
        "stem_taper": 0.45,
        "wave_amplitude": 1.4,
        "wave_frequency": 0.03,
        "noise_strength": 0.20,
        "attachments": [
            {
                "slot_id": "laurel_leaves",
                "enabled": True,
                "name": "Laurel Leaves",
                "generator_id": "gen:botanical/leaf",
                "generator_params": {"style": "laurel", "aspect_ratio": 2.05, "vein_style": "engraved"},
                "arrangement": "paired",
                "spacing": 14.0,
                "spacing_jitter": 0.08,
                "size": 13.0,
                "scale_jitter": 0.10,
                "angle_deg": 32.0,
                "angle_jitter": 0.10,
                "param_jitter": 0.08,
                "noise_strength": 0.0,
                "noise_scale": 12.0,
                "base_seed": 31,
                "position_seeds": {},
            },
            {
                "slot_id": "laurel_berries",
                "enabled": True,
                "name": "Berry Clusters",
                "generator_id": "gen:botanical/berry_cluster",
                "generator_params": {"style": "round", "count": 2, "overlap": 0.20, "stem_enabled": False},
                "arrangement": "alternating",
                "spacing": 28.0,
                "spacing_jitter": 0.20,
                "size": 7.0,
                "scale_jitter": 0.15,
                "angle_deg": 40.0,
                "angle_jitter": 0.20,
                "param_jitter": 0.10,
                "noise_strength": 0.0,
                "noise_scale": 12.0,
                "base_seed": 37,
                "position_seeds": {},
            },
        ],
    },
    "wild_tendril": {
        "preset": "wild_tendril",
        "stem_style": "braided",
        "stem_width": 2.0,
        "stem_taper": 0.65,
        "wave_amplitude": 3.5,
        "wave_frequency": 0.045,
        "noise_strength": 0.50,
        "attachments": [
            {
                "slot_id": "wild_leaves",
                "enabled": True,
                "name": "Pointed Leaves",
                "generator_id": "gen:botanical/leaf",
                "generator_params": {"style": "pointed", "aspect_ratio": 1.65, "vein_style": "engraved"},
                "arrangement": "alternating",
                "spacing": 20.0,
                "spacing_jitter": 0.25,
                "size": 11.0,
                "scale_jitter": 0.30,
                "angle_deg": 48.0,
                "angle_jitter": 0.25,
                "param_jitter": 0.20,
                "noise_strength": 0.0,
                "noise_scale": 12.0,
                "base_seed": 41,
                "position_seeds": {},
            },
            {
                "slot_id": "wild_tendrils",
                "enabled": True,
                "name": "Wild Tendrils",
                "generator_id": "gen:botanical/spiral_tendril",
                "generator_params": {"turns": 2.0, "tightness": 0.78, "stroke_width": 0.07},
                "arrangement": "alternating",
                "spacing": 24.0,
                "spacing_jitter": 0.30,
                "size": 11.0,
                "scale_jitter": 0.30,
                "angle_deg": 55.0,
                "angle_jitter": 0.30,
                "param_jitter": 0.20,
                "noise_strength": 0.0,
                "noise_scale": 12.0,
                "base_seed": 47,
                "position_seeds": {},
            },
        ],
    },
    "berry_branch": {
        "preset": "berry_branch",
        "stem_style": "double_parallel",
        "stem_width": 2.4,
        "stem_taper": 0.50,
        "wave_amplitude": 2.0,
        "wave_frequency": 0.03,
        "noise_strength": 0.35,
        "attachments": [
            {
                "slot_id": "branch_leaves",
                "enabled": True,
                "name": "Teardrop Leaves",
                "generator_id": "gen:botanical/leaf",
                "generator_params": {"style": "teardrop", "aspect_ratio": 1.40, "vein_style": "none"},
                "arrangement": "alternating",
                "spacing": 16.0,
                "spacing_jitter": 0.15,
                "size": 10.5,
                "scale_jitter": 0.18,
                "angle_deg": 38.0,
                "angle_jitter": 0.15,
                "param_jitter": 0.10,
                "noise_strength": 0.0,
                "noise_scale": 12.0,
                "base_seed": 53,
                "position_seeds": {},
            },
            {
                "slot_id": "branch_berries",
                "enabled": True,
                "name": "Berry Clusters",
                "generator_id": "gen:botanical/berry_cluster",
                "generator_params": {"style": "round", "count": 3, "overlap": 0.25, "stem_enabled": True},
                "arrangement": "alternating",
                "spacing": 22.0,
                "spacing_jitter": 0.25,
                "size": 8.5,
                "scale_jitter": 0.20,
                "angle_deg": 45.0,
                "angle_jitter": 0.20,
                "param_jitter": 0.15,
                "noise_strength": 0.0,
                "noise_scale": 12.0,
                "base_seed": 59,
                "position_seeds": {},
            },
        ],
    },
    "holly_garland": {
        "preset": "holly_garland",
        "stem_style": "single",
        "stem_width": 2.4,
        "stem_taper": 0.45,
        "wave_amplitude": 2.2,
        "wave_frequency": 0.03,
        "noise_strength": 0.25,
        "attachments": [
            {
                "slot_id": "holly_leaves",
                "enabled": True,
                "name": "Holly Leaves",
                "generator_id": "gen:botanical/holly_leaf",
                "generator_params": {"aspect_ratio": 1.45, "spikiness": 0.65, "vein_style": "engraved"},
                "arrangement": "alternating",
                "spacing": 18.0,
                "spacing_jitter": 0.15,
                "size": 15.0,
                "scale_jitter": 0.18,
                "angle_deg": 42.0,
                "angle_jitter": 0.15,
                "param_jitter": 0.15,
                "noise_strength": 0.0,
                "noise_scale": 12.0,
                "base_seed": 67,
                "position_seeds": {},
            },
            {
                "slot_id": "holly_berries",
                "enabled": True,
                "name": "Holly Berries",
                "generator_id": "gen:botanical/berry_cluster",
                "generator_params": {"style": "round", "count": 3, "overlap": 0.25, "stem_enabled": False},
                "arrangement": "center",
                "spacing": 26.0,
                "spacing_jitter": 0.15,
                "size": 8.0,
                "scale_jitter": 0.15,
                "angle_deg": 0.0,
                "angle_jitter": 0.20,
                "param_jitter": 0.10,
                "noise_strength": 0.0,
                "noise_scale": 12.0,
                "base_seed": 71,
                "position_seeds": {},
            },
        ],
    },
}


def _stable_slot_hash(slot_id: str) -> int:
    """Deterministic 64-bit FNV-1a hash of ``slot_id`` (independent of PYTHONHASHSEED)."""
    h = 14695981039346656037
    for ch in slot_id.encode("utf-8"):
        h ^= ch
        h = (h * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return h


def resolve_position_seed(
    vine_seed: int,
    slot: VineAttachmentSpec,
    pos_index: int,
) -> int:
    """Return the deterministic seed for ``(slot, pos_index)``, honoring per-position overrides."""
    overrides = slot.position_seeds_dict()
    if pos_index in overrides:
        return int(overrides[pos_index])
    # SplitMix64-style deterministic mix
    x = (
        (_stable_slot_hash(slot.slot_id) ^ ((vine_seed & 0xFFFFFFFF) << 16))
        + ((slot.base_seed & 0xFFFFFFFF) * 0x9E3779B97F4A7C15)
        + ((pos_index + 1) * 0xBF58476D1CE4E5B9)
    ) & 0xFFFFFFFFFFFFFFFF
    x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & 0xFFFFFFFFFFFFFFFF
    x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & 0xFFFFFFFFFFFFFFFF
    x = x ^ (x >> 31)
    return int(x % 1_000_000)


@dataclass(frozen=True)
class VineAttachmentSpec:
    """One ordered library-generator slot placed along a vine stem."""

    slot_id: str = "slot_0"
    enabled: bool = True
    name: str = ""
    generator_id: str = "gen:botanical/holly_leaf"
    generator_params: tuple[tuple[str, Any], ...] = ()
    arrangement: str = "alternating"
    spacing: float = 18.0
    spacing_jitter: float = 0.15
    size: float = 14.0
    scale_jitter: float = 0.20
    angle_deg: float = 42.0
    angle_jitter: float = 0.15
    param_jitter: float = 0.15
    noise_strength: float = 0.0
    noise_scale: float = 12.0
    base_seed: int = 0
    position_seeds: tuple[tuple[int, int], ...] = ()
    overlap_mode: str = "tip_over_base"

    def params_dict(self) -> dict[str, Any]:
        return dict(self.generator_params)

    def position_seeds_dict(self) -> dict[int, int]:
        return dict(self.position_seeds)

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot_id": self.slot_id,
            "enabled": self.enabled,
            "name": self.name,
            "generator_id": self.generator_id,
            "generator_params": dict(self.generator_params),
            "arrangement": self.arrangement,
            "spacing": self.spacing,
            "spacing_jitter": self.spacing_jitter,
            "size": self.size,
            "scale_jitter": self.scale_jitter,
            "angle_deg": self.angle_deg,
            "angle_jitter": self.angle_jitter,
            "param_jitter": self.param_jitter,
            "noise_strength": self.noise_strength,
            "noise_scale": self.noise_scale,
            "base_seed": self.base_seed,
            "position_seeds": {str(k): int(v) for k, v in self.position_seeds},
            "overlap_mode": self.overlap_mode,
        }


@dataclass(frozen=True)
class VineSpec:
    """Validated specification for generating a 2D decorative vine along a path."""

    preset: str = "classic_ivy"
    output_mode: str = "silhouette"
    guide_sub_element: str = ""
    seed: int = 0
    stem_style: str = "single"
    stem_width: float = 2.4
    stem_taper: float = 0.55
    wave_amplitude: float = 2.8
    wave_frequency: float = 0.035
    noise_strength: float = 0.35
    attachments: tuple[VineAttachmentSpec, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "preset": self.preset,
            "output_mode": self.output_mode,
            "guide_sub_element": self.guide_sub_element,
            "seed": self.seed,
            "stem_style": self.stem_style,
            "stem_width": self.stem_width,
            "stem_taper": self.stem_taper,
            "wave_amplitude": self.wave_amplitude,
            "wave_frequency": self.wave_frequency,
            "noise_strength": self.noise_strength,
            "attachments": [att.to_dict() for att in self.attachments],
        }


def _finite_float(name: str, value: Any, lo: float, hi: float) -> float:
    try:
        val = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Parameter '{name}' must be a number.") from exc
    if not math.isfinite(val):
        raise ValueError(f"Parameter '{name}' must be finite.")
    if val < lo or val > hi:
        raise ValueError(f"Parameter '{name}' must be between {lo} and {hi} (got {val}).")
    return val


def _finite_int(name: str, value: Any, lo: int, hi: int) -> int:
    try:
        val = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Parameter '{name}' must be an integer.") from exc
    if val < lo or val > hi:
        raise ValueError(f"Parameter '{name}' must be between {lo} and {hi} (got {val}).")
    return val


def validate_attachment_spec(raw: Mapping[str, Any], index: int = 0) -> VineAttachmentSpec:
    """Validate and normalize a single raw attachment slot dict."""
    arr = str(raw.get("arrangement", "alternating")).strip().lower()
    if arr not in ATTACHMENT_ARRANGEMENTS:
        arr = "alternating"

    raw_gp = raw.get("generator_params") or {}
    if isinstance(raw_gp, Mapping):
        gp_tuple = tuple(sorted((str(k), v) for k, v in raw_gp.items()))
    else:
        gp_tuple = tuple(sorted((str(k), v) for k, v in dict(raw_gp).items()))

    raw_ps = raw.get("position_seeds") or {}
    ps_items: list[tuple[int, int]] = []
    if isinstance(raw_ps, Mapping):
        for k, v in raw_ps.items():
            try:
                ps_items.append((int(k), int(v)))
            except (TypeError, ValueError):
                fld_logger.warn(f"Vine: ignoring position seed {k!r}: {v!r} (not integers).")
    else:
        for item in raw_ps:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                try:
                    ps_items.append((int(item[0]), int(item[1])))
                except (TypeError, ValueError):
                    fld_logger.warn(f"Vine: ignoring position seed {item!r} (not integers).")
    ps_tuple = tuple(sorted(ps_items))

    # Support legacy single "jitter" fallback if split jitter fields are omitted
    legacy_jitter = raw.get("jitter", None)
    def_sp_jit = legacy_jitter if legacy_jitter is not None else 0.15
    def_sc_jit = legacy_jitter if legacy_jitter is not None else 0.20
    def_an_jit = legacy_jitter if legacy_jitter is not None else 0.15

    slot_id = str(raw.get("slot_id") or f"slot_{index}").strip() or f"slot_{index}"
    overlap_mode = str(raw.get("overlap_mode", "tip_over_base")).strip().lower()
    if overlap_mode not in OVERLAP_MODES:
        overlap_mode = "tip_over_base"

    return VineAttachmentSpec(
        slot_id=slot_id,
        enabled=coerce_bool(raw.get("enabled", True), True),
        name=str(raw.get("name", "") or ""),
        generator_id=str(raw.get("generator_id", "gen:botanical/holly_leaf") or "").strip(),
        generator_params=gp_tuple,
        arrangement=arr,
        spacing=_finite_float("attachment.spacing", raw.get("spacing", 18.0), 2.0, 500.0),
        spacing_jitter=_finite_float(
            "attachment.spacing_jitter", raw.get("spacing_jitter", def_sp_jit), 0.0, 1.0
        ),
        size=_finite_float("attachment.size", raw.get("size", 14.0), 1.0, 200.0),
        scale_jitter=_finite_float(
            "attachment.scale_jitter", raw.get("scale_jitter", def_sc_jit), 0.0, 0.9
        ),
        angle_deg=_finite_float("attachment.angle_deg", raw.get("angle_deg", 42.0), -180.0, 180.0),
        angle_jitter=_finite_float(
            "attachment.angle_jitter", raw.get("angle_jitter", def_an_jit), 0.0, 1.0
        ),
        param_jitter=_finite_float(
            "attachment.param_jitter", raw.get("param_jitter", 0.15), 0.0, 1.0
        ),
        noise_strength=_finite_float(
            "attachment.noise_strength", raw.get("noise_strength", 0.0), 0.0, 10.0
        ),
        noise_scale=_finite_float(
            "attachment.noise_scale", raw.get("noise_scale", 12.0), 1.0, 200.0
        ),
        base_seed=_finite_int(
            "attachment.base_seed", raw.get("base_seed", 0), -2_147_483_648, 2_147_483_647
        ),
        position_seeds=ps_tuple,
        overlap_mode=overlap_mode,
    )


def preset_defaults(preset: str) -> dict[str, Any]:
    """Return a deep-enough copy of the default parameter dict for ``preset``."""
    key = str(preset or "classic_ivy").strip().lower()
    if key not in _PRESET_MAP:
        raise ValueError(f"Unknown vine preset '{preset}'. Expected one of {VINE_PRESETS}.")
    src = _PRESET_MAP[key]
    out = dict(src)
    out["attachments"] = [
        {
            **att,
            "generator_params": dict(att.get("generator_params") or {}),
            "position_seeds": dict(att.get("position_seeds") or {}),
        }
        for att in src.get("attachments", [])
    ]
    return out


def validate_vine_params(params: Mapping[str, Any] | None) -> VineSpec:
    """Validate and normalize raw vine parameters into a ``VineSpec``."""
    raw = dict(params or {})
    preset = str(raw.get("preset", "classic_ivy")).strip().lower()
    if preset not in VINE_PRESETS:
        raise ValueError(f"Unknown vine preset '{preset}'. Expected one of {VINE_PRESETS}.")

    base = preset_defaults(preset)
    base.update(raw)

    output_mode = str(base.get("output_mode", "silhouette")).strip().lower()
    if output_mode not in OUTPUT_MODES:
        raise ValueError(
            f"Unknown output_mode '{output_mode}'. Expected one of {OUTPUT_MODES}."
        )

    stem_style = str(base.get("stem_style", "single")).strip().lower()
    if stem_style not in STEM_STYLES:
        raise ValueError(
            f"Unknown stem_style '{stem_style}'. Expected one of {STEM_STYLES}."
        )

    raw_atts = base.get("attachments")
    if raw_atts is None:
        raw_atts = []
    attachments = tuple(
        validate_attachment_spec(item, index=i)
        for i, item in enumerate(raw_atts)
        if isinstance(item, Mapping)
    )

    return VineSpec(
        preset=preset,
        output_mode=output_mode,
        guide_sub_element=str(base.get("guide_sub_element", "") or "").strip(),
        seed=_finite_int("seed", base.get("seed", 0), -2_147_483_648, 2_147_483_647),
        stem_style=stem_style,
        stem_width=_finite_float("stem_width", base.get("stem_width", 2.4), 0.2, 50.0),
        stem_taper=_finite_float("stem_taper", base.get("stem_taper", 0.55), 0.0, 0.95),
        wave_amplitude=_finite_float("wave_amplitude", base.get("wave_amplitude", 2.8), 0.0, 100.0),
        wave_frequency=_finite_float("wave_frequency", base.get("wave_frequency", 0.035), 0.0, 1.0),
        noise_strength=_finite_float("noise_strength", base.get("noise_strength", 0.35), 0.0, 10.0),
        attachments=attachments,
    )


def _cumulative_lengths(pts: Sequence[Point2D]) -> list[float]:
    cum = [0.0]
    for idx in range(1, len(pts)):
        dx = pts[idx][0] - pts[idx - 1][0]
        dy = pts[idx][1] - pts[idx - 1][1]
        cum.append(cum[-1] + math.hypot(dx, dy))
    return cum


def polyline_length(pts: Sequence[Point2D]) -> float:
    """Return total Euclidean arc length of ``pts``."""
    if len(pts) < 2:
        return 0.0
    return _cumulative_lengths(pts)[-1]


def sample_frame_at(
    pts: Sequence[Point2D],
    cum_lens: Sequence[float],
    dist: float,
) -> tuple[float, float, float, float, float, float]:
    """Sample ``(x, y, tx, ty, nx, ny)`` at arc-length ``dist`` along ``pts``."""
    total = cum_lens[-1]
    if total <= 1e-9 or len(pts) < 2:
        x, y = pts[0]
        return (x, y, 1.0, 0.0, 0.0, 1.0)

    d = max(0.0, min(total, float(dist)))
    seg_idx = len(pts) - 2
    for idx in range(len(pts) - 1):
        if cum_lens[idx + 1] >= d:
            seg_idx = idx
            break

    p0 = pts[seg_idx]
    p1 = pts[seg_idx + 1]
    seg_len = cum_lens[seg_idx + 1] - cum_lens[seg_idx]
    if seg_len <= 1e-9:
        tx, ty = 1.0, 0.0
        t = 0.0
    else:
        t = (d - cum_lens[seg_idx]) / seg_len
        tx = (p1[0] - p0[0]) / seg_len
        ty = (p1[1] - p0[1]) / seg_len
    nx, ny = -ty, tx
    x = p0[0] + t * (p1[0] - p0[0])
    y = p0[1] + t * (p1[1] - p0[1])
    return (x, y, tx, ty, nx, ny)


def resample_polyline(
    pts: Sequence[Point2D],
    step_mm: float = 2.0,
    max_points: int = 80,
) -> Polyline2D:
    """Resample ``pts`` at roughly uniform arc-length intervals ``step_mm``."""
    if len(pts) < 2:
        return list(pts)
    cum = _cumulative_lengths(pts)
    total = cum[-1]
    if total <= 1e-9:
        return [pts[0], pts[-1]]
    count = max(2, int(math.ceil(total / max(0.25, float(step_mm)))) + 1)
    count = min(count, max(2, int(max_points)))
    out: Polyline2D = []
    for idx in range(count):
        dist = total * idx / (count - 1)
        x, y, _, _, _, _ = sample_frame_at(pts, cum, dist)
        out.append((x, y))
    return out


def apply_stem_wave(
    pts: Sequence[Point2D],
    amplitude: float,
    frequency: float,
    seed: int = 0,
    phase_offset: float = 0.0,
    normal_shift: float = 0.0,
    closed: bool = False,
) -> Polyline2D:
    """Displace ``pts`` along its local normal by a sine wave + optional offset."""
    if len(pts) < 2:
        return list(pts)
    if amplitude <= 1e-9 and abs(normal_shift) <= 1e-9:
        return list(pts)
    cum = _cumulative_lengths(pts)
    total = cum[-1]
    if total <= 1e-9:
        return list(pts)
    phase = ((seed * 1.61803398875) % (2.0 * math.pi)) + phase_offset
    eff_freq = frequency
    if closed and frequency > 1e-9:
        n_cycles = max(1, int(round(frequency * total)))
        eff_freq = n_cycles / total
    out: Polyline2D = []
    for dist in cum:
        x, y, _, _, nx, ny = sample_frame_at(pts, cum, dist)
        u = dist / total
        envelope = 1.0 if closed else (math.sin(math.pi * u) ** 0.5 if 0.0 < u < 1.0 else 0.0)
        wave = (
            amplitude * envelope * math.sin(2.0 * math.pi * eff_freq * dist + phase)
            if amplitude > 1e-9 and eff_freq > 1e-9
            else 0.0
        )
        offset = wave + normal_shift * envelope
        out.append((x + nx * offset, y + ny * offset))
    if closed and len(out) >= 2:
        out[-1] = out[0]
    return out


def _generate_stem_strands(
    resampled: Sequence[Point2D],
    spec: VineSpec,
    guide_idx: int,
    closed: bool = False,
) -> list[tuple[Polyline2D, float]]:
    """Return ``[(strand_centerline, width_scale), ...]`` for ``spec.stem_style``."""
    base_seed = spec.seed + guide_idx * 31
    if spec.stem_style == "twisted":
        amp = max(spec.wave_amplitude, spec.stem_width * 0.9)
        freq = max(spec.wave_frequency, 0.025)
        return [
            (apply_stem_wave(resampled, amp, freq, seed=base_seed, phase_offset=0.0, closed=closed), 0.72),
            (apply_stem_wave(resampled, amp, freq, seed=base_seed, phase_offset=math.pi, closed=closed), 0.72),
        ]
    if spec.stem_style == "braided":
        amp = max(spec.wave_amplitude, spec.stem_width * 1.1)
        freq = max(spec.wave_frequency, 0.03)
        return [
            (apply_stem_wave(resampled, amp, freq, seed=base_seed, phase_offset=0.0, closed=closed), 0.58),
            (apply_stem_wave(resampled, amp, freq, seed=base_seed, phase_offset=2.0 * math.pi / 3.0, closed=closed), 0.58),
            (apply_stem_wave(resampled, amp, freq, seed=base_seed, phase_offset=4.0 * math.pi / 3.0, closed=closed), 0.58),
        ]
    if spec.stem_style == "double_parallel":
        sep = max(spec.stem_width * 0.85, 1.5)
        return [
            (apply_stem_wave(resampled, spec.wave_amplitude, spec.wave_frequency, seed=base_seed, normal_shift=sep, closed=closed), 0.75),
            (apply_stem_wave(resampled, spec.wave_amplitude, spec.wave_frequency, seed=base_seed + 7, normal_shift=-sep, closed=closed), 0.75),
        ]
    return [
        (apply_stem_wave(resampled, spec.wave_amplitude, spec.wave_frequency, seed=base_seed, closed=closed), 1.0)
    ]


def stroke_closed_loop_rings(
    pts: Sequence[Point2D],
    width: float,
) -> tuple[Polyline2D, Polyline2D]:
    """Convert a closed centerline into two seamless closed boundary rings (outer, inner)."""
    core = list(pts)
    if len(core) >= 3 and math.hypot(core[0][0] - core[-1][0], core[0][1] - core[-1][1]) < 1e-4:
        core = core[:-1]
    n = len(core)
    if n < 3:
        return [], []
    half_w = 0.5 * width
    left: Polyline2D = []
    right: Polyline2D = []
    for i in range(n):
        p_prev = core[(i - 1) % n]
        p_curr = core[i]
        p_next = core[(i + 1) % n]
        tx = p_next[0] - p_prev[0]
        ty = p_next[1] - p_prev[1]
        tlen = math.hypot(tx, ty)
        if tlen <= 1e-9:
            nx, ny = 0.0, 1.0
        else:
            nx, ny = -ty / tlen, tx / tlen
        left.append((p_curr[0] + nx * half_w, p_curr[1] + ny * half_w))
        right.append((p_curr[0] - nx * half_w, p_curr[1] - ny * half_w))
    return left, right


def stroke_polyline_to_polygon(
    pts: Sequence[Point2D],
    width_start: float,
    width_end: float,
) -> Polyline2D:
    """Convert an open polyline into a closed variable-width ribbon polygon."""
    if len(pts) < 2:
        return []
    cum = _cumulative_lengths(pts)
    total = max(cum[-1], 1e-9)
    left: Polyline2D = []
    right: Polyline2D = []
    for dist in cum:
        x, y, _, _, nx, ny = sample_frame_at(pts, cum, dist)
        u = dist / total
        half_w = 0.5 * (width_start + (width_end - width_start) * u)
        left.append((x + nx * half_w, y + ny * half_w))
        right.append((x - nx * half_w, y - ny * half_w))
    right.reverse()
    return left + right


def _poly_bbox(poly: Sequence[Point2D]) -> tuple[float, float, float, float]:
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return (min(xs), min(ys), max(xs), max(ys))


def _point_in_polygon(px: float, py: float, poly: Sequence[Point2D]) -> bool:
    """Even-odd ray casting point-in-polygon test."""
    inside = False
    n = len(poly)
    if n < 3:
        return False
    x1, y1 = poly[-1]
    for x2, y2 in poly:
        if (y1 > py) != (y2 > py):
            x_int = x1 + (py - y1) * (x2 - x1) / (y2 - y1)
            if px < x_int:
                inside = not inside
        x1, y1 = x2, y2
    return inside


def _segment_intersection_t(
    p0: Point2D, p1: Point2D, q0: Point2D, q1: Point2D
) -> float | None:
    """Return parameter ``t`` in (0, 1) where segment ``p0->p1`` crosses ``q0->q1``."""
    rx, ry = p1[0] - p0[0], p1[1] - p0[1]
    sx, sy = q1[0] - q0[0], q1[1] - q0[1]
    denom = rx * sy - ry * sx
    if abs(denom) < 1e-12:
        return None
    qpx, qpy = q0[0] - p0[0], q0[1] - p0[1]
    t = (qpx * sy - qpy * sx) / denom
    u = (qpx * ry - qpy * rx) / denom
    if 1e-7 < t < 1.0 - 1e-7 and -1e-7 <= u <= 1.0 + 1e-7:
        return t
    return None


@dataclass(frozen=True)
class _ClipItem:
    """Internal polygon + occlusion metadata for hidden-line clipping."""

    layer: int
    poly: Polyline2D
    bbox: tuple[float, float, float, float]
    slot_idx: int = -1
    instance_id: tuple[int, int] = (-1, -1)
    pos_index: int = 0
    overlap_mode: str = "forward"
    depth_frame: tuple[float, float, float, float, float] | None = None
    rand_prio: float = 0.0


def _depth_at(item: _ClipItem, mx: float, my: float) -> float:
    if item.depth_frame is None:
        return 0.0
    ax, ay, dx, dy, sz = item.depth_frame
    return ((mx - ax) * dx + (my - ay) * dy) / max(sz, 1e-6)


def _occludes_at(subject: _ClipItem, occluder: _ClipItem, mx: float, my: float) -> bool:
    """Return True if ``occluder`` hides ``subject`` at point ``(mx, my)``."""
    if occluder.slot_idx != subject.slot_idx:
        return occluder.layer > subject.layer
    if occluder.instance_id == subject.instance_id:
        return occluder.layer > subject.layer
    mode = subject.overlap_mode
    if mode == "weld":
        return True
    if mode == "reverse":
        return occluder.pos_index < subject.pos_index
    if mode == "random":
        if abs(occluder.rand_prio - subject.rand_prio) > 1e-9:
            return occluder.rand_prio > subject.rand_prio
        return occluder.layer > subject.layer
    if mode == "tip_over_base":
        d_sub = _depth_at(subject, mx, my)
        d_occ = _depth_at(occluder, mx, my)
        if abs(d_occ - d_sub) > 1e-5:
            return d_occ > d_sub
        return occluder.layer > subject.layer
    return occluder.layer > subject.layer


def clip_polyline_against_occluders(
    pts: Sequence[Point2D],
    closed: bool,
    occluders: Sequence[tuple[Polyline2D, tuple[float, float, float, float]]] | Sequence[_ClipItem],
    subject: _ClipItem | None = None,
) -> list[Polyline2D]:
    """Clip a polyline's edges so portions inside any occluder polygon are removed."""
    if len(pts) < 2:
        return []
    if not occluders:
        return [list(pts) + ([pts[0]] if closed else [])]

    # Support both legacy (poly, bbox) tuples and _ClipItem entries
    use_items = isinstance(occluders[0], _ClipItem)
    n = len(pts)
    seg_count = n if closed else n - 1
    out: list[Polyline2D] = []
    current: Polyline2D = []

    for i in range(seg_count):
        p0 = pts[i]
        p1 = pts[(i + 1) % n]
        s_min_x = min(p0[0], p1[0])
        s_max_x = max(p0[0], p1[0])
        s_min_y = min(p0[1], p1[1])
        s_max_y = max(p0[1], p1[1])

        if use_items:
            relevant_items = [
                occ
                for occ in occluders  # type: ignore[union-attr]
                if not (
                    s_max_x < occ.bbox[0]
                    or s_min_x > occ.bbox[2]
                    or s_max_y < occ.bbox[1]
                    or s_min_y > occ.bbox[3]
                )
            ]
            if not relevant_items:
                if not current:
                    current = [p0, p1]
                else:
                    current.append(p1)
                continue
            ts = [0.0, 1.0]
            for occ in relevant_items:
                poly = occ.poly
                pn = len(poly)
                for j in range(pn):
                    t = _segment_intersection_t(p0, p1, poly[j], poly[(j + 1) % pn])
                    if t is not None:
                        ts.append(t)
            ts.sort()
            dx = p1[0] - p0[0]
            dy = p1[1] - p0[1]
            for k in range(len(ts) - 1):
                t0, t1 = ts[k], ts[k + 1]
                if t1 - t0 < 1e-6:
                    continue
                tm = 0.5 * (t0 + t1)
                mx = p0[0] + tm * dx
                my = p0[1] + tm * dy
                hidden = any(
                    _point_in_polygon(mx, my, occ.poly)
                    and (subject is None or _occludes_at(subject, occ, mx, my))
                    for occ in relevant_items
                )
                if hidden:
                    if len(current) >= 2:
                        out.append(current)
                    current = []
                else:
                    a = (p0[0] + t0 * dx, p0[1] + t0 * dy)
                    b = (p0[0] + t1 * dx, p0[1] + t1 * dy)
                    if not current:
                        current = [a, b]
                    elif math.hypot(current[-1][0] - a[0], current[-1][1] - a[1]) < 1e-4:
                        current.append(b)
                    else:
                        if len(current) >= 2:
                            out.append(current)
                        current = [a, b]
            continue

        relevant = [
            poly
            for poly, (bminx, bminy, bmaxx, bmaxy) in occluders  # type: ignore[misc]
            if not (s_max_x < bminx or s_min_x > bmaxx or s_max_y < bminy or s_min_y > bmaxy)
        ]
        if not relevant:
            if not current:
                current = [p0, p1]
            else:
                current.append(p1)
            continue

        ts = [0.0, 1.0]
        for poly in relevant:
            pn = len(poly)
            for j in range(pn):
                t = _segment_intersection_t(p0, p1, poly[j], poly[(j + 1) % pn])
                if t is not None:
                    ts.append(t)
        ts.sort()

        dx = p1[0] - p0[0]
        dy = p1[1] - p0[1]
        for k in range(len(ts) - 1):
            t0, t1 = ts[k], ts[k + 1]
            if t1 - t0 < 1e-6:
                continue
            tm = 0.5 * (t0 + t1)
            mx = p0[0] + tm * dx
            my = p0[1] + tm * dy
            if any(_point_in_polygon(mx, my, poly) for poly in relevant):
                if len(current) >= 2:
                    out.append(current)
                current = []
            else:
                a = (p0[0] + t0 * dx, p0[1] + t0 * dy)
                b = (p0[0] + t1 * dx, p0[1] + t1 * dy)
                if not current:
                    current = [a, b]
                elif math.hypot(current[-1][0] - a[0], current[-1][1] - a[1]) < 1e-4:
                    current.append(b)
                else:
                    if len(current) >= 2:
                        out.append(current)
                    current = [a, b]

    if len(current) >= 2:
        out.append(current)
    return out


def generate_vine_geometry(
    guide_polylines: Sequence[Sequence[Point2D]],
    spec: VineSpec,
) -> dict[str, list[Polyline2D]]:
    """Generate 2D vine geometry along ``guide_polylines``.

    Returns ``{"polygons": [...], "polylines": [...], "clipped_wires": [...]}``.
    """
    polygons: list[Polyline2D] = []
    polylines: list[Polyline2D] = []
    # Layered polygons for hidden-line occlusion: stems (0..2) < slot 0 (10000+) < slot 1 (20000+) ...
    layered_items: list[_ClipItem] = []
    seamless_ring_pairs: list[tuple[int, Polyline2D, Polyline2D]] = []
    warned_unknown_ids: set[str] = set()

    for guide_idx, raw_guide in enumerate(guide_polylines):
        if len(raw_guide) < 2:
            continue
        length = polyline_length(raw_guide)
        if length <= 1e-6:
            continue

        is_closed = math.hypot(
            raw_guide[0][0] - raw_guide[-1][0], raw_guide[0][1] - raw_guide[-1][1]
        ) < 1e-3

        step = max(0.8, min(3.0, length / 40.0))
        resampled = resample_polyline(raw_guide, step_mm=step)
        strands = _generate_stem_strands(resampled, spec, guide_idx, closed=is_closed)
        stem_pts = strands[0][0]
        cum = _cumulative_lengths(stem_pts)
        stem_len = cum[-1]
        if stem_len <= 1e-6:
            continue

        w_start = spec.stem_width
        w_end = w_start if is_closed else max(0.2, spec.stem_width * (1.0 - spec.stem_taper))

        # 1. Main stem strand(s)
        for strand_idx, (strand_pts, w_scale) in enumerate(strands):
            if spec.output_mode in ("silhouette", "laser_weld"):
                if is_closed:
                    left_ring, right_ring = stroke_closed_loop_rings(
                        strand_pts, max(0.2, w_start * w_scale)
                    )
                    if len(left_ring) >= 3 and len(right_ring) >= 3:
                        polygons.append(left_ring)
                        polygons.append(right_ring)
                        seamless_ring_pairs.append((strand_idx, left_ring, right_ring))
                else:
                    ribbon = stroke_polyline_to_polygon(
                        strand_pts, max(0.2, w_start * w_scale), max(0.2, w_end * w_scale)
                    )
                    if len(ribbon) >= 3:
                        polygons.append(ribbon)
                        layered_items.append(
                            _ClipItem(
                                layer=strand_idx,
                                poly=ribbon,
                                bbox=_poly_bbox(ribbon),
                                slot_idx=-1,
                                instance_id=(-1, strand_idx),
                            )
                        )
            else:
                polylines.append(strand_pts)

        # 2. N ordered library-generator attachment slots (layer 0 < layer 1 < ...)
        for att_idx, att in enumerate(spec.attachments):
            if not att.enabled:
                continue
            gen = get_generator(att.generator_id)
            if gen is None:
                if att.generator_id not in warned_unknown_ids:
                    warned_unknown_ids.add(att.generator_id)
                    fld_logger.warn(
                        f"[Vine] Unknown generator_id '{att.generator_id}': slot skipped"
                    )
                continue
            att_layer_base = (att_idx + 1) * 10000
            att_layer_seq = 0
            pos_index = 0
            eff_spacing = max(2.0, att.spacing, stem_len / 60.0)
            dist = eff_spacing * 0.5
            side = 1
            base_gp = att.params_dict()
            has_seed_param = any(p.name == "seed" for p in gen.params_schema())

            while dist < stem_len - eff_spacing * 0.2:
                u = dist / stem_len
                taper_scale = 1.0 if is_closed else (1.0 - spec.stem_taper * 0.45 * u)
                sides = (
                    (0,)
                    if att.arrangement == "center"
                    else (-1, 1)
                    if att.arrangement == "paired"
                    else (side,)
                )
                for s_dir in sides:
                    pos_seed = resolve_position_seed(spec.seed + guide_idx * 1009, att, pos_index)
                    pos_rng = random.Random(pos_seed)

                    d_jit = max(
                        0.0,
                        min(
                            stem_len,
                            dist + pos_rng.uniform(-0.35, 0.35) * att.spacing_jitter * eff_spacing,
                        ),
                    )
                    px, py, tx, ty, nx, ny = sample_frame_at(stem_pts, cum, d_jit)
                    base_w = w_start + (w_end - w_start) * u
                    offset = 0.0 if s_dir == 0 else s_dir * base_w * 0.45
                    ax = px + nx * offset
                    ay = py + ny * offset

                    size_jit = max(
                        1.0,
                        att.size
                        * taper_scale
                        * (1.0 + pos_rng.uniform(-att.scale_jitter, att.scale_jitter)),
                    )
                    tan_angle = math.atan2(ty, tx)
                    ang_jit = math.radians(att.angle_deg) * (
                        1.0 + pos_rng.uniform(-att.angle_jitter, att.angle_jitter)
                    )
                    rot = tan_angle - math.pi * 0.5 + (s_dir * ang_jit if s_dir != 0 else ang_jit)
                    cos_r = math.cos(rot)
                    sin_r = math.sin(rot)

                    inst_gp = jitter_generator_params(gen, base_gp, att.param_jitter, pos_rng)
                    if has_seed_param:
                        inst_gp["seed"] = pos_seed % 10000
                    gen_mode = "silhouette" if spec.output_mode == "laser_weld" else spec.output_mode
                    generated = gen.generate(inst_gp, output_mode=gen_mode)

                    att_noise_spec = (
                        DeformNoiseSpec(
                            noise_type="perlin",
                            strength_mm=att.noise_strength,
                            scale_mm=att.noise_scale,
                            octaves=2,
                            roughness=0.5,
                            seed=pos_seed,
                        )
                        if att.noise_strength > 1e-6
                        else None
                    )

                    def _place(poly: Polyline2D, closed: bool) -> Polyline2D:
                        placed = [
                            (
                                ax + (x * size_jit) * cos_r - (y * size_jit) * sin_r,
                                ay + (x * size_jit) * sin_r + (y * size_jit) * cos_r,
                            )
                            for x, y in poly
                        ]
                        if att_noise_spec is not None:
                            placed = [
                                (float(x), float(y))
                                for x, y in deform_polyline(placed, att_noise_spec, closed=closed)
                            ]
                        return placed

                    # Local +Y axis in world space (stem base -> tip) for tip_over_base depth ramp
                    tip_dx = -sin_r
                    tip_dy = cos_r
                    depth_frame = (ax, ay, tip_dx, tip_dy, size_jit)
                    rand_prio = pos_rng.random()

                    for sil in generated.silhouettes:
                        if len(sil) < 3:
                            continue
                        placed = _place(sil, True)
                        if spec.output_mode in ("silhouette", "laser_weld"):
                            polygons.append(placed)
                            layered_items.append(
                                _ClipItem(
                                    layer=att_layer_base + att_layer_seq,
                                    poly=placed,
                                    bbox=_poly_bbox(placed),
                                    slot_idx=att_idx,
                                    instance_id=(att_idx, pos_index),
                                    pos_index=pos_index,
                                    overlap_mode=att.overlap_mode,
                                    depth_frame=depth_frame,
                                    rand_prio=rand_prio,
                                )
                            )
                            att_layer_seq += 1
                        else:
                            polylines.append(placed)
                    for stk in generated.strokes:
                        if len(stk) < 2:
                            continue
                        polylines.append(_place(stk, False))
                    pos_index += 1

                side = -side
                dist += eff_spacing

    # Optional organic 2D noise deformation across all generated geometry
    if spec.noise_strength > 1e-6:
        noise_spec = DeformNoiseSpec(
            noise_type="perlin",
            strength_mm=spec.noise_strength,
            scale_mm=10.0,
            octaves=2,
            roughness=0.5,
            seed=spec.seed,
        )
        polygons = [
            [(float(x), float(y)) for x, y in deform_polyline(poly, noise_spec, closed=True)]
            for poly in polygons
        ]
        layered_items = [
            _ClipItem(
                layer=item.layer,
                poly=(deformed := [(float(x), float(y)) for x, y in deform_polyline(item.poly, noise_spec, closed=True)]),
                bbox=_poly_bbox(deformed),
                slot_idx=item.slot_idx,
                instance_id=item.instance_id,
                pos_index=item.pos_index,
                overlap_mode=item.overlap_mode,
                depth_frame=item.depth_frame,
                rand_prio=item.rand_prio,
            )
            for item in layered_items
        ]
        seamless_ring_pairs = [
            (
                layer,
                [(float(x), float(y)) for x, y in deform_polyline(left, noise_spec, closed=True)],
                [(float(x), float(y)) for x, y in deform_polyline(right, noise_spec, closed=True)],
            )
            for layer, left, right in seamless_ring_pairs
        ]
        polylines = [
            [(float(x), float(y)) for x, y in deform_polyline(pl, noise_spec, closed=False)]
            for pl in polylines
        ]

    # Hidden-line occlusion for silhouette mode: slot N-1 > ... > slot 0 > stems
    clipped_wires: list[Polyline2D] = []
    if spec.output_mode == "silhouette" and (layered_items or seamless_ring_pairs):
        occluder_only_items: list[_ClipItem] = []
        seamless_rings: list[_ClipItem] = []
        for layer, left_ring, right_ring in seamless_ring_pairs:
            seamless_rings.append(
                _ClipItem(layer=layer, poly=left_ring, bbox=_poly_bbox(left_ring), slot_idx=-1)
            )
            seamless_rings.append(
                _ClipItem(layer=layer, poly=right_ring, bbox=_poly_bbox(right_ring), slot_idx=-1)
            )
            n_pts = min(len(left_ring), len(right_ring))
            if n_pts >= 3:
                for seg_i in range(n_pts):
                    j = (seg_i + 1) % n_pts
                    quad = [left_ring[seg_i], left_ring[j], right_ring[j], right_ring[seg_i]]
                    occluder_only_items.append(
                        _ClipItem(layer=layer, poly=quad, bbox=_poly_bbox(quad), slot_idx=-1)
                    )

        all_occluders: list[_ClipItem] = [*layered_items, *occluder_only_items]

        def _candidate_occluders(subject: _ClipItem) -> list[_ClipItem]:
            minx, miny, maxx, maxy = subject.bbox
            out_occ: list[_ClipItem] = []
            for occ in all_occluders:
                if occ is subject:
                    continue
                ob = occ.bbox
                if maxx < ob[0] or minx > ob[2] or maxy < ob[1] or miny > ob[3]:
                    continue
                if occ.slot_idx != subject.slot_idx:
                    if occ.layer > subject.layer:
                        out_occ.append(occ)
                elif occ.instance_id == subject.instance_id:
                    if occ.layer > subject.layer:
                        out_occ.append(occ)
                else:
                    # Same slot, different instance: include for mode-specific check
                    if subject.overlap_mode == "forward" and occ.layer <= subject.layer:
                        continue
                    if subject.overlap_mode == "reverse" and occ.pos_index >= subject.pos_index:
                        continue
                    out_occ.append(occ)
            return out_occ

        for ring_item in seamless_rings:
            clipped_wires.extend(
                clip_polyline_against_occluders(
                    ring_item.poly, True, _candidate_occluders(ring_item), subject=ring_item
                )
            )
        for item in layered_items:
            clipped_wires.extend(
                clip_polyline_against_occluders(
                    item.poly, True, _candidate_occluders(item), subject=item
                )
            )

    result: dict[str, Any] = {
        "polygons": polygons,
        "polylines": polylines,
        "clipped_wires": clipped_wires,
    }
    if spec.output_mode == "laser_weld":
        closed_cuts: list[Polyline2D] = []
        for poly in polygons:
            if len(poly) < 3:
                continue
            pts = list(poly)
            if (pts[0][0] - pts[-1][0]) ** 2 + (pts[0][1] - pts[-1][1]) ** 2 > 1e-12:
                pts.append(pts[0])
            closed_cuts.append(pts)
        result["cut_polygons"] = closed_cuts
        result["score_strokes"] = polylines
        result["stem_width_warning"] = laser_stem_width_warning(spec.stem_width)
    return result
