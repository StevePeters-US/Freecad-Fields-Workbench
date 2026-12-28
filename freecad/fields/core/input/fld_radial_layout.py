# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""The radial menu's geometry and navigation, as plain data.

RadialMenuWidget (core/gui/radial_menu_widget.py) paints this and feeds it pointer
offsets; nothing here imports Qt, so every rule the pie follows is testable headless.

The menu is a pie in the manner of Blender's: up to PIE_SLOTS entries at compass slots,
picked by the pointer's direction from the centre at any distance. Angles are clockwise
from straight up, in Qt's y-down widget space.
"""
import math

from freecad.fields.core.input.fld_menu_tree import MenuItem, PIE_SLOT_NAMES, SEPARATOR

DEADZONE_RADIUS = 24.0   # px; nearer the centre than this is CENTRE
PIE_SLOTS = 8
# Clockwise degrees from straight up of the slot entry k sits in, in Blender's fill
# order: left, right, bottom, top, top-left, top-right, bottom-left, bottom-right.
SLOT_DEGREES = (270.0, 90.0, 180.0, 0.0, 315.0, 45.0, 225.0, 135.0)

CENTRE = "centre"
# The top level leaves these to Cancel (left) and Accept (right).
TOP_LEVEL_RESERVED = ("left", "right")


def visible_entries(items):
    """The entries the ring shows, in order: separators and empty submenus dropped.

    A submenu counts as empty when none of its own children would show.

    Raises:
        TypeError: an entry is neither MenuItem nor SEPARATOR, as in the list renderer.
    """
    out = []
    for item in items:
        if item is SEPARATOR:
            continue
        if not isinstance(item, MenuItem):
            raise TypeError(f"menu entry must be MenuItem or SEPARATOR, got {item!r}")
        if item.is_submenu and not visible_entries(item.children):
            continue
        out.append(item)
    return out


class PieOverflowError(ValueError):
    """A menu level has more entries than PIE_SLOTS."""


def pie_layout(items, reserved=()):
    """The pie's entries and their slots, as parallel lists sorted by slot index.

    An entry with `slot` set keeps that slot; a second claim on a taken slot is treated
    as unpinned. The rest fill the free slots in SLOT_DEGREES order, skipping every slot
    named in `reserved`: only an entry pinned to a reserved slot takes it.

    Args:
        reserved: Slot names (PIE_SLOT_NAMES) unpinned entries must leave empty.
            The top level passes TOP_LEVEL_RESERVED; submenus pass none.

    Raises:
        PieOverflowError: more unpinned entries than free slots. There is no overflow
            entry: a level that long is a menu-design error.
    """
    placed, loose = {}, []
    for item in visible_entries(items):
        k = PIE_SLOT_NAMES.index(item.slot) if item.slot else None
        if k is None or k in placed:
            loose.append(item)
        else:
            placed[k] = item
    free = [k for k in range(PIE_SLOTS)
            if k not in placed and PIE_SLOT_NAMES[k] not in reserved]
    if len(loose) > len(free):
        labels = [i.label for i in visible_entries(items)]
        cap = len(placed) + len(free)
        raise PieOverflowError(
            f"a menu level has {len(labels)} entries, more than its {cap} slots "
            f"(PIE_SLOTS {PIE_SLOTS}, reserved {', '.join(reserved) or 'none'}): "
            f"{', '.join(labels[:5])}{', ...' if len(labels) > 5 else ''}")
    placed.update(zip(free, loose))
    slots = sorted(placed)
    return [placed[k] for k in slots], slots


def slot_angle(slot):
    """Clockwise angle from straight up, in radians, of pie slot `slot` (0..PIE_SLOTS-1)."""
    return math.radians(SLOT_DEGREES[slot])


def slot_at(dx, dy, slots, deadzone=DEADZONE_RADIUS):
    """The entry the pointer offset (dx, dy) from the centre picks.

    Args:
        slots: The slot index each entry sits in (pie_layout's second list).

    Returns:
        CENTRE when hypot(dx, dy) < deadzone; else the index i into `slots` whose slot
        direction is nearest the pointer's, at any distance. A tie goes to the lower i.

    Raises:
        ValueError: `slots` is empty or longer than PIE_SLOTS.
    """
    if not 1 <= len(slots) <= PIE_SLOTS:
        raise ValueError(f"need 1..{PIE_SLOTS} slots, got {len(slots)}")
    if math.hypot(dx, dy) < deadzone:
        return CENTRE
    angle = math.degrees(math.atan2(dx, -dy))

    def off(i):
        return abs((angle - SLOT_DEGREES[slots[i]] + 180.0) % 360.0 - 180.0)
    return min(range(len(slots)), key=off)


def fit_centre(x, y, half_w, half_h, screen):
    """The pie centre nearest (x, y) whose box, `half_w` and `half_h` either side, lies
    inside `screen`, a (left, top, right, bottom) rectangle with right and bottom
    exclusive. On a screen smaller than the box, that axis is centred."""
    left, top, right, bottom = screen

    def fit(v, half, lo, hi):
        if hi - lo < 2 * half:
            return (lo + hi) / 2.0
        return min(max(v, lo + half), hi - half)
    return fit(x, half_w, left, right), fit(y, half_h, top, bottom)


class RadialMenuState:
    """Which level of a menu tree the pie shows, and what an LMB release does.

    The top level is the tree passed in. Choosing a submenu replaces the pie's
    entries with its children, same centre; the centre then means Back.
    """

    RUN = "run"
    CLOSE = "close"
    STAY = "stay"
    REASON = "reason"

    def __init__(self, items):
        entries, slots = pie_layout(items, reserved=TOP_LEVEL_RESERVED)
        if not entries:
            raise ValueError("a radial menu needs at least one visible entry")
        for item in entries:
            if item.is_submenu:
                self._check_levels(item.children)     # an oversize submenu fails at open
        self._stack = [(entries, slots)]
        self._titles = [None]
        self.last_label = None      # label of the leaf release()/pick() last handed out

    @staticmethod
    def _check_levels(items):
        """pie_layout over every level under `items`, so overflow raises up front."""
        for item in pie_layout(items)[0]:
            if item.is_submenu:
                RadialMenuState._check_levels(item.children)

    @property
    def entries(self):
        """The entries at the current level, at most PIE_SLOTS."""
        return self._stack[-1][0]

    @property
    def slots(self):
        """The slot index of each entry in `entries`."""
        return self._stack[-1][1]

    @property
    def depth(self):
        """0 at the top level, 1 inside a submenu, and so on."""
        return len(self._stack) - 1

    @property
    def title(self):
        """The current submenu's label, or None at the top level."""
        return self._titles[-1]

    @property
    def path(self):
        """Labels of the submenus entered so far, outermost first (empty at the top level)."""
        return tuple(self._titles[1:])

    def _push(self, item):
        self._stack.append(pie_layout(item.children))
        self._titles.append(item.label)

    def _pop(self):
        self._stack.pop()
        self._titles.pop()

    def hovered(self, dx, dy):
        """The index of the entry the pointer picks, or None on the centre."""
        part = slot_at(dx, dy, self.slots)
        return None if part == CENTRE else part

    def release(self, dx, dy):
        """Apply an LMB release at (dx, dy) and say what the widget does next.

        Returns:
            (RUN, action): close the pie, then run `action`.
            (CLOSE, None): close the pie, run nothing.
            (STAY, None): keep the pie open; `entries` may have changed.
            (REASON, text): a disabled entry was chosen; keep the pie open and show
                `text` (its `disabled_reason`) to the user.
        """
        part = slot_at(dx, dy, self.slots)
        if part == CENTRE:
            if self.depth == 0:
                return self.CLOSE, None
            self._pop()
            return self.STAY, None
        item = self.entries[part]
        if not item.enabled:
            return self.REASON, item.disabled_reason
        if item.is_submenu:
            self._push(item)
            return self.STAY, None
        self.last_label = item.label
        return self.RUN, item.action

    def hold_release(self, dx, dy):
        """Apply the RMB release that ends a hold, and say what the widget does next.

        Away from the centre it acts as release() does. In the centre the pie stays open
        at any depth (a quick click).
        """
        if slot_at(dx, dy, self.slots) == CENTRE:
            return self.STAY, None
        return self.release(dx, dy)

    def pick(self, dx, dy):
        """The enabled leaf under the pointer at an LMB release in a pick pie: its action,
        else None (the centre, a disabled entry, a submenu)."""
        part = slot_at(dx, dy, self.slots)
        if part == CENTRE:
            return None
        item = self.entries[part]
        if not item.enabled or item.is_submenu:
            return None
        self.last_label = item.label
        return item.action
