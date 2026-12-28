# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.objects.fld_geometry_graph_object

Curve and point objects: one document object whose geometry is built by a node graph in
FieldGraphJson ending in a Curve Output or a Points Output; its Shape is drawn from that
output. Do not move this class once a release has shipped: a saved document names it by
module path.
"""
import json

import FreeCAD

from freecad.fields.core import fld_logger

# Object kind (field_compiler.graph_kind) -> the output node it compiles to.
OUTPUT_TYPES = {"curve": "curve_output", "points": "points_output",
                "shape_2d": "shape_2d_output"}


def _shape_2d_part(value):
    """The Part shape a Shape2DValue draws as (a layer stack draws flattened)."""
    from freecad.fields.core.graph.layer_stack import LayerStack
    shape = value.shape
    return shape.flat if isinstance(shape, LayerStack) else shape


class FldGeometryGraphProxy:
    """Proxy for a curve or points object. FieldGraphJson is the state; Shape is rebuilt
    from it on execute. A graph that fails to build keeps the last good Shape and puts the
    reason in GraphError.
    """

    def __init__(self, obj, graph):
        self.Value = None
        obj.Proxy = self
        if not hasattr(obj, "FieldGraphJson"):
            obj.addProperty("App::PropertyString", "FieldGraphJson", "Graph",
                            "Node graph that builds this object's geometry")
        if not hasattr(obj, "GraphError"):
            obj.addProperty("App::PropertyString", "GraphError", "Graph",
                            "Why the graph's last build failed; empty when it built")
            if hasattr(obj, "setEditorMode"):
                obj.setEditorMode("GraphError", 1)   # read-only
        if not hasattr(obj, "GraphInputs"):
            obj.addProperty("App::PropertyLinkList", "GraphInputs", "Graph",
                            "Objects the graph reads: a curve's shared points")
            if hasattr(obj, "setEditorMode"):
                obj.setEditorMode("GraphInputs", 1)   # read-only
        if not hasattr(obj, "EditMode"):
            obj.addProperty("App::PropertyBool", "EditMode", "Graph",
                            "Whether the control cage is shown for editing")
            obj.EditMode = False
        obj.GraphError = ""
        obj.FieldGraphJson = json.dumps(graph)

    def __getstate__(self):
        """Nothing on the proxy is persisted; FieldGraphJson is the state."""
        return {}

    def __setstate__(self, state):
        pass

    def onDocumentRestored(self, obj):
        self.Value = None

    def execute(self, fp):
        """Compile the graph, draw its output as Shape, and show the build error."""
        from freecad.fields.core.graph import FieldGraphContext
        from freecad.fields.core.graph.field_compiler import compile_field_graph, graph_kind
        from freecad.fields.core.graph.geometry_values import shape_of
        from freecad.fields.core.objects.fld_sdf_graph_object import sync_graph_inputs
        err = ""
        try:
            graph = json.loads(getattr(fp, "FieldGraphJson", "") or "{}")
        except ValueError as e:
            graph, err = None, f"FieldGraphJson is not valid JSON: {e}"
        if not err and not isinstance(graph, dict):
            err = "FieldGraphJson is not a JSON object."
        if not err:
            kind = graph_kind(graph)
            if kind not in OUTPUT_TYPES:
                err = "The graph needs exactly one Curve Output, Points Output or 2D Shape Output node."
            else:
                sync_graph_inputs(fp, graph)
                from freecad.fields.core.graph.geometry_values import TransformValue
                pl = getattr(fp, "Placement", None)
                ctx = FieldGraphContext(frame=None if pl is None else TransformValue.of(pl),
                                        document=getattr(fp, "Document", None), owner=fp)
                result = compile_field_graph(graph, ctx, output_type=OUTPUT_TYPES[kind])
                err = result.error
                if result.field is not None:
                    self.Value = result.field
                    fp.Shape = (_shape_2d_part(result.field) if kind == "shape_2d"
                                else shape_of(result.field, fp.Placement))
        if err:
            fld_logger.warn(f"{getattr(fp, 'Label', '?')}: graph did not build: {err}")
        if getattr(fp, "GraphError", "") != err:
            fp.GraphError = err


def create_geometry_graph_object(name, graph, placement=None, doc=None):
    """Create a curve or points object holding `graph`.

    GraphInputs is synced at once, so its links (shared points) exist before the first
    recompute: the tree, delete and visibility rules read them. Marked dirty, not
    recomputed: the recompute belongs to the caller. Not filed in a folder.
    """
    doc = doc or FreeCAD.activeDocument() or FreeCAD.newDocument()
    obj = doc.addObject("Part::FeaturePython", name)
    FldGeometryGraphProxy(obj, graph)
    if placement is not None:
        obj.Placement = placement
    from freecad.fields.core.objects.fld_sdf_graph_object import sync_graph_inputs
    sync_graph_inputs(obj, graph)
    if FreeCAD.GuiUp:
        from freecad.fields.core.objects.fld_view_provider import FldViewProvider
        from freecad.fields.core.fld_settings import get_line_width, get_point_size
        from freecad.fields.core.render.field_appearance import DEFAULT_ADDITIVE_COLOR
        FldViewProvider(obj.ViewObject)
        try:
            obj.ViewObject.ShapeColor = DEFAULT_ADDITIVE_COLOR
            obj.ViewObject.LineWidth = get_line_width()
            obj.ViewObject.PointSize = get_point_size()
            from freecad.fields.core.graph.points_access import is_point_object
            if is_point_object(obj):
                obj.ViewObject.DisplayMode = "Shaded"  # faces only: no pole dots, no seam edges
        except Exception as e:
            fld_logger.debug(f"create_geometry_graph_object: view settings failed for {name}: {e}")
    obj.touch()
    return obj
