# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.render.render_label

Render labels. An object's label is "<Doc>.<Obj>". An SDF part
registers each root branch as its own field, "<Doc>.<Obj>#<node id>", so that a change to
one branch rebakes only that branch. FreeCAD object names are identifiers and
never contain "#".

A Boolean's ghost cutter registers as `<Doc>.<Obj>#<boolean id>~ghost`.
"""
PART_SEP = "#"
GHOST_SUFFIX = "~ghost"


def ghost_node_id(boolean_id) -> str:
    """The branch id a Boolean's ghost publishes under: `<boolean id>~ghost`.
    Node ids never contain "~", so it can't collide with a branch."""
    return f"{boolean_id}{GHOST_SUFFIX}"


def is_ghost_label(label) -> bool:
    """True for a ghost's render label, `<Doc>.<Obj>#<boolean id>~ghost`."""
    return PART_SEP in label and label.endswith(GHOST_SUFFIX)


GLASS_SUFFIX = "~glass"


def glass_node_id(node_id) -> str:
    """The branch id a translucent node's glass publishes under: `<node id>~glass`.
    Node ids never contain "~", so it can't collide with a branch or a ghost."""
    return f"{node_id}{GLASS_SUFFIX}"


def is_glass_label(label) -> bool:
    """True for a glass node's render label, `<Doc>.<Obj>#<node id>~glass`."""
    return PART_SEP in label and label.endswith(GLASS_SUFFIX)


def is_overlay_label(label) -> bool:
    """True for a label drawn in the overlay volume: a ghost or a glass node."""
    return is_ghost_label(label) or is_glass_label(label)


def branch_label(object_label, node_id) -> str:
    """The render label of branch `node_id` of the object labelled `object_label`."""
    return f"{object_label}{PART_SEP}{node_id}"


COPY_SEP = "~copy"


def copy_label(label, n) -> str:
    """The render label of drawn copy `n` of the array registered as `label`. It belongs
    to the same object, and is no overlay."""
    return f"{label}{'' if PART_SEP in label else PART_SEP}{COPY_SEP}{n}"


def object_label(label) -> str:
    """The object label a render label belongs to: `label` itself for an object label."""
    return label.split(PART_SEP, 1)[0]


def labels_of(labels, obj_label) -> list:
    """The members of `labels` that are `obj_label` or one of its branch labels, in order."""
    prefix = obj_label + PART_SEP
    return [lb for lb in labels if lb == obj_label or lb.startswith(prefix)]
