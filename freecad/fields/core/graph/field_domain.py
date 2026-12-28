# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.graph.field_domain

The domain of every SDF wire: "analytic" (closed form, red) or "voxel" (a sampled
grid, blue). An input socket accepts "analytic", "voxel" or "both" (purple).
"""
import json

from freecad.fields.core import fld_logger
from freecad.fields.core.gui.node_editor.nodes.base import SocketType
from .field_node import FIELD_NODE_REGISTRY

ANALYTIC = "analytic"
VOXEL = "voxel"
BOTH = "both"


def object_output_domain(document, name, _visited=None):
    """The domain of the named graph object's Field Output; analytic when unknown.

    No document, no name, a missing or non-graph object, bad JSON or a name already
    being resolved (a cycle) all give analytic. Never raises.
    """
    try:
        if document is None or not name:
            return ANALYTIC
        visited = set(_visited or ())
        if name in visited:
            return ANALYTIC
        visited.add(name)
        obj = document.getObject(name)
        if obj is None:
            return ANALYTIC
        graph = json.loads(getattr(obj, "FieldGraphJson", "") or "{}")
        if not isinstance(graph, dict):
            return ANALYTIC
        domains = node_domains(graph, document, visited)
        for node in graph.get("nodes", []):
            if node.get("type") == "field_output":
                return domains.get(node.get("id"), ANALYTIC)
    except Exception as e:
        fld_logger.debug(f"field_domain: object_output_domain({name!r}): {e}")
    return ANALYTIC


def _field_input_names(cls):
    """Names of the FIELD input sockets of node class `cls`."""
    return [s.name for s in cls().inputs if s.socket_type == SocketType.FIELD]


def node_domains(graph, document=None, _visited=None):
    """{node_id: domain} for every node in `graph`, wired to the output or not. Never raises."""
    nodes = {n.get("id"): n for n in (graph or {}).get("nodes", []) if isinstance(n, dict)}
    sources = {nid: [] for nid in nodes}
    for w in (graph or {}).get("wires", []):
        fn, tn = w.get("from_node"), w.get("to_node")
        if fn in nodes and tn in nodes:
            sources[tn].append((fn, w.get("to_socket")))
    memo = {}
    active = set()

    def resolve(nid):
        if nid in memo:
            return memo[nid]
        if nid in active:
            return ANALYTIC
        active.add(nid)
        try:
            domain = _resolve(nid)
        except Exception as e:
            fld_logger.debug(f"field_domain: {nid}: {e}")
            domain = ANALYTIC
        active.discard(nid)
        memo[nid] = domain
        return domain

    def _resolve(nid):
        node = nodes[nid]
        cls = FIELD_NODE_REGISTRY.get(node.get("type"))
        if cls is None:
            return ANALYTIC
        declared = cls.output_domain
        if declared in (ANALYTIC, VOXEL):
            return declared
        if declared == "param":
            return cls().domain_for(node.get("params", {}), document, _visited)
        field_inputs = set(_field_input_names(cls))
        for fn, ts in sources[nid]:
            if ts in field_inputs and resolve(fn) == VOXEL:
                return VOXEL
        return ANALYTIC

    return {nid: resolve(nid) for nid in nodes}


def input_socket_domain(node_type, socket_name):
    """What the input socket accepts: "analytic", "voxel" or "both" (also for an unknown node)."""
    cls = FIELD_NODE_REGISTRY.get(node_type)
    if cls is None:
        return BOTH
    return cls.input_domains.get(socket_name, BOTH)


def input_accepts(node_type, socket_name, domain):
    """True when the socket takes a wire of `domain`."""
    accepted = input_socket_domain(node_type, socket_name)
    return accepted == BOTH or accepted == domain
