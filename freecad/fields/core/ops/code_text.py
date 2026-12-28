# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Code text <-> step list. Nothing here runs the text: it is parsed with `ast` into a step
list and only registered operations ever run. No eval, exec or compile; length and depth capped.
"""
import ast
import json

MAX_CHARS = 20000
MAX_DEPTH = 8


class CodeTextError(ValueError):
    """`problems` is a list of `{"line", "error"}`."""

    def __init__(self, problems):
        self.problems = problems
        super().__init__("; ".join(f"line {p['line']}: {p['error']}" for p in problems))


def _value(node, names, problems, depth=0):
    line = getattr(node, "lineno", 0)
    if depth > MAX_DEPTH:
        problems.append({"line": line, "error": f"values nest deeper than {MAX_DEPTH}"})
        return None
    if isinstance(node, ast.Constant) and not isinstance(node.value, (bytes, complex)) \
            and (node.value is None or isinstance(node.value, (bool, int, float, str))):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant) \
            and isinstance(node.operand.value, (int, float)) and not isinstance(node.operand.value, bool):
        return -node.operand.value
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_value(e, names, problems, depth + 1) for e in node.elts]
    if isinstance(node, ast.Dict):
        out = {}
        for k, v in zip(node.keys, node.values):
            if not (isinstance(k, ast.Constant) and isinstance(k.value, str)):
                problems.append({"line": line, "error": "dict keys must be text"})
                continue
            out[k.value] = _value(v, names, problems, depth + 1)
        return out
    if isinstance(node, ast.Name):
        if node.id not in names:
            problems.append({"line": line, "error": f"{node.id!r} is not an earlier step name"})
        return f"${node.id}"
    problems.append({"line": line, "error": f"{type(node).__name__} is not allowed here; a value is a "
                     "number, text, True, False, None, a list, tuple or dict of values, or an earlier name"})
    return None


def parse(text) -> dict:
    """Step list from `text`; raises CodeTextError with every problem and its line number."""
    if not isinstance(text, str):
        raise CodeTextError([{"line": 0, "error": "text expected"}])
    if len(text) > MAX_CHARS:
        raise CodeTextError([{"line": 0, "error": f"text is longer than {MAX_CHARS} characters"}])
    try:
        tree = ast.parse(text)
    except SyntaxError as e:
        raise CodeTextError([{"line": e.lineno or 0, "error": f"syntax error: {e.msg}"}])
    except (ValueError, RecursionError, MemoryError) as e:
        raise CodeTextError([{"line": 0, "error": f"cannot read the text: {e}"}])
    problems, steps, names = [], [], set()
    for stmt in tree.body:
        line = stmt.lineno
        sid, call = None, None
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            sid, call = stmt.targets[0].id, stmt.value
        elif isinstance(stmt, ast.Expr):
            call = stmt.value
        else:
            problems.append({"line": line, "error": f"{type(stmt).__name__} is not allowed; write "
                             "'name = operation(keyword=value, ...)' or 'operation(keyword=value, ...)'"})
            continue
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)):
            problems.append({"line": line, "error": "expected a call of a registered operation by name "
                             "(no attributes, lambdas, comprehensions or arithmetic)"})
            continue
        if call.args:
            problems.append({"line": line, "error": "positional values are not allowed; use keyword=value"})
        values = {}
        for kw in call.keywords:
            if kw.arg is None:
                problems.append({"line": line, "error": "**values are not allowed"})
                continue
            values[kw.arg] = _value(kw.value, names, problems)
        if sid is None:
            sid = f"step{len(steps) + 1}"
        if sid in names:
            problems.append({"line": line, "error": f"name {sid!r} is assigned twice; ids are unique"})
        names.add(sid)
        steps.append({"id": sid, "op": call.func.id, "values": values})
    if problems:
        raise CodeTextError(problems)
    return {"version": 1, "steps": steps}


def _lit(v):
    if isinstance(v, str) and v.startswith("$"):
        return v[1:]
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_lit(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{json.dumps(k)}: {_lit(x)}" for k, x in v.items()) + "}"
    return repr(v)


def to_text(step_list) -> str:
    """Text that `parse` turns back into `step_list`."""
    lines = []
    for st in step_list["steps"]:
        args = ", ".join(f"{k}={_lit(v)}" for k, v in (st.get("values") or {}).items())
        lines.append(f"{st['id']} = {st['op']}({args})")
    return "\n".join(lines) + ("\n" if lines else "")
