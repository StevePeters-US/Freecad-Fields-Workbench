# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Evaluate a generator subgraph as a nested compile, guarded against self-containment."""

from __future__ import annotations

from typing import Any

from .. import fld_logger
from .design_node import DesignGraphContext, DesignGraphError
from .design_compiler import compile_design_graph
from .generator_library import SubgraphGenerator


def evaluate_subgraph_generator(
    gen: SubgraphGenerator,
    values: dict[str, Any],
    ctx: DesignGraphContext,
) -> dict[str, Any]:
    """Compile ``gen``'s graph with ``values`` on its input nodes; return ``{"Cut", "Score", "Layers"}``
    (the Generator Output node's values; ``Cut``/``Score`` are ``None`` when empty).

    Values for unknown input names are ignored (debug log); missing ones take the input's
    default. The nested compile gets its own context, so the caller's ``current_node`` and
    ``graph_inputs`` are untouched.

    Raises:
        DesignGraphError: When ``gen`` is already in ``ctx.generator_stack`` (logged as an
            error with the path), or when the nested compile returns an error (message
            prefixed with the generator id).
    """
    if gen.generator_id in ctx.generator_stack:
        path = " > ".join((*ctx.generator_stack, gen.generator_id))
        fld_logger.error(f"[SubgraphEval] Generator contains itself: {path}")
        raise DesignGraphError(f"Generator contains itself: {path}")

    resolved = gen.default_values()
    known = set(resolved)
    for name, value in values.items():
        if name in known:
            resolved[name] = value
        else:
            fld_logger.debug(f"[SubgraphEval] {gen.generator_id}: ignoring unknown input {name!r}.")

    inner = DesignGraphContext(
        document=ctx.document,
        owner=ctx.owner,
        visited_objects=ctx.visited_objects,
        graph_inputs=resolved,
        generator_stack=(*ctx.generator_stack, gen.generator_id),
    )
    part_module = getattr(ctx, "part_module", None)
    if part_module is not None:  # tests hand nodes a fake Part this way
        inner.part_module = part_module  # type: ignore[attr-defined]
    result = compile_design_graph(gen.graph, inner, output_type="generator_output")
    if result.error or result.outputs is None:
        raise DesignGraphError(f"{gen.generator_id}: {result.error}")
    outputs = result.outputs
    if gen.output_names:
        return {name: outputs.get(name) for name in gen.output_names}
    return {"Cut": outputs.get("Cut"), "Score": outputs.get("Score"), "Layers": outputs["Layers"]}
