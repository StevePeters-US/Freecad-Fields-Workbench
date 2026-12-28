# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Pure-Python SVG shape library discovery, filtering, and target-size scaling.

Zero FreeCAD or Qt imports.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import random
import re
import sys
from typing import Sequence

from .... import RESOURCES_DIR
from .svg_parser import parse_svg_string

BUILTIN_LIBRARY_DIR: Path = Path(RESOURCES_DIR) / "library"

_NON_ALNUM_RE = re.compile(r"[^a-zA-Z0-9]+")


@dataclass(frozen=True)
class LibraryShape:
    """Metadata describing a single SVG shape in the built-in or user library."""

    shape_id: str
    name: str
    category: str
    path: Path
    source: str
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlacementVariation:
    """Optional per-placement random variation for stamp/scatter workflows."""

    enabled: bool = False
    scale_jitter_pct: float = 0.0
    angle_jitter_deg: float = 0.0
    random_flip_x: bool = False
    random_flip_y: bool = False


def apply_placement_variation(
    target_size: float,
    angle_deg: float,
    flip_x: bool = False,
    flip_y: bool = False,
    variation: PlacementVariation | None = None,
    rng: random.Random | None = None,
) -> tuple[float, float, bool, bool]:
    """Apply optional scale, rotation, and flip jitter to a shape placement."""
    if variation is None or not variation.enabled:
        return (float(target_size), float(angle_deg), bool(flip_x), bool(flip_y))

    rand = rng if rng is not None else random
    pct = max(0.0, min(90.0, float(variation.scale_jitter_pct))) / 100.0
    scale_factor = 1.0 + rand.uniform(-pct, pct)
    eff_size = max(1.0, float(target_size) * scale_factor)

    ang = max(0.0, min(180.0, float(variation.angle_jitter_deg)))
    eff_angle = float(angle_deg) + rand.uniform(-ang, ang)

    eff_flip_x = (
        (not flip_x) if (variation.random_flip_x and rand.random() < 0.5) else bool(flip_x)
    )
    eff_flip_y = (
        (not flip_y) if (variation.random_flip_y and rand.random() < 0.5) else bool(flip_y)
    )
    return (eff_size, eff_angle, eff_flip_x, eff_flip_y)


def default_user_library_dir(platform: str | None = None) -> Path:
    """Return the platform-appropriate user SVG shape library directory."""
    plat = (platform if platform is not None else sys.platform).lower()
    if plat == "win32":
        appdata = os.environ.get("APPDATA", "").strip()
        if appdata:
            base = Path(appdata)
        else:
            base = Path.home() / "AppData" / "Roaming"
        return base / "FreeCAD" / "FieldsWorkbench" / "library"
    if plat == "darwin":
        return Path.home() / "Library" / "Application Support" / "FreeCAD" / "FieldsWorkbench" / "library"
    return Path.home() / ".local" / "share" / "FreeCAD" / "FieldsWorkbench" / "library"


def sanitize_shape_filename(name: str) -> str:
    """Return a clean lowercase ASCII filename stem, or raise ``ValueError``."""
    cleaned = _NON_ALNUM_RE.sub("_", (name or "").strip()).lower().strip("_")
    if not cleaned:
        raise ValueError("Shape filename cannot be empty.")
    return cleaned


def _display_name_from_stem(stem: str) -> str:
    """Convert a filename stem like ``holly_leaf`` into ``Holly Leaf``."""
    spaced = stem.replace("_", " ").replace("-", " ").strip()
    return spaced.title() if spaced else stem


def _scan_root(root: Path, source: str) -> list[LibraryShape]:
    """Scan a single root directory recursively for ``.svg`` files."""
    if not root.is_dir():
        return []
    found: list[LibraryShape] = []
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix.lower() != ".svg":
            continue
        parent = path.parent
        category = "General" if parent == root else parent.name
        name = _display_name_from_stem(path.stem)
        shape_id = f"{source}:{category.lower()}/{path.stem.lower()}"
        tags = tuple(
            tok for tok in _NON_ALNUM_RE.split(f"{category} {path.stem}".lower()) if tok
        )
        found.append(
            LibraryShape(
                shape_id=shape_id,
                name=name,
                category=category,
                path=path,
                source=source,
                tags=tags,
            )
        )
    return found


def scan_library(
    builtin_dir: Path | None = None,
    user_dir: Path | None = None,
    extra_dirs: Sequence[Path] = (),
) -> list[LibraryShape]:
    """Discover SVG shapes across built-in, user, and optional extra directories."""
    shapes: list[LibraryShape] = []
    if builtin_dir is not None:
        shapes.extend(_scan_root(Path(builtin_dir), "builtin"))
    if user_dir is not None:
        shapes.extend(_scan_root(Path(user_dir), "user"))
    for extra in extra_dirs:
        shapes.extend(_scan_root(Path(extra), "user"))
    shapes.sort(key=lambda s: (s.category.lower(), s.name.lower(), s.source))
    return shapes


def list_categories(shapes: Sequence[LibraryShape]) -> list[str]:
    """Return ``['All']`` followed by sorted unique category names."""
    cats = sorted({s.category for s in shapes}, key=str.lower)
    return ["All", *cats]


def filter_shapes(
    shapes: Sequence[LibraryShape],
    category: str = "All",
    query: str = "",
) -> list[LibraryShape]:
    """Filter ``shapes`` by category and case-insensitive substring query."""
    cat_filter = (category or "").strip()
    use_cat = bool(cat_filter) and cat_filter.lower() != "all"
    q = (query or "").strip().lower()

    result: list[LibraryShape] = []
    for shape in shapes:
        if use_cat and shape.category.lower() != cat_filter.lower():
            continue
        if q:
            haystack = " ".join((shape.name, shape.category, " ".join(shape.tags))).lower()
            if q not in haystack:
                continue
        result.append(shape)
    return result


def compute_scale_for_target_size(svg_xml: str, target_size_mm: float) -> float:
    """Compute a uniform scale factor so the SVG's max dimension equals ``target_size_mm``."""
    target = float(target_size_mm)
    if target <= 0.0:
        raise ValueError(f"target_size_mm must be positive, got {target_size_mm!r}.")

    svg_doc = parse_svg_string(svg_xml)
    min_x = float("inf")
    min_y = float("inf")
    max_x = float("-inf")
    max_y = float("-inf")
    has_points = False

    for layer in svg_doc.layers:
        for polyline in layer.polylines:
            for x, y in polyline.points:
                has_points = True
                if x < min_x:
                    min_x = x
                if y < min_y:
                    min_y = y
                if x > max_x:
                    max_x = x
                if y > max_y:
                    max_y = y

    if not has_points:
        raise ValueError("SVG contains no geometry.")

    width = max_x - min_x
    height = max_y - min_y
    extent = max(width, height)
    if extent <= 0.0:
        raise ValueError("SVG geometry has zero extent.")

    return target / extent


_STEM_ORIGIN_TOKENS: tuple[str, ...] = ("leaf", "sprig", "branch", "vine", "stem")


def compute_shape_origin(
    xs: Sequence[float],
    ys: Sequence[float],
    *,
    category: str = "",
    name: str = "",
) -> tuple[float, float]:
    """Return the placement origin (pivot) for a shape in Y-up coordinates.

    Botanical shapes and leaves/sprigs/branches/vines/stems pivot at their
    bottom-center ``(cx, min_y)`` (the stem base); all other shapes pivot at
    their bounding-box center ``(cx, cy)``.
    """
    if not xs or not ys:
        return (0.0, 0.0)
    cx = (min(xs) + max(xs)) * 0.5
    min_y = min(ys)
    cy = (min_y + max(ys)) * 0.5
    if is_stem_origin_shape(category, name):
        return (cx, min_y)
    return (cx, cy)


def is_stem_origin_shape(category: str = "", name: str = "") -> bool:
    """True for botanical shapes and leaves/sprigs/branches/vines/stems (pivot at the stem)."""
    name_lower = (name or "").lower()
    return (category or "").strip().lower() == "botanical" or any(
        tok in name_lower for tok in _STEM_ORIGIN_TOKENS
    )
