# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Input and output nodes of a generator subgraph.

Each exposed setting of a generator is an input node inside its subgraph; the value comes
from ``ctx.graph_inputs`` (see ``subgraph_eval``). The result leaves through one
``generator_output`` node carrying ``Shape`` and ``Layers``. FreeCAD-free.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from .. import fld_logger
from .design_node import (
    DesignGraphContext,
    DesignGraphError,
    DesignNode,
    QT_TRANSLATE_NOOP,
    SocketDef,
    SocketType,
    register_design_node,
)
from .layer_stack import LayerStack, cut_score_outputs


def _lazy_make_compound(ctx: DesignGraphContext) -> Callable[[list[Any]], Any]:
    """Return a ``makeCompound`` callable from ``ctx.part_module`` or FreeCAD's ``Part``."""
    part_mod = getattr(ctx, "part_module", None)
    if part_mod is not None:
        return part_mod.makeCompound

    def _make(shapes: list[Any]) -> Any:
        import Part

        return Part.makeCompound(shapes)

    return _make


def _common_specs() -> dict[str, dict[str, Any]]:
    """Return the card hints every input node shares (name, label, tooltip, section)."""
    return {
        "name": {"kind": "str", "label": "Name", "tooltip": "Key the outer node uses to set this input."},
        "label": {"kind": "str", "label": "Label", "tooltip": "Text shown for this setting."},
        "tooltip": {"kind": "str", "label": "Tooltip", "tooltip": "Help shown for this setting."},
        "section": {"kind": "str", "label": "Section", "tooltip": "Panel group the setting sits in."},
    }


_DEFINITION = "Definition"


def _in_definition(specs: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Return ``specs`` with every key placed in the folded "Definition" section."""
    return {k: {**v, "section": _DEFINITION} for k, v in specs.items()}


def _input_name(params: dict[str, Any]) -> str:
    """Return the input node's ``name`` param or raise when it is empty."""
    name = params.get("name", "")
    if not isinstance(name, str) or not name.strip():
        raise DesignGraphError("Input node has no name.")
    return name


@register_design_node
class GraphInputNumberNode(DesignNode):
    """A number exposed by the generator subgraph that contains this node."""

    node_type = "graph_input_number"
    subgraph_only = True
    title = QT_TRANSLATE_NOOP("GraphInputNumberNode", "Input Number")
    category = QT_TRANSLATE_NOOP("GraphInputNumberNode", "Subgraph")
    inputs = ()
    outputs = (SocketDef("Value", SocketType.NUMBER),)
    default_collapsed_sections = (_DEFINITION,)
    default_params: dict[str, Any] = {
        "name": "",
        "label": "",
        "default": 0.0,
        "min": -1e6,
        "max": 1e6,
        "step": 1.0,
        "integer": False,
        "tooltip": "",
        "section": "",
        "handle": "",
    }

    @classmethod
    def param_specs(cls) -> dict[str, dict[str, Any]]:
        """Return card hints for every key."""
        specs = _common_specs()
        specs["default"] = {"kind": "float", "label": "Default", "min": -1e6, "max": 1e6, "step": 1.0}
        specs["min"] = {"kind": "float", "label": "Minimum", "min": -1e6, "max": 1e6, "step": 1.0}
        specs["max"] = {"kind": "float", "label": "Maximum", "min": -1e6, "max": 1e6, "step": 1.0}
        specs["step"] = {"kind": "float", "label": "Step", "min": 0.0, "max": 1e6, "step": 0.1}
        specs["integer"] = {"kind": "bool", "label": "Whole numbers only"}
        specs["handle"] = {"kind": "text", "label": "Canvas Handle"}
        return _in_definition(specs)

    def build(
        self, inputs: dict[str, Any], params: dict[str, Any], ctx: DesignGraphContext
    ) -> dict[str, Any]:
        """Return the exposed value, clamped to ``[min, max]`` and rounded when ``integer``."""
        name = _input_name(params)
        raw = ctx.graph_inputs.get(name, params.get("default", 0.0))
        try:
            value = float(raw)
        except (TypeError, ValueError) as exc:
            fld_logger.debug(f"[GraphInputNumberNode] {name!r}: {raw!r} is not a number: {exc}")
            raise DesignGraphError(f"Input {name!r} must be a number, got {raw!r}.") from exc
        if not math.isfinite(value):
            raise DesignGraphError(f"Input {name!r} must be finite, got {raw!r}.")
        value = min(max(value, float(params.get("min", -1e6))), float(params.get("max", 1e6)))
        if params.get("integer", False):
            return {"Value": int(round(value))}
        return {"Value": value}


@register_design_node
class GraphInputBoolNode(DesignNode):
    """A true/false setting exposed by the generator subgraph that contains this node."""

    node_type = "graph_input_bool"
    subgraph_only = True
    title = QT_TRANSLATE_NOOP("GraphInputBoolNode", "Input Switch")
    category = QT_TRANSLATE_NOOP("GraphInputBoolNode", "Subgraph")
    inputs = ()
    outputs = (SocketDef("Value", SocketType.BOOL),)
    default_collapsed_sections = (_DEFINITION,)
    default_params: dict[str, Any] = {
        "name": "",
        "label": "",
        "default": False,
        "tooltip": "",
        "section": "",
    }

    @classmethod
    def param_specs(cls) -> dict[str, dict[str, Any]]:
        """Return card hints for every key."""
        specs = _common_specs()
        specs["default"] = {"kind": "bool", "label": "Default"}
        return _in_definition(specs)

    def build(
        self, inputs: dict[str, Any], params: dict[str, Any], ctx: DesignGraphContext
    ) -> dict[str, Any]:
        """Return the exposed value as a bool."""
        name = _input_name(params)
        return {"Value": bool(ctx.graph_inputs.get(name, params.get("default", False)))}


@register_design_node
class GraphInputChoiceNode(DesignNode):
    """A pick-one setting exposed by the generator subgraph that contains this node."""

    node_type = "graph_input_choice"
    subgraph_only = True
    title = QT_TRANSLATE_NOOP("GraphInputChoiceNode", "Input Choice")
    category = QT_TRANSLATE_NOOP("GraphInputChoiceNode", "Subgraph")
    inputs = ()
    outputs = (SocketDef("Value", SocketType.STRING),)
    default_collapsed_sections = (_DEFINITION,)
    default_params: dict[str, Any] = {
        "name": "",
        "label": "",
        "default": "",
        "choices": [],
        "tooltip": "",
        "section": "",
    }

    @classmethod
    def param_specs(cls) -> dict[str, dict[str, Any]]:
        """Return card hints; the list of choices has no card row."""
        specs = _common_specs()
        specs["default"] = {"kind": "str", "label": "Default"}
        specs["choices"] = {"kind": "hidden"}
        return _in_definition(specs)

    def build(
        self, inputs: dict[str, Any], params: dict[str, Any], ctx: DesignGraphContext
    ) -> dict[str, Any]:
        """Return the exposed value; one outside ``choices`` logs a warning and uses the default."""
        name = _input_name(params)
        default = str(params.get("default", ""))
        value = str(ctx.graph_inputs.get(name, default))
        choices = params.get("choices") or []
        if choices and value not in choices:
            fld_logger.warn(
                f"[GraphInputChoiceNode] {name!r}: {value!r} is not one of {list(choices)}; "
                f"using {default!r}."
            )
            value = default
        return {"Value": value}


def _named_output_sockets(params: dict[str, Any] | None) -> tuple[SocketDef, ...]:
    """Return one ``SHAPE`` socket per valid non-empty name in ``params['outputs']``, or ``()``."""
    raw = (params or {}).get("outputs")
    if not isinstance(raw, (list, tuple)) or not raw:
        return ()
    seen: set[str] = set()
    sockets: list[SocketDef] = []
    for item in raw:
        if isinstance(item, str) and item.strip() and item not in seen:
            seen.add(item)
            sockets.append(SocketDef(item, SocketType.SHAPE))
    return tuple(sockets)


@register_design_node
class GeneratorOutputNode(DesignNode):
    """The one sink of a generator subgraph: passes named ``SHAPE`` outputs or legacy ``Layers``."""

    node_type = "generator_output"
    subgraph_only = True
    title = QT_TRANSLATE_NOOP("GeneratorOutputNode", "Generator Output")
    category = QT_TRANSLATE_NOOP("GeneratorOutputNode", "Subgraph")
    inputs = (SocketDef("Layers", SocketType.LAYERS),)
    outputs = (
        SocketDef("Cut", SocketType.SHAPE),
        SocketDef("Score", SocketType.SHAPE),
        SocketDef("Layers", SocketType.LAYERS),
    )
    default_params: dict[str, Any] = {}

    @classmethod
    def input_socket_defs(cls, params: dict[str, Any] | None) -> tuple[SocketDef, ...]:
        """Return named ``SHAPE`` inputs when ``params['outputs']`` is non-empty, else ``cls.inputs``."""
        named = _named_output_sockets(params)
        return named if named else cls.inputs

    @classmethod
    def output_socket_defs(cls, params: dict[str, Any] | None) -> tuple[SocketDef, ...]:
        """Return named ``SHAPE`` outputs when ``params['outputs']`` is non-empty, else ``cls.outputs``."""
        named = _named_output_sockets(params)
        return named if named else cls.outputs

    def build(
        self, inputs: dict[str, Any], params: dict[str, Any], ctx: DesignGraphContext
    ) -> dict[str, Any]:
        """Return named ``SHAPE`` outputs when ``params['outputs']`` is set, else legacy ``Layers``."""
        named = _named_output_sockets(params)
        if named:
            return {sdef.name: inputs.get(sdef.name) for sdef in named}

        stack = inputs.get("Layers")
        if not isinstance(stack, LayerStack):
            raise DesignGraphError("Generator Output has nothing wired.")
        return {**cut_score_outputs(stack, _lazy_make_compound(ctx), per_slice=False), "Layers": stack}
