# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""One typed node per registered parametric ``ShapeGenerator``.

Each class wraps ``Generator2DNode``. The generator's own settings are top-level params,
so the node editor can show a control per setting, instead of the nested
``generator_params`` dict. Size, Angle and (when the generator has a ``seed`` setting)
Seed are also optional NUMBER inputs; a wired, non-``None`` value overrides the param.
"""

from __future__ import annotations

import copy
import re
from typing import Any

from .. import fld_logger
from .shape_generators import (
    ParamDef,
    ShapeGenerator,
    list_parametric_generators,
)
from .design_node import (
    DESIGN_NODE_REGISTRY,
    DesignGraphContext,
    DesignNode,
    SocketDef,
    SocketType,
    register_design_node,
)
from .generator_library import get_subgraph_generator
from .generator_node import (
    DEFAULT_COLLAPSED_SECTIONS,
    PLACEMENT_SPECS,
    SECTION_ADVANCED,
    SECTION_BORDER_NOISE,
    SECTION_PLACEMENT,
    SECTION_SHAPE,
    Generator2DNode,
    placement_section_for_key,
)

_GENERIC_ONLY_KEYS: tuple[str, ...] = ("generator_id", "generator_params")
PLACEMENT_DEFAULTS: dict[str, Any] = {
    k: v for k, v in Generator2DNode.default_params.items() if k not in _GENERIC_ONLY_KEYS
}
_WIRED_PLACEMENT: tuple[tuple[str, str], ...] = (("Size", "target_size"), ("Angle", "angle_deg"))
_PARAM_KIND: dict[str, str] = {"float": "float", "int": "int", "choice": "combo", "bool": "bool"}


def generator_node_type(generator_id: str) -> str:
    """Map ``gen:botanical/holly_leaf`` to ``gen_botanical_holly_leaf``."""
    slug = re.sub(r"[^a-z0-9]+", "_", str(generator_id).strip().lower()).strip("_")
    if not slug:
        raise ValueError(f"Cannot derive a node type from generator id {generator_id!r}.")
    return slug


def _param_spec(pdef: ParamDef) -> dict[str, Any]:
    spec: dict[str, Any] = {"kind": _PARAM_KIND[pdef.param_type], "label": pdef.label}
    if pdef.min_val is not None:
        spec["min"] = pdef.min_val
    if pdef.max_val is not None:
        spec["max"] = pdef.max_val
    if pdef.step is not None:
        spec["step"] = pdef.step
    if pdef.choices:
        spec["choices"] = list(pdef.choices)
    if pdef.tooltip:
        spec["tooltip"] = pdef.tooltip
    return spec


_CORE_PLACEMENT: tuple[str, ...] = ("target_size", "pos_x", "pos_y", "angle_deg")


def _ordered_defaults(generator: ShapeGenerator) -> dict[str, Any]:
    """Core placement, then the generator's settings, then the remaining placement keys."""
    out: dict[str, Any] = {k: PLACEMENT_DEFAULTS[k] for k in _CORE_PLACEMENT}
    out.update(generator.default_params())
    out.update({k: v for k, v in PLACEMENT_DEFAULTS.items() if k not in out})
    return out


def make_generator_node_class(generator: ShapeGenerator) -> type[DesignNode]:
    """Build (not register) the typed node class for ``generator``.

    Raises:
        ValueError: If a generator setting name collides with a placement or generic key.
    """
    schema = tuple(generator.params_schema())
    gen_keys = tuple(p.name for p in schema)
    clash = sorted(set(gen_keys) & (set(PLACEMENT_DEFAULTS) | set(_GENERIC_ONLY_KEYS)))
    if clash:
        raise ValueError(
            f"Generator {generator.generator_id!r} settings clash with placement keys: {clash}"
        )
    has_seed = "seed" in gen_keys
    inputs = [SocketDef("Size", SocketType.NUMBER), SocketDef("Angle", SocketType.NUMBER)]
    if has_seed:
        inputs.append(SocketDef("Seed", SocketType.NUMBER))
    specs = {p.name: _param_spec(p) for p in schema}
    gen_id = generator.generator_id

    def build(
        self: DesignNode,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        generic = {k: params[k] for k in PLACEMENT_DEFAULTS if k in params}
        gen_params = {k: params[k] for k in gen_keys if k in params}
        for socket, key in _WIRED_PLACEMENT:
            if inputs.get(socket) is not None:
                generic[key] = float(inputs[socket])
        if has_seed and inputs.get("Seed") is not None:
            gen_params["seed"] = int(inputs["Seed"])
        merged = dict(Generator2DNode.default_params)
        merged.update(generic)
        merged["generator_id"] = gen_id
        merged["generator_params"] = gen_params
        return Generator2DNode().build({}, merged, ctx)

    def param_specs(cls: type[DesignNode]) -> dict[str, dict[str, Any]]:
        merged = copy.deepcopy(PLACEMENT_SPECS)
        merged.update(copy.deepcopy(specs))
        for key in PLACEMENT_DEFAULTS:
            section = placement_section_for_key(key)
            if section is not None:
                merged.setdefault(key, {})["section"] = section
        for key in gen_keys:
            merged[key]["section"] = SECTION_SHAPE
        return merged

    def output_socket_defs(cls: type[DesignNode], params: dict[str, Any] | None) -> tuple[SocketDef, ...]:
        """Return named ``SHAPE`` outputs when the subgraph declares them, else per-slice Cut/Score pairs."""
        sub = get_subgraph_generator(gen_id)
        if sub is not None and sub.output_names:
            return tuple(SocketDef(name, SocketType.SHAPE) for name in sub.output_names)
        given = params or {}
        merged = dict(Generator2DNode.default_params)
        merged.update({k: given[k] for k in PLACEMENT_DEFAULTS if k in given})
        merged["generator_id"] = gen_id
        merged["generator_params"] = {k: given[k] for k in gen_keys if k in given}
        return Generator2DNode.output_socket_defs(merged)

    node_type = generator_node_type(gen_id)
    attrs: dict[str, Any] = {
        "output_socket_defs": classmethod(output_socket_defs),
        "__doc__": f"Typed node for the {generator.name!r} shape generator.",
        "node_type": node_type,
        "title": generator.name,
        "category": f"Generators/{generator.category}",
        "generator_id": gen_id,
        "inputs": tuple(inputs),
        "outputs": Generator2DNode.outputs,
        "default_params": _ordered_defaults(generator),
        "default_collapsed_sections": DEFAULT_COLLAPSED_SECTIONS,
        "build": build,
        "param_specs": classmethod(param_specs),
    }
    return type(f"GeneratorNode_{node_type}", (DesignNode,), attrs)


def register_parametric_generator_nodes() -> list[str]:
    """Register a typed node for every parametric generator; return the new node types.

    A node type already registered for the **same** ``generator_id`` is skipped (re-import).
    A node type registered by anything else, or a generator whose settings clash, is
    logged as an error and skipped, so one bad generator can't break workbench start-up.
    """
    registered: list[str] = []
    for generator in list_parametric_generators():
        try:
            node_type = generator_node_type(generator.generator_id)
            existing = DESIGN_NODE_REGISTRY.get(node_type)
            if existing is not None:
                if getattr(existing, "generator_id", None) != generator.generator_id:
                    fld_logger.error(
                        f"[GeneratorNodes] Node type {node_type!r} already taken by "
                        f"{existing.__name__}; {generator.generator_id!r} has no typed node"
                    )
                continue
            register_design_node(make_generator_node_class(generator))
            registered.append(node_type)
        except ValueError as exc:
            fld_logger.error(f"[GeneratorNodes] Skipped {generator.generator_id!r}: {exc}")
    return registered


register_parametric_generator_nodes()
