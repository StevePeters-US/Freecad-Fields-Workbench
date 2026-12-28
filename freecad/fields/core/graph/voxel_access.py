# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.voxel_access

The only code that reads or writes a voxel_field node of an SDF part.
"""
import copy
import json
import FreeCAD
from freecad.fields.core import fld_logger


def _graph_of(obj):
    """The parsed FieldGraphJson of a graph object, or None."""
    from freecad.fields.core.objects.fld_sdf_graph_object import FldSdfGraphProxy
    if not isinstance(getattr(obj, "Proxy", None), FldSdfGraphProxy):
        return None
    try:
        graph = json.loads(getattr(obj, "FieldGraphJson", "") or "{}")
    except ValueError as e:
        fld_logger.debug(f"voxel_access: FieldGraphJson is not valid JSON: {e}")
        return None
    return graph if isinstance(graph, dict) else None


#: The voxel_field params the voxel tool edits.
VOXEL_KEYS = ("size", "resolution", "interpolation", "grid_version")


def node_voxel(sdf, node_id):
    """The voxel_field node dict `node_id` of `sdf`'s graph, its params a dict; else None."""
    graph = _graph_of(sdf)
    nodes = graph.get("nodes") if graph is not None else None
    if node_id is None or not isinstance(nodes, list):
        return None
    for n in nodes:
        if (isinstance(n, dict) and n.get("id") == node_id and n.get("type") == "voxel_field"
                and isinstance(n.get("params"), dict)):
            return n
    return None


def node_voxel_params(sdf, node_id) -> dict:
    """A copy of voxel_field node `node_id`'s params; {} when it is not one."""
    node = node_voxel(sdf, node_id)
    return copy.deepcopy(node["params"]) if node is not None else {}


def write_node_voxel(sdf, node_id, **params) -> bool:
    """Update voxel_field node `node_id`'s params with `params` through ModifierNodeAdapter,
    recording an undo step (or joining an active drag step); returns True if FieldGraphJson
    was changed.

    Raises:
        ValueError: `node_id` is not a voxel_field node of `sdf`.
    """
    if node_voxel(sdf, node_id) is None:
        raise ValueError(f"{node_id!r} is not a voxel_field node of "
                         f"{getattr(sdf, 'Label', sdf)!r}")
    from freecad.fields.core.graph.modifier_access import ModifierNodeAdapter
    adapter = ModifierNodeAdapter(sdf, node_id)
    before_json = getattr(sdf, "FieldGraphJson", None)

    def _updater(p):
        p.update(params)

    adapter._save_params(_updater)
    return getattr(sdf, "FieldGraphJson", None) != before_json


def add_voxel_to_part(doc, part=None, **params) -> tuple:
    """(sdf, node id): a voxel_field node joined to `part`, or to a new part when `part`
    is None (sdf_parts.part_or_new). It takes VoxelFieldNode's default params, a `storage_key` of
    `new_storage_key(sdf.Name, node id)` (its grid in sculpt_store, never reused), then `params`; a surface id and a colour
    (add_branch_to_part). The caller owns the transaction and the recompute.

    Raises:
        ValueError: `doc` is None, `part` is not an SDF graph object, or the SDF's graph is
            not valid JSON or has no root Union.
    """
    from freecad.fields.core.graph.sdf_parts import add_branch_to_part, part_or_new
    from freecad.fields.core.graph.field_nodes import VoxelFieldNode
    from freecad.fields.core.graph.branch_graph import new_node_id
    from freecad.fields.core.objects.sculpt_store import new_storage_key
    sdf = part_or_new(doc, part)
    nid = new_node_id(_graph_of(sdf) or {}, "voxel_field")
    node_params = dict(VoxelFieldNode().default_params, storage_key=new_storage_key(sdf.Name, nid))
    node_params.update(params)
    return add_branch_to_part(doc, {"type": "voxel_field", "params": node_params}, part=sdf)

