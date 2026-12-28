# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""The menu tree: every operation the workbench offers, as data.

A menu is a list of MenuItem and SEPARATOR. FldMenuManager renders it as a QMenu
or, when the Menu Style preference is Radial, as a ring (RadialMenuWidget), so
nothing here knows about Qt.
"""
from dataclasses import dataclass
from typing import Callable, Optional

SEPARATOR = None

# The pie's slots by name, in the order of fld_radial_layout.SLOT_DEGREES.
PIE_SLOT_NAMES = ("left", "right", "bottom", "top",
                  "top_left", "top_right", "bottom_left", "bottom_right")


@dataclass
class MenuItem:
    """One menu entry: a leaf that runs an action, or a submenu.

    Attributes:
        label: Text shown to the user.
        action: Zero-argument callable run when the leaf is chosen. None on a submenu.
        children: The submenu's entries (MenuItem or SEPARATOR). None on a leaf.
        checked: None for a plain entry; True or False draws a check mark showing state.
        enabled: False greys the entry out, and its action never runs.
        disabled_reason: Required when disabled. Translated; shown when the disabled
            entry is chosen or its shortcut pressed.
        icon: Path to an icon file, or None.
        shortcut: Optional QKeySequence portable string (e.g. "Return", "Del", "Shift+A").
        slot: Optional pie slot (one of PIE_SLOT_NAMES) this entry keeps in a radial
            menu; the list menu ignores it.
    """
    label: str
    action: Optional[Callable[[], None]] = None
    children: Optional[list] = None
    checked: Optional[bool] = None
    enabled: bool = True
    disabled_reason: Optional[str] = None
    icon: Optional[str] = None
    shortcut: Optional[str] = None
    slot: Optional[str] = None

    def __post_init__(self):
        if not self.enabled and not self.disabled_reason:
            raise ValueError(
                f"MenuItem {self.label!r} is disabled with no disabled_reason")
        if self.slot is not None and self.slot not in PIE_SLOT_NAMES:
            raise ValueError(
                f"MenuItem {self.label!r}: slot {self.slot!r} is not one of {PIE_SLOT_NAMES}")
        if (self.action is None) == (self.children is None):
            raise ValueError(
                f"MenuItem {self.label!r} needs exactly one of action and children")
        if self.children is not None and self.shortcut is not None:
            raise ValueError(
                f"Submenu {self.label!r} cannot have a shortcut: only leaves run")

    @property
    def is_submenu(self):
        return self.children is not None


def _compare_entry(path, exp, found, out):
    """Append one line per difference between two matched entries (and their children)."""
    for key in ("enabled", "checked"):
        if exp.get(key) != found.get(key):
            out.append(f"{path}: {key} {exp.get(key)!r} != {found.get(key)!r}")
    exp_kids, found_kids = exp.get("children"), found.get("children")
    if exp_kids is None and found_kids is None:
        return
    if exp_kids is None or found_kids is None:
        out.append(f"{path}: {'submenu' if exp_kids is not None else 'leaf'} "
                   f"!= {'submenu' if found_kids is not None else 'leaf'}")
        return
    _diff_level(path, exp_kids, found_kids, out)


def _diff_level(prefix, expected, found, out):
    exp = [e for e in expected if not e.get("separator")]
    got = [f for f in found if not f.get("separator")]
    by_label = {}
    for f in got:
        by_label.setdefault(f["label"], []).append(f)
    unmatched_exp = []
    pairs = []
    for e in exp:
        bucket = by_label.get(e["label"])
        if bucket:
            pairs.append((e, bucket.pop(0)))
        else:
            unmatched_exp.append(e)
    matched = {id(f) for _, f in pairs}
    unmatched_got = [f for f in got if id(f) not in matched]

    def path_of(label):
        return f"{prefix} › {label}" if prefix else label

    for e, f in pairs:
        _compare_entry(path_of(e["label"]), e, f, out)
    # What is left on both sides, in order, is a rename; any surplus is missing or added.
    for e, f in zip(unmatched_exp, unmatched_got):
        path = path_of(e["label"])
        out.append(f"{path}: label {e['label']!r} != {f['label']!r}")
        _compare_entry(path, e, f, out)
    for e in unmatched_exp[len(unmatched_got):]:
        out.append(f"{path_of(e['label'])}: missing")
    for f in unmatched_got[len(unmatched_exp):]:
        out.append(f"{path_of(f['label'])}: added")


def menu_tree_diff(expected, found):
    """The differences between two `menu_tree_data` lists, one readable line each, with the
    path of labels from the root (`"Edges › Fillet: label 'Fillet' != 'Round'"`). A label
    changed, an item missing or added, `enabled` or `checked` changed. Separators and `icon`
    are ignored. `[]` when equal. Pure."""
    out = []
    _diff_level("", expected or [], found or [], out)
    return out


def menu_tree_data(items):
    """The menu tree as JSON-ready data: a list with one dict per entry,
    {"label", "enabled", "disabled_reason", "checked", "shortcut", "slot", "icon",
    "children"} for a
    MenuItem (children: the same form, or None for a leaf) and {"separator": True}
    for SEPARATOR. Actions are left out."""
    out = []
    for item in items:
        if item is SEPARATOR:
            out.append({"separator": True})
            continue
        out.append({
            "label": item.label,
            "enabled": item.enabled,
            "disabled_reason": item.disabled_reason,
            "checked": item.checked,
            "shortcut": item.shortcut,
            "slot": item.slot,
            "icon": item.icon,
            "children": menu_tree_data(item.children) if item.children is not None else None,
        })
    return out
