# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Notes: a typed note with a screenshot, taken at any moment of a recording.

`begin_note()` grabs the screen first (an open right-click menu or pie is still on it), saves
what is open as data, closes the menu and opens the note box. Saving writes
<recording>/notes/note_<n>.json beside note_<n>.png.

F9 reaches `begin_note` through an application event filter, installed only while recording
(`install_hotkey` / `remove_hotkey`, called by the recorder's start and close). A Qt popup
takes the keyboard, so a command shortcut never fires while a menu is open, which is exactly
when a note is wanted; the application filter sees the key first.
"""
import datetime
import json
import os
import re

import FreeCADGui
from PySide import QtCore, QtGui, QtWidgets

from freecad.fields.core import fld_logger
from freecad.fields.core.selection_entries import selection_entries, sub_names
from freecad.fields.core.input.fld_menu import FldMenuManager, qmenu_info
from freecad.fields.core.input.fld_tool_manager import FldToolManager
from freecad.fields.core.session import recorder, screen_grab
from freecad.fields.core.session.note_box import NoteBox

_busy = False          # a note is being taken: from begin_note until the box saves or discards
_box = None            # the open NoteBox (keeps a reference)
_filter = None         # the installed hotkey filter, or None
_last_taken = [None, 0]  # [folder, highest note number handed out in it]
_NOTE_FILE = re.compile(r"^note_(\d+)\.(json|png)$")


def is_note_open():
    """Whether a note is being taken (the box is open or about to open)."""
    return _busy


def _next_number(notes_dir):
    """1 + the highest note number in notes_dir, so a number is never reused."""
    highest = 0
    for name in os.listdir(notes_dir):
        m = _NOTE_FILE.match(name)
        if m:
            highest = max(highest, int(m.group(1)))
    return highest + 1


def _collect(what, fn):
    """fn(), or None with a log line when it fails."""
    try:
        return fn()
    except Exception as e:
        fld_logger.error(f"[Session] note {what} not read: {e}")
        return None


def _selection():
    out = []
    for sel in selection_entries():
        subs = sub_names(sel) or [""]
        out.extend({"doc": sel.DocumentName, "obj": sel.ObjectName, "sub": sub} for sub in subs)
    return out


def _tool():
    tool = FldToolManager.get_instance().get_active_tool()
    return type(tool).__name__ if tool is not None else None


def _camera():
    view = recorder._active_view()
    return view.getCamera() if view is not None else None


def _active_popup():
    return QtWidgets.QApplication.activePopupWidget()


def _close_popups():
    """Close every open Qt popup, innermost first (a submenu, then the menu it hangs from)."""
    seen = set()
    while True:
        widget = _active_popup()
        if widget is None or id(widget) in seen:
            return
        seen.add(id(widget))
        widget.close()


def _active_editor_window():
    """The active window when it is not the main window (e.g. a node editor), else None."""
    win = QtWidgets.QApplication.activeWindow()
    if win is None or win is FreeCADGui.getMainWindow():
        return None
    return win


def _graph_editor(win):
    """The node editor's target plus the selected card ids, or None when `win` is no editor."""
    target_fn = getattr(win, "session_target", None)
    if target_fn is None:
        return None
    target = target_fn()
    if target is None:
        return None
    selected = [item.node_id for item in win.scene.selectedItems() if hasattr(item, "node_id")]
    return {**target, "selected": selected}


def _status(text, ms=4000):
    mw = FreeCADGui.getMainWindow()
    if mw is not None:
        mw.statusBar().showMessage(text, ms)


def begin_note():
    """Take a note: screenshot, state, close the open menu, open the box.
    False when not recording, a note is already open, or it failed (logged)."""
    global _busy
    if not recorder.is_recording() or _busy:
        return False
    _busy = True
    try:
        folder = recorder.current_folder()
        notes_dir = os.path.join(folder, "notes")
        os.makedirs(notes_dir, exist_ok=True)
        n = _next_number(notes_dir)
        # A discarded note leaves no file, so the files alone would give its number again.
        if _last_taken[0] == folder:
            n = max(n, _last_taken[1] + 1)
        _last_taken[:] = [folder, n]
        png = f"note_{n}.png"
        menus = FldMenuManager.get_instance()
        # First: the menu is on screen now and is closed below.
        popup = (_collect("menu widget", menus.active_menu_widget)
                 or _collect("popup widget", _active_popup))
        editor = _collect("editor window", _active_editor_window)
        size = screen_grab.grab_main_window(os.path.join(notes_dir, png), popup_widget=popup,
                                            extra_windows=[editor] if editor is not None else [])

        def _menu():
            info = menus.open_menu_info()
            if info is None and isinstance(popup, QtWidgets.QMenu):
                info = qmenu_info(popup)
            return info

        state = {
            "menu": _collect("menu", _menu),
            "graph_editor": _collect("graph editor", lambda: _graph_editor(editor)),
            "tool": _collect("tool", _tool),
            "selection": _collect("selection", _selection),
            "camera": _collect("camera", _camera),
        }
        recorder.record("note_begin", n=n)
        seq_at_begin = recorder.current_seq()
        menus.close_open_menu()
        # A plain Qt menu (a node editor's card menu) is not the Fields menu: it stays open
        # and its exec() loop keeps the keyboard, so the box could not be typed into.
        _collect("popup close", _close_popups)

        def _save(text):
            _finish_save(folder, n, text, seq_at_begin, png if size else None, state)

        def _discard():
            _finish_discard(folder, n, png)

        QtCore.QTimer.singleShot(0, lambda: _open_box(n, _save, _discard))
        return True
    except Exception as e:
        _busy = False
        fld_logger.error(f"[Session] note not started: {e}")
        return False


def _open_box(n, on_save, on_discard):
    global _box, _busy
    try:
        _box = NoteBox(n, on_save, on_discard, FreeCADGui.getMainWindow())
        _box.show_at(QtGui.QCursor.pos())
    except Exception as e:
        fld_logger.error(f"[Session] note box not opened: {e}")
        _box = None
        on_discard()


def _finish_save(folder, n, text, seq_at_begin, screenshot, state):
    global _busy, _box
    _busy, _box = False, None
    try:
        note = {"format": 1, "n": n, "text": text,
                "created": datetime.datetime.now().isoformat(timespec="seconds"),
                "seq_at_begin": seq_at_begin, "screenshot": screenshot}
        note.update(state)
        rel = f"notes/note_{n}.json"
        with open(os.path.join(folder, "notes", f"note_{n}.json"), "w", encoding="utf-8") as f:
            json.dump(note, f, indent=1, default=repr)
        recorder.record("note", n=n, file=rel)
        _status(f"Note {n} saved")
    except Exception as e:
        fld_logger.error(f"[Session] note {n} not saved: {e}")


def _finish_discard(folder, n, png):
    global _busy, _box
    _busy, _box = False, None
    try:
        path = os.path.join(folder, "notes", png)
        if os.path.exists(path):
            os.remove(path)
        recorder.record("note_discarded", n=n)
    except Exception as e:
        fld_logger.error(f"[Session] note {n} discard failed: {e}")


# -- F9 ------------------------------------------------------------------------

class _HotkeyFilter(QtCore.QObject):
    """Application event filter: F9 takes a note and nothing else sees it."""

    def eventFilter(self, obj, event):
        etype = event.type()
        if etype != QtCore.QEvent.KeyPress and etype != QtCore.QEvent.ShortcutOverride:
            return False
        if event.key() != QtCore.Qt.Key_F9 or event.modifiers() != QtCore.Qt.NoModifier:
            return False
        if etype == QtCore.QEvent.ShortcutOverride:
            # Keep FreeCAD's shortcut map (the Add Note command's F9) from also firing.
            event.accept()
            return True
        if event.isAutoRepeat() or _busy:
            return False
        begin_note()
        return True


def install_hotkey():
    """Install the F9 filter on the application (once); no application: do nothing."""
    global _filter
    app = QtWidgets.QApplication.instance()
    if app is None or _filter is not None:
        return
    _filter = _HotkeyFilter()
    app.installEventFilter(_filter)


def remove_hotkey():
    """Remove the F9 filter, if installed."""
    global _filter
    flt, _filter = _filter, None
    app = QtWidgets.QApplication.instance()
    if flt is not None and app is not None:
        app.removeEventFilter(flt)
