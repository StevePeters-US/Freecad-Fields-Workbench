# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Bridge 2D Design nodes into Fields' ``FIELD_NODE_REGISTRY``."""

from __future__ import annotations

from typing import Any

from freecad.fields.core.gui.node_editor.nodes.base import SocketDef, SocketType

from .design_node import (
    DESIGN_NODE_REGISTRY,
    DesignGraphContext,
    DesignGraphError,
    DesignNode,
    SocketType as DesignSocketType,
)
from .design_nodes_registry import register_all_design_nodes
from .field_node import FIELD_NODE_REGISTRY, FieldGraphError, FieldNode, register_field_node
from .shape_2d_value import Shape2DValue


@register_field_node
class Shape2DOutputNode(FieldNode):
    """Sink node for a 2D Shape graph."""

    node_type = "shape_2d_output"
    title = "2D Shape Output"
    category = "Output"
    inputs = (SocketDef("Shape2D", SocketType.SHAPE_2D, None),)
    outputs = (SocketDef("Shape2D", SocketType.SHAPE_2D, None),)

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Shape2D", SocketType.SHAPE_2D, None)]
        self.outputs = [SocketDef("Shape2D", SocketType.SHAPE_2D, None)]
        self.default_params = {}

    def build(self, inputs, params, ctx):
        val = inputs.get("Shape2D")
        if not isinstance(val, Shape2DValue):
            raise FieldGraphError("2D Shape Output has no 2D shape wired.")
        return {"Shape2D": val}


def _map_socket_type(stype: DesignSocketType) -> SocketType:
    if stype in (DesignSocketType.SHAPE, DesignSocketType.LAYERS):
        return SocketType.SHAPE_2D
    if stype == DesignSocketType.NUMBER:
        return SocketType.FLOAT
    if stype == DesignSocketType.BOOL:
        return SocketType.BOOL
    return SocketType.FLOAT


def _adapt_design_node(design_cls: type[DesignNode]) -> type[FieldNode]:
    """Create a ``FieldNode`` adapter subclassing ``FieldNode`` for ``design_cls``."""
    in_defs = tuple(
        SocketDef(s.name, _map_socket_type(s.socket_type), s.default)
        for s in design_cls.inputs
    )
    out_defs = tuple(
        SocketDef(s.name, _map_socket_type(s.socket_type), s.default)
        for s in design_cls.outputs
    )
    multi = frozenset(s.name for s in design_cls.inputs if s.multi)

    class _AdaptedDesignNode(FieldNode):
        node_type = design_cls.node_type
        title = design_cls.title or design_cls.node_type
        category = "2D Design"
        inputs = in_defs
        outputs = out_defs
        default_params = dict(design_cls.default_params)
        reads_document = design_cls.reads_document
        multi_inputs = multi

        def __init__(self):
            super().__init__()
            self.inputs = list(in_defs)
            self.outputs = list(out_defs)
            self.default_params = dict(design_cls.default_params)

        def build(self, inputs: dict[str, Any], params: dict[str, Any], ctx: Any) -> dict[str, Any]:
            unwrapped: dict[str, Any] = {}
            for k, v in inputs.items():
                if isinstance(v, list):
                    unwrapped[k] = [x.shape if isinstance(x, Shape2DValue) else x for x in v]
                elif isinstance(v, Shape2DValue):
                    unwrapped[k] = v.shape
                else:
                    unwrapped[k] = v

            d_ctx = DesignGraphContext(
                document=getattr(ctx, "document", None),
                owner=getattr(ctx, "owner", None),
                current_node=getattr(ctx, "current_node", None),
                visited_objects=getattr(ctx, "visited_objects", set()),
            )
            part_mod = getattr(ctx, "part_module", None)
            if part_mod is not None:
                d_ctx.part_module = part_mod  # type: ignore[attr-defined]

            merged_params = {**design_cls.default_params, **params}
            try:
                raw_out = design_cls().build(unwrapped, merged_params, d_ctx)
            except DesignGraphError as exc:
                raise FieldGraphError(str(exc)) from exc

            frame = getattr(ctx, "frame", None)
            adapted: dict[str, Any] = {}
            for sdef in out_defs:
                val = raw_out.get(sdef.name)
                if sdef.socket_type == SocketType.SHAPE_2D and val is not None and not isinstance(val, Shape2DValue):
                    adapted[sdef.name] = Shape2DValue(val, frame=frame)
                else:
                    adapted[sdef.name] = val
            return adapted

    _AdaptedDesignNode.__name__ = f"Field_{design_cls.__name__}"
    return _AdaptedDesignNode


_SKIP_DESIGN_TYPES = frozenset({"design_output", "project_output", "generator_output"})


def register_design_nodes_in_field_registry() -> dict[str, type[FieldNode]]:
    """Register all non-subgraph 2D Design nodes in ``FIELD_NODE_REGISTRY``."""
    register_all_design_nodes()
    for ntype, cls in DESIGN_NODE_REGISTRY.items():
        if getattr(cls, "subgraph_only", False) or ntype in _SKIP_DESIGN_TYPES:
            continue
        if ntype in FIELD_NODE_REGISTRY:
            continue
        adapter = _adapt_design_node(cls)
        register_field_node(adapter)
    return FIELD_NODE_REGISTRY
