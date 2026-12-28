# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Pure-Python 2D organic deform noise for polylines (no FreeCAD/Qt imports)."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Sequence

NOISE_TYPES: tuple[str, ...] = ("none", "perlin", "smooth_value", "organic_wave")

_SEED_Y_OFFSET = 1013904223
_WAVE_COMPONENTS: tuple[tuple[float, float, float], ...] = (
    # (angle_rad, frequency, weight) — weights sum to 1.0
    (0.35, 1.00, 0.50),
    (1.42, 1.37, 0.30),
    (2.51, 0.73, 0.20),
)


@dataclass(frozen=True)
class DeformNoiseSpec:
    """Parameters controlling 2D organic polyline deformation."""

    noise_type: str = "none"
    strength_mm: float = 0.0
    scale_mm: float = 25.0
    seed: int = 0
    octaves: int = 1
    roughness: float = 0.5


def _hash_2d(ix: int, iy: int, seed: int) -> int:
    """Deterministic 32-bit integer hash for 2D lattice coordinates and seed."""
    h = (
        (ix * 374761393)
        + (iy * 668265263)
        + (seed * 1442695041)
    ) & 0xFFFFFFFF
    h = ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF
    h ^= h >> 16
    return h


def _fade(t: float) -> float:
    """Quintic Perlin fade curve ``6t^5 - 15t^4 + 10t^3``."""
    return t * t * t * (t * (t * 6.0 - 15.0) + 10.0)


def _lerp(a: float, b: float, t: float) -> float:
    """Linear interpolation between ``a`` and ``b``."""
    return a + t * (b - a)


def _grad_dot(ix: int, iy: int, dx: float, dy: float, seed: int) -> float:
    """Dot product of a deterministic unit gradient at ``(ix, iy)`` with ``(dx, dy)``."""
    angle = (_hash_2d(ix, iy, seed) / 4294967296.0) * math.tau
    return math.cos(angle) * dx + math.sin(angle) * dy


def perlin_2d(x: float, y: float, seed: int = 0) -> float:
    """Deterministic 2D gradient Perlin noise in ``[-1.0, 1.0]``."""
    ix = math.floor(x)
    iy = math.floor(y)
    fx = x - ix
    fy = y - iy

    u = _fade(fx)
    v = _fade(fy)

    n00 = _grad_dot(ix, iy, fx, fy, seed)
    n10 = _grad_dot(ix + 1, iy, fx - 1.0, fy, seed)
    n01 = _grad_dot(ix, iy + 1, fx, fy - 1.0, seed)
    n11 = _grad_dot(ix + 1, iy + 1, fx - 1.0, fy - 1.0, seed)

    nx0 = _lerp(n00, n10, u)
    nx1 = _lerp(n01, n11, u)
    value = _lerp(nx0, nx1, v) * 1.4142135623730951
    return max(-1.0, min(1.0, value))


def smooth_value_2d(x: float, y: float, seed: int = 0) -> float:
    """Deterministic 2D lattice value noise with quintic fade in ``[-1.0, 1.0]``."""
    ix = math.floor(x)
    iy = math.floor(y)
    fx = x - ix
    fy = y - iy

    u = _fade(fx)
    v = _fade(fy)

    v00 = (_hash_2d(ix, iy, seed) / 4294967295.0) * 2.0 - 1.0
    v10 = (_hash_2d(ix + 1, iy, seed) / 4294967295.0) * 2.0 - 1.0
    v01 = (_hash_2d(ix, iy + 1, seed) / 4294967295.0) * 2.0 - 1.0
    v11 = (_hash_2d(ix + 1, iy + 1, seed) / 4294967295.0) * 2.0 - 1.0

    nx0 = _lerp(v00, v10, u)
    nx1 = _lerp(v01, v11, u)
    return _lerp(nx0, nx1, v)


def organic_wave_2d(x: float, y: float, seed: int = 0) -> float:
    """Sum of 3 low-frequency rotated sine waves with seeded phases in ``[-1.0, 1.0]``."""
    total = 0.0
    for idx, (angle, freq, weight) in enumerate(_WAVE_COMPONENTS):
        phase = (_hash_2d(idx + 1, 17, seed) / 4294967296.0) * math.tau
        proj = x * math.cos(angle) + y * math.sin(angle)
        total += weight * math.sin(proj * freq * math.tau + phase)
    return max(-1.0, min(1.0, total))


def sample_noise_2d(x: float, y: float, noise_type: str, seed: int = 0) -> float:
    """Sample the named 2D noise field at ``(x, y)``."""
    if noise_type == "none":
        return 0.0
    if noise_type == "perlin":
        return perlin_2d(x, y, seed)
    if noise_type == "smooth_value":
        return smooth_value_2d(x, y, seed)
    if noise_type == "organic_wave":
        return organic_wave_2d(x, y, seed)
    raise ValueError(f"Unknown noise_type: {noise_type!r}")


def sample_fbm_2d(
    x: float,
    y: float,
    noise_type: str,
    seed: int = 0,
    octaves: int = 1,
    roughness: float = 0.5,
) -> float:
    """Sample normalized multi-octave 2D noise in ``[-1.0, 1.0]``."""
    oct_count = max(1, min(4, int(octaves)))
    if oct_count == 1:
        return sample_noise_2d(x, y, noise_type, seed)
    pers = max(0.1, min(0.9, float(roughness)))
    total = 0.0
    norm = 0.0
    freq = 1.0
    amp = 1.0
    for idx in range(oct_count):
        total += amp * sample_noise_2d(x * freq, y * freq, noise_type, seed + idx * 7919)
        norm += amp
        freq *= 2.0
        amp *= pers
    return max(-1.0, min(1.0, total / norm)) if norm > 0.0 else 0.0


def deform_polyline(
    points: Sequence[tuple[float, float]],
    spec: DeformNoiseSpec,
    closed: bool = False,
) -> list[tuple[float, float]]:
    """Subdivide and organically displace a 2D polyline according to ``spec``."""
    pts = [(float(x), float(y)) for x, y in points]
    if spec.noise_type == "none" or spec.strength_mm <= 0.0 or len(pts) < 2:
        return pts

    scale = max(0.1, float(spec.scale_mm))
    strength = float(spec.strength_mm)
    octaves = max(1, min(4, int(spec.octaves)))
    roughness = max(0.1, min(0.9, float(spec.roughness)))
    max_seg = max(0.1, scale / (6.0 * (2 ** (octaves - 1))))
    input_closed = closed and pts[0] == pts[-1]

    subdivided: list[tuple[float, float]] = [pts[0]]
    for i in range(1, len(pts)):
        x0, y0 = pts[i - 1]
        x1, y1 = pts[i]
        dist = math.hypot(x1 - x0, y1 - y0)
        steps = max(1, math.ceil(dist / max_seg)) if dist > max_seg else 1
        for k in range(1, steps + 1):
            t = k / steps
            subdivided.append((x0 + (x1 - x0) * t, y0 + (y1 - y0) * t))

    deformed: list[tuple[float, float]] = []
    for x, y in subdivided:
        nx = x / scale
        ny = y / scale
        dx = sample_fbm_2d(nx, ny, spec.noise_type, spec.seed, octaves, roughness) * strength
        dy = (
            sample_fbm_2d(
                nx + 31.7,
                ny - 17.3,
                spec.noise_type,
                spec.seed + _SEED_Y_OFFSET,
                octaves,
                roughness,
            )
            * strength
        )
        deformed.append((x + dx, y + dy))

    if input_closed and len(deformed) >= 2:
        deformed[-1] = deformed[0]

    return deformed
