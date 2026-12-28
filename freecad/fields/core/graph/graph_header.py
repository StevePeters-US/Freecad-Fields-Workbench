# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Header block shared by layer graphs and generator subgraph files.

Pure Python: no FreeCAD, no Qt. The compiler ignores the header; the editor keeps it
across a load/save round trip and the generator library reads it.
"""

from __future__ import annotations

import copy
from typing import Any

from .. import fld_logger

GRAPH_KINDS: tuple[str, ...] = ("layer", "generator")


def default_header(kind: str = "layer") -> dict[str, Any]:
    """Return a new header for ``kind``.

    ``{"kind": kind}`` for a layer graph; a generator header also has ``id`` "",
    ``name`` "", ``category`` "", ``private`` False and ``presets`` {}.
    """
    header: dict[str, Any] = {"kind": kind}
    if kind == "generator":
        header.update({"id": "", "name": "", "category": "", "private": False, "presets": {}})
    return header


def read_header(graph: Any) -> dict[str, Any]:
    """Return a validated copy of ``graph["header"]``, falling back field by field to defaults.

    A graph with no header, or a non-dict header, is a layer graph (debug log). An unknown
    ``kind`` logs a warning and gives a layer header. For a generator header ``id`` /
    ``name`` / ``category`` must be strings, ``private`` a bool and ``presets`` a dict of
    dicts; each bad field logs a warning naming the field and takes the default. Unknown
    keys are kept.
    """
    raw = graph.get("header") if isinstance(graph, dict) else None
    if not isinstance(raw, dict):
        fld_logger.debug("[GraphHeader] No header; treating the graph as a layer graph.")
        return default_header("layer")
    kind = raw.get("kind", "layer")
    if kind not in GRAPH_KINDS:
        fld_logger.warn(f"[GraphHeader] Unknown header kind {kind!r}; treating the graph as a layer graph.")
        return default_header("layer")

    header = copy.deepcopy(raw)
    header["kind"] = kind
    if kind != "generator":
        return header

    defaults = default_header("generator")
    for field_name in ("id", "name", "category"):
        if field_name in header and not isinstance(header[field_name], str):
            fld_logger.warn(f"[GraphHeader] Header field {field_name!r} must be a string; using the default.")
            header[field_name] = defaults[field_name]
        header.setdefault(field_name, defaults[field_name])
    if "private" in header and not isinstance(header["private"], bool):
        fld_logger.warn("[GraphHeader] Header field 'private' must be a bool; using the default.")
        header["private"] = defaults["private"]
    header.setdefault("private", defaults["private"])
    presets = header.get("presets", defaults["presets"])
    if not isinstance(presets, dict) or not all(isinstance(v, dict) for v in presets.values()):
        fld_logger.warn("[GraphHeader] Header field 'presets' must be a dict of dicts; using the default.")
        presets = defaults["presets"]
    header["presets"] = presets
    return header
