# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Outline nodes: one generator's own shape math as the first node of its subgraph.

An Outline node generates the shape at ``target_size`` mm (optionally split into layers) and
nothing else; placement, noise and border are the atoms that follow it. Every setting is also
a wireable socket.
"""

from __future__ import annotations

import math
from typing import Any

from .. import fld_logger
from .shape_generators import (
    OUTPUT_MODES,
    OUTLINE_MATHS,
    ShapeGenerator,
    outline_maths,
    synthesize_multilayer_shape,
)
from .design_node import (
    DESIGN_NODE_REGISTRY,
    DesignGraphContext,
    DesignGraphError,
    DesignNode,
    SocketDef,
    SocketType,
    register_design_node,
)
from .generator_node import (
    PLACEMENT_SPECS,
    _build_wire,
    _require_part_and_vector,
    _transform_points,
)
from .generator_nodes import _param_spec, generator_node_type
from .layer_stack import LayerSlice, LayerStack, cut_score_outputs, slice_output_names

OUTLINE_GENERATOR_IDS: tuple[str, ...] = tuple(OUTLINE_MATHS)
_OWN_KEYS: tuple[str, ...] = ("target_size", "output_mode", "auto_multilayer")


def outline_node_type(generator_id: str) -> str:
    """Map ``gen:botanical/holly_leaf`` to ``outline_botanical_holly_leaf``."""
    return "outline_" + generator_node_type(generator_id)[4:]


def make_outline_node_class(generator: ShapeGenerator) -> type[DesignNode]:
    """Build (not register) the Outline node class for ``generator``.

    Raises:
        ValueError: If a generator setting name collides with ``target_size``, ``output_mode``
            or ``auto_multilayer``.
    """
    schema = tuple(generator.params_schema())
    gen_keys = tuple(p.name for p in schema)
    clash = sorted(set(gen_keys) & set(_OWN_KEYS))
    if clash:
        raise ValueError(f"Generator {generator.generator_id!r} settings clash with outline keys: {clash}")
    gen_id = generator.generator_id
    defaults: dict[str, Any] = {"target_size": 40.0, "output_mode": "silhouette", "auto_multilayer": False}
    defaults.update(generator.default_params())
    specs: dict[str, dict[str, Any]] = {
        "target_size": {
            "kind": "float",
            "label": "Size",
            "min": 0.0,
            "max": 1e6,
            "step": 1.0,
            "tooltip": "Size of the shape in mm.",
        },
        "output_mode": dict(PLACEMENT_SPECS["output_mode"]),
        "auto_multilayer": {
            "kind": "bool",
            "label": "Auto multi-layer",
            "tooltip": "Split the shape into stacked layers.",
        },
    }
    specs.update({p.name: _param_spec(p) for p in schema})

    def build(
        self: DesignNode,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        target_size = float(params.get("target_size", 40.0))
        if not math.isfinite(target_size) or target_size <= 0.0:
            raise DesignGraphError(f"target_size must be positive, got {target_size!r}.")
        output_mode = str(params.get("output_mode", "silhouette") or "silhouette")
        if output_mode not in OUTPUT_MODES:
            raise DesignGraphError(f"output_mode must be one of {OUTPUT_MODES}, got {output_mode!r}.")
        part, vector_ctor = _require_part_and_vector(ctx)
        gen_params = {k: params[k] for k in gen_keys if k in params}
        generated = generator.generate(gen_params, output_mode=output_mode)
        if bool(params.get("auto_multilayer", False)):
            generated = synthesize_multilayer_shape(generated)

        def wires(polys: tuple[Any, ...]) -> tuple[Any, ...]:
            built = []
            for poly in polys:
                pts = _transform_points(
                    poly, scale=target_size, angle_deg=0.0, pos_x=0.0, pos_y=0.0, flip_x=False, flip_y=False
                )
                wire = _build_wire(part, vector_ctor, pts)
                if wire is not None:
                    built.append(wire)
            return tuple(built)

        slices: list[LayerSlice] = []
        shapes: list[Any] = []
        for layer in generated.effective_layers():
            cut = wires(layer.cut)
            score = wires(layer.score)
            slices.append(LayerSlice(role=layer.role, cut=cut, score=score))
            shapes.extend(cut)
            shapes.extend(score)
        if not shapes:
            raise DesignGraphError(f"Generator '{gen_id}' produced no geometry.")
        flat = shapes[0] if len(shapes) == 1 else part.makeCompound(shapes)
        stack = LayerStack(slices=tuple(slices), flat=flat)
        return {**cut_score_outputs(stack, part.makeCompound, per_slice=True), "Layers": stack}

    def output_socket_defs(cls: type[DesignNode], params: dict[str, Any] | None) -> tuple[SocketDef, ...]:
        """Return one Cut/Score pair per slice the outline makes for ``params``, then ``Layers``."""
        merged = {**defaults, **(params or {})}
        roles: list[str] = []
        try:
            output_mode = str(merged.get("output_mode", "silhouette") or "silhouette")
            generated = generator.generate({k: merged[k] for k in gen_keys if k in merged}, output_mode=output_mode)
            if bool(merged.get("auto_multilayer", False)):
                generated = synthesize_multilayer_shape(generated)
            roles = [layer.role for layer in generated.effective_layers()]
        except Exception as exc:
            fld_logger.debug(f"[OutlineNodes] {gen_id}: could not work out slice roles; showing one pair: {exc}")
        sockets: list[SocketDef] = []
        for cut_name, score_name in slice_output_names(roles):
            sockets.append(SocketDef(cut_name, SocketType.SHAPE))
            sockets.append(SocketDef(score_name, SocketType.SHAPE))
        sockets.append(SocketDef("Layers", SocketType.LAYERS))
        return tuple(sockets)

    def param_specs(cls: type[DesignNode]) -> dict[str, dict[str, Any]]:
        return {k: dict(v) for k, v in specs.items()}

    node_type = outline_node_type(gen_id)
    attrs: dict[str, Any] = {
        "__doc__": f"Outline of the {generator.name!r} shape generator.",
        "node_type": node_type,
        "title": f"{generator.name.removesuffix(' (Parametric)')} Outline",
        "category": "Outline",
        "generator_id": gen_id,
        "subgraph_only": True,
        "inputs": (),
        "outputs": (
            SocketDef("Cut", SocketType.SHAPE),
            SocketDef("Score", SocketType.SHAPE),
            SocketDef("Layers", SocketType.LAYERS),
        ),
        "output_socket_defs": classmethod(output_socket_defs),
        "default_params": defaults,
        "param_inputs": tuple(defaults),
        "build": build,
        "param_specs": classmethod(param_specs),
    }
    return type(f"OutlineNode_{node_type}", (DesignNode,), attrs)


def register_outline_nodes() -> list[str]:
    """Register an Outline node for every id in ``OUTLINE_GENERATOR_IDS``; return the new node types.

    A missing generator, a clashing setting or a node type already taken is logged and skipped,
    so one bad id can't break workbench start-up.
    """
    registered: list[str] = []
    for gen_id in OUTLINE_GENERATOR_IDS:
        generator = outline_maths(gen_id)
        if generator is None:
            fld_logger.error(f"[OutlineNodes] Generator {gen_id!r} has no outline maths; it has no Outline node.")
            continue
        try:
            node_type = outline_node_type(gen_id)
            if node_type in DESIGN_NODE_REGISTRY:
                continue
            register_design_node(make_outline_node_class(generator))
            registered.append(node_type)
        except ValueError as exc:
            fld_logger.error(f"[OutlineNodes] Skipped {gen_id!r}: {exc}")
    return registered


register_outline_nodes()
