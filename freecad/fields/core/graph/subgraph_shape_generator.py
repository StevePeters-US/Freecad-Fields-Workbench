# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""A Library generator defined by a subgraph file in ``Resources/generators/``.

The adapter reads only the file's header and input nodes, in pure Python, so it can run while
``shape_generators`` is still importing (before any node type exists). No FreeCAD, no Qt, no
``nodes/`` import.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ... import RESOURCES_DIR
from .. import fld_logger

GENERATOR_GRAPH_DIR: Path = Path(RESOURCES_DIR) / "generators"

from .shape_generators import GeneratedShape, ParamDef, ShapeGenerator  # noqa: E402

_INPUT_TYPES: dict[str, str] = {
    "graph_input_number": "number",
    "graph_input_bool": "bool",
    "graph_input_choice": "choice",
}

_PLACEMENT_INPUT_NAMES: frozenset[str] = frozenset(
    {
        "target_size",
        "pos_x",
        "pos_y",
        "angle_deg",
        "flip_x",
        "flip_y",
        "output_mode",
        "border_offset_mm",
        "border_join",
        "noise_type",
        "noise_strength",
        "noise_scale",
        "noise_seed",
        "noise_octaves",
        "noise_roughness",
        "auto_multilayer",
        "layer_slice",
        "geometry_role",
        "inset_distance_mm",
    }
)


class SubgraphShapeGenerator(ShapeGenerator):
    """A Library generator defined by a file in ``Resources/generators/``."""

    def __init__(
        self,
        *,
        generator_id: str,
        name: str,
        category: str,
        schema: tuple[ParamDef, ...],
        presets: dict[str, dict[str, Any]],
        path: Path,
        tags: tuple[str, ...] = (),
        maths: ShapeGenerator | None = None,
    ) -> None:
        self.generator_id = generator_id
        self.name = name
        self.category = category
        self.source = "generator"
        self.tags = tuple(tags) if tags else (maths.tags if maths is not None else ())
        self.is_parametric = True
        self.path = path
        self.maths = maths
        self._schema = tuple(schema)
        self._presets = copy.deepcopy(presets)

    def params_schema(self) -> tuple[ParamDef, ...]:
        """Return the settings schema read from the file."""
        return self._schema

    def presets(self) -> dict[str, dict[str, Any]]:
        """Return a deep copy of the file's presets."""
        return copy.deepcopy(self._presets)

    def generate(
        self,
        params: Mapping[str, Any] | None = None,
        *,
        output_mode: str = "silhouette",
    ) -> GeneratedShape:
        """Validate ``params`` against this schema; evaluate the subgraph to polylines."""
        validated = self.validate_params(params)
        if self.maths is not None:
            return self.maths.generate(validated, output_mode=output_mode)
        self._check_output_mode(output_mode)
        return _eval_subgraph_to_generated_shape(self.generator_id, validated, output_mode)


def _paramdef_from_node(node: dict[str, Any]) -> ParamDef:
    """Build a ``ParamDef`` from one input node dict; may raise ``ValueError``/``TypeError``."""
    params = node.get("params")
    params = params if isinstance(params, dict) else {}
    kind = _INPUT_TYPES[node["type"]]
    common: dict[str, Any] = {
        "name": params["name"],
        "label": str(params.get("label", "") or ""),
        "tooltip": str(params.get("tooltip", "") or ""),
        "default": params.get("default"),
    }
    if kind == "number":
        integer = bool(params.get("integer", False))
        cast = int if integer else float

        def _num(key: str) -> Any:
            value = params.get(key)
            return None if value is None else cast(value)

        if integer:
            common["default"] = cast(common["default"])
        handle_meta: dict[str, Any] | None = None
        raw_handle = params.get("handle")
        if isinstance(raw_handle, dict) and raw_handle:
            handle_meta = dict(raw_handle)
        elif isinstance(raw_handle, str) and raw_handle.strip():
            try:
                parsed = json.loads(raw_handle)
            except (ValueError, TypeError) as exc:
                fld_logger.warn(
                    f"[SubgraphShapeGenerator] Invalid handle JSON for {params.get('name')!r}: {exc}"
                )
            else:
                if isinstance(parsed, dict) and parsed:
                    handle_meta = parsed
        return ParamDef(
            param_type="int" if integer else "float",
            min_val=_num("min"),
            max_val=_num("max"),
            step=_num("step"),
            handle=handle_meta,
            **common,
        )
    if kind == "bool":
        return ParamDef(param_type="bool", **common)
    return ParamDef(
        param_type="choice", choices=tuple(str(c) for c in params.get("choices") or ()), **common
    )


def load_subgraph_shape_generator(
    path: Path, maths: ShapeGenerator | None = None
) -> SubgraphShapeGenerator | None:
    """Read ``path``'s header and input nodes; ``None`` when private or unusable."""

    def _fail(reason: str) -> None:
        gid = maths.generator_id if maths is not None else str(path.name)
        fld_logger.error(f"Generator file {path} unusable for {gid}: {reason}")

    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        _fail(f"not readable JSON ({exc})")
        return None
    header = data.get("header") if isinstance(data, dict) else None
    if not isinstance(header, dict):
        _fail("no header object")
        return None
    if header.get("kind") != "generator":
        _fail("header kind is not 'generator'")
        return None
    if maths is None and bool(header.get("private", False)):
        return None

    gid = header.get("id")
    if not isinstance(gid, str) or not gid.strip():
        _fail("header id is missing")
        return None
    if maths is not None and gid != maths.generator_id:
        _fail(f"header id {gid!r} does not match")
        return None

    name = header.get("name")
    if not isinstance(name, str) or not name.strip():
        name = maths.name if maths is not None else gid.rsplit("/", 1)[-1]
    category = header.get("category")
    if not isinstance(category, str) or not category.strip():
        category = maths.category if maths is not None else "General"
    raw_tags = header.get("tags")
    tags: tuple[str, ...] = (
        tuple(str(t) for t in raw_tags if isinstance(t, str) and t.strip())
        if isinstance(raw_tags, list)
        else ()
    )
    raw_presets = header.get("presets")
    presets: dict[str, dict[str, Any]] = (
        raw_presets
        if isinstance(raw_presets, dict) and all(isinstance(v, dict) for v in raw_presets.values())
        else {}
    )

    wanted = {p.name for p in maths.params_schema()} if maths is not None else None
    nodes = data.get("nodes")
    schema: list[ParamDef] = []
    for node in nodes if isinstance(nodes, list) else []:
        if not isinstance(node, dict) or node.get("type") not in _INPUT_TYPES:
            continue
        node_params = node.get("params")
        if not isinstance(node_params, dict):
            continue
        pname = node_params.get("name")
        if not isinstance(pname, str) or not pname.strip():
            continue
        if wanted is not None:
            if pname not in wanted:
                continue
        elif pname in _PLACEMENT_INPUT_NAMES:
            continue
        try:
            schema.append(_paramdef_from_node(node))
        except (ValueError, TypeError, KeyError) as exc:
            _fail(f"input {pname!r} is invalid ({exc})")
            return None
    if wanted is not None:
        missing = sorted(wanted - {p.name for p in schema})
        if missing:
            _fail(f"no input node for {', '.join(missing)}")
            return None

    return SubgraphShapeGenerator(
        generator_id=gid,
        name=name,
        category=category,
        schema=tuple(schema),
        presets=presets,
        path=Path(path),
        tags=tags,
        maths=maths,
    )


class _PureVec(tuple):
    def __new__(cls, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> _PureVec:
        return super().__new__(cls, (float(x), float(y), float(z)))

    @property
    def x(self) -> float:
        return self[0]

    @property
    def y(self) -> float:
        return self[1]

    @property
    def z(self) -> float:
        return self[2]


class _PureMat:
    def __init__(self) -> None:
        self.ops: list[tuple[str, float, float]] = []

    def rotateZ(self, rad: float) -> None:
        self.ops.append(("rot", float(rad), 0.0))

    def move(self, x: float, y: float, z: float = 0.0) -> None:
        self.ops.append(("move", float(x), float(y)))

    def scale(self, sx: float, sy: float, sz: float = 1.0) -> None:
        self.ops.append(("scale", float(sx), float(sy)))


class _PureVert:
    def __init__(self, x: float, y: float) -> None:
        self.X = float(x)
        self.Y = float(y)
        self.Point = _PureVec(x, y, 0.0)


class _PureEdge:
    Curve = type("LineSegment", (), {})()

    def __init__(self, p0: tuple[float, float], p1: tuple[float, float]) -> None:
        self.Vertexes = [_PureVert(*p0), _PureVert(*p1)]

    def discretize(self, *_a: Any, **_kw: Any) -> list[_PureVec]:
        return [self.Vertexes[0].Point, self.Vertexes[1].Point]


class _PureBB:
    def __init__(self, pts: list[tuple[float, float]]) -> None:
        xs = [p[0] for p in pts] or [0.0]
        ys = [p[1] for p in pts] or [0.0]
        self.XMin, self.XMax = min(xs), max(xs)
        self.YMin, self.YMax = min(ys), max(ys)


class _PureWire:
    def __init__(self, pts: list[tuple[float, float]]) -> None:
        self.points = [(float(x), float(y)) for x, y in pts]
        self.Wires = [self]
        self.Faces: list[Any] = []
        self.Vertexes = [_PureVert(x, y) for x, y in self.points]
        self.OrderedVertexes = self.Vertexes
        self.Edges = [
            _PureEdge(self.points[i], self.points[i + 1])
            for i in range(max(len(self.points) - 1, 0))
        ]

    @property
    def BoundBox(self) -> _PureBB:
        return _PureBB(self.points)

    def isClosed(self) -> bool:
        if len(self.points) <= 2:
            return False
        dx = self.points[0][0] - self.points[-1][0]
        dy = self.points[0][1] - self.points[-1][1]
        return (dx * dx + dy * dy) < 1e-12

    def mirror(self, _base: Any, normal: Any) -> _PureWire:
        nx = getattr(normal, "x", normal[0])
        ny = getattr(normal, "y", normal[1])
        sx = -1.0 if nx else 1.0
        sy = -1.0 if ny else 1.0
        return _PureWire([(x * sx, y * sy) for x, y in self.points])

    def transformed(self, mat: _PureMat, copy: bool = False, checkScale: bool = False) -> _PureWire:
        import math as _m

        pts = self.points
        for kind, a, b in mat.ops:
            if kind == "rot":
                c, s = _m.cos(a), _m.sin(a)
                pts = [(x * c - y * s, x * s + y * c) for x, y in pts]
            elif kind == "scale":
                pts = [(x * a, y * b) for x, y in pts]
            else:
                pts = [(x + a, y + b) for x, y in pts]
        return _PureWire(pts)

    def makeOffset2D(self, dist: float, *_a: Any, **_kw: Any) -> _PureWire:
        return _PureWire([(x + dist, y) for x, y in self.points])


class _PureFace:
    def __init__(self, wire: Any) -> None:
        if isinstance(wire, list):
            self.Wires = [w for item in wire for w in getattr(item, "Wires", [item])]
        else:
            self.Wires = list(getattr(wire, "Wires", [wire]))
        self.Faces = [self]
        self.Edges = [e for w in self.Wires for e in getattr(w, "Edges", [])]

    @property
    def BoundBox(self) -> _PureBB:
        pts = [p for w in self.Wires for p in getattr(w, "points", [])]
        return _PureBB(pts)

    def fuse(self, other: Any) -> _PureFace:
        return _PureFace(self.Wires + list(getattr(other, "Wires", [])))

    def cut(self, other: Any) -> _PureFace:
        return _PureFace(self.Wires + list(getattr(other, "Wires", [])))

    def common(self, _other: Any) -> _PureFace:
        return _PureFace(self.Wires)

    def removeSplitter(self) -> _PureFace:
        return self

    def mirror(self, base: Any, normal: Any) -> _PureFace:
        return _PureFace([w.mirror(base, normal) for w in self.Wires])

    def transformed(self, mat: _PureMat, copy: bool = False, checkScale: bool = False) -> _PureFace:
        return _PureFace([w.transformed(mat, copy=copy, checkScale=checkScale) for w in self.Wires])


class _PureCompound:
    def __init__(self, shapes: list[Any]) -> None:
        self.shapes = list(shapes)
        self.Wires = [w for s in self.shapes for w in getattr(s, "Wires", [])]
        self.Faces = [f for s in self.shapes for f in getattr(s, "Faces", [])]
        self.Edges = [e for s in self.shapes for e in getattr(s, "Edges", [])]

    @property
    def BoundBox(self) -> _PureBB:
        pts = [p for w in self.Wires for p in getattr(w, "points", [])]
        return _PureBB(pts)

    def mirror(self, base: Any, normal: Any) -> _PureCompound:
        return _PureCompound([s.mirror(base, normal) for s in self.shapes])

    def transformed(self, mat: _PureMat, copy: bool = False, checkScale: bool = False) -> _PureCompound:
        return _PureCompound([s.transformed(mat, copy=copy, checkScale=checkScale) for s in self.shapes])

    def fuse(self, other: Any) -> _PureFace:
        return _PureFace(self.Wires + list(getattr(other, "Wires", [])))

    def cut(self, other: Any) -> _PureFace:
        return _PureFace(self.Wires + list(getattr(other, "Wires", [])))

    def common(self, _other: Any) -> _PureFace:
        return _PureFace(self.Wires)

    def removeSplitter(self) -> _PureCompound:
        return self


class _PurePart:
    Vector = _PureVec
    Matrix = _PureMat
    Face = _PureFace

    @staticmethod
    def Wire(edges: list[Any]) -> _PureWire:
        if len(edges) == 1 and isinstance(edges[0], _PureWire):
            return edges[0]
        pts: list[tuple[float, float]] = []
        for e in edges:
            verts = getattr(e, "Vertexes", [])
            if verts:
                if not pts:
                    pts.append((verts[0].X, verts[0].Y))
                pts.append((verts[-1].X, verts[-1].Y))
        return _PureWire(pts)

    @staticmethod
    def makePolygon(vecs: list[Any]) -> _PureWire:
        return _PureWire([(float(v[0]), float(v[1])) for v in vecs])

    @staticmethod
    def makeCircle(radius: float, center: Any = (0.0, 0.0, 0.0), _normal: Any = (0.0, 0.0, 1.0)) -> _PureWire:
        import math as _m

        cx = float(getattr(center, "x", center[0]))
        cy = float(getattr(center, "y", center[1]))
        r = float(radius)
        n = 16
        return _PureWire(
            [(cx + r * _m.cos(2.0 * _m.pi * i / n), cy + r * _m.sin(2.0 * _m.pi * i / n)) for i in range(n + 1)]
        )

    @staticmethod
    def Ellipse(center: Any, rx: float, ry: float) -> Any:
        import math as _m

        cx = float(getattr(center, "x", center[0]))
        cy = float(getattr(center, "y", center[1]))
        n = 16
        wire = _PureWire(
            [(cx + float(rx) * _m.cos(2.0 * _m.pi * i / n), cy + float(ry) * _m.sin(2.0 * _m.pi * i / n)) for i in range(n + 1)]
        )
        wire.toShape = lambda: wire  # type: ignore[attr-defined]
        return wire

    @staticmethod
    def makeCompound(shapes: list[Any]) -> _PureCompound:
        return _PureCompound(shapes)

    @staticmethod
    def makeFace(wires: Any, _maker: str = "") -> _PureFace:
        return _PureFace(wires)

    @staticmethod
    def Shell(faces: list[Any]) -> Any:
        return faces[0] if faces else _PureCompound([])


def _eval_subgraph_to_generated_shape(
    generator_id: str,
    params: dict[str, Any],
    output_mode: str,
) -> GeneratedShape:
    """Evaluate a subgraph generator in pure Python to a normalized ``GeneratedShape``."""
    import sys
    from .shape_generators import GeneratedLayer, _compute_bounds, _ensure_closed

    try:
        from .design_node import DesignGraphContext
        from .generator_library import get_subgraph_generator
        from .subgraph_eval import evaluate_subgraph_generator
    except Exception as exc:
        fld_logger.debug(f"[SubgraphShapeGenerator] Could not import subgraph evaluator: {exc}")
        return GeneratedShape(silhouettes=(), strokes=())

    sub = get_subgraph_generator(generator_id)
    if sub is None:
        return GeneratedShape(silhouettes=(), strokes=())

    prev_part = sys.modules.get("Part")
    prev_fc = sys.modules.get("FreeCAD")
    installed_shim = False
    if prev_part is None or prev_fc is None:
        sys.modules["Part"] = _PurePart  # type: ignore[assignment]
        sys.modules["FreeCAD"] = _PurePart  # type: ignore[assignment]
        installed_shim = True
    try:
        ctx = DesignGraphContext()
        if installed_shim:
            ctx.part_module = _PurePart  # type: ignore[attr-defined]
        values = {**params, "target_size": 1.0, "output_mode": output_mode}
        evaluated = evaluate_subgraph_generator(sub, values, ctx)
    except Exception as exc:
        fld_logger.debug(f"[SubgraphShapeGenerator] Pure-Python eval failed for {generator_id}: {exc}")
        return GeneratedShape(silhouettes=(), strokes=())
    finally:
        if installed_shim:
            if prev_part is None:
                sys.modules.pop("Part", None)
            else:
                sys.modules["Part"] = prev_part
            if prev_fc is None:
                sys.modules.pop("FreeCAD", None)
            else:
                sys.modules["FreeCAD"] = prev_fc

    silhouettes: list[list[tuple[float, float]]] = []
    strokes: list[list[tuple[float, float]]] = []
    per_key: dict[str, tuple[list[list[tuple[float, float]]], list[list[tuple[float, float]]]]] = {}
    for key, val in evaluated.items():
        if key in ("Layers", "Border", "Inset Border") or val is None:
            continue
        wires = getattr(val, "Wires", None)
        if not wires:
            continue
        k_sil: list[list[tuple[float, float]]] = []
        k_stk: list[list[tuple[float, float]]] = []
        for w in wires:
            pts = getattr(w, "points", None)
            if pts is None:
                verts = getattr(w, "OrderedVertexes", None) or getattr(w, "Vertexes", [])
                pts = [(float(v.X), float(v.Y)) for v in verts]
            if len(pts) < 2:
                continue
            closed = False
            if callable(getattr(w, "isClosed", None)):
                closed = bool(w.isClosed())
            if closed and output_mode != "single_line":
                p = _ensure_closed(list(pts))
                silhouettes.append(p)
                k_sil.append(p)
            else:
                p = list(pts)
                strokes.append(p)
                k_stk.append(p)
        per_key[key] = (k_sil, k_stk)

    layers: list[GeneratedLayer] = []
    if output_mode == "silhouette" and any(k in per_key for k in ("Back", "Base", "Upper", "Borders", "Stripes")):
        if silhouettes:
            layers.append(GeneratedLayer(role="base", cut=(silhouettes[0],), score=()))
            layers.append(GeneratedLayer(role="upper", cut=tuple(silhouettes), score=tuple(strokes)))

    sil_t = tuple(silhouettes)
    stk_t = tuple(strokes)
    return GeneratedShape(
        silhouettes=sil_t,
        strokes=stk_t,
        pivot=(0.0, 0.0),
        bounds=_compute_bounds(sil_t, stk_t),
        layers=tuple(layers),
    )
