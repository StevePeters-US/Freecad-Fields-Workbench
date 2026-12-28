# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Pure-Python font discovery, text parameter validation, and arc-text math.

No FreeCAD imports.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

from .hershey_fonts import HERSHEY_FONTS

FONT_MODES: tuple[str, ...] = ("ttf", "hershey")
FONT_CATEGORIES: tuple[str, ...] = ("all", "sans", "serif", "mono", "script", "other")
TEXT_ALIGNMENTS: tuple[str, ...] = ("left", "center", "right")
CURVE_MODES: tuple[str, ...] = ("none", "arc", "path")
ARC_DIRECTIONS: tuple[str, ...] = ("cw", "ccw")
VERTICAL_ANCHORS: tuple[str, ...] = ("baseline", "center")


@dataclass(frozen=True)
class FontInfo:
    """Discovered system font metadata."""

    family: str
    path: str


@dataclass(frozen=True)
class FontVariant:
    """One style variant (e.g. Regular, Bold, Italic) within a font family."""

    style: str
    path: str


@dataclass(frozen=True)
class FontFamilyGroup:
    """A grouped font family with its category and style variants."""

    family: str
    category: str
    variants: tuple[FontVariant, ...]
    default_path: str


@dataclass(frozen=True)
class TextSpec:
    """Validated parametric text specification."""

    text: str
    font_mode: str
    font_path: str
    hershey_font: str
    height: float
    tracking: float
    line_spacing: float
    align: str
    filled: bool
    curve_mode: str
    arc_radius: float
    arc_start_angle: float
    arc_direction: str
    center_x: float
    center_y: float
    path_object_name: str = ""
    path_offset: float = 0.0
    path_flip: bool = False
    mirror_x: bool = False
    angle_deg: float = 0.0
    vertical_anchor: str = "baseline"
    outline_offset: float = 0.0


@dataclass(frozen=True)
class GlyphPlacement:
    """2D anchor point and tangent rotation (degrees) for one glyph on an arc."""

    x: float
    y: float
    angle_deg: float


def default_font_directories(platform: str | None = None) -> list[Path]:
    """Return standard OS font directories for the given platform."""
    plat = platform if platform is not None else sys.platform
    if plat.startswith("win"):
        windir = os.environ.get("WINDIR", "C:\\Windows")
        localappdata = os.environ.get("LOCALAPPDATA", "")
        dirs = [Path(windir) / "Fonts"]
        if localappdata:
            dirs.append(Path(localappdata) / "Microsoft" / "Windows" / "Fonts")
        return dirs
    if plat == "darwin":
        return [
            Path("/System/Library/Fonts"),
            Path("/Library/Fonts"),
            Path.home() / "Library" / "Fonts",
        ]
    # Linux / BSD / other POSIX
    return [
        Path("/usr/share/fonts"),
        Path("/usr/local/share/fonts"),
        Path.home() / ".local" / "share" / "fonts",
        Path.home() / ".fonts",
    ]


def _family_from_path(font_path: Path) -> str:
    stem = font_path.stem.replace("_", " ").replace("-", " ")
    return " ".join(stem.split()) or font_path.stem


def discover_system_fonts(
    search_dirs: Sequence[Path] | None = None,
) -> list[FontInfo]:
    """Recursively scan directories for ``.ttf`` / ``.otf`` fonts, sorted by family."""
    dirs = list(search_dirs) if search_dirs is not None else default_font_directories()
    seen: set[tuple[str, str]] = set()
    fonts: list[FontInfo] = []

    for root in dirs:
        root_path = Path(root)
        if not root_path.exists() or not root_path.is_dir():
            continue
        for entry in root_path.rglob("*"):
            if not entry.is_file():
                continue
            if entry.suffix.lower() not in (".ttf", ".otf"):
                continue
            resolved = str(entry)
            family = _family_from_path(entry)
            key = (family.lower(), resolved)
            if key in seen:
                continue
            seen.add(key)
            fonts.append(FontInfo(family=family, path=resolved))

    fonts.sort(key=lambda info: (info.family.lower(), info.path))
    return fonts


_STYLE_TOKENS: frozenset[str] = frozenset(
    {
        "regular",
        "normal",
        "roman",
        "book",
        "bold",
        "italic",
        "oblique",
        "slanted",
        "light",
        "extralight",
        "ultralight",
        "thin",
        "hairline",
        "medium",
        "semibold",
        "demibold",
        "extrabold",
        "ultrabold",
        "black",
        "heavy",
        "condensed",
        "narrow",
        "compressed",
        "expanded",
        "extended",
        "wide",
        "semi",
        "demi",
        "extra",
        "ultra",
        "bolditalic",
        "boldoblique",
    }
)

_MONO_KEYWORDS: tuple[str, ...] = (
    "mono",
    "code",
    "console",
    "courier",
    "fixed",
    "typewriter",
    "terminal",
    "inconsolata",
    "jetbrains",
    "menlo",
    "consolas",
    "hack",
)
_SCRIPT_KEYWORDS: tuple[str, ...] = (
    "script",
    "hand",
    "brush",
    "cursive",
    "callig",
    "chancery",
    "comic",
    "chalk",
    "marker",
    "lobster",
    "pacifico",
    "caveat",
    "dancing",
    "satisfy",
    "kalam",
    "amatic",
    "z003",
)
_SANS_KEYWORDS: tuple[str, ...] = (
    "sans",
    "arial",
    "helvetica",
    "verdana",
    "tahoma",
    "calibri",
    "segoe",
    "roboto",
    "lato",
    "montserrat",
    "inter",
    "ubuntu",
    "cantarell",
    "futura",
    "gill",
    "trebuchet",
    "gothic",
    "grotesk",
    "grotesque",
    "freesans",
    "nimbus sans",
    "carlito",
    "arimo",
)
_SERIF_KEYWORDS: tuple[str, ...] = (
    "serif",
    "times",
    "garamond",
    "georgia",
    "palatino",
    "cambria",
    "baskerville",
    "caslon",
    "bodoni",
    "didot",
    "bookman",
    "century",
    "charter",
    "merriweather",
    "playfair",
    "lora",
    "crimson",
    "freeserif",
    "nimbus roman",
    "caladea",
    "tinos",
    "c059",
    "p052",
)


def split_font_family_and_style(raw_name: str) -> tuple[str, str]:
    """Split a filename-derived font name into ``(family, style)``."""
    tokens = str(raw_name or "").split()
    if not tokens:
        return ("", "Regular")
    style_tokens: list[str] = []
    while len(tokens) > 1 and tokens[-1].lower() in _STYLE_TOKENS:
        style_tokens.append(tokens.pop())
    style_tokens.reverse()
    family = " ".join(tokens)
    style = " ".join(style_tokens) if style_tokens else "Regular"
    return (family, style)


def classify_font_category(family_name: str) -> str:
    """Classify a font family into ``sans``, ``serif``, ``mono``, ``script``, or ``other``."""
    lower = str(family_name or "").lower()
    if any(kw in lower for kw in _MONO_KEYWORDS):
        return "mono"
    if any(kw in lower for kw in _SCRIPT_KEYWORDS):
        return "script"
    if any(kw in lower for kw in _SANS_KEYWORDS):
        return "sans"
    if any(kw in lower for kw in _SERIF_KEYWORDS):
        return "serif"
    return "other"


def validate_text_params(params: Mapping[str, Any]) -> TextSpec:
    """Validate and normalize a ``text_2d`` parameter dictionary."""
    text = str(params.get("text", "Design"))
    font_mode = str(params.get("font_mode", "hershey")).strip().lower()
    if font_mode not in FONT_MODES:
        raise ValueError(
            f"font_mode must be one of {FONT_MODES}, got '{font_mode}'"
        )

    font_path = str(params.get("font_path", "")).strip()
    hershey_font = str(params.get("hershey_font", "simplex")).strip().lower()
    if hershey_font not in HERSHEY_FONTS:
        raise ValueError(
            f"hershey_font must be one of {HERSHEY_FONTS}, got '{hershey_font}'"
        )

    height = float(params.get("height", 20.0))
    if not math.isfinite(height) or height <= 0.0:
        raise ValueError(f"height must be finite and > 0, got {height}")

    tracking = float(params.get("tracking", 0.0))
    if not math.isfinite(tracking):
        raise ValueError(f"tracking must be finite, got {tracking}")

    line_spacing = float(params.get("line_spacing", 1.25))
    if not math.isfinite(line_spacing) or line_spacing <= 0.0:
        raise ValueError(f"line_spacing must be finite and > 0, got {line_spacing}")

    align = str(params.get("align", "left")).strip().lower()
    if align not in TEXT_ALIGNMENTS:
        raise ValueError(
            f"align must be one of {TEXT_ALIGNMENTS}, got '{align}'"
        )

    filled = bool(params.get("filled", False))

    curve_mode = str(params.get("curve_mode", "none")).strip().lower()
    if curve_mode not in CURVE_MODES:
        raise ValueError(
            f"curve_mode must be one of {CURVE_MODES}, got '{curve_mode}'"
        )

    arc_radius = float(params.get("arc_radius", 80.0))
    if curve_mode == "arc" and (not math.isfinite(arc_radius) or arc_radius <= 0.0):
        raise ValueError(f"arc_radius must be finite and > 0 in arc mode, got {arc_radius}")

    arc_start_angle = float(params.get("arc_start_angle", 90.0))
    if not math.isfinite(arc_start_angle):
        raise ValueError(f"arc_start_angle must be finite, got {arc_start_angle}")

    arc_direction = str(params.get("arc_direction", "cw")).strip().lower()
    if arc_direction not in ARC_DIRECTIONS:
        raise ValueError(
            f"arc_direction must be one of {ARC_DIRECTIONS}, got '{arc_direction}'"
        )

    center_x = float(params.get("center_x", 0.0))
    center_y = float(params.get("center_y", 0.0))
    if not (math.isfinite(center_x) and math.isfinite(center_y)):
        raise ValueError(f"center_x and center_y must be finite, got ({center_x}, {center_y})")

    path_object_name = str(params.get("path_object_name", "")).strip()
    path_offset = float(params.get("path_offset", 0.0))
    if not math.isfinite(path_offset):
        raise ValueError(f"path_offset must be finite, got {path_offset}")
    path_flip = bool(params.get("path_flip", False))
    mirror_x = bool(params.get("mirror_x", False))

    angle_deg = float(params.get("angle_deg", 0.0))
    if not math.isfinite(angle_deg):
        raise ValueError(f"angle_deg must be finite, got {angle_deg}")

    vertical_anchor = str(params.get("vertical_anchor", "baseline")).strip().lower()
    if vertical_anchor not in VERTICAL_ANCHORS:
        raise ValueError(
            f"vertical_anchor must be one of {VERTICAL_ANCHORS}, got '{vertical_anchor}'"
        )

    outline_offset = float(params.get("outline_offset", 0.0))
    if not math.isfinite(outline_offset) or outline_offset < -50.0 or outline_offset > 50.0:
        raise ValueError(
            f"outline_offset must be finite and between -50.0 and 50.0, got {outline_offset}"
        )

    return TextSpec(
        text=text,
        font_mode=font_mode,
        font_path=font_path,
        hershey_font=hershey_font,
        height=height,
        tracking=tracking,
        line_spacing=line_spacing,
        align=align,
        filled=filled,
        curve_mode=curve_mode,
        arc_radius=arc_radius,
        arc_start_angle=arc_start_angle,
        arc_direction=arc_direction,
        center_x=center_x,
        center_y=center_y,
        path_object_name=path_object_name,
        path_offset=path_offset,
        path_flip=path_flip,
        mirror_x=mirror_x,
        angle_deg=angle_deg,
        vertical_anchor=vertical_anchor,
        outline_offset=outline_offset,
    )


def _normalize_angle_deg(angle_deg: float) -> float:
    """Normalize an angle in degrees to ``(-180.0, 180.0]``."""
    wrapped = (angle_deg + 180.0) % 360.0 - 180.0
    if wrapped <= -180.0:
        wrapped += 360.0
    return wrapped


def place_glyphs_on_arc(
    glyph_widths: Sequence[float],
    radius: float,
    start_angle_deg: float = 90.0,
    direction: str = "cw",
    align: str = "center",
    tracking: float = 0.0,
) -> list[GlyphPlacement]:
    """Compute ``(x, y, angle_deg)`` for each glyph along a circle of ``radius``.

    ``direction="cw"`` advances clockwise (``-d_theta``) so top-of-circle text
    (``start_angle_deg=90``) reads left-to-right. ``direction="ccw"`` advances
    counter-clockwise (``+d_theta``) for bottom-of-circle text.
    """
    if not math.isfinite(radius) or radius <= 0.0:
        raise ValueError(f"radius must be finite and > 0, got {radius}")
    if direction not in ARC_DIRECTIONS:
        raise ValueError(f"direction must be one of {ARC_DIRECTIONS}, got '{direction}'")
    if align not in TEXT_ALIGNMENTS:
        raise ValueError(f"align must be one of {TEXT_ALIGNMENTS}, got '{align}'")

    widths = [float(w) for w in glyph_widths]
    if not widths:
        return []

    total_len = sum(widths) + tracking * max(0, len(widths) - 1)
    total_ang_deg = math.degrees(total_len / radius)

    sign = -1.0 if direction == "cw" else 1.0
    if align == "center":
        theta_cursor = start_angle_deg - sign * (total_ang_deg / 2.0)
    elif align == "right":
        theta_cursor = start_angle_deg - sign * total_ang_deg
    else:
        theta_cursor = start_angle_deg

    placements: list[GlyphPlacement] = []
    for idx, w in enumerate(widths):
        glyph_ang = math.degrees(w / radius)
        mid_theta = theta_cursor + sign * (glyph_ang / 2.0)
        rad = math.radians(mid_theta)
        x = radius * math.cos(rad)
        y = radius * math.sin(rad)
        tangent_deg = (
            _normalize_angle_deg(mid_theta - 90.0)
            if direction == "cw"
            else _normalize_angle_deg(mid_theta + 90.0)
        )
        placements.append(GlyphPlacement(x=x, y=y, angle_deg=tangent_deg))
        theta_cursor += sign * glyph_ang
        if idx < len(widths) - 1:
            theta_cursor += sign * math.degrees(tracking / radius)

    return placements


def sample_polyline_at_distance(
    polyline: Sequence[tuple[float, float]],
    distance: float,
) -> tuple[float, float, float]:
    """Sample ``(x, y, tangent_angle_deg)`` along a 2D polyline at arc-length ``distance``.

    Distances before ``0`` or past the total polyline length are extrapolated
    cleanly along the first or last non-degenerate segment tangent.
    """
    if len(polyline) < 2:
        raise ValueError("polyline must contain at least 2 points")

    segments: list[tuple[tuple[float, float], tuple[float, float], float, float, float]] = []
    for i in range(len(polyline) - 1):
        p0 = (float(polyline[i][0]), float(polyline[i][1]))
        p1 = (float(polyline[i + 1][0]), float(polyline[i + 1][1]))
        dx = p1[0] - p0[0]
        dy = p1[1] - p0[1]
        seg_len = math.hypot(dx, dy)
        if seg_len > 1e-12:
            segments.append((p0, p1, seg_len, dx, dy))

    if not segments:
        raise ValueError("polyline has zero total length")

    if distance <= 0.0:
        p0, _p1, seg_len, dx, dy = segments[0]
        ux, uy = dx / seg_len, dy / seg_len
        angle_deg = _normalize_angle_deg(math.degrees(math.atan2(dy, dx)))
        return (p0[0] + ux * distance, p0[1] + uy * distance, angle_deg)

    accum = 0.0
    for p0, _p1, seg_len, dx, dy in segments:
        if distance <= accum + seg_len:
            t = (distance - accum) / seg_len
            x = p0[0] + dx * t
            y = p0[1] + dy * t
            angle_deg = _normalize_angle_deg(math.degrees(math.atan2(dy, dx)))
            return (x, y, angle_deg)
        accum += seg_len

    _p0, p1, seg_len, dx, dy = segments[-1]
    extra = distance - accum
    ux, uy = dx / seg_len, dy / seg_len
    angle_deg = _normalize_angle_deg(math.degrees(math.atan2(dy, dx)))
    return (p1[0] + ux * extra, p1[1] + uy * extra, angle_deg)


def place_glyphs_on_polyline(
    glyph_widths: Sequence[float],
    polyline: Sequence[tuple[float, float]],
    align: str = "left",
    start_offset: float = 0.0,
    tracking: float = 0.0,
    offset_distance: float = 0.0,
    flip_side: bool = False,
) -> list[GlyphPlacement]:
    """Place glyphs along an arbitrary 2D polyline with optional normal offset and flip."""
    if align not in TEXT_ALIGNMENTS:
        raise ValueError(f"align must be one of {TEXT_ALIGNMENTS}, got '{align}'")
    if len(polyline) < 2:
        raise ValueError("polyline must contain at least 2 points")

    widths = [float(w) for w in glyph_widths]
    if not widths:
        return []

    pts = list(reversed(polyline)) if flip_side else list(polyline)
    path_len = 0.0
    for i in range(len(pts) - 1):
        path_len += math.hypot(
            float(pts[i + 1][0]) - float(pts[i][0]),
            float(pts[i + 1][1]) - float(pts[i][1]),
        )

    text_len = sum(widths) + tracking * max(0, len(widths) - 1)
    if align == "center":
        s_cursor = (path_len - text_len) / 2.0 + start_offset
    elif align == "right":
        s_cursor = path_len - text_len + start_offset
    else:
        s_cursor = start_offset

    placements: list[GlyphPlacement] = []
    for idx, w in enumerate(widths):
        s_mid = s_cursor + w / 2.0
        x, y, angle_deg = sample_polyline_at_distance(pts, s_mid)
        if offset_distance != 0.0:
            rad = math.radians(angle_deg)
            nx = -math.sin(rad)
            ny = math.cos(rad)
            x += nx * offset_distance
            y += ny * offset_distance
        placements.append(GlyphPlacement(x=x, y=y, angle_deg=angle_deg))
        s_cursor += w
        if idx < len(widths) - 1:
            s_cursor += tracking

    return placements
