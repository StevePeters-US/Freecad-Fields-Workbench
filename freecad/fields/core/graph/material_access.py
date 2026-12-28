# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.material_access

Materials by name. A shape's `material` param names either a built-in
(`studio_light.PRESET_NAMES`) or, as `mat:<object Name>`, a Material of its document: an object
whose `MaterialGraphJson` gives shapes their look (`material_nodes`).
"""
import functools
import json

from freecad.fields.core.graph.material_nodes import (
    OUTPUT_TYPE, MaterialOutputNode, about_color, compile_text, image_paths, linear)
from freecad.fields.core.render.material_images import find_image
from freecad.fields.core.sdf.sdf.heightmap import resolve_heightmap_path
from freecad.fields.core.render.studio_light import (
    MATERIALS, PRESET_NAMES, READOUTS, Material, base_color_srgb)

GRAPH_PROPERTY = "MaterialGraphJson"
PREFIX = "mat:"


def is_material(obj):
    """True for a Material object."""
    return isinstance(getattr(obj, GRAPH_PROPERTY, None), str)


def material_ref(obj):
    """What a shape's `material` param holds to name Material `obj`."""
    return PREFIX + obj.Name


def materials(doc):
    """The Material objects of `doc`, oldest first."""
    return [o for o in getattr(doc, "Objects", ()) if is_material(o)]


def material_object(doc, name):
    """The Material a `material` param's text names, or None."""
    if doc is None or not isinstance(name, str) or not name.startswith(PREFIX):
        return None
    obj = doc.getObject(name[len(PREFIX):])
    return obj if obj is not None and is_material(obj) else None


@functools.lru_cache(maxsize=64)
def _image_paths(text):
    try:
        return image_paths(json.loads(text))
    except ValueError:
        return ()


@functools.lru_cache(maxsize=64)
def _compiled(text, images):
    """`images`: (stored path, ImageRef or None) pairs."""
    return compile_text(text, dict(images).get)


def material_program(obj):
    """(MaterialProgram or None, error text) of Material `obj`, from its graph and its pictures
    as they are now. A picture that can't be opened gives an error and a program."""
    text, doc = getattr(obj, GRAPH_PROPERTY, ""), getattr(obj, "Document", None)
    return _compiled(text, tuple((p, find_image(resolve_heightmap_path(p, doc)))
                                 for p in _image_paths(text)))


@functools.lru_cache(maxsize=64)
def _output(text):
    """(params of the Material Output, the inputs of it that are wired, about its colour)."""
    params, wired = dict(MaterialOutputNode().default_params), frozenset()
    try:
        graph = json.loads(text)
        nodes = {n["id"]: n for n in graph["nodes"]}
        node = next(n for n in nodes.values() if n["type"] == OUTPUT_TYPE)
        params.update(node.get("params") or {})
        into = {w["to_socket"]: w["from_node"] for w in graph["wires"] if w["to_node"] == node["id"]}
        wired = frozenset(into)
        color = params["color"]
        if into.get("Color") in nodes:
            color = about_color(nodes, graph["wires"], into["Color"], color)
        return params, wired, tuple(float(c) for c in color[:3])
    except (ValueError, KeyError, StopIteration, TypeError, ZeroDivisionError):
        return params, wired, (0.8, 0.8, 0.8)


def output_params(obj):
    """(params, wired inputs) of Material `obj`'s Material Output: a wired input's number or
    colour on the card is not used."""
    params, wired, _color = _output(getattr(obj, GRAPH_PROPERTY, ""))
    return dict(params), wired


def with_output(graph, **values):
    """Put each of `values` that is not None on the Material Output of `graph` (a dict, changed
    in place and returned): color and color_subsurface (three numbers, 0-1), light, and the
    numbers roughness, metallic, subsurface, subsurface_depth."""
    out = next((n for n in graph.get("nodes", ()) if n.get("type") == OUTPUT_TYPE), None)
    for key, value in values.items():
        if value is not None and out is not None:
            out.setdefault("params", {})[key] = (
                [float(c) for c in value[:3]] if key.startswith("color") else
                value if key == "light" else float(value))
    return graph


def material_preview(obj):
    """About how Material `obj` looks, as a `studio_light.Material`: for thumbnails."""
    params, _wired, color = _output(getattr(obj, GRAPH_PROPERTY, ""))
    try:
        return Material(params["light"], linear(color), float(params["metallic"]),
                        float(params["roughness"]), MATERIALS["studio"].specular)
    except (ValueError, TypeError):
        return MATERIALS["studio"]


def mean_color(doc, name):
    """About the (r, g, b) material `name` of `doc` shows, 0-1 as a colour picker gives it, for
    swatches; None for a name nothing has."""
    if name in MATERIALS:
        return base_color_srgb(MATERIALS[name])
    if name in READOUTS:
        return (0.6, 0.6, 0.6)
    obj = material_object(doc, name)
    return None if obj is None else _output(getattr(obj, GRAPH_PROPERTY, ""))[2]


def material_choices(doc):
    """[(shown name, `material` param value)] for every material of `doc` a list offers: its
    Material objects, then the built-ins."""
    return [(o.Label, material_ref(o)) for o in materials(doc)] + [(n, n) for n in PRESET_NAMES]
