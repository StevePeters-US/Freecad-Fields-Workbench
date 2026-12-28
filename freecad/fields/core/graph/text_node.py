# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Parametric 2D Text node (TTF/OTF and Hershey single-line, straight and arc)."""

from __future__ import annotations

import dataclasses
import math
from pathlib import Path
from typing import Any

from .. import fld_logger
from ..document_paths import may_open
from ..sdf.sdf2d.hershey_fonts import (
    layout_hershey_glyph_boxes,
    layout_hershey_text,
)
from ..sdf.sdf2d.text_math import (
    place_glyphs_on_arc,
    place_glyphs_on_polyline,
    validate_text_params,
)
from .design_node import QT_TRANSLATE_NOOP
from .design_node import (
    DesignGraphContext,
    DesignGraphError,
    DesignNode,
    SocketDef,
    SocketType,
    register_design_node,
)
from .primitive_nodes import _require_freecad_part


#: Font files tried, in order, for outline text that names none.
_COMMON_FONTS = ("arial.ttf", "Arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf",
                 "NotoSans-Regular.ttf", "Helvetica.ttc")


def default_font_path() -> str:
    """A common sans-serif font file of this computer, or "" when none is found."""
    from PySide import QtCore
    folders = QtCore.QStandardPaths.standardLocations(QtCore.QStandardPaths.FontsLocation)
    folders = [Path(f) for f in folders or ()]
    for name in _COMMON_FONTS:
        for folder in folders:
            if (folder / name).is_file():
                return str(folder / name)
        for folder in folders:                      # Linux keeps them in a folder per family
            hit = next(folder.glob(f"*/*/{name}"), None) or next(folder.glob(f"*/{name}"), None)
            if hit is not None:
                return str(hit)
    return ""


def _rotate_translate_pt(
    x: float,
    y: float,
    angle_deg: float,
    tx: float,
    ty: float,
) -> tuple[float, float]:
    rad = math.radians(angle_deg)
    ca = math.cos(rad)
    sa = math.sin(rad)
    return (x * ca - y * sa + tx, x * sa + y * ca + ty)


def _mirror_about_centre_x(fc: Any, shape: Any) -> Any:
    """Return ``shape`` mirrored left-to-right about the centre of its own bounding box.

    ``Part.Shape.mirror`` returns a new shape and leaves the original unchanged, so the
    caller must use the return value. The bounding box keeps its X range, so the mirrored
    text stays where it was placed.
    """
    bb = shape.BoundBox
    centre_x = 0.5 * (bb.XMin + bb.XMax)
    return shape.mirror(fc.Vector(centre_x, 0.0, 0.0), fc.Vector(1.0, 0.0, 0.0))


def _wire_area(wire: Any) -> float:
    try:
        face = wire
        if hasattr(wire, "BoundBox"):
            bb = wire.BoundBox
            return float(bb.XLength * bb.YLength)
        return float(getattr(face, "Area", 0.0))
    except Exception as exc:
        fld_logger.debug(f"[Text2DNode] Failed to compute wire area: {exc}")
        return 0.0


def _apply_ttf_outline_offset(wires: list[Any], outline_offset: float) -> list[Any]:
    """Offset TTF glyph wires by ``outline_offset`` mm when non-zero, falling back safely."""
    if abs(outline_offset) <= 1e-9:
        return wires
    out: list[Any] = []
    for wire in wires:
        if not hasattr(wire, "makeOffset2D"):
            fld_logger.debug(
                "[Text2DNode] Wire has no makeOffset2D method; keeping original wire"
            )
            out.append(wire)
            continue
        try:
            offset_shape = wire.makeOffset2D(outline_offset)
        except Exception as exc:
            fld_logger.warn(
                f"[Text2DNode] makeOffset2D({outline_offset}) failed, keeping original wire: {exc}"
            )
            out.append(wire)
            continue
        if offset_shape is None or (hasattr(offset_shape, "isNull") and offset_shape.isNull()):
            fld_logger.warn(
                f"[Text2DNode] makeOffset2D({outline_offset}) returned null shape; keeping original wire"
            )
            out.append(wire)
            continue
        sub_wires = list(getattr(offset_shape, "Wires", None) or [])
        if sub_wires:
            out.extend(sub_wires)
        else:
            out.append(offset_shape)
    return out


def _build_ttf_glyph_faces(part: Any, glyph_wires: list[Any]) -> list[Any]:
    """Build planar faces from a single glyph's wire list, handling inner holes."""
    if not glyph_wires:
        return []
    if len(glyph_wires) == 1:
        try:
            return [part.Face(glyph_wires[0])]
        except Exception as exc:
            fld_logger.debug(f"[Text2DNode] Single-wire Face failed, keeping wire: {exc}")
            return [glyph_wires[0]]

    # Sort descending by bounding box area so outer contour comes first
    ordered = sorted(glyph_wires, key=_wire_area, reverse=True)
    try:
        return [part.Face(ordered)]
    except Exception as exc:
        fld_logger.debug(f"[Text2DNode] Multi-wire Face with holes failed: {exc}")
        faces: list[Any] = []
        for w in ordered:
            try:
                faces.append(part.Face(w))
            except Exception as inner_exc:
                fld_logger.debug(f"[Text2DNode] Fallback Face failed, keeping wire: {inner_exc}")
                faces.append(w)
        return faces


def _discretize_item(item: Any, deflection: float) -> list[tuple[float, float]]:
    pts_raw: Any = None
    try:
        pts_raw = item.discretize(Deflection=deflection)
    except Exception as exc:
        fld_logger.debug(f"[Text2DNode] discretize(Deflection) failed, trying count fallback: {exc}")
        try:
            pts_raw = item.discretize(24)
        except Exception as exc2:
            fld_logger.debug(f"[Text2DNode] discretize(24) failed: {exc2}")
            return []
    return [(float(p.x), float(p.y)) for p in (pts_raw or [])]


def _shape_to_2d_polyline(
    shape: Any,
    deflection: float = 0.5,
) -> list[tuple[float, float]]:
    """Discretize the first wire (or edges) of a FreeCAD shape into 2D ``(x, y)`` points."""
    if shape is None:
        return []

    wires = list(getattr(shape, "Wires", []) or [])
    if wires:
        pts = _discretize_item(wires[0], deflection)
        if len(pts) >= 2:
            return pts
        edges = list(getattr(wires[0], "Edges", []) or [])
    else:
        edges = list(getattr(shape, "Edges", []) or [])

    if edges:
        out: list[tuple[float, float]] = []
        for edge in edges:
            epts = _discretize_item(edge, deflection)
            for pt in epts:
                if not out or math.hypot(pt[0] - out[-1][0], pt[1] - out[-1][1]) > 1e-9:
                    out.append(pt)
        if len(out) >= 2:
            return out

    if hasattr(shape, "discretize"):
        return _discretize_item(shape, deflection)
    return []


def _resolve_path_polyline(
    inputs: dict[str, Any],
    spec: Any,
    ctx: DesignGraphContext,
) -> list[tuple[float, float]]:
    shape = inputs.get("Path")
    doc = getattr(ctx, "document", None) or getattr(ctx, "doc", None)
    if shape is None and spec.path_object_name and doc is not None:
        try:
            obj = doc.getObject(spec.path_object_name)
        except Exception as exc:
            fld_logger.debug(f"[Text2DNode] getObject('{spec.path_object_name}') failed: {exc}")
            obj = None
        if obj is not None:
            shape = getattr(obj, "Shape", None)
    if shape is None:
        raise DesignGraphError(
            "curve_mode='path' requires a 'Path' input socket or a valid path_object_name."
        )
    polyline = _shape_to_2d_polyline(shape)
    if len(polyline) < 2:
        raise DesignGraphError(
            "Path shape could not be discretized into a 2D polyline with at least 2 points."
        )
    return polyline


@register_design_node
class Text2DNode(DesignNode):
    """Build 2D Z=0 text geometry from Hershey single-line or TTF/OTF fonts."""

    node_type = "text_2d"
    title = QT_TRANSLATE_NOOP("Text2DNode", "Text 2D")
    category = QT_TRANSLATE_NOOP("Text2DNode", "Signmaking")
    inputs = (SocketDef("Path", SocketType.SHAPE, default=None),)
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {
        "text": "Design",
        "font_mode": "hershey",
        "font_path": "",
        "hershey_font": "simplex",
        "height": 20.0,
        "tracking": 0.0,
        "line_spacing": 1.25,
        "align": "left",
        "filled": False,
        "curve_mode": "none",
        "arc_radius": 80.0,
        "arc_start_angle": 90.0,
        "arc_direction": "cw",
        "path_object_name": "",
        "path_offset": 0.0,
        "path_flip": False,
        "mirror_x": False,
        "angle_deg": 0.0,
        "vertical_anchor": "baseline",
        "outline_offset": 0.0,
        "center_x": 0.0,
        "center_y": 0.0,
    }

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return ``{"Shape": Part.Compound | Part.Shape}`` on ``Z=0``."""
        try:
            spec = validate_text_params(params)
        except (KeyError, TypeError, ValueError) as exc:
            fld_logger.debug(f"[Text2DNode] Invalid parameters: {exc}")
            raise DesignGraphError(f"Invalid text_2d parameters: {exc}") from exc

        if not spec.text.strip():
            raise DesignGraphError("Text cannot be empty.")

        fc, part = _require_freecad_part()

        path_polyline: list[tuple[float, float]] | None = None
        if spec.curve_mode == "path":
            path_polyline = _resolve_path_polyline(inputs, spec, ctx)

        if spec.font_mode == "hershey":
            shape = self._build_hershey(fc, part, spec, path_polyline)
        else:
            shape = self._build_ttf(fc, part, spec, path_polyline)

        # Vertical anchor, mirror, and rotation apply to straight text only; arc and path ignore them.
        if spec.curve_mode == "none":
            if spec.vertical_anchor == "center":
                bb = shape.BoundBox
                dy = spec.center_y - 0.5 * (bb.YMin + bb.YMax)
                if abs(dy) > 1e-9:
                    shape.translate(fc.Vector(0.0, dy, 0.0))
            if spec.mirror_x:
                shape = _mirror_about_centre_x(fc, shape)
            if abs(spec.angle_deg) > 1e-9:
                shape.rotate(
                    fc.Vector(spec.center_x, spec.center_y, 0.0),
                    fc.Vector(0.0, 0.0, 1.0),
                    spec.angle_deg,
                )

        return {"Shape": shape}

    def _build_hershey(
        self,
        fc: Any,
        part: Any,
        spec: Any,
        path_polyline: list[tuple[float, float]] | None = None,
    ) -> Any:
        wires: list[Any] = []
        if spec.curve_mode == "none":
            polylines = layout_hershey_text(
                spec.text,
                font_name=spec.hershey_font,
                height=spec.height,
                tracking=spec.tracking,
                line_spacing=spec.line_spacing,
                align=spec.align,
            )
            for poly in polylines:
                if len(poly) < 2:
                    continue
                vecs = [
                    fc.Vector(px + spec.center_x, py + spec.center_y, 0.0)
                    for px, py in poly
                ]
                wires.append(part.makePolygon(vecs))
        else:
            boxes = layout_hershey_glyph_boxes(
                spec.text,
                font_name=spec.hershey_font,
                height=spec.height,
                tracking=spec.tracking,
            )
            widths = [adv for adv, _ in boxes]
            if spec.curve_mode == "path" and path_polyline is not None:
                placements = place_glyphs_on_polyline(
                    widths,
                    path_polyline,
                    align=spec.align,
                    tracking=spec.tracking,
                    offset_distance=spec.path_offset,
                    flip_side=spec.path_flip,
                )
            else:
                placements = place_glyphs_on_arc(
                    widths,
                    radius=spec.arc_radius,
                    start_angle_deg=spec.arc_start_angle,
                    direction=spec.arc_direction,
                    align=spec.align,
                    tracking=spec.tracking,
                )
            for (_, strokes), plc in zip(boxes, placements):
                for poly in strokes:
                    if len(poly) < 2:
                        continue
                    vecs = []
                    for px, py in poly:
                        rx, ry = _rotate_translate_pt(
                            px, py, plc.angle_deg, plc.x + spec.center_x, plc.y + spec.center_y
                        )
                        vecs.append(fc.Vector(rx, ry, 0.0))
                    wires.append(part.makePolygon(vecs))

        if not wires:
            raise DesignGraphError("Text produced no geometry.")
        return part.makeCompound(wires)

    def _build_ttf(
        self,
        fc: Any,
        part: Any,
        spec: Any,
        path_polyline: list[tuple[float, float]] | None = None,
    ) -> Any:
        if not spec.font_path:
            spec = dataclasses.replace(spec, font_path=default_font_path())
        if not spec.font_path:
            raise DesignGraphError("No outline font was found on this computer; set a font file.")
        if not may_open(spec.font_path):
            raise DesignGraphError(f"The font file is on the network; copy it to this computer: {spec.font_path}")
        font_file = Path(spec.font_path)
        if not font_file.is_file():
            raise DesignGraphError(f"TTF/OTF font file not found: {spec.font_path}")

        shapes: list[Any] = []

        if spec.curve_mode == "none":
            lines = spec.text.split("\n")
            for line_idx, line in enumerate(lines):
                if not line.strip():
                    continue
                try:
                    glyph_groups = part.makeWireString(
                        line, spec.font_path, spec.height, spec.tracking
                    )
                except Exception as exc:
                    fld_logger.error(f"[Text2DNode] Part.makeWireString failed: {exc}")
                    raise DesignGraphError(f"Part.makeWireString failed: {exc}") from exc

                line_shapes: list[Any] = []
                for group in glyph_groups:
                    if not group:
                        continue
                    wires = _apply_ttf_outline_offset(list(group), spec.outline_offset)
                    if spec.filled:
                        line_shapes.extend(_build_ttf_glyph_faces(part, wires))
                    else:
                        line_shapes.extend(wires)

                if not line_shapes:
                    continue

                line_compound = part.makeCompound(line_shapes)
                bb = line_compound.BoundBox
                x_shift = -bb.XMin
                if spec.align == "center":
                    x_shift = -0.5 * (bb.XMin + bb.XMax)
                elif spec.align == "right":
                    x_shift = -bb.XMax
                y_shift = -line_idx * spec.height * spec.line_spacing
                line_compound.translate(
                    fc.Vector(spec.center_x + x_shift, spec.center_y + y_shift, 0.0)
                )
                shapes.append(line_compound)
        else:
            flat = spec.text.replace("\n", " ")
            glyph_entries: list[tuple[float, list[Any]]] = []
            space_w = spec.height * 0.4
            for ch in flat:
                if ch == " ":
                    glyph_entries.append((space_w, []))
                    continue
                try:
                    groups = part.makeWireString(ch, spec.font_path, spec.height, 0.0)
                except Exception as exc:
                    fld_logger.error(f"[Text2DNode] Part.makeWireString failed for '{ch}': {exc}")
                    raise DesignGraphError(f"Part.makeWireString failed: {exc}") from exc
                g_shapes: list[Any] = []
                for group in groups:
                    if not group:
                        continue
                    wires = _apply_ttf_outline_offset(list(group), spec.outline_offset)
                    if spec.filled:
                        g_shapes.extend(_build_ttf_glyph_faces(part, wires))
                    else:
                        g_shapes.extend(wires)
                if not g_shapes:
                    glyph_entries.append((space_w, []))
                    continue
                comp = part.makeCompound(g_shapes)
                bb = comp.BoundBox
                gw = max(float(bb.XLength), space_w * 0.5)
                mid_x = 0.5 * (bb.XMin + bb.XMax)
                comp.translate(fc.Vector(-mid_x, 0.0, 0.0))
                glyph_entries.append((gw, [comp]))

            if spec.curve_mode == "path" and path_polyline is not None:
                placements = place_glyphs_on_polyline(
                    [w for w, _ in glyph_entries],
                    path_polyline,
                    align=spec.align,
                    tracking=spec.tracking,
                    offset_distance=spec.path_offset,
                    flip_side=spec.path_flip,
                )
            else:
                placements = place_glyphs_on_arc(
                    [w for w, _ in glyph_entries],
                    radius=spec.arc_radius,
                    start_angle_deg=spec.arc_start_angle,
                    direction=spec.arc_direction,
                    align=spec.align,
                    tracking=spec.tracking,
                )
            z_axis = fc.Vector(0.0, 0.0, 1.0)
            origin = fc.Vector(0.0, 0.0, 0.0)
            for (_, g_comps), plc in zip(glyph_entries, placements):
                for comp in g_comps:
                    comp.rotate(origin, z_axis, plc.angle_deg)
                    comp.translate(
                        fc.Vector(plc.x + spec.center_x, plc.y + spec.center_y, 0.0)
                    )
                    shapes.append(comp)

        if not shapes:
            raise DesignGraphError("TTF text produced no geometry.")
        return part.makeCompound(shapes)
