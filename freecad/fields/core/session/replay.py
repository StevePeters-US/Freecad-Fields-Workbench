# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Replay a session recording and report where it diverged.

`start(path)` reopens the recording's start state (a copy of start.FCStd opened from a temp
folder, the camera, the Fields preferences) and plays session.jsonl line by line on one
`QTimer` single-shot chain, never a blocking sleep. Each line is an action (replay does it),
a check (replay compares what it sees with the log) or ignored (`STEP_KINDS`). The replay
stops at the first divergence, before `note_begin n` when asked to stop at note n, at the end,
or on Esc, and ends in one exit function (`Runner._finish`) that removes everything it
installed, puts the preferences back, writes <recording>/replay_<timestamp>.json and calls
`on_done(report)` once.

`replay(path)` is the entry point for a script: it runs `start` and spins a local event loop until
the report is in.

Pace: a line plays its recorded gap after the previous step line, capped at GAP_CAP_MS unless a
mouse button is held (`pace`). A check that doesn't hold yet is polled every POLL_MS for up to
SETTLE_MS. Transaction lines are deferred: each is matched against what replay's own document
observer saw; one still unmatched once the next action has settled is a divergence.
"""
import datetime
import json
import os
import re
import shutil
import tempfile
import traceback

import FreeCAD
import FreeCADGui
from PySide import QtCore, QtWidgets

from freecad.fields.core import fld_logger
from freecad.fields.core.fld_prefs import PREFS_PATH
from freecad.fields.core.selection_entries import selection_entries, sub_names
from freecad.fields.core.session import recorder

SETTLE_MS = 2000
POLL_MS = 50
MAX_POLLS = SETTLE_MS // POLL_MS
GAP_CAP_MS = 1000

TX_KINDS = frozenset({"tx_open", "tx_commit", "tx_abort", "undo", "redo"})
SEL_KINDS = frozenset({"sel_add", "sel_remove", "sel_clear"})
CHECK_KINDS = frozenset({"menu_shown", "tool_start", "tool_end", "gizmo_start", "gizmo_end"})
# Actions after which held transaction lines must have been seen.
SETTLING_ACTIONS = frozenset({"input", "command", "menu_pick", "panel_value", "panel_click",
                              "task_accept", "task_reject", "graph_editor_open",
                              "graph_editor_close", "graph_edit"})
ACTION_KINDS = SETTLING_ACTIONS | {"menu_closed"} | SEL_KINDS
# The lines a replay plays (and counts as steps); every other kind is ignored.
STEP_KINDS = ACTION_KINDS | CHECK_KINDS | TX_KINDS

# A recording can come from anyone, so replay runs only what works on the replayed document:
# Fields' own commands and these.
REPLAYED_STD_COMMANDS = frozenset({
    "Std_Undo", "Std_Redo", "Std_Delete", "Std_SelectAll", "Std_ToggleVisibility",
    "Std_ShowSelection", "Std_HideSelection", "Std_Refresh", "Std_ViewFitAll",
    "Std_ViewFitSelection", "Std_ViewHome", "Std_ViewIsometric", "Std_ViewFront", "Std_ViewRear",
    "Std_ViewTop", "Std_ViewBottom", "Std_ViewLeft", "Std_ViewRight", "Std_OrthographicCamera",
    "Std_PerspectiveCamera"})
_GRAPH_FILE = re.compile(r"graphs/[0-9]+\.json")
_GRAPH_PROPS = frozenset({"FieldGraphJson", "MaterialGraphJson", "NodeGraphJson"})

_runner = None          # the running Runner, or None
_last_refusal = ""      # why the last start() refused


def _schedule(ms, fn):
    """Call `fn` after `ms` milliseconds on the Qt event loop (a test replaces this)."""
    QtCore.QTimer.singleShot(int(ms), fn)


def pace(gap_ms, held):
    """The wait before a step `gap_ms` after the previous one: the gap, capped at GAP_CAP_MS
    unless a mouse button is held (long press and drags depend on the exact gap)."""
    gap = max(0.0, float(gap_ms))
    return gap if held else min(gap, float(GAP_CAP_MS))


def may_run(command):
    """Whether replay runs `command`, a name read from a recording."""
    return isinstance(command, str) and (
        command.startswith("Fields_") or command in REPLAYED_STD_COMMANDS)


def _refused(command):
    return _div("a Fields or view command", str(command),
                f"replay does not run {command}", kind="unsupported")


def count_steps(lines):
    """How many of the logged lines a replay plays (the report's steps_total)."""
    return sum(1 for line in lines if line.get("kind") in STEP_KINDS)


# How far back a command's own lines can reach: the time a command takes to run.
COMMAND_RUN_MS = 1000
# Lines a command's run writes (its tool starting, its transaction, the selection it sets).
_COMMAND_EFFECTS = CHECK_KINDS | TX_KINDS | SEL_KINDS


def command_first(lines):
    """`lines` with each `command` line moved back before the lines its own run wrote.

    FreeCAD connects its handler to an action's `triggered` before the recorder can, so the
    command runs first and its line is logged after what it caused (live: tool_start, then
    command). A check, tx or selection line logged up to COMMAND_RUN_MS before the command,
    with no other action between, came from the command's run.
    """
    out = []
    for line in lines:
        if line.get("kind") == "command":
            t = float(line.get("t", 0.0))
            j = len(out)
            while (j > 0 and out[j - 1].get("kind") in _COMMAND_EFFECTS
                   and t - float(out[j - 1].get("t", t)) <= COMMAND_RUN_MS):
                j -= 1
            out.insert(j, line)
        else:
            out.append(line)
    return out


class _Wait:
    """A step that doesn't hold yet: poll again; after SETTLE_MS call `on_timeout()`, which
    returns a divergence dict or None (passed, e.g. after a fix-up)."""

    def __init__(self, on_timeout):
        self.on_timeout = on_timeout


def _div(expected, found, detail="", kind=None):
    d = {"expected": expected, "found": found, "detail": detail}
    if kind is not None:
        d["kind"] = kind
    return d


# ── The environment (small, so a test can replace each) ────────────────────

def _open_document(folder, doc_info):
    """Open the start state as a new document and return it.

    start.FCStd and every other start* entry beside it (the sculpt sidecar folder) are copied to
    a temporary folder first, so a save during replay never touches the recording.
    `doc_info` None means the recording began with no document: a new empty one.
    """
    if not doc_info:
        return FreeCAD.newDocument()
    src = os.path.join(folder, "start.FCStd")
    if not os.path.isfile(src):
        raise FileNotFoundError(f"start.FCStd missing in {folder}")
    tmp = tempfile.mkdtemp(prefix="fields_replay_")
    for name in os.listdir(folder):
        if not name.startswith("start"):
            continue
        path = os.path.join(folder, name)
        if os.path.islink(path):
            continue                    # a recording holds none; it could lead anywhere
        if os.path.isdir(path):
            shutil.copytree(path, os.path.join(tmp, name), symlinks=True)
        else:
            shutil.copy2(path, os.path.join(tmp, name))
    return FreeCAD.openDocument(os.path.join(tmp, "start.FCStd"))


def _active_view():
    gui_doc = getattr(FreeCADGui, "ActiveDocument", None)
    return getattr(gui_doc, "ActiveView", None) if gui_doc is not None else None


def _status_bar():
    mw = FreeCADGui.getMainWindow()
    return mw.statusBar() if mw is not None else None


def _active_tool_name():
    from freecad.fields.core.input.fld_tool_manager import FldToolManager
    tool = FldToolManager.get_instance().get_active_tool()
    return type(tool).__name__ if tool is not None else None


def _menu_manager():
    from freecad.fields.core.input.fld_menu import FldMenuManager
    return FldMenuManager.get_instance()


def _gizmo_state():
    """(handle name, [values]) of the active tool's gizmo, or None when it has none.

    Reads the controller's last handle and the value it names as it stands now (as the HUD
    does); values is None when the handle names no value."""
    from freecad.fields.core.input.fld_tool_manager import FldToolManager
    tool = FldToolManager.get_instance().get_active_tool()
    ctl = getattr(tool, "gizmo_controller", None)
    handle = getattr(ctl, "last_handle", None)
    if ctl is None or handle is None:
        return None
    entry = None
    target = getattr(ctl, "_target", None)
    if target is not None:
        entry = ctl._entry_data(ctl._entry(target.gizmo_snapshot(), handle))
    return handle.name, (entry or {}).get("values")


def _open_editors():
    """The node editors on screen."""
    from freecad.fields.core.gui.node_editor.node_editor_base import NodeEditorDialogBase
    return [w for w in QtWidgets.QApplication.topLevelWidgets()
            if isinstance(w, NodeEditorDialogBase) and w.isVisible()]


def _selection():
    """The current selection as a set of (object name, sub-element)."""
    out = set()
    for sx in selection_entries():
        subs = sub_names(sx) or [""]
        for sub in subs:
            out.add((sx.ObjectName, sub))
    return out


def _modal_widget():
    fn = getattr(QtWidgets.QApplication, "activeModalWidget", None)
    return fn() if fn is not None else None


class _InputBlocker(QtCore.QObject):
    """Application event filter for the replay only: consumes the user's real (spontaneous)
    mouse, wheel and key events; Esc stops the replay. The replay's own sent events are not
    spontaneous and pass."""

    def __init__(self, runner):
        super().__init__()
        self._runner = runner
        QE = QtCore.QEvent
        self._types = {QE.MouseButtonPress, QE.MouseButtonRelease, QE.MouseButtonDblClick,
                       QE.MouseMove, QE.Wheel, QE.KeyPress, QE.KeyRelease}

    def eventFilter(self, obj, event):
        try:
            if event.type() not in self._types or not event.spontaneous():
                return False
            if event.type() == QtCore.QEvent.KeyPress and event.key() == QtCore.Qt.Key_Escape:
                # Deferred: never tear the filter down from inside its own call.
                QtCore.QTimer.singleShot(0, self._runner.stop)
            return True
        except Exception as e:
            fld_logger.error(f"[Session] replay input filter: {e}")
            return False


class _TxObserver:
    """Document observer: the replay document's transaction events, in order."""

    def __init__(self, runner):
        self._runner = runner

    def _seen(self, kind, doc, name=None):
        try:
            if doc.Name == self._runner.doc_name:
                self._runner.observed.append((kind, name))
        except Exception as e:
            fld_logger.debug(f"[Session] replay tx event {kind} not seen: {e}")

    def slotOpenTransaction(self, doc, name):
        self._seen("tx_open", doc, name)

    def slotCommitTransaction(self, doc):
        self._seen("tx_commit", doc)

    def slotAbortTransaction(self, doc):
        self._seen("tx_abort", doc)

    def slotUndoDocument(self, doc):
        self._seen("undo", doc)

    def slotRedoDocument(self, doc):
        self._seen("redo", doc)


# ── The runner ──────────────────────────────────────────────────────────────

class Runner:
    """One replay. `begin()` sets up and schedules the first step; the chain runs itself."""

    def __init__(self, path, until_note=None, on_done=None):
        self.folder = os.path.abspath(path)
        self.until_note = until_note
        self.on_done = on_done
        self.lines = []
        self.idx = 0
        self.steps_done = 0
        self.steps_total = 0
        self.held_tx = []            # logged tx lines not yet matched
        self.observed = []           # (kind, name) seen by the observer, not yet matched
        self.doc_name = None
        self.fixups = []
        self.warnings = []
        self.errors_logged = []
        self.divergence = None
        self.result = "running"
        self.done = False
        self._recorded_errors = set()
        self._last_t = 0.0
        self._button_held = False
        self._polls = 0
        self._tx_name = None         # name of the last tx_open with no action since
        self._rec_view = None        # the recorded view size of the last mouse line
        self._mods_held = 0          # modifier keys replay has pressed and not released
        self._sel_model = set()      # (obj, sub) the log implies
        self._prefs_before = None    # {key: (tag, value)} found before replay
        self._observer = None
        self._blocker = None
        self._label = None
        self._listener = None

    # -- setup --------------------------------------------------------------

    def begin(self):
        state = self._read_state()
        self.lines = self._read_lines()
        self.steps_total = count_steps(self.lines)
        self._recorded_errors = {str(line.get("msg")) for line in self.lines
                                 if line.get("kind") == "log" and line.get("level") == "ERROR"}
        self._listener = self._on_log
        fld_logger.add_listener(self._listener)
        self._apply_prefs(state.get("prefs") or {})
        doc = _open_document(self.folder, state.get("document"))
        self.doc_name = doc.Name
        self._apply_view(state)
        self._observer = _TxObserver(self)
        FreeCAD.addDocumentObserver(self._observer)
        app = QtWidgets.QApplication.instance()
        if app is not None:
            self._blocker = _InputBlocker(self)
            app.installEventFilter(self._blocker)
        self._show_label()
        self._put_back_selection(state.get("selection") or [])
        tool = state.get("tool")
        if tool and _active_tool_name() != tool:
            # The recording began inside a tool, which has no tool_start line: start it.
            command = state.get("tool_command")
            if not command:
                return self._diverge({}, _div(
                    tool, "no tool",
                    f"This recording started inside {tool}; replay has no command to start it.",
                    kind="started_in_tool"))
            if not may_run(command):
                return self._diverge({}, _refused(command))
            FreeCADGui.runCommand(command)
            self._polls = 0
            return self._await_tool(tool, command)
        self._advance()

    def _put_back_selection(self, pairs):
        """Select the recorded start selection in the replay document and seed the model."""
        FreeCADGui.Selection.clearSelection()
        self._sel_model = set()
        for obj, sub in pairs:
            FreeCADGui.Selection.addSelection(self.doc_name, obj, sub)
            self._sel_model.add((obj, sub))

    def _await_tool(self, tool, command):
        """Poll (up to SETTLE_MS) for the start command's tool to become active."""
        found = _active_tool_name()
        if found == tool:
            return self._advance()
        if self._polls >= MAX_POLLS:
            return self._diverge({}, _div(
                tool, found or "no tool",
                f"This recording started inside {tool}; replay ran {command} but "
                f"{found or 'no tool'} started.",
                kind="started_in_tool"))
        self._polls += 1
        _schedule(POLL_MS, lambda: self._guard(self._await_tool, tool, command))

    def _read_state(self):
        path = os.path.join(self.folder, "start.json")
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError) as e:
            self.warnings.append(f"start.json not read ({e}): replaying into a new document")
            return {}

    def _read_lines(self):
        out = []
        with open(os.path.join(self.folder, "session.jsonl"), encoding="utf-8") as f:
            for n, text in enumerate(f, 1):
                if not text.strip():
                    continue
                try:
                    out.append(json.loads(text))
                except ValueError:
                    self.warnings.append(f"session.jsonl line {n} is not JSON: skipped")
        return command_first(out)

    def _apply_prefs(self, prefs):
        grp = FreeCAD.ParamGet(PREFS_PATH)
        getters = {"int": grp.GetInt, "bool": grp.GetBool, "float": grp.GetFloat}
        setters = {"int": grp.SetInt, "bool": grp.SetBool, "float": grp.SetFloat}
        types = {"int": int, "bool": bool, "float": (int, float)}
        known = {key: (tag, default) for key, tag, default in recorder.START_PREF_KEYS}
        before, wanted = {}, {}
        for key, pair in prefs.items():
            try:
                tag, value = pair
                if key not in known or tag != known[key][0] or not isinstance(value, types[tag]):
                    raise ValueError("not a preference a recording holds")
                before[key] = (tag, getters[tag](key, known[key][1]))
                wanted[key] = value
            except (KeyError, TypeError, ValueError) as e:
                self.warnings.append(f"preference {key} not applied: {e}")
        self._prefs_before = before
        for key, (tag, _old) in before.items():
            setters[tag](key, wanted[key])

    def _restore_prefs(self):
        before, self._prefs_before = self._prefs_before, None
        if not before:
            return
        grp = FreeCAD.ParamGet(PREFS_PATH)
        setters = {"int": grp.SetInt, "bool": grp.SetBool, "float": grp.SetFloat}
        for key, (tag, value) in before.items():
            setters[tag](key, value)

    def _apply_view(self, state):
        view = _active_view()
        if view is None:
            self.warnings.append("no 3D view: camera not set")
            return
        camera = state.get("camera")
        if camera:
            view.setCamera(camera)
        rec_size = state.get("view_size")
        if rec_size and hasattr(view, "getSize"):
            size = list(view.getSize())
            if size != list(rec_size):
                self.warnings.append(f"view size {size} differs from the recorded {list(rec_size)}")

    def _on_log(self, level, text):
        if level == "ERROR" and str(text) not in self._recorded_errors:
            self.errors_logged.append(str(text))

    # -- the status-bar label ----------------------------------------------

    def _label_text(self):
        return f"Replaying step {min(self.steps_done + 1, self.steps_total)} / " \
               f"{self.steps_total} — Esc stops"

    def _show_label(self):
        try:
            bar = _status_bar()
            if bar is None:
                return
            self._label = QtWidgets.QLabel(self._label_text())
            bar.addPermanentWidget(self._label)
        except Exception as e:
            fld_logger.debug(f"[Session] replay label not shown: {e}")

    def _update_label(self):
        if self._label is not None:
            try:
                self._label.setText(self._label_text())
            except Exception as e:
                fld_logger.debug(f"[Session] replay label not updated: {e}")

    def _remove_label(self):
        label, self._label = self._label, None
        if label is not None:
            bar = _status_bar()
            if bar is not None:
                bar.removeWidget(label)
            label.deleteLater()

    # -- the chain ----------------------------------------------------------

    def _guard(self, fn, *args):
        """Run one scheduled step; an exception ends the replay with result "error"."""
        if self.done:
            return
        try:
            modal = _modal_widget()
            if modal is not None:
                title = modal.windowTitle() if hasattr(modal, "windowTitle") else ""
                return self._diverge(self._current(), _div(
                    "no modal dialog", f"modal dialog '{title}'", title, kind="modal_dialog"))
            fn(*args)
        except Exception as e:
            self._error(e)

    def _current(self):
        return self.lines[self.idx] if self.idx < len(self.lines) else {}

    def _advance(self):
        """Move to the next step line and schedule it at its recorded pace."""
        while self.idx < len(self.lines):
            line = self.lines[self.idx]
            kind = line.get("kind")
            if (kind == "note_begin" and self.until_note is not None
                    and line.get("n") == self.until_note):
                return self._settle_held(lambda: self._finish("note"))
            if kind in STEP_KINDS:
                break
            self.idx += 1
        else:
            return self._settle_held(lambda: self._finish("end"))
        line = self.lines[self.idx]
        t = float(line.get("t", self._last_t))
        wait = pace(t - self._last_t, self._button_held)
        self._last_t = t
        self._polls = 0
        self._update_label()
        _schedule(wait, lambda: self._guard(self.step))

    def step(self):
        """Play the current line: done, wait (poll again), or a divergence."""
        line = self.lines[self.idx]
        kind = line.get("kind")
        out = self._handle(line)
        if isinstance(out, _Wait):
            if self._polls < MAX_POLLS:
                self._polls += 1
                _schedule(POLL_MS, lambda: self._guard(self.step))
                return
            out = out.on_timeout()
        if out is not None:
            return self._diverge(line, out)
        self.steps_done += 1
        self.idx += 1
        if kind in SETTLING_ACTIONS:
            self._tx_name = None
            if self.held_tx:
                self._polls = 0
                return self._settle_held(self._advance)
        self._advance()

    def _settle_held(self, then):
        """Wait (up to SETTLE_MS) for every held tx line to be matched, then call `then`."""
        self._match_tx()
        if not self.held_tx:
            return then()
        if self._polls >= MAX_POLLS:
            line = self.held_tx[0]
            seen = ", ".join(_tx_text(k, n) for k, n in self.observed) or "none"
            return self._diverge(line, _div(_tx_text(line.get("kind"), line.get("name")),
                                            f"not seen (unmatched events: {seen})"))
        self._polls += 1
        _schedule(POLL_MS, lambda: self._guard(self._settle_held, then))

    def _match_tx(self):
        """Match held tx lines, in order, to observed events of the same kind (and name)."""
        while self.held_tx:
            line = self.held_tx[0]
            kind = line.get("kind")
            for i, (k, name) in enumerate(self.observed):
                if k == kind and (kind != "tx_open" or name == line.get("name")):
                    del self.observed[i]
                    self.held_tx.pop(0)
                    break
            else:
                return

    # -- the kinds ----------------------------------------------------------

    def _handle(self, line):
        kind = line.get("kind")
        if kind in TX_KINDS:
            self.held_tx.append(line)
            if kind == "tx_open":
                self._tx_name = line.get("name")
            self._match_tx()
            return None
        if kind in SEL_KINDS:
            return self._sel(line)
        return getattr(self, "_do_" + kind)(line)

    def _map_target(self, line):
        """The logged graph target, with the recorded document replaced by the replay's."""
        target = {k: line[k] for k in ("editor", "doc", "obj", "node") if k in line}
        target["doc"] = self.doc_name
        return target

    def _do_input(self, line):
        from freecad.fields.core.session import replay_input
        widget = replay_input.view_widget()
        if widget is None:
            return _div("a 3D view", "no 3D view")
        cur = [widget.width(), widget.height()]
        if line.get("view"):
            self._rec_view = line["view"]
        elif self._rec_view is not None:
            line = dict(line, view=self._rec_view)     # wheel lines carry no view size
        kind = line.get("type")
        if kind not in ("key_press", "key_release"):
            self._sync_modifiers(int(line.get("mods", 0) or 0), widget, cur)
        if kind in ("press", "release", "dblclick"):
            # Hover moves aren't recorded and hover-driven tools read the last move. Before
            # a release the move carries the buttons still held, as a real one would.
            buttons = 0
            if kind == "release":
                buttons = int(line.get("buttons", 0)) | int(line.get("button", 0))
            replay_input.post({"type": "move", "button": 0, "buttons": buttons,
                               "mods": line.get("mods", 0), "pos": line.get("pos"),
                               "view": line.get("view")}, widget, cur)
        replay_input.post(line, widget, cur)
        if kind in ("press", "release", "dblclick", "move"):
            self._button_held = bool(int(line.get("buttons", 0)))
        return None

    def _sync_modifiers(self, wanted, widget, cur=None):
        """Press or release Shift/Ctrl/Alt so the held ones match `wanted`."""
        from freecad.fields.core.session import replay_input
        for key_line in replay_input.modifier_key_lines(self._mods_held, wanted):
            replay_input.post(key_line, widget, cur)
            self._mods_held = key_line["mods"]

    def _release_modifiers(self):
        if not self._mods_held:
            return
        from freecad.fields.core.session import replay_input
        widget = replay_input.view_widget()
        if widget is not None:
            self._sync_modifiers(0, widget)

    def _do_command(self, line):
        name = line.get("name")
        if not may_run(name):
            return _refused(name)
        FreeCADGui.runCommand(name)
        return None

    def _do_menu_shown(self, line):
        from freecad.fields.core.input import fld_menu_tree
        info = _menu_manager().open_menu_info()
        if info is None:
            div = _div("a Fields menu open", "no menu open")
            return _Wait(lambda: div)
        diff = fld_menu_tree.menu_tree_diff(line.get("tree") or [], info.get("tree") or [])
        if not diff:
            return None
        div = _div("the logged menu", diff[0], "\n".join(diff))
        return _Wait(lambda: div)

    def _do_menu_pick(self, line):
        path = list(line.get("path") or [])
        if line.get("click"):
            return _div("a pick from the menu", "a pick pie's click",
                        "replaying a pick pie's click is not supported", kind="unsupported")
        ok, reason = _menu_manager().pick_path(path)
        if ok:
            return None
        div = _div(" › ".join(path), reason, reason)
        if reason == "no menu open":
            return _Wait(lambda: div)
        return div

    def _next_step_kind(self):
        """The kind of the step line after the current one, or None at the end."""
        for line in self.lines[self.idx + 1:]:
            if line.get("kind") in STEP_KINDS:
                return line.get("kind")
        return None

    def _do_menu_closed(self, line):
        # The radial menu logs its close before the pick that closed it; the pick needs the
        # menu still open, and pick_path closes it.
        if self._next_step_kind() == "menu_pick":
            return None
        mm = _menu_manager()
        if mm.is_menu_active():
            mm.close_open_menu()
        return None

    def _do_tool_start(self, line):
        if self._passes_through(line.get("tool")):
            return None
        return self._tool_check(line.get("tool"), True)

    def _passes_through(self, name):
        """Whether tool `name` ends again before the next action: a tool that hands over at
        once (live: Edit Shape starts SdfEditTool, which ends 8 ms later and starts the
        creator). Nothing can be seen of it by the time the check runs."""
        for line in self.lines[self.idx + 1:]:
            kind = line.get("kind")
            if kind in ACTION_KINDS:
                return False
            if kind == "tool_end" and line.get("tool") == name:
                return True
        return False

    def _do_tool_end(self, line):
        return self._tool_check(line.get("tool"), False)

    def _tool_check(self, name, active):
        found = _active_tool_name()
        if (found == name) == active:
            return None
        expected = name if active else f"not {name}"
        div = _div(expected, found or "no tool")
        return _Wait(lambda: div)

    def _sel(self, line):
        kind = line.get("kind")
        if kind == "sel_clear":
            self._sel_model.clear()
        elif kind == "sel_add":
            self._sel_model.add((line.get("obj"), line.get("sub") or ""))
        else:
            self._sel_model.discard((line.get("obj"), line.get("sub") or ""))
        if _selection() == self._sel_model:
            return None
        want = set(self._sel_model)

        def fix():
            # Called in the same step as the comparison above that found a mismatch.
            found = _selection()
            FreeCADGui.Selection.clearSelection()
            for obj, sub in sorted(want):
                FreeCADGui.Selection.addSelection(self.doc_name, obj, sub)
            self.fixups.append({"seq": line.get("seq"), "kind": kind,
                                "detail": f"selection {sorted(found)} set to {sorted(want)}"})
            return None
        return _Wait(fix)

    def _do_panel_value(self, line):
        from freecad.fields.core.session import panel_capture
        w, reason = panel_capture.find_control(line.get("panel"), line.get("key"))
        if w is None:
            div = _div(f"{line.get('panel')} {line.get('key')}", reason, reason)
            return _Wait(lambda: div)
        if "expression" in line:
            w.expressionTyped.emit(str(line["expression"]))
        else:
            panel_capture.write_value(w, line.get("value"), line.get("text"))
        return None

    def _do_panel_click(self, line):
        from freecad.fields.core.session import panel_capture
        w, reason = panel_capture.find_control(line.get("panel"), line.get("key"))
        if w is None:
            div = _div(f"{line.get('panel')} {line.get('key')}", reason, reason)
            return _Wait(lambda: div)
        w.click()
        return None

    def _do_task_accept(self, line):
        return self._task_close(line, "accept")

    def _do_task_reject(self, line):
        return self._task_close(line, "reject")

    def _task_close(self, line, name):
        from freecad.fields import ui_helpers
        panel = ui_helpers._shown_panel
        if (panel is None or type(panel).__name__ != line.get("panel")
                or not ui_helpers._is_showing(panel)):
            return None          # already closed (a menu Accept did it): passes
        getattr(panel, name)()
        FreeCADGui.Control.closeDialog()
        if ui_helpers._shown_panel is panel:
            ui_helpers._shown_panel = None
        return None

    def _editor_for(self, target):
        from freecad.fields.core.session import graph_capture
        for w in _open_editors():
            if graph_capture.target_of(w) == target:
                return w
        return None

    def _do_graph_editor_open(self, line):
        target = self._map_target(line)
        if self._editor_for(target) is not None:
            return None
        if target.get("editor") == "field":
            doc = FreeCAD.getDocument(self.doc_name)
            obj = doc.getObject(target.get("obj")) if doc is not None else None
            if obj is None:
                return _div(f"object {target.get('obj')}", "no such object")
            from freecad.fields.core.gui.node_editor.field_graph_editor import (
                open_field_graph_editor)
            open_field_graph_editor(obj)
            return None
        # A noise editor opens from its panel's button, replayed as a panel_click.
        div = _div(f"{target.get('editor')} editor on {target.get('obj')}", "no editor open")
        return _Wait(lambda: div)

    def _do_graph_editor_close(self, line):
        editor = self._editor_for(self._map_target(line))
        if editor is not None:
            editor.close()
        return None

    def _do_graph_edit(self, line):
        from freecad.fields.core.session import graph_capture
        name, prop = line.get("file"), line.get("prop")
        path = os.path.join(self.folder, str(name))
        if (not _GRAPH_FILE.fullmatch(str(name)) or prop not in _GRAPH_PROPS
                or os.path.realpath(path) != os.path.join(os.path.realpath(self.folder),
                                                          "graphs", os.path.basename(path))):
            return _div("a graph saved in the recording", f"{name} for {prop}",
                        "replay reads only the recording's own graphs", kind="unsupported")
        with open(path, encoding="utf-8") as f:
            text = f.read()
        tx_name = self._tx_name or "Replay graph edit"
        ok, reason = graph_capture.apply_graph(self._map_target(line), prop,
                                               text, tx_name)
        return None if ok else _div(f"graph written to {line.get('obj')}", reason, reason)

    def _do_gizmo_start(self, line):
        state = _gizmo_state()
        found = state[0] if state else None
        if found == line.get("handle"):
            return None
        div = _div(f"handle {line.get('handle')}", f"handle {found}" if found else "no gizmo")
        return _Wait(lambda: div)

    def _do_gizmo_end(self, line):
        state = _gizmo_state()
        if state is None or state[0] != line.get("handle"):
            found = f"handle {state[0]}" if state else "no gizmo"
            div = _div(f"handle {line.get('handle')}", found)
            return _Wait(lambda: div)
        want = (line.get("entry") or {}).get("values")
        if want is None or _close_values(want, state[1]):
            return None
        div = _div(f"values {want}", f"values {state[1]}")
        return _Wait(lambda: div)

    # -- exit ---------------------------------------------------------------

    def _diverge(self, line, div):
        div = dict(div)
        self.divergence = {"seq": line.get("seq"), "kind": div.pop("kind", line.get("kind")),
                           "expected": div.get("expected"), "found": div.get("found"),
                           "detail": div.get("detail", "")}
        self._finish("divergence")

    def _error(self, exc):
        last = traceback.format_exception_only(type(exc), exc)[-1].strip()
        line = self._current()
        fld_logger.error(f"[Session] Replay stopped by an error at seq {line.get('seq')}: {last}")
        self.divergence = {"seq": line.get("seq"), "kind": line.get("kind"),
                           "expected": None, "found": None, "detail": last}
        self._finish("error")

    def stop(self):
        self._finish("stopped")

    def report(self):
        return {"format": 1, "recording": self.folder, "until_note": self.until_note,
                "result": self.result, "steps_done": self.steps_done,
                "steps_total": self.steps_total, "divergence": self.divergence,
                "fixups": list(self.fixups), "warnings": list(self.warnings),
                "errors_logged": list(self.errors_logged), "document": self.doc_name}

    def _finish(self, result):
        """The one exit: undo every install, restore prefs, write the report, call on_done."""
        global _runner
        if self.done:
            return
        self.done = True
        self.result = result
        app = QtWidgets.QApplication.instance()
        blocker, self._blocker = self._blocker, None
        if blocker is not None and app is not None:
            _teardown("input filter", app.removeEventFilter, blocker)
        _teardown("status label", self._remove_label)
        # A menu left open (a divergence at menu_shown) holds the mouse and stalls the MCP
        # bridge, so the script that asked for the replay could do nothing next.
        _teardown("open menu", _close_menu)
        _teardown("modifier keys", self._release_modifiers)
        observer, self._observer = self._observer, None
        if observer is not None:
            _teardown("document observer", FreeCAD.removeDocumentObserver, observer)
        listener, self._listener = self._listener, None
        if listener is not None:
            _teardown("log listener", fld_logger.remove_listener, listener)
        _teardown("preferences", self._restore_prefs)
        report = self.report()
        _teardown("report file", _write_report, self.folder, report)
        if _runner is self:
            _runner = None
        if self.on_done is not None:
            try:
                self.on_done(report)
            except Exception as e:
                fld_logger.error(f"[Session] replay on_done failed: {e}")


def _close_menu():
    mm = _menu_manager()
    if mm.is_menu_active():
        mm.close_open_menu()


def _tx_text(kind, name):
    return f"{kind} '{name}'" if kind == "tx_open" else str(kind)


def _close_values(want, found, rel=1e-6):
    """Whether two value lists agree within `rel` (relative; absolute near zero)."""
    if found is None or len(want) != len(found):
        return False
    return all(abs(float(a) - float(b)) <= rel * max(1.0, abs(float(a)), abs(float(b)))
               for a, b in zip(want, found))


def _teardown(what, fn, *args):
    """One exit step; a failure is logged and the rest still run."""
    try:
        fn(*args)
    except Exception as e:
        fld_logger.error(f"[Session] replay could not remove {what}: {e}")


def _write_report(folder, report):
    stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    with open(os.path.join(folder, f"replay_{stamp}.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1, default=repr)


# ── API ─────────────────────────────────────────────────────────────────────

def _refuse(reason):
    global _last_refusal
    _last_refusal = reason
    fld_logger.warn(f"[Session] Replay not started: {reason}")
    return False


def start(path, until_note=None, on_done=None):
    """Begin replaying the recording in folder `path`; returns at once.

    False (logged) when a replay or a recording is running, or the folder has no
    session.jsonl. `on_done(report)` is called once, at the end. A failure while setting up
    ends the replay with result "error" (on_done still runs) and returns True.
    """
    global _runner
    if _runner is not None:
        return _refuse("a replay is running")
    if recorder.is_recording():
        return _refuse("a recording is running")
    if not path or not os.path.isfile(os.path.join(path, "session.jsonl")):
        return _refuse(f"no session.jsonl in {path}")
    runner = Runner(path, until_note, on_done)
    _runner = runner
    try:
        runner.begin()
    except Exception as e:
        runner._error(e)
    return True


def is_running():
    return _runner is not None


def status():
    """The report so far (result "running"), or None when no replay runs."""
    return _runner.report() if _runner is not None else None


def stop():
    """Stop the running replay (result "stopped"); no-op when none runs."""
    if _runner is not None:
        _runner.stop()


def replay(path, until_note=None, timeout_s=600):
    """Replay and return the report, for scripts. Never shows a dialog.

    Spins a local QEventLoop until done or `timeout_s` (then stops: result "stopped"). A
    refused start returns a report with result "error" and the reason in divergence.detail.
    """
    box = {}
    loop = QtCore.QEventLoop()

    def done(report):
        box["report"] = report
        loop.quit()

    if not start(path, until_note, on_done=done):
        return {"format": 1, "recording": path, "until_note": until_note, "result": "error",
                "steps_done": 0, "steps_total": 0,
                "divergence": {"seq": None, "kind": None, "expected": None, "found": None,
                               "detail": _last_refusal},
                "fixups": [], "warnings": [], "errors_logged": [], "document": None}
    if "report" not in box:
        runner = _runner
        QtCore.QTimer.singleShot(int(timeout_s * 1000),
                                 lambda: runner.stop() if runner is _runner else None)
        loop.exec_()
    return box["report"]
