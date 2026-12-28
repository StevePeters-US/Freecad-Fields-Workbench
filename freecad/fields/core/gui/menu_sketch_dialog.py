# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""The menu sketcher dialog: the last Fields menu shown as an editable
tree beside a live pie preview, and Save.

Non-modal, one instance (`show_dialog`). The sketch model (`core/session/menu_sketch.py`) is
the truth: every edit calls one of its functions, then the tree, the preview and the change
lines are rebuilt from it. Nothing in the sketcher runs a menu action.
"""
import os

import FreeCADGui
from PySide import QtCore, QtWidgets

from freecad.fields.core import fld_logger
from freecad.fields.core.input.fld_menu_tree import PIE_SLOT_NAMES
from freecad.fields.core.input.fld_radial_layout import PIE_SLOTS, PieOverflowError
from freecad.fields.core.session import menu_sketch, recorder, recordings
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip, set_param_key

translate = QtWidgets.QApplication.translate

NO_MENU_TEXT = "Right-click in the 3D view to show a Fields menu first."
OVERFLOW_TEXT = ("A pie holds {n} entries per level, and one level here has more.\n"
                 "Remove or move some to see the preview. Save still works.")
_SEP_TEXT = "──────────"
_instance = None


def _last_shown():
    """The last Fields menu shown (`FldMenuManager.last_shown()`), or None."""
    from freecad.fields.core.input.fld_menu import FldMenuManager
    return FldMenuManager.get_instance().last_shown()


def _radial_widget(items):
    """A preview pie for `items`. Raises what RadialMenuWidget raises (ValueError,
    PieOverflowError)."""
    from freecad.fields.core.gui.radial_menu_widget import RadialMenuWidget
    return RadialMenuWidget(items, lambda: None, preview=True)


class _SketchTree(QtWidgets.QTreeWidget):
    """The tree, with a drop that only reports where the user dropped. The dialog moves the
    entry in the model and rebuilds the tree; Qt never moves the item itself."""

    def __init__(self, on_drop, parent=None):
        super().__init__(parent)
        self._on_drop = on_drop

    def dropEvent(self, event):
        dragged = self.currentItem()
        pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
        target = self.itemAt(pos)
        indicator = self.dropIndicatorPosition()
        view = QtWidgets.QAbstractItemView
        if target is None or indicator == view.OnViewport:
            where = "viewport"
        elif indicator == view.OnItem:
            where = "on"
        elif indicator == view.AboveItem:
            where = "above"
        else:
            where = "below"
        # Ignore, not Move: a Move result makes Qt remove the dragged rows afterwards, and
        # by then they are rows of the rebuilt tree.
        event.setDropAction(QtCore.Qt.IgnoreAction)
        event.accept()
        if dragged is None:
            return
        target_id = target.data(0, QtCore.Qt.UserRole) if target is not None else None
        self._on_drop(dragged.data(0, QtCore.Qt.UserRole), target_id, where)


class MenuSketchDialog(QtWidgets.QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(translate("MenuSketchDialog", "Sketch Tool Menu"))
        self.setObjectName("fldMenuSketchDialog")
        self.resize(1100, 720)
        self._shown = None          # last_shown() at load: {"tool", "style", "tree"}
        self._sketch = []
        self._changes = []
        self._pie = None            # the preview RadialMenuWidget, made on the first valid tree
        self._filling = False       # True while the tree or the combo is being refilled

        self._tree = _SketchTree(self._on_drop)
        set_param_key(self._tree, "menu_sketch_tree")
        self._tree.setColumnCount(2)
        self._tree.setHeaderLabels([translate("MenuSketchDialog", "Entry"),
                                    translate("MenuSketchDialog", "Pie Slot")])
        view = QtWidgets.QAbstractItemView
        self._tree.setDragDropMode(view.InternalMove)
        self._tree.setSelectionMode(view.SingleSelection)
        self._tree.setEditTriggers(view.DoubleClicked | view.EditKeyPressed)   # F2 is EditKeyPressed
        self._tree.setToolTip(rich_tooltip("MenuSketchDialog", QT_TRANSLATE_NOOP(
            "MenuSketchDialog",
            "The menu as data. Drag to reorder or into a submenu;\n"
            "F2 or double-click renames. Nothing here runs.")))
        self._tree.currentItemChanged.connect(self._on_selection)
        self._tree.itemChanged.connect(self._on_item_changed)

        self._slot = QtWidgets.QComboBox()
        set_param_key(self._slot, "menu_sketch_slot")
        self._slot.addItem(translate("MenuSketchDialog", "None"))
        for name in PIE_SLOT_NAMES:
            self._slot.addItem(name)
        self._slot.setToolTip(rich_tooltip("MenuSketchDialog", QT_TRANSLATE_NOOP(
            "MenuSketchDialog", "The pie slot the selected entry asks for.\nNone lets the pie place it.")))
        self._slot.currentIndexChanged.connect(self._on_slot)

        self._add_btn = self._button(
            translate("MenuSketchDialog", "Add Wish Item"), "menu_sketch_add", self._on_add,
            QT_TRANSLATE_NOOP("MenuSketchDialog", "Adds a \"New item\" after the selected entry,\n"
                              "or at the end. Rename it to the item you wish for."))
        self._remove_btn = self._button(
            translate("MenuSketchDialog", "Remove"), "menu_sketch_remove", self._on_remove,
            QT_TRANSLATE_NOOP("MenuSketchDialog", "Removes the selected entry from the sketch."))
        self._save_btn = self._button(
            translate("MenuSketchDialog", "Save"), "menu_sketch_save", self._on_save,
            QT_TRANSLATE_NOOP("MenuSketchDialog", "Saves the sketch and its change list to a file.\n"
                              "While recording, into the recording."))
        self._close_btn = self._button(
            translate("MenuSketchDialog", "Close"), "menu_sketch_close", self.close,
            QT_TRANSLATE_NOOP("MenuSketchDialog", "Closes this window. An unsaved sketch is discarded."))

        self._message = QtWidgets.QLabel("")       # no menu yet, or why the pie can't show
        self._message.setWordWrap(True)
        self._lines = QtWidgets.QLabel("")         # the change lines Save will write
        self._lines.setWordWrap(True)
        self._status = QtWidgets.QLabel("")        # where the last Save went
        self._status.setWordWrap(True)

        self._message.setAlignment(QtCore.Qt.AlignCenter)
        self._pie_area = QtWidgets.QWidget()      # keeps the pie's width when a message shows
        self._pie_box = QtWidgets.QVBoxLayout(self._pie_area)
        self._pie_box.addWidget(self._message)

        left = QtWidgets.QVBoxLayout()
        left.addWidget(self._tree)
        edit_row = QtWidgets.QHBoxLayout()
        edit_row.addWidget(self._add_btn)
        edit_row.addWidget(self._remove_btn)
        edit_row.addWidget(QtWidgets.QLabel(translate("MenuSketchDialog", "Pie Slot")))
        edit_row.addWidget(self._slot)
        left.addLayout(edit_row)

        top = QtWidgets.QHBoxLayout()
        top.addLayout(left, 1)
        top.addWidget(self._pie_area, 1)

        bottom = QtWidgets.QHBoxLayout()
        bottom.addWidget(self._status, 1)
        bottom.addWidget(self._save_btn)
        bottom.addWidget(self._close_btn)

        layout = QtWidgets.QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(QtWidgets.QLabel(translate("MenuSketchDialog", "Changes")))
        layout.addWidget(self._lines)
        layout.addLayout(bottom)

        self.load(_last_shown())

    def _button(self, text, key, slot, tooltip):
        button = QtWidgets.QPushButton(text)
        set_param_key(button, key)
        button.setToolTip(rich_tooltip("MenuSketchDialog", tooltip))
        button.clicked.connect(slot)
        return button

    # -- the model ---------------------------------------------------------------------

    def load(self, shown):
        """Start a new sketch from `shown` (a `last_shown()` dict), or show the no-menu
        message when it is None."""
        self._shown = shown
        self._sketch = menu_sketch.from_tree(shown["tree"]) if shown else []
        self._status.setText("")
        self._refresh()

    def _refresh(self, select_id=None, tree=True):
        """Rebuild the views from the model: the tree (unless `tree` is False), the preview,
        the change lines and the buttons."""
        if tree:
            self._rebuild_tree(select_id)
        self._update_preview()
        if self._shown is None:
            self._changes = []
            self._lines.setText("")
        else:
            self._changes = menu_sketch.sketch_diff(self._shown["tree"], self._sketch)
            self._lines.setText("\n".join(self._changes) if self._changes
                                else translate("MenuSketchDialog", "No changes."))
        self._update_buttons()

    def _rebuild_tree(self, select_id=None):
        self._filling = True
        try:
            self._tree.clear()
            selected = []
            for entry in self._sketch:
                self._tree.addTopLevelItem(self._item(entry, select_id, selected))
            self._tree.expandAll()
            self._tree.resizeColumnToContents(0)
            if selected:
                self._tree.setCurrentItem(selected[0])
        finally:
            self._filling = False
        self._on_selection()

    def _item(self, entry, select_id, selected):
        sep = bool(entry.get("separator"))
        item = QtWidgets.QTreeWidgetItem([_SEP_TEXT if sep else entry["label"],
                                          entry.get("slot") or ""])
        item.setData(0, QtCore.Qt.UserRole, entry["id"])
        flags = QtCore.Qt.ItemIsSelectable | QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsDragEnabled
        if not sep:
            # Dropping onto a leaf makes it a submenu (menu_sketch.move).
            flags |= QtCore.Qt.ItemIsEditable | QtCore.Qt.ItemIsDropEnabled
        item.setFlags(flags)
        if entry.get("wish"):
            item.setToolTip(0, translate("MenuSketchDialog", "Wish item: not in the menu yet"))
        if entry["id"] == select_id:
            selected.append(item)
        for child in entry.get("children") or []:
            item.addChild(self._item(child, select_id, selected))
        return item

    def _update_preview(self):
        if self._shown is None:
            self._show_message(translate("MenuSketchDialog", NO_MENU_TEXT))
            return
        items = menu_sketch.to_menu_items(self._sketch)
        try:
            if self._pie is None:
                self._pie = _radial_widget(items)
                self._pie_box.addWidget(self._pie)
                self._pie_area.setMinimumWidth(self._pie.sizeHint().width())
            else:
                self._pie.set_items(items)
        except PieOverflowError:
            self._show_message(translate("MenuSketchDialog", OVERFLOW_TEXT).format(n=PIE_SLOTS))
            return
        except ValueError as e:      # an empty tree
            self._show_message(str(e))
            return
        self._message.setVisible(False)
        self._pie.setVisible(True)

    def _show_message(self, text):
        self._message.setText(text)
        self._message.setVisible(True)
        if self._pie is not None:
            self._pie.setVisible(False)

    # -- selection ---------------------------------------------------------------------

    def _selected_id(self):
        item = self._tree.currentItem()
        return item.data(0, QtCore.Qt.UserRole) if item is not None else None

    def _selected_entry(self):
        entry_id = self._selected_id()
        hit = menu_sketch.find(self._sketch, entry_id) if entry_id is not None else None
        return hit[2] if hit else None

    def _on_selection(self, *_):
        if self._filling:
            return
        entry = self._selected_entry()
        self._filling = True
        try:
            slot = entry.get("slot") if entry else None
            self._slot.setCurrentIndex(PIE_SLOT_NAMES.index(slot) + 1 if slot in PIE_SLOT_NAMES else 0)
        finally:
            self._filling = False
        self._update_buttons()

    def _update_buttons(self):
        loaded = self._shown is not None
        entry = self._selected_entry()
        self._save_btn.setEnabled(loaded)
        self._add_btn.setEnabled(loaded)
        self._remove_btn.setEnabled(entry is not None)
        # A separator has no label and no slot (menu_sketch refuses both).
        self._slot.setEnabled(entry is not None and not entry.get("separator"))

    # -- edits -------------------------------------------------------------------------

    def _on_item_changed(self, item, column):
        """An inline rename. The tree is rebuilt on the next event-loop turn: rebuilding
        inside the editor's commit would delete the item Qt is still closing the editor on."""
        if self._filling or column != 0:
            return
        entry_id = item.data(0, QtCore.Qt.UserRole)
        hit = menu_sketch.find(self._sketch, entry_id)
        if hit is None or hit[2].get("separator"):
            return
        label = item.text(0).strip()
        if label and label != hit[2]["label"]:
            menu_sketch.rename(self._sketch, entry_id, label)
        self._refresh(tree=False)
        QtCore.QTimer.singleShot(0, lambda: self._refresh(select_id=entry_id))

    def _on_drop(self, entry_id, target_id, where):
        """A drop on the tree: `where` is "on" (into the target, at its end), "above" /
        "below" (beside the target) or "viewport" (top level, at the end)."""
        hit = menu_sketch.find(self._sketch, entry_id) if entry_id is not None else None
        if hit is None:
            return
        src_list = hit[0]
        target = menu_sketch.find(self._sketch, target_id) if target_id is not None else None
        if where == "viewport" or target is None:
            parent_id, dest, index = None, self._sketch, len(self._sketch)
        elif where == "on":
            parent_id = target_id
            dest = target[2].get("children") or []
            index = len(dest)
        else:
            dest, t_index, _, t_parent = target
            parent_id = t_parent["id"] if t_parent is not None else None
            index = t_index + (1 if where == "below" else 0)
        # `move` counts the index once the entry is out of its old place.
        if dest is src_list and hit[1] < index:
            index -= 1
        try:
            menu_sketch.move(self._sketch, entry_id, parent_id, index)
        except ValueError as e:
            fld_logger.debug(f"[Session] sketch drop refused: {e}")
        # Rebuilt on the next turn: this runs inside Qt's drop handling.
        self._refresh(tree=False)
        QtCore.QTimer.singleShot(0, lambda: self._refresh(select_id=entry_id))

    def _on_add(self, *_):
        if self._shown is None:
            return
        hit = menu_sketch.find(self._sketch, self._selected_id()) if self._selected_id() else None
        if hit is None:
            new_id = menu_sketch.add_wish(self._sketch, None, len(self._sketch))
        else:
            _, index, _, parent = hit
            new_id = menu_sketch.add_wish(self._sketch, parent["id"] if parent else None, index + 1)
        self._refresh(select_id=new_id)

    def _on_remove(self, *_):
        entry_id = self._selected_id()
        if entry_id is None or menu_sketch.find(self._sketch, entry_id) is None:
            return
        menu_sketch.remove(self._sketch, entry_id)
        self._refresh()

    def _on_slot(self, index):
        if self._filling:
            return
        entry = self._selected_entry()
        if entry is None or entry.get("separator"):
            return
        slot = PIE_SLOT_NAMES[index - 1] if 0 < index <= len(PIE_SLOT_NAMES) else None
        menu_sketch.set_slot(self._sketch, entry["id"], slot)
        self._refresh(select_id=entry["id"])

    # -- save --------------------------------------------------------------------------

    def _on_save(self, *_):
        if self._shown is None:
            return
        recording = recorder.is_recording() and recorder.current_folder()
        folder = (os.path.join(recorder.current_folder(), "sketches") if recording
                  else recordings.sketches_dir())
        try:
            path = menu_sketch.save(folder, self._sketch, self._shown["tree"],
                                    self._shown.get("tool"), self._shown.get("style"))
        except OSError as e:
            fld_logger.error(f"[Session] menu sketch not saved to {folder}: {e}")
            self._status.setText(translate("MenuSketchDialog", "Not saved: see the Report view."))
            return
        if recording:
            name = os.path.basename(path)
            recorder.record("sketch", n=int(name[len("sketch_"):-len(".json")]),
                            file=f"sketches/{name}")
        text = translate("MenuSketchDialog", "Menu sketch saved: {path}").format(path=path)
        self._status.setText(text)
        mw = FreeCADGui.getMainWindow()
        if mw is not None:
            mw.statusBar().showMessage(text, 8000)


def show_dialog(parent=None):
    """Open the sketcher on the last Fields menu shown, or bring the open one to the front.
    A closed dialog starts a new sketch when it is opened again."""
    global _instance
    if _instance is None:
        _instance = MenuSketchDialog(parent)
    elif not _instance.isVisible():
        _instance.load(_last_shown())
    _instance.show()
    _instance.raise_()
    _instance.activateWindow()
    return _instance
