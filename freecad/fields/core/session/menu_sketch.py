# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""The menu sketcher's model: a menu tree as data with stable identities, the edits the
sketcher offers, the diff against the menu as shown, and the sketch file. Qt-free.

A sketch is the `menu_tree_data` list with two more keys per entry: "id" (the label path
at load time joined with "/", or "wish:<n>" for an added item; a separator is
"sep:<parent path>/<index>") and "wish" (True for an added item). An id never changes when
the entry is renamed or moved, so the diff can report a move as a move.
"""
import copy
import json
import os
import re
import time

from freecad.fields.core import fld_logger
from freecad.fields.core.input.fld_menu_tree import MenuItem, PIE_SLOT_NAMES, SEPARATOR

def translate(context, text):
    """`QApplication.translate`, imported on use: this module is Qt-free."""
    try:
        from PySide import QtWidgets
        return QtWidgets.QApplication.translate(context, text)
    except Exception as e:
        fld_logger.debug(f"[MenuSketch] not translated ({e}); using the source text")
        return text


FORMAT = 1
WISH_LABEL = "New item"
_SEP_LABEL = "(separator)"
_FILE_RE = re.compile(r"^sketch_(\d+)\.json$")


def from_tree(tree_data):
    """A deep copy of `menu_tree_data` output with `id` and `wish` on every entry."""
    return _stamp(copy.deepcopy(list(tree_data or [])), "")


def _stamp(entries, parent_path):
    seen = {}
    for index, entry in enumerate(entries):
        if entry.get("separator"):
            entry["id"] = f"sep:{parent_path}/{index}"
        else:
            base = f"{parent_path}/{entry['label']}" if parent_path else entry["label"]
            seen[base] = seen.get(base, 0) + 1
            entry["id"] = base if seen[base] == 1 else f"{base}#{seen[base]}"
        entry["wish"] = False
        if entry.get("children") is not None:
            _stamp(entry["children"], entry["id"])
    return entries


def _find(entries, entry_id, parent=None):
    """(list holding it, index, entry, parent entry or None), or None."""
    for index, entry in enumerate(entries):
        if entry["id"] == entry_id:
            return entries, index, entry, parent
        if entry.get("children") is not None:
            hit = _find(entry["children"], entry_id, entry)
            if hit:
                return hit
    return None


def find(sketch, entry_id):
    """(list holding the entry, its index, the entry, its parent entry or None), or None."""
    return _find(sketch, entry_id)


def _need(sketch, entry_id):
    hit = _find(sketch, entry_id)
    if hit is None:
        raise KeyError(f"no sketch entry with id {entry_id!r}")
    return hit


def _children_of(sketch, parent_id):
    if parent_id is None:
        return sketch
    entry = _need(sketch, parent_id)[2]
    if entry.get("separator"):
        raise ValueError("a separator cannot hold entries")
    if entry.get("children") is None:
        entry["children"] = []
        entry["shortcut"] = None
    return entry["children"]


def rename(sketch, entry_id, label):
    entry = _need(sketch, entry_id)[2]
    if entry.get("separator"):
        raise ValueError("a separator has no label")
    entry["label"] = label


def remove(sketch, entry_id):
    lst, index, _, _ = _need(sketch, entry_id)
    del lst[index]


def _walk(entries):
    for entry in entries:
        yield entry
        if entry.get("children") is not None:
            yield from _walk(entry["children"])


def add_wish(sketch, parent_id, index):
    """Insert a new leaf "New item" under `parent_id` (None: top level) at `index`.
    Returns its id."""
    used = [int(e["id"][5:]) for e in _walk(sketch)
            if e["id"].startswith("wish:") and e["id"][5:].isdigit()]
    new_id = f"wish:{max(used, default=0) + 1}"
    entry = {"label": WISH_LABEL, "enabled": True, "checked": None, "shortcut": None,
             "slot": None, "icon": None, "children": None, "id": new_id, "wish": True}
    _children_of(sketch, parent_id).insert(index, entry)
    return new_id


def move(sketch, entry_id, parent_id, index):
    """Move an entry under `parent_id` (None: top level). `index` is its position in the
    destination list once the entry has been taken out of its old place."""
    lst, old_index, entry, _ = _need(sketch, entry_id)
    if parent_id is not None:
        if parent_id == entry_id or any(e["id"] == parent_id for e in _walk(
                entry.get("children") or [])):
            raise ValueError(f"cannot move {entry_id!r} into itself or its own descendant")
        _need(sketch, parent_id)
    del lst[old_index]
    try:
        _children_of(sketch, parent_id).insert(index, entry)
    except Exception:
        lst.insert(old_index, entry)
        raise


def set_slot(sketch, entry_id, slot):
    if slot is not None and slot not in PIE_SLOT_NAMES:
        raise ValueError(f"slot {slot!r} is not one of {PIE_SLOT_NAMES}")
    entry = _need(sketch, entry_id)[2]
    if entry.get("separator"):
        raise ValueError("a separator has no pie slot")
    entry["slot"] = slot


def to_menu_items(sketch):
    """The sketch as `[MenuItem | SEPARATOR]` for the pie preview. Leaves get a no-op
    action; a submenu emptied by edits becomes a leaf."""
    out = []
    for entry in sketch:
        if entry.get("separator"):
            out.append(SEPARATOR)
            continue
        kids = entry.get("children")
        enabled = entry.get("enabled", True)
        # The sketch carries the entry's own reason (menu_tree_data); the sketch dialog
        # can't edit one, so an entry without it gets the general sentence.
        reason = None if enabled else (entry.get("disabled_reason") or translate(
            "MenuSketch", "Disabled in this menu sketch."))
        common = dict(label=entry["label"], checked=entry.get("checked"),
                      enabled=enabled, disabled_reason=reason, icon=entry.get("icon"),
                      slot=entry.get("slot"))
        if kids:
            out.append(MenuItem(children=to_menu_items(kids), **common))
        else:
            out.append(MenuItem(action=_noop, shortcut=entry.get("shortcut"), **common))
    return out


def _noop():
    pass


# ---------------------------------------------------------------- diff

def _flatten(entries, parent_id, labels, out):
    for index, entry in enumerate(entries):
        label = _SEP_LABEL if entry.get("separator") else entry["label"]
        path = labels + [label]
        out[entry["id"]] = {"parent": parent_id, "index": index, "path": path,
                            "label": label, "slot": entry.get("slot"),
                            "wish": entry.get("wish", False)}
        if entry.get("children") is not None:
            _flatten(entry["children"], entry["id"], path, out)


def _join(path):
    return " › ".join(path)


def _lis_ids(ids, rank):
    """The ids (in `ids` order) that form a longest increasing run of `rank`."""
    n = len(ids)
    best = [1] * n
    prev = [-1] * n
    for i in range(n):
        for j in range(i):
            if rank[ids[j]] < rank[ids[i]] and best[j] + 1 > best[i]:
                best[i], prev[i] = best[j] + 1, j
    if not n:
        return set()
    k = max(range(n), key=lambda i: (best[i], -i))
    keep = set()
    while k != -1:
        keep.add(ids[k])
        k = prev[k]
    return keep


def sketch_diff(original_tree_data, sketch):
    """The edits between the menu as shown and the sketch, one readable line each:
    removed, added wish, renamed, moved, slot (in that order). `[]` when equal."""
    orig, now = {}, {}
    _flatten(from_tree(original_tree_data), None, [], orig)
    _flatten(sketch, None, [], now)
    removed = [i for i in orig if i not in now]
    removed_set = set(removed)
    lines = [f"removed: {_join(orig[i]['path'])}" for i in removed
             if orig[i]["parent"] not in removed_set]
    lines += [f"added wish: {_join(info['path'])}" for i, info in now.items()
              if info["wish"] and i not in orig]
    lines += [f"renamed: {_join(orig[i]['path'])} → {now[i]['label']}"
              for i in orig if i in now and orig[i]["label"] != now[i]["label"]
              and not i.startswith("sep:")]
    # A move is a change of parent, or of order among the original siblings still there.
    moved = set()
    by_parent = {}
    for i, info in now.items():
        if i in orig:
            by_parent.setdefault(info["parent"], []).append(i)
    for parent, ids in by_parent.items():
        stay = [i for i in ids if orig[i]["parent"] == parent]
        moved.update(i for i in ids if orig[i]["parent"] != parent)
        rank = {i: orig[i]["index"] for i in stay}
        stay.sort(key=lambda i: now[i]["index"])
        moved.update(set(stay) - _lis_ids(stay, rank))
    for i in orig:
        if i not in moved:
            continue
        info = now[i]
        dest = "top level" if info["parent"] is None else _join(now[info["parent"]]["path"])
        lines.append(f"moved: {_join(orig[i]['path'])} → {dest}, position {info['index'] + 1}")
    for i, info in now.items():
        was = orig[i]["slot"] if i in orig else None
        if info["slot"] != was and not i.startswith("sep:"):
            lines.append(f"slot: {info['label']} → {info['slot'] or 'none'}")
    return lines


# ---------------------------------------------------------------- file

def _next_n(folder):
    nums = [int(m.group(1)) for n in os.listdir(folder) if (m := _FILE_RE.match(n))]
    return max(nums, default=0) + 1


def save(folder, sketch, original, tool, style):
    """Write `sketch_<n>.json` into `folder` (created if needed; n counts up) and return
    its path. `original` is the `menu_tree_data` of the menu as shown."""
    os.makedirs(folder, exist_ok=True)
    data = {"format": FORMAT,
            "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "tool": tool,
            "menu_style": style,
            "original": original,
            "sketch": sketch,
            "changes": sketch_diff(original, sketch)}
    path = os.path.join(folder, f"sketch_{_next_n(folder)}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    return path


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)
