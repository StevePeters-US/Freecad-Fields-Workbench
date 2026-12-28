# SPDX-License-Identifier: CC-BY-NC-SA-4.0
import dataclasses
import os

import FreeCADGui
from PySide import QtCore, QtGui, QtWidgets
from freecad.fields import ICONS_DIR
from freecad.fields.core import fld_logger
from freecad.fields.core.input.fld_menu_tree import MenuItem, SEPARATOR, menu_tree_data
from freecad.fields.core.input.fld_radial_layout import visible_entries
from freecad.fields.core.session import recorder as _session_recorder
from freecad.fields.ui_helpers import run_entry, show_reason


def _record(kind, **data):
    """Record one menu event; a recording failure must never break the menu."""
    try:
        _session_recorder.record(kind, **data)
    except Exception as e:
        fld_logger.error(f"[Session] menu event {kind} not recorded: {e}")


def _record_shown(style, items):
    """Record that a menu opened, with its tree as the user saw it."""
    try:
        tree = menu_tree_data(items)
    except Exception as e:
        fld_logger.error(f"[Session] menu tree not recorded: {e}")
        return
    _record("menu_shown", style=style, tree=tree)


def _recording_items(items, path=()):
    """A copy of the tree in which each leaf's action first records
    menu_pick(path=[labels from the root]) and then calls the original. SEPARATOR passes
    through; the given tree is not changed. Call only while recording."""
    out = []
    for item in items:
        if item is SEPARATOR:
            out.append(item)
            continue
        here = path + (item.label,)
        if item.is_submenu:
            out.append(dataclasses.replace(item, children=_recording_items(item.children, here)))
            continue

        def run(fn=item.action, labels=list(here)):
            _record("menu_pick", path=labels)
            return fn()
        out.append(dataclasses.replace(item, action=run))
    return out


def _recording_click(on_click):
    """`on_click` of a pick pie, recording menu_pick(path=[], click=True) first."""
    def run(*args, **kwargs):
        _record("menu_pick", path=[], click=True)
        return on_click(*args, **kwargs)
    return run


def _run_command_action(command):
    """A menu-item callable that runs `command` via `FreeCADGui.runCommand`.

    Every `_build_*_menu`/`_build_*_submenu` method redefined this identical
    one-line closure locally as `cmd(c)`; hoisted here so it lands once.
    """
    return lambda checked=False, command=command: FreeCADGui.runCommand(command)


_NOTHING_TO_CANCEL = "Nothing to cancel"


def _idle_cancel():
    """The greyed Cancel an idle or selection pie pins `left`, so Cancel never moves."""
    return MenuItem("Cancel", action=lambda: None, enabled=False,
                    disabled_reason=_NOTHING_TO_CANCEL, slot="left")


def _hide_nothing(command):
    return False


#: Whether a registry command is left out of the RMB menus. The workbench sets it to
#: the experimental-flag module's `is_hidden` at Initialize (`init_gui.py`), so this module
#: need not import it (the change-aware selector follows imports).
_is_hidden = _hide_nothing


def set_hidden_predicate(predicate):
    """Install `predicate(command) -> bool`; None restores hide-nothing."""
    global _is_hidden
    _is_hidden = predicate or _hide_nothing


def _resolve_icon(name):
    """The path a QIcon can load for a command's Pixmap `name`.

    An existing file path stays as it is; else the SVG of that name in ICONS_DIR; else
    FreeCAD's own Qt resource (":/icons/..."); else `name` unchanged.
    """
    if os.path.isabs(name) and os.path.isfile(name):
        return name
    file_name = name if name.lower().endswith(".svg") else name + ".svg"
    local = os.path.join(ICONS_DIR, file_name)
    if os.path.isfile(local):
        return local
    resource = ":/icons/" + file_name
    try:
        if QtCore.QFile.exists(resource) is True:
            return resource
    except Exception as e:
        fld_logger.debug(f"[Menu] icon resource {resource} not checked: {e}", category="input")
    return name


def _command_icon(command):
    """The icon of registry command `command` as `MenuItem.icon`, or None when it has none.

    FreeCAD's command object gives it in getInfo(); a plain Python command in
    GetResources(). An unregistered command or a failure is logged and gives None.
    """
    try:
        command_obj = FreeCADGui.Command.get(command)
        if command_obj is None:
            fld_logger.debug(f"[Menu] command {command} is not registered", category="input")
            return None
        if hasattr(command_obj, "getInfo"):
            name = command_obj.getInfo().get("pixmap")
        else:
            name = command_obj.GetResources().get("Pixmap")
        return _resolve_icon(name) if name else None
    except Exception as e:
        fld_logger.error(f"[Menu] icon of {command} not read: {e}")
        return None


def _command_item(label, command):
    """A leaf that runs `command`, with its icon, greyed out when FreeCAD says it can't run now.

    None for an experimental command while the flag is off; the builder drops it.
    """
    if _is_hidden(command):
        return None
    icon = _command_icon(command)
    enabled = True
    try:
        command_obj = FreeCADGui.Command.get(command)
        if command_obj is not None:
            enabled = bool(command_obj.isActive())
    except Exception as e:
        fld_logger.debug(f"[Menu] state of {command} not read: {e}", category="input")
    # FreeCAD's isActive() gives no reason, so the reason is general.
    reason = None if enabled else QtWidgets.QApplication.translate(
        "FldMenu", "Not available right now.")
    return MenuItem(label, action=_run_command_action(command), icon=icon, enabled=enabled,
                    disabled_reason=reason)


#: Short menu labels of the commands under Add; the submenu already says what kind they are.
_ADD_LABELS = {
    'Fields_WorkPlane': "Work Plane",
    'Fields_WorkplaneLayerStack': "Layer Stack",
    'Fields_Toggle25DLock': "2.5D Lock",
    'Fields_CreateCurve': "Curve",
    'Fields_CreatePoint': "Point",
    'Fields_ConvertToCurve': "Convert to Curve",
    'Fields_OpenSketcher': "Open Sketcher",
    'Fields_Create2DRectangle': "Rectangle",
    'Fields_Create2DRoundedRectangle': "Rounded Rectangle",
    'Fields_Create2DCircle': "Circle",
    'Fields_Create2DEllipse': "Ellipse",
    'Fields_Create2DPolygon': "Polygon",
    'Fields_Create2DStar': "Star",
    'Fields_Create2DText': "Text",
    'Fields_Create2DBanner': "Banner",
    'Fields_Create2DVine': "Vine",
    'Fields_Extrude': "Extrude",
    'Fields_CreateRevolve': "Revolve",
    'Fields_Loft': "Loft",
    'Fields_CurvePipe': "Pipe",
    'Fields_FillCurve': "Fill",
    'Fields_CreateBox': "Box",
    'Fields_CreateSphere': "Sphere",
    'Fields_CreateCylinder': "Cylinder",
    'Fields_CreateTorus': "Torus",
    'Fields_CreateNoiseModifier': "Noise",
    'Fields_CreateHeightmapModifier': "Heightmap",
    'Fields_Twist': "Twist",
    'Fields_Bend': "Bend",
    'Fields_Lattice': "Lattice",
    'Fields_GravityWell': "Gravity Well",
    'Fields_Array': "Array",
    'Fields_Panel': "Panel",
    'Fields_DeformCageFromPrimitive': "Deform Cage",
    'Fields_CageFromSurfaces': "Cage from Surfaces",
    'Fields_EditCage': "Edit Cage",
    'Fields_SculptBrush': "Sculpt Brush",
    'Fields_ConvertToVoxelField': "Convert to Voxel Field",
    'Fields_CreateVoxelField': "Voxel Field",
    'Fields_ConvertToBrush': "Convert to Brush",
}


def _toolbar_items(*names):
    """The leaves for `names`, in order; the name of a toolbar dropdown gives its commands."""
    from freecad.fields.commands.cmd_groups import GROUPS
    leaves = [leaf for name in names
              for leaf in (GROUPS[name][0] if name in GROUPS else (name,))]
    items = [_command_item(_ADD_LABELS[leaf], leaf) for leaf in leaves]
    return [i for i in items if i is not None]


def _group_submenu(group, *more, slot=None):
    """A toolbar dropdown as a submenu: its own name and commands, then the commands `more`."""
    from freecad.fields.commands.cmd_groups import GROUPS
    return MenuItem(QtWidgets.QApplication.translate(group, GROUPS[group][1]),
                    children=_toolbar_items(group, *more), slot=slot)


def _qmenu_highlighted(menu):
    """Label path of the active entry of a QMenu, following active actions into visible
    submenus; None when nothing is active."""
    path = []
    while menu is not None:
        action = menu.activeAction()
        if action is None:
            break
        path.append(action.text())
        menu = action.menu()
        if menu is not None and not menu.isVisible():
            break
    return path or None


def _qmenu_tree(menu):
    out = []
    for action in menu.actions():
        if action.isSeparator():
            continue
        entry = {"label": action.text()}
        sub = action.menu()
        if sub is not None:
            entry["children"] = _qmenu_tree(sub)
        if not action.isEnabled():
            entry["enabled"] = False
        out.append(entry)
    return out


def qmenu_info(menu):
    """A plain QMenu (one FldMenuManager doesn't own, e.g. a node editor card's) as data:
    {"style": "qmenu", "tree", "highlighted"}, or None when it isn't visible. Separators
    are skipped; a disabled entry carries "enabled": False. Never raises: a failure is
    logged and gives None."""
    try:
        if menu is None or not menu.isVisible():
            return None
        return {"style": "qmenu", "tree": _qmenu_tree(menu),
                "highlighted": _qmenu_highlighted(menu)}
    except Exception as e:
        fld_logger.error(f"[Session] QMenu info not read: {e}")
        return None


class _DisabledEntryWidget(QtWidgets.QWidget):
    """The row of a disabled List entry: icon, check mark, label and right-aligned
    shortcut, as an enabled entry shows them, in the palette's disabled text colour.

    A release of any mouse button on the row calls `on_click()` (the reason) and is
    accepted, so the menu runs nothing.
    """

    def __init__(self, item, on_click):
        super().__init__()
        self._on_click = on_click
        pal = self.palette()
        pal.setColor(QtGui.QPalette.WindowText,
                     pal.color(QtGui.QPalette.Disabled, QtGui.QPalette.WindowText))
        self.setPalette(pal)
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(8, 4, 8, 4)
        if item.icon:
            icon = QtWidgets.QLabel()
            icon.setPixmap(QtGui.QIcon(item.icon).pixmap(16, 16))
            row.addWidget(icon)
        row.addWidget(QtWidgets.QLabel(("✓ " if item.checked else "") + item.label))
        row.addStretch(1)
        if item.shortcut:
            row.addWidget(QtWidgets.QLabel(item.shortcut))

    def mouseReleaseEvent(self, event):
        self._on_click()
        event.accept()


class FldMenuManager:
    """Handles dynamic context menus and UI interactions."""
    _instance = None

    @classmethod
    def get_instance(cls):
        if cls._instance is None:
            cls._instance = FldMenuManager()
        return cls._instance

    def __init__(self):
        self._menu_open = False
        self._active_menu = None
        self._open_items = None       # the unwrapped tree of the open menu (for a note)
        self._open_style = None       # "list" | "radial" | "pick" while a menu is open
        self._last_shown = None       # last_shown(): survives the menu closing

    def _remember_shown(self, items, style):
        """Keep the menu just shown as data for last_shown(); never raises."""
        try:
            from freecad.fields.core.input.fld_tool_manager import FldToolManager
            tool = FldToolManager.get_instance().get_active_tool()
            self._last_shown = {"tool": type(tool).__name__ if tool is not None else None,
                                "style": style, "tree": menu_tree_data(items)}
        except Exception as e:
            fld_logger.error(f"[Session] last menu not kept: {e}")

    def last_shown(self):
        """The last Fields menu shown, kept after it closes: {"tool": class name or None,
        "style", "tree": menu_tree_data}, or None before any. Data only, no actions."""
        return self._last_shown

    def is_menu_active(self):
        return self._menu_open

    def active_menu_widget(self):
        """The open menu's widget (QMenu or RadialMenuWidget), or None."""
        return self._active_menu if self._menu_open else None

    def open_menu_info(self):
        """The open menu as data: {"style", "tree", "highlighted"}, or None when none is open.

        `highlighted` is the label path of the entry under the pointer, or None. A failure
        reading either part is logged and gives None for that part; this never raises.
        """
        if not self._menu_open or self._open_items is None:
            return None
        try:
            tree = menu_tree_data(self._open_items)
        except Exception as e:
            fld_logger.error(f"[Session] open menu tree not read: {e}")
            tree = None
        return {"style": self._open_style, "tree": tree, "highlighted": self._highlighted_path()}

    def _highlighted_path(self):
        try:
            widget = self._active_menu
            if self._open_style == "list":
                return _qmenu_highlighted(widget)
            return widget.hovered_path()
        except Exception as e:
            fld_logger.error(f"[Session] highlighted menu entry not read: {e}")
            return None

    def close_open_menu(self):
        """Close the open menu popup, if any; its hide handler runs as for any close."""
        if not self._menu_open or self._active_menu is None:
            return
        try:
            self._active_menu.close()
        except Exception as e:
            fld_logger.error(f"[Session] open menu not closed: {e}")

    def pick_path(self, labels):
        """Replay a pick: choose the leaf at `labels` (from the root) in the open menu.

        Returns (ok, reason); reasons "no menu open", "no item <path>", "disabled <path>".
        Found: the menu closes now and the item's action runs on the next event-loop turn,
        as a real pick does (list: after the popup hides; radial: from the ring's closeEvent).
        While recording the action is the recording copy, so the pick still records.
        """
        path = " › ".join(labels)
        if not self._menu_open or self._open_items is None:
            return False, "no menu open"
        items = _recording_items(self._open_items) if _session_recorder.ACTIVE else self._open_items
        leaf = None
        for label in labels:
            leaf = next((i for i in items if i is not SEPARATOR and i.label == label), None)
            if leaf is None:
                return False, f"no item {path}"
            items = leaf.children or []
        if leaf is None or leaf.is_submenu:
            return False, f"no item {path}"
        if not leaf.enabled:
            return False, f"disabled {path}"
        self.close_open_menu()

        QtCore.QTimer.singleShot(0, lambda: run_entry(leaf.action, leaf.label))
        return True, ""

    def _build_dynamic_menu(self, menu, items):
        """Render a menu tree into `menu`. Items are MenuItem or SEPARATOR."""
        for item in items:
            if item is SEPARATOR:
                menu.addSeparator()
                continue
            if not isinstance(item, MenuItem):
                raise TypeError(f"menu entry must be MenuItem or SEPARATOR, got {item!r}")
            if item.is_submenu:
                if not item.children:
                    continue                      # an empty submenu is not shown
                if not item.enabled:
                    self._add_disabled_entry(menu, item)
                    continue
                sub = menu.addMenu(item.label)
                if item.icon:
                    sub.setIcon(QtGui.QIcon(item.icon))
                self._build_dynamic_menu(sub, item.children)
                continue
            if not item.enabled:
                self._add_disabled_entry(menu, item)
                continue
            act = menu.addAction(item.label)
            if item.icon:
                act.setIcon(QtGui.QIcon(item.icon))
            if item.checked is not None:
                act.setCheckable(True)
                act.setChecked(item.checked)
            if item.shortcut:
                act.setShortcut(QtGui.QKeySequence(item.shortcut))
                act.setShortcutVisibleInContextMenu(True)
            act.triggered.connect(
                lambda checked=False, fn=item.action, name=item.label: run_entry(fn, name))

    @staticmethod
    def _add_disabled_entry(menu, item):
        """A disabled entry: it stays Qt-enabled so choosing it can say why (context_menu
        rule 5). It is a QWidgetAction holding a `_DisabledEntryWidget`, which draws the
        icon, check mark, label and shortcut in the palette's disabled text colour and
        takes a release of any mouse button itself (a QWidgetAction's widget gets the
        click, so the menu's own any-button trigger never runs). Enter on it still fires
        `triggered`. Its tooltip is the reason. A disabled submenu shows no children."""
        reason = item.disabled_reason
        act = QtWidgets.QWidgetAction(menu)
        act.setDefaultWidget(_DisabledEntryWidget(item, lambda: show_reason(reason)))
        act.setText(item.label)
        act.setToolTip(reason)
        menu.setToolTipsVisible(True)
        menu.addAction(act)
        act.triggered.connect(lambda checked=False: show_reason(reason))
        return act

    def _on_menu_hide(self):
        was_open = self._menu_open
        self._menu_open = False
        self._active_menu = None
        self._open_items = None
        self._open_style = None
        if was_open and _session_recorder.ACTIVE:
            _record("menu_closed")

    def trigger_dynamic_menu(self, items):
        if not items or self._menu_open:
            return False
        from freecad.fields.core.fld_settings import get_menu_style, MENU_STYLE_RADIAL
        if get_menu_style() == MENU_STYLE_RADIAL:
            return self._trigger_radial_menu(items, style="radial")

        try:
            if not visible_entries(items):
                fld_logger.debug("Menu not shown: no visible entries")
                return False
            build_items = _recording_items(items) if _session_recorder.ACTIVE else items
            self._active_menu = QtWidgets.QMenu()
            self._build_dynamic_menu(self._active_menu, build_items)
            self._active_menu.aboutToHide.connect(self._on_menu_hide)
            self._menu_open = True
            self._open_items, self._open_style = items, "list"
            self._remember_shown(items, "list")
            if _session_recorder.ACTIVE:
                _record_shown("list", items)
            QtCore.QTimer.singleShot(0, lambda: self._active_menu.exec_(QtGui.QCursor.pos()))
            return True
        except Exception as e:
            fld_logger.error(f"Error triggering dynamic menu: {e}")
            self._menu_open = False
            return False

    def trigger_pick_menu(self, items, on_click=None):
        """Open a long-press pick pie at the cursor: always a pie, whatever
        Menu Style says. `on_click` runs when it closes on the LMB release with nothing
        chosen. False when nothing opened."""
        if not items or self._menu_open:
            return False
        return self._trigger_radial_menu(items, style="pick", pick=True, on_click=on_click)

    def _trigger_radial_menu(self, items, style="radial", **widget_kw):
        """Open the ring at the cursor on the next event-loop turn, as the list does.

        The menu counts as open until the ring's closeEvent calls _on_menu_hide.
        `style` is what a recording calls this menu ("radial" or "pick"). `widget_kw` goes
        to RadialMenuWidget (the pick pie's `pick` and `on_click`).
        """
        from freecad.fields.core.gui.radial_menu_widget import RadialMenuWidget
        from freecad.fields.core.input.fld_radial_layout import PieOverflowError
        recording = _session_recorder.ACTIVE
        build_items = items
        if recording:
            build_items = _recording_items(items)
            if widget_kw.get("on_click") is not None:
                widget_kw["on_click"] = _recording_click(widget_kw["on_click"])
        try:
            widget = RadialMenuWidget(build_items, on_closed=self._on_menu_hide, **widget_kw)
        except PieOverflowError as e:
            fld_logger.error(f"Radial menu not shown: {e}")
            return False
        except ValueError as e:
            fld_logger.debug(f"Radial menu not shown: {e}")
            return False
        except Exception as e:
            fld_logger.error(f"Error building radial menu: {e}")
            return False
        self._active_menu = widget
        self._menu_open = True
        self._open_items, self._open_style = items, style
        self._remember_shown(items, style)
        if recording:
            _record_shown(style, items)

        def _show():
            try:
                widget.show_at(QtGui.QCursor.pos())
            except Exception as e:
                fld_logger.error(f"Error showing radial menu: {e}")
                self._on_menu_hide()
        QtCore.QTimer.singleShot(0, _show)
        return True

    # ─── Public entry point ───────────────────────────────────────────────────

    def show_context_menu(self):
        """Shows the right-click menu. Content depends on current FreeCAD selection."""
        try:
            sel = FreeCADGui.Selection.getSelection()
            if sel:
                items = self._build_selection_menu(sel)
            else:
                items = self._build_idle_menu()
            # First, so its left/right pins win over the menu's own (pie_layout). With a
            # panel open its Cancel is real; with none, the greyed placeholder takes the slot.
            head = self._build_task_dialog_items() or [_idle_cancel()]
            self.trigger_dynamic_menu(head + items)
        except Exception as e:
            fld_logger.error(f"Error showing context menu: {e}")

    def _build_task_dialog_items(self):
        """Accept and Cancel for the open task panel, which no Fields tool owns (e.g. a
        boolean's): they press the panel's own OK and Cancel."""
        if not FreeCADGui.Control.activeDialog():
            return []

        def _press(name):
            dialog = FreeCADGui.Control.activeTaskDialog()
            if dialog is not None:
                getattr(dialog, name)()
        return [MenuItem("Accept", action=lambda: _press("accept"), shortcut="Return", slot="right"),
                MenuItem("Cancel", action=lambda: _press("reject"), shortcut="Esc", slot="left"),
                SEPARATOR]

    # ─── Idle menu (nothing selected) ────────────────────────────────────────

    def _build_idle_menu(self):
        """The Scene menu: nothing is selected, so the only thing to do is add."""
        return [
            MenuItem("Add", children=self._build_add_submenu([]), slot="top"),
            SEPARATOR,
            MenuItem("Settings", action=_run_command_action("Fields_Settings"), slot="top_left"),
        ]

    # ─── Selection menu ───────────────────────────────────────────────────────

    def _build_selection_menu(self, sel):
        obj = sel[0]
        label = getattr(obj, "Label", "Object")

        items = [
            MenuItem(f"Edit  {label}", action=_run_command_action("Fields_EditObject"),
                     slot="bottom_left"),
        ]
        # Entries that apply only to some objects gather in one "Object" submenu, so the
        # top level stays within the pie's slots; it drops out when none applies.
        object_items = []
        # Bake is offered only when the object has an on-demand bake node
        from freecad.fields.core.graph.bake_access import is_bake_object, bake_now
        if is_bake_object(obj):
            object_items.append(MenuItem("Bake", action=lambda o=obj: bake_now(o)))

        from freecad.fields.core.input.fld_tool_manager import (
            selected_node_parts, selected_nodes_by_part, selected_parts, selected_sdf_nodes)
        hit = selected_sdf_nodes()
        # Two shapes of one part, or two parts, clicked in the view or picked in the tree.
        combine = bool((hit and len(hit[1]) == 2 and len(selected_node_parts()) < 2)
                       or len(selected_node_parts()) >= 2
                       or (not hit and len(selected_parts()) >= 2))

        # One Cage entry for everything cage-related, so the top level stays short.
        cage_items = []
        from freecad.fields.commands.cmd_cage_from_surfaces import cage_members
        from freecad.fields.core.graph.cage_access import node_cage, node_cage_curves

        cages = [(part, nid) for part, nids in selected_nodes_by_part() for nid in nids
                 if node_cage(part, nid) is not None]
        selected_cage = cages[0] if len(cages) == 1 else None

        if selected_cage is None:
            try:
                curves = cage_members(sel)[0]
            except ValueError:
                curves = []   # the selection holds something a cage can't take
            if curves:
                cage_items.append(MenuItem("Cage from Surfaces",
                                           action=_run_command_action("Fields_CageFromSurfaces")))
        else:
            cage_sdf, cage_id = selected_cage
            try:
                curves, fills = cage_members(sel, skip=selected_cage)
            except ValueError:
                curves, fills = [], []   # the selection holds something a cage can't take
            current = {c.Name for c in node_cage_curves(cage_sdf, cage_id)}
            picked = {o.Name for o in sel}
            to_add = [c for c in curves if c.Name not in current]
            to_remove = [c for c in curves if c.Name in current and c.Name in picked]
            from freecad.fields.commands.cmd_cage_from_surfaces import add_to_cage, remove_from_cage
            if to_add or fills:
                cage_items.append(MenuItem("Add to Cage", action=lambda: add_to_cage(
                    cage_sdf, cage_id, to_add, fills)))
            if to_remove:
                cage_items.append(MenuItem("Remove from Cage", action=lambda: remove_from_cage(
                    cage_sdf, cage_id, to_remove)))

        if cage_items:
            object_items.append(MenuItem("Cage", children=cage_items))

        # An imported part is a snapshot of nodes, or follows its source.
        if hit and len(hit[1]) == 1:
            from freecad.fields.core.graph.import_access import import_node, import_of
            iid = import_of(hit[0], hit[1][0])
            if iid is not None:
                following = bool(import_node(hit[0], iid)["params"].get("follow", False))
                from freecad.fields.core.input import follow_source as _fs
                object_items.append(MenuItem(
                    "Follow Source", checked=following,
                    action=lambda s=hit[0], i=iid, f=not following:
                    _fs.toggle_follow_source(s, i, f)))

        extrudes = [o for o in sel if hasattr(o, "ExtrudeDirection")]
        if extrudes:
            object_items.append(MenuItem("Extrude Direction",
                                         children=self._build_extrude_direction_submenu(extrudes)))

        props = self._build_properties_submenu(obj)
        # The top level has no room for Combine and Properties beside Accept and Cancel,
        # so with Combine there the properties move into Object.
        if combine:
            object_items += props
            props = []

        if object_items:
            items.append(MenuItem("Object", children=object_items))
        if combine:
            items.append(MenuItem(QtWidgets.QApplication.translate("FldMenu", "Combine"),
                                  children=self._build_operations_submenu(), slot="bottom"))

        from freecad.fields.core.input.fld_tool_manager import selected_material_nodes
        shapes = selected_material_nodes()
        if shapes:
            items.append(MenuItem("Material", children=self._build_material_submenu(shapes),
                                  slot="bottom_right"))

        if props:
            items.append(MenuItem("Properties", children=props, slot="bottom"))

        items += [
            SEPARATOR,
            MenuItem("Add", children=self._build_add_submenu(sel), slot="top"),
            SEPARATOR,
            MenuItem("Settings", action=_run_command_action("Fields_Settings"), slot="top_left"),
        ]
        return items

    # ─── Shared submenu builders ──────────────────────────────────────────────

    #: How many of the document's own materials the Material submenu lists; the pie holds 8 a level.
    MATERIALS_SHOWN = 4

    def _build_material_submenu(self, shapes):
        """The document's own materials to put on `shapes` ([(part, node id)]), the ones they have
        first, then the picker, their material's graph, and a new material."""
        from freecad.fields import api
        from freecad.fields.core.graph.material_access import material_object, material_ref, materials
        from freecad.fields.core.graph.modifier_access import _graph_of, doc_step
        from freecad.fields.core.graph.node_material import node_appearance
        doc = shapes[0][0].Document
        used = []
        for part, nid in shapes:
            graph = _graph_of(part) or {}
            node = next((n for n in graph.get("nodes", ()) if n.get("id") == nid), None)
            mat = material_object(doc, node_appearance(graph, node).name) if node is not None else None
            if mat is not None and mat not in used:
                used.append(mat)

        def put(mat):
            by_part = {}
            for part, nid in shapes:
                by_part.setdefault(part.Name, (part, []))[1].append(nid)
            with doc_step(doc, "Change material"):
                for part, nids in by_part.values():
                    api.set_material(part, nids, material_ref(mat))

        def graph_of(mat):
            from freecad.fields.core.gui.node_editor.field_graph_editor import open_field_graph_editor
            open_field_graph_editor(mat)

        listed = (used + [m for m in materials(doc) if m not in used])[:self.MATERIALS_SHOWN]
        items = [MenuItem(m.Label, action=lambda m=m: put(m), checked=m in used) for m in listed]
        items += [SEPARATOR] if items else []
        if len(used) == 1:
            items.append(MenuItem("Edit Graph", action=lambda: graph_of(used[0])))
        return items + [MenuItem("All Materials…", action=_run_command_action("Fields_Materials")),
                        MenuItem("New Material", action=_run_command_action("Fields_NewMaterial"))]

    def _build_add_submenu(self, sel):
        """Everything that adds to the document, in one entry so the top level stays short.

        The entries follow the toolbars, clockwise from the left, and each keeps its slot
        whatever is selected. New objects always; Curves to 3D for selected curves; Modifier
        and Cage & Voxel for selected SDF objects.
        """
        from freecad.fields.core.graph.curve_access import is_curve_source
        items = [
            _group_submenu("Fields_WorkplaneGroup", "Fields_Toggle25DLock", slot="left"),
            _group_submenu("Fields_CurveGroup", slot="top_left"),
            _group_submenu("Fields_2DPrimitiveGroup", slot="top"),
            _group_submenu("Fields_2DDrawingGroup", slot="top_right"),
        ]
        if sel and all(is_curve_source(o) for o in sel):
            items.append(_group_submenu("Fields_CurvesTo3DGroup", slot="right"))
        items.append(MenuItem("3D Primitives", slot="bottom_right", children=_toolbar_items(
            "Fields_CreateBox", "Fields_CreateSphere", "Fields_CreateCylinder",
            "Fields_CreateTorus")))
        if any(getattr(o, "ShapeType", None) == "sdf" for o in sel):
            items += [
                MenuItem("Modifier", children=self._build_add_modifier_submenu(), slot="bottom"),
                MenuItem("Cage & Voxel", slot="bottom_left", children=_toolbar_items(
                    "Fields_CageGroup", "Fields_SculptBrush", "Fields_VoxelGroup")),
            ]
        return items

    def _build_add_modifier_submenu(self):
        """Modifiers stacked on the selected SDF objects: the three modifier dropdowns, flat."""
        return _toolbar_items("Fields_SurfaceModGroup", "Fields_DeformModGroup",
                              "Fields_PatternModGroup")

    def _build_operations_submenu(self):
        items = [
            MenuItem(label, action=_run_command_action(command), icon=_command_icon(command))
            for label, command in (("Fuse", "Fields_Fuse"), ("Cut", "Fields_Cut"),
                                   ("Common", "Fields_Common"), ("XOR", "Fields_XOR"))
        ]
        items.append(_command_item("Edit Cutter", "Fields_EditCutter"))
        return [i for i in items if i is not None]

    # ─── Face-extrude direction submenu ──────────────────────────────────────

    def _build_extrude_direction_submenu(self, objs):
        """Checkable mode list for the selected face extrusions.

        Control Point Normal sweeps the face's own normal (a straight prism);
        Surface Normal follows each vertex's surface normal, which flares on a
        curved face; Defined Normal uses the object's Direction vector.
        """
        try:
            modes = list(objs[0].getEnumerationsOfProperty("ExtrudeDirection"))
        except Exception:
            modes = ["Surface Normal", "Control Point Normal", "Defined Normal"]

        current = getattr(objs[0], "ExtrudeDirection", None)

        def make_setter(mode):
            return lambda m=mode: self._set_extrude_direction(objs, m)
        return [MenuItem(m, action=make_setter(m), checked=(m == current)) for m in modes]

    def _set_extrude_direction(self, objs, mode):
        from freecad.fields.core.render.fld_scene_voxel_renderer import FldSceneVoxelRenderer
        sr = FldSceneVoxelRenderer.get_instance()
        for obj in objs:
            try:
                obj.ExtrudeDirection = mode      # onChanged rebuilds the field
                field = getattr(getattr(obj, "Proxy", None), "SdfField", None)
                if field is not None:
                    sr.update_field(f"{obj.Document.Name}.{obj.Name}", field)
            except Exception as e:
                fld_logger.error(f"Could not set ExtrudeDirection on {obj.Name}: {e}")
        view = FreeCADGui.activeView()
        if view:
            view.redraw()

    # ─── Per-object properties submenu ───────────────────────────────────────

    def _build_properties_submenu(self, obj):
        from freecad.fields.core.graph.curve_access import is_curve_object
        if is_curve_object(obj):
            return self._build_curve_properties(obj)
        elif getattr(obj, "ShapeType", None) == "sdf":
            return self._build_sdf_properties(obj)
        return []

    def _build_curve_properties(self, obj):
        from freecad.fields.core.graph.curve_access import read_curve, write_curve
        closed = read_curve(obj).closed
        state_label = "On" if closed else "Off"

        def toggle_closed():
            write_curve(obj, closed=not read_curve(obj).closed)
            obj.touch()
            if obj.Document:
                from freecad.fields.tools.fld_base import recompute_later
                recompute_later(obj.Document)

        return [
            MenuItem(f"Closed: {state_label}", action=toggle_closed, checked=closed),
        ]

    def _build_sdf_properties(self, obj):
        """Edit Graph for a graph object. Editing the shape is the menu's top-level Edit."""
        from freecad.fields.core.objects.fld_sdf_graph_object import FldSdfGraphProxy
        if not isinstance(getattr(obj, "Proxy", None), FldSdfGraphProxy):
            return []

        def open_graph():
            from freecad.fields.core.gui.node_editor.field_graph_editor import (
                open_field_graph_editor)
            open_field_graph_editor(obj)
        return [MenuItem("Edit Graph", action=open_graph)]
