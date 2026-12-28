# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/cam/bit_profile.py

Parametric rotary cutter profiles P(r) (height of cutting envelope above tool tip at
radial offset r), Euclidean Minkowski stock-to-leave expansion, and ball/bullnose
scallop-height <-> step-over conversions.
"""

from dataclasses import dataclass
import math
import numpy as np

BIT_KINDS = ("flat", "ball", "bullnose", "vbit", "tapered_ball")


@dataclass(frozen=True)
class BitProfile:
    """Axisymmetric cutting tool envelope about +Z; tip sits at (0, 0, 0)."""

    kind: str
    radius: float
    cutting_edge_height: float = 0.0
    corner_radius: float = 0.0
    half_angle_deg: float = 45.0
    tip_radius: float = 0.0

    def __post_init__(self):
        if self.kind not in BIT_KINDS:
            raise ValueError(f"Unknown bit kind {self.kind!r}; expected one of {BIT_KINDS}")
        if not math.isfinite(self.radius) or self.radius <= 0.0:
            raise ValueError(f"radius must be finite and positive, got {self.radius!r}")
        if self.cutting_edge_height < 0.0:
            raise ValueError("cutting_edge_height must be >= 0")
        if self.kind == "bullnose":
            if not (0.0 < self.corner_radius <= self.radius + 1e-9):
                raise ValueError("bullnose corner_radius must satisfy 0 < corner_radius <= radius")
        if self.kind in ("vbit", "tapered_ball"):
            if not (0.0 < self.half_angle_deg < 90.0):
                raise ValueError("half_angle_deg must be strictly between 0 and 90")
        if self.kind == "vbit":
            if not (0.0 <= self.tip_radius < self.radius):
                raise ValueError("vbit tip_radius must satisfy 0 <= tip_radius < radius")
        if self.kind == "tapered_ball":
            if not (0.0 < self.tip_radius <= self.radius + 1e-9):
                raise ValueError("tapered_ball tip_radius (ball radius) must be in (0, radius]")

    def height(self, r):
        """Cutting surface height P(r) >= 0 above tip for r in [0, radius] (scalar or ndarray)."""
        r_arr = np.asarray(r, dtype=np.float64)
        if self.kind == "flat":
            return np.zeros_like(r_arr)
        if self.kind == "ball":
            return self.radius - np.sqrt(np.maximum(self.radius ** 2 - r_arr ** 2, 0.0))
        if self.kind == "bullnose":
            rc = min(self.corner_radius, self.radius)
            rf = max(0.0, self.radius - rc)
            dr = np.maximum(r_arr - rf, 0.0)
            return np.where(
                r_arr <= rf,
                0.0,
                rc - np.sqrt(np.maximum(rc ** 2 - dr ** 2, 0.0)),
            )
        if self.kind == "vbit":
            tan_a = math.tan(math.radians(self.half_angle_deg))
            return np.where(r_arr <= self.tip_radius, 0.0, (r_arr - self.tip_radius) / tan_a)
        # tapered_ball: spherical tip of radius rb = tip_radius meeting tangent cone
        rb = min(self.tip_radius, self.radius)
        alpha = math.radians(self.half_angle_deg)
        r_tan = rb * math.cos(alpha)
        z_tan = rb * (1.0 - math.sin(alpha))
        tan_a = math.tan(alpha)
        sphere_z = rb - np.sqrt(np.maximum(rb ** 2 - r_arr ** 2, 0.0))
        cone_z = z_tan + (r_arr - r_tan) / tan_a
        return np.where(r_arr <= r_tan, sphere_z, cone_z)

    def footprint(self, pitch: float):
        """Grid cell offsets (di, dj, P) with cell centre within radius."""
        if pitch <= 0.0:
            raise ValueError("pitch must be positive")
        k = int(math.ceil(self.radius / pitch))
        di, dj = np.meshgrid(np.arange(-k, k + 1), np.arange(-k, k + 1), indexing="ij")
        r = np.hypot(di, dj) * pitch
        keep = r <= self.radius + 1e-9
        return di[keep], dj[keep], self.height(r[keep])


def expanded_profile(profile: BitProfile, stock_to_leave: float = 0.0):
    """Return (effective_profile, z_shift) for exact Euclidean stock_to_leave >= 0.

    Dropping `effective_profile` against f(p) >= 0 and adding `z_shift` to the resulting
    tip Z keeps the real `profile` at true Euclidean distance >= stock_to_leave from
    {p : f(p) <= 0}, regardless of field.lipschitz().
    """
    s = float(stock_to_leave)
    if s < -1e-12:
        raise ValueError(f"stock_to_leave must be >= 0, got {s}")
    if s <= 1e-12:
        return profile, 0.0
    ceh = profile.cutting_edge_height
    if profile.kind == "flat":
        return BitProfile("bullnose", radius=profile.radius + s,
                          cutting_edge_height=ceh, corner_radius=s), s
    if profile.kind == "ball":
        return BitProfile("ball", radius=profile.radius + s,
                          cutting_edge_height=ceh), s
    if profile.kind == "bullnose":
        return BitProfile("bullnose", radius=profile.radius + s,
                          cutting_edge_height=ceh,
                          corner_radius=min(profile.corner_radius, profile.radius) + s), s
    if profile.kind == "tapered_ball":
        return BitProfile("tapered_ball", radius=profile.radius + s,
                          cutting_edge_height=ceh,
                          half_angle_deg=profile.half_angle_deg,
                          tip_radius=profile.tip_radius + s), s
    # vbit: cone + flat tip; conservative outer radius + tip sphere approximated by bullnose/vbit
    alpha = math.radians(profile.half_angle_deg)
    # Normal offset s of cone z = (r - rt)/tan(alpha) shifts r outward by s / cos(alpha)
    return BitProfile("vbit", radius=profile.radius + s / math.cos(alpha),
                      cutting_edge_height=ceh,
                      half_angle_deg=profile.half_angle_deg,
                      tip_radius=profile.tip_radius + s), s


def scallop_to_stepover(ball_radius: float, scallop_height: float) -> float:
    """Step-over s = 2 * sqrt(2*R*h - h^2) for a ball/corner radius R > 0 and cusp h > 0."""
    if ball_radius <= 0.0 or scallop_height <= 0.0:
        raise ValueError("ball_radius and scallop_height must be positive")
    h = min(float(scallop_height), float(ball_radius))
    return float(2.0 * math.sqrt(max(0.0, 2.0 * ball_radius * h - h * h)))


def stepover_to_scallop(ball_radius: float, step_over: float) -> float:
    """Cusp height h = R - sqrt(max(R^2 - (s/2)^2, 0)) on a flat plane."""
    if ball_radius <= 0.0 or step_over <= 0.0:
        raise ValueError("ball_radius and step_over must be positive")
    half = min(0.5 * float(step_over), float(ball_radius))
    return float(ball_radius - math.sqrt(max(0.0, ball_radius ** 2 - half ** 2)))
