# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Shared Qt helpers for Fields task panels and commands (qt_ui_conventions, tooltips)."""

import os
import re

import FreeCADGui
from PySide import QtCore, QtGui, QtWidgets

from freecad.fields.core import fld_logger

MARGINS_NONE = (0, 0, 0, 0)
TOOLTIP_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "Resources", "tooltips")
_SVG_WIDTH = re.compile(r'<svg\b[^>]*?\swidth="(\d+)"')


def QT_TRANSLATE_NOOP(context, text):
    """Mark text for the .ts extractor and return it unchanged.

    A marker, not a translator: rich_tooltip (and Qt's display path) translates later.
    """
    return text


def rich_tooltip(context, text, image=None):
    """Translate a tooltip source string and return it as rich text.

    Args:
        context: translation context, the same one given to QT_TRANSLATE_NOOP.
        text: the QT_TRANSLATE_NOOP-marked source. Each "\n" starts a new line.
        image: optional diagram file name in Resources/tooltips/.

    Returns:
        HTML with one <p> per line and the diagram last. Qt word-wraps it. With a
        diagram, the tooltip is exactly the diagram's width and the text wraps to it.
    """
    translated = QtWidgets.QApplication.translate(context, text)
    parts = ["<p style='margin:0 0 4px 0'>%s</p>" % line for line in translated.split("\n") if line]
    if not image:
        return "".join(parts)
    path = os.path.normpath(os.path.join(TOOLTIP_DIR, image))
    if not os.path.isfile(path):
        # Qt draws a broken-image box for a missing file and says nothing.
        fld_logger.warn(f"[ui_helpers] Tooltip image missing: {path}")
        return "".join(parts)
    parts.append("<p style='margin:4px 0 0 0'><img src='%s'></p>" % path.replace("\\", "/"))
    with open(path, encoding="utf-8") as f:
        match = _SVG_WIDTH.search(f.read())
    if match is None:
        fld_logger.warn(f"[ui_helpers] Tooltip image has no width attribute: {path}")
        return "".join(parts)
    return "<table width='%s' cellspacing='0' cellpadding='0'><tr><td>%s</td></tr></table>" % (
        match.group(1), "".join(parts))


def show_reason(text, ms=5000):
    """Tell the user why something did not run: in the status bar, and at the
    cursor, because a running tool rewrites the status bar as soon as the mouse moves.

    Logs `[Reason] text` at debug (category "input") once per call. Never raises: every
    failure is logged at debug.
    """
    fld_logger.debug(f"[Reason] {text}", category="input")
    try:
        mw = FreeCADGui.getMainWindow()
        if mw is None:
            return
        mw.statusBar().showMessage(text, ms)
        QtWidgets.QToolTip.showText(QtGui.QCursor.pos(), text, mw)
    except Exception as e:
        fld_logger.debug(f"[Reason] not shown: {e}", category="input")


def run_entry(action, label):
    """Run a chosen menu entry's `action`. One that raises is logged with its traceback,
    and the user is told which entry failed (context_menu rule 5). Never raises."""
    try:
        action()
    except Exception:
        fld_logger.exception(f"Menu action {label!r} failed")
        show_reason(QtWidgets.QApplication.translate(
            "Fields", "{label} failed; see the Report view.").format(label=label))


FLD_KEY = "fld_key"


def set_param_key(widget, key):
    """Name a panel control with `key` (the `fld_key` Qt property) and return it.

    Also sets the Qt object name `fld_<key>` and the accessible name `key`, so a script or
    an accessibility client can find the control by the same key."""
    widget.setProperty(FLD_KEY, key)
    if key:
        widget.setObjectName(f"fld_{key}")
        widget.setAccessibleName(key)
    return widget


def param_key(widget):
    """The key `set_param_key` gave `widget`, or None."""
    key = widget.property(FLD_KEY)
    return key if key else None


def _control_classes():
    """Every class that counts as one panel control. The composites are imported lazily,
    because fld_gui_utils imports this module."""
    from freecad.fields.core.input.fld_gui_utils import (
        CompactVector3Widget, DynamicLimitIntSlider, DynamicLimitSlider)
    return _BASIC_CONTROLS + (
        DynamicLimitSlider, DynamicLimitIntSlider, CompactVector3Widget, LinkedSliderSpinBox)


_BASIC_CONTROLS = (
    QtWidgets.QAbstractSpinBox, QtWidgets.QAbstractButton, QtWidgets.QComboBox,
    QtWidgets.QLineEdit, QtWidgets.QAbstractSlider, QtWidgets.QPlainTextEdit,
    QtWidgets.QTextEdit,
)


def _walk_controls(root):
    """Yield every control under `root` (a widget, or a list/tuple of them), outermost
    only: a control nested inside another control is skipped."""
    roots = root if isinstance(root, (list, tuple)) else [root]
    classes = _control_classes()
    stack = [w for w in reversed(roots) if w is not None]
    while stack:
        widget = stack.pop()
        if isinstance(widget, classes):
            yield widget
            continue
        if isinstance(widget, QtWidgets.QAbstractScrollArea):
            # Only the viewport holds content (cell widgets, a scroll area's widget); the
            # scroll bars, headers and a table's corner button are Qt's own.
            stack.append(widget.viewport())
            continue
        stack.extend(reversed(widget.children()))


def unkeyed_controls(root):
    """The controls under `root` with no key. Hidden widgets count."""
    return [w for w in _walk_controls(root) if param_key(w) is None]


def duplicate_keys(root):
    """`{key: count}` for each key used by more than one control under `root`."""
    counts = {}
    for widget in _walk_controls(root):
        key = param_key(widget)
        if key is not None:
            counts[key] = counts.get(key, 0) + 1
    return {k: n for k, n in counts.items() if n > 1}


def find_control(root, key):
    """The control under `root` keyed `key`, or None."""
    for widget in _walk_controls(root):
        if param_key(widget) == key:
            return widget
    return None


def make_double_spinbox(value, minimum, maximum, step=None, decimals=None, suffix="", tooltip=None,
                        expressions=False, *, key=None):
    """A configured QDoubleSpinBox (qt_ui_conventions).

    Decimals are set before the range, and the range before the value, so neither the
    range nor the value is rounded or clamped by Qt's defaults (2 decimals, 0-99.99).
    `expressions=True` builds an ExpressionDoubleSpinBox (`=<expression>` text) instead.
    """
    if expressions:
        # Local import: fld_gui_utils imports this module at load time.
        from freecad.fields.core.input.fld_gui_utils import ExpressionDoubleSpinBox
        spin = ExpressionDoubleSpinBox()
    else:
        spin = QtWidgets.QDoubleSpinBox()
    if decimals is not None:
        spin.setDecimals(decimals)
    spin.setRange(minimum, maximum)
    if step is not None:
        spin.setSingleStep(step)
    if suffix:
        spin.setSuffix(suffix)
    spin.setValue(value)
    if tooltip:
        spin.setToolTip(tooltip)
    if key is not None:
        set_param_key(spin, key)
    return spin


def make_int_spinbox(value, minimum, maximum, step=None, tooltip=None, suffix="",
                     expressions=False, *, key=None):
    """A configured QSpinBox (qt_ui_conventions).

    The range is set before the value, so the value is not clamped by Qt's defaults (0-99).
    `expressions=True` builds an ExpressionSpinBox (`=<expression>` text) instead.
    """
    if expressions:
        from freecad.fields.core.input.fld_gui_utils import ExpressionSpinBox
        spin = ExpressionSpinBox()
    else:
        spin = QtWidgets.QSpinBox()
    spin.setRange(minimum, maximum)
    if step is not None:
        spin.setSingleStep(step)
    if suffix:
        spin.setSuffix(suffix)
    spin.setValue(value)
    if tooltip:
        spin.setToolTip(tooltip)
    if key is not None:
        set_param_key(spin, key)
    return spin


def make_checkbox(text, checked=False, tooltip=None, *, key=None):
    """A configured QCheckBox (qt_ui_conventions)."""
    box = QtWidgets.QCheckBox(text)
    box.setChecked(bool(checked))
    if tooltip:
        box.setToolTip(tooltip)
    if key is not None:
        set_param_key(box, key)
    return box


def show_info_dialog(parent, title, html):
    """The one way to show an information QMessageBox (qt_ui_conventions)."""
    box = QtWidgets.QMessageBox(parent)
    box.setIcon(QtWidgets.QMessageBox.Information)
    box.setWindowTitle(title)
    box.setTextFormat(QtCore.Qt.RichText)
    box.setText(html)
    box.exec_()


def show_warning_dialog(parent, title, text, informative_text=None):
    """The one way to show a warning QMessageBox (qt_ui_conventions)."""
    box = QtWidgets.QMessageBox(parent)
    box.setIcon(QtWidgets.QMessageBox.Warning)
    box.setWindowTitle(title)
    box.setText(text)
    if informative_text:
        box.setInformativeText(informative_text)
    box.exec_()


def show_question_dialog(parent, title, text):
    """The one way to ask a Yes/No question (qt_ui_conventions). True only for Yes; No is
    the default button."""
    box = QtWidgets.QMessageBox(parent)
    box.setIcon(QtWidgets.QMessageBox.Question)
    box.setWindowTitle(title)
    box.setText(text)
    box.setStandardButtons(QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No)
    box.setDefaultButton(QtWidgets.QMessageBox.No)
    return box.exec_() == QtWidgets.QMessageBox.Yes


class LinkedSliderSpinBox(QtWidgets.QWidget):
    """A horizontal slider and a double spinbox kept equal (qt_ui_conventions).

    The slider maps the range onto 0..1000 steps. A change emits `valueChanged(float)`
    once: the side that did not change is updated with its signals blocked.
    """

    valueChanged = QtCore.Signal(float)

    _STEPS = 1000

    def __init__(self, value, minimum, maximum, tooltip=None, parent=None, *, key=None):
        super().__init__(parent)
        if key is not None:
            set_param_key(self, key)
        self._minimum = float(minimum)
        self._maximum = float(maximum)
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(*MARGINS_NONE)
        self._slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self._slider.setRange(0, self._STEPS)
        self._spin = make_double_spinbox(value, minimum, maximum, tooltip=tooltip)
        self._slider.setValue(self._to_step(value))
        if tooltip:
            self._slider.setToolTip(tooltip)
        layout.addWidget(self._slider, 1)
        layout.addWidget(self._spin)
        self._slider.valueChanged.connect(self._on_slider_moved)
        self._spin.valueChanged.connect(self._on_spin_changed)

    def _to_step(self, value):
        span = self._maximum - self._minimum
        if span <= 0:
            return 0
        fraction = min(max((float(value) - self._minimum) / span, 0.0), 1.0)
        return int(round(fraction * self._STEPS))

    def _from_step(self, step):
        return self._minimum + (self._maximum - self._minimum) * step / self._STEPS

    def _on_slider_moved(self, step):
        self._spin.blockSignals(True)
        self._spin.setValue(self._from_step(step))
        self._spin.blockSignals(False)
        self.valueChanged.emit(self._spin.value())

    def _on_spin_changed(self, value):
        self._slider.blockSignals(True)
        self._slider.setValue(self._to_step(value))
        self._slider.blockSignals(False)
        self.valueChanged.emit(float(value))

    def value(self):
        return self._spin.value()

    def setValue(self, value):
        self._spin.setValue(value)


def set_status_tips(command_ids):
    """Give each command with a rich ToolTip a plain status-bar tip: its first line.

    FreeCAD copies ToolTip into the status bar and shows HTML there as raw tags, and it
    ignores a Python command's StatusTip key. Call from Workbench.Activated(), after the
    toolbars exist.
    """
    for cmd_id in command_ids:
        command = FreeCADGui.Command.get(cmd_id)
        tip = command.getInfo()["toolTip"]
        if not tip.startswith(("<p", "<table")):
            continue
        document = QtGui.QTextDocument()
        document.setHtml(tip)
        # A table starts the plain text with an empty line.
        first_line = next(line for line in document.toPlainText().split("\n") if line.strip())
        for action in command.getAction():
            action.setStatusTip(first_line)


#: The Fields panel FreeCAD is showing, set by show_task_panel. Read only while
#: FreeCAD reports an active dialog, so a panel that closed itself leaves no trap.
_shown_panel = None


def _is_showing(panel):
    """True if FreeCAD's active task dialog holds `panel.form` (its content widgets
    are containers, so the form is a descendant, not one of them)."""
    form = getattr(panel, "form", None)
    if form is None:
        return False
    try:
        content = FreeCADGui.Control.activeTaskDialog().getDialogContent() or []
    except Exception:
        return False
    forms = form if isinstance(form, (list, tuple)) else [form]
    return any(w is not None and any(w.isAncestorOf(f) for f in forms if f is not None) for w in content)


def finish_open_panel():
    """Accept and close the Fields task panel still open, if any. Returns True if none is left.

    False means a dialog that is not ours is open. Callers that open a document
    transaction for their own panel call this first: the old panel's OK commits
    whatever transaction is open at that moment.
    """
    global _shown_panel
    if FreeCADGui.Control.activeDialog():
        if _shown_panel is None or not _is_showing(_shown_panel):
            _shown_panel = None
            fld_logger.info("Finish the open task dialog first.")
            return False
        try:
            _shown_panel.accept()
        except Exception:
            fld_logger.exception("show_task_panel: accepting the open panel failed")
        FreeCADGui.Control.closeDialog()
        _shown_panel = None
    return True


def show_task_panel(panel, gui_doc):
    """Show `panel` as the task dialog. Returns True if it is showing.

    FreeCAD shows one task dialog at a time; `showDialog` raises "Active task
    dialog found" otherwise. A Fields panel still open from earlier (a Boolean's,
    which no tool switch closes) is accepted -- its OK, never its Cancel: a fresh
    Boolean's reject deletes it -- and closed. A dialog that doesn't hold the panel
    this helper last showed, a foreign one or after that panel closed itself, is
    left alone, and False is returned so the caller can stand down.
    """
    global _shown_panel
    if not finish_open_panel():
        return False
    _record_accept_reject(panel)
    _watch_panel_close(panel)
    FreeCADGui.Control.showDialog(panel, gui_doc)
    _shown_panel = panel
    return True


def _watch_panel_close(panel):
    """Cancel the panel's tool if the panel widget is destroyed directly (e.g. via
    Gui.Control.closeDialog()) without accept()/reject(), avoiding an orphaned tool
    and selection gate."""
    if panel is None or getattr(panel, "_fld_close_watched", False):
        return
    form = getattr(panel, "form", None)
    widget = form[0] if isinstance(form, (list, tuple)) and form else form
    destroyed = getattr(widget, "destroyed", None)
    if destroyed is None or not hasattr(destroyed, "connect"):
        return
    panel._fld_close_watched = True

    def _orphaned(tool):
        from freecad.fields.core.input.fld_tool_manager import FldToolManager
        return (tool is not None and not getattr(tool, "_terminated", False)
                and FldToolManager.get_instance().get_active_tool() is tool)

    def _cancel(tool):
        if not _orphaned(tool):
            return               # its closing document has ended it meanwhile
        try:
            if hasattr(tool, "cancel"):
                tool.cancel()
            elif hasattr(tool, "terminate"):
                tool.terminate()
        except Exception as e:
            fld_logger.debug(f"show_task_panel: close cleanup failed: {e}")

    def _on_destroyed(_obj=None, _panel=panel):
        tool = getattr(_panel, "tool", None)
        if not _orphaned(tool):
            return
        tool._dialog_open = False
        # On the next turn: a closing document destroys its panel before any document
        # observer runs, and a cancel here would undo and recompute in it.
        from PySide import QtCore
        QtCore.QTimer.singleShot(0, lambda: _cancel(tool))

    try:
        destroyed.connect(_on_destroyed)
    except Exception as e:
        fld_logger.debug(f"show_task_panel: could not connect destroyed signal: {e}")


def _record_accept_reject(panel):
    """Wrap `panel.accept` / `panel.reject` (once per panel object) so that, while a session
    recording runs, each call first records `task_accept` / `task_reject` with the class name.
    The originals' return values pass through; the wrapper never lets recording break a call."""
    if panel is None or getattr(panel, "_fld_rec_wrapped", False):
        return
    panel._fld_rec_wrapped = True
    for method, kind in (("accept", "task_accept"), ("reject", "task_reject")):
        original = getattr(panel, method, None)
        if original is None:
            continue

        def wrapped(*args, _orig=original, _kind=kind, **kwargs):
            try:
                from freecad.fields.core.session import recorder
                if recorder.ACTIVE:
                    recorder.record(_kind, panel=type(panel).__name__)
            except Exception as e:
                fld_logger.error(f"[Session] {_kind} not recorded: {e}")
            return _orig(*args, **kwargs)
        setattr(panel, method, wrapped)


def __getattr__(name):
    """Serve CollapsibleSection from fld_gui_utils, which imports this module at its top.

    A plain import here would be circular: whichever module loads first would find the
    other half-initialised. The lookup is deferred until the name is used.
    """
    if name == "CollapsibleSection":
        from freecad.fields.core.input.fld_gui_utils import CollapsibleSection
        return CollapsibleSection
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


