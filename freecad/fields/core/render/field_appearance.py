# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Appearance of an SDF field, resolved from its FreeCAD document object.

Extracted from FldSceneVoxelRenderer unchanged. A label is
"<DocName>.<ObjName>"; every getter returns a documented default rather than
raising, because these are read on the render path.
"""
import functools
import json
from dataclasses import dataclass

import FreeCAD
from freecad.fields.core import fld_logger
from freecad.fields.core.render.render_label import object_label

DEFAULT_ADDITIVE_COLOR    = (1.0, 0.5, 0.0)
# Was DEFAULT_SUBTRACTIVE_COLOR. Subtractive shapes are no longer recoloured;
# this is the default crosshatch colour, and fld_settings.get_hatch_color()
# defaults to exactly this triple. Change both together.
DEFAULT_HATCH_COLOR       = (0.3, 0.5, 1.0)
# Magenta: it is not near orange (the default body), not near the hatch blue, and
# not near the grey of an unlit background, so a selection outline reads against
# whatever colour the user gives an object. This is the value written into
# ViewObject.SelectionColor when FldViewProvider.attach creates the property, and
# it is the ONLY place the default lives -- nothing re-derives it at render time.
DEFAULT_SELECTION_COLOR   = (1.0, 0.0, 1.0)
#: The built-in material of a surface that names none, or one that is gone: grey.
DEFAULT_MATERIAL          = "studio"


def apply_default_view_settings(view_object, shape_color):
    """Visible, `shape_color`-tinted, shaded -- the default a newly-created
    object's ViewObject gets. Shared by object-creation factories (e.g. in
    `fld_voxel_field.py`); the `FreeCAD.GuiUp` guard and try/except around the call are left
    at each call site since their logging context (which factory failed) differs.
    """
    view_object.Visibility = True
    view_object.ShapeColor = shape_color
    view_object.DisplayMode = "Shaded"


#: Object-name half of the render label a primitive's creation stages draw under
#: (`<Doc>.FieldsCreationPreview`). No document object has it.
CREATION_PREVIEW_NAME = "FieldsCreationPreview"


def _is_creation_preview(label):
    """True when `label` names the creation preview of a document (`<Doc>.FieldsCreationPreview`)."""
    parts = object_label(label).split(".", 1)
    return len(parts) == 2 and parts[1] == CREATION_PREVIEW_NAME


@dataclass(frozen=True)
class SurfaceLook:
    """What a surface is made of, for both views. `color` (linear light, the tint included)
    multiplies the program's colour when there is a `program` (a material graph's), which then
    gives roughness and metallic too.

    `light` is a number of `studio_light.light_index`: the studio the unlit view lights the
    surface in, or a readout, which takes nothing else from here. `specular` is that studio's
    highlight strength. `tint` is the node's as picked, a ghost's colour; `alpha` below 0.95
    draws glass."""
    color: tuple = (0.6, 0.6, 0.6)
    metallic: float = 0.0
    roughness: float = 0.65
    program: object = None
    light: int = 0
    specular: float = 0.214
    tint: tuple = (1.0, 1.0, 1.0)
    alpha: float = 1.0


def _linear(rgb):
    return tuple(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb)


def look_of(doc, mat):
    """The SurfaceLook of MaterialValue `mat` (`mat.name`: a Material object of `doc` or a
    built-in; an unknown name gives `DEFAULT_MATERIAL`), its base colour times its tint."""
    from freecad.fields.core.graph.material_access import material_object, material_program
    from freecad.fields.core.render.studio_light import MATERIALS, READOUTS, light_index
    own = {"tint": tuple(mat.color[:3]), "alpha": mat.color[3]}
    tint = _linear(mat.color[:3])
    obj = material_object(doc, mat.name)
    if obj is not None:
        program, _err = material_program(obj)
        if program is not None:
            return SurfaceLook(tint, program=program, light=light_index(program.light),
                               specular=MATERIALS[DEFAULT_MATERIAL].specular, **own)
    if mat.name in READOUTS:
        return SurfaceLook(light=light_index(mat.name), **own)
    m = MATERIALS.get(mat.name) or MATERIALS[DEFAULT_MATERIAL]
    return SurfaceLook(tuple(c * t for c, t in zip(m.color, tint)), m.metallic, m.roughness,
                       light=light_index(m.env), specular=m.specular, **own)


@functools.lru_cache(maxsize=256)
def _graph_of_text(text):
    """The parsed graph of `text`, shared: read it, never change it. ValueError on bad JSON."""
    return json.loads(text)


@functools.lru_cache(maxsize=256)
def _values_of(text, per_node):
    """[(surface id, per_node(graph, node))] of the nodes of graph `text` that have an id and a value.
    Each branch of a part asks for the whole part's, several times per edit."""
    graph = _graph_of_text(text)
    out = []
    for n in graph.get("nodes", []) if isinstance(graph, dict) else []:
        p = n.get("params", {}) if isinstance(n, dict) else {}
        sid = p.get("surface_id")
        if isinstance(sid, int) and not isinstance(sid, bool):
            value = per_node(graph, n)
            if value is not None:
                out.append((sid, value))
    return out


class FieldAppearance:
    @staticmethod
    def _object_for(label):
        """The document object a label names, or None. Never raises."""
        try:
            parts = object_label(label).split(".", 1)
            if len(parts) != 2:
                return None
            doc = FreeCAD.getDocument(parts[0])
            return doc.getObject(parts[1]) if doc else None
        except Exception as e:
            fld_logger.render_debug(f"FieldAppearance._object_for failed for {label!r}: {e}")
            return None

    def vis_alpha(self, label):
        """Return visual transparency [0,1] for this field. Reads DebugAlpha property if present."""
        try:
            obj = self._object_for(label)
            val = getattr(obj, "DebugAlpha", None)
            return float(val) if val is not None else 1.0
        except Exception as e:
            fld_logger.render_debug(f"FieldAppearance.vis_alpha failed for {label!r}: {e}")
            return 1.0

    def _walk_surface_nodes(self, label, pick, _seen=None):
        """{surface id: pick(graph, node)} over the nodes of `label`'s object that carry an int
        `surface_id` and for which `pick` (a module's function of the graph alone: its answers are
        kept) is not None, plus, for each `part_instance`
        node, the instanced part's entries under the ids the instance draws them with (its
        `surface_ids` map). The one walk `surface_looks` uses: the instance
        recursion, the id renaming, the cycle guard (`_seen`) and "the instance's own entry
        wins" live here only. `_seen` holds the objects already walked. Never raises on a
        bad graph: {}."""
        obj = self._object_for(label)
        text = getattr(obj, "FieldGraphJson", None) if obj is not None else None
        if not isinstance(text, str) or not text:
            return {}
        try:
            graph = _graph_of_text(text)
        except ValueError as e:
            fld_logger.render_debug(f"FieldAppearance._walk_surface_nodes: {label!r}: {e}")
            return {}
        nodes = graph.get("nodes", []) if isinstance(graph, dict) else []
        out = dict(_values_of(text, pick))
        from freecad.fields.core.graph.part_combine import instance_id_pairs
        seen = set(_seen or ()) | {obj.Name}
        doc = getattr(obj, "Document", None)
        for n in nodes:
            p = n.get("params", {}) if isinstance(n, dict) else {}
            if not isinstance(n, dict) or n.get("type") != "part_instance" or doc is None:
                continue
            target = doc.getObject(p.get("part") or "")
            if target is None or target.Name in seen:
                continue
            inner = self._walk_surface_nodes(
                f"{doc.Name}.{target.Name}", pick, _seen=seen
            )
            try:
                pairs = instance_id_pairs(p)
            except ValueError as e:
                # The build refuses this map too; its ids draw in the default material.
                fld_logger.render_debug(f"FieldAppearance._walk_surface_nodes: {label!r}: {e}")
                continue
            for old, val in inner.items():
                out.setdefault(pairs.get(old, old), val)
        return out

    def surface_looks(self, label):
        """{surface id: SurfaceLook} for every appearance node of `label`'s object (a node with
        an int `surface_id`), from `node_material.node_appearance`: the wired Material
        Parameter's name and colour, else the node's own `material` untinted. Never raises."""
        from freecad.fields.core.graph.node_material import node_appearance
        try:
            doc = getattr(self._object_for(label), "Document", None)
            found, looks = self._walk_surface_nodes(label, node_appearance), {}
            for mat in found.values():
                if mat not in looks:
                    looks[mat] = look_of(doc, mat)
            return {sid: looks[mat] for sid, mat in found.items()}
        except Exception as e:
            fld_logger.render_debug(f"FieldAppearance.surface_looks failed for {label!r}: {e}")
            return {}

    def surface_ramps(self, label):
        """{surface id: ((position, (r, g, b)), ...)} for every appearance node of `label`'s
        object that a Color Ramp colours (`node_material.node_ramp`). Never raises."""
        from freecad.fields.core.graph.node_material import node_ramp
        try:
            return self._walk_surface_nodes(label, node_ramp)
        except Exception as e:
            fld_logger.render_debug(f"FieldAppearance.surface_ramps failed for {label!r}: {e}")
            return {}

    def selection_color(self, label):
        """Return (r, g, b) from ViewObject.SelectionColor.

        The property read is unconditional -- no `getattr` default, no try that
        turns an odd value back into magenta. FldViewProvider.attach creates the
        property on every Fields object, on creation and on document restore alike,
        so a field in the scene has one; if it does not, that guarantee is broken
        and the AttributeError says so rather than a default quietly standing in
        for whatever the user actually set.

        A label that resolves to no object (or to one with no ViewObject) is a
        different thing entirely: there is no per-object colour being hidden,
        because there is no object. That is the module contract in the docstring
        above, and it is the case the mock document exercises.
        """
        obj = self._object_for(label)
        if obj is None or getattr(obj, "ViewObject", None) is None:
            return DEFAULT_SELECTION_COLOR
        return tuple(float(c) for c in obj.ViewObject.SelectionColor[:3])

    def default_look(self, label):
        """The SurfaceLook of a surface no node names: the material for new shapes for a creation
        preview, so the drag-out matches the finished shape, else `DEFAULT_MATERIAL`. Never
        raises."""
        from freecad.fields.core.graph.geometry_values import MaterialValue
        try:
            if _is_creation_preview(label):
                from freecad.fields.core.graph.node_material import current_material
                doc = FreeCAD.getDocument(object_label(label).split(".", 1)[0])
                return look_of(doc, MaterialValue(current_material(doc)))
        except Exception as e:
            fld_logger.render_debug(f"FieldAppearance.default_look failed for {label!r}: {e}")
        return look_of(None, MaterialValue(DEFAULT_MATERIAL))
