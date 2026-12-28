# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.field_node

The base for nodes whose wires carry SdfFields, the error they raise, the context
a build reads, and the registry the field compiler looks node types up in.

Field nodes subclass the node editor's BaseNode so the editor can draw their sockets.
"""
from dataclasses import dataclass

from freecad.fields.core.gui.node_editor.nodes.base import BaseNode

FIELD_NODE_REGISTRY = {}


def register_field_node(cls):
    """Class decorator: add `cls` to FIELD_NODE_REGISTRY under its node_type."""
    if cls.node_type in FIELD_NODE_REGISTRY:
        raise ValueError(f"field node type {cls.node_type!r} registered twice")
    FIELD_NODE_REGISTRY[cls.node_type] = cls
    return cls


class FieldGraphError(Exception):
    """A node cannot build from what it was given. The message is shown to the user."""


@dataclass
class FieldGraphContext:
    """What a node build may read besides its inputs and params.

    frame: a TransformValue or None. The frame a curve/points graph builds in (the
        object's placement, scale 1), and the cage tool's world build
        (`cage_access._tool_context`); None for an SDF part, which builds in its
        part's frame (`sdf_parts.part_context`).
    document: the owning object's Document.
    owner: the owning document object.
    current_node: id of the node being built; the compiler sets it before each build.
    visited_objects: set of object names visited in the ObjectInput chain.
    frozen_grids: {storage key: SdfVoxelField} a voxel sculpt layer builds with instead of its
        stored grid: the surface as a stroke found it (`sculpt_strokes`). None outside a stroke.
    """
    frame: object = None
    document: object = None
    owner: object = None
    current_node: str = None
    visited_objects: set = None
    depth: int = 0
    subgraph_input_field: object = None
    frozen_grids: dict = None

    def __post_init__(self):
        if self.visited_objects is None:
            self.visited_objects = set()


class FieldNode(BaseNode):
    """A node that builds SdfFields on the CPU.

    `build` receives {input socket name: value}: for a SocketType.FIELD socket an
    SdfField, or None when nothing is wired; for any other socket its default
    unless wired. It returns {output socket name: value}, and raises
    FieldGraphError when its inputs or params cannot make a field.
    """
    category = "Field"
    # True when build reads document state (objects, stored grids) or a file that can change
    # while the params stay equal; a graph that contains one is never reused as unchanged.
    reads_document = False

    def reads_outside(self, params):
        """True when a build with these params reads more than its inputs and params: such a node is
        built every time (`compile_field_graph`'s `built`). A type that does so with some params
        only says which."""
        return self.reads_document

    # False keeps the type out of the graph editor's add menu; saved graphs still build.
    in_add_menu = True
    # Names of input sockets that take any number of wires; build receives a list.
    multi_inputs = frozenset()
    # "analytic", "voxel", "input" (voxel when any wired SDF input is) or "param" (domain_for says).
    output_domain = "input"
    # FIELD input name -> "analytic" or "voxel" it accepts; a name not listed accepts "both".
    input_domains = {}

    def domain_for(self, params, document, _visited=None):
        """Output domain of a "param" node; the base answer is analytic."""
        return "analytic"

    def build(self, inputs, params, ctx):
        raise NotImplementedError
