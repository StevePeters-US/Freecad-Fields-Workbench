# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Sink output node for 2D shape graphs."""

from __future__ import annotations

import sys
from typing import Any, Sequence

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
from .layer_stack import _merge_parts

MAX_PROJECT_LAYERS = 16


def _require_part() -> Any:
    """Return the ``Part`` module or raise ``DesignGraphError``."""
    module = sys.modules.get("Part")
    if module is None:
        try:
            import Part as module  # type: ignore[import-not-found]
        except ImportError as exc:
            fld_logger.error(f"[ProjectOutputNode] Part import failed: {exc}")
            raise DesignGraphError("FreeCAD Part module is not available.") from exc
    return module


def clamp_layer_count(value: Any) -> int:
    """Return ``value`` as an int clamped to ``1..MAX_PROJECT_LAYERS`` (default 1 when unreadable)."""
    try:
        count = int(value)
    except (TypeError, ValueError):
        count = 1
    return max(1, min(MAX_PROJECT_LAYERS, count))


def bridge_too_thin(faces_after: int | None) -> bool:
    """Return True when an inward offset left anything but exactly one face.

    ``None`` means the offset failed or left nothing; 0 or 2+ faces mean the section vanished
    or split, so a part section is thinner than the bridge.
    """
    return faces_after is None or faces_after != 1


def _bbox_inside(inner: Any, outer: Any) -> bool:
    """True when bounding box ``inner`` lies within ``outer`` (2D)."""
    return (
        inner.XMin >= outer.XMin and inner.YMin >= outer.YMin
        and inner.XMax <= outer.XMax and inner.YMax <= outer.YMax
    )


def nesting_groups(boxes: Sequence[Any]) -> list[list[int]]:
    """Group indices of ``boxes`` that nest (one inside another, transitively).

    Only nested outlines can form holes, so only those groups need ``FaceMakerBullseye``.
    """
    parent = list(range(len(boxes)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    order = sorted(range(len(boxes)), key=lambda i: boxes[i].XMin)
    for pos, i in enumerate(order):
        for j in order[pos + 1 :]:
            if boxes[j].XMin > boxes[i].XMax:
                break  # sorted by XMin: nothing further right can sit inside i or contain it
            if _bbox_inside(boxes[j], boxes[i]) or _bbox_inside(boxes[i], boxes[j]):
                parent[find(i)] = find(j)
    groups: dict[int, list[int]] = {}
    for i in range(len(boxes)):
        groups.setdefault(find(i), []).append(i)
    return list(groups.values())


def _faces_for(part: Any, wires: list[Any]) -> list[Any]:
    """Return planar faces for closed ``wires``, with holes where outlines nest."""
    try:
        boxes = [w.BoundBox for w in wires]
    except AttributeError:
        made = part.makeFace(wires, "Part::FaceMakerBullseye")
        return list(getattr(made, "Faces", None) or [made])
    faces: list[Any] = []
    for group in nesting_groups(boxes):
        if len(group) == 1:
            faces.append(part.Face(wires[group[0]]))
        else:
            made = part.makeFace([wires[i] for i in group], "Part::FaceMakerBullseye")
            faces.extend(list(getattr(made, "Faces", None) or [made]))
    return faces


def _outermost_outline_is_thin(part: Any, wires: list[Any], min_bridge_mm: float) -> bool:
    """Fast pass: True when an outline no other outline's box contains is itself too thin."""
    try:
        boxes = [w.BoundBox for w in wires]
    except AttributeError:
        return False
    for i, wire in enumerate(wires):
        if any(j != i and _bbox_inside(boxes[i], boxes[j]) for j in range(len(wires))):
            continue
        try:
            shrunk = part.Face(wire).makeOffset2D(-min_bridge_mm / 2.0)
            after: int | None = len(shrunk.Faces) if shrunk is not None else None
        except Exception as exc:
            fld_logger.debug(f"[ProjectOutputNode] Fast bridge offset failed: {exc}")
            continue
        if bridge_too_thin(after):
            return True
    return False


def slot_has_thin_section(part: Any, wires: Sequence[Any], min_bridge_mm: float) -> bool:
    """Return True when the face built from ``wires`` has a section thinner than the bridge.

    Builds faces with ``FaceMakerBullseye`` so holes count, offsets each inward by half the
    bridge and applies ``bridge_too_thin`` to the face count left.
    """
    if not wires:
        return False
    if _outermost_outline_is_thin(part, list(wires), min_bridge_mm):
        return True
    try:
        faces = _faces_for(part, list(wires))
    except Exception as exc:
        fld_logger.debug(f"[ProjectOutputNode] Bridge check could not build faces: {exc}")
        return False
    for face in faces:
        try:
            shrunk = face.makeOffset2D(-min_bridge_mm / 2.0)
            after: int | None = len(shrunk.Faces) if shrunk is not None else None
        except Exception as exc:
            fld_logger.debug(f"[ProjectOutputNode] Bridge offset failed: {exc}")
            after = None
        if bridge_too_thin(after):
            return True
    return False


_BRIDGE_CACHE: dict[Any, bool] = {}
_BRIDGE_CACHE_MAX = 64


def _wires_fingerprint(wires: Sequence[Any]) -> Any:
    """Return a cheap geometric fingerprint of ``wires``, or ``None`` when a wire lacks them."""
    prints = []
    for w in wires:
        try:
            bb = w.BoundBox
            prints.append(
                (round(float(w.Length), 3), round(bb.XMin, 3), round(bb.YMin, 3), round(bb.XMax, 3), round(bb.YMax, 3))
            )
        except (AttributeError, TypeError, ValueError):
            return None
    return tuple(sorted(prints))


def cached_thin_section(
    part: Any,
    wires: Sequence[Any],
    min_bridge_mm: float,
    *,
    _check: Any = None,
) -> bool:
    """``slot_has_thin_section`` with results remembered per geometry fingerprint."""
    check = slot_has_thin_section if _check is None else _check
    fingerprint = _wires_fingerprint(wires)
    if fingerprint is None:
        return check(part, wires, min_bridge_mm)
    key = (float(min_bridge_mm), fingerprint)
    if key not in _BRIDGE_CACHE:
        if len(_BRIDGE_CACHE) >= _BRIDGE_CACHE_MAX:
            _BRIDGE_CACHE.clear()
        _BRIDGE_CACHE[key] = check(part, wires, min_bridge_mm)
    return _BRIDGE_CACHE[key]


def _is_closed(wire: Any) -> bool:
    """True when ``wire`` is closed; objects without ``isClosed`` count as closed."""
    fn = getattr(wire, "isClosed", None)
    if fn is None:
        return True
    try:
        return bool(fn())
    except Exception as exc:
        fld_logger.debug(f"[ProjectOutputNode] isClosed failed: {exc}")
        return False


def _cut_wires(shapes: Sequence[Any]) -> list[Any]:
    """Return every closed wire in ``shapes``."""
    wires: list[Any] = []
    for shape in shapes:
        if shape is None:
            continue
        found = getattr(shape, "Wires", None)
        wires.extend(w for w in (list(found) if found else [shape]) if _is_closed(w))
    return wires


@register_design_node
class ProjectOutputNode(DesignNode):
    """Unified project sink: gathers Cut, Score, and Engrave shapes for layers 1..16."""

    node_type = "project_output"
    title = QT_TRANSLATE_NOOP("ProjectOutputNode", "Project Output")
    category = QT_TRANSLATE_NOOP("ProjectOutputNode", "Output")
    inputs = tuple(
        SocketDef(f"L{k}_{channel}", SocketType.SHAPE, multi=True)
        for k in range(1, MAX_PROJECT_LAYERS + 1)
        for channel in ("Cut", "Score", "Engrave")
    )
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params: dict[str, Any] = {
        "layer_count": 1,
        "min_bridge_mm": 0.0,
        **{f"layer_{k}_name": f"Layer {k}" for k in range(1, MAX_PROJECT_LAYERS + 1)},
    }
    card_actions = (
        (
            "add_layer",
            QT_TRANSLATE_NOOP("ProjectOutputNode", "+ Layer"),
            QT_TRANSLATE_NOOP(
                "ProjectOutputNode",
                "Add one more layer (up to 16) to the project.",
            ),
        ),
    )

    @classmethod
    def param_specs(cls) -> dict[str, dict[str, Any]]:
        """Return card hints: only Min Bridge shows; counts and layer names are hidden."""
        specs: dict[str, dict[str, Any]] = {"layer_count": {"kind": "hidden"}}
        for k in range(1, MAX_PROJECT_LAYERS + 1):
            specs[f"layer_{k}_name"] = {"kind": "hidden"}
        specs["min_bridge_mm"] = {
            "kind": "float",
            "label": "Min Bridge",
            "min": 0.0,
            "max": 20.0,
            "step": 0.5,
            "tooltip": (
                "Warn when a layer's part has a section thinner than this many mm. 0 turns "
                "the check off."
            ),
        }
        return specs

    @classmethod
    def visible_inputs(cls, params: dict[str, Any]) -> tuple[SocketDef, ...]:
        """Return the ``3 * layer_count`` channel inputs for layers 1..``layer_count``."""
        return cls.inputs[: 3 * clamp_layer_count(params.get("layer_count", 1))]

    @classmethod
    def input_socket_label(cls, params: dict[str, Any], sdef: SocketDef) -> str | None:
        """Format ``L<k>_<Channel>`` as ``'<layer name> <Channel>'``."""
        head, sep, channel = sdef.name.partition("_")
        if not sep or not head.startswith("L") or not head[1:].isdigit():
            return None
        k = int(head[1:])
        raw_name = str(params.get(f"layer_{k}_name") or "").strip()
        prefix = raw_name if raw_name else f"Layer {k}"
        return f"{prefix} {channel}"

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return ``{"Shape": None, "Layers", "Warnings"}`` with per-layer Cut/Score/Engrave dicts."""
        from .generator_node import lazy_make_compound

        count = clamp_layer_count(params.get("layer_count", 1))
        names = {
            k: str(params.get(f"layer_{k}_name") or f"Layer {k}").strip() or f"Layer {k}"
            for k in range(1, MAX_PROJECT_LAYERS + 1)
        }
        try:
            bridge = float(params.get("min_bridge_mm", 0.0) or 0.0)
        except (TypeError, ValueError):
            bridge = 0.0

        make_compound = lazy_make_compound(ctx)
        layer_dicts: list[dict[str, Any]] = []
        warnings: list[str] = []
        for k in range(1, count + 1):
            cut_items = [s for s in (inputs.get(f"L{k}_Cut") or []) if s is not None]
            score_items = [s for s in (inputs.get(f"L{k}_Score") or []) if s is not None]
            engrave_items = [s for s in (inputs.get(f"L{k}_Engrave") or []) if s is not None]

            cut_shape = _merge_parts(cut_items, make_compound)
            score_shape = _merge_parts(score_items, make_compound)
            engrave_shape = _merge_parts(engrave_items, make_compound)
            combined_shape = _merge_parts((cut_shape, score_shape, engrave_shape), make_compound)
            layer_dicts.append(
                {
                    "Cut": cut_shape,
                    "Score": score_shape,
                    "Engrave": engrave_shape,
                    "Shape": combined_shape,
                }
            )
            if bridge > 0.0 and cut_items:
                wires = _cut_wires(cut_items)
                if wires and cached_thin_section(_require_part(), wires, bridge):
                    warnings.append(f"{names[k]}: part thinner than {bridge:g} mm min bridge")

        return {"Shape": None, "Layers": tuple(layer_dicts), "Warnings": tuple(warnings)}


@register_design_node
class DesignOutputNode(DesignNode):
    """Layer sink: takes any number of Cut, Score and Engrave shapes and exposes them and their combined ``Shape``."""

    node_type = "design_output"
    title = QT_TRANSLATE_NOOP("DesignOutputNode", "Layer Output")
    category = QT_TRANSLATE_NOOP("DesignOutputNode", "Output")
    inputs = (
        SocketDef("Cut", SocketType.SHAPE, multi=True),
        SocketDef("Score", SocketType.SHAPE, multi=True),
        SocketDef("Engrave", SocketType.SHAPE, multi=True),
    )
    outputs = (
        SocketDef("Cut", SocketType.SHAPE),
        SocketDef("Score", SocketType.SHAPE),
        SocketDef("Engrave", SocketType.SHAPE),
        SocketDef("Shape", SocketType.SHAPE),
    )

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Combine wired Cut, Score and Engrave shapes; ``Shape`` lists Cut edges, then Score, then Engrave."""
        # Imported here: generator_node pulls in the compiler, which loads this module.
        from .generator_node import lazy_make_compound

        make_compound = lazy_make_compound(ctx)
        cut = _merge_parts(inputs.get("Cut") or [], make_compound)
        score = _merge_parts(inputs.get("Score") or [], make_compound)
        engrave = _merge_parts(inputs.get("Engrave") or [], make_compound)
        shape = _merge_parts((cut, score, engrave), make_compound)
        return {"Cut": cut, "Score": score, "Engrave": engrave, "Shape": shape}
