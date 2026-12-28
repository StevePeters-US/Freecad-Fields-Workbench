# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Step-list runner: check a whole list, run it as one undo step, report each step.

A step list is `{"version": 1, "steps": [{"id", "op", "values"}, ...]}`. A string value
`"$id"` means the result of the earlier step `id`. Nothing here imports Qt or FreeCADGui.
"""
import hashlib
import json

from freecad.fields.core import fld_logger
from freecad.fields.core.ops import registry

VERSION = 1
UNDO_NAME = "Run Steps"


def _refs(value):
    """Every `$id` string inside `value` (nested lists and dicts included)."""
    if isinstance(value, str):
        if value.startswith("$"):
            yield value[1:]
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _refs(v)
    elif isinstance(value, dict):
        for v in value.values():
            yield from _refs(v)


def _substitute(value, results):
    if isinstance(value, str) and value.startswith("$"):
        return results[value[1:]]
    if isinstance(value, (list, tuple)):
        return [_substitute(v, results) for v in value]
    if isinstance(value, dict):
        return {k: _substitute(v, results) for k, v in value.items()}
    return value


def check(step_list) -> list:
    """Every problem in `step_list` as `{"id", "error"}`; [] when it is runnable. Writes nothing."""
    problems = []
    if not isinstance(step_list, dict):
        return [{"id": None, "error": "a step list is a mapping with 'version' and 'steps'"}]
    if step_list.get("version") != VERSION:
        problems.append({"id": None, "error": f"version must be {VERSION}, got {step_list.get('version')!r}"})
    steps = step_list.get("steps")
    if not isinstance(steps, list):
        return problems + [{"id": None, "error": "'steps' must be a list"}]
    seen = set()
    for i, st in enumerate(steps):
        sid = st.get("id") if isinstance(st, dict) else None
        label = sid if isinstance(sid, str) else f"#{i + 1}"
        if not isinstance(st, dict):
            problems.append({"id": label, "error": "a step is a mapping with 'id', 'op' and 'values'"})
            continue
        if not isinstance(sid, str) or not sid:
            problems.append({"id": label, "error": "step needs a text 'id'"})
        elif sid in seen:
            problems.append({"id": label, "error": f"duplicate step id {sid!r}"})
        values = st.get("values") or {}
        for ref in _refs(values):
            if ref not in seen:
                problems.append({"id": label, "error": f"'${ref}' names no earlier step"})
        if isinstance(sid, str):
            seen.add(sid)
        try:
            op = registry.get(st.get("op"))
        except ValueError as e:
            problems.append({"id": label, "error": str(e)})
            continue
        # A reference is checked above; validate the rest with refs stood in as plain names.
        stand_in = _substitute(values, {r: "<step>" for r in _refs(values)}) if isinstance(values, dict) else values
        try:
            registry.validate(op, stand_in)
        except ValueError as e:
            problems.append({"id": label, "error": str(e)})
    return problems


def _fingerprints(doc, name):
    """{node id: hash of its type, params and wires} for part `name`, {} if not a graph part."""
    obj = doc.getObject(name) if name else None
    try:
        g = json.loads(getattr(obj, "FieldGraphJson", "") or "{}")
    except ValueError:
        return {}
    out = {}
    for n in g.get("nodes", []):
        wires = sorted(json.dumps(w, sort_keys=True) for w in g.get("wires", [])
                       if n.get("id") in (w.get("from_node"), w.get("to_node")))
        blob = json.dumps({"t": n.get("type"), "p": n.get("params"), "w": wires}, sort_keys=True)
        out[n.get("id")] = hashlib.sha1(blob.encode()).hexdigest()[:12]
    return out


def _graph_errors(doc, names):
    errs = []
    for nm in names:
        obj = doc.getObject(nm)
        e = str(getattr(obj, "GraphError", "") or "") if obj is not None else ""
        if e:
            errs.append((nm, e))
    return errs


def run_steps(doc, step_list, dry_run=False) -> dict:
    """Check, then run `step_list` on `doc` as one undo step "Run Steps".

    Returns `{"ok", "steps": [{"id", "ok", "result", "error", "nodes", "objects"}],
    "objects", "problems"}`. On any problem nothing is written; a step that raises or leaves a
    GraphError aborts the transaction, so the document is as it was. `nodes` per step is a
    fingerprint of each node the step's part holds after the run, `objects` the objects it made.
    """
    problems = check(step_list)
    if problems:
        return {"ok": False, "steps": [], "objects": [], "problems": problems}
    steps = step_list["steps"]
    if dry_run:
        return {"ok": True, "steps": [{"id": s["id"], "ok": True, "result": None, "error": None}
                                      for s in steps], "objects": [], "problems": []}
    before = {o.Name for o in doc.Objects}
    doc.openTransaction(UNDO_NAME)
    results, report = {}, []
    try:
        for st in steps:
            op = registry.get(st["op"])
            values = registry.validate(op, _substitute(st.get("values") or {}, results))
            seen = {o.Name for o in doc.Objects}
            try:
                res = op.run(doc, **values)
            except Exception as e:
                report.append({"id": st["id"], "ok": False, "result": None, "error": str(e)})
                raise _StepFailed(st["id"], str(e))
            results[st["id"]] = res
            made = sorted({o.Name for o in doc.Objects} - seen)
            part = res.get("part") if isinstance(res, dict) else None
            report.append({"id": st["id"], "ok": True, "result": res, "error": None,
                           "objects": made, "nodes": {}, "_part": part})
        touched = {r["_part"] for r in report if r.get("_part")} | ({o.Name for o in doc.Objects} - before)
        doc.recompute()
        bad = _graph_errors(doc, sorted(touched))
        if bad:
            nm, msg = bad[0]
            failing = next((r for r in report if r.get("_part") == nm), report[-1])
            failing["ok"], failing["error"] = False, f"{nm}: {msg}"
            raise _StepFailed(failing["id"], failing["error"])
        for r in report:
            r["nodes"] = _fingerprints(doc, r.pop("_part", None))
        doc.commitTransaction()
    except _StepFailed as e:
        doc.abortTransaction()
        fld_logger.debug(f"run_steps aborted at step {e.step}: {e.message}")
        for r in report:
            r.pop("_part", None)
        return {"ok": False, "steps": report, "objects": [], "problems": [{"id": e.step, "error": e.message}]}
    except BaseException:
        doc.abortTransaction()
        raise
    return {"ok": True, "steps": report, "objects": sorted({o.Name for o in doc.Objects} - before),
            "problems": []}


class _StepFailed(Exception):
    def __init__(self, step, message):
        super().__init__(message)
        self.step, self.message = step, message
