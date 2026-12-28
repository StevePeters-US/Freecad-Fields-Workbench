# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Pure-Python parametric Banner & Plaque 2D path generators (no FreeCAD imports).

Each generated path is a dictionary compatible with ``Path2DNode``:
``{"nodes": [{"x", "y", "in_x", "in_y", "out_x", "out_y", "smooth"}, ...], "closed": bool}``.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping

BANNER_PRESETS: tuple[str, ...] = (
    "ribbon",
    "arched_plaque",
    "notched_frame",
    "shield",
    "scalloped_oval",
    "pointed_arrow",
    "scalloped_rect",
    "badge_crest",
    "oval_frame",
    "tab_sign",
)

_KAPPA = 0.5522847498307936  # 4/3 * (sqrt(2) - 1) for quarter-circle cubic Bezier


@dataclass(frozen=True)
class BannerSpec:
    """Validated parametric banner / plaque specification."""

    preset: str
    width: float
    height: float
    arch_height: float
    tail_width: float
    corner_radius: float
    border_inset: float
    center_x: float
    center_y: float
    filled: bool
    mirror_x: bool = False
    angle_deg: float = 0.0


def validate_banner_params(params: Mapping[str, Any]) -> BannerSpec:
    """Validate and normalize a ``banner_2d`` parameter dictionary."""
    preset = str(params.get("preset", "ribbon")).strip().lower()
    if preset not in BANNER_PRESETS:
        raise ValueError(
            f"preset must be one of {BANNER_PRESETS}, got '{preset}'"
        )

    width = float(params.get("width", 160.0))
    height = float(params.get("height", 50.0))
    if not math.isfinite(width) or width <= 0.0:
        raise ValueError(f"width must be finite and > 0, got {width}")
    if not math.isfinite(height) or height <= 0.0:
        raise ValueError(f"height must be finite and > 0, got {height}")

    arch_height = float(params.get("arch_height", 15.0))
    tail_width = float(params.get("tail_width", 25.0))
    corner_radius = float(params.get("corner_radius", 12.0))
    border_inset = float(params.get("border_inset", 0.0))
    for name, val in (
        ("arch_height", arch_height),
        ("tail_width", tail_width),
        ("corner_radius", corner_radius),
        ("border_inset", border_inset),
    ):
        if not math.isfinite(val) or val < 0.0:
            raise ValueError(f"{name} must be finite and >= 0, got {val}")

    center_x = float(params.get("center_x", 0.0))
    center_y = float(params.get("center_y", 0.0))
    if not (math.isfinite(center_x) and math.isfinite(center_y)):
        raise ValueError(
            f"center_x and center_y must be finite, got ({center_x}, {center_y})"
        )

    filled = bool(params.get("filled", False))
    mirror_x = bool(params.get("mirror_x", False))
    angle_deg = float(params.get("angle_deg", 0.0))
    if not math.isfinite(angle_deg):
        raise ValueError(f"angle_deg must be finite, got {angle_deg}")

    return BannerSpec(
        preset=preset,
        width=width,
        height=height,
        arch_height=arch_height,
        tail_width=tail_width,
        corner_radius=corner_radius,
        border_inset=border_inset,
        center_x=center_x,
        center_y=center_y,
        filled=filled,
        mirror_x=mirror_x,
        angle_deg=angle_deg,
    )


def _node(
    x: float,
    y: float,
    *,
    in_x: float | None = None,
    in_y: float | None = None,
    out_x: float | None = None,
    out_y: float | None = None,
    smooth: bool = False,
) -> dict[str, Any]:
    return {
        "x": float(x),
        "y": float(y),
        "in_x": float(x if in_x is None else in_x),
        "in_y": float(y if in_y is None else in_y),
        "out_x": float(x if out_x is None else out_x),
        "out_y": float(y if out_y is None else out_y),
        "smooth": bool(smooth),
    }


def _offset_path(path: dict[str, Any], cx: float, cy: float) -> dict[str, Any]:
    if cx == 0.0 and cy == 0.0:
        return path
    moved = []
    for n in path["nodes"]:
        moved.append(
            {
                "x": n["x"] + cx,
                "y": n["y"] + cy,
                "in_x": n["in_x"] + cx,
                "in_y": n["in_y"] + cy,
                "out_x": n["out_x"] + cx,
                "out_y": n["out_y"] + cy,
                "smooth": n["smooth"],
            }
        )
    return {"nodes": moved, "closed": path["closed"]}


def _mirror_path_x(path: dict[str, Any]) -> dict[str, Any]:
    """Reflect a path about the vertical axis x = 0 (node order and handle roles kept)."""
    mirrored = []
    for n in path["nodes"]:
        mirrored.append(
            {
                "x": -n["x"],
                "y": n["y"],
                "in_x": -n["in_x"],
                "in_y": n["in_y"],
                "out_x": -n["out_x"],
                "out_y": n["out_y"],
                "smooth": n["smooth"],
            }
        )
    return {"nodes": mirrored, "closed": path["closed"]}


def _rotate_path(path: dict[str, Any], angle_deg: float) -> dict[str, Any]:
    """Rotate a path and its Bezier handles around the origin by ``angle_deg`` (CCW)."""
    rad = math.radians(angle_deg)
    ca = math.cos(rad)
    sa = math.sin(rad)
    rotated = []
    for n in path["nodes"]:
        rotated.append(
            {
                "x": n["x"] * ca - n["y"] * sa,
                "y": n["x"] * sa + n["y"] * ca,
                "in_x": n["in_x"] * ca - n["in_y"] * sa,
                "in_y": n["in_x"] * sa + n["in_y"] * ca,
                "out_x": n["out_x"] * ca - n["out_y"] * sa,
                "out_y": n["out_x"] * sa + n["out_y"] * ca,
                "smooth": n["smooth"],
            }
        )
    return {"nodes": rotated, "closed": path["closed"]}


def _build_arched_body(w: float, h: float, arch: float) -> dict[str, Any]:
    hw = w / 2.0
    hh = h / 2.0
    ctrl_x = hw * 0.45
    # Bottom-left -> bottom-right (arched) -> top-right -> top-left (arched)
    nodes = [
        _node(-hw, -hh, out_x=-ctrl_x, out_y=-hh + arch),
        _node(hw, -hh, in_x=ctrl_x, in_y=-hh + arch),
        _node(hw, hh, out_x=ctrl_x, out_y=hh + arch),
        _node(-hw, hh, in_x=-ctrl_x, in_y=hh + arch),
    ]
    return {"nodes": nodes, "closed": True}


def _build_ribbon(spec: BannerSpec) -> list[dict[str, Any]]:
    paths = [_build_arched_body(spec.width, spec.height, spec.arch_height)]
    if spec.tail_width > 0.0:
        hw = spec.width / 2.0
        hh = spec.height / 2.0
        tw = spec.tail_width
        drop = hh * 0.30
        notch = tw * 0.40
        # Left swallowtail
        left_tail = {
            "nodes": [
                _node(-hw, -hh - drop),
                _node(-hw - tw, -hh - drop),
                _node(-hw - tw + notch, -drop),
                _node(-hw - tw, hh - drop),
                _node(-hw, hh - drop),
            ],
            "closed": True,
        }
        # Right swallowtail
        right_tail = {
            "nodes": [
                _node(hw, -hh - drop),
                _node(hw + tw, -hh - drop),
                _node(hw + tw - notch, -drop),
                _node(hw + tw, hh - drop),
                _node(hw, hh - drop),
            ],
            "closed": True,
        }
        paths.extend([left_tail, right_tail])
    return paths


def _build_notched_rect(w: float, h: float, r: float) -> dict[str, Any]:
    hw = w / 2.0
    hh = h / 2.0
    nr = min(r, w / 4.0, h / 4.0)
    if nr <= 1e-6:
        return {
            "nodes": [
                _node(-hw, -hh),
                _node(hw, -hh),
                _node(hw, hh),
                _node(-hw, hh),
            ],
            "closed": True,
        }
    k = nr * _KAPPA
    # Concave quarter-circle notches at all 4 corners (CCW)
    nodes = [
        _node(-hw + nr, -hh),
        _node(hw - nr, -hh, out_x=hw - nr, out_y=-hh + k),
        _node(hw, -hh + nr, in_x=hw - k, in_y=-hh + nr),
        _node(hw, hh - nr, out_x=hw - k, out_y=hh - nr),
        _node(hw - nr, hh, in_x=hw - nr, in_y=hh - k),
        _node(-hw + nr, hh, out_x=-hw + nr, out_y=hh - k),
        _node(-hw, hh - nr, in_x=-hw + k, in_y=hh - nr),
        _node(-hw, -hh + nr, out_x=-hw + k, out_y=-hh + nr),
    ]
    # Close the last concave notch back to (-hw + nr, -hh)
    nodes[0]["in_x"] = -hw + nr
    nodes[0]["in_y"] = -hh + k
    return {"nodes": nodes, "closed": True}


def _build_notched_frame(spec: BannerSpec) -> list[dict[str, Any]]:
    paths = [_build_notched_rect(spec.width, spec.height, spec.corner_radius)]
    if spec.border_inset > 0.0:
        inner_w = spec.width - 2.0 * spec.border_inset
        inner_h = spec.height - 2.0 * spec.border_inset
        if inner_w > 1e-3 and inner_h > 1e-3:
            inner_r = max(0.0, spec.corner_radius - spec.border_inset * 0.5)
            paths.append(_build_notched_rect(inner_w, inner_h, inner_r))
    return paths


def _build_shield(spec: BannerSpec) -> list[dict[str, Any]]:
    hw = spec.width / 2.0
    hh = spec.height / 2.0
    mid_y = -hh * 0.05
    top_dip = min(hh * 0.18, spec.arch_height * 0.5)
    nodes = [
        # Bottom apex
        _node(0.0, -hh, in_x=-hw * 0.45, in_y=-hh * 0.72, out_x=hw * 0.45, out_y=-hh * 0.72),
        # Right lower shoulder
        _node(hw, mid_y, in_x=hw, in_y=-hh * 0.45),
        # Top-right corner
        _node(hw, hh, out_x=hw * 0.55, out_y=hh - top_dip),
        # Top center dip
        _node(0.0, hh - top_dip * 0.6, in_x=hw * 0.25, in_y=hh - top_dip * 0.6, out_x=-hw * 0.25, out_y=hh - top_dip * 0.6, smooth=True),
        # Top-left corner
        _node(-hw, hh, in_x=-hw * 0.55, in_y=hh - top_dip),
        # Left lower shoulder
        _node(-hw, mid_y, out_x=-hw, out_y=-hh * 0.45),
    ]
    return [{"nodes": nodes, "closed": True}]


def _build_scalloped_oval(spec: BannerSpec) -> list[dict[str, Any]]:
    rx = spec.width / 2.0
    ry = spec.height / 2.0
    lobes = 12
    lobe_amp = 0.08
    nodes: list[dict[str, Any]] = []
    for i in range(lobes):
        a0 = 2.0 * math.pi * i / lobes
        a1 = 2.0 * math.pi * (i + 1) / lobes
        a_mid = 0.5 * (a0 + a1)
        x0 = rx * math.cos(a0)
        y0 = ry * math.sin(a0)
        # Outward control points bulge the scallop lobe
        bulge = 1.0 + lobe_amp
        bx1 = rx * bulge * math.cos(a0 + (a_mid - a0) * 0.6)
        by1 = ry * bulge * math.sin(a0 + (a_mid - a0) * 0.6)
        a_prev = 2.0 * math.pi * (i - 1) / lobes
        a_prev_mid = 0.5 * (a_prev + a0)
        bx0 = rx * bulge * math.cos(a0 - (a0 - a_prev_mid) * 0.6)
        by0 = ry * bulge * math.sin(a0 - (a0 - a_prev_mid) * 0.6)
        nodes.append(
            _node(x0, y0, in_x=bx0, in_y=by0, out_x=bx1, out_y=by1, smooth=False)
        )
    return [{"nodes": nodes, "closed": True}]


def _build_pointed_arrow(spec: BannerSpec) -> list[dict[str, Any]]:
    hw = spec.width / 2.0
    hh = spec.height / 2.0
    tw = min(spec.tail_width, spec.width * 0.45)
    shaft_h = hh * 0.65 if tw > 1e-6 else hh
    body_right = hw - tw
    r = min(spec.corner_radius, max(0.0, (body_right - (-hw)) * 0.25), shaft_h * 0.45)

    nodes: list[dict[str, Any]] = []
    # Start at bottom-left of shaft
    if r > 1e-6:
        k = r * _KAPPA
        nodes.append(_node(-hw + r, -shaft_h, in_x=-hw + r - k, in_y=-shaft_h))
    else:
        nodes.append(_node(-hw, -shaft_h))

    if tw > 1e-6:
        nodes.append(_node(body_right, -shaft_h))
        nodes.append(_node(body_right, -hh))
        nodes.append(_node(hw, 0.0))
        nodes.append(_node(body_right, hh))
        nodes.append(_node(body_right, shaft_h))
    else:
        nodes.append(_node(hw, -hh))
        nodes.append(_node(hw, hh))

    if r > 1e-6:
        k = r * _KAPPA
        nodes.append(_node(-hw + r, shaft_h, out_x=-hw + r - k, out_y=shaft_h))
        nodes.append(_node(-hw, shaft_h - r, in_x=-hw, in_y=shaft_h - r + k))
        nodes.append(_node(-hw, -shaft_h + r, out_x=-hw, out_y=-shaft_h + r - k))
    else:
        nodes.append(_node(-hw, shaft_h))

    return [{"nodes": nodes, "closed": True}]


def _build_scalloped_rect_single(w: float, h: float, depth: float) -> dict[str, Any]:
    hw = w / 2.0
    hh = h / 2.0
    d = min(depth, hh * 0.35)
    lobes = 4
    step = w / lobes
    nodes: list[dict[str, Any]] = []

    # Bottom edge: left -> right
    for i in range(lobes):
        x0 = -hw + i * step
        out_x = x0 + step * 0.33
        out_y = -hh + d
        if i == 0:
            nodes.append(_node(x0, -hh, out_x=out_x, out_y=out_y))
        else:
            in_x = x0 - step * 0.33
            nodes.append(_node(x0, -hh, in_x=in_x, in_y=-hh + d, out_x=out_x, out_y=out_y))
    # Bottom-right corner
    nodes.append(_node(hw, -hh, in_x=hw - step * 0.33, in_y=-hh + d))

    # Top edge: right -> left
    for i in range(lobes):
        x0 = hw - i * step
        out_x = x0 - step * 0.33
        out_y = hh - d
        if i == 0:
            nodes.append(_node(x0, hh, out_x=out_x, out_y=out_y))
        else:
            in_x = x0 + step * 0.33
            nodes.append(_node(x0, hh, in_x=in_x, in_y=hh - d, out_x=out_x, out_y=out_y))
    # Top-left corner
    nodes.append(_node(-hw, hh, in_x=-hw + step * 0.33, in_y=hh - d))

    return {"nodes": nodes, "closed": True}


def _build_scalloped_rect(spec: BannerSpec) -> list[dict[str, Any]]:
    paths = [_build_scalloped_rect_single(spec.width, spec.height, spec.corner_radius)]
    if spec.border_inset > 0.0:
        inner_w = spec.width - 2.0 * spec.border_inset
        inner_h = spec.height - 2.0 * spec.border_inset
        if inner_w > 1e-3 and inner_h > 1e-3:
            inner_d = max(0.0, spec.corner_radius - spec.border_inset * 0.5)
            paths.append(_build_scalloped_rect_single(inner_w, inner_h, inner_d))
    return paths


def _build_badge_crest_single(w: float, h: float, arch: float) -> dict[str, Any]:
    hw = w / 2.0
    hh = h / 2.0
    crown = min(arch, hh * 0.35)
    nodes = [
        # Bottom apex
        _node(0.0, -hh, in_x=-hw * 0.55, in_y=-hh * 0.78, out_x=hw * 0.55, out_y=-hh * 0.78),
        # Right lower curve
        _node(hw * 0.88, -hh * 0.15, in_x=hw * 0.92, in_y=-hh * 0.50, out_x=hw * 0.96, out_y=hh * 0.25, smooth=True),
        # Top-right shoulder
        _node(hw, hh - crown, in_x=hw, in_y=hh - crown - hh * 0.25, out_x=hw * 0.55, out_y=hh),
        # Top crown center
        _node(0.0, hh, in_x=hw * 0.28, in_y=hh, out_x=-hw * 0.28, out_y=hh, smooth=True),
        # Top-left shoulder
        _node(-hw, hh - crown, in_x=-hw * 0.55, in_y=hh, out_x=-hw, out_y=hh - crown - hh * 0.25),
        # Left lower curve
        _node(-hw * 0.88, -hh * 0.15, in_x=-hw * 0.96, in_y=hh * 0.25, out_x=-hw * 0.92, out_y=-hh * 0.50, smooth=True),
    ]
    return {"nodes": nodes, "closed": True}


def _build_badge_crest(spec: BannerSpec) -> list[dict[str, Any]]:
    paths = [_build_badge_crest_single(spec.width, spec.height, spec.arch_height)]
    if spec.border_inset > 0.0:
        inner_w = spec.width - 2.0 * spec.border_inset
        inner_h = spec.height - 2.0 * spec.border_inset
        if inner_w > 1e-3 and inner_h > 1e-3:
            paths.append(_build_badge_crest_single(inner_w, inner_h, spec.arch_height))
    return paths


def _build_oval_single(w: float, h: float) -> dict[str, Any]:
    rx = w / 2.0
    ry = h / 2.0
    kx = rx * _KAPPA
    ky = ry * _KAPPA
    nodes = [
        _node(rx, 0.0, in_x=rx, in_y=-ky, out_x=rx, out_y=ky, smooth=True),
        _node(0.0, ry, in_x=kx, in_y=ry, out_x=-kx, out_y=ry, smooth=True),
        _node(-rx, 0.0, in_x=-rx, in_y=ky, out_x=-rx, out_y=-ky, smooth=True),
        _node(0.0, -ry, in_x=-kx, in_y=-ry, out_x=kx, out_y=-ry, smooth=True),
    ]
    return {"nodes": nodes, "closed": True}


def _build_oval_frame(spec: BannerSpec) -> list[dict[str, Any]]:
    paths = [_build_oval_single(spec.width, spec.height)]
    if spec.border_inset > 0.0:
        inner_w = spec.width - 2.0 * spec.border_inset
        inner_h = spec.height - 2.0 * spec.border_inset
        if inner_w > 1e-3 and inner_h > 1e-3:
            paths.append(_build_oval_single(inner_w, inner_h))
    return paths


def _build_tab_sign_single(w: float, h: float, tab_w: float) -> dict[str, Any]:
    hw = w / 2.0
    hh = h / 2.0
    tw = min(tab_w, w * 0.30)
    if tw <= 1e-6:
        return {
            "nodes": [
                _node(-hw, -hh),
                _node(hw, -hh),
                _node(hw, hh),
                _node(-hw, hh),
            ],
            "closed": True,
        }
    bx = hw - tw
    ty = hh * 0.45
    kt = ty * _KAPPA
    nodes = [
        _node(-bx, -hh),
        _node(bx, -hh),
        _node(bx, -ty),
        # Right protruding rounded tab
        _node(hw, 0.0, in_x=hw, in_y=-kt, out_x=hw, out_y=kt, smooth=True),
        _node(bx, ty),
        _node(bx, hh),
        _node(-bx, hh),
        _node(-bx, ty),
        # Left protruding rounded tab
        _node(-hw, 0.0, in_x=-hw, in_y=kt, out_x=-hw, out_y=-kt, smooth=True),
        _node(-bx, -ty),
    ]
    return {"nodes": nodes, "closed": True}


def _build_tab_sign(spec: BannerSpec) -> list[dict[str, Any]]:
    paths = [_build_tab_sign_single(spec.width, spec.height, spec.tail_width)]
    if spec.border_inset > 0.0:
        inner_w = spec.width - 2.0 * spec.border_inset
        inner_h = spec.height - 2.0 * spec.border_inset
        if inner_w > 1e-3 and inner_h > 1e-3:
            inner_tw = max(0.0, spec.tail_width - spec.border_inset * 0.5)
            paths.append(_build_tab_sign_single(inner_w, inner_h, inner_tw))
    return paths


def build_banner_paths(spec: BannerSpec) -> list[dict[str, Any]]:
    """Build ``path_2d``-compatible path dicts for the given ``BannerSpec``."""
    if spec.preset == "ribbon":
        raw = _build_ribbon(spec)
    elif spec.preset == "arched_plaque":
        raw = [_build_arched_body(spec.width, spec.height, spec.arch_height)]
    elif spec.preset == "notched_frame":
        raw = _build_notched_frame(spec)
    elif spec.preset == "shield":
        raw = _build_shield(spec)
    elif spec.preset == "scalloped_oval":
        raw = _build_scalloped_oval(spec)
    elif spec.preset == "pointed_arrow":
        raw = _build_pointed_arrow(spec)
    elif spec.preset == "scalloped_rect":
        raw = _build_scalloped_rect(spec)
    elif spec.preset == "badge_crest":
        raw = _build_badge_crest(spec)
    elif spec.preset == "oval_frame":
        raw = _build_oval_frame(spec)
    elif spec.preset == "tab_sign":
        raw = _build_tab_sign(spec)
    else:
        raise ValueError(f"Unsupported banner preset '{spec.preset}'")

    if spec.mirror_x:
        # Presets are built about the origin, so mirroring about x = 0 mirrors about the centre.
        raw = [_mirror_path_x(p) for p in raw]
    if abs(spec.angle_deg) > 1e-9:
        raw = [_rotate_path(p, spec.angle_deg) for p in raw]
    return [_offset_path(p, spec.center_x, spec.center_y) for p in raw]
