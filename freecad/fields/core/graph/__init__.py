# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph

The SDF object's node graph: field nodes, and the compiler that folds a graph
into the object's one SdfField.
"""
from .field_node import (
    FIELD_NODE_REGISTRY,
    FieldGraphContext,
    FieldGraphError,
    FieldNode,
    register_field_node,
)
from .field_nodes import (
    ArrayNode,
    BendNode,
    BooleanNode,
    CurveOutputNode,
    FieldOutputNode,
    LatticeNode,
    PointsOutputNode,
    ObjectInputNode,
    OffsetNode,
    PanelNode,
    PrimitiveNode,
    TransformNode,
    TwistNode,
    SubgraphNode,
    SubgraphInputNode,
    primitive_graph,
)
from . import curve_nodes  # noqa: F401  registers the curve/point nodes
from . import design_field_bridge as _design_field_bridge
_design_field_bridge.register_design_nodes_in_field_registry()
from .field_compiler import FieldGraphResult, compile_field_graph
