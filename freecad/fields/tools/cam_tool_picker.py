# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
tools/cam_tool_picker.py

Dialog that picks a tool for the CNC panel from FreeCAD's CAM tool library, in FreeCAD's own
library browser.
"""
from PySide import QtWidgets

from freecad.fields.core import fld_logger
from freecad.fields.core.cam.tool_library import tool_spec_from_toolbit
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip, set_param_key

_CTX = "CamToolPickerDialog"


def _tr(text):
    return QtWidgets.QApplication.translate(_CTX, text)


def _make_browser(parent):
    """FreeCAD's tool browser with every library in it."""
    from Path.Tool.camassets import cam_assets, ensure_assets_initialized
    from Path.Tool.library.ui.browser import LibraryBrowserWithCombo
    ensure_assets_initialized(cam_assets)
    return LibraryBrowserWithCombo(asset_manager=cam_assets, show_all_tools=True, parent=parent)


class CamToolPickerDialog(QtWidgets.QDialog):
    """Pick one tool whose shape is among `shapes`; `spec` holds it after an accepted `exec_()`."""

    def __init__(self, shapes, parent=None, browser=None):
        super().__init__(parent)
        self.spec = None
        self._shapes = tuple(shapes)
        self.setWindowTitle(_tr(QT_TRANSLATE_NOOP(_CTX, "Pick a CNC Tool")))
        self.resize(560, 640)
        layout = QtWidgets.QVBoxLayout(self)
        self.browser = browser if browser is not None else _make_browser(self)
        self.browser.setSingleSelection(True)
        layout.addWidget(self.browser, 1)
        self.reason = QtWidgets.QLabel("")
        self.reason.setWordWrap(True)
        layout.addWidget(self.reason)

        row = QtWidgets.QHBoxLayout()
        self.editor_btn = QtWidgets.QPushButton(_tr(QT_TRANSLATE_NOOP(_CTX, "Open Library Editor…")))
        self.editor_btn.setToolTip(rich_tooltip(_CTX, QT_TRANSLATE_NOOP(
            _CTX, "Opens FreeCAD's CAM library editor, to add or change tools.")))
        set_param_key(self.editor_btn, "open_library_editor")
        self.editor_btn.clicked.connect(self._open_editor)
        self.select_btn = QtWidgets.QPushButton(_tr(QT_TRANSLATE_NOOP(_CTX, "Select Tool")))
        self.select_btn.setToolTip(rich_tooltip(_CTX, QT_TRANSLATE_NOOP(
            _CTX, "Uses the tool selected in the list.")))
        set_param_key(self.select_btn, "select_tool")
        self.select_btn.setEnabled(False)
        self.select_btn.clicked.connect(self._on_select)
        cancel = QtWidgets.QPushButton(_tr(QT_TRANSLATE_NOOP(_CTX, "Cancel")))
        cancel.setToolTip(rich_tooltip(_CTX, QT_TRANSLATE_NOOP(_CTX, "Keeps the current tool.")))
        set_param_key(cancel, "cancel_tool")
        cancel.clicked.connect(self.reject)
        row.addWidget(self.editor_btn)
        row.addStretch()
        row.addWidget(cancel)
        row.addWidget(self.select_btn)
        layout.addLayout(row)

        self.browser.toolSelected.connect(lambda *_: self._sync())
        self.browser.itemDoubleClicked.connect(lambda *_: self._on_select())
        self._show_shape(self._shapes[0])
        self._sync()

    def _show_shape(self, shape):
        """Filter the list to `shape` when the library has any; the user can widen it."""
        combo = getattr(self.browser, "_tool_type_combo", None)
        if combo is None:
            return
        for i in range(combo.count()):
            if str(combo.itemData(i) or "").lower() == shape.lower():
                combo.setCurrentIndex(i)
                return

    def _picked(self):
        """(ToolSpec, "") of the selected tool, else (None, why it can't be used)."""
        bits = self.browser.get_selected_bits()
        if not bits:
            return None, ""
        try:
            spec = tool_spec_from_toolbit(
                bits[0], tool_number=self.browser.get_tool_no_from_current_library(bits[0]))
        except ValueError as e:
            fld_logger.debug(f"[CAM] tool picker: {e}")
            spec = None
        if spec is None or spec.shape_type.lower() not in {s.lower() for s in self._shapes}:
            return None, _tr(QT_TRANSLATE_NOOP(
                _CTX, "This operation needs one of these tools: {shapes}.")).format(
                    shapes=", ".join(self._shapes))
        return spec, ""

    def _sync(self):
        spec, why = self._picked()
        self.select_btn.setEnabled(spec is not None)
        self.reason.setText(why)

    def _on_select(self):
        spec, why = self._picked()
        self.reason.setText(why)
        if spec is None:
            return
        self.spec = spec
        self.accept()

    def _open_editor(self):
        try:
            from Path.Tool.library.ui.editor import LibraryEditor
            LibraryEditor().open()
        except Exception as e:
            fld_logger.exception(f"[CAM] the library editor did not open: {e}")
        self.browser.refresh()
        self._sync()


def pick_tool(shapes, parent=None):
    """Show the dialog; the chosen ToolSpec, or None when cancelled or without FreeCAD's CAM."""
    try:
        dialog = CamToolPickerDialog(shapes, parent)
    except ImportError as e:
        fld_logger.error(f"CNC tool library: FreeCAD's CAM workbench is not available: {e}")
        return None
    return dialog.spec if dialog.exec_() == QtWidgets.QDialog.Accepted else None
