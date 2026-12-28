# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Task panel of the lit view's light. Every change shows at once; Cancel puts the
settings back. They are preferences, not part of the document."""
from PySide import QtWidgets

from freecad.fields.core.fld_settings import (
    RENDER_SKIES, RENDER_VIEW_DEFAULTS, get_render_view, set_render_view)
from freecad.fields.ui_helpers import (
    QT_TRANSLATE_NOOP, make_checkbox, make_double_spinbox, make_int_spinbox, rich_tooltip)

translate = QtWidgets.QApplication.translate
_CONTEXT = "RenderSettingsPanel"

#: (setting, label, lowest, highest, step, decimals, suffix, tooltip)
_NUMBERS = (
    ("RenderSunAngle", QT_TRANSLATE_NOOP(_CONTEXT, "Sun Direction:"), 0.0, 360.0, 5.0, 0, "°",
     QT_TRANSLATE_NOOP(_CONTEXT, "Where the sun stands, around the vertical axis.\n"
                                 "0 is along +X; 270 is behind you in the front view.")),
    ("RenderSunHeight", QT_TRANSLATE_NOOP(_CONTEXT, "Sun Height:"), 2.0, 90.0, 5.0, 0, "°",
     QT_TRANSLATE_NOOP(_CONTEXT, "How high the sun stands. Low gives long shadows; 90 is straight above.")),
    ("RenderSunStrength", QT_TRANSLATE_NOOP(_CONTEXT, "Sun Strength:"), 0.0, 10.0, 0.1, 2, "",
     QT_TRANSLATE_NOOP(_CONTEXT, "How bright the sun is beside the sky. 0 leaves only the sky.")),
    ("RenderSunSoftness", QT_TRANSLATE_NOOP(_CONTEXT, "Shadow Softness:"), 0.0, 45.0, 1.0, 1, "°",
     QT_TRANSLATE_NOOP(_CONTEXT, "How large the sun looks. The real sun is 0.5: sharp shadows. "
                                 "Larger gives soft edges.")),
    ("RenderExposure", QT_TRANSLATE_NOOP(_CONTEXT, "Brightness:"), 0.1, 10.0, 0.1, 2, "",
     QT_TRANSLATE_NOOP(_CONTEXT, "Brightness of the whole picture, like a camera's exposure.")),
)


class RenderSettingsPanel:
    def __init__(self):
        self._before = {k: get_render_view(k) for k in RENDER_VIEW_DEFAULTS}
        self.form = QtWidgets.QWidget()
        self.form.setWindowTitle(translate(_CONTEXT, "Light Settings"))
        form = QtWidgets.QFormLayout(self.form)
        tip = lambda text: rich_tooltip(_CONTEXT, text)

        self.sky = QtWidgets.QComboBox()
        self.sky.setObjectName("RenderSky")
        self.sky.addItems(list(RENDER_SKIES))
        self.sky.setCurrentText(get_render_view("RenderSky"))
        self.sky.setToolTip(tip(QT_TRANSLATE_NOOP(
            _CONTEXT, "The light around the scene.\nStudio is neutral; Daylight has a blue sky; "
                      "Evening is warm and low.")))
        self.sky.currentTextChanged.connect(lambda text: self._set("RenderSky", text))
        form.addRow(translate(_CONTEXT, "Sky:"), self.sky)

        self.numbers = {}
        for name, label, lo, hi, step, decimals, suffix, text in _NUMBERS:
            box = make_double_spinbox(get_render_view(name), lo, hi, step=step, decimals=decimals,
                                      suffix=suffix, tooltip=tip(text), key=name)
            box.valueChanged.connect(lambda v, n=name: self._set(n, float(v)))
            form.addRow(translate(_CONTEXT, label), box)
            self.numbers[name] = box

        self.samples = make_int_spinbox(
            get_render_view("RenderSamples"), 1, 1024, step=16, key="RenderSamples",
            tooltip=tip(QT_TRANSLATE_NOOP(
                _CONTEXT, "How many pictures are averaged while the view stands still. More takes "
                          "longer and leaves less noise.")))
        self.samples.valueChanged.connect(lambda v: self._set("RenderSamples", int(v)))
        form.addRow(translate(_CONTEXT, "Samples:"), self.samples)

        self.floor = make_checkbox(
            translate(_CONTEXT, "Shadow on the floor"), checked=get_render_view("RenderFloor"),
            key="RenderFloor", tooltip=tip(QT_TRANSLATE_NOOP(
                _CONTEXT, "Lets the scene cast a shadow on an invisible floor at its lowest point.")))
        self.floor.toggled.connect(lambda on: self._set("RenderFloor", bool(on)))
        form.addRow("", self.floor)

        self._set("LitView", True)

    @staticmethod
    def _set(name, value):
        from freecad.fields.commands.cmd_render_view import redraw
        set_render_view(name, value)
        redraw()

    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def accept(self):
        import FreeCADGui
        FreeCADGui.Control.closeDialog()
        return True

    def reject(self):
        import FreeCADGui
        for name, value in self._before.items():
            self._set(name, value)
        FreeCADGui.Control.closeDialog()
        return True
