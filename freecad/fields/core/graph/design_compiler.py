# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Topological sort and non-raising compiler for 2D Design node graphs."""

from __future__ import annotations

import json
from collections import deque
from typing import Any, NamedTuple

from .. import fld_logger
from .design_node import (
    DESIGN_NODE_REGISTRY,
    DesignGraphContext,
    DesignGraphError,
    SocketDef,
)
from .layer_stack import coerce_socket_value


class DesignGraphResult(NamedTuple):
    """Compilation outcome: ``shape`` (or ``None``), ``error`` (empty on success), and ``outputs``.

    ``outputs`` is the sink node's whole output dict on success, ``None`` on error.
    With ``skip_failed_nodes=True`` a node failure doesn't stop the build: ``error`` lists the
    failures, ``outputs`` is still set, and ``node_errors`` holds one message per failed node.
    """

    shape: Any
    error: str
    outputs: dict[str, Any] | None = None
    node_errors: tuple[str, ...] = ()


def topological_sort(nodes: list[dict[str, Any]], wires: list[dict[str, Any]]) -> list[str]:
    """Return node IDs in dependency order using Kahn's algorithm.

    Raises:
        DesignGraphError: On malformed node entries, duplicate IDs, unknown wire
            endpoints, or cycles.
    """
    node_ids: list[str] = []
    seen: set[str] = set()
    for node in nodes:
        if not isinstance(node, dict) or not isinstance(node.get("id"), str) or not node["id"]:
            raise DesignGraphError("Every node must be a dict with a non-empty string 'id'.")
        nid = node["id"]
        if nid in seen:
            raise DesignGraphError(f"Duplicate node id: {nid!r}")
        seen.add(nid)
        node_ids.append(nid)

    adjacency: dict[str, list[str]] = {nid: [] for nid in node_ids}
    in_degree: dict[str, int] = {nid: 0 for nid in node_ids}

    for wire in wires:
        if not isinstance(wire, dict):
            raise DesignGraphError("Every wire must be a dict.")
        src = wire.get("from_node")
        dst = wire.get("to_node")
        if not isinstance(src, str) or not isinstance(dst, str):
            raise DesignGraphError(
                f"Wire endpoints must be node id strings, got {src!r} -> {dst!r}"
            )
        if src not in seen:
            raise DesignGraphError(f"Wire references unknown source node: {src!r}")
        if dst not in seen:
            raise DesignGraphError(f"Wire references unknown target node: {dst!r}")
        adjacency[src].append(dst)
        in_degree[dst] += 1

    queue: deque[str] = deque(nid for nid in node_ids if in_degree[nid] == 0)
    order: list[str] = []

    while queue:
        current = queue.popleft()
        order.append(current)
        for neighbor in adjacency[current]:
            in_degree[neighbor] -= 1
            if in_degree[neighbor] == 0:
                queue.append(neighbor)

    if len(order) != len(node_ids):
        raise DesignGraphError("Graph contains a cycle.")

    return order


def _collect_inputs(
    node_id: str,
    input_defs: tuple[SocketDef, ...],
    wires: list[dict[str, Any]],
    results: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Assemble the ``inputs`` dict for ``node_id`` from upstream node results."""
    incoming: dict[str, list[Any]] = {}
    for wire in wires:
        if wire.get("to_node") != node_id:
            continue
        to_socket = wire.get("to_socket")
        from_node = wire.get("from_node")
        from_socket = wire.get("from_socket")
        if not isinstance(to_socket, str) or from_node not in results:
            continue
        val = results[from_node].get(from_socket)
        incoming.setdefault(to_socket, []).append(val)

    declared = {sdef.name for sdef in input_defs}
    unknown = sorted(name for name in incoming if name not in declared)
    if unknown:
        fld_logger.warn(
            f"[DesignCompiler] Node {node_id!r} has wires to unknown input socket(s) {unknown}; "
            f"they are ignored (declared: {sorted(declared)})"
        )

    assembled: dict[str, Any] = {}
    for sdef in input_defs:
        values = incoming.get(sdef.name)
        if sdef.multi:
            assembled[sdef.name] = (
                [coerce_socket_value(v, sdef.socket_type) for v in values]
                if values is not None
                else []
            )
        elif values:
            assembled[sdef.name] = coerce_socket_value(values[-1], sdef.socket_type)
        else:
            assembled[sdef.name] = sdef.default
    return assembled


def _convert_wired_param(name: str, value: Any, default: Any) -> Any:
    """Return ``value`` converted to the type of the saved ``default`` of setting ``name``.

    Raises:
        DesignGraphError: When the value cannot be converted.
    """
    if isinstance(default, bool):
        target: type = bool
    elif isinstance(default, int):
        target = int
    elif isinstance(default, float):
        target = float
    else:
        target = str
    try:
        if target is bool:
            return bool(value)
        if target is int:
            return int(round(float(value)))
        if target is float:
            return float(value)
        return str(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise DesignGraphError(
            f"Setting {name!r} got {value!r} from a wire, expected {target.__name__}."
        ) from exc


_UNCACHEABLE = object()


def _node_key(
    nid: str,
    ntype: Any,
    params: dict[str, Any],
    wires: list[dict[str, Any]],
    keys: dict[str, Any],
) -> Any:
    """Return a hashable key for ``nid``'s build: its type, params and upstream keys.

    Upstream keys are themselves keys, so a change anywhere upstream changes this one.
    ``_UNCACHEABLE`` when an upstream node can't be cached or params don't serialize.
    """
    upstream = []
    for w in wires:
        if w.get("to_node") != nid:
            continue
        up = keys.get(w.get("from_node"), _UNCACHEABLE)
        if up is _UNCACHEABLE:
            return _UNCACHEABLE
        upstream.append((str(w.get("to_socket")), str(w.get("from_socket")), up))
    try:
        param_text = json.dumps(params, sort_keys=True)
    except (TypeError, ValueError):
        return _UNCACHEABLE
    return (ntype, param_text, tuple(sorted(upstream, key=repr)))


def compile_design_graph(
    graph_data: Any,
    ctx: DesignGraphContext | None = None,
    output_type: str = "design_output",
    cache: dict[str, Any] | None = None,
    skip_failed_nodes: bool = False,
) -> DesignGraphResult:
    """Compile a JSON-compatible graph dict into a ``DesignGraphResult``.

    Never raises: validation, cycle, lookup, and node-build errors are returned
    in ``DesignGraphResult.error``.

    ``cache`` (optional, owned by the caller, e.g. one per document object) maps node id to
    ``(key, outputs)`` from the previous compile. A node whose type, params and upstream are
    unchanged reuses its outputs instead of rebuilding; ``reads_document`` nodes always
    rebuild, and so does everything downstream of them. The dict is updated in place with
    this compile's entries only.

    ``skip_failed_nodes``: a node that fails to build (unknown type, bad wired setting, build
    error) outputs nothing, as if hidden, and the build goes on; downstream nodes see ``None``.
    Graph-level errors (bad structure, cycles, missing sink) still stop the build.
    """
    if not isinstance(graph_data, dict):
        return DesignGraphResult(None, "Graph data must be a JSON object.")

    nodes = graph_data.get("nodes")
    wires = graph_data.get("wires")
    if not isinstance(nodes, list) or not isinstance(wires, list):
        return DesignGraphResult(None, "Graph must contain 'nodes' and 'wires' lists.")

    output_nodes = [
        n for n in nodes if isinstance(n, dict) and n.get("type") == output_type
    ]
    if len(output_nodes) != 1:
        return DesignGraphResult(
            None,
            f"Graph must contain exactly one {output_type!r} node (found {len(output_nodes)}).",
        )
    output_id = output_nodes[0].get("id")

    try:
        order = topological_sort(nodes, wires)
    except DesignGraphError as exc:
        return DesignGraphResult(None, str(exc))

    nodes_by_id = {n["id"]: n for n in nodes}
    eval_ctx = ctx if ctx is not None else DesignGraphContext()
    results: dict[str, dict[str, Any]] = {}
    previous = dict(cache) if cache is not None else {}
    fresh: dict[str, Any] = {}
    keys: dict[str, Any] = {}
    node_errors: list[str] = []

    def _fail(nid: str, msg: str) -> DesignGraphResult | None:
        """Stop with ``msg``, or under ``skip_failed_nodes`` record it and blank ``nid``."""
        if not skip_failed_nodes:
            return DesignGraphResult(None, msg)
        fld_logger.warn(f"[DesignCompiler] Skipping failed node: {msg}")
        node_errors.append(msg)
        results[nid] = {}
        keys[nid] = _UNCACHEABLE
        return None

    for nid in order:
        node = nodes_by_id[nid]
        ntype = node.get("type")
        cls = DESIGN_NODE_REGISTRY.get(ntype)
        if cls is None:
            failed = _fail(nid, f"Node {nid!r}: unknown node type {ntype!r}.")
            if failed is not None:
                return failed
            continue

        raw_params_for_vis = node.get("params") if isinstance(node.get("params"), dict) else {}
        visible = node.get("visible", raw_params_for_vis.get("visible", True))
        if visible is False:
            hidden_params = {**cls.default_params, **raw_params_for_vis}
            results[nid] = {sdef.name: None for sdef in cls.output_socket_defs(hidden_params)}
            continue

        merged_params = dict(cls.default_params)
        raw_params = node.get("params")
        if isinstance(raw_params, dict):
            merged_params.update(raw_params)
        merged_params.pop("visible", None)

        param_socks = cls.param_input_sockets()
        inputs = _collect_inputs(
            nid, cls.input_socket_defs(merged_params) + param_socks, wires, results
        )
        try:
            for sdef in param_socks:
                wired = inputs.pop(sdef.name)
                if wired is not None:
                    merged_params[sdef.name] = _convert_wired_param(
                        sdef.name, wired, cls.default_params[sdef.name]
                    )
        except DesignGraphError as exc:
            failed = _fail(nid, f"{nid}: {exc}")
            if failed is not None:
                return failed
            continue

        key = (
            _UNCACHEABLE
            if cache is None or getattr(cls, "reads_document", False)
            else _node_key(nid, ntype, merged_params, wires, keys)
        )
        keys[nid] = key
        hit = previous.get(nid)
        if key is not _UNCACHEABLE and hit is not None and hit[0] == key:
            results[nid] = hit[1]
            fresh[nid] = hit
            continue

        eval_ctx.current_node = nid
        msg = ""
        try:
            out = cls().build(inputs, merged_params, eval_ctx)
        except DesignGraphError as exc:
            msg = f"{nid}: {exc}"
        except Exception as exc:
            fld_logger.exception(f"[DesignCompiler] Unexpected error in node {nid!r} ({ntype!r})")
            msg = f"{nid}: unexpected error: {exc}"
        if not msg and not isinstance(out, dict):
            msg = f"{nid}: build() must return a dict."
        if msg:
            failed = _fail(nid, msg)
            if failed is not None:
                return failed
            continue
        results[nid] = out
        if key is not _UNCACHEABLE:
            fresh[nid] = (key, out)

    if cache is not None:
        cache.clear()
        cache.update(fresh)
    sink_out = results[output_id]
    return DesignGraphResult(
        sink_out.get("Shape"), "\n".join(node_errors), sink_out, tuple(node_errors)
    )
