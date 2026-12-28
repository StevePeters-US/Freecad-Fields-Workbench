# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.material_nodes

The nodes of a Material's own graph, and its compiler.

A Material is a document object (`objects/fld_material_object.py`) whose graph gives a shape
its colour, roughness, metallic and bump. It is computed for every pixel while drawing, not
baked: the graph compiles to a short program (`MaterialProgram`), rows of numbers that the
renderer's constant shader interprets (`render/material_vm.py`). So no edit of a material
ever compiles a shader or bakes a volume.

Noise 2D / Noise 3D are the shape graph's own nodes, in the same millimetres, sampled in the
shape's own frame.
"""
import json
from dataclasses import dataclass

import numpy as np

from freecad.fields.core.gui.node_editor.nodes.base import SocketDef, SocketType
from freecad.fields.core.graph.field_node import FieldGraphContext, FieldGraphError, FieldNode
from freecad.fields.core.render import material_vm as vm
from freecad.fields.core.render.studio_light import LIGHTING_NAMES

MATERIAL_NODE_REGISTRY = {}
OUTPUT_TYPE = "material_output"

MIX_MODES = ("Mix", "Multiply", "Add", "Screen", "Darken", "Lighten")
MATH_OPERATIONS = ("Add", "Subtract", "Multiply", "Divide", "Minimum", "Maximum", "Power",
                   "Sine", "Fraction", "Absolute", "Smooth Step", "Greater Than")


@dataclass(frozen=True)
class MaterialProgram:
    """`rows` is (n, 4) float32: what `material_vm` interprets. `light` names the studio the
    unlit view shows it in. `key` identifies the program in the renderer's table. `images` are
    (row whose second number takes the picture's texture layer, ImageRef) pairs."""
    rows: np.ndarray
    light: str
    key: bytes
    images: tuple = ()

    @property
    def is_clear(self):
        """True when light goes through somewhere: a transmission, or one that is wired."""
        _finest, amount, wired, _ior = self.rows[len(self.rows) - vm.OUT_VECS + 4]
        return bool(amount > 0.0 or wired >= 0.0)

    @property
    def edge_width(self):
        """How far, in mm, the wear on the edges reaches; 0 when nothing asks where the edges are."""
        return float(self.rows[len(self.rows) - vm.OUT_VECS + 5][1])


def _register(cls):
    MATERIAL_NODE_REGISTRY[cls.node_type] = cls
    return cls


class MaterialNode(FieldNode):
    """A node of a material graph: `emit(asm, inputs, params)` appends its instructions and
    returns {output name: register}. `inputs` holds, per socket, a register or None (a list of
    registers for a socket in `multi_inputs`)."""
    output_domain = "analytic"
    #: {param: names to pick from, or a function of the params returning them}
    choices = {}
    #: {input: the param that stands in for it while it is not wired}: the card shows the two as
    #: one row, the box beside the socket, and the box goes when a wire comes.
    inline = {}
    #: {param: its name on the card}, where that is not the key itself
    labels = {}

    @staticmethod
    def unused_params(params, wired=()):
        """The params that do nothing with the others, and with the inputs `wired`, as they are:
        the card hides their rows."""
        return ()

    def build(self, inputs, params, ctx):
        raise FieldGraphError(f"{self.title} works in a material's graph only")

    def emit(self, asm, inputs, params):
        raise NotImplementedError


def _number(params, key, title):
    v = params[key]
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise FieldGraphError(f"{title}: {key} must be a number, got {v!r}")
    return float(v)


def _choice(params, key, names, title):
    if params[key] not in names:
        raise FieldGraphError(f"{title}: unknown {key} {params[key]!r}")
    return names.index(params[key])


def linear(color, title="Material"):
    """A colour-picker (sRGB, 0-1) colour as linear light."""
    if not isinstance(color, (list, tuple)) or len(color) not in (3, 4) or not all(
            isinstance(c, (int, float)) and not isinstance(c, bool) for c in color):
        raise FieldGraphError(f"{title}: a color must be three numbers from 0 to 1, got {color!r}")
    c = np.clip(np.asarray(color[:3], dtype=np.float64), 0.0, 1.0)
    return tuple(float(v) for v in np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4))


class _NoiseEmitter:
    """Compiles the shape graph's own noise node: its build checks the params."""

    def __init__(self, cls):
        self.node = cls()

    def emit(self, asm, inputs, params, wanted):
        fields = self.node.build({}, params, FieldGraphContext())
        shift, mapping = inputs.get("Shift"), _mapping(inputs, self.node.title)
        return {name: asm.noise(fields[name], shift, mapping) for name in wanted}


_MAPPING_DOC = ("Where on the shape the pattern sits: wire a Mapping node to move, turn or stretch it.\n"
                "Not wired: the shape's own position, in mm from its origin.")


def _mapping(inputs, title):
    """The `vm.Mapping` wired into a node's Mapping input; the shape's own position without one."""
    m = inputs.get("Mapping")
    if m is None:
        return vm.Mapping()
    if not isinstance(m, vm.Mapping):
        raise FieldGraphError(f"{title}: Mapping takes a Mapping node")
    return m


def _three(params, key, title):
    v = params[key]
    if not isinstance(v, (list, tuple)) or len(v) != 3 or not all(
            isinstance(c, (int, float)) and not isinstance(c, bool) for c in v):
        raise FieldGraphError(f"{title}: {key} must be three numbers, got {v!r}")
    return [float(c) for c in v]


@_register
class MappingNode(MaterialNode):
    node_type = "mapping"
    title = "Mapping"
    category = "Input"
    doc = ("Places a pattern on the shape: a picture or a noise.\n"
           "Wire it into the Mapping of an Image Texture or a Noise; one Mapping can feed several, "
           "which then stay together. It starts at the shape's own origin and axes.\n"
           "Location moves the pattern, in mm. Rotation turns it, in degrees about X, then Y, "
           "then Z. Scale makes it larger: 2 is twice the size, and different numbers stretch it.\n"
           "Wire Random per Copy into Location to place it differently on every copy of an Array.")
    inline = {"Location": "location"}

    def __init__(self):
        super().__init__()
        self.inputs = [
            SocketDef("Mapping", SocketType.TRANSFORM, None,
                      "Another Mapping this one adds to. Not wired: the shape's own position."),
            SocketDef("Location", SocketType.VECTOR, None, "Moves the pattern, in mm, instead of the boxes.")]
        self.outputs = [SocketDef("Mapping", SocketType.TRANSFORM, None)]
        self.default_params = {"location": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0],
                               "scale": [1.0, 1.0, 1.0]}

    def emit(self, asm, inputs, params):
        location, rotation, scale = (_three(params, k, self.title)
                                     for k in ("location", "rotation", "scale"))
        if min(scale) <= 0.0:
            raise FieldGraphError("Mapping: Scale must be more than 0")
        return {"Mapping": _mapping(inputs, self.title).then(asm, location, rotation, scale,
                                                             inputs.get("Location"))}


@_register
class RandomPerCopyMaterialNode(MaterialNode):
    node_type = "random_per_copy"
    title = "Random per Copy"
    category = "Input"
    doc = ("Another random number for every copy of an Array.\n"
           "Wire Vector into the Shift of a Noise node so that no two copies show the same "
           "grain, or Value into the Shift of a Color Ramp for a shade of its own.")

    def __init__(self):
        super().__init__()
        self.outputs = [SocketDef("Value", SocketType.VALUE, None),
                        SocketDef("Vector", SocketType.VECTOR, None)]
        self.default_params = {"seed": 0, "min": 0.0, "max": 1000.0}

    def emit(self, asm, inputs, params):
        lo, hi = (_number(params, k, self.title) for k in ("min", "max"))
        seed = _number(params, "seed", self.title)
        return {"Value": asm.row(vm.OP_RANDOM, 0, 0, 0, (lo, hi, seed, 0)),
                "Vector": asm.row(vm.OP_RANDOM, 0, 0, 1, (lo, hi, seed, 0))}


@_register
class ColorNode(MaterialNode):
    node_type = "color"
    title = "Color"
    category = "Input"
    doc = "One color."

    def __init__(self):
        super().__init__()
        self.outputs = [SocketDef("Color", SocketType.COLOR, None)]
        self.default_params = {"color": [0.8, 0.8, 0.8]}

    def emit(self, asm, inputs, params):
        return {"Color": asm.row(vm.OP_CONST, 0, 0, 0, (*linear(params["color"], self.title), 0))}


@_register
class ValueNode(MaterialNode):
    node_type = "value"
    title = "Value"
    category = "Input"
    doc = "One number."

    def __init__(self):
        super().__init__()
        self.outputs = [SocketDef("Value", SocketType.VALUE, None)]
        self.default_params = {"value": 1.0}

    def emit(self, asm, inputs, params):
        v = _number(params, "value", self.title)
        return {"Value": asm.row(vm.OP_CONST, 0, 0, 0, (v, v, v, 0))}


#: Per axis, the picture's right, its up and the axis itself, for someone who looks at the shape
#: from that side (-Y is FreeCAD's front). A Box and a Cylinder stand on the third.
_FRAMES = {"X": ((0, 1, 0), (0, 0, 1), (1, 0, 0)),
           "Y": ((-1, 0, 0), (0, 0, 1), (0, 1, 0)),
           "Z": ((1, 0, 0), (0, 1, 0), (0, 0, 1)),
           "-X": ((0, -1, 0), (0, 0, 1), (-1, 0, 0)),
           "-Y": ((1, 0, 0), (0, 0, 1), (0, -1, 0)),
           "-Z": ((1, 0, 0), (0, -1, 0), (0, 0, -1))}


@_register
class ImageTextureNode(MaterialNode):
    node_type = "image_texture"
    title = "Image Texture"
    category = "Input"
    choices = {"projection": vm.PROJECTIONS, "axis": tuple(_FRAMES), "repeat": vm.REPEATS}
    doc = ("A picture laid on the shape, in mm.\n"
           "Projection says how. Box: from all six sides, blended where they meet; fits any shape. "
           "Flat: from one side, for a label or a decal. Cylinder and Sphere: wrapped around, "
           "Around times.\n"
           "Axis is up for a Box, the side a Flat picture is on (-Y is the front), and what a Cylinder or Sphere "
           "turns around. Size is the width of the picture; Turn rotates it in its own plane.\n"
           "To move, turn or stretch the whole projection, wire a Mapping node into Mapping. Without one the "
           "middle of the picture is at the shape's origin.\n"
           "Color is for the color; Value, how light the picture is, for Roughness, Metallic, Bump "
           "or Subsurface. Alpha, and with it Value, is 0 where the picture is see-through, and beyond its edge with "
           "Repeat on Once: wire it into the Factor of Mix Color.")
    labels = {"size": "Size (mm)", "rotation": "Turn"}

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Mapping", SocketType.TRANSFORM, None, _MAPPING_DOC)]
        self.outputs = [SocketDef("Color", SocketType.COLOR, None),
                        SocketDef("Value", SocketType.VALUE, None),
                        SocketDef("Alpha", SocketType.VALUE, None)]
        self.default_params = {"image_path": "", "projection": "Box", "axis": "Z", "size": 50.0,
                               "rotation": 0.0, "repeat": "Tile", "around": 1, "blend": 0.2}

    @staticmethod
    def unused_params(params, wired=()):
        kind = params.get("projection", "Box")
        return {"Box": ("around",), "Flat": ("around", "blend"), "Sphere": ("blend",)}.get(kind, ())

    def emit(self, asm, inputs, params):
        num = lambda k: _number(params, k, self.title)
        for key, names in self.choices.items():
            _choice(params, key, names, self.title)
        size, around = num("size"), int(num("around"))
        if size <= 0.0:
            raise FieldGraphError("Image Texture: Size must be more than 0")
        if around < 1:
            raise FieldGraphError("Image Texture: Around must be 1 or more")
        frame = [(*row, 0.0) for row in _FRAMES[params["axis"]]]
        ref, mapping = asm.find_image(params["image_path"]), _mapping(inputs, self.title)
        tile = (size, size * ref.height / ref.width if ref is not None else size)
        return {name: asm.image(ref, name, mapping, frame, tile, num("blend"),
                                params["projection"], params["repeat"], around,
                                float(np.radians(num("rotation"))))
                for name in vm.IMAGE_CHANNELS if name in asm.wanted}


@_register
class PatternNode(MaterialNode):
    node_type = "pattern"
    title = "Pattern"
    category = "Input"
    choices = {"kind": vm.PATTERNS, "projection": vm.PROJECTIONS, "axis": tuple(_FRAMES)}
    doc = ("Bricks, tiles, planks, weave or scales, laid on the shape in mm like an Image Texture.\n"
           "Width and Height are the size of one piece; Joint is the gap between two, Bevel how wide "
           "their rounded rim is. Offset shifts every other row of bricks: 0 makes tiles.\n"
           "Value is 0 in a joint and 1 on top of a piece: wire it into Bump, or into a Color Ramp "
           "for the color. Random is another number from 0 to 1 for every piece: through a Color "
           "Ramp it gives each its own color, and times 1000 into the Shift of a Noise its own grain.\n"
           "Projection, Axis and Mapping work as for an Image Texture; Around is how many pieces go "
           "around a Cylinder or Sphere.")
    labels = {"width": "Width (mm)", "height": "Height (mm)", "joint": "Joint (mm)",
              "bevel": "Bevel (mm)", "rotation": "Turn"}

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Mapping", SocketType.TRANSFORM, None, _MAPPING_DOC)]
        self.outputs = [SocketDef("Value", SocketType.VALUE, None),
                        SocketDef("Random", SocketType.VALUE, None)]
        self.default_params = {"kind": "Bricks", "width": 20.0, "height": 8.0, "joint": 1.0, "bevel": 1.0,
                               "offset": 0.5, "seed": 0, "projection": "Box", "axis": "Z",
                               "rotation": 0.0, "around": 12, "blend": 0.1}

    @staticmethod
    def unused_params(params, wired=()):
        projection, kind = params.get("projection", "Box"), params.get("kind")
        out = {"Box": ("around",), "Flat": ("around", "blend"), "Sphere": ("blend",)}.get(projection, ())
        if kind != "Bricks":
            out += ("offset",)
        if kind == "Hexagons":
            out += ("height",)
        if kind == "Checker":
            out += ("joint", "bevel")
        return out

    def emit(self, asm, inputs, params):
        num = lambda k: _number(params, k, self.title)
        for key, names in self.choices.items():
            _choice(params, key, names, self.title)
        width, height, around = num("width"), num("height"), int(num("around"))
        if width <= 0.0 or height <= 0.0:
            raise FieldGraphError("Pattern: Width and Height must be more than 0")
        if around < 1:
            raise FieldGraphError("Pattern: Around must be 1 or more")
        frame = [(*row, 0.0) for row in _FRAMES[params["axis"]]]
        tile = (width, width if params["kind"] == "Hexagons" else height)
        return {name: asm.pattern(params["kind"], name, _mapping(inputs, self.title), frame, tile,
                                  max(num("joint"), 0.0), max(num("bevel"), 0.0), num("offset"),
                                  num("seed"), num("blend"), params["projection"], around,
                                  float(np.radians(num("rotation"))))
                for name in vm.PATTERN_CHANNELS if name in asm.wanted}


@_register
class SurfaceNode(MaterialNode):
    node_type = "surface"
    title = "Surface"
    category = "Input"
    doc = ("What the surface is like at each spot of the shape.\n"
           "X, Y and Z are where it is, in mm. Up is 1 where it faces up (the shape's own Z), 0 on a "
           "wall and -1 underneath: for moss, snow or dust on top.\n"
           "Edge is 1 on a sharp edge, 0 where it is flat and -1 in a corner: for worn edges, and "
           "dirt in the corners. Edge Width is how far it reaches, in mm.\n"
           "Wire them through a Color Ramp, or through Math on Smooth Step.")
    labels = {"edge_width": "Edge width (mm)"}

    def __init__(self):
        super().__init__()
        self.outputs = [SocketDef(n, SocketType.VALUE, None) for n in ("X", "Y", "Z", "Up", "Edge")]
        self.default_params = {"edge_width": 1.0}

    def emit(self, asm, inputs, params):
        out = {}
        if asm.wanted & {"X", "Y", "Z"}:
            point = asm.surface(0)
            out.update({n: asm.part(point, i) for i, n in enumerate("XYZ") if n in asm.wanted})
        if "Up" in asm.wanted:
            out["Up"] = asm.part(asm.surface(1), 2)
        if "Edge" in asm.wanted:
            width = _number(params, "edge_width", self.title)
            if width <= 0.0:
                raise FieldGraphError("Surface: Edge Width must be more than 0")
            if asm.edge_width not in (0.0, width):
                raise FieldGraphError("Surface: a material can have one Edge Width only")
            asm.edge_width = width
            out["Edge"] = asm.surface(2)
        return out


@_register
class RampMaterialNode(MaterialNode):
    node_type = "color_ramp"
    title = "Color Ramp"
    category = "Color"
    multi_inputs = frozenset(("Shift",))
    doc = ("Turns a value into a color.\n"
           "On the color bar, click to add a color, drag to move one, double-click to change it, "
           "and drag it off the bar to remove it. Min and Max are the values at the ends of the "
           "bar. Shift moves the color along the ramp (1 is the whole ramp) and takes several "
           "wires: a finer noise, or Random per Copy.")

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Value", SocketType.VALUE, None),
                       SocketDef("Shift", SocketType.VALUE, None)]
        self.outputs = [SocketDef("Color", SocketType.COLOR, None),
                        SocketDef("Value", SocketType.VALUE, None)]
        self.default_params = {"min": -1.0, "max": 1.0,
                               "stops": [[0.0, [0.25, 0.25, 0.25]], [1.0, [1.0, 1.0, 1.0]]]}

    def emit(self, asm, inputs, params):
        from freecad.fields.core.sdf.sdf.color_ramp import check_stops
        if inputs.get("Value") is None:
            raise FieldGraphError("Color Ramp: wire a Value")
        lo, hi = (_number(params, k, self.title) for k in ("min", "max"))
        if lo == hi:
            raise FieldGraphError("Color Ramp: Min and Max must differ")
        try:
            stops = check_stops(params["stops"])
        except ValueError as e:
            raise FieldGraphError(f"Color Ramp: {e}") from e
        # The bar's position: (value - min) / (max - min), plus every shift.
        t = asm.math("Subtract", inputs["Value"], None, b=lo)
        t = asm.math("Divide", t, None, b=hi - lo)
        for s in inputs.get("Shift") or ():
            t = asm.math("Add", t, s)
        data = [(*linear(rgb, self.title), pos) for pos, rgb in stops]
        data += [(0.0, 0.0, 0.0, 0.0)] * (vm.RAMP_STOPS - len(data))
        return {"Color": asm.row(vm.OP_RAMP, t, len(stops), 0, extra=data), "Value": t}


@_register
class MixColorNode(MaterialNode):
    node_type = "mix_color"
    title = "Mix Color"
    category = "Color"
    choices = {"mode": MIX_MODES}
    doc = ("Combines two colors.\n"
           "Factor 0 gives A, 1 the mode's full result. An input without a wire is what its box says.")
    inline = {"A": "color_a", "B": "color_b", "Factor": "factor"}

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("A", SocketType.COLOR, None), SocketDef("B", SocketType.COLOR, None),
                       SocketDef("Factor", SocketType.VALUE, None)]
        self.outputs = [SocketDef("Color", SocketType.COLOR, None)]
        self.default_params = {"mode": "Mix", "factor": 0.5, "color_a": [1.0, 1.0, 1.0],
                               "color_b": [0.0, 0.0, 0.0]}

    def emit(self, asm, inputs, params):
        mode = _choice(params, "mode", MIX_MODES, self.title)
        return {"Color": asm.row(
            vm.OP_MIX, asm.src(inputs.get("A")), asm.src(inputs.get("B")), asm.src(inputs.get("Factor")),
            (*linear(params["color_a"], self.title), mode), (*linear(params["color_b"], self.title), 0),
            (_number(params, "factor", self.title), 0, 0, 0))}


@_register
class MathNode(MaterialNode):
    node_type = "math"
    title = "Math"
    category = "Value"
    choices = {"operation": MATH_OPERATIONS}
    doc = ("Calculates with values.\n"
           "An input without a wire is what its box says. Smooth Step goes from 0 to 1 while Value "
           "goes from A to B, and only it uses B. Power is the size of Value raised to A.")
    inline = {"Value": "value", "A": "a", "B": "b"}

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Value", SocketType.VALUE, None), SocketDef("A", SocketType.VALUE, None),
                       SocketDef("B", SocketType.VALUE, None)]
        self.outputs = [SocketDef("Value", SocketType.VALUE, None)]
        self.default_params = {"operation": "Multiply", "value": 0.0, "a": 1.0, "b": 1.0}

    def emit(self, asm, inputs, params):
        _choice(params, "operation", MATH_OPERATIONS, self.title)
        v, a, b = (_number(params, k, self.title) for k in ("value", "a", "b"))
        return {"Value": asm.math(params["operation"], inputs.get("Value"), inputs.get("A"),
                                  inputs.get("B"), a=v, b=a, c=b)}


@_register
class ClampMaterialNode(MaterialNode):
    node_type = "clamp"
    title = "Clamp"
    category = "Value"
    doc = "Holds a value between Min and Max."

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Value", SocketType.VALUE, None)]
        self.outputs = [SocketDef("Value", SocketType.VALUE, None)]
        self.default_params = {"min": 0.0, "max": 1.0}

    def emit(self, asm, inputs, params):
        if inputs.get("Value") is None:
            raise FieldGraphError("Clamp: wire a Value")
        v = asm.math("Maximum", inputs["Value"], None, b=_number(params, "min", self.title))
        return {"Value": asm.math("Minimum", v, None, b=_number(params, "max", self.title))}


@_register
class MaterialOutputNode(MaterialNode):
    node_type = OUTPUT_TYPE
    title = "Material Output"
    category = "Output"
    in_add_menu = False
    choices = {"light": LIGHTING_NAMES}
    inline = {"Color": "color", "Roughness": "roughness", "Metallic": "metallic",
              "Subsurface": "subsurface", "Transmission": "transmission", "Emission": "color_emission"}
    labels = {"color_subsurface": "Subsurface color", "bump_height": "Bump height (mm)",
              "subsurface_depth": "Subsurface depth (mm)", "light": "Studio light",
              "ior": "Refraction", "transmission_depth": "Color depth (mm)",
              "emission_strength": "Glow strength"}
    doc = ("What the material looks like. Set each one in its box, or wire it.\n"
           "Roughness is 0 for a mirror and 1 for dull, Metallic 0 for plastic or wood and 1 for metal. "
           "Bump raises the light without changing the shape: wire a noise or a picture into it, "
           "and set how high 1 is.\n"
           "Subsurface, from 0 to 1, lets light into the shape and out again elsewhere: skin, wax, "
           "marble, leaves. It travels about Subsurface Depth, in mm; Subsurface Color says how far "
           "red, green and blue get of that. The lit view shows it fully.\n"
           "Transmission, from 0 to 1, lets you see through: glass, water, ice. Refraction bends the "
           "light (1.33 water, 1.5 glass, 2.4 diamond), Roughness frosts it, and light takes the Color "
           "on after Color Depth mm; 0 colors it at the surface. The lit view shows it, with the "
           "light it gathers in its shadow.\n"
           "Emission is light the shape gives off, times Glow Strength.\n"
           "Studio light is what the unlit view shows the material in; the lit view has its own.")

    def __init__(self):
        super().__init__()
        self.inputs = [SocketDef("Color", SocketType.COLOR, None),
                       SocketDef("Roughness", SocketType.VALUE, None),
                       SocketDef("Metallic", SocketType.VALUE, None),
                       SocketDef("Bump", SocketType.VALUE, None),
                       SocketDef("Subsurface", SocketType.VALUE, None),
                       SocketDef("Transmission", SocketType.VALUE, None),
                       SocketDef("Emission", SocketType.COLOR, None)]
        self.default_params = {"color": [0.8, 0.8, 0.8], "roughness": 0.5, "metallic": 0.0,
                               "bump_height": 0.1, "subsurface": 0.0,
                               "color_subsurface": [1.0, 0.4, 0.2], "subsurface_depth": 2.0,
                               "transmission": 0.0, "ior": 1.5, "transmission_depth": 10.0,
                               "color_emission": [0.0, 0.0, 0.0], "emission_strength": 1.0,
                               "light": LIGHTING_NAMES[0]}

    @staticmethod
    def unused_params(params, wired=()):
        out = () if "Bump" in wired else ("bump_height",)
        if "Subsurface" not in wired and not params.get("subsurface"):
            out += ("color_subsurface", "subsurface_depth")
        if "Transmission" not in wired and not params.get("transmission"):
            out += ("ior", "transmission_depth")
        if "Emission" not in wired and not any(params.get("color_emission") or ()):
            out += ("emission_strength",)
        return out

    def emit(self, asm, inputs, params):
        _choice(params, "light", LIGHTING_NAMES, self.title)
        num = lambda k: _number(params, k, self.title)
        depth = max(num("subsurface_depth"), 0.0)
        linear(params["color_subsurface"], self.title)      # refuses what is no colour
        travel = [depth * min(max(float(c), 0.0), 1.0) for c in params["color_subsurface"][:3]]
        if num("ior") < 1.0:
            raise FieldGraphError("Material Output: Refraction must be 1 or more")
        asm.row(vm.OP_OUT, asm.src(inputs.get("Color")), asm.src(inputs.get("Roughness")),
                asm.src(inputs.get("Metallic")),
                (*linear(params["color"], self.title), asm.src(inputs.get("Bump"))),
                (num("roughness"), num("metallic"), num("bump_height"), asm.src(inputs.get("Subsurface"))),
                (*travel, num("subsurface")),
                extra=[(asm.finest_picture(inputs.get("Bump")), num("transmission"),
                        asm.src(inputs.get("Transmission")), num("ior")),
                       (max(num("transmission_depth"), 0.0), asm.edge_width,
                        asm.src(inputs.get("Emission")), max(num("emission_strength"), 0.0)),
                       (*linear(params["color_emission"], self.title), 0), (0, 0, 0, 0)])
        return {}


def _noise_nodes():
    from freecad.fields.core.graph.field_nodes import Noise2DNode, Noise3DNode
    return Noise2DNode, Noise3DNode


def _mapped(cls):
    """The shape graph's noise node `cls` with a Mapping input. Its own Center, Direction and Roll,
    which say the same thing, show on the card only where a graph sets them."""
    places = ("center", "direction", "roll")

    class MappedNoise(cls):
        def __init__(self):
            super().__init__()
            self.inputs = [SocketDef("Mapping", SocketType.TRANSFORM, None, _MAPPING_DOC), *self.inputs]

        @staticmethod
        def unused_params(params, wired=()):
            default = cls().default_params
            return tuple(k for k in places if params.get(k) == default[k])

    MappedNoise.__name__ = MappedNoise.__qualname__ = "Mapped" + cls.__name__
    MappedNoise.doc = cls.doc.replace("Wire Value or Vector into Displace or Clamp.",
                                      "Wire a Mapping node into Mapping to move, turn or stretch it.")
    return MappedNoise


for _cls in _noise_nodes():
    MATERIAL_NODE_REGISTRY[_cls.node_type] = _mapped(_cls)


def default_graph():
    """A new material: grey, no pattern."""
    return {"nodes": [{"id": "out", "type": OUTPUT_TYPE,
                       "params": MaterialOutputNode().default_params, "pos": [300.0, 0.0]}],
            "wires": []}


def image_paths(graph):
    """The stored paths of the pictures a material `graph` (a dict) names, each once."""
    nodes = graph.get("nodes") if isinstance(graph, dict) else None
    paths = ((n.get("params") or {}).get("image_path") for n in nodes or ()
             if isinstance(n, dict) and n.get("type") == ImageTextureNode.node_type)
    return tuple(dict.fromkeys(str(p) for p in paths if p))


def about_color(nodes, wires, node_id, default, depth=16):
    """About the colour (sRGB) node `node_id` of `nodes` ({id: node}) gives a Color wired to it: a
    ramp's mean, the mean of what a Mix Color mixes, else its own. `depth` ends a loop of wires."""
    node = nodes[node_id]
    p = node.get("params") or {}
    if node.get("type") == RampMaterialNode.node_type and p.get("stops"):
        colors = [c for _pos, c in p["stops"]]
    elif node.get("type") == MixColorNode.node_type:
        p = {**MixColorNode().default_params, **p}
        colors = [p["color_a"], p["color_b"]]
        for w in wires:
            if w.get("to_node") == node_id and w.get("to_socket") in ("A", "B") and depth and w["from_node"] in nodes:
                at = "AB".index(w["to_socket"])
                colors[at] = about_color(nodes, wires, w["from_node"], colors[at], depth - 1)
    else:
        return p.get("color") or default
    return [sum(c[k] for c in colors) / len(colors) for k in range(3)]


def compile_material(graph, find_image=lambda path: None):
    """The MaterialProgram of a material `graph` (a dict). `find_image` gives the ImageRef
    (`render/material_images.py`) of a picture's stored path, or None: it then shows grey.

    Raises:
        FieldGraphError: the graph can't be computed; the text is shown to the user.
    """
    nodes = {n.get("id"): n for n in graph.get("nodes") or () if isinstance(n, dict)}
    outs = [n for n in nodes.values() if n.get("type") == OUTPUT_TYPE]
    if len(outs) != 1:
        raise FieldGraphError("The material needs exactly one Material Output node.")
    into, wanted = {}, {}
    for w in graph.get("wires") or ():
        if w.get("from_node") not in nodes or w.get("to_node") not in nodes:
            continue
        into.setdefault(w["to_node"], []).append(w)
        wanted.setdefault(w["from_node"], set()).add(w.get("from_socket"))
    asm = vm.Assembler()
    asm.find_image = find_image
    done, busy = {}, set()

    def visit(node_id):
        if node_id in done:
            return done[node_id]
        node = nodes[node_id]
        cls = MATERIAL_NODE_REGISTRY.get(node.get("type"))
        if cls is None:
            raise FieldGraphError(f"{node.get('type')!r} does not work in a material's graph")
        if node_id in busy:
            raise FieldGraphError(f"{cls.title}: the wires form a loop")
        busy.add(node_id)
        inputs = {}
        for w in into.get(node_id, ()):
            name = w.get("to_socket")
            outs = visit(w["from_node"])
            if w.get("from_socket") not in outs:
                raise FieldGraphError(f"{cls.title}: {name} is wired to nothing")
            reg = outs[w["from_socket"]]
            if name in cls.multi_inputs:
                inputs.setdefault(name, []).append(reg)
            else:
                inputs[name] = reg
        params = {**cls().default_params, **(node.get("params") or {})}
        if cls is MaterialOutputNode:       # what shadows through a clear shape take for its colour
            params["color"] = next((about_color(nodes, graph["wires"], w["from_node"], params["color"])
                                    for w in into.get(node_id, ()) if w.get("to_socket") == "Color"),
                                   params["color"])
        asm.wanted = wanted.get(node_id, set())
        if issubclass(cls, MaterialNode):
            done[node_id] = cls().emit(asm, inputs, params)
        else:
            done[node_id] = _NoiseEmitter(cls).emit(asm, inputs, params, asm.wanted)
        busy.discard(node_id)
        return done[node_id]

    visit(outs[0]["id"])
    rows = asm.table()
    params = {**MaterialOutputNode().default_params, **(outs[0].get("params") or {})}
    key = rows.tobytes() + (repr(asm.images).encode() if asm.images else b"")
    return MaterialProgram(rows, params["light"], key, asm.images)


def compile_text(text, find_image=lambda path: None):
    """(MaterialProgram or None, error text) of a stored graph; `find_image` as for
    `compile_material`."""
    try:
        graph = json.loads(text or "{}")
        if not isinstance(graph, dict):
            raise FieldGraphError("The material's graph is not a JSON object.")
        program = compile_material(graph, find_image)
        lost = [p for p in image_paths(graph) if find_image(p) is None]
        if lost:
            return program, f"Image Texture: can't open {', '.join(lost)}"
        used = {w.get("from_node") for w in graph.get("wires") or ()}
        empty = any(n.get("type") == ImageTextureNode.node_type and n.get("id") in used
                    and not (n.get("params") or {}).get("image_path") for n in graph["nodes"])
        return program, "Image Texture: choose an image" if empty else ""
    except ValueError as e:
        return None, f"The material's graph is not valid JSON: {e}"
    except FieldGraphError as e:
        return None, str(e)
