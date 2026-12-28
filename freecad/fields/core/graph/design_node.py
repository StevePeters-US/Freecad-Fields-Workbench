# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Core node-graph primitives, context, error type, and registry for 2D Design nodes.

This module intentionally avoids importing FreeCAD so node definitions and graph
compilation can be unit-tested headlessly.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .. import fld_logger


def QT_TRANSLATE_NOOP(_context: str, text: str) -> str:
    """Identity marker for Qt Linguist string extraction."""
    return text


def translate(context: str, text: str) -> str:
    """Translate ``text`` in ``context`` via Qt when available, else return ``text``."""
    try:
        from PySide.QtCore import QCoreApplication

        return QCoreApplication.translate(context, text)
    except Exception as e:
        fld_logger.debug(f"[DesignNode] translate fallback for {context!r}: {e}")
        return text


class SocketType(str, Enum):
    """Supported data types carried across node-graph wires."""

    SHAPE = "shape"
    NUMBER = "number"
    BOOL = "bool"
    STRING = "string"
    TRANSFORM2D = "transform2d"
    LAYERS = "layers"


@dataclass(frozen=True)
class SocketDef:
    """Declaration of one input or output socket on a ``DesignNode``."""

    name: str
    socket_type: SocketType
    default: Any = None
    multi: bool = False


class DesignGraphError(Exception):
    """Raised when a node cannot build from its inputs or parameters."""


@dataclass
class DesignGraphContext:
    """Ambient document context passed to ``DesignNode.build``."""

    document: Any = None
    owner: Any = None
    current_node: str | None = None
    visited_objects: set[str] = field(default_factory=set)
    # Values for the input nodes of a generator subgraph being evaluated, by input name.
    graph_inputs: dict[str, Any] = field(default_factory=dict)
    # Ids of the generator subgraphs being evaluated, outermost first (self-containment guard).
    generator_stack: tuple[str, ...] = ()


DESIGN_NODE_REGISTRY: dict[str, type[DesignNode]] = {}


def register_design_node(cls: type[DesignNode]) -> type[DesignNode]:
    """Class decorator registering ``cls`` in ``DESIGN_NODE_REGISTRY`` by ``node_type``."""
    node_type = getattr(cls, "node_type", "")
    if not isinstance(node_type, str) or not node_type.strip():
        raise ValueError(f"DesignNode subclass {cls.__name__!r} must define a non-empty node_type")
    if node_type in DESIGN_NODE_REGISTRY:
        raise ValueError(f"Design node type {node_type!r} registered twice")
    DESIGN_NODE_REGISTRY[node_type] = cls
    return cls


class DesignNode:
    """Base class for all 2D Design parametric graph nodes."""

    node_type: str = ""
    title: str = ""
    category: str = QT_TRANSLATE_NOOP("DesignNode", "General")
    inputs: tuple[SocketDef, ...] = ()
    outputs: tuple[SocketDef, ...] = ()
    default_params: dict[str, Any] = {}
    reads_document: bool = False
    # ``(action_id, label, tooltip)`` triples the editor card shows as buttons.
    card_actions: tuple[tuple[str, str, str], ...] = ()
    # Card sections (a ``"section"`` in ``param_specs`` hints) that start collapsed.
    default_collapsed_sections: tuple[str, ...] = ()
    # ``default_params`` keys that also take a wire; a wired value overrides the saved
    # param for that build only (see ``param_input_sockets``).
    param_inputs: tuple[str, ...] = ()
    # True for node types that only make sense inside a generator file; the
    # layer-graph Add menu skips them.
    subgraph_only: bool = False

    @classmethod
    def param_input_sockets(cls) -> tuple[SocketDef, ...]:
        """Return one input socket per ``param_inputs`` key, typed from its default value.

        ``bool`` gives BOOL, ``int``/``float`` NUMBER and ``str`` STRING (``bool`` is checked
        before ``int``). The socket is named after the key. A key missing from
        ``default_params``, of another type, or whose name equals a declared ``inputs``
        socket is skipped with a ``fld_logger.error`` naming the class and key.
        """
        declared = {sdef.name for sdef in cls.inputs}
        sockets: list[SocketDef] = []
        for key in cls.param_inputs:
            if key not in cls.default_params:
                fld_logger.error(f"[DesignNode] {cls.__name__}: param input {key!r} is not in default_params; skipped.")
                continue
            if key in declared:
                fld_logger.error(f"[DesignNode] {cls.__name__}: param input {key!r} clashes with a declared input; skipped.")
                continue
            default = cls.default_params[key]
            if isinstance(default, bool):
                socket_type = SocketType.BOOL
            elif isinstance(default, (int, float)):
                socket_type = SocketType.NUMBER
            elif isinstance(default, str):
                socket_type = SocketType.STRING
            else:
                fld_logger.error(
                    f"[DesignNode] {cls.__name__}: param input {key!r} has unsupported type "
                    f"{type(default).__name__}; skipped."
                )
                continue
            sockets.append(SocketDef(key, socket_type))
        return tuple(sockets)

    @classmethod
    def input_socket_defs(cls, params: dict[str, Any] | None) -> tuple[SocketDef, ...]:
        """Return this node's input sockets for ``params``; the class ``inputs`` unless overridden."""
        return cls.inputs

    @classmethod
    def visible_inputs(cls, params: dict[str, Any]) -> tuple[SocketDef, ...]:
        """Return the input sockets the editor card draws for ``params``.

        ``cls.input_socket_defs(params)`` by default; the compiler always uses ``cls.input_socket_defs(params)``.
        """
        return cls.input_socket_defs(params)

    @classmethod
    def input_socket_label(cls, params: dict[str, Any], sdef: SocketDef) -> str | None:
        """Return a custom card label for input ``sdef``, or ``None`` for the default label."""
        return None

    @classmethod
    def output_socket_defs(cls, params: dict[str, Any] | None) -> tuple[SocketDef, ...]:
        """Return this node's output sockets for ``params``; the class ``outputs`` unless overridden.

        Generator cards override it to show one Cut/Score pair per slice. The editor, ``connect`` and the
        compiler's hidden-node placeholder read outputs through this, never ``cls.outputs`` directly.
        """
        return cls.outputs

    @classmethod
    def translated_title(cls) -> str:
        """Return ``title`` translated in the defining class's context."""
        if not cls.title:
            return ""
        for base in cls.__mro__:
            if "title" in base.__dict__:
                return translate(base.__name__, cls.title)
        return cls.title

    @classmethod
    def translated_category(cls) -> str:
        """Return ``category`` translated in the defining class's context."""
        if not cls.category:
            return ""
        for base in cls.__mro__:
            if "category" in base.__dict__:
                return translate(base.__name__, cls.category)
        return cls.category

    @classmethod
    def param_specs(cls) -> dict[str, dict[str, Any]]:
        """Return widget hints per param key.

        Each value is a dict with ``kind`` (``float``/``int``/``combo``/``bool``/``str``)
        and optional ``label``, ``min``, ``max``, ``step``, ``choices``, ``tooltip``.
        Kind ``"hidden"`` gives the key no card row; the value is still saved in ``params``.
        An optional ``section`` groups rows under a collapsible card header. A hint with a
        ``section`` but no ``kind`` only groups; the widget is still inferred from the value.
        Empty by default: the node editor then infers a widget from the value's type.
        """
        return {}

    def build(
        self,
        inputs: dict[str, Any],
        params: dict[str, Any],
        ctx: DesignGraphContext,
    ) -> dict[str, Any]:
        """Evaluate this node and return ``{output_socket_name: value}``."""
        raise NotImplementedError
