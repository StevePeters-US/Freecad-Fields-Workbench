# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Panel value capture: each user edit of a keyed panel control is one recorded line.

An application event filter, installed only while recording (`install` / `remove`, called by the
recorder's start and close), hooks a keyed control (`ui_helpers.param_key`) on its `QEvent.Polish`,
which Qt sends when a widget is first shown. That catches panels shown later and rows rebuilt
later. `install` also hooks the controls of the panel already on screen. A control is hooked once
(property `fld_rec_hooked`); the handlers return when the recorder is off, so stopping needs no
disconnects.

Lines: `panel_value` (panel, key, value; a combo adds `text`; an expression has `expression` in
place of `value`) and `panel_click` (panel, key). Replay finds the control by panel class name and
key and sets its value.

User edits only: code that sets a value also fires the signal (a gizmo drag writes the new size
into the spinbox), and the drag is recorded by the gizmo. `_user_made` tells the two apart.
"""
from PySide import QtCore, QtGui, QtWidgets

from freecad.fields import ui_helpers
from freecad.fields.core import fld_logger
from freecad.fields.core.session import recorder

HOOKED = "fld_rec_hooked"
_POLISH = getattr(QtCore.QEvent, "Polish", 75)   # the mock QEvent has no Polish
_filter = None         # the installed filter, or None


# -- Qt lookups (small, so a test can replace them) ----------------------------------

def _mouse_down():
    """Whether any mouse button is held."""
    return QtWidgets.QApplication.mouseButtons() != QtCore.Qt.NoButton


def _widget_at_cursor():
    """The widget under the mouse pointer, or None."""
    return QtWidgets.QApplication.widgetAt(QtGui.QCursor.pos())


def _focus_widget():
    """The widget with keyboard focus, or None."""
    return QtWidgets.QApplication.focusWidget()


def _is_inside(inner, outer):
    """True if `inner` is `outer` or a descendant of it (the parent chain)."""
    while inner is not None:
        if inner is outer:
            return True
        inner = inner.parent()
    return False


def _user_made(w):
    """True when the change in `w` comes from the user and not from code.

    With a mouse button down the user is on whatever is under the pointer, so only a pointer
    over `w` counts. A gizmo drag has the button down over the 3D view, so it is never recorded,
    even when keyboard focus was left in a spinbox (the focus test would say yes). With no button
    down, keyboard and wheel edits go to the focus widget.
    """
    if _mouse_down():
        return _is_inside(_widget_at_cursor(), w)
    return _is_inside(_focus_widget(), w)


# -- Reading ---------------------------------------------------------------------------

def _panel_name(w):
    """Class name of the shown Fields panel when its form holds `w`, else None."""
    panel = ui_helpers._shown_panel
    form = getattr(panel, "form", None)
    if form is None:
        return None
    forms = form if isinstance(form, (list, tuple)) else [form]
    if any(f is not None and _is_inside(w, f) for f in forms):
        return type(panel).__name__
    return None


def read_value(w):
    """The control's value: float or int, bool, [x, y, z], or text. (A combo's is its index.)"""
    from freecad.fields.core.input.fld_gui_utils import CompactVector3Widget
    if isinstance(w, CompactVector3Widget):
        return [float(v) for v in w.values()]
    if isinstance(w, QtWidgets.QAbstractButton):
        return bool(w.isChecked())
    if isinstance(w, QtWidgets.QComboBox):
        return int(w.currentIndex())
    if isinstance(w, QtWidgets.QLineEdit):
        return str(w.text())
    if isinstance(w, (QtWidgets.QPlainTextEdit, QtWidgets.QTextEdit)):
        return str(w.toPlainText())
    return w.value()


def find_control(panel_name, key):
    """The keyed control of the shown panel, for replay: (widget | None, reason).

    Reasons: "" (found), "no panel", "panel is <Name>" (another panel is shown), "no control <key>".
    """
    panel = ui_helpers._shown_panel
    if panel is None or getattr(panel, "form", None) is None:
        return None, "no panel"
    name = type(panel).__name__
    if name != panel_name:
        return None, f"panel is {name}"
    for w in ui_helpers._walk_controls(panel.form):
        if ui_helpers.param_key(w) == key:
            return w, ""
    return None, f"no control {key}"


def write_value(w, value, text=None):
    """Set a control as a user edit would, so the panel reacts: the inverse of `read_value`.

    A combo is set by `text` when given and found, else by index, then `activated` is emitted;
    a check button `setChecked` then `clicked`; a line edit `setText` then `editingFinished`;
    a vector `setValues` then `valuesChanged`; a spin or slider `setValue`. Raises ValueError
    for a type it doesn't know.
    """
    from freecad.fields.core.input.fld_gui_utils import CompactVector3Widget
    if isinstance(w, CompactVector3Widget):
        x, y, z = (float(v) for v in value)
        w.setValues(x, y, z)
        w.valuesChanged.emit(x, y, z)
    elif isinstance(w, QtWidgets.QAbstractButton):
        w.setChecked(bool(value))
        w.clicked.emit(bool(value))
    elif isinstance(w, QtWidgets.QComboBox):
        index = w.findText(text) if text is not None else -1
        if index < 0:
            index = int(value)
        w.setCurrentIndex(index)
        w.activated.emit(index)
    elif isinstance(w, QtWidgets.QLineEdit):
        w.setText(str(value))
        w.editingFinished.emit()
    elif isinstance(w, (QtWidgets.QPlainTextEdit, QtWidgets.QTextEdit)):
        w.setPlainText(str(value))
    elif hasattr(w, "setValue"):
        w.setValue(value)
    else:
        raise ValueError(f"write_value: no setter for {type(w).__name__}")


def _is_check(w):
    """Check and radio buttons (and checkable tool buttons) carry a value; the rest click."""
    return isinstance(w, QtWidgets.QCheckBox) or w.isCheckable() is True


# -- Recording -------------------------------------------------------------------------

def _record_value(w, **extra):
    if not recorder.ACTIVE:
        return
    fields = {"panel": _panel_name(w), "key": ui_helpers.param_key(w)}
    if "expression" not in extra:
        fields["value"] = read_value(w)
    if isinstance(w, QtWidgets.QComboBox):
        fields["text"] = str(w.currentText())
    fields.update(extra)
    recorder.record("panel_value", **fields)


def _record_click(w):
    if recorder.ACTIVE:
        recorder.record("panel_click", panel=_panel_name(w), key=ui_helpers.param_key(w))


def _safe(fn):
    """Wrap a signal handler: a failure is logged and never reaches the panel."""
    def run(*args):
        try:
            fn(*args)
        except Exception as e:
            fld_logger.error(f"[Session] panel edit not recorded: {e}")
    return run


def _on_user_value(w):
    if recorder.ACTIVE and _user_made(w):
        _record_value(w)


def _on_expression(w, text):
    if recorder.ACTIVE:
        _record_value(w, expression=str(text))


def _on_clicked(w, *_):
    if not recorder.ACTIVE:
        return
    if _is_check(w):
        _record_value(w)
    else:
        _record_click(w)


def _on_activated(w, *_):
    if recorder.ACTIVE:
        _record_value(w)


def _on_text_edited(w, *_):
    w.setProperty("fld_rec_dirty", True)


def _on_editing_finished(w):
    """A line edit is recorded when finished, not per keystroke. `textEdited` (user typing only)
    marks it dirty, so a focus-out that has moved the focus on is still the user's edit."""
    if not recorder.ACTIVE:
        return
    dirty = bool(w.property("fld_rec_dirty"))
    w.setProperty("fld_rec_dirty", False)
    text = str(w.text())
    if text == w.property("fld_rec_last"):
        return
    if dirty or _user_made(w):
        w.setProperty("fld_rec_last", text)
        _record_value(w)


def _connect(w, signal, fn):
    getattr(w, signal).connect(_safe(lambda *a: fn(w, *a)))


def hook(w):
    """Connect `w`'s edit signals once. Only a keyed control is hooked."""
    from freecad.fields.core.input.fld_gui_utils import CompactVector3Widget
    if ui_helpers.param_key(w) is None or w.property(HOOKED):
        return
    w.setProperty(HOOKED, True)
    if isinstance(w, QtWidgets.QAbstractButton):
        _connect(w, "clicked", _on_clicked)
    elif isinstance(w, QtWidgets.QComboBox):
        _connect(w, "activated", _on_activated)
    elif isinstance(w, QtWidgets.QLineEdit):
        w.setProperty("fld_rec_last", str(w.text()))
        _connect(w, "textEdited", _on_text_edited)
        _connect(w, "editingFinished", _on_editing_finished)
    elif isinstance(w, (QtWidgets.QPlainTextEdit, QtWidgets.QTextEdit)):
        _connect(w, "textChanged", lambda w_, *a: _on_user_value(w_))
    elif isinstance(w, CompactVector3Widget):
        _connect(w, "valuesChanged", lambda w_, *a: _on_user_value(w_))
    else:
        _connect(w, "valueChanged", lambda w_, *a: _on_user_value(w_))
    if hasattr(type(w), "expressionTyped"):
        _connect(w, "expressionTyped", _on_expression)


def hook_shown_panel():
    """Hook the keyed controls of the panel already on screen."""
    panel = ui_helpers._shown_panel
    if panel is None or not ui_helpers._is_showing(panel):
        return
    for w in ui_helpers._walk_controls(panel.form):
        hook(w)


class PanelCaptureFilter(QtCore.QObject):
    """Application event filter: hooks a keyed control when it is polished. Never consumes."""

    def eventFilter(self, obj, event):
        try:
            if event.type() == _POLISH and isinstance(obj, ui_helpers._control_classes()):
                hook(obj)
        except Exception as e:
            fld_logger.error(f"[Session] panel control not hooked: {e}")
        return False


def install():
    """Install the filter on the application (once) and hook the open panel."""
    global _filter
    app = QtWidgets.QApplication.instance()
    if app is None or _filter is not None:
        return
    _filter = PanelCaptureFilter()
    app.installEventFilter(_filter)
    hook_shown_panel()


def remove():
    """Remove the filter, if installed."""
    global _filter
    flt, _filter = _filter, None
    app = QtWidgets.QApplication.instance()
    if flt is not None and app is not None:
        app.removeEventFilter(flt)
