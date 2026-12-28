# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/sdf/sdf/brush_shapes.py

The formulas of the built-in sculpt brushes: four primitives, and numpy shapes in brush space
[-0.5, 0.5]^3. +Z is the surface's outward normal, +X the stroke direction (a brush
with `follow` set). Each shape stays inside the box. `glsl_helpers` gives the same formulas as
GLSL: change a shape in both places (test_live_sculpt_strokes_gpu compares them).
"""
import functools

import numpy as np

from freecad.fields.core.sdf.sdf.voxel_field import SdfVoxelField

ROCK_SEED = 7
BARK_SEED = 11


def _to_sdf(implicit, resolution):
    """A distance grid from `implicit` (negative inside): first-order distance at the
    surface (value / gradient), then redistanced everywhere else."""
    spacing = 1.0 / (resolution - 1)
    gradient = np.gradient(implicit, spacing)
    magnitude = np.sqrt(sum(g * g for g in gradient))
    grid = SdfVoxelField(size=(1.0, 1.0, 1.0), resolution=(resolution,) * 3,
                         data=(implicit / np.clip(magnitude, 0.5, 4.0)).astype(np.float32))
    grid.redistance()
    return grid.data


def _crease(x, y, z):
    """A V blade long in X: tip 0.14 below the surface, shallower towards its ends."""
    depth = 0.14 * (1.0 - 0.6 * np.clip(x / 0.47, -1.0, 1.0) ** 2)
    angle = np.radians(35.0)
    wedge = np.abs(y) * np.cos(angle) - (z + depth) * np.sin(angle)
    return np.maximum.reduce([wedge, z - 0.25, np.abs(x) - 0.45])


def _clay_strip(x, y, z):
    """A rounded slab long in X, thin in Z."""
    round_r = 0.05
    qx = np.abs(x) - (0.45 - round_r)
    qy = np.abs(y) - (0.20 - round_r)
    qz = np.abs(z) - (0.07 - round_r)
    outside = np.sqrt(np.maximum(qx, 0) ** 2 + np.maximum(qy, 0) ** 2 + np.maximum(qz, 0) ** 2)
    return outside + np.minimum(np.maximum.reduce([qx, qy, qz]), 0) - round_r


def _flatten(x, y, z):
    """A wide slab standing on the surface plane z = 0: carving with it shaves what is above."""
    corner = 0.15
    qx = np.abs(x) - (0.45 - corner)
    qy = np.abs(y) - (0.45 - corner)
    side = np.hypot(np.maximum(qx, 0), np.maximum(qy, 0)) + np.minimum(np.maximum(qx, qy), 0) - corner
    return np.maximum.reduce([side, -z, z - 0.40])


def _scale(x, y, z):
    """A shield-shaped scale, domed, raised towards its tip at +X."""
    half_length = 0.45
    u = np.clip(x / half_length, -1.0, 1.0)
    width = 0.38 * np.where(u < 0, np.sqrt(np.maximum(1.0 - u * u, 0.0)), 1.0 - u * u)
    outline = np.maximum(np.abs(y) - width, np.abs(x) - half_length)
    top = 0.015 + 0.17 * np.clip((x + 0.45) / 0.85, 0.0, 1.0) - 0.09 * (y / 0.38) ** 2
    return np.maximum.reduce([outline, z - top, -0.10 - z])


@functools.lru_cache(maxsize=None)
def _rock_planes():
    """(20, 4): the unit normal and offset of each half-space of the Rock brush."""
    rng = np.random.default_rng(ROCK_SEED)
    count = 20
    k = np.arange(count) + 0.5
    polar = np.arccos(1.0 - 2.0 * k / count)
    turn = np.pi * (1.0 + 5.0 ** 0.5) * k
    normals = np.column_stack((np.sin(polar) * np.cos(turn), np.sin(polar) * np.sin(turn), np.cos(polar)))
    normals += rng.uniform(-0.25, 0.25, normals.shape)
    normals /= np.linalg.norm(normals, axis=1)[:, None]
    return np.column_stack((normals, rng.uniform(0.22, 0.36, count)))


def _rock(x, y, z):
    """A chipped lump: the intersection of 20 random half-spaces."""
    planes = [x * n[0] + y * n[1] + z * n[2] - n[3] for n in _rock_planes()]
    planes.append(np.maximum.reduce([np.abs(x), np.abs(y), np.abs(z)]) - 0.45)
    return np.maximum.reduce(planes)


def _stud(x, y, z):
    """A low dome on a flat rim."""
    rim = np.maximum.reduce([np.hypot(x, y) - 0.45, z - 0.045, -0.10 - z])
    base_r, height = 0.30, 0.24
    sphere_r = (base_r ** 2 + height ** 2) / (2.0 * height)
    dome = np.sqrt(x * x + y * y + (z - (height + 0.02 - sphere_r)) ** 2) - sphere_r
    return np.minimum(rim, np.maximum(dome, -0.10 - z))


def _bark_phases():
    return np.random.default_rng(BARK_SEED).uniform(0.0, 2.0 * np.pi, 9)


def _bark(x, y, z):
    """A ragged ridge long in X with three wandering grooves."""
    phase = _bark_phases()
    half_width = 0.28 + 0.035 * np.sin(17.0 * x + phase[0]) + 0.02 * np.sin(41.0 * x + phase[1])
    envelope = np.sqrt(np.clip(1.0 - (y / half_width) ** 2, 0.0, 1.0))
    top = 0.19 * envelope * (1.0 - 0.45 * np.clip(x / 0.46, -1.0, 1.0) ** 6)
    top = top + 0.022 * np.sin(23.0 * x + phase[2]) * np.sin(31.0 * y + phase[3])
    for i, offset in enumerate((-0.14, 0.01, 0.15)):
        line = offset + 0.035 * np.sin(11.0 * x + phase[4 + i]) + 0.015 * np.sin(29.0 * x + phase[5 + i])
        top = top - 0.11 * np.clip(1.0 - np.abs(y - line) / 0.045, 0.0, 1.0)
    return np.maximum.reduce([z - top, -0.10 - z, np.abs(y) - half_width, np.abs(x) - 0.46])


def _leaf(x, y, z):
    """A leaf pointed at its tip (+X), with a raised midrib."""
    half_length = 0.46
    u = np.clip(x / half_length, -1.0, 1.0)
    width = 0.27 * np.maximum(1.0 - u * u, 0.0) * (1.0 - 0.3 * u)
    outline = np.maximum(np.abs(y) - width, np.abs(x) - half_length)
    across = np.clip(np.abs(y) / np.maximum(width, 1e-3), 0.0, 1.0)
    top = 0.03 + 0.05 * across ** 2 + 0.05 * np.exp(-(y / 0.022) ** 2) * (1.0 - 0.6 * np.abs(u))
    return np.maximum.reduce([outline, z - top, -0.05 - z])


SHAPES = {
    "Crease": _crease,
    "Clay Strip": _clay_strip,
    "Flatten": _flatten,
    "Scale": _scale,
    "Rock": _rock,
    "Stud": _stud,
    "Bark": _bark,
    "Leaf": _leaf,
}


def primitive(name, width=1.0):
    """The primitive that brush `name` is, in a box `width` wide about the origin, or None."""
    import FreeCAD
    V, w = FreeCAD.Vector, float(width)
    if name == "Sphere":
        from freecad.fields.core.sdf.sdf.sphere import SdfSphereField
        return SdfSphereField(V(0, 0, 0), 0.25 * w)     # a radius of half the brush's, at size 0.5
    if name == "Cube":
        from freecad.fields.core.sdf.sdf.box import SdfBoxField
        return SdfBoxField(V(0, 0, 0), V(w, w, w))
    if name == "Cylinder":
        from freecad.fields.core.sdf.sdf.cylinder import SdfCylinderField
        return SdfCylinderField(V(0, 0, -0.5 * w), V(0, 0, 1), 0.5 * w, w)
    if name == "Torus":
        from freecad.fields.core.sdf.sdf.torus import SdfTorusField
        return SdfTorusField(V(0, 0, 0), 0.35 * w, 0.15 * w)
    return None


#: The built-in brushes that are primitives, and all of them.
PRIMITIVES = ("Sphere", "Cube", "Cylinder", "Torus")
BUILTIN_SHAPES = PRIMITIVES + tuple(SHAPES)
#: Those whose strokes are lofted unless asked otherwise; the others are a row of things.
LOFTED = PRIMITIVES + ("Crease", "Clay Strip", "Flatten")


#: Step of the differences that turn a shape's value into a distance, in box widths.
_SLOPE_STEP = 1e-3


def distance(name, points):
    """Distance to built-in shape `name` at `points` (N, 3) in brush space, from its formula: exact
    for a primitive, first-order (value / gradient) for the others, and there at least the
    distance to the ball round the shape (`circumradius`)."""
    solid = primitive(name)
    if solid is not None:
        return np.asarray(solid.evaluate_grid(points), dtype=np.float64)
    shape, h = SHAPES[name], _SLOPE_STEP
    x, y, z = np.asarray(points, dtype=np.float64).T
    here = shape(x, y, z)
    slope = [(shape(x + h * a, y + h * b, z + h * c) - here) / h for a, b, c in np.eye(3)]
    near = here / np.clip(np.sqrt(sum(s * s for s in slope)), 0.5, 4.0)
    return np.maximum(near, np.sqrt(x * x + y * y + z * z) - circumradius(name))


#: Radius of a ball about the box's middle that holds each shape, in box widths.
_CIRCUMRADIUS = {"Sphere": 0.25, "Cube": 0.75 ** 0.5, "Cylinder": 0.5 ** 0.5, "Torus": 0.5,
                 "Crease": 0.576, "Clay Strip": 0.498, "Flatten": 0.715, "Scale": 0.497,
                 "Rock": 0.411, "Stud": 0.487, "Bark": 0.585, "Leaf": 0.483}


def circumradius(name):
    """Radius of a ball about the box's middle that holds shape `name`, in box widths."""
    return _CIRCUMRADIUS[name]


_GLSL_PRIMITIVES = {
    "Sphere": "return length(p) - 0.25;",
    "Cube": """vec3 q = abs(p) - 0.5;
    return length(max(q, 0.0)) + min(max(q.x, max(q.y, q.z)), 0.0);""",
    "Cylinder": """vec2 q = vec2(length(p.xy), abs(p.z)) - 0.5;
    return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0);""",
    "Torus": "return length(vec2(length(p.xy) - 0.35, p.z)) - 0.15;",
}

_GLSL_SHAPES = {
    "Crease": """float u = clamp(p.x / 0.47, -1.0, 1.0);
    float depth = 0.14 * (1.0 - 0.6 * u * u);
    float wedge = abs(p.y) * 0.8191520443 - (p.z + depth) * 0.5735764364;
    return max(wedge, max(p.z - 0.25, abs(p.x) - 0.45));""",
    "Clay Strip": """vec3 q = abs(p) - vec3(0.40, 0.15, 0.02);
    return length(max(q, 0.0)) + min(max(q.x, max(q.y, q.z)), 0.0) - 0.05;""",
    "Flatten": """vec2 q = abs(p.xy) - 0.30;
    float side = length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - 0.15;
    return max(side, max(-p.z, p.z - 0.40));""",
    "Scale": """float u = clamp(p.x / 0.45, -1.0, 1.0);
    float width = 0.38 * (u < 0.0 ? sqrt(max(1.0 - u * u, 0.0)) : 1.0 - u * u);
    float outline = max(abs(p.y) - width, abs(p.x) - 0.45);
    float across = p.y / 0.38;
    float top = 0.015 + 0.17 * clamp((p.x + 0.45) / 0.85, 0.0, 1.0) - 0.09 * across * across;
    return max(outline, max(p.z - top, -0.10 - p.z));""",
    "Rock": """vec3 a = abs(p);
    float d = max(a.x, max(a.y, a.z)) - 0.45;
    for (int i = 0; i < 20; ++i) d = max(d, dot(p, brush_rock_planes[i].xyz) - brush_rock_planes[i].w);
    return d;""",
    "Stud": """float r = length(p.xy);
    float rim = max(r - 0.45, max(p.z - 0.045, -0.10 - p.z));
    float dome = length(vec3(p.xy, p.z - (0.26 - 0.3075))) - 0.3075;
    return min(rim, max(dome, -0.10 - p.z));""",
    "Bark": """float ph[9] = float[9]({phases});
    float half_width = 0.28 + 0.035 * sin(17.0 * p.x + ph[0]) + 0.02 * sin(41.0 * p.x + ph[1]);
    float across = p.y / half_width, u = clamp(p.x / 0.46, -1.0, 1.0), u2 = u * u;
    float top = 0.19 * sqrt(clamp(1.0 - across * across, 0.0, 1.0)) * (1.0 - 0.45 * u2 * u2 * u2);
    top += 0.022 * sin(23.0 * p.x + ph[2]) * sin(31.0 * p.y + ph[3]);
    float offs[3] = float[3](-0.14, 0.01, 0.15);
    for (int i = 0; i < 3; ++i) {
        float line = offs[i] + 0.035 * sin(11.0 * p.x + ph[4 + i]) + 0.015 * sin(29.0 * p.x + ph[5 + i]);
        top -= 0.11 * clamp(1.0 - abs(p.y - line) / 0.045, 0.0, 1.0);
    }
    return max(max(p.z - top, -0.10 - p.z), max(abs(p.y) - half_width, abs(p.x) - 0.46));""",
    "Leaf": """float u = clamp(p.x / 0.46, -1.0, 1.0);
    float width = 0.27 * max(1.0 - u * u, 0.0) * (1.0 - 0.3 * u);
    float outline = max(abs(p.y) - width, abs(p.x) - 0.46);
    float across = clamp(abs(p.y) / max(width, 1e-3), 0.0, 1.0), rib = p.y / 0.022;
    float top = 0.03 + 0.05 * across * across + 0.05 * exp(-rib * rib) * (1.0 - 0.6 * abs(u));
    return max(outline, max(p.z - top, -0.05 - p.z));""",
}


def glsl_name(name):
    """The GLSL function `float f(vec3 p)` that is `distance(name, p)`."""
    return "brush_" + name.lower().replace(" ", "_")


def add_glsl(ctx, name):
    """Give `ctx` (a GlslContext) the function `glsl_name(name)`, and return that name."""
    fn = glsl_name(name)
    if name in _GLSL_PRIMITIVES:
        ctx.add_custom_helper(fn, f"\nfloat {fn}(vec3 p) {{\n    {_GLSL_PRIMITIVES[name]}\n}}\n")
        return fn
    body, before = _GLSL_SHAPES[name], ""
    if name == "Bark":
        body = body.replace("{phases}", ", ".join(f"{v:.9g}" for v in _bark_phases()))
    if name == "Rock":
        rows = ", ".join("vec4(" + ", ".join(f"{v:.9f}" for v in n) + ")" for n in _rock_planes())
        before = f"const vec4 brush_rock_planes[20] = vec4[20]({rows});\n"
    # The slope is taken in a loop: four calls written out would be four copies of the shape.
    ctx.add_custom_helper(fn, f"""
{before}float {fn}_shape(vec3 p) {{
    {body}
}}
float {fn}(vec3 p) {{
    float d = 0.0, g = 0.0;
    for (int i = 0; i < 4; ++i) {{
        float s = {fn}_shape(p + {_SLOPE_STEP} * vec3(i == 1, i == 2, i == 3));
        if (i == 0) d = s;
        else g += (s - d) * (s - d);
    }}
    return max(d / clamp(sqrt(g) / {_SLOPE_STEP}, 0.5, 4.0), length(p) - {circumradius(name):.7f});
}}
""")
    return fn


@functools.lru_cache(maxsize=None)
def _cached_data(name, resolution):
    axis = np.linspace(-0.5, 0.5, resolution)
    x, y, z = np.meshgrid(axis, axis, axis, indexing="ij")
    return _to_sdf(SHAPES[name](x, y, z), resolution)


def shape_grid(name, resolution):
    """The unit-box SdfVoxelField of built-in shape `name`."""
    solid = primitive(name)
    if solid is not None:
        return SdfVoxelField.from_field(solid, size=(1.0, 1.0, 1.0), resolution=(resolution,) * 3)
    return SdfVoxelField(size=(1.0, 1.0, 1.0), resolution=(resolution,) * 3,
                         data=_cached_data(name, int(resolution)).copy())
