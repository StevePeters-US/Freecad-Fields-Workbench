# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""The note box: a small frameless box at the cursor, "What did you expect here?".

Enter saves, Shift+Enter is a new line, Esc (or closing the window) discards. Each callback
runs exactly once.
"""
from PySide import QtCore, QtGui, QtWidgets

from freecad.fields.core import fld_logger
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP

_W, _H = 340, 150      # px; the box is a fixed size so show_at can place it exactly

_PLACEHOLDER = QT_TRANSLATE_NOOP("NoteBox", "What did you expect here?")
_HINT = QT_TRANSLATE_NOOP("NoteBox", "Enter saves · Shift+Enter new line · Esc discards")


def fit_in_rect(x, y, w, h, rect):
    """Top-left (x, y) of a w x h box, moved so it lies inside rect = (rx, ry, rw, rh).
    A box larger than the rect keeps the rect's top-left."""
    rx, ry, rw, rh = rect
    return max(rx, min(x, rx + rw - w)), max(ry, min(y, ry + rh - h))


class _NoteEdit(QtWidgets.QPlainTextEdit):
    """The text area: Enter and Esc go to the box, Shift+Enter inserts a newline."""

    def __init__(self, box):
        super().__init__()
        self._box = box

    def keyPressEvent(self, event):
        key = event.key()
        if key in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
            if event.modifiers() & QtCore.Qt.ShiftModifier:
                self.insertPlainText("\n")
            else:
                self._box.save()
            return
        if key == QtCore.Qt.Key_Escape:
            self._box.discard()
            return
        super().keyPressEvent(event)


class NoteBox(QtWidgets.QWidget):
    """Args:
        n: The note's number, shown in the title.
        on_save: Called once with the text when Enter is pressed on non-blank text.
        on_discard: Called once when the box is discarded or closed any other way.
        parent: The main window, or None.
    """

    def __init__(self, n, on_save, on_discard, parent=None):
        # On top: a note taken in a node editor would otherwise sit behind that editor (the
        # box is the main window's) as soon as the editor is clicked.
        super().__init__(parent, QtCore.Qt.Tool | QtCore.Qt.FramelessWindowHint
                         | QtCore.Qt.WindowStaysOnTopHint)
        self._on_save = on_save
        self._on_discard = on_discard
        self._done = False
        self.setObjectName("FldNoteBox")
        self.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        self.setFixedSize(_W, _H)
        self.setStyleSheet("#FldNoteBox { border: 1px solid #dc2626; background: palette(window); }")

        title = QtWidgets.QLabel(QtWidgets.QApplication.translate("NoteBox", "Note") + f" {n}")
        title.setStyleSheet("font-weight: bold;")
        self._edit = _NoteEdit(self)
        self._edit.setPlaceholderText(QtWidgets.QApplication.translate("NoteBox", _PLACEHOLDER))
        hint = QtWidgets.QLabel(QtWidgets.QApplication.translate("NoteBox", _HINT))
        hint.setStyleSheet("color: gray;")
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(title)
        layout.addWidget(self._edit)
        layout.addWidget(hint)

    def show_at(self, global_pos):
        """Place the box's top-left at the cursor, moved so it stays on the cursor's
        screen, then show it with the text focused."""
        x, y = global_pos.x(), global_pos.y()
        screen = (QtGui.QGuiApplication.screenAt(global_pos)
                  or QtGui.QGuiApplication.primaryScreen())
        if screen is not None:
            g = screen.availableGeometry()
            x, y = fit_in_rect(x, y, _W, _H, (g.x(), g.y(), g.width(), g.height()))
        self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()
        self._edit.setFocus()

    def save(self):
        """Enter: save non-blank text and close; blank text does nothing."""
        text = self._edit.toPlainText()
        if self._done or not text.strip():
            return
        self._done = True
        self.close()
        self._on_save(text)

    def discard(self):
        """Esc: discard and close."""
        self._discard()
        self.close()

    def _discard(self):
        if self._done:
            return
        self._done = True
        self._on_discard()

    def closeEvent(self, event):
        # Closed any other way (window manager, owner): counts as a discard.
        try:
            self._discard()
        except Exception as e:
            fld_logger.error(f"[Session] note discard failed: {e}")
        super().closeEvent(event)
