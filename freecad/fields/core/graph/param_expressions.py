# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Expression storage, evaluation, and dependency parsing for node parameters."""

import copy
import re

import FreeCAD

from freecad.fields.core import fld_logger
from ..sdf.primitive_sizes import points_with_sizes, sizes_from_points

EXPR_KEY = "_expr"

_LABEL_RE = re.compile(r"<<([^<>]+)>>")
_IDENT_BEFORE_DOT_RE = re.compile(r"(?<![.\w])([A-Za-z_][A-Za-z0-9_]*)\.")


class ExpressionError(ValueError):
    """An expression that does not evaluate to a number; the message is shown to the user."""


def expressions_of(params) -> dict:
    """{key: text} of `params`' expressions; {} when it has none or `_expr` is malformed."""
    if not isinstance(params, dict):
        return {}
    raw = params.get(EXPR_KEY)
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v) for k, v in raw.items() if isinstance(k, str) and isinstance(v, str)}


def with_expression(params, key, text) -> dict:
    """A copy of `params` with `text` (leading '=' and outer whitespace stripped) as `key`'s
    expression; an empty `text` removes it, and `_expr` goes when it empties."""
    out = dict(params) if isinstance(params, dict) else {}
    exprs = expressions_of(out)
    cleaned = text.strip() if isinstance(text, str) else ""
    if cleaned.startswith("="):
        cleaned = cleaned[1:].strip()
    if cleaned:
        exprs[key] = cleaned
    else:
        exprs.pop(key, None)
    if exprs:
        out[EXPR_KEY] = exprs
    else:
        out.pop(EXPR_KEY, None)
    return out


_MOVE_AXES = {"x": 0, "y": 1, "z": 2}
_ROTATE_AXES = {"yaw": 0, "pitch": 1, "roll": 2}
_IDENTITY_PLACEMENT = {"base": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0, 1.0]}


def _placement_of(params) -> dict:
    """A copy of the `placement` param (the identity when missing or not a dict)."""
    raw = params.get("placement") if isinstance(params, dict) else None
    if not isinstance(raw, dict):
        return copy.deepcopy(_IDENTITY_PLACEMENT)
    out = copy.deepcopy(raw)
    out.setdefault("base", [0.0, 0.0, 0.0])
    out.setdefault("rotation", [0.0, 0.0, 0.0, 1.0])
    return out


def _scale_triple(params) -> list:
    """The `scale` param as a new [sx, sy, sz]: a number is repeated, a missing one is 1.
    Raises KeyError when the stored value is neither a number nor a 3-list of numbers."""
    raw = params.get("scale", 1.0) if isinstance(params, dict) else 1.0
    if isinstance(raw, (list, tuple)):
        if len(raw) == 3 and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in raw):
            return [float(v) for v in raw]
    elif isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return [float(raw)] * 3
    raise KeyError("scale")


def _size_state(params):
    """(sdf_type, point vectors, sizes dict) of primitive `params`."""
    sdf_type = params.get("sdf_type", "")
    vecs = [FreeCAD.Vector(p[0], p[1], p[2]) for p in params.get("points") or []]
    return sdf_type, vecs, sizes_from_points(sdf_type, vecs)


def _key_kind(ntype, params, key):
    """How `key` addresses `params`: ('placement', 'move'|'rotate', index), ('scale', index)
    for `scale.x|y|z`, ('size', key),
    ('path', name, tail) or ('plain', key). A plain key is checked last, so a key that exists
    in `params` under its own name is never reinterpreted."""
    head, dot, tail = key.partition(".")
    if dot and head == "move" and tail in _MOVE_AXES:
        return ("placement", "move", _MOVE_AXES[tail])
    if dot and head == "rotate" and tail in _ROTATE_AXES:
        return ("placement", "rotate", _ROTATE_AXES[tail])
    if dot and head == "scale" and tail in _MOVE_AXES:
        return ("scale", _MOVE_AXES[tail])
    if ntype == "primitive" and not dot and key not in params:
        if key in _size_state(params)[2]:
            return ("size", key)
    if dot and key not in params:
        return ("path", head, tail)
    return ("plain", key)


def key_value(ntype, params, key):
    """The value `key` names in `params` (a node's params): a plain key, `name.<int>` (list
    entry), `name.<word>` (dict entry), a primitive size key (from `points`), or a placement
    key (`move.x|y|z` -> placement.base[i]; `rotate.yaw|pitch|roll` -> quaternion_to_ypr of
    placement.rotation; a missing placement reads as the identity; `scale` is plain). Raises
    KeyError when `key` names nothing."""
    from .field_nodes import quaternion_to_ypr
    params = params if isinstance(params, dict) else {}
    kind = _key_kind(ntype, params, key)
    if kind[0] == "placement":
        placement = _placement_of(params)
        if kind[1] == "move":
            return placement["base"][kind[2]]
        return quaternion_to_ypr(placement["rotation"])[kind[2]]
    if kind[0] == "scale":
        return _scale_triple(params)[kind[1]]
    if kind[0] == "size":
        return _size_state(params)[2][key]
    if kind[0] == "path":
        container = params.get(kind[1])
        tail = kind[2]
        try:
            if isinstance(container, list):
                index = _MOVE_AXES[tail] if (len(container) == 3 and tail in _MOVE_AXES) else int(tail)
                return container[index]
            if isinstance(container, dict):
                return container[tail]
        except (ValueError, IndexError) as e:
            fld_logger.debug(f"key_value: {key!r} names no entry: {e}")
        raise KeyError(key)
    return params[key]


def _rounded(old, value):
    """`value`, rounded to an int when `old` is an int (a bool is not an int here)."""
    if isinstance(old, int) and not isinstance(old, bool):
        return int(round(value))
    return value


def with_key_value(ntype, params, key, value) -> dict:
    """A copy of `params` with `key` set to `value` (same key kinds as key_value). A plain or
    path key whose stored value is an int (not a bool) gets round(value). A plain key that is
    not stored yet is added. A missing placement is the identity. A rotate key keeps the other
    two angles (ypr_to_quaternion). A `scale.x|y|z` key sets that component of `scale`, turning a
    stored number (or a missing scale) into a triple first. A size key goes through points_with_sizes. Raises KeyError
    when `key` names nothing (a path with no such entry, or a size the points cannot take)."""
    from .field_nodes import quaternion_to_ypr, ypr_to_quaternion
    out = dict(params) if isinstance(params, dict) else {}
    kind = _key_kind(ntype, out, key)
    if kind[0] == "placement":
        placement = _placement_of(out)
        if kind[1] == "move":
            placement["base"][kind[2]] = float(value)
        else:
            angles = list(quaternion_to_ypr(placement["rotation"]))
            angles[kind[2]] = float(value)
            placement["rotation"] = ypr_to_quaternion(*angles)
        out["placement"] = placement
    elif kind[0] == "scale":
        triple = _scale_triple(out)
        triple[kind[1]] = float(value)
        out["scale"] = triple
    elif kind[0] == "size":
        sdf_type, vecs, sizes = _size_state(out)
        sizes[key] = value
        new_pts = points_with_sizes(sdf_type, vecs, sizes)
        if new_pts is None:
            raise KeyError(f"{key}: Cannot apply size to primitive points")
        out["points"] = [[p.x, p.y, p.z] for p in new_pts]
    elif kind[0] == "path":
        container = copy.deepcopy(out.get(kind[1]))
        tail = kind[2]
        try:
            if isinstance(container, list):
                index = _MOVE_AXES[tail] if (len(container) == 3 and tail in _MOVE_AXES) else int(tail)
                container[index] = _rounded(container[index], value)
            elif isinstance(container, dict) and tail in container:
                container[tail] = _rounded(container[tail], value)
            else:
                raise KeyError(key)
        except (ValueError, IndexError) as exc:
            raise KeyError(key) from exc
        out[kind[1]] = container
    else:
        out[key] = _rounded(out.get(key), value)
    return out


def keep_driven(ntype, before, params, wired=()):
    """Put back, in `params` (a node's params after a write), the stored value of every key
    `params`' expressions or `wired` param wires drive, from `before` (the same params before
    the write): one entry for a list/dict entry key, one size for a size key, one component
    for a placement key. A driven key `before` doesn't have is removed from `params` (a plain
    key only; an entry that is not there is left). Edits `params` in place; returns it."""
    before = before if isinstance(before, dict) else {}
    for key in dict.fromkeys((*expressions_of(params), *wired)):
        try:
            stored = key_value(ntype, before, key)
        except KeyError:
            if "." not in key:
                params.pop(key, None)
            continue
        try:
            params.update(with_key_value(ntype, params, key, stored))
        except KeyError as e:
            fld_logger.debug(f"keep_driven: {key!r} cannot be put back: {e}")
    return params


def evaluate_expression(text, owner) -> float:
    """`owner.evalExpression(text)` as a float: a Quantity gives `.Value`, an int or float
    itself. Raises ExpressionError for no owner, an empty text, a text naming a Spreadsheet
    object (VarSets drive parameters), an engine error (any
    Exception; the engine's message is kept) or a result that is not a number (bool counts as
    not a number)."""
    if owner is None:
        raise ExpressionError("No owner object to evaluate expression")
    cleaned = text.strip() if isinstance(text, str) else ""
    if cleaned.startswith("="):
        cleaned = cleaned[1:].strip()
    if not cleaned:
        raise ExpressionError("Empty expression")
    doc = getattr(owner, "Document", None)
    for name in expression_objects(cleaned, doc):
        named = doc.getObject(name)
        if str(getattr(named, "TypeId", "")).startswith("Spreadsheet::"):
            raise ExpressionError("Spreadsheets can't drive a parameter; use a VarSet property")
    try:
        result = owner.evalExpression(cleaned)
    except Exception as exc:
        raise ExpressionError(str(exc) or type(exc).__name__) from exc
    if isinstance(result, bool):
        raise ExpressionError("Expression did not evaluate to a number")
    if isinstance(result, (int, float)):
        return float(result)
    val = getattr(result, "Value", None)
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    raise ExpressionError("Expression did not evaluate to a number")


def expression_objects(text, doc) -> list:
    """Names of the document objects `text` names, first-seen order, no repeats: each
    `<<Label>>` (doc.getObjectsByLabel) and each identifier directly before a '.' that is not
    itself after a '.' or a digit (doc.getObject). Names that resolve to nothing are left out.
    A parse of the text, never an evaluation."""
    if not isinstance(text, str) or not text or doc is None:
        return []
    seen = set()
    names = []

    def _add(obj):
        name = getattr(obj, "Name", None)
        if name and name not in seen:
            seen.add(name)
            names.append(name)

    matches = []
    for m in _LABEL_RE.finditer(text):
        matches.append((m.start(), "label", m.group(1)))
    stripped = _LABEL_RE.sub(lambda m: " " * (m.end() - m.start()), text)
    for m in _IDENT_BEFORE_DOT_RE.finditer(stripped):
        matches.append((m.start(), "ident", m.group(1)))
    matches.sort(key=lambda item: item[0])

    for _, kind, token in matches:
        if kind == "label":
            for obj in doc.getObjectsByLabel(token) or ():
                _add(obj)
        else:
            obj = doc.getObject(token)
            if obj is not None:
                _add(obj)
    return names


def resolve_params(ntype, params, owner) -> dict:
    """`params` with every expression replaced by its value (with_key_value, so a key can name
    a size, a list/dict entry or a placement component), and without `_expr`. `params` itself
    is returned when it has no expressions. Raises ExpressionError('<key>: <message>') for the
    first key that fails to evaluate or names nothing."""
    exprs = expressions_of(params)
    if not exprs:
        return params

    out = dict(params)
    out.pop(EXPR_KEY, None)
    for key, text in exprs.items():
        try:
            val = evaluate_expression(text, owner)
        except ExpressionError as exc:
            raise ExpressionError(f"{key}: {exc}") from exc
        try:
            out = with_key_value(ntype, out, key, val)
        except KeyError as exc:
            message = exc.args[0] if exc.args else key
            raise ExpressionError(
                message if str(message).startswith(f"{key}:") else f"{key}: names nothing in this node") from exc
    return out
