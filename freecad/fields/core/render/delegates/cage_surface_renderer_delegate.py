# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/render/delegates/cage_surface_renderer_delegate.py

Rendering delegate for SDF cage-surface boundary curves: draws the
smooth Bezier boundary curves of a box/octahedron control cage from its
control points and corner handles.
"""
try:
    from pivy import coin
except ImportError:
    coin = None

from freecad.fields.core import fld_logger
from freecad.fields.core.fld_settings import get_line_width, get_show_cage_curves
from freecad.fields.core.render.delegates import add_to_scene


def has_cage_nets(obj) -> bool:
    """True for an SDF part with at least one Cage node."""
    from freecad.fields.core.graph.modifier_access import is_graph_object
    if is_graph_object(obj):
        import json
        try:
            nodes = json.loads(getattr(obj, "FieldGraphJson", "{}")).get("nodes", [])
            return any(isinstance(n, dict) and n.get("type") == "cage" for n in nodes)
        except (ValueError, TypeError, AttributeError) as e:
            fld_logger.warn(f"has_cage_nets: unreadable graph on {getattr(obj, 'Name', '?')}: {e}")
            return False
    return False


_guide_style = None     # the draw style every cage's lines share: whether they show


def guide_style():
    """The node that hides every cage's edge lines while the lit view is on: they are for
    editing, and would lie on the finished picture."""
    global _guide_style
    if _guide_style is None:
        _guide_style = coin.SoDrawStyle()
        for field in (_guide_style.lineWidth, _guide_style.pointSize, _guide_style.linePattern):
            field.setIgnored(True)
        show_guides_for_view()
    return _guide_style


def show_guides_for_view():
    """The lit view was switched on or off."""
    from freecad.fields.core.render.lit_pass import is_on
    if _guide_style is not None:
        _guide_style.style = coin.SoDrawStyle.INVISIBLE if is_on() else coin.SoDrawStyle.FILLED


_selected = {}          # (document name, object name) -> frozenset of its selected node ids


def cage_selection_changed(selected_nodes):
    """Draw the lines of the selected cages and of no other: a shape at rest shows as it is.
    `selected_nodes` holds (document name, object name, node id) keys."""
    global _selected
    now = {}
    for doc_name, obj_name, node_id in selected_nodes:
        now.setdefault((doc_name, obj_name), set()).add(node_id)
    now = {k: frozenset(v) for k, v in now.items()}
    changed = [k for k in {**_selected, **now} if _selected.get(k) != now.get(k)]
    _selected = now
    import FreeCAD
    for doc_name, obj_name in changed:
        try:
            obj = FreeCAD.getDocument(doc_name).getObject(obj_name)
        except Exception as e:      # FreeCAD raises NameError for a closed document
            fld_logger.render_debug(f"cage_selection_changed: {doc_name}.{obj_name}: {e}")
            continue
        renderer = getattr(getattr(getattr(obj, "ViewObject", None), "Proxy", None), "renderer", None)
        if renderer is not None and has_cage_nets(obj):
            renderer.rebuild_cage_curves(obj)


class CageSurfaceRendererDelegate:
    def __init__(self):
        self._cage_curves_sep = None
        self._cage_curves_style = None
        self._cage_curves_mat = None
        self._cage_curves_coords = None
        self._cage_curves_lines = None
        self._drawn = None      # what the lines were last made from

    def on_prefs_changed(self, renderer, lw):
        """Apply line-width prefs. No `show_wire` param: unlike
        `SdfRendererDelegate`, this delegate has no debug wireframe overlay to
        gate -- see that delegate's `on_prefs_changed` docstring for why the
        arity differs deliberately across delegates.
        """
        if self._cage_curves_style:
            self._cage_curves_style.lineWidth = lw

    def setup_cage_curves(self, renderer):
        if not coin: return
        if self._cage_curves_sep:
            return

        self._cage_curves_sep = coin.SoSeparator()
        add_to_scene(renderer, self._cage_curves_sep)

        # Smooth solid lines
        self._cage_curves_style = coin.SoDrawStyle()
        self._cage_curves_style.lineWidth = get_line_width()
        self._cage_curves_sep.addChild(self._cage_curves_style)
        self._cage_curves_sep.addChild(guide_style())

        # Premium light blue/cyan color for patch edges
        self._cage_curves_mat = coin.SoMaterial()
        self._cage_curves_mat.diffuseColor.setValue(0.0, 0.6, 0.9)
        self._cage_curves_sep.addChild(self._cage_curves_mat)

        self._cage_curves_coords = coin.SoCoordinate3()
        self._cage_curves_sep.addChild(self._cage_curves_coords)

        self._cage_curves_lines = coin.SoLineSet()
        self._cage_curves_sep.addChild(self._cage_curves_lines)

    def rebuild_cage_curves(self, renderer, fp):
        if not coin: return
        if not self._cage_curves_coords:
            self.setup_cage_curves(renderer)
        if not self._cage_curves_coords:
            return

        picked = _selected.get((getattr(fp.Document, "Name", None), fp.Name), frozenset())
        show, pl = bool(picked) and get_show_cage_curves(), fp.Placement
        drawn = (show, picked,getattr(fp, "FieldGraphJson", None),
                 (pl.Base.x, pl.Base.y, pl.Base.z, *pl.Rotation.Q) if pl else None)
        if drawn == self._drawn:
            return              # a cutter that moves updates this part, not its cages
        self._drawn = drawn

        if not show:
            self._cage_curves_coords.point.setNum(0)
            self._cage_curves_lines.numVertices.setNum(0)
            return

        import FreeCAD
        import json
        from freecad.fields.core.graph.modifier_access import is_graph_object

        # nets: list of dicts with {"pts": [Vector, ...], "edges": [(vi, vj), ...], "n_verts": int}
        nets = []
        if is_graph_object(fp):
            try:
                g = json.loads(getattr(fp, "FieldGraphJson", "{}"))
                for n in g.get("nodes", []):
                    if isinstance(n, dict) and n.get("type") == "cage" and n.get("id") in picked:
                        p =n.get("params") or {}
                        verts = p.get("vertices") or []
                        handles = p.get("handles") or []
                        edges = p.get("edges") or []
                        pts = [FreeCAD.Vector(v[0], v[1], v[2]) for v in (verts + handles)]
                        if pts and edges:
                            nets.append({"pts": pts, "edges": edges, "n_verts": len(verts)})
            except (ValueError, TypeError, IndexError, AttributeError) as e:
                fld_logger.warn(f"cage curves: unreadable Cage node on {fp.Name}: {e}")
                nets = []

        if not nets:
            self._cage_curves_coords.point.setNum(0)
            self._cage_curves_lines.numVertices.setNum(0)
            return

        import numpy as np
        curve_pts = []
        num_vertices = []
        n_samples = 16
        t_vals = np.linspace(0.0, 1.0, n_samples)
        inv_pl = fp.Placement.inverse() if fp.Placement else None

        for net_data in nets:
            pts = net_data["pts"]
            edges = net_data["edges"]
            n_verts = net_data["n_verts"]

            for i, (vi, vj) in enumerate(edges):
                if vi >= len(pts) or vj >= len(pts) or (n_verts + 2*i + 1) >= len(pts):
                    continue
                p0 = pts[vi]
                p1 = pts[n_verts + 2*i]
                p2 = pts[n_verts + 2*i + 1]
                p3 = pts[vj]

                if inv_pl:
                    p0 = inv_pl.multVec(p0)
                    p1 = inv_pl.multVec(p1)
                    p2 = inv_pl.multVec(p2)
                    p3 = inv_pl.multVec(p3)

                v0 = np.array([p0.x, p0.y, p0.z])
                v1 = np.array([p1.x, p1.y, p1.z])
                v2 = np.array([p2.x, p2.y, p2.z])
                v3 = np.array([p3.x, p3.y, p3.z])

                for t in t_vals:
                    u = 1.0 - t
                    pt = u*u*u*v0 + 3.0*u*u*t*v1 + 3.0*u*t*t*v2 + t*t*t*v3
                    curve_pts.append(coin.SbVec3f(float(pt[0]), float(pt[1]), float(pt[2])))
                num_vertices.append(n_samples)

        self._cage_curves_coords.point.setNum(len(curve_pts))
        if curve_pts:
            self._cage_curves_coords.point.setValues(0, curve_pts)
        self._cage_curves_lines.numVertices.setNum(len(num_vertices))
        if num_vertices:
            self._cage_curves_lines.numVertices.setValues(0, num_vertices)
