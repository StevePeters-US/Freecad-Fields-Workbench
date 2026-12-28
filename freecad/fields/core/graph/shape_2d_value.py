# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""2D Shape value carried on ``SocketType.SHAPE_2D`` wires in Fields node graphs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Shape2DValue:
    """A 2D Design shape (Wire/Face/Compound/LayerStack) paired with an optional 3D workplane frame."""

    shape: Any
    frame: Any = None
