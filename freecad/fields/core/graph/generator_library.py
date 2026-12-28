# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Load generator subgraph files from ``Resources/generators/``.

A generator subgraph file is a graph (``nodes``, ``wires``) with a ``header`` of kind
``"generator"``. A broken file is logged and skipped; every other generator, and start-up,
are unaffected. A generator that contains itself, directly or through others, is removed
and logged. Pure Python: no FreeCAD, no Qt.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any

from ... import RESOURCES_DIR
from .. import fld_logger
from ..sdf.sdf2d.shape_library import default_user_library_dir
from .design_node import DESIGN_NODE_REGISTRY, DesignGraphError
from .design_compiler import topological_sort
from .graph_header import read_header

GENERATOR_GRAPH_DIR: Path = Path(RESOURCES_DIR) / "generators"


_INPUT_KINDS: dict[str, str] = {
    "graph_input_number": "number",
    "graph_input_bool": "bool",
    "graph_input_choice": "choice",
}
_OUTPUT_TYPE = "generator_output"
_DEFAULT_LAYER_CHANNELS: tuple[str, ...] = ("Cut", "Score", "Engrave")


@dataclass(frozen=True)
class ExposedInput:
    """One setting a generator exposes, built from a ``graph_input_*`` node's params."""

    name: str
    kind: str  # "number", "bool" or "choice"
    label: str = ""
    default: Any = None
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None
    integer: bool = False
    choices: tuple[str, ...] = ()
    tooltip: str = ""
    section: str = ""
    node_id: str = ""


@dataclass(frozen=True)
class SubgraphGenerator:
    """A generator defined by a subgraph file."""

    generator_id: str
    name: str
    category: str
    private: bool
    graph: dict[str, Any]
    inputs: tuple[ExposedInput, ...]
    presets: dict[str, dict[str, Any]] = field(default_factory=dict)
    path: Path = Path()
    output_names: tuple[str, ...] = ()
    default_layers: dict[str, tuple[int, str]] = field(default_factory=dict)
    source: str = "builtin"

    def default_values(self) -> dict[str, Any]:
        """Return ``{input name: default}`` for every exposed input."""
        return {item.name: item.default for item in self.inputs}


class _BadFile(Exception):
    """A generator file that cannot be used; the message is the reason."""


def _exposed_input(node: dict[str, Any], kind: str) -> ExposedInput:
    """Build an ``ExposedInput`` from an input node dict, raising ``_BadFile`` on a bad name."""
    params = node.get("params")
    params = params if isinstance(params, dict) else {}
    name = params.get("name", "")
    if not isinstance(name, str) or not name.strip():
        raise _BadFile(f"input node {node.get('id')!r} has an empty name")
    node_cls = DESIGN_NODE_REGISTRY[node["type"]]
    merged = {**node_cls.default_params, **params}
    common = {
        "name": name,
        "kind": kind,
        "label": str(merged.get("label", "") or ""),
        "default": merged.get("default"),
        "tooltip": str(merged.get("tooltip", "") or ""),
        "section": str(merged.get("section", "") or ""),
        "node_id": str(node.get("id", "")),
    }
    if kind == "number":
        return ExposedInput(
            **common,
            minimum=merged.get("min"),
            maximum=merged.get("max"),
            step=merged.get("step"),
            integer=bool(merged.get("integer", False)),
        )
    if kind == "choice":
        return ExposedInput(**common, choices=tuple(str(c) for c in merged.get("choices") or ()))
    return ExposedInput(**common)


def _parse_output_names(header: dict[str, Any]) -> tuple[str, ...]:
    """Read and validate optional ``outputs`` from ``header``; raise ``_BadFile`` on invalid names."""
    if "outputs" not in header or header["outputs"] is None:
        return ()
    raw = header["outputs"]
    if not isinstance(raw, list):
        raise _BadFile("header 'outputs' must be a list of strings")
    seen: set[str] = set()
    names: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise _BadFile("header 'outputs' must contain non-empty strings")
        if item in seen:
            raise _BadFile(f"header 'outputs' has duplicate name {item!r}")
        seen.add(item)
        names.append(item)
    return tuple(names)


def _parse_default_layers(
    header: dict[str, Any], output_names: tuple[str, ...]
) -> dict[str, tuple[int, str]]:
    """Read and validate optional ``default_layers`` from ``header``; raise ``_BadFile`` on bad specs."""
    if "default_layers" not in header or header["default_layers"] is None:
        return {}
    raw = header["default_layers"]
    if not isinstance(raw, dict):
        raise _BadFile("header 'default_layers' must be an object")
    allowed = set(output_names)
    parsed: dict[str, tuple[int, str]] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key.strip():
            raise _BadFile("header 'default_layers' keys must be non-empty strings")
        if allowed and key not in allowed:
            raise _BadFile(
                f"header 'default_layers' key {key!r} is not in header 'outputs' {output_names}"
            )
        if not isinstance(value, list) or len(value) != 2:
            raise _BadFile(
                f"header 'default_layers'[{key!r}] must be a 2-element [layer_index, channel] list"
            )
        layer_index, channel = value
        if not isinstance(layer_index, int) or isinstance(layer_index, bool) or layer_index < 1:
            raise _BadFile(
                f"header 'default_layers'[{key!r}] layer_index must be an int >= 1, got {layer_index!r}"
            )
        if not isinstance(channel, str) or channel not in _DEFAULT_LAYER_CHANNELS:
            raise _BadFile(
                f"header 'default_layers'[{key!r}] channel must be one of {_DEFAULT_LAYER_CHANNELS}, got {channel!r}"
            )
        parsed[key] = (layer_index, channel)
    return parsed


def _parse_generator_dict(
    graph: Any, *, path: Path = Path(), source: str = "builtin"
) -> SubgraphGenerator:
    """Validate one parsed generator dict; raise ``_BadFile`` with the reason when unusable."""
    if not isinstance(graph, dict):
        raise _BadFile("the top level is not an object")
    header = read_header(graph)
    if header.get("kind") != "generator":
        raise _BadFile("header kind is not 'generator'")
    generator_id = header.get("id")
    if not isinstance(generator_id, str) or not generator_id.strip():
        raise _BadFile("header has an empty or missing id")
    output_names = _parse_output_names(header)
    default_layers = _parse_default_layers(header, output_names)

    nodes = graph.get("nodes")
    wires = graph.get("wires")
    if not isinstance(nodes, list) or not isinstance(wires, list):
        raise _BadFile("'nodes' and 'wires' must be lists")
    outputs = [n for n in nodes if isinstance(n, dict) and n.get("type") == _OUTPUT_TYPE]
    if len(outputs) != 1:
        raise _BadFile(f"needs exactly one {_OUTPUT_TYPE!r} node (found {len(outputs)})")
    try:
        topological_sort(nodes, wires)
    except DesignGraphError as exc:
        raise _BadFile(str(exc)) from exc
    for node in nodes:
        if node.get("type") not in DESIGN_NODE_REGISTRY:
            raise _BadFile(f"unknown node type {node.get('type')!r}")
        if "comment" in node and not isinstance(node["comment"], str):
            raise _BadFile(f"node {node.get('id')!r} has a comment that is not a string")

    exposed: list[ExposedInput] = []
    seen: set[str] = set()
    for node in nodes:
        kind = _INPUT_KINDS.get(node.get("type"))
        if kind is None:
            continue
        item = _exposed_input(node, kind)
        if item.name in seen:
            raise _BadFile(f"two input nodes are named {item.name!r}")
        seen.add(item.name)
        exposed.append(item)

    label = path.name if path.name else generator_id
    presets: dict[str, dict[str, Any]] = {}
    for preset_name, values in header["presets"].items():
        kept = {}
        for key, value in values.items():
            if key in seen:
                kept[key] = value
            else:
                fld_logger.warn(
                    f"[GeneratorLibrary] {label}: preset {preset_name!r} sets {key!r}, "
                    "which is not an input; dropped."
                )
        presets[preset_name] = kept

    return SubgraphGenerator(
        generator_id=generator_id,
        name=header["name"],
        category=header["category"],
        private=header["private"],
        graph=graph,
        inputs=tuple(exposed),
        presets=presets,
        path=path,
        output_names=output_names,
        default_layers=default_layers,
        source=source,
    )


def _parse_generator_file(path: Path, *, source: str = "builtin") -> SubgraphGenerator:
    """Read and validate one generator file; raise ``_BadFile`` with the reason when unusable."""
    try:
        graph = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise _BadFile(f"not readable JSON ({exc})") from exc
    return _parse_generator_dict(graph, path=path, source=source)


def _references(gen: SubgraphGenerator, known: dict[str, SubgraphGenerator]) -> list[str]:
    """Return the ids of loaded generators that nodes in ``gen``'s graph name, in node order."""
    refs: list[str] = []
    for node in gen.graph["nodes"]:
        params = node.get("params")
        target = params.get("generator_id") if isinstance(params, dict) else None
        if isinstance(target, str) and target in known and target not in refs:
            refs.append(target)
    return refs


def _remove_cycles(found: dict[str, SubgraphGenerator]) -> None:
    """Remove from ``found`` every generator on a reference cycle, logging each cycle's path."""
    edges = {gid: _references(gen, found) for gid, gen in found.items()}
    done: set[str] = set()
    on_cycle: set[str] = set()

    def visit(gid: str, stack: list[str]) -> None:
        if gid in stack:
            cycle = stack[stack.index(gid):] + [gid]
            on_cycle.update(cycle)
            fld_logger.error(
                f"[GeneratorLibrary] Generator contains itself: {' > '.join(cycle)}; "
                "the generators on this cycle are removed."
            )
            return
        if gid in done:
            return
        stack.append(gid)
        for ref in edges[gid]:
            visit(ref, stack)
        stack.pop()
        done.add(gid)

    for gid in found:
        visit(gid, [])
    for gid in on_cycle:
        found.pop(gid, None)


def get_user_generators_dir() -> Path | None:
    """Return ``<UserLibraryDir>/../generators`` for Fields user generators."""
    lib_dir = default_user_library_dir()
    return lib_dir.parent / "generators"


def _load_dir_into(
    folder: Path,
    found: dict[str, SubgraphGenerator],
    *,
    source: str,
    allow_override: bool,
) -> None:
    """Load ``*.json`` files from ``folder`` into ``found``."""
    if not folder.is_dir():
        fld_logger.info(f"[GeneratorLibrary] No generator folder at {folder}.")
        return
    seen_in_dir: set[str] = set()
    for path in sorted(folder.glob("*.json")):
        try:
            gen = _parse_generator_file(path, source=source)
        except _BadFile as exc:
            fld_logger.error(f"[GeneratorLibrary] {path.name}: {exc}; file skipped.")
            continue
        if gen.generator_id in seen_in_dir:
            fld_logger.error(
                f"[GeneratorLibrary] {path.name}: id {gen.generator_id!r} is already defined by "
                f"{found[gen.generator_id].path.name}; file skipped."
            )
            continue
        if gen.generator_id in found:
            if allow_override:
                fld_logger.debug(
                    f"[GeneratorLibrary] User generator {path.name} overrides built-in "
                    f"{gen.generator_id!r} ({found[gen.generator_id].path.name})."
                )
            else:
                fld_logger.error(
                    f"[GeneratorLibrary] {path.name}: id {gen.generator_id!r} is already defined by "
                    f"{found[gen.generator_id].path.name}; file skipped."
                )
                continue
        seen_in_dir.add(gen.generator_id)
        found[gen.generator_id] = gen


def load_generator_graphs(
    directory: Path | None = None,
    user_directory: Path | None = None,
) -> dict[str, SubgraphGenerator]:
    """Load every valid ``*.json`` generator file from built-in and optional user directories.

    When ``directory`` is provided, only ``directory`` is loaded (with ``source="builtin"``)
    unless ``user_directory`` is also explicitly passed. When ``directory`` is ``None``,
    loads ``Resources/generators`` and then ``user_directory`` (or ``get_user_generators_dir()``).
    User generators override built-in generators with the same ``generator_id``. Generators on
    a reference cycle are removed after loading.
    """
    found: dict[str, SubgraphGenerator] = {}
    builtin_dir = GENERATOR_GRAPH_DIR if directory is None else Path(directory)
    _load_dir_into(builtin_dir, found, source="builtin", allow_override=False)

    effective_user_dir: Path | None
    if user_directory is not None:
        effective_user_dir = Path(user_directory)
    elif directory is None:
        effective_user_dir = get_user_generators_dir()
    else:
        effective_user_dir = None

    if effective_user_dir is not None and effective_user_dir.is_dir():
        _load_dir_into(effective_user_dir, found, source="user", allow_override=True)

    _remove_cycles(found)
    return found


def validate_subgraph_graph(
    graph_dict: dict[str, Any],
    *,
    known: dict[str, SubgraphGenerator] | None = None,
) -> SubgraphGenerator:
    """Validate ``graph_dict`` as a generator subgraph and check for reference cycles.

    Raises ``ValueError`` (and logs via ``fld_logger``) if invalid or if adding it to
    ``known`` (defaulting to the live cache) creates a direct or transitive cycle.
    """
    try:
        gen = _parse_generator_dict(graph_dict, path=Path("<memory>"), source="user")
    except _BadFile as exc:
        fld_logger.error(f"[GeneratorLibrary] Subgraph validation failed: {exc}")
        raise ValueError(str(exc)) from exc

    trial = dict(_cache() if known is None else known)
    trial[gen.generator_id] = gen
    _remove_cycles(trial)
    if gen.generator_id not in trial:
        msg = f"Cycle detected involving subgraph '{gen.generator_id}'"
        fld_logger.error(f"[GeneratorLibrary] {msg}")
        raise ValueError(msg)
    return gen


def subgraph_filename_for_id(generator_id: str) -> str:
    """Derive a safe ``.json`` filename from ``generator_id`` (e.g. ``gen:cat/my_part`` -> ``my_part.json``)."""
    raw = str(generator_id or "").strip()
    if "/" in raw:
        tail = raw.rsplit("/", 1)[-1]
    elif ":" in raw:
        tail = raw.rsplit(":", 1)[-1]
    else:
        tail = raw
    sanitized = re.sub(r"[^a-z0-9_-]+", "_", tail.lower()).strip("_")
    if not sanitized:
        sanitized = "subgraph"
    return f"{sanitized}.json"


def save_subgraph_generator(
    graph_dict: dict[str, Any],
    *,
    target: str = "user",
    directory: Path | None = None,
    overwrite: bool = True,
) -> Path:
    """Validate, atomically write ``graph_dict`` to JSON, and reload the live cache.

    ``target`` is ``"user"`` (default) or ``"builtin"`` when ``directory`` is ``None``.
    """
    if directory is not None:
        dest_dir = Path(directory)
    elif target == "builtin":
        dest_dir = GENERATOR_GRAPH_DIR
    elif target == "user":
        user_dir = get_user_generators_dir()
        if user_dir is None:
            raise ValueError("User library directory is not configured")
        dest_dir = user_dir
    else:
        raise ValueError(f"Unknown save target {target!r}; expected 'user' or 'builtin'")

    gen = validate_subgraph_graph(graph_dict)
    dest_path = dest_dir / subgraph_filename_for_id(gen.generator_id)
    if not overwrite and dest_path.exists():
        raise FileExistsError(f"Subgraph file already exists: {dest_path}")

    dest_dir.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(graph_dict, indent=2) + "\n"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=dest_dir,
            prefix=f".{dest_path.stem}_",
            suffix=".tmp",
            delete=False,
        ) as handle:
            handle.write(payload)
            tmp_path = Path(handle.name)
        os.replace(tmp_path, dest_path)
    except Exception:
        fld_logger.exception(f"[GeneratorLibrary] Failed to save subgraph to {dest_path}")
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError as exc:
                fld_logger.debug(f"[GeneratorLibrary] Could not remove temp file {tmp_path}: {exc}")
        raise

    if directory is None:
        reload_generator_graphs()
    return dest_path


_CACHE: dict[str, SubgraphGenerator] | None = None


def _cache() -> dict[str, SubgraphGenerator]:
    """Return the module cache, filling it on first use."""
    global _CACHE
    if _CACHE is None:
        _CACHE = load_generator_graphs()
    return _CACHE


def reload_generator_graphs() -> None:
    """Clear the cache and load the generator files again."""
    global _CACHE
    _CACHE = None
    _cache()


def get_subgraph_generator(generator_id: str) -> SubgraphGenerator | None:
    """Return the subgraph generator with ``generator_id`` (private ones included), or ``None``."""
    return _cache().get(generator_id)
