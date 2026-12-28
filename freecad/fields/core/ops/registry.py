# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""The operation registry: name, typed parameters, and the function that does it.

`run(doc, **values)` returns a dict of plain values (object names, node ids), never live
objects. `describe()` is JSON-ready and is what the runner, the code node and the MCP tools read.
"""
import math
from dataclasses import dataclass
from typing import Any, Callable, Optional, Tuple

KINDS = ("number", "integer", "bool", "text", "choice", "vector", "points", "ref", "path", "params", "list")
_NO_DEFAULT = object()


@dataclass(frozen=True)
class Param:
    name: str
    kind: str
    help: str
    default: Any = _NO_DEFAULT
    required: bool = False
    unit: str = ""
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    choices: Tuple[str, ...] = ()
    length: int = 3  # components of a `vector`

    def __post_init__(self):
        if self.kind not in KINDS:
            raise ValueError(f"parameter {self.name!r}: unknown kind {self.kind!r}")
        if not self.help:
            raise ValueError(f"parameter {self.name!r} needs a help text")
        if self.kind == "choice" and not self.choices:
            raise ValueError(f"choice parameter {self.name!r} needs choices")

    @property
    def has_default(self):
        return self.default is not _NO_DEFAULT


@dataclass(frozen=True)
class Operation:
    name: str
    summary: str
    params: Tuple[Param, ...]
    run: Callable
    returns: str
    read_only: bool = False


_OPS: dict = {}


def _load_builtin():
    """Register the built-in operations (`core/ops/builtin.py`) on first use. Every reader of
    `_OPS` calls this: nothing else imports builtin in a real session."""
    from freecad.fields.core.ops import builtin  # noqa: F401  (registers on import)


def register(op: Operation) -> Operation:
    if op.name in _OPS:
        raise ValueError(f"operation {op.name!r} is already registered")
    seen = set()
    for p in op.params:
        if p.name in seen:
            raise ValueError(f"operation {op.name!r}: duplicate parameter {p.name!r}")
        seen.add(p.name)
    _OPS[op.name] = op
    return op


def unregister(name: str) -> None:
    _OPS.pop(name, None)


def get(name: str) -> Operation:
    _load_builtin()
    try:
        return _OPS[name]
    except KeyError:
        raise ValueError(f"unknown operation {name!r}; known: {sorted(_OPS)}")


def names() -> list:
    _load_builtin()
    return sorted(_OPS)


def _num(p, v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError(f"parameter {p.name!r}: expected a number, got {v!r}")
    v = float(v)
    if not math.isfinite(v):
        raise ValueError(f"parameter {p.name!r}: {v!r} is not a finite number")
    return v


def _range(p, v):
    if p.minimum is not None and v < p.minimum:
        raise ValueError(f"parameter {p.name!r}: {v!r} is below the minimum {p.minimum}")
    if p.maximum is not None and v > p.maximum:
        raise ValueError(f"parameter {p.name!r}: {v!r} is above the maximum {p.maximum}")


def _one(p: Param, v):
    k = p.kind
    if k == "number":
        v = _num(p, v)
        _range(p, v)
        return v
    if k == "integer":
        if isinstance(v, float) and math.isfinite(v) and v == int(v):
            v = int(v)
        if isinstance(v, bool) or not isinstance(v, int):
            raise ValueError(f"parameter {p.name!r}: expected an integer, got {v!r}")
        _range(p, v)
        return v
    if k == "bool":
        if not isinstance(v, bool):
            raise ValueError(f"parameter {p.name!r}: expected true or false, got {v!r}")
        return v
    if k in ("text", "path"):
        if not isinstance(v, str):
            raise ValueError(f"parameter {p.name!r}: expected text, got {v!r}")
        return v
    if k == "choice":
        if v not in p.choices:
            raise ValueError(f"parameter {p.name!r}: {v!r} is not one of {list(p.choices)}")
        return v
    if k == "vector":
        if not isinstance(v, (list, tuple)) or len(v) != p.length:
            raise ValueError(f"parameter {p.name!r}: expected {p.length} numbers, got {v!r}")
        out = [_num(p, c) for c in v]
        for c in out:
            _range(p, c)
        return out
    if k == "points":
        if not isinstance(v, (list, tuple)) or not v:
            raise ValueError(f"parameter {p.name!r}: expected a list of [x, y, z] points, got {v!r}")
        return [_one(Param(p.name, "vector", "point"), pt) for pt in v]
    if k == "ref":
        items = v if isinstance(v, (list, tuple)) else [v]
        if not items or not all(isinstance(i, (str, dict)) for i in items):
            raise ValueError(f"parameter {p.name!r}: expected an object name or a step result "
                             f"(or a list of them), got {v!r}")
        return v
    if k == "list":
        if not isinstance(v, (list, tuple)):
            raise ValueError(f"parameter {p.name!r}: expected a list, got {v!r}")
        return list(v)
    if k == "params":
        if not isinstance(v, dict):
            raise ValueError(f"parameter {p.name!r}: expected a mapping, got {v!r}")
        return dict(v)
    raise ValueError(f"parameter {p.name!r}: unhandled kind {k!r}")  # pragma: no cover


def validate(op: Operation, values: dict) -> dict:
    """Clean values for `op` (defaults filled in), or ValueError naming the parameter."""
    values = dict(values or {})
    known = {p.name for p in op.params}
    unknown = sorted(set(values) - known)
    if unknown:
        raise ValueError(f"operation {op.name!r}: unknown parameter(s) {unknown}; valid: {sorted(known)}")
    out = {}
    for p in op.params:
        if p.name in values:
            out[p.name] = _one(p, values[p.name])
        elif p.required:
            raise ValueError(f"operation {op.name!r}: missing required parameter {p.name!r}")
        elif p.has_default:
            out[p.name] = p.default
    return out


def _describe_param(p: Param) -> dict:
    d = {"name": p.name, "kind": p.kind, "required": p.required, "help": p.help}
    if p.has_default:
        d["default"] = p.default
    for key in ("unit", "minimum", "maximum"):
        if getattr(p, key) not in (None, ""):
            d[key] = getattr(p, key)
    if p.choices:
        d["choices"] = list(p.choices)
    if p.kind == "vector":
        d["length"] = p.length
    return d


def describe(name=None):
    """JSON-ready description of operation `name`, or of all of them (a list)."""
    def one(op):
        return {"name": op.name, "summary": op.summary, "read_only": op.read_only,
                "returns": op.returns, "params": [_describe_param(p) for p in op.params]}
    _load_builtin()
    if name is not None:
        return one(get(name))
    return [one(_OPS[n]) for n in sorted(_OPS)]
