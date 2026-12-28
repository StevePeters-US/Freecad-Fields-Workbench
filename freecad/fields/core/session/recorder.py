# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""The session recorder: one recording = a folder with a start state and an event log.

`start()` makes <recordings_dir()>/<timestamp>/ holding start.json (+ start.FCStd, a copy of
the active document) and session.jsonl, one JSON object per line. Event sources call
`record(kind, **data)`; this module itself records Fields warnings/errors (logger listener),
document transactions (document observer) and selection changes (selection observer).

Its button is experimental (`fld_experimental`); a script can start one at any time
(`api.start_recording`).
"""
import datetime
import json
import os
import shutil
import threading
import time

import FreeCAD
import FreeCADGui
from PySide import QtWidgets

from freecad.fields.core import fld_logger, fld_settings
from freecad.fields.core.fld_prefs import PREFS_PATH
from freecad.fields.core.selection_entries import selection_entries, sub_names

# True exactly while a recording is open. The input filter reads it on every event, so it
# must stay a plain module attribute.
ACTIVE = False

# The command that starts a tool editing an existing object (start.json's tool_command).
EDIT_COMMAND = "Fields_EditObject"

# (key, type tag, default) -- the Fields preferences saved in start.json; replay restores them.
START_PREF_KEYS = (
    ("MenuStyle", "int", 1),
    ("PieRadius", "int", 105),
    ("SnapVertex", "bool", True),
    ("SnapGuideEnabled", "bool", True),
    ("ExperimentalFeatures", "bool", False),
    ("SnapPixelRadius", "float", 12.0),
    ("SnapGridStep", "float", 1.0),
    ("SnapAngleStep", "float", 15.0),
    ("SnapScaleStep", "float", 0.1),
)

_file = None
_folder = None
_t0 = 0.0
_seq = 0
_lock = threading.Lock()
_listener_added = False
_doc_observer = None
_sel_observer = None
_quit_signal_connected = None     # the aboutToQuit signal _on_quit is connected to, or None


def recordings_dir():
    """Folder that holds every recording."""
    return os.path.join(FreeCAD.getUserAppDataDir(), "Fields", "recordings")


def is_recording():
    """Whether a recording is open."""
    return ACTIVE


def current_folder():
    """The open recording's folder, or None."""
    return _folder


# ── Events ──────────────────────────────────────────────────────────────────

def record(kind, **data):
    """Append {"seq", "t" (ms since start), "kind", **data} to session.jsonl; no-op when off.

    A value that isn't JSON-serialisable is written as its repr(). A write failure stops the
    recording and logs an error.
    """
    global _seq
    if not ACTIVE:
        return
    failure = None
    with _lock:
        if _file is None:
            return
        entry = {"seq": _seq, "t": round((time.monotonic() - _t0) * 1000.0, 1), "kind": kind}
        entry.update(data)
        try:
            _file.write(json.dumps(entry, default=repr) + "\n")
            _file.flush()
            _seq += 1
        except OSError as exc:
            failure = exc
            _close()
    if failure is not None:
        # After _close removed the listener, so this error can't re-enter record().
        fld_logger.error(f"[Session] Recording stopped, could not write the log: {failure}")


def current_seq():
    """The seq of the last line written to the open log, or -1 when none is open."""
    with _lock:
        return _seq - 1 if ACTIVE else -1


def _on_log(level, text):
    record("log", level=level, msg=text)


class _DocObserver:
    """Document observer: transactions, undo/redo and document lifecycle."""

    def _rec(self, kind, doc, **data):
        # doc.Name is read inside the try: a dying document must never raise into FreeCAD.
        try:
            record(kind, doc=doc.Name, **data)
        except Exception as e:
            fld_logger.debug(f"[Session] document event {kind} not recorded: {e}")

    def slotOpenTransaction(self, doc, name):
        self._rec("tx_open", doc, name=name)

    def slotCommitTransaction(self, doc):
        self._rec("tx_commit", doc)

    def slotAbortTransaction(self, doc):
        self._rec("tx_abort", doc)

    def slotUndoDocument(self, doc):
        self._rec("undo", doc)

    def slotRedoDocument(self, doc):
        self._rec("redo", doc)

    def slotCreatedDocument(self, doc):
        self._rec("doc_created", doc)

    def slotDeletedDocument(self, doc):
        self._rec("doc_deleted", doc)

    def slotActivateDocument(self, doc):
        self._rec("doc_activated", doc)


class _SelObserver:
    """Selection observer: add / remove / clear."""

    def _rec(self, kind, **data):
        try:
            record(kind, **data)
        except Exception as e:
            fld_logger.debug(f"[Session] selection event {kind} not recorded: {e}")

    def addSelection(self, doc, obj, sub, pnt):
        self._rec("sel_add", doc=doc, obj=obj, sub=sub)

    def removeSelection(self, doc, obj, sub):
        self._rec("sel_remove", doc=doc, obj=obj, sub=sub)

    def clearSelection(self, doc):
        self._rec("sel_clear", doc=doc)


# ── Start / stop ────────────────────────────────────────────────────────────

def _has_content(folder, sub):
    """Whether folder/sub is a directory with at least one entry."""
    path = os.path.join(folder, sub)
    return os.path.isdir(path) and bool(os.listdir(path))


def _prune(keep):
    """Delete the oldest plain recordings until at most keep - 1 plain ones remain.

    A recording with a non-empty notes/ or sketches/ folder is never deleted and doesn't
    count toward the limit.
    """
    root = recordings_dir()
    if not os.path.isdir(root):
        return
    plain = [os.path.join(root, n) for n in sorted(os.listdir(root))
             if os.path.isdir(os.path.join(root, n))
             and not _has_content(os.path.join(root, n), "notes")
             and not _has_content(os.path.join(root, n), "sketches")]
    while len(plain) > keep - 1:
        oldest = plain.pop(0)
        try:
            shutil.rmtree(oldest)
        except OSError as exc:
            fld_logger.warn(f"[Session] Could not delete old recording {oldest}: {exc}")


def _new_folder():
    """Create and return recordings_dir()/<YYYY-MM-DD_HH-MM-SS>, with -2, -3 ... on a clash."""
    base = os.path.join(recordings_dir(), time.strftime("%Y-%m-%d_%H-%M-%S"))
    path = base
    n = 1
    while os.path.exists(path):
        n += 1
        path = f"{base}-{n}"
    os.makedirs(path)
    return path


def _prefs_snapshot():
    """{key: [type tag, value]} for every START_PREF_KEYS entry, read with its typed getter."""
    grp = FreeCAD.ParamGet(PREFS_PATH)
    getters = {"int": grp.GetInt, "bool": grp.GetBool, "float": grp.GetFloat}
    return {key: [tag, getters[tag](key, default)] for key, tag, default in START_PREF_KEYS}


def _active_view():
    """The active 3D view, or None."""
    gui_doc = getattr(FreeCADGui, "ActiveDocument", None)
    return getattr(gui_doc, "ActiveView", None) if gui_doc is not None else None


def _active_tool_name():
    """The active Fields tool's class name, or None."""
    try:
        from freecad.fields.core.input.fld_tool_manager import FldToolManager
        tool = FldToolManager.get_instance().get_active_tool()
    except Exception as e:
        fld_logger.debug(f"[Session] active tool not read: {e}")
        return None
    return type(tool).__name__ if tool is not None else None


def _active_tool_command():
    """The command that starts the active Fields tool, or None.

    A tool editing an existing object was started by Edit Shape, whatever its
    `get_command_id()` says: a creator in edit mode still names its create command."""
    try:
        from freecad.fields.core.input.fld_tool_manager import FldToolManager
        tool = FldToolManager.get_instance().get_active_tool()
        if tool is None or not hasattr(tool, "get_command_id"):
            return None
        if getattr(tool, "_is_editing", False) is True:
            return EDIT_COMMAND
        return tool.get_command_id() or None
    except Exception as e:
        fld_logger.debug(f"[Session] active tool command not read: {e}")
        return None


def _start_selection(doc):
    """[[obj, sub], ...] selected in doc ("" for a whole object); [] with none."""
    if doc is None:
        return []
    out = []
    for sel in selection_entries(doc.Name):
        for sub in sub_names(sel) or [""]:
            out.append([sel.ObjectName, sub])
    return out


def _start_state(folder):
    """Write start.json (and start.FCStd when a document is active) into folder."""
    doc = FreeCAD.ActiveDocument
    doc_info = None
    if doc is not None:
        doc.saveCopy(os.path.join(folder, "start.FCStd"))
        doc_info = {"name": doc.Name, "label": doc.Label, "file": os.path.basename(doc.FileName or "")}
    view = _active_view()
    camera = view.getCamera() if view is not None and hasattr(view, "getCamera") else None
    view_size = list(view.getSize()) if view is not None and hasattr(view, "getSize") else None
    version = []
    if hasattr(FreeCAD, "Version"):
        version = list(FreeCAD.Version())
    state = {
        "format": 1,
        "created": datetime.datetime.now().isoformat(timespec="seconds"),
        "freecad_version": version,
        "document": doc_info,
        "camera": camera,
        "view_size": view_size,
        "prefs": _prefs_snapshot(),
        "tool": _active_tool_name(),
        "tool_command": _active_tool_command(),
        "selection": _start_selection(doc),
    }
    with open(os.path.join(folder, "start.json"), "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1, default=repr)


def _remove(what, fn, *args):
    """Run one teardown step; a failure is logged and the rest still run."""
    try:
        fn(*args)
    except Exception as e:
        fld_logger.debug(f"[Session] could not remove {what}: {e}")


def _on_quit():
    """QApplication.aboutToQuit: FreeCAD is closing, so save the recording."""
    stop(reason="quit")


def _quit_signal():
    """The running QApplication's aboutToQuit signal, or None (no application, e.g. headless)."""
    app = QtWidgets.QApplication.instance()
    return getattr(app, "aboutToQuit", None) if app is not None else None


def _install_hotkey():
    try:
        from freecad.fields.core.session import notes     # notes imports this module
        notes.install_hotkey()
    except Exception as e:
        # No F9 note, but the recording itself is fine.
        fld_logger.error(f"[Session] F9 note hotkey not installed: {e}")


def _remove_hotkey():
    from freecad.fields.core.session import notes
    notes.remove_hotkey()


def _install_panel_capture():
    try:
        from freecad.fields.core.session import panel_capture     # imports this module
        panel_capture.install()
    except Exception as e:
        # No panel values in the recording, but the recording itself is fine.
        fld_logger.error(f"[Session] panel capture not installed: {e}")


def _remove_panel_capture():
    from freecad.fields.core.session import panel_capture
    panel_capture.remove()


def _install_command_capture():
    try:
        from freecad.fields.core.session import command_capture     # imports this module
        command_capture.install()
    except Exception as e:
        # No command lines in the recording, but the recording itself is fine.
        fld_logger.error(f"[Session] command capture not installed: {e}")


def _remove_command_capture():
    from freecad.fields.core.session import command_capture
    command_capture.remove()


def _disconnect_quit():
    global _quit_signal_connected
    sig = _quit_signal_connected
    _quit_signal_connected = None
    if sig is not None:
        sig.disconnect(_on_quit)


def _close():
    """Remove the observers and listener, close the file, clear the state. Caller may hold _lock."""
    global ACTIVE, _file, _folder, _listener_added, _doc_observer, _sel_observer
    ACTIVE = False
    _remove("quit hook", _disconnect_quit)
    _remove("note hotkey", _remove_hotkey)
    _remove("panel capture", _remove_panel_capture)
    _remove("command capture", _remove_command_capture)
    if _sel_observer is not None:
        _remove("selection observer", FreeCADGui.Selection.removeObserver, _sel_observer)
        _sel_observer = None
    if _doc_observer is not None:
        _remove("document observer", FreeCAD.removeDocumentObserver, _doc_observer)
        _doc_observer = None
    if _listener_added:
        fld_logger.remove_listener(_on_log)
        _listener_added = False
    if _file is not None:
        _remove("session file", _file.close)
        _file = None
    _folder = None


def start():
    """Start a recording. Returns its folder, or None when it did not start.

    Already recording returns the current folder.
    """
    global ACTIVE, _file, _folder, _t0, _seq, _listener_added, _doc_observer, _sel_observer
    global _quit_signal_connected
    if ACTIVE:
        return _folder
    try:
        _prune(fld_settings.get_recordings_keep())
        folder = _new_folder()
        _start_state(folder)
        _file = open(os.path.join(folder, "session.jsonl"), "a", encoding="utf-8")
        _folder = folder
        _t0 = time.monotonic()
        _seq = 0
        ACTIVE = True
        fld_logger.add_listener(_on_log)
        _listener_added = True
        doc_observer = _DocObserver()
        FreeCAD.addDocumentObserver(doc_observer)
        _doc_observer = doc_observer
        sel_observer = _SelObserver()
        FreeCADGui.Selection.addObserver(sel_observer)
        _sel_observer = sel_observer
        sig = _quit_signal()
        if sig is not None:
            sig.connect(_on_quit)
            _quit_signal_connected = sig
        _install_hotkey()
        _install_panel_capture()
        _install_command_capture()
        record("start", folder=os.path.basename(folder))
        return folder
    except Exception as exc:
        with _lock:
            _close()
        fld_logger.error(f"[Session] Recording did not start: {exc}")
        return None


def stop(reason="user"):
    """Stop recording. Returns the folder that was closed, or None when not recording.

    `reason` is written on the stop line: "user", or "quit" when FreeCAD is closing.
    """
    if not ACTIVE:
        return None
    folder = _folder
    record("stop", reason=reason)
    with _lock:
        _close()
    return folder
