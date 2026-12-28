# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.points_access

The only code that reads or writes a point object. A point object is a geometry graph
object whose graph is exactly `point` --Points--> `points_output`; its position is its
Placement base, so FreeCAD's own Transform moves it.
"""
import json

import FreeCAD

from freecad.fields.core import fld_logger


def point_graph():
    """The graph every point object holds."""
    return {
        "nodes": [{"id": "point", "type": "point", "params": {}},
                  {"id": "out", "type": "points_output", "params": {}}],
        "wires": [{"from_node": "point", "from_socket": "Points",
                   "to_node": "out", "to_socket": "Points"}],
    }


def is_point_object(obj) -> bool:
    """True for a point object."""
    from freecad.fields.core.objects.fld_geometry_graph_object import FldGeometryGraphProxy
    if not isinstance(getattr(obj, "Proxy", None), FldGeometryGraphProxy):
        return False
    try:
        graph = json.loads(getattr(obj, "FieldGraphJson", "") or "{}")
    except ValueError as e:
        fld_logger.debug(f"points_access: FieldGraphJson is not valid JSON: {e}")
        return False
    return graph == point_graph()


def point_position(obj):
    """The world position of a point object."""
    return FreeCAD.Vector(obj.Placement.Base)


def write_point(obj, position) -> bool:
    """Move a point object to world `position`; assign Placement only on a change.

    Returns whether it assigned.
    """
    position = FreeCAD.Vector(position)
    if obj.Placement.Base == position:
        return False
    obj.Placement = FreeCAD.Placement(position, obj.Placement.Rotation)
    return True


def create_point_object(name, position, doc=None):
    """A point object at world `position`."""
    from freecad.fields.core.objects.fld_geometry_graph_object import (
        create_geometry_graph_object)
    return create_geometry_graph_object(
        name, point_graph(),
        placement=FreeCAD.Placement(FreeCAD.Vector(position), FreeCAD.Rotation()), doc=doc)
