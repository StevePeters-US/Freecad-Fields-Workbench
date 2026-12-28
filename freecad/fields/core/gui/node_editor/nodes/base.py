# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.gui.node_editor.nodes.base

Socket types, socket definitions, and BaseNode.
"""


class SocketType:
    FLOAT = "float"   # 1D Scalar
    VEC2 = "vec2"     # 2D Vector
    VEC3 = "vec3"     # 3D Vector
    BOOL = "bool"     # Boolean Toggle
    FIELD = "field"   # An SdfField, built on the CPU (field graph only)
    CURVE = "curve"   # A CurveSet: world-space cubic Bezier splines (field graph only)
    POINTS = "points" # A PointSet: world-space points (field graph only)
    TRANSFORM = "transform"  # A TransformValue: an Affine (placement + per-axis scale) (field graph only)
    MATERIAL = "material"    # A MaterialValue: material name
    COLOR = "color"          # An RGBA 4-tuple, components 0-1
    SHAPE_2D = "shape_2d"    # A Shape2DValue: 2D geometry + workplane frame
    VALUE = "value"          # A ValueField giving a scalar per point (field graph only)
    VECTOR = "vector"        # A ValueField giving a vec3 per point, in frame axes (field graph only)


SOCKET_TYPE_NAMES = {
    SocketType.FLOAT: "1D Float",
    SocketType.VEC2: "2D Vector",
    SocketType.VEC3: "3D Vector",
    SocketType.BOOL: "Boolean",
    SocketType.FIELD: "Field",
    SocketType.CURVE: "Curve",
    SocketType.POINTS: "Points",
    SocketType.TRANSFORM: "Transform",
    SocketType.MATERIAL: "Material",
    SocketType.COLOR: "Color",
    SocketType.SHAPE_2D: "2D Shape",
    SocketType.VALUE: "Value",
    SocketType.VECTOR: "Vector",
}

SOCKET_TYPE_SHORT_LABELS = {
    SocketType.FLOAT: "1D",
    SocketType.VEC2: "2D",
    SocketType.VEC3: "3D",
    SocketType.BOOL: "Bool",
    SocketType.FIELD: "SDF",
    SocketType.CURVE: "Crv",
    SocketType.POINTS: "Pts",
    SocketType.SHAPE_2D: "2DS",
}   # SocketType.TRANSFORM is absent on purpose: no badge

# Sockets whose wires carry an object, not a GLSL value: each connects only to its own type.
OBJECT_SOCKET_TYPES = frozenset({SocketType.FIELD, SocketType.CURVE, SocketType.POINTS,
                                 SocketType.TRANSFORM, SocketType.MATERIAL, SocketType.COLOR,
                                 SocketType.SHAPE_2D, SocketType.VALUE, SocketType.VECTOR})


class SocketDef:
    def __init__(self, name, socket_type=SocketType.FLOAT, default_value=0.0, doc=""):
        self.name = name
        self.socket_type = socket_type
        self.default_value = default_value
        self.doc = doc

    def to_dict(self):
        return {
            "name": self.name,
            "type": self.socket_type,
            "default": self.default_value,
        }


class BaseNode:
    """Base definition for a node type in the graph editor."""
    node_type = "base"
    title = "Base Node"
    category = "General"
    doc = ""   # shown as the node card's tooltip; keep to a few short lines

    def __init__(self):
        self.inputs = []
        self.outputs = []
        self.default_params = {}
