# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""External document object reference node."""

from __future__ import annotations

from typing import Any

from .design_node import QT_TRANSLATE_NOOP
from .design_node import (
    DesignGraphContext,
    DesignGraphError,
    DesignNode,
    SocketDef,
    SocketType,
    register_design_node,
)


@register_design_node
class ObjectRefNode(DesignNode):
    """Read a ``Part.Shape`` from another FreeCAD document object by name."""

    node_type = "object_ref"
    title = QT_TRANSLATE_NOOP("ObjectRefNode", "Object Reference")
    category = QT_TRANSLATE_NOOP("ObjectRefNode", "Input")
    inputs = ()
    outputs = (SocketDef("Shape", SocketType.SHAPE),)
    default_params = {"object_name": ""}
    reads_document = True

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Return ``{"Shape": obj.Shape}`` for ``params["object_name"]``."""
        obj_name = str(params.get("object_name", "")).strip()
        if not obj_name:
            raise DesignGraphError("ObjectRefNode requires a non-empty object_name.")
        if ctx.document is None:
            raise DesignGraphError("ObjectRefNode requires an active document.")
        if obj_name in ctx.visited_objects:
            raise DesignGraphError(f"Cycle detected referencing object {obj_name!r}.")

        obj = ctx.document.getObject(obj_name)
        if obj is None:
            raise DesignGraphError(f"Referenced object {obj_name!r} not found.")

        shape = getattr(obj, "Shape", None)
        if shape is None:
            raise DesignGraphError(f"Referenced object {obj_name!r} has no Shape.")

        return {"Shape": shape}
