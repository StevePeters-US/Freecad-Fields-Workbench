# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Pure-Python SVG parser converting SVG XML into 2D Z=0 polylines.

Zero FreeCAD or Qt imports. Coordinates are converted to millimetres with
FreeCAD's Y-up convention (``y_fc = height_mm - y_svg_mm``).
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import re
import xml.etree.ElementTree as ET

INKSCAPE_NS = "http://www.inkscape.org/namespaces/inkscape"
_INKSCAPE_GROUPMODE = f"{{{INKSCAPE_NS}}}groupmode"
_INKSCAPE_LABEL = f"{{{INKSCAPE_NS}}}label"

_SKIP_TAGS = frozenset(
    {
        "defs",
        "clipPath",
        "mask",
        "symbol",
        "style",
        "title",
        "desc",
        "metadata",
        "namedview",
    }
)

Matrix2D = tuple[float, float, float, float, float, float]
IDENTITY: Matrix2D = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

MAX_SVG_BYTES = 20 * 1024 * 1024
MAX_CURVE_SEGMENTS = 1024

_LENGTH_RE = re.compile(
    r"^\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*([a-zA-Z%]*)\s*$"
)
_NUMBER_RE = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_TRANSFORM_RE = re.compile(r"([a-zA-Z]+)\s*\(([^)]*)\)")
_PATH_TOKEN_RE = re.compile(
    r"([MmZzLlHhVvCcSsQqTtAa])|([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)"
)
_PATH_CMD_CHARS = "MmZzLlHhVvCcSsQqTtAa"
_PATH_NUM_RE = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_PATH_SEP_RE = re.compile(r"[\s,]*")
_ARC_ARGS = 7
_ARC_FLAG_SLOTS = (3, 4)


def _tokenize_path(d: str) -> list[str]:
    """Split SVG path data into command letters and numbers.

    The two arc flags in each ``A``/``a`` argument group are single ``0``/``1``
    characters that may be written without separators (``a1 1 0 0110 1``), so they
    are read one character at a time. Parsing stops at the first invalid character,
    as SVG renderers do.
    """
    tokens: list[str] = []
    pos, n = 0, len(d)
    cmd, arg_idx = "", 0
    while pos < n:
        pos = _PATH_SEP_RE.match(d, pos).end()
        if pos >= n:
            break
        ch = d[pos]
        if ch in _PATH_CMD_CHARS:
            tokens.append(ch)
            cmd, arg_idx = ch, 0
            pos += 1
            continue
        if cmd in ("A", "a") and arg_idx % _ARC_ARGS in _ARC_FLAG_SLOTS and ch in "01":
            tokens.append(ch)
            pos += 1
            arg_idx += 1
            continue
        m = _PATH_NUM_RE.match(d, pos)
        if m is None:
            break
        tokens.append(m.group(0))
        pos = m.end()
        arg_idx += 1
    return tokens


@dataclass(frozen=True)
class SvgPolyline:
    """A 2D polyline in millimetres on the XY plane (Z=0)."""

    points: tuple[tuple[float, float], ...]
    closed: bool = False


@dataclass(frozen=True)
class SvgLayerData:
    """A named layer containing ordered 2D polylines."""

    name: str
    polylines: tuple[SvgPolyline, ...]


@dataclass(frozen=True)
class SvgDocument:
    """Parsed SVG document with physical dimensions in mm and grouped layers."""

    width_mm: float
    height_mm: float
    layers: tuple[SvgLayerData, ...]


def mat_mul(m1: Matrix2D, m2: Matrix2D) -> Matrix2D:
    """Return the affine matrix product ``m1 @ m2``."""
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def mat_apply(m: Matrix2D, x: float, y: float) -> tuple[float, float]:
    """Apply 2D affine matrix ``m`` to point ``(x, y)``."""
    a, b, c, d, e, f = m
    return (a * x + c * y + e, b * x + d * y + f)


def parse_transform(attr: str) -> Matrix2D:
    """Parse an SVG ``transform`` attribute string into a 2D affine matrix."""
    if not attr or not attr.strip():
        return IDENTITY
    result = IDENTITY
    for match in _TRANSFORM_RE.finditer(attr):
        op = match.group(1)
        nums = [float(tok) for tok in _NUMBER_RE.findall(match.group(2))]
        if op == "matrix" and len(nums) == 6:
            m: Matrix2D = (nums[0], nums[1], nums[2], nums[3], nums[4], nums[5])
        elif op == "translate" and len(nums) >= 1:
            tx = nums[0]
            ty = nums[1] if len(nums) >= 2 else 0.0
            m = (1.0, 0.0, 0.0, 1.0, tx, ty)
        elif op == "scale" and len(nums) >= 1:
            sx = nums[0]
            sy = nums[1] if len(nums) >= 2 else sx
            m = (sx, 0.0, 0.0, sy, 0.0, 0.0)
        elif op == "rotate" and len(nums) >= 1:
            rad = math.radians(nums[0])
            cos_a = math.cos(rad)
            sin_a = math.sin(rad)
            rot: Matrix2D = (cos_a, sin_a, -sin_a, cos_a, 0.0, 0.0)
            if len(nums) >= 3:
                cx, cy = nums[1], nums[2]
                m = mat_mul(
                    (1.0, 0.0, 0.0, 1.0, cx, cy),
                    mat_mul(rot, (1.0, 0.0, 0.0, 1.0, -cx, -cy)),
                )
            else:
                m = rot
        elif op == "skewX" and len(nums) >= 1:
            m = (1.0, 0.0, math.tan(math.radians(nums[0])), 1.0, 0.0, 0.0)
        elif op == "skewY" and len(nums) >= 1:
            m = (1.0, math.tan(math.radians(nums[0])), 0.0, 1.0, 0.0, 0.0)
        else:
            continue
        result = mat_mul(result, m)
    return result


def _parse_length_mm(raw: str, dpi: float = 96.0) -> float:
    """Convert an SVG length string (mm, cm, in, pt, pc, px, or unitless) to mm."""
    m = _LENGTH_RE.match(raw)
    if not m:
        raise ValueError(f"Invalid SVG length: {raw!r}")
    val = float(m.group(1))
    unit = m.group(2).lower()
    if unit == "mm":
        return val
    if unit == "cm":
        return val * 10.0
    if unit == "in":
        return val * 25.4
    if unit == "pt":
        return val * (25.4 / 72.0)
    if unit == "pc":
        return val * (25.4 / 6.0)
    if unit in ("", "px"):
        return val * (25.4 / dpi)
    raise ValueError(f"Unsupported SVG length unit: {unit!r}")


def _local_tag(tag: str) -> str:
    """Strip XML namespace prefix from an ElementTree tag."""
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _attr_float(elem: ET.Element, name: str, default: float = 0.0) -> float:
    """Parse a float attribute from an SVG element, falling back to ``default``."""
    raw = elem.attrib.get(name)
    if raw is None or not raw.strip():
        return default
    m = _NUMBER_RE.search(raw)
    return float(m.group(0)) if m else default


def _transform_points(
    pts: list[tuple[float, float]], matrix: Matrix2D
) -> tuple[tuple[float, float], ...]:
    return tuple(mat_apply(matrix, x, y) for x, y in pts)


def _rect_to_polylines(
    elem: ET.Element, matrix: Matrix2D, curve_segments: int
) -> list[SvgPolyline]:
    x = _attr_float(elem, "x", 0.0)
    y = _attr_float(elem, "y", 0.0)
    w = _attr_float(elem, "width", 0.0)
    h = _attr_float(elem, "height", 0.0)
    if w <= 0.0 or h <= 0.0:
        return []

    raw_rx = elem.attrib.get("rx")
    raw_ry = elem.attrib.get("ry")
    rx = _attr_float(elem, "rx", 0.0) if raw_rx is not None else None
    ry = _attr_float(elem, "ry", 0.0) if raw_ry is not None else None
    if rx is None and ry is None:
        rx, ry = 0.0, 0.0
    elif rx is None:
        rx = ry or 0.0
    elif ry is None:
        ry = rx

    rx = min(max(rx, 0.0), w * 0.5)
    ry = min(max(ry, 0.0), h * 0.5)

    if rx <= 0.0 or ry <= 0.0:
        pts = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    else:
        segs = max(2, curve_segments)
        pts = []
        corners = [
            (x + w - rx, y + ry, -math.pi / 2.0, 0.0),
            (x + w - rx, y + h - ry, 0.0, math.pi / 2.0),
            (x + rx, y + h - ry, math.pi / 2.0, math.pi),
            (x + rx, y + ry, math.pi, 1.5 * math.pi),
        ]
        for cx, cy, start_a, end_a in corners:
            for i in range(segs + 1):
                t = i / segs
                ang = start_a + (end_a - start_a) * t
                pts.append((cx + rx * math.cos(ang), cy + ry * math.sin(ang)))
    return [SvgPolyline(points=_transform_points(pts, matrix), closed=True)]


def _ellipse_to_polylines(
    cx: float, cy: float, rx: float, ry: float, matrix: Matrix2D, curve_segments: int
) -> list[SvgPolyline]:
    if rx <= 0.0 or ry <= 0.0:
        return []
    n = max(8, curve_segments * 4)
    pts = [
        (
            cx + rx * math.cos(2.0 * math.pi * i / n),
            cy + ry * math.sin(2.0 * math.pi * i / n),
        )
        for i in range(n)
    ]
    return [SvgPolyline(points=_transform_points(pts, matrix), closed=True)]


def _line_to_polylines(elem: ET.Element, matrix: Matrix2D) -> list[SvgPolyline]:
    x1 = _attr_float(elem, "x1", 0.0)
    y1 = _attr_float(elem, "y1", 0.0)
    x2 = _attr_float(elem, "x2", 0.0)
    y2 = _attr_float(elem, "y2", 0.0)
    return [SvgPolyline(points=_transform_points([(x1, y1), (x2, y2)], matrix), closed=False)]


def _poly_to_polylines(
    elem: ET.Element, matrix: Matrix2D, closed: bool
) -> list[SvgPolyline]:
    raw = elem.attrib.get("points", "")
    nums = [float(tok) for tok in _NUMBER_RE.findall(raw)]
    pts = [(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]
    if len(pts) < 2:
        return []
    return [SvgPolyline(points=_transform_points(pts, matrix), closed=closed)]


def _sample_cubic(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    segments: int,
) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in range(1, segments + 1):
        t = i / segments
        mt = 1.0 - t
        x = (
            mt**3 * p0[0]
            + 3.0 * mt**2 * t * p1[0]
            + 3.0 * mt * t**2 * p2[0]
            + t**3 * p3[0]
        )
        y = (
            mt**3 * p0[1]
            + 3.0 * mt**2 * t * p1[1]
            + 3.0 * mt * t**2 * p2[1]
            + t**3 * p3[1]
        )
        pts.append((x, y))
    return pts


def _sample_quadratic(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    segments: int,
) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in range(1, segments + 1):
        t = i / segments
        mt = 1.0 - t
        x = mt**2 * p0[0] + 2.0 * mt * t * p1[0] + t**2 * p2[0]
        y = mt**2 * p0[1] + 2.0 * mt * t * p1[1] + t**2 * p2[1]
        pts.append((x, y))
    return pts


def _sample_arc(
    p0: tuple[float, float],
    rx: float,
    ry: float,
    x_rot_deg: float,
    large_arc: int,
    sweep: int,
    p1: tuple[float, float],
    segments: int,
) -> list[tuple[float, float]]:
    """Tessellate an SVG elliptical arc using W3C F.6.5/F.6.6 center conversion."""
    x1, y1 = p0
    x2, y2 = p1
    if (x1, y1) == (x2, y2):
        return []
    rx = abs(rx)
    ry = abs(ry)
    if rx == 0.0 or ry == 0.0:
        return [p1]

    phi = math.radians(x_rot_deg)
    cos_phi = math.cos(phi)
    sin_phi = math.sin(phi)

    dx2 = (x1 - x2) * 0.5
    dy2 = (y1 - y2) * 0.5
    x1p = cos_phi * dx2 + sin_phi * dy2
    y1p = -sin_phi * dx2 + cos_phi * dy2

    lam = (x1p * x1p) / (rx * rx) + (y1p * y1p) / (ry * ry)
    if lam > 1.0:
        s = math.sqrt(lam)
        rx *= s
        ry *= s

    rx2 = rx * rx
    ry2 = ry * ry
    x1p2 = x1p * x1p
    y1p2 = y1p * y1p

    denom = rx2 * y1p2 + ry2 * x1p2
    if denom == 0.0:
        return [p1]

    num = max(0.0, rx2 * ry2 - rx2 * y1p2 - ry2 * x1p2)
    factor = math.sqrt(num / denom)
    if bool(large_arc) == bool(sweep):
        factor = -factor

    cxp = factor * (rx * y1p / ry)
    cyp = factor * (-ry * x1p / rx)

    cx = cos_phi * cxp - sin_phi * cyp + (x1 + x2) * 0.5
    cy = sin_phi * cxp + cos_phi * cyp + (y1 + y2) * 0.5

    def _vec_angle(ux: float, uy: float, vx: float, vy: float) -> float:
        dot = ux * vx + uy * vy
        mag = math.hypot(ux, uy) * math.hypot(vx, vy)
        if mag == 0.0:
            return 0.0
        cos_v = max(-1.0, min(1.0, dot / mag))
        ang = math.acos(cos_v)
        return -ang if (ux * vy - uy * vx) < 0.0 else ang

    ux = (x1p - cxp) / rx
    uy = (y1p - cyp) / ry
    vx = (-x1p - cxp) / rx
    vy = (-y1p - cyp) / ry

    theta1 = _vec_angle(1.0, 0.0, ux, uy)
    dtheta = _vec_angle(ux, uy, vx, vy)
    if not sweep and dtheta > 0.0:
        dtheta -= 2.0 * math.pi
    elif sweep and dtheta < 0.0:
        dtheta += 2.0 * math.pi

    n = max(2, int(math.ceil(segments * abs(dtheta) / (math.pi * 0.5))))
    pts: list[tuple[float, float]] = []
    for i in range(1, n + 1):
        ang = theta1 + dtheta * (i / n)
        cos_a = math.cos(ang)
        sin_a = math.sin(ang)
        x = cos_phi * rx * cos_a - sin_phi * ry * sin_a + cx
        y = sin_phi * rx * cos_a + cos_phi * ry * sin_a + cy
        pts.append((x, y))
    return pts


def _path_to_polylines(
    d: str, matrix: Matrix2D, curve_segments: int
) -> list[SvgPolyline]:
    tokens = _tokenize_path(d)

    polylines: list[SvgPolyline] = []
    current_pts: list[tuple[float, float]] = []
    cur = (0.0, 0.0)
    start = (0.0, 0.0)
    last_cubic_ctrl: tuple[float, float] | None = None
    last_quad_ctrl: tuple[float, float] | None = None
    cmd = ""
    idx = 0

    def _flush(closed: bool) -> None:
        nonlocal current_pts
        if len(current_pts) >= 2:
            polylines.append(
                SvgPolyline(points=_transform_points(current_pts, matrix), closed=closed)
            )
        current_pts = []

    def _has_num() -> bool:
        return idx < len(tokens) and not tokens[idx].isalpha()

    def _next_num() -> float:
        nonlocal idx
        if idx >= len(tokens) or tokens[idx].isalpha():
            raise ValueError(f"Truncated SVG path data near token {idx}: {d[:60]!r}")
        val = float(tokens[idx])
        idx += 1
        return val

    while idx < len(tokens):
        if tokens[idx].isalpha():
            cmd = tokens[idx]
            idx += 1
        elif not cmd:
            break

        if cmd in ("M", "m"):
            _flush(closed=False)
            x = _next_num()
            y = _next_num()
            if cmd == "m":
                x += cur[0]
                y += cur[1]
            cur = (x, y)
            start = cur
            current_pts = [cur]
            last_cubic_ctrl = None
            last_quad_ctrl = None
            # Subsequent coordinate pairs after M/m are implicit L/l.
            cmd = "L" if cmd == "M" else "l"
        elif cmd in ("L", "l"):
            while _has_num():
                x = _next_num()
                y = _next_num()
                if cmd == "l":
                    x += cur[0]
                    y += cur[1]
                cur = (x, y)
                current_pts.append(cur)
                last_cubic_ctrl = None
                last_quad_ctrl = None
        elif cmd in ("H", "h"):
            while _has_num():
                x = _next_num()
                if cmd == "h":
                    x += cur[0]
                cur = (x, cur[1])
                current_pts.append(cur)
                last_cubic_ctrl = None
                last_quad_ctrl = None
        elif cmd in ("V", "v"):
            while _has_num():
                y = _next_num()
                if cmd == "v":
                    y += cur[1]
                cur = (cur[0], y)
                current_pts.append(cur)
                last_cubic_ctrl = None
                last_quad_ctrl = None
        elif cmd in ("C", "c"):
            while _has_num():
                x1, y1 = _next_num(), _next_num()
                x2, y2 = _next_num(), _next_num()
                x, y = _next_num(), _next_num()
                if cmd == "c":
                    x1 += cur[0]
                    y1 += cur[1]
                    x2 += cur[0]
                    y2 += cur[1]
                    x += cur[0]
                    y += cur[1]
                current_pts.extend(
                    _sample_cubic(cur, (x1, y1), (x2, y2), (x, y), curve_segments)
                )
                last_cubic_ctrl = (x2, y2)
                last_quad_ctrl = None
                cur = (x, y)
        elif cmd in ("S", "s"):
            while _has_num():
                x2, y2 = _next_num(), _next_num()
                x, y = _next_num(), _next_num()
                if cmd == "s":
                    x2 += cur[0]
                    y2 += cur[1]
                    x += cur[0]
                    y += cur[1]
                if last_cubic_ctrl is not None:
                    x1 = 2.0 * cur[0] - last_cubic_ctrl[0]
                    y1 = 2.0 * cur[1] - last_cubic_ctrl[1]
                else:
                    x1, y1 = cur
                current_pts.extend(
                    _sample_cubic(cur, (x1, y1), (x2, y2), (x, y), curve_segments)
                )
                last_cubic_ctrl = (x2, y2)
                last_quad_ctrl = None
                cur = (x, y)
        elif cmd in ("Q", "q"):
            while _has_num():
                x1, y1 = _next_num(), _next_num()
                x, y = _next_num(), _next_num()
                if cmd == "q":
                    x1 += cur[0]
                    y1 += cur[1]
                    x += cur[0]
                    y += cur[1]
                current_pts.extend(
                    _sample_quadratic(cur, (x1, y1), (x, y), curve_segments)
                )
                last_quad_ctrl = (x1, y1)
                last_cubic_ctrl = None
                cur = (x, y)
        elif cmd in ("T", "t"):
            while _has_num():
                x, y = _next_num(), _next_num()
                if cmd == "t":
                    x += cur[0]
                    y += cur[1]
                if last_quad_ctrl is not None:
                    x1 = 2.0 * cur[0] - last_quad_ctrl[0]
                    y1 = 2.0 * cur[1] - last_quad_ctrl[1]
                else:
                    x1, y1 = cur
                current_pts.extend(
                    _sample_quadratic(cur, (x1, y1), (x, y), curve_segments)
                )
                last_quad_ctrl = (x1, y1)
                last_cubic_ctrl = None
                cur = (x, y)
        elif cmd in ("A", "a"):
            while _has_num():
                rx = _next_num()
                ry = _next_num()
                x_rot = _next_num()
                large_arc = int(_next_num())
                sweep = int(_next_num())
                x = _next_num()
                y = _next_num()
                if cmd == "a":
                    x += cur[0]
                    y += cur[1]
                current_pts.extend(
                    _sample_arc(cur, rx, ry, x_rot, large_arc, sweep, (x, y), curve_segments)
                )
                cur = (x, y)
                last_cubic_ctrl = None
                last_quad_ctrl = None
        elif cmd in ("Z", "z"):
            _flush(closed=True)
            cur = start
            current_pts = [start]
            last_cubic_ctrl = None
            last_quad_ctrl = None
            cmd = ""
        else:
            break

    _flush(closed=False)
    return polylines


def _compute_root_transform(
    root: ET.Element, dpi: float
) -> tuple[float, float, Matrix2D]:
    """Compute ``(width_mm, height_mm, root_matrix)`` including Y-flip."""
    raw_w = root.attrib.get("width")
    raw_h = root.attrib.get("height")
    raw_vb = root.attrib.get("viewBox")

    vb: tuple[float, float, float, float] | None = None
    if raw_vb:
        nums = [float(tok) for tok in _NUMBER_RE.findall(raw_vb)]
        if len(nums) == 4 and nums[2] > 0.0 and nums[3] > 0.0:
            vb = (nums[0], nums[1], nums[2], nums[3])

    px_to_mm = 25.4 / dpi
    if raw_w and not raw_w.strip().endswith("%"):
        width_mm = _parse_length_mm(raw_w, dpi)
    elif vb is not None:
        width_mm = vb[2] * px_to_mm
    else:
        width_mm = 0.0

    if raw_h and not raw_h.strip().endswith("%"):
        height_mm = _parse_length_mm(raw_h, dpi)
    elif vb is not None:
        height_mm = vb[3] * px_to_mm
    else:
        height_mm = 0.0

    if vb is not None:
        min_x, min_y, vb_w, vb_h = vb
        sx = width_mm / vb_w if width_mm > 0.0 else px_to_mm
        sy = height_mm / vb_h if height_mm > 0.0 else px_to_mm
        to_mm: Matrix2D = (sx, 0.0, 0.0, sy, -min_x * sx, -min_y * sy)
    else:
        to_mm = (px_to_mm, 0.0, 0.0, px_to_mm, 0.0, 0.0)

    # Flip SVG Y-down into FreeCAD Y-up: (x_mm, height_mm - y_mm)
    y_flip: Matrix2D = (1.0, 0.0, 0.0, -1.0, 0.0, height_mm)
    return width_mm, height_mm, mat_mul(y_flip, to_mm)


def parse_svg_string(
    svg_text: str, *, dpi: float = 96.0, curve_segments: int = 16
) -> SvgDocument:
    """Parse an SVG XML string into an :class:`SvgDocument`."""
    if not isinstance(svg_text, str) or not svg_text.strip():
        raise ValueError("SVG content must be a non-empty string.")
    if dpi <= 0.0:
        raise ValueError(f"dpi must be positive, got {dpi}.")
    if len(svg_text) > MAX_SVG_BYTES:
        raise ValueError(f"SVG content is too large ({len(svg_text)} characters; limit {MAX_SVG_BYTES}).")
    if curve_segments < 1:
        raise ValueError(f"curve_segments must be >= 1, got {curve_segments}.")
    if curve_segments > MAX_CURVE_SEGMENTS:
        raise ValueError(f"curve_segments must be <= {MAX_CURVE_SEGMENTS}, got {curve_segments}.")

    if "<!ENTITY" in svg_text:
        raise ValueError("SVG files with entity declarations are not supported.")

    try:
        root = ET.fromstring(svg_text)
    except ET.ParseError as exc:
        raise ValueError(f"Malformed SVG XML: {exc}") from exc

    if _local_tag(root.tag) != "svg":
        raise ValueError(f"Expected <svg> root element, got <{_local_tag(root.tag)}>.")

    width_mm, height_mm, root_matrix = _compute_root_transform(root, dpi)

    layer_order: list[str] = []
    layer_buckets: dict[str, list[SvgPolyline]] = {}
    unnamed_layer_count = 0

    def _add_polylines(layer_name: str, polys: list[SvgPolyline]) -> None:
        if not polys:
            return
        if layer_name not in layer_buckets:
            layer_order.append(layer_name)
            layer_buckets[layer_name] = []
        layer_buckets[layer_name].extend(polys)

    def _walk(
        elem: ET.Element,
        parent_matrix: Matrix2D,
        current_layer: str,
        depth: int,
    ) -> None:
        nonlocal unnamed_layer_count
        tag = _local_tag(elem.tag)
        if tag in _SKIP_TAGS:
            return

        local_mat = parse_transform(elem.attrib.get("transform", ""))
        mat = mat_mul(parent_matrix, local_mat)

        if tag == "g":
            layer_name = current_layer
            is_inkscape_layer = elem.attrib.get(_INKSCAPE_GROUPMODE) == "layer"
            if is_inkscape_layer:
                label = elem.attrib.get(_INKSCAPE_LABEL) or elem.attrib.get("id")
                if not label:
                    unnamed_layer_count += 1
                    label = f"Layer {unnamed_layer_count}"
                layer_name = label
            elif depth == 1:
                label = elem.attrib.get(_INKSCAPE_LABEL) or elem.attrib.get("id")
                if label:
                    layer_name = label
            for child in elem:
                _walk(child, mat, layer_name, depth + 1)
            return

        if tag == "rect":
            _add_polylines(current_layer, _rect_to_polylines(elem, mat, curve_segments))
        elif tag == "circle":
            cx = _attr_float(elem, "cx", 0.0)
            cy = _attr_float(elem, "cy", 0.0)
            r = _attr_float(elem, "r", 0.0)
            _add_polylines(
                current_layer,
                _ellipse_to_polylines(cx, cy, r, r, mat, curve_segments),
            )
        elif tag == "ellipse":
            cx = _attr_float(elem, "cx", 0.0)
            cy = _attr_float(elem, "cy", 0.0)
            rx = _attr_float(elem, "rx", 0.0)
            ry = _attr_float(elem, "ry", 0.0)
            _add_polylines(
                current_layer,
                _ellipse_to_polylines(cx, cy, rx, ry, mat, curve_segments),
            )
        elif tag == "line":
            _add_polylines(current_layer, _line_to_polylines(elem, mat))
        elif tag == "polyline":
            _add_polylines(current_layer, _poly_to_polylines(elem, mat, closed=False))
        elif tag == "polygon":
            _add_polylines(current_layer, _poly_to_polylines(elem, mat, closed=True))
        elif tag == "path":
            d = elem.attrib.get("d", "")
            if d:
                _add_polylines(
                    current_layer, _path_to_polylines(d, mat, curve_segments)
                )
        else:
            for child in elem:
                _walk(child, mat, current_layer, depth + 1)

    for child in root:
        _walk(child, root_matrix, "Default", 1)

    layers = tuple(
        SvgLayerData(name=name, polylines=tuple(layer_buckets[name]))
        for name in layer_order
        if layer_buckets[name]
    )
    return SvgDocument(width_mm=width_mm, height_mm=height_mm, layers=layers)


def check_svg_size(path: str | Path) -> None:
    """Raise ``ValueError`` when the file at ``path`` exceeds ``MAX_SVG_BYTES``."""
    size = Path(path).stat().st_size
    if size > MAX_SVG_BYTES:
        raise ValueError(f"SVG file is too large ({size} bytes; limit {MAX_SVG_BYTES}): {path}")


def parse_svg_file(
    path: str | Path, *, dpi: float = 96.0, curve_segments: int = 16
) -> SvgDocument:
    """Read an SVG file from ``path`` and parse it into an :class:`SvgDocument`."""
    check_svg_size(path)
    svg_text = Path(path).read_text(encoding="utf-8-sig")
    return parse_svg_string(svg_text, dpi=dpi, curve_segments=curve_segments)
