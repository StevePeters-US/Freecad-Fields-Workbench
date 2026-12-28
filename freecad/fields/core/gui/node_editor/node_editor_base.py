# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/gui/node_editor/node_editor_base.py

What the noise and field graph editors share: the Add menu, wiring a dropped wire
into a new node, the clipboard shortcuts and the canvas context menu.
"""
import json

import FreeCAD
from PySide import QtWidgets, QtGui, QtCore


from freecad.fields.core import fld_logger
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip


def _same_object(a, b):
    try:
        return (a.Document.Name, a.Name) == (b.Document.Name, b.Name)
    except (AttributeError, ReferenceError, RuntimeError):
        return False


class _GraphEditorObserver:
    """Tells an open node editor that its object changed elsewhere or went away. The dialog
    answers in `_on_object_changed` and `_on_object_gone`."""

    def __init__(self, dialog):
        self._dialog = dialog

    def slotChangedObject(self, obj, prop):
        if _same_object(obj, self._dialog.target_obj):
            self._dialog._on_object_changed(prop)

    def slotRecomputedObject(self, obj):
        if _same_object(obj, self._dialog.target_obj):
            self._dialog._on_object_recomputed()

    def slotDeletedObject(self, obj):
        if _same_object(obj, self._dialog.target_obj):
            self._dialog._on_object_gone()

    def slotDeletedDocument(self, doc):
        try:
            name = self._dialog.target_obj.Document.Name
        except (AttributeError, ReferenceError, RuntimeError):
            name = None
        if name is not None and getattr(doc, "Name", None) == name:
            self._dialog._on_object_gone()


class _SearchKeyFilter(QtCore.QObject):
    """Down, Return or Enter in the Add menu's search box adds the first match. The key is
    consumed, so the menu does not also trigger its own highlighted entry."""

    def __init__(self, search, parent=None):
        super().__init__(parent)
        self._search = search

    def eventFilter(self, obj, event):
        if (event.type() == QtCore.QEvent.KeyPress
                and event.key() in (QtCore.Qt.Key_Down, QtCore.Qt.Key_Return,
                                    QtCore.Qt.Key_Enter)
                and self._search.edit.text().strip()):
            self._search.activate_first()
            return True
        return False


class _AddMenuSearch:
    """The search box at the top of an Add menu. While it holds text the category entries
    are hidden and the matching node types are listed flat, title matches first; empty, the
    category menu shows.

    entries: [(title, category, add)] in menu order; `add()` adds that node.
    category_actions: what the menu shows with an empty box.
    """

    def __init__(self, menu, entries):
        self.menu = menu
        self.entries = entries
        self.category_actions = []
        self.result_actions = []
        self.matches = []
        self.edit = QtWidgets.QLineEdit(menu)
        self.edit.setPlaceholderText(QtWidgets.QApplication.translate(
            "NodeEditorDialogBase", QT_TRANSLATE_NOOP("NodeEditorDialogBase", "Search nodes…")))
        self.edit.textChanged.connect(self.filter)
        self.key_filter = _SearchKeyFilter(self, self.edit)
        self.edit.installEventFilter(self.key_filter)
        self.widget_action = QtWidgets.QWidgetAction(menu)
        self.widget_action.setDefaultWidget(self.edit)
        menu.addAction(self.widget_action)

    def filter(self, text):
        """Show the node types whose title or category contains `text` (any case)."""
        for act in self.result_actions:
            self.menu.removeAction(act)
        self.result_actions = []
        needle = text.strip().casefold()
        for act in self.category_actions:
            act.setVisible(not needle)
        self.matches = []
        if not needle:
            return
        by_title = [e for e in self.entries if needle in e[0].casefold()]
        by_category = [e for e in self.entries
                       if e not in by_title and needle in e[1].casefold()]
        self.matches = by_title + by_category
        for title, _category, add in self.matches:
            act = self.menu.addAction(title)
            act.triggered.connect(lambda checked=False, f=add: f())
            self.result_actions.append(act)
        if not self.matches:
            act = self.menu.addAction(QtWidgets.QApplication.translate(
                "NodeEditorDialogBase",
                QT_TRANSLATE_NOOP("NodeEditorDialogBase", "No matching nodes")))
            act.setEnabled(False)
            self.result_actions.append(act)

    def activate_first(self):
        """Close the menu (and the menus above it) and add the first match, if any."""
        if not self.matches:
            return
        add = self.matches[0][2]
        popup = self.menu
        while isinstance(popup, QtWidgets.QMenu):
            popup.close()
            popup = popup.parent()
        add()

    def on_menu_shown(self):
        """Start each opening with an empty, focused box."""
        self.edit.setText("")
        QtCore.QTimer.singleShot(0, self.edit.setFocus)


class NodeEditorDialogBase(QtWidgets.QDialog):
    """Base for a node editor window. A subclass builds `self.scene` and `self.view`, sets
    `self.target_obj`, and answers `_on_object_changed` after it calls `_install_observer`."""

    IS_GRAPH_EDITOR = True      # keys typed in here are not the open tool's (input_manager.py)

    # Add-menu categories in this order; any others follow, sorted.
    CATEGORY_ORDER = ()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.current_subgraph_node_id = None
        self.root_graph_data = None
        self.back_btn = None
        self.breadcrumb_lbl = None
        self._observer = None
        self._rec_opened = False   # graph_editor_open was handled (session recording)
        self._rec_closed = False

    def _create_breadcrumb_bar(self):
        """Create standard breadcrumb / subgraph navigation layout."""
        breadcrumb_bar = QtWidgets.QHBoxLayout()
        breadcrumb_bar.setContentsMargins(4, 2, 4, 2)
        breadcrumb_bar.setSpacing(8)

        self.back_btn = QtWidgets.QPushButton("◀ Back to Root Graph")
        self.back_btn.setStyleSheet(
            "font-weight: bold; padding: 3px 10px; background-color: #0369a1; color: white; border-radius: 4px;"
        )
        self.back_btn.setToolTip(
            rich_tooltip(
                "NodeEditorDialogBase",
                QT_TRANSLATE_NOOP(
                    "NodeEditorDialogBase",
                    "Returns to the parent graph; preserves changes to this subgraph.",
                ),
            )
        )
        self.back_btn.setVisible(False)
        self.back_btn.clicked.connect(self.close_subgraph)
        breadcrumb_bar.addWidget(self.back_btn)

        self.breadcrumb_lbl = QtWidgets.QLabel("📁 Root Graph")
        self.breadcrumb_lbl.setStyleSheet("font-weight: bold; color: #cbd5e1; font-size: 10pt;")
        breadcrumb_bar.addWidget(self.breadcrumb_lbl)
        breadcrumb_bar.addStretch()

        return breadcrumb_bar

    def _subgraph_param_key(self):
        """The params key where inner subgraph data is stored."""
        return "subgraph_data"

    def open_subgraph(self, node_id, read_only=False):
        """Open the internal node graph of a subgraph node."""
        if self.current_subgraph_node_id:
            fld_logger.warn("open_subgraph: subgraphs do not nest; go back to the root graph first")
            return

        card = self.scene.nodes.get(node_id)
        if not card:
            return

        key = self._subgraph_param_key()
        subgraph_data = card.params.get(key)
        if not subgraph_data or not subgraph_data.get("nodes"):
            import copy
            defaults = getattr(card.node_instance, "default_params", None)
            if defaults is None:
                defaults = getattr(card.node_cls, "default_params", {}) or {}
            subgraph_data = copy.deepcopy(defaults.get(key))
            if not subgraph_data or not subgraph_data.get("nodes"):
                fld_logger.warn(f"open_subgraph: {card.node_type} declares no default {key}")
                return
            card.params[key] = subgraph_data

        self.root_graph_data = self.scene.get_graph_data()
        self.current_subgraph_node_id = node_id
        self.subgraph_read_only = bool(read_only)

        title = card.node_instance.title if card.node_instance else "Subgraph"
        ro_tag = " [Read-Only]" if self.subgraph_read_only else ""
        if self.breadcrumb_lbl is not None:
            self.breadcrumb_lbl.setText(f"📁 Root Graph > 📦 {title} ({node_id}){ro_tag}")
        if self.back_btn is not None:
            self.back_btn.setVisible(True)
        if hasattr(self, "templates_btn") and self.templates_btn is not None:
            self.templates_btn.setEnabled(False)
        if hasattr(self, "add_node_menu") and self.add_node_menu is not None:
            self._populate_add_menu(self.add_node_menu, in_subgraph=True)

        self._is_updating = True
        try:
            self.scene.load_graph_data(subgraph_data)
        finally:
            self._is_updating = False

        if hasattr(self, "view") and hasattr(self.view, "zoom_to_fit"):
            QtCore.QTimer.singleShot(50, self.view.zoom_to_fit)

    def _show_root_chrome(self):
        """Leave the sub-graph state: id None, root breadcrumb, Back hidden, root add-menu."""
        self.current_subgraph_node_id = None
        if self.breadcrumb_lbl is not None:
            self.breadcrumb_lbl.setText("📁 Root Graph")
        if self.back_btn is not None:
            self.back_btn.setVisible(False)
        if hasattr(self, "templates_btn") and self.templates_btn is not None:
            self.templates_btn.setEnabled(True)
        if hasattr(self, "add_node_menu") and self.add_node_menu is not None:
            self._populate_add_menu(self.add_node_menu, in_subgraph=False)

    def close_subgraph(self):
        """Return from subgraph view back to root graph view."""
        if not self.current_subgraph_node_id or not self.root_graph_data:
            return

        key = self._subgraph_param_key()
        curr_subgraph_data = self.scene.get_graph_data()
        for n in self.root_graph_data.get("nodes", []):
            if n.get("id") == self.current_subgraph_node_id:
                if "params" not in n:
                    n["params"] = {}
                n["params"][key] = curr_subgraph_data
                break

        self._show_root_chrome()

        self._is_updating = True
        try:
            self.scene.load_graph_data(self.root_graph_data)
        finally:
            self._is_updating = False

        if hasattr(self, "view") and hasattr(self.view, "zoom_to_fit"):
            QtCore.QTimer.singleShot(50, self.view.zoom_to_fit)
        if hasattr(self, "_on_graph_changed"):
            self._on_graph_changed()

    def _node_classes(self, in_subgraph=False):
        """The node classes the Add menu offers. Override."""
        raise NotImplementedError

    def _card_actions(self, menu, card):
        """Entries a subclass adds to a right-clicked card's menu, after Delete. Default none."""
        if getattr(card.node_instance, "is_subgraph", False) and not self.current_subgraph_node_id:
            open_act = menu.addAction("Edit Subgraph ⤢")
            open_act.triggered.connect(lambda: self.open_subgraph(card.node_id))

    def _populate_add_menu(self, menu, target_pos=None, in_subgraph=False):
        menu.clear()
        classes = self._node_classes(in_subgraph=in_subgraph)

        # Group by category
        categories = {}
        for cls in classes:
            cat = cls.category
            categories.setdefault(cat, []).append(cls)

        all_cats = [c for c in self.CATEGORY_ORDER if c in categories]
        for c in sorted(categories.keys()):
            if c not in all_cats:
                all_cats.append(c)
        entries = []
        for cat in all_cats:
            for cls in categories[cat]:
                if target_pos is not None:
                    add = lambda t=cls.node_type, p=target_pos: self._add_node_with_pending_connection(t, pos=p)
                else:
                    add = lambda t=cls.node_type: self._add_node_to_center(t)
                entries.append((cls.title, cat, add))

        # One aboutToShow hook per menu: the button's menu is filled again and again.
        hooked = "_fld_search" in vars(menu)
        search = menu._fld_search = _AddMenuSearch(menu, entries)
        if not hooked:
            menu.aboutToShow.connect(lambda m=menu: m._fld_search.on_menu_shown())

        for cat in all_cats:
            submenu = menu.addMenu(cat)
            search.category_actions.append(submenu.menuAction())
            for title, category, add in entries:
                if category == cat:
                    act = submenu.addAction(title)
                    act.triggered.connect(lambda checked=False, f=add: f())

    def _find_compatible_socket(self, source_sock, candidate_sockets):
        """Finds the best matching socket by socket_type (including 2D compatibility)."""
        if not candidate_sockets:
            return None
        from freecad.fields.core.gui.node_editor.node_ergonomics import compatible_socket_types
        stype = getattr(getattr(source_sock, "socket_def", None), "socket_type", None)
        compat = compatible_socket_types(str(stype)) if stype is not None else ()
        for s in candidate_sockets:
            cand_type = getattr(getattr(s, "socket_def", None), "socket_type", None)
            if cand_type == stype or (cand_type is not None and str(cand_type) in compat):
                return s
        return candidate_sockets[0]

    def set_node_comment(self, node_id, comment):
        """Set or clear a comment on ``node_id`` in the current scene graph."""
        if getattr(self, "subgraph_read_only", False):
            return False
        from freecad.fields.core.gui.node_editor.node_ergonomics import set_node_comment as _set_comment
        data = self.scene.get_graph_data()
        if not _set_comment(data, node_id, comment):
            return False
        self._is_updating = True
        try:
            self.scene.load_graph_data(data)
        finally:
            self._is_updating = False
        if hasattr(self, "_on_graph_edited"):
            self._on_graph_edited()
        return True

    def group_selected_into_subgraph(self, name="Subgraph"):
        """Group the currently selected nodes into a Subgraph node in one edit."""
        if getattr(self, "subgraph_read_only", False):
            return None
        from freecad.fields.core.gui.node_editor.node_ergonomics import group_selection_into_subgraph
        selected = [nid for nid, card in self.scene.nodes.items() if card.isSelected()]
        if not selected:
            return None
        data = self.scene.get_graph_data()
        new_data, sub_id = group_selection_into_subgraph(data, selected, name=name)
        self._is_updating = True
        try:
            self.scene.load_graph_data(new_data)
        finally:
            self._is_updating = False
        if hasattr(self, "_on_graph_edited"):
            self._on_graph_edited()
        return sub_id

    def _auto_connect_pending_socket(self, pending_sock, card):
        """Auto-connects a pending dragged wire to the new node card."""
        if not pending_sock or not card:
            return
        if not getattr(pending_sock, "is_input", False):
            # Wire dragged from an output: connect to new node's input socket
            target = self._find_compatible_socket(pending_sock, card.input_sockets)
            if target:
                self.scene.connect_sockets(pending_sock, target)
        else:
            # Wire dragged from an input: connect from new node's output socket
            target = self._find_compatible_socket(pending_sock, card.output_sockets)
            if target:
                self.scene.connect_sockets(target, pending_sock)

    def _add_node_with_pending_connection(self, node_type, pos=None):
        """Adds a node and attaches any pending dragged wire to it. The card lands at `pos`,
        or beside the selected card when there is none; it is moved clear of every other card
        before the edit is reported, so Add Node is one edit."""
        if pos is None:
            pos = self._beside_selected_card()
        with self.scene.batch():
            card = self.scene.add_node(node_type, pos=pos)
            if card is not None:
                self.scene.place_clear_of_cards(card)
        pending = getattr(self.scene, "_pending_connection_socket", None)
        if pending is not None and card is not None:
            self._auto_connect_pending_socket(pending, card)
            self.scene._pending_connection_socket = None
        return card

    def _on_undo_shortcut(self):
        """Ctrl+Z: a focused text field undoes its own text; anything else is document undo."""
        import FreeCADGui
        if self._is_proxy_widget_focused():
            w = QtWidgets.QApplication.focusWidget()
            if hasattr(w, "undo"):
                w.undo()
                return
        FreeCADGui.runCommand("Std_Undo")

    def _on_redo_shortcut(self):
        """Ctrl+Shift+Z: the same split as undo, with redo."""
        import FreeCADGui
        if self._is_proxy_widget_focused():
            w = QtWidgets.QApplication.focusWidget()
            if hasattr(w, "redo"):
                w.redo()
                return
        FreeCADGui.runCommand("Std_Redo")

    def _install_observer(self):
        """Watch the document, so an undo, a redo or a tool's write reaches `_on_object_changed`."""
        if self._observer is None and hasattr(FreeCAD, "addDocumentObserver"):
            self._observer = _GraphEditorObserver(self)
            FreeCAD.addDocumentObserver(self._observer)

    def _on_object_changed(self, prop):
        """Hook: `prop` of the target changed (undo, redo or a tool). The default ignores it."""

    def _on_object_recomputed(self):
        """Hook: the target was recomputed (its inputs, such as a VarSet, may have
        changed). The default ignores it."""

    def _on_object_gone(self):
        """The object or its document was deleted: stop observing and close."""
        self._teardown()
        QtCore.QTimer.singleShot(0, self.close)

    def session_target(self):
        """What this editor edits, as a dict for the session recording, or None. A subclass
        fills it in (`graph_capture.target_of` calls it)."""
        return None

    def _record_event(self, kind):
        from freecad.fields.core.session import graph_capture
        graph_capture.record_editor_event(self, kind)

    def showEvent(self, event):
        """The first show is recorded as `graph_editor_open` (a raise of a shown editor isn't one)."""
        if not self._rec_opened:
            self._rec_opened = True
            self._record_event("graph_editor_open")
        super().showEvent(event)

    def _teardown(self):
        """Stop observing. Safe to call more than once; a subclass forgets what else it holds."""
        if self._rec_opened and not self._rec_closed:
            self._rec_closed = True
            self._record_event("graph_editor_close")
        if self._observer is not None:
            try:
                if hasattr(FreeCAD, "removeDocumentObserver"):
                    FreeCAD.removeDocumentObserver(self._observer)
            except Exception as e:
                fld_logger.debug(f"NodeEditorDialogBase._teardown: {e}")
            self._observer = None

    def closeEvent(self, event):
        self._teardown()
        super().closeEvent(event)

    def reject(self):
        self._teardown()
        super().reject()

    def _key_handler(self, event):
        """The handler for a Ctrl-key this editor owns, or None."""
        mods = event.modifiers()
        ctrl = QtCore.Qt.ControlModifier
        shift = QtCore.Qt.ShiftModifier
        if not (mods & ctrl):
            return None
        key = event.key()
        K = QtCore.Qt
        if mods & shift:
            return self._on_redo_shortcut if key == K.Key_Z else None
        return {
            K.Key_C: self._on_copy_shortcut,
            K.Key_X: self._on_cut_shortcut,
            K.Key_V: self._on_paste_shortcut,
            K.Key_D: self._on_duplicate_shortcut,
            K.Key_Z: self._on_undo_shortcut,
            K.Key_Y: self._on_redo_shortcut,
        }.get(key)

    def event(self, event):
        """Docked in the main window, our Ctrl keys clash with its Std_Undo/Copy/... actions
        and Qt fires neither. Accept the override so the key reaches `keyPressEvent`."""
        if event.type() == QtCore.QEvent.ShortcutOverride:
            if self._key_handler(event) is not None:
                event.accept()
                return True
        return super().event(event)

    def keyPressEvent(self, event):
        """Return and Enter press no button. A card's number box commits on Return and then
        ignores the key, so QDialog would press its auto-default "+ Add Node" button and
        open the add-node menu. Every other key goes to QDialog (Esc closes)."""
        handler = self._key_handler(event)
        if handler is not None:
            handler()
            event.accept()
            return
        if event.key() in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
            event.accept()
            return
        super().keyPressEvent(event)

    def _is_proxy_widget_focused(self):
        focus_item = self.scene.focusItem()
        return isinstance(focus_item, QtWidgets.QGraphicsProxyWidget)

    def _on_copy_shortcut(self):
        if self._is_proxy_widget_focused():
            w = QtWidgets.QApplication.focusWidget()
            if hasattr(w, "copy"):
                w.copy()
            return
        self.scene.copy_selection()

    def _on_cut_shortcut(self):
        if self._is_proxy_widget_focused():
            w = QtWidgets.QApplication.focusWidget()
            if hasattr(w, "cut"):
                w.cut()
            return
        self.scene.cut_selection()

    def _on_paste_shortcut(self):
        if self._is_proxy_widget_focused():
            w = QtWidgets.QApplication.focusWidget()
            if hasattr(w, "paste"):
                w.paste()
            return
        self.scene.paste()

    def _on_duplicate_shortcut(self):
        if self._is_proxy_widget_focused():
            return
        self.scene.duplicate_selection()

    def _build_card_menu(self, menu, card):
        """Delete (unless the scene protects the card's type), the subclass's entries, a separator."""
        if card.node_type not in self.scene.protected_types:
            title = getattr(card.node_instance, "title", card.node_type)
            del_act = menu.addAction(f"Delete '{title}'")
            del_act.triggered.connect(lambda: self.scene.delete_cards([card]))
        # The selected cards, or the one clicked when it is not among them.
        cards = [c for c in self.scene.nodes.values() if c.isSelected()]
        cards = cards if card in cards else [card]
        group_act = menu.addAction(f"Group {len(cards)} Nodes…" if len(cards) > 1 else "Group…")
        group_act.triggered.connect(lambda: self._group_cards(cards))
        self._card_actions(menu, card)
        menu.addSeparator()

    def _ask_group_name(self, title, name):
        text, ok = QtWidgets.QInputDialog.getText(self, title, "Name:", text=name)
        return text.strip() if ok and text.strip() else None

    def _group_cards(self, cards):
        name = self._ask_group_name("Group Nodes", "Group")
        if name:
            self.scene.group_cards(cards, name)

    def _rename_group(self, group):
        name = self._ask_group_name("Rename Group", group.name)
        if name and name != group.name:
            self.scene.rename_group(group.group_id, name)

    def _build_group_menu(self, menu, group):
        """What a right-click on a group's title or its folded card offers."""
        scene, gid = self.scene, group.group_id
        menu.addAction("Unfold" if group.folded else "Fold").triggered.connect(
            lambda: scene.fold_group(gid, not group.folded))
        menu.addAction("Rename…").triggered.connect(lambda: self._rename_group(group))
        menu.addAction("Ungroup").triggered.connect(lambda: scene.ungroup(gid))
        menu.addSeparator()

    def show_canvas_context_menu(self, view_pos, global_pos):
        """Shows the Add Node context menu at the right-click position."""
        scene_pos = self.view.mapToScene(view_pos)
        target_pos = [scene_pos.x() - 95, scene_pos.y() - 25]

        # Check if right-clicked on an existing node card
        item = self.scene.itemAt(scene_pos, QtGui.QTransform())
        from freecad.fields.core.gui.node_editor.node_items import NodeCardItem
        from freecad.fields.core.gui.node_editor.node_group_item import NodeGroupItem
        target_group = item if isinstance(item, NodeGroupItem) else None
        target_card = None
        curr = item
        while curr:
            if isinstance(curr, NodeCardItem):
                target_card = curr
                break
            curr = curr.parentItem()

        menu = QtWidgets.QMenu(self)
        if target_card:
            self._build_card_menu(menu, target_card)
        elif target_group:
            self._build_group_menu(menu, target_group)
        else:
            tidy_act = menu.addAction("Tidy")
            tidy_act.triggered.connect(self.scene.tidy)
            if self.scene.groups:
                for text, fold in (("Fold All Groups", True), ("Unfold All Groups", False)):
                    menu.addAction(text).triggered.connect(
                        lambda *_a, f=fold: self.scene.fold_all_groups(f))
                menu.addSeparator()

        add_menu_target = menu.addMenu("+ Add Node") if target_card or target_group else menu
        self._populate_add_menu(
            add_menu_target,
            target_pos=target_pos,
            in_subgraph=(getattr(self, "current_subgraph_node_id", None) is not None)
        )

        menu.exec_(global_pos)
        QtCore.QTimer.singleShot(0, lambda: setattr(self.scene, "_pending_connection_socket", None))

    def _beside_selected_card(self):
        """Where a new card goes when no point was chosen: right of the selected card, or None."""
        from freecad.fields.core.gui.node_editor.node_items import NodeCardItem
        from freecad.fields.core.graph.graph_layout import CARD_MARGIN
        sel = [i for i in self.scene.selectedItems() if isinstance(i, NodeCardItem)]
        if not sel:
            return None
        c = sel[0]
        return [c.pos().x() + c.WIDTH + CARD_MARGIN, c.pos().y()]

    def _add_node_to_center(self, node_type):
        center_pos = self.view.mapToScene(self.view.viewport().rect().center())
        self._add_node_with_pending_connection(node_type, pos=[center_pos.x() - 95, center_pos.y() - 40])
