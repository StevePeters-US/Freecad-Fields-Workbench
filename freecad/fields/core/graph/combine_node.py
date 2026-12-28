# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""2D shape combination node (compound, union, cut, common)."""

from __future__ import annotations

import sys
from typing import Any

from .. import fld_logger
from .design_node import QT_TRANSLATE_NOOP
from .design_node import (
    DesignGraphContext,
    DesignGraphError,
    DesignNode,
    SocketDef,
    SocketType,
    register_design_node,
)

VALID_OPERATIONS = frozenset({"compound", "union", "cut", "common"})


def _require_part() -> Any:
    """Return the ``Part`` module or raise ``DesignGraphError``."""
    part = sys.modules.get("Part")
    if part is None:
        try:
            import Part as part  # type: ignore[import-not-found]
        except ImportError as exc:
            fld_logger.error(f"[Combine2DNode] Part import failed: {exc}")
            raise DesignGraphError("FreeCAD Part module is not available.") from exc
    return part


def _is_empty_shape(shape: Any) -> bool:
    """Return True when ``shape`` is None or an empty compound/shape with no geometry."""
    if shape is None:
        return True
    if _has_geometry_attrs(shape):
        faces = getattr(shape, "Faces", None) or []
        wires = getattr(shape, "Wires", None) or []
        edges = getattr(shape, "Edges", None) or []
        if not faces and not wires and not edges:
            return True
    return False


def _has_geometry_attrs(shape: Any) -> bool:
    """Return True when ``shape`` exposes FreeCAD ``Wires`` or ``Faces`` attributes."""
    return hasattr(shape, "Wires") or hasattr(shape, "Faces")


def _shape_to_planar_face(shape: Any, part: Any, label: str) -> Any:
    """Convert a closed 2D wire/shape into a planar ``Part.Face`` (or compound of faces)."""
    faces = list(getattr(shape, "Faces", None) or [])
    if faces:
        if len(faces) == 1:
            return faces[0]
        return part.makeCompound(faces)

    wires = list(getattr(shape, "Wires", None) or [])
    if not wires and (hasattr(shape, "isClosed") or hasattr(shape, "Edges")):
        wires = [shape]

    if not wires:
        raise DesignGraphError(f"Combine2DNode input {label} has no closed 2D wires.")

    for wire in wires:
        is_closed_fn = getattr(wire, "isClosed", None)
        if callable(is_closed_fn) and not is_closed_fn():
            fld_logger.warn(f"[Combine2DNode] Open vector rejected on input {label}")
            raise DesignGraphError(
                f"2D boolean requires closed vectors; input {label} contains an open wire."
            )

    if len(wires) == 1:
        return part.Face(wires[0])

    try:
        return part.Face(wires)
    except Exception as exc:
        fld_logger.debug(
            f"[Combine2DNode] Multi-wire Face() failed for input {label}, falling back to compound: {exc}"
        )
        return part.makeCompound([part.Face(w) for w in wires])


def _split_open_wires(shape: Any, part: Any) -> tuple[Any, list[Any]]:
    """Return ``(closed, open_wires)``: a compound of ``shape``'s closed wires (``None`` if there
    are none) and its open wires.

    Faces pass through whole as ``closed``. Union uses this so open lines such as leaf veins ride
    along unchanged while the closed outlines fuse (sprigs fused into
    the wreath ring).
    """
    if getattr(shape, "Faces", None):
        return shape, []
    wires = list(getattr(shape, "Wires", None) or [])
    if not wires:
        return shape, []
    closed: list[Any] = []
    open_wires: list[Any] = []
    for wire in wires:
        is_closed_fn = getattr(wire, "isClosed", None)
        (open_wires if callable(is_closed_fn) and not is_closed_fn() else closed).append(wire)
    if not open_wires:
        return shape, []
    if not closed:
        return None, open_wires
    return (closed[0] if len(closed) == 1 else part.makeCompound(closed)), open_wires


def _union_faces(shape: Any, part: Any, label: str) -> Any:
    """Return planar faces for ``shape``'s closed wires, for union.

    ``Part.Face`` on several separate outlines (a ring of leaves) builds one invalid face, so
    union uses ``FaceMakerBullseye``: separate outlines become separate faces and nested ones
    become holes. Falls back to ``_shape_to_planar_face``.
    """
    wires = list(getattr(shape, "Wires", None) or [])
    if not getattr(shape, "Faces", None) and len(wires) > 1 and hasattr(part, "makeFace"):
        try:
            return part.makeFace(wires, "Part::FaceMakerBullseye")
        except Exception as exc:
            fld_logger.debug(f"[Combine2DNode] Bullseye faces failed for input {label}: {exc}")
    return _shape_to_planar_face(shape, part, label)


def _merge_union_faces(raw: Any, part: Any) -> Any:
    """Return ``raw`` (a fuse result) with its coplanar pieces merged into whole faces.

    ``fuse`` leaves each overlap as its own face, and ``removeSplitter`` on that compound does
    not merge them. Gathered into one shell first, they merge: a ring fused with 11 leaves
    becomes 1 face (outer boundary + inner circle) instead of 23 (checked 2026-12-02).
    """
    faces = list(getattr(raw, "Faces", None) or [])
    if len(faces) > 1:
        try:
            return part.Shell(faces).removeSplitter()
        except Exception as exc:
            fld_logger.debug(f"[Combine2DNode] Shell merge failed, keeping split faces: {exc}")
    return raw.removeSplitter() if hasattr(raw, "removeSplitter") else raw


def _extract_boundary_wires(result: Any, part: Any) -> Any:
    """Extract clean boundary wires from a planar boolean face result."""
    if result is None:
        return None
    wires = list(getattr(result, "Wires", None) or [])
    if not wires:
        return result
    if len(wires) == 1:
        return wires[0]
    return part.makeCompound(wires)


@register_design_node
class Combine2DNode(DesignNode):
    """Combine two 2D ``Part.Shape`` inputs via compound, union, cut, or common."""

    node_type = "combine_2d"
    title = QT_TRANSLATE_NOOP("Combine2DNode", "Combine 2D")
    category = QT_TRANSLATE_NOOP("Combine2DNode", "Combine")
    inputs = (
        SocketDef("A", SocketType.SHAPE),
        SocketDef("B", SocketType.SHAPE),
    )
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {"operation": "compound"}

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return the combined ``Part.Shape`` for inputs ``A`` and ``B``."""
        operation = str(params.get("operation", "compound")).strip().lower()
        if operation not in VALID_OPERATIONS:
            raise DesignGraphError(
                f"Unknown combine_2d operation {operation!r}; expected one of {sorted(VALID_OPERATIONS)}."
            )

        shape_a = inputs.get("A")
        shape_b = inputs.get("B")
        empty_a = _is_empty_shape(shape_a)
        empty_b = _is_empty_shape(shape_b)
        if empty_a and empty_b:
            return {"Shape": None}
        if empty_a:
            return {"Shape": shape_b if operation in ("compound", "union") else None}
        if empty_b:
            return {"Shape": shape_a if operation in ("compound", "union", "cut") else None}

        try:
            if operation == "compound":
                part = _require_part()
                result = part.makeCompound([shape_a, shape_b])
            elif operation == "union" and _has_geometry_attrs(shape_a) and _has_geometry_attrs(shape_b):
                part = _require_part()
                closed_a, open_a = _split_open_wires(shape_a, part)
                closed_b, open_b = _split_open_wires(shape_b, part)
                if closed_a is None or closed_b is None:
                    fused = closed_a if closed_b is None else closed_b
                else:
                    raw_result = _union_faces(closed_a, part, "A").fuse(_union_faces(closed_b, part, "B"))
                    fused = _extract_boundary_wires(_merge_union_faces(raw_result, part), part)
                extras = [*open_a, *open_b]
                pieces = ([fused] if fused is not None else []) + extras
                result = pieces[0] if len(pieces) == 1 else part.makeCompound(pieces)
            elif _has_geometry_attrs(shape_a) and _has_geometry_attrs(shape_b):
                part = _require_part()
                face_a = _shape_to_planar_face(shape_a, part, "A")
                face_b = _shape_to_planar_face(shape_b, part, "B")
                if operation == "union":
                    raw_result = face_a.fuse(face_b)
                elif operation == "cut":
                    raw_result = face_a.cut(face_b)
                else:
                    raw_result = face_a.common(face_b)
                if hasattr(raw_result, "removeSplitter"):
                    raw_result = raw_result.removeSplitter()
                result = _extract_boundary_wires(raw_result, part)
            elif operation == "union":
                result = shape_a.fuse(shape_b)
            elif operation == "cut":
                result = shape_a.cut(shape_b)
            else:
                result = shape_a.common(shape_b)
        except DesignGraphError:
            raise
        except Exception as exc:
            fld_logger.error(f"[Combine2DNode] Operation {operation!r} failed: {exc}")
            raise DesignGraphError(f"Combine {operation!r} failed: {exc}") from exc

        return {"Shape": result}
