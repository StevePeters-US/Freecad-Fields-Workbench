# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Registration entry point for all 2D Design node classes."""

from __future__ import annotations

from .design_node import DESIGN_NODE_REGISTRY, DesignNode


def register_all_design_nodes() -> dict[str, type[DesignNode]]:
    """Import all 2D Design node modules and register parametric/outline generators."""
    from . import (  # noqa: F401
        array_nodes,
        banner_node,
        bezier_shape_2d_node,
        border_node,
        combine_node,
        compositional_nodes,
        drawing_nodes,
        generator_node,
        generator_nodes,
        layer_ops_nodes,
        math_nodes,
        noise_node,
        object_ref_node,
        offset_node,
        outline_nodes,
        output_node,
        path_node,
        place_node,
        primitive_nodes,
        slice_filter_node,
        subgraph_nodes,
        svg_import_node,
        text_node,
        transform_node,
        value_nodes,
        vine_node,
    )

    generator_nodes.register_parametric_generator_nodes()
    outline_nodes.register_outline_nodes()
    return DESIGN_NODE_REGISTRY
