# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Layer Stack value carried on ``SocketType.LAYERS`` wires.

FreeCAD-free: shapes are opaque. A stack is an ordered tuple of slices (bottom first),
each with closed ``cut`` wires and open ``score`` wires. ``flat`` is the producing node's
whole-stack Shape, handed to any ``SHAPE`` input the stack is wired into.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from .design_node import SocketType


@dataclass(frozen=True)
class LayerSlice:
    """One slice of a Layer Stack."""

    role: str = "base"
    cut: tuple[Any, ...] = ()
    score: tuple[Any, ...] = ()


@dataclass(frozen=True)
class LayerStack:
    """Ordered slices, bottom first, plus the producer's flattened Shape."""

    slices: tuple[LayerSlice, ...] = ()
    flat: Any = None

    def roles(self) -> tuple[str, ...]:
        """Return the slice roles in order."""
        return tuple(s.role for s in self.slices)


def stack_from_shape(shape: Any) -> LayerStack | None:
    """Wrap a plain Shape as a one-slice stack (whole shape as ``cut``).

    Returns ``None`` for ``None`` and the value unchanged when it is already a stack.
    """
    if shape is None:
        return None
    if isinstance(shape, LayerStack):
        return shape
    return LayerStack(slices=(LayerSlice(role="base", cut=(shape,)),), flat=shape)


def select_slice(stack: LayerStack, *, mode: str, role: str = "", index: int = 0) -> LayerSlice:
    """Return one slice of ``stack`` chosen by ``role`` or by ``index``.

    Raises ``ValueError`` listing the available roles or valid index range when nothing
    matches, and for an unknown ``mode``.
    """
    if mode == "role":
        wanted = str(role).strip().lower()
        for item in stack.slices:
            if item.role == wanted:
                return item
        raise ValueError(
            f"No slice with role {wanted!r}; available roles: {', '.join(stack.roles()) or 'none'}"
        )
    if mode == "index":
        count = len(stack.slices)
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < count:
            valid = f"0..{count - 1}" if count else "none (the stack is empty)"
            raise ValueError(f"Slice index {index!r} is out of range; valid indices: {valid}")
        return stack.slices[index]
    raise ValueError(f"Unknown slice mode {mode!r}; use 'role' or 'index'")


CUT, SCORE = "Cut", "Score"


def slice_output_names(roles: Sequence[str]) -> list[tuple[str, str]]:
    """Return one ``(cut name, score name)`` per slice.

    One slice -> ``[("Cut", "Score")]``. Several -> ``("<Role> Cut", "<Role> Score")`` with the role stripped and
    title-cased ("base" -> "Base Cut"); if any role is empty or two roles title-case equal, every slice uses
    ``("Layer <k> Cut", "Layer <k> Score")``, k from 1. No slices -> ``[("Cut", "Score")]``.
    """
    if len(roles) <= 1:
        return [(CUT, SCORE)]
    titled = [str(r).strip().title() for r in roles]
    if any(not t for t in titled) or len(set(titled)) != len(titled):
        return [(f"Layer {k} {CUT}", f"Layer {k} {SCORE}") for k in range(1, len(roles) + 1)]
    return [(f"{t} {CUT}", f"{t} {SCORE}") for t in titled]


def _merge_parts(parts: Sequence[Any], make_compound: Callable[[list[Any]], Any]) -> Any:
    """Return ``None`` for no parts, the part itself for one, else ``make_compound(list)``."""
    items = [p for p in parts if p is not None]
    if not items:
        return None
    if len(items) == 1:
        return items[0]
    return make_compound(items)


def cut_score_outputs(
    stack: LayerStack, make_compound: Callable[[list[Any]], Any], *, per_slice: bool
) -> dict[str, Any]:
    """Return the Cut/Score output values for ``stack``.

    ``per_slice`` False: ``{"Cut": all slices' cut, "Score": all slices' score}``. True: one pair per slice named by
    ``slice_output_names``. Each value: ``None`` when empty, the shape itself when one, else ``make_compound(list)``.
    """
    if not per_slice:
        return {
            CUT: _merge_parts([c for s in stack.slices for c in s.cut], make_compound),
            SCORE: _merge_parts([c for s in stack.slices for c in s.score], make_compound),
        }
    names = slice_output_names(stack.roles())
    if not stack.slices:
        return {names[0][0]: None, names[0][1]: None}
    out: dict[str, Any] = {}
    for (cut_name, score_name), item in zip(names, stack.slices):
        out[cut_name] = _merge_parts(item.cut, make_compound)
        out[score_name] = _merge_parts(item.score, make_compound)
    return out


def coerce_socket_value(value: Any, socket_type: SocketType) -> Any:
    """Convert ``value`` for an input of ``socket_type``.

    - ``LAYERS`` input: a plain Shape becomes a one-slice stack (``stack_from_shape``).
    - ``SHAPE`` input: a ``LayerStack`` becomes its ``flat`` Shape.
    - Every other combination returns ``value`` unchanged.
    """
    if socket_type == SocketType.LAYERS:
        return stack_from_shape(value)
    if socket_type == SocketType.SHAPE and isinstance(value, LayerStack):
        return value.flat
    return value
