# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Edits one material's name, base colour, metallic and roughness, with a preview.

A modal dialog that writes nothing itself: the caller reads `values()` after `exec_()`
returns `Accepted`. The preview is the caller's `picture`, or shades by the 3D view's own
formula (`studio_light`).
"""
from PySide import QtCore, QtGui, QtWidgets

from freecad.fields.core.render import studio_light
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, make_double_spinbox, rich_tooltip

translate = QtWidgets.QApplication.translate

PREVIEW = 192


def _unit_row(value, name, tooltip):
    """(widget, spinbox): a 0..1 value as a slider beside a spinbox, kept in sync both ways.
    Callers connect to the spinbox's `valueChanged`."""
    slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
    slider.setRange(0, 100)
    spin = make_double_spinbox(value, 0.0, 1.0, step=0.01, decimals=2, tooltip=tooltip)
    spin.setObjectName(name)
    slider.setValue(round(value * 100))
    slider.setToolTip(tooltip)

    def from_spin(v):
        slider.blockSignals(True)
        slider.setValue(round(v * 100))
        slider.blockSignals(False)

    slider.valueChanged.connect(lambda v: spin.setValue(v / 100.0))   # fires spin.valueChanged
    spin.valueChanged.connect(from_spin)
    box = QtWidgets.QWidget()
    row = QtWidgets.QHBoxLayout(box)
    row.setContentsMargins(0, 0, 0, 0)
    row.addWidget(slider, 1)
    row.addWidget(spin)
    return box, spin


class MaterialEditor(QtWidgets.QDialog):
    def __init__(self, name, start, color, metallic, roughness, wired=frozenset(), parent=None,
                 picture=None):
        """`start` is the `studio_light.Material` the preview shows for what is not edited here:
        its light, and the look of each input in `wired` ("Color", "Metallic", "Roughness"),
        which the material's node graph sets and whose row is greyed out. `color` is sRGB, 0-1.
        `picture(color, metallic, roughness, size)` paints the preview (uint8 RGBA), with None for
        each wired input; where it is missing or gives None, a plain ball is shown."""
        super().__init__(parent)
        self.setWindowTitle(translate("MaterialEditor", "Material"))
        self.setObjectName("materialEditor")
        self._start = start
        self._picture = picture
        self._wired = wired
        self._color = tuple(float(c) for c in color)

        outer = QtWidgets.QVBoxLayout(self)
        self._preview = QtWidgets.QLabel()
        self._preview.setObjectName("materialEditorPreview")
        self._preview.setFixedSize(PREVIEW, PREVIEW)
        outer.addWidget(self._preview, 0, QtCore.Qt.AlignHCenter)

        form = QtWidgets.QFormLayout()
        self._name = QtWidgets.QLineEdit(name)
        self._name.setObjectName("materialEditorName")
        self._name.setToolTip(rich_tooltip("MaterialEditor", QT_TRANSLATE_NOOP(
            "MaterialEditor", "The material's name in the material lists.")))
        form.addRow(translate("MaterialEditor", "Name:"), self._name)

        self._color_btn = QtWidgets.QPushButton()
        self._color_btn.setObjectName("materialEditorColor")
        self._color_btn.setToolTip(self._tip("Color", QT_TRANSLATE_NOOP(
            "MaterialEditor", "The material's base color.\n"
            "A plastic's own color, or the color a metal reflects.")))
        self._color_btn.clicked.connect(self._pick_color)
        self._color_btn.setEnabled("Color" not in wired)
        form.addRow(translate("MaterialEditor", "Base color:"), self._color_btn)

        row, self._metal_spin = _unit_row(float(metallic), "materialEditorMetallic", self._tip(
            "Metallic", QT_TRANSLATE_NOOP(
                "MaterialEditor", "0: plastic, wood or stone, with white highlights over the color.\n"
                "1: metal, the color is in the reflections.")))
        row.setEnabled("Metallic" not in wired)
        form.addRow(translate("MaterialEditor", "Metallic:"), row)
        row, self._rough_spin = _unit_row(float(roughness), "materialEditorRoughness", self._tip(
            "Roughness", QT_TRANSLATE_NOOP(
                "MaterialEditor", "0: sharp, mirror-like reflections.\n1: a broad, soft sheen.")))
        row.setEnabled("Roughness" not in wired)
        form.addRow(translate("MaterialEditor", "Roughness:"), row)
        outer.addLayout(form)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

        # One single-shot timer turns a burst of changes into one picture.
        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self._draw)
        self._metal_spin.valueChanged.connect(lambda *_: self._timer.start())
        self._rough_spin.valueChanged.connect(lambda *_: self._timer.start())
        self._show_color()
        self._draw()

    def _tip(self, key, text):
        if key in self._wired:
            text = QT_TRANSLATE_NOOP(
                "MaterialEditor", "The material's node graph sets this.\n"
                "Open it with Edit Graph in the Materials window.")
        return rich_tooltip("MaterialEditor", text)

    def values(self):
        """(name, color, metallic, roughness) as the user left them; None for each input the
        material's graph sets."""
        return (self._name.text().strip(),
                None if "Color" in self._wired else self._color,
                None if "Metallic" in self._wired else self._metal_spin.value(),
                None if "Roughness" in self._wired else self._rough_spin.value())

    def _pick_color(self):
        chosen = QtWidgets.QColorDialog.getColor(
            QtGui.QColor.fromRgbF(*self._color), self, translate("MaterialEditor", "Base color"))
        if chosen.isValid():
            self._color = (chosen.redF(), chosen.greenF(), chosen.blueF())
            self._show_color()
            self._timer.start()

    def _show_color(self):
        r, g, b = (round(c * 255) for c in self._color)
        self._color_btn.setStyleSheet(f"background-color: rgb({r},{g},{b}); min-height: 20px;")

    def shown(self):
        """The `studio_light.Material` the preview shows."""
        _name, color, metallic, roughness = self.values()
        s = self._start
        return studio_light.variant_of(
            s, studio_light.base_color_srgb(s) if color is None else color,
            s.metallic if metallic is None else metallic,
            s.roughness if roughness is None else roughness)

    def _draw(self):
        rgba = self._picture(*self.values()[1:], PREVIEW) if self._picture is not None else None
        if rgba is None:
            rgba = studio_light.render_material(self.shown(), PREVIEW)
        img = QtGui.QImage(rgba.tobytes(), PREVIEW, PREVIEW, PREVIEW * 4,
                           QtGui.QImage.Format_RGBA8888).copy()
        self._preview.setPixmap(QtGui.QPixmap.fromImage(img))
